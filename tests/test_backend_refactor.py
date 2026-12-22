"""Offline checks for backend resource ownership and file transactions."""

import asyncio
import hashlib
import importlib.util
import io
import logging
import stat
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch
from urllib.parse import parse_qs, urlsplit

from aiohttp import web
from aiohttp.test_utils import TestServer, make_mocked_request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "py_modules"))

import cloud_save
import installed_games
from catalog_sources import CatalogSources
from cloud import CloudCredential, CloudProviderId, SessionManager, SessionStore
from download_engine import Aria2Rpc, DownloadEngine, _prune_session
from steam_shortcuts import upsert_shortcut
from tianyi_http import BaiduOAuthState, CoverCache, TianyiHttpRoutes, _CoverResolver


def load_plugin_module():
    spec = importlib.util.spec_from_file_location("backend_refactor_plugin", ROOT / "main.py")
    module = importlib.util.module_from_spec(spec)
    decky = SimpleNamespace(logger=logging.getLogger("test.backend_refactor"))
    with patch.dict(sys.modules, {"decky": decky}), patch("ctypes.CDLL", side_effect=OSError):
        spec.loader.exec_module(module)
    return module


def cover_request(url):
    from yarl import URL
    return make_mocked_request("GET", str(URL("/proxy/cover").with_query(url=url)))


class UpstreamResponse:
    def __init__(self, status, content_type, body, headers=None):
        self.status = status
        self.content_type = content_type
        self.content_length = len(body)
        self.headers = headers or {}
        self.content = self
        self.body = body

    async def iter_chunked(self, size):
        for offset in range(0, len(self.body), size):
            yield self.body[offset:offset + size]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass


class BackendRefactorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def _make_cloud_engine(self, state_dir: Path):
        engine = cloud_save.CloudSyncEngine(None, None)
        engine._get_credential = AsyncMock()
        engine._ensure_game_dir = AsyncMock(return_value="game-dir")
        engine._download_manifest_json = AsyncMock()
        engine._tianyi_list_dir = AsyncMock()
        engine._tianyi_get_download_url = AsyncMock()
        return engine

    async def test_cover_rejects_error_and_html_without_caching(self):
        for status, mime in ((404, "image/png"), (200, "text/html"), (200, "image/png")):
            with self.subTest(status=status, mime=mime):
                cache_dir = self.tmp_path / f"cover-{status}-{mime.replace('/', '_')}"
                cache_dir.mkdir()
                routes = TianyiHttpRoutes(None)
                routes._cover_disk_dir = cache_dir
                upstream = UpstreamResponse(status, mime, b"<html>Not found</html>")
                session = SimpleNamespace(get=Mock(return_value=upstream), close=AsyncMock())
                routes._cover_session = session

                url = "https://panyiwei.xyz/missing.png"
                request = cover_request(url)
                first, second = await asyncio.gather(
                    routes._handle_cover_proxy(request),
                    routes._handle_cover_proxy(request),
                )
                self.assertEqual(first.status, 502)
                self.assertEqual(second.status, 502)
                self.assertEqual((await routes._handle_cover_proxy(request)).status, 502)
                session.get.assert_called_once()
                self.assertEqual(list(cache_dir.rglob("*")), [])
                self.assertEqual(routes._cover_cache.stats(), {"items": 0, "bytes": 0})
                await routes.close()
                session.close.assert_awaited_once()

    async def test_cover_blocks_untrusted_urls_redirects_and_dns(self):
        routes = TianyiHttpRoutes(None)
        routes._cover_disk_dir = self.tmp_path
        redirect = UpstreamResponse(302, "text/html", b"", {"Location": "http://169.254.169.254/"})
        session = SimpleNamespace(get=Mock(return_value=redirect), close=AsyncMock())
        routes._cover_session = session

        for url in (
            "http://127.0.0.1/",
            "http://127.0.0.1:8080/json",
            "http://[::1]/",
            "file:///etc/passwd",
            "https://panyiwei.xyz.evil.example/",
            "https://panyiwei.xyz@localhost/",
        ):
            self.assertEqual((await routes._handle_cover_proxy(cover_request(url))).status, 400)
        session.get.assert_not_called()
        self.assertEqual((await routes._handle_cover_proxy(cover_request("https://panyiwei.xyz/redirect"))).status, 502)
        session.get.assert_called_once()

        resolver = _CoverResolver()
        try:
            with patch.object(resolver._resolver, "resolve", new=AsyncMock(return_value=[
                {"host": "8.8.8.8"}, {"host": "100.64.0.1"},
            ])):
                with self.assertRaisesRegex(OSError, "non-public"):
                    await resolver.resolve("panyiwei.xyz", 443)
            with patch.object(resolver._resolver, "resolve", new=AsyncMock(return_value=[{"host": "127.0.0.1"}])):
                resolved = await resolver.resolve("shared.akamai.steamstatic.com", 443)
                self.assertEqual(resolved, [{"host": "127.0.0.1"}])
                with self.assertRaisesRegex(OSError, "non-public"):
                    await resolver.resolve("panyiwei.xyz", 443)
        finally:
            await resolver.close()
            await routes.close()

    async def test_cover_replaces_corrupt_disk_entry_and_sniffs_mime(self):
        routes = TianyiHttpRoutes(None)
        routes._cover_disk_dir = self.tmp_path
        url = "https://panyiwei.xyz/cover.jpg"
        path = routes._cover_disk_path(url)
        path.parent.mkdir()
        path.write_bytes(b"<html>404</html>")
        image = b"\xff\xd8\xffexample"
        upstream = UpstreamResponse(200, "image/png", image)
        routes._cover_session = SimpleNamespace(get=Mock(return_value=upstream), close=AsyncMock())

        result = await routes._handle_cover_proxy(cover_request(url))
        self.assertEqual((result.status, result.content_type, result.body), (200, "image/jpeg", image))
        self.assertEqual(path.read_bytes(), image)
        await routes.close()

        disk_only = TianyiHttpRoutes(None)
        disk_only._cover_disk_dir = self.tmp_path
        self.assertEqual((await disk_only._handle_cover_proxy(cover_request(url))).content_type, "image/jpeg")
        self.assertIsNone(disk_only._cover_session)
        await disk_only.close()

    def test_cover_cache_accounts_for_overwrite_and_oversized_entries(self):
        cache = CoverCache(max_items=3, max_bytes=10)
        cache.set("one", b"a" * 4, "image/png")
        cache.set("two", b"b" * 4, "image/png")
        cache.set("one", b"c" * 2, "image/png")
        self.assertEqual(cache.stats(), {"items": 2, "bytes": 6})
        cache.set("one", b"d" * 20, "image/png")
        self.assertEqual(cache.stats(), {"items": 1, "bytes": 4})
        self.assertEqual(cache.get("two"), (b"b" * 4, "image/png"))

    async def test_baidu_callables_and_callback_share_private_credentials(self):
        plugin_module = load_plugin_module()
        path = self.tmp_path / "credentials.json"
        store = SessionStore(path)
        store.save(CloudCredential(provider=CloudProviderId.TIANYI, cookie="tianyi-cookie"))
        plugin = plugin_module.Plugin()
        plugin._session_mgr = SessionManager(store)
        routes = TianyiHttpRoutes(None, store=store, oauth_state=plugin._baidu_oauth_state)
        from cloud.baidu import openapi

        with patch.object(openapi, "FREEDECK_BAIDU_APP_KEY", "test"), patch.object(
            openapi, "exchange_baidu_oauth_code",
            new=AsyncMock(side_effect=[{"access_token": "manual"}, {"access_token": "callback"}]),
        ) as exchange:
            manual = await plugin.baidu_exchange_code({"code": "manual-code"})
            self.assertEqual(manual["status"], "success")
            self.assertEqual(store.load(CloudProviderId.BAIDU).access_token, "manual")

            auth = await plugin.baidu_get_auth_url()
            state = parse_qs(urlsplit(auth["data"]["url"]).query)["state"][0]
            bad = make_mocked_request("GET", "/baidu/oauth/callback?code=invalid&state=wrong")
            self.assertEqual((await routes._handle_baidu_oauth_callback(bad)).status, 400)
            good = make_mocked_request("GET", f"/baidu/oauth/callback?code=valid&state={state}")
            self.assertEqual((await routes._handle_baidu_oauth_callback(good)).status, 200)
            self.assertEqual((await routes._handle_baidu_oauth_callback(good)).status, 400)
            self.assertEqual(exchange.await_count, 2)

        credentials = SessionStore(path).load_all()
        self.assertEqual(credentials[CloudProviderId.BAIDU].access_token, "callback")
        self.assertEqual(credentials[CloudProviderId.TIANYI].cookie, "tianyi-cookie")
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        with self.assertRaises(ValueError):
            store.save(CloudCredential(provider=CloudProviderId.BAIDU, cookie="wrong-kind"))

    async def test_baidu_callback_escapes_provider_error(self):
        from yarl import URL
        oauth = BaiduOAuthState()
        routes = TianyiHttpRoutes(None, oauth_state=oauth)
        url = URL("/baidu/oauth/callback").with_query(
            state=oauth.issue(), error="rejected", error_description="<script>alert(1)</script>",
        )
        response = await routes._handle_baidu_oauth_callback(make_mocked_request("GET", str(url)))
        self.assertEqual(response.status, 200)
        self.assertIn("&lt;script&gt;", response.text)
        self.assertNotIn("<script>", response.text)

    async def test_cloud_restore_replaces_only_verified_save(self):
        cases = (
            (200, b"wrong checksum", False),
            (404, b"expected save", False),
            (200, b"expected save", True),
        )
        for idx, (status, body, succeeds) in enumerate(cases):
            with self.subTest(status=status, succeeds=succeeds):
                case_dir = self.tmp_path / f"restore-{idx}"
                case_dir.mkdir()
                with patch.object(cloud_save, "_state_dir", lambda d=case_dir: str(d)):
                    cloud_engine = self._make_cloud_engine(case_dir)
                    root = case_dir / "saves"
                    root.mkdir()
                    target = root / "game.sav"
                    old = b"local save"
                    target.write_bytes(old)
                    expected = hashlib.md5(b"expected save").hexdigest()
                    original_md5 = hashlib.md5(old).hexdigest()
                    cloud_save.LocalIndex().update("game", {"game.sav": original_md5})
                    cloud_engine._download_manifest_json.return_value = {"game.sav": expected}
                    cloud_engine._tianyi_list_dir.return_value = [{"name": "game.sav", "file_id": "file"}]

                    async def serve(_request, t=target, o=old, s=status, b=body):
                        self.assertEqual(t.read_bytes(), o)
                        return web.Response(status=s, body=b)

                    app = web.Application()
                    app.router.add_get("/save", serve)
                    async with TestServer(app) as server:
                        cloud_engine._tianyi_get_download_url.return_value = str(server.make_url("/save"))
                        result = await cloud_engine.download_game("game", [str(root)])

                    self.assertEqual(result["count"], int(succeeds))
                    self.assertEqual(target.read_bytes(), body if succeeds else old)
                    self.assertFalse((root / "game.sav.deckharbor.tmp").exists())
                    self.assertEqual(
                        cloud_save.LocalIndex().get_file("game", "game.sav")["md5"],
                        expected if succeeds else original_md5,
                    )

    async def test_cloud_restore_rejects_traversal_and_symlink_escape(self):
        with patch.object(cloud_save, "_state_dir", lambda: str(self.tmp_path)):
            cloud_engine = self._make_cloud_engine(self.tmp_path)
            root = self.tmp_path / "saves"
            root.mkdir()
            other = self.tmp_path / "outside.sav"
            other.write_bytes(b"existing")
            (root / "linked.sav").symlink_to(other)
            checksum = hashlib.md5(b"outside").hexdigest()
            cloud_engine._download_manifest_json.return_value = {
                "../outside.sav": checksum, "linked.sav": checksum, str(other): checksum,
            }
            result = await cloud_engine.download_game("game", [str(root)], force=True)
            self.assertEqual(result["count"], 0)
            self.assertEqual(other.read_bytes(), b"existing")
            self.assertTrue((root / "linked.sav").is_symlink())
            cloud_engine._tianyi_get_download_url.assert_not_awaited()
            self.assertEqual(cloud_save.LocalIndex().get_game_state("game"), {})

    def test_legacy_save_archive_rejects_traversal_before_extracting(self):
        archive = self.tmp_path / "backup.tar.gz"
        with tarfile.open(archive, "w:gz") as output:
            for name in ("inside.sav", "../outside.sav"):
                member = tarfile.TarInfo(name)
                member.size = 3
                output.addfile(member, io.BytesIO(b"new"))
        root = self.tmp_path / "saves"
        with self.assertRaises(ValueError):
            cloud_save._restore_archive(str(archive), str(root))
        self.assertFalse(root.exists())
        self.assertFalse((self.tmp_path / "outside.sav").exists())

    async def test_upload_commits_only_successful_files(self):
        with patch.object(cloud_save, "_state_dir", lambda: str(self.tmp_path)):
            cloud_engine = self._make_cloud_engine(self.tmp_path)
            root = self.tmp_path / "saves"
            root.mkdir()
            (root / "a.sav").write_bytes(b"new a")
            (root / "b.sav").write_bytes(b"new b")
            old = hashlib.md5(b"old b").hexdigest()
            cloud_engine._download_manifest_json.return_value = {"b.sav": old}

            async def upload(_credential, path, _name, _directory):
                if Path(path).name == "b.sav":
                    raise OSError("upload failed")
                return {"file_id": "updated"}

            cloud_engine._tianyi_upload_file = AsyncMock(side_effect=upload)
            cloud_engine._upload_manifest_json = AsyncMock()
            cloud_engine._tianyi_delete_file = AsyncMock()
            cloud_save.LocalIndex().update("game", {"b.sav": old})

            result = await cloud_engine.upload_game("game", [str(root)])
            self.assertEqual(result["count"], 1)
            manifest = cloud_engine._upload_manifest_json.await_args.args[2]
            self.assertEqual(manifest["b.sav"], old)
            self.assertEqual(manifest["a.sav"]["file_id"], "updated")
            self.assertEqual(cloud_save.LocalIndex().get_file("game", "b.sav")["md5"], old)
            cloud_engine._tianyi_delete_file.assert_not_awaited()

    async def test_unload_has_deadline_even_if_background_ignores_cancel(self):
        plugin_module = load_plugin_module()
        plugin = plugin_module.Plugin()
        plugin._engine = SimpleNamespace(stop=AsyncMock())
        plugin._qr = SimpleNamespace(close=AsyncMock())
        plugin._http_routes = SimpleNamespace(close=AsyncMock())
        started = asyncio.Event()
        signal = asyncio.Event()

        async def stubborn():
            try:
                started.set()
                await signal.wait()
            except asyncio.CancelledError:
                await signal.wait()

        task = plugin._start_background(stubborn())
        await started.wait()
        try:
            before = asyncio.get_running_loop().time()
            await asyncio.wait_for(plugin._unload(), timeout=2.45)
            self.assertLess(asyncio.get_running_loop().time() - before, 2.45)
            for resource, method in [(plugin._engine, "stop"), (plugin._qr, "close"), (plugin._http_routes, "close")]:
                getattr(resource, method).assert_awaited_once()
        finally:
            signal.set()
            await task

    async def test_installed_appid_cache_refreshes_on_mtime_and_ttl(self):
        plugin_module = load_plugin_module()
        plugin = plugin_module.Plugin()
        index = self.tmp_path / "installed_games.json"
        with patch.object(installed_games, "_json_path", lambda: str(index)):
            root = self.tmp_path / "game"
            root.mkdir()
            (root / "game.bin").write_bytes(b"1")
            game = {"game_id": "game", "steam_appid": 101, "platform": "pc", "install_dir": str(root)}
            installed_games.save_installed_games([game])
            with patch.object(installed_games, "validate_games", wraps=installed_games.validate_games) as validate:
                self.assertEqual((await plugin.installed_shortcut_appids())["data"], {"appids": [101]})
                self.assertEqual((await plugin.installed_shortcut_appids())["data"], {"appids": [101]})
                self.assertEqual(validate.call_count, 1)
                import json as _json
                index.write_text(_json.dumps([{"game_id": "game", "platform": "pc", "steam_appid": 202, "install_dir": str(root)}]))
                self.assertEqual((await plugin.installed_shortcut_appids())["data"], {"appids": [202]})
                self.assertEqual(validate.call_count, 2)
                stamp, expires, ids = plugin._installed_appids_cache
                plugin._installed_appids_cache = stamp, expires - 60, ids
                self.assertEqual((await plugin.installed_shortcut_appids())["data"], {"appids": [202]})
                self.assertEqual(validate.call_count, 3)

    async def test_aria2_purges_unowned_sessions_and_reaps_after_kill(self):
        session = self.tmp_path / "aria2.session"
        session.write_text("https://stale.invalid/link\n gid=old\nhttps://keep.invalid/link\n gid=keep\n")
        _prune_session(str(session), {"keep"})
        self.assertEqual(session.read_text(), "https://keep.invalid/link\n gid=keep\n")

        rpc = Aria2Rpc("http://unused", "secret")
        rpc.call = AsyncMock(side_effect=[[{"gid": "active"}], [{"gid": "waiting"}, {"gid": "keep"}], None, None, None])
        await rpc.reconcile({"keep"})
        removed = {call.args[1][0] for call in rpc.call.await_args_list if call.args[0] == "aria2.forceRemove"}
        self.assertEqual(removed, {"active", "waiting"})

        process = SimpleNamespace(
            returncode=None,
            terminate=Mock(),
            kill=Mock(),
            wait=AsyncMock(side_effect=[asyncio.TimeoutError(), -9]),
        )
        await DownloadEngine._stop_process(process)
        process.terminate.assert_called_once()
        process.kill.assert_called_once()
        self.assertEqual(process.wait.await_count, 2)

    def test_upsert_does_not_overwrite_malformed_shortcuts(self):
        config = self.tmp_path / "config"
        config.mkdir()
        path = config / "shortcuts.vdf"
        old = b"\x08trailing corrupt data"
        path.write_bytes(old)
        with patch("steam_shortcuts._find_user_dir", lambda: str(self.tmp_path)):
            with self.assertRaises(ValueError):
                upsert_shortcut("Game", "/game")
        self.assertEqual(path.read_bytes(), old)

    async def test_catalog_preserves_successes_when_a_seed_fails(self):
        async def request(url):
            if "bad" in url:
                raise ValueError("malformed response")
            return {"17": {"success": True, "data": {"steam_appid": 17, "type": "game"}}}

        catalog = CatalogSources(self.tmp_path / "seeds.json", request=request)
        catalog.seeds = [
            {"source_id": "steam", "source_item_id": "17", "title": "working"},
            {"source_id": "steam", "source_item_id": "bad", "title": "failed"},
        ]
        with self.assertLogs("NewFreedeck", level="WARNING") as cm:
            items = await catalog.fetch("source-steam")
        self.assertEqual([item["title"] for item in items], ["working"])
        self.assertTrue(any("Catalog steam item bad failed (ValueError): malformed response" in line for line in cm.output))

    def test_bundled_emulator_never_replaces_existing_install(self):
        import emulator_deploy

        bundled = self.tmp_path / "bundle"
        bundled.mkdir()
        (bundled / "new.AppImage").write_bytes(b"bundle")
        install = self.tmp_path / "install"
        target = install / "Emulators" / "gba"
        target.mkdir(parents=True)
        existing = target / "working.AppImage"
        existing.write_bytes(b"existing")
        with patch.object(emulator_deploy, "bundled_emulator_dir", lambda _: str(bundled)):
            self.assertFalse(emulator_deploy.deploy_one("gba", str(install)))
            self.assertEqual(list(target.iterdir()), [existing])
            self.assertEqual(existing.read_bytes(), b"existing")

            existing.unlink()
            target.rmdir()
            with patch.object(emulator_deploy, "load_deploy_marks", lambda: {}):
                self.assertTrue(emulator_deploy.deploy_one("gba", str(install)))
            self.assertTrue((target / "new.AppImage").stat().st_mode & stat.S_IXUSR)
            self.assertEqual(list(target.parent.iterdir()), [target])


if __name__ == "__main__":
    unittest.main()
