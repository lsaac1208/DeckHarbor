"""End-to-end integration tests for PC download matching, rolling recovery, Baidu routing, and openpath exe discovery."""

import asyncio
import ctypes
import importlib.util
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "py_modules"))

if "decky" not in sys.modules:
    sys.modules["decky"] = types.SimpleNamespace(
        logger=logging.getLogger("test_pc_integration"),
        DECKY_PLUGIN_SETTINGS_DIR=tempfile.gettempdir(),
        DECKY_PLUGIN_DIR=str(ROOT),
        DECKY_USER_HOME=os.path.expanduser("~"),
    )

if "aiohttp" not in sys.modules:
    try:
        import aiohttp  # noqa: F401
    except ImportError:
        aiohttp_stub = types.ModuleType("aiohttp")
        aiohttp_stub.ClientSession = object
        aiohttp_stub.ClientTimeout = lambda *a, **k: None
        aiohttp_stub.TCPConnector = lambda *a, **k: None
        aiohttp_stub.ClientResponseError = type("ClientResponseError", (Exception,), {"status": 0})
        aiohttp_stub.ClientError = type("ClientError", (Exception,), {})
        sys.modules["aiohttp"] = aiohttp_stub

spec = importlib.util.spec_from_file_location("plugin_pc_integration_test", ROOT / "main.py")
main_mod = importlib.util.module_from_spec(spec)
with patch("ctypes.CDLL", side_effect=OSError("test isolation")):
    spec.loader.exec_module(main_mod)

from cloud.baidu.provider import BaiduOpenApiProvider
from cloud.models import CloudCredential, CloudProviderId, DirectLink, LoginState, ShareFile, ShareInfo
from cloud.session import SessionManager, SessionStore
from download_queue import DownloadTaskStore


class _FakeRpc:
    def __init__(self):
        self.added = []
        self.removed_results = []
        self.statuses = {}
        self.resumed = []

    async def add_uri(self, uri, dir_, out, cookie="", headers=None):
        gid = f"gid_{len(self.added) + 1}"
        self.added.append({"gid": gid, "uri": uri, "dir": dir_, "out": out, "headers": headers})
        self.statuses[gid] = {"status": "active", "totalLength": "100", "completedLength": "0", "downloadSpeed": "50"}
        return gid

    async def tell_status(self, gid):
        if gid not in self.statuses:
            raise RuntimeError(f"GID {gid} is not found")
        return dict(self.statuses[gid])

    async def remove_result(self, gid):
        self.removed_results.append(gid)

    async def resume(self, gid):
        self.resumed.append(gid)
        self.statuses[gid]["status"] = "active"


class TestPcPluginIntegration(unittest.TestCase):
    def _make_plugin(self, tmpdir, catalog_items, *, tianyi=None, baidu=None):
        p = object.__new__(main_mod.Plugin)
        p._ok = True
        p._unloading = False
        p._catalog_items = catalog_items
        p._downloads = {}
        p._background_tasks = set()
        p._start_background = lambda coro: coro.close() if hasattr(coro, "close") else None
        p._engine = types.SimpleNamespace(ready=True, rpc=_FakeRpc(), start=AsyncMock())
        p._dl_dir = os.path.join(tmpdir, "downloads")
        p._inst_dir = os.path.join(tmpdir, "installs")
        os.makedirs(p._dl_dir, exist_ok=True)
        os.makedirs(p._inst_dir, exist_ok=True)
        p._get_dl_dir = lambda: p._dl_dir
        p._install_base = lambda: p._inst_dir
        p._catalog_item_cover = lambda _item: ""
        p._download_store = DownloadTaskStore(os.path.join(tmpdir, "download_tasks.json"))
        p._session_mgr = types.SimpleNamespace(
            ensure_valid=AsyncMock(side_effect=lambda prov: CloudCredential(
                provider=prov.provider_id,
                cookie="COOKIE=1",
                access_token="tok_123" if prov.provider_id == CloudProviderId.BAIDU else "",
            ))
        )
        p._tianyi = tianyi
        p._baidu = baidu
        return p

    def test_rolling_three_part_pc_download_refreshes_expired_tls_and_preserves_partial(self):
        with tempfile.TemporaryDirectory() as tmp:
            catalog = [{
                "game_id": "100040",
                "title": "饿狼传说/FATAL FURY",
                "title_en": "FATAL FURY",
                "platform": "pc",
                "openpath": "CotW v1.7.1/FATAL FURY.exe",
                "file_name": "",
                "down_url": "https://cloud.189.cn/t/fixtureParts?pwd=test",
                "pwd": "test",
            }]
            link_calls = []
            tianyi = types.SimpleNamespace(
                provider_id=CloudProviderId.TIANYI,
                resolve_share=AsyncMock(return_value=ShareInfo(
                    provider=CloudProviderId.TIANYI,
                    share_code="fixtureParts",
                    share_id="sid_pc",
                    access_code="test",
                    title="CotW",
                    files=[
                        ShareFile("f_doc", "说明.txt", 100, False),
                        ShareFile("f_1", "CotW v1.7.1.z01", 300, False),
                        ShareFile("f_2", "CotW v1.7.1.z02", 300, False),
                        ShareFile("f_3", "CotW v1.7.1.zip", 100, False),
                    ],
                )),
                fetch_direct_link=AsyncMock(side_effect=lambda file_id, share_id, credential: (
                    link_calls.append(("fetch", file_id)) or DirectLink(url=f"https://cdn.example/{file_id}?v=1")
                )),
                refresh_direct_link=AsyncMock(side_effect=lambda file_id, share_id, credential: (
                    link_calls.append(("refresh", file_id)) or DirectLink(url=f"https://cdn.example/{file_id}?v=2")
                )),
            )
            p = self._make_plugin(tmp, catalog, tianyi=tianyi)

            res = asyncio.run(p.download_start({
                "share_url": catalog[0]["down_url"],
                "file_name": catalog[0]["title"],
                "game_id": "100040",
                "game_title": "饿狼传说",
                "openpath": catalog[0]["openpath"],
                "platform": "pc",
                "access_code": "test",
            }))
            self.assertEqual(res["status"], "success", res)
            task = res["data"]
            tid = task["task_id"]
            # Only 2 active files dispatched upfront (NOT 3), 说明.txt skipped.
            self.assertEqual(task["file_names"], ["CotW v1.7.1.z01", "CotW v1.7.1.z02", "CotW v1.7.1.zip"])
            self.assertEqual(len(p._engine.rpc.added), 2)
            self.assertEqual([c[1] for c in link_calls], ["f_1", "f_2"])

            # Create valid partial file + .aria2 for gid_1 before simulating TLS protocol error
            z01_path = Path(p._dl_dir) / "CotW v1.7.1.z01"
            z01_path.write_bytes(b"x" * 120)
            (Path(p._dl_dir) / "CotW v1.7.1.z01.aria2").write_bytes(b"ctrl")

            p._engine.rpc.statuses["gid_1"] = {
                "status": "error",
                "errorCode": "1",
                "errorMessage": "SSL/TLS handshake failure: protocol error",
                "completedLength": "120",
                "totalLength": "300",
            }
            p._engine.rpc.statuses["gid_2"] = {
                "status": "complete",
                "completedLength": "300",
                "totalLength": "300",
            }

            polled = asyncio.run(p.download_poll({"task_id": tid}))
            self.assertEqual(polled["status"], "success")
            # Partial file MUST remain untouched on disk during refresh, link refreshed + part 3 dispatched
            self.assertTrue(z01_path.exists())
            self.assertEqual(z01_path.stat().st_size, 120)
            self.assertEqual(polled["data"]["status"], "downloading")
            self.assertIn(("refresh", "f_1"), link_calls)
            self.assertIn(("fetch", "f_3"), link_calls)

            # Finish remaining active gids -> status complete & extraction queued
            p._engine.rpc.statuses["gid_3"] = {"status": "complete", "completedLength": "300", "totalLength": "300"}
            p._engine.rpc.statuses["gid_4"] = {"status": "complete", "completedLength": "100", "totalLength": "100"}
            done = asyncio.run(p.download_poll({"task_id": tid}))
            self.assertEqual(done["data"]["status"], "complete")
            self.assertEqual(done["data"]["progress"], 100.0)
            self.assertEqual(done["data"]["extract_status"], "queued")

    def test_unpacked_pc_folder_preserves_subdirs_and_sanitizes_docx_openpath(self):
        with tempfile.TemporaryDirectory() as tmp:
            catalog = [{
                "game_id": "102019",
                "title": "索尼克赛车/Sonic Racing",
                "title_en": "Sonic Racing",
                "platform": "pc",
                "openpath": "SonicRacing/使用教程.docx",
                "file_name": "",
                "down_url": "https://h5.cloud.189.cn/#/t/abc123?pwd=9999",
            }]
            tianyi = types.SimpleNamespace(
                provider_id=CloudProviderId.TIANYI,
                resolve_share=AsyncMock(return_value=ShareInfo(
                    provider=CloudProviderId.TIANYI,
                    share_code="abc123",
                    share_id="sid_unpacked",
                    access_code="9999",
                    title="Sonic",
                    files=[ShareFile("dir1", "SonicRacing", 0, True, "SonicRacing")],
                )),
                list_share_files=AsyncMock(return_value=[
                    ShareFile("e1", "Game.exe", 200, False, "SonicRacing/Binaries/Game.exe"),
                    ShareFile("d1", "说明.docx", 50, False, "SonicRacing/说明.docx"),
                ]),
                fetch_direct_link=AsyncMock(side_effect=lambda file_id, share_id, credential: DirectLink(url=f"https://cdn/{file_id}")),
            )
            p = self._make_plugin(tmp, catalog, tianyi=tianyi)

            res = asyncio.run(p.download_start({
                "share_url": catalog[0]["down_url"],
                "file_name": catalog[0]["title"],
                "game_id": "102019",
                "game_title": "索尼克赛车",
                "openpath": catalog[0]["openpath"],
                "platform": "pc",
            }))
            self.assertEqual(res["status"], "success", res)
            task = p._downloads[res["data"]["task_id"]]
            self.assertTrue(task["download_dir"].startswith(p._inst_dir))
            # Both files placed on disk at rel_dir paths matching ShareFile expected sizes (D08)
            size_by_name = {"Game.exe": 200, "说明.docx": 50}
            for added in p._engine.rpc.added:
                os.makedirs(added["dir"], exist_ok=True)
                Path(added["dir"], added["out"]).write_bytes(b"d" * size_by_name.get(os.path.basename(added["out"]), 4))

            asyncio.run(p._auto_extract_impl(task["task_id"], task))
            self.assertEqual(task["extract_status"], "complete")
            self.assertEqual(task["extract_output"], task["download_dir"])

            # Verify _auto_import ignores .docx openpath when calling nfc_steam_discover_exe
            captured_args = []
            payload_json = json.dumps({"found": True, "exe_path": os.path.join(task["download_dir"], "Binaries/Game.exe"), "method": "heuristic"}).encode()
            fake_buf = ctypes.create_string_buffer(payload_json)
            fake_core = types.SimpleNamespace(
                nfc_steam_discover_exe=lambda edir, op: (captured_args.append((edir, op)) or ctypes.addressof(fake_buf)),
                nfc_free=lambda _ptr: None,
            )
            p._load_settings_dict = lambda: {"lsfg_enabled": False}
            with patch.object(main_mod, "_core", fake_core), \
                 patch.object(main_mod, "_find_steam_userdata_dir", return_value=os.path.join(tmp, "steam_user")), \
                 patch.object(main_mod, "_resolve_shortcut_duplicates", return_value=None):
                asyncio.run(p._auto_import_after_extract(task["task_id"], task))

            self.assertEqual(len(captured_args), 1)
            self.assertEqual(captured_args[0][1].value, b"")
            self.assertEqual(task["import_status"], "need_shortcut")
            self.assertTrue(task["steam_exe"].endswith("Game.exe"))

    def test_baidu_provider_end_to_end_dispatch_and_restart_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "download_tasks.json"
            catalog = [{
                "game_id": "res_1",
                "title": "牧场物语",
                "platform": "pool",
                "file_name": "HarvestMoon.zip",
                "down_url": "https://pan.baidu.com/s/1FixtureBaiduShareCode1",
            }]
            baidu = BaiduOpenApiProvider()
            web_resolved = (
                ShareInfo(
                    provider=CloudProviderId.BAIDU,
                    share_code="FixtureBaiduShareCode1",
                    share_id="987654",
                    access_code="abcd",
                    title="牧场",
                    files=[ShareFile("112233", "HarvestMoon.zip", 512, False, "/HarvestMoon.zip")],
                ),
                {"share_id": "987654", "uk": "555", "surl": "FixtureBaiduShareCode1", "pwd": "abcd"},
            )
            p = self._make_plugin(tmp, catalog, baidu=baidu)
            p._download_store = DownloadTaskStore(store_path)

            with patch("cloud.baidu.openapi.resolve_baidu_share", AsyncMock(return_value=web_resolved)), \
                 patch("cloud.baidu.provider._openapi_fetch_download_url", AsyncMock(return_value="https://d.pcs.baidu.com/file/ok")):
                res = asyncio.run(p.download_start({
                    "share_url": catalog[0]["down_url"],
                    "file_name": "牧场物语",
                    "game_id": "res_1",
                    "game_title": "牧场物语",
                    "platform": "pool",
                    "access_code": "abcd",
                }))
                self.assertEqual(res["status"], "success", res)
                self.assertEqual(res["data"]["provider"], "baidu")
                self.assertEqual(p._engine.rpc.added[0]["headers"]["User-Agent"], "pan.baidu.com")

            # Simulated plugin restart preserves task in store as paused and restores active gid on _init_downloads
            p2 = self._make_plugin(tmp, catalog, baidu=baidu)
            p2._download_store = DownloadTaskStore(store_path)
            with patch.object(main_mod, "_state_dir", return_value=tmp):
                asyncio.run(p2._init_downloads())
            self.assertIn(res["data"]["task_id"], p2._downloads)
            self.assertEqual(p2._downloads[res["data"]["task_id"]]["status"], "paused")
            p2._engine.start.assert_awaited_once_with({"gid_1"}, paused_gids={"gid_1"})

            # Resuming after restart re-resolves Baidu share context transparently and refreshes dlink
            with patch("cloud.baidu.openapi.resolve_baidu_share", AsyncMock(return_value=web_resolved)), \
                 patch("cloud.baidu.provider._openapi_fetch_download_url", AsyncMock(return_value="https://d.pcs.baidu.com/file/refreshed")):
                resumed = asyncio.run(p2.download_resume({"task_id": res["data"]["task_id"]}))
            self.assertEqual(resumed["status"], "success", resumed)
            self.assertEqual(resumed["data"]["status"], "downloading")

    def test_nested_emulator_appimage_is_staged_and_roms_protected_from_delete_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._make_plugin(tmp, [{"game_id": "psp_1", "platform": "psp", "openpath": "", "title": "GoW"}])
            # 1. _enrich_one includes openpath
            enriched = p._enrich_one({"game_id": "g1", "title": "G", "openpath": "dir/game.exe"})
            self.assertEqual(enriched["openpath"], "dir/game.exe")

            # 2. Nested emulator AppImage inside shared download_dir stages ONLY its file (does NOT pass shared dl_dir to deploy)
            appimage_dir = Path(p._dl_dir) / "nested"
            appimage_dir.mkdir(parents=True)
            appimage = appimage_dir / "Yuzu.AppImage"
            appimage.write_bytes(b"appimage")
            unrelated = Path(p._dl_dir) / "OtherGame.zip"
            unrelated.write_bytes(b"keep-me")

            deployed_sources = []
            fake_mgr = types.SimpleNamespace(
                info=lambda plat: None,
                deploy=lambda plat, src: (
                    deployed_sources.append((plat, src, sorted(str(x.relative_to(src)) for x in Path(src).rglob("*") if x.is_file())))
                    or {"install_dir": str(Path(tmp) / "Applications/yuzu"), "executable": str(Path(tmp) / "Applications/yuzu/Yuzu.AppImage")}
                ),
            )
            p._emulator_manager = lambda: fake_mgr
            emu_task = {
                "task_id": "t-emu",
                "game_id": "switch_emulator",
                "status": "complete",
                "download_dir": p._dl_dir,
                "file_path": str(appimage),
                "file_names": ["Yuzu.AppImage"],
                "file_items": [{"name": "Yuzu.AppImage", "rel_dir": "nested"}],
            }
            p._downloads["t-emu"] = emu_task
            asyncio.run(p._auto_extract_impl("t-emu", emu_task))
            asyncio.run(p._auto_import_after_extract("t-emu", emu_task))
            self.assertEqual(emu_task["has_extracted_archives"], False)
            self.assertEqual(len(deployed_sources), 1)
            self.assertNotEqual(os.path.realpath(deployed_sources[0][1]), os.path.realpath(p._dl_dir))
            self.assertEqual(deployed_sources[0][2], ["nested/Yuzu.AppImage"])
            self.assertTrue(unrelated.exists())

            # 3. Direct ROM .iso is NOT deleted by delete_archive
            iso_path = Path(p._dl_dir) / "GoW.iso"
            iso_path.write_bytes(b"iso-rom")
            rom_task = {
                "task_id": "t-rom",
                "game_id": "psp_1",
                "platform": "psp",
                "status": "complete",
                "download_dir": p._dl_dir,
                "file_path": str(iso_path),
                "file_names": ["GoW.iso"],
            }
            p._downloads["t-rom"] = rom_task
            asyncio.run(p._auto_extract_impl("t-rom", rom_task))
            self.assertEqual(rom_task["has_extracted_archives"], False)
            del_res = asyncio.run(p.delete_archive({"file_path": str(iso_path), "task_id": "t-rom"}))
            self.assertEqual(del_res["status"], "success")
            self.assertTrue(iso_path.exists())

            # 4. Split archives extracted by _auto_extract_impl are cleaned up by delete_archive
            zip_main = Path(p._dl_dir) / "SplitGame.zip"
            zip_part = Path(p._dl_dir) / "SplitGame.z01"
            zip_main.write_bytes(b"z")
            zip_part.write_bytes(b"z1")
            p._downloads["t-split"] = {
                "task_id": "t-split",
                "has_extracted_archives": True,
                "extracted_archive_paths": [str(zip_main), str(zip_part)],
                "file_path": str(zip_main),
            }
            del_split = asyncio.run(p.delete_archive({"file_path": str(zip_main), "task_id": "t-split"}))
            self.assertEqual(del_split["status"], "success")
            self.assertFalse(zip_main.exists())
            self.assertFalse(zip_part.exists())

            # 5. Control cancel treats not-found GID as already removed
            async def missing_tell(_gid):
                raise RuntimeError("GID missing is not found")
            p._engine.rpc.tell_status = missing_tell
            p._downloads["t-cancel"] = {"task_id": "t-cancel", "status": "downloading", "gids": ["missing"], "gid": "missing"}
            cancel_res = asyncio.run(p.download_cancel({"task_id": "t-cancel"}))
            self.assertEqual(cancel_res["status"], "success")

    def test_baidu_provider_fragment_pwd_web_source_and_refresh_dlink(self):
        from cloud.baidu.provider import _with_access_code
        from cloud.baidu.openapi import fetch_baidu_openapi_download_url

        self.assertEqual(
            _with_access_code("https://pan.baidu.com/s/1abc?pwd=#list/path=%2F", "xyz9"),
            "https://pan.baidu.com/s/1abc?pwd=xyz9#list/path=%2F",
        )

        # OpenAPI refresh_direct_link bypasses cached dlink in share_ctx
        provider = BaiduOpenApiProvider()
        ctx = {
            "share_id": "100",
            "share_source": "public_share_url",
            "files": {"f1": {"dlink": "https://old.expired/dlink", "transfer_fs_id": "tf1", "name": "G.zip"}},
        }
        provider._share_contexts["100"] = ctx
        cred = CloudCredential(CloudProviderId.BAIDU, "tok", access_token="at123")
        with patch("cloud.baidu.openapi._fetch_baidu_openapi_metas_by_fsids", AsyncMock(return_value=[{"fs_id": "tf1", "dlink": "https://d.pcs.baidu.com/fresh/dlink", "filename": "G.zip", "size": 100}])):
            res = asyncio.run(provider.refresh_direct_link("f1", "100", cred))
        self.assertIn("https://d.pcs.baidu.com/fresh/dlink", res.url)
        self.assertIn("access_token=at123", res.url)

        # Untrusted external dlink must never receive Baidu access_token
        with patch("cloud.baidu.openapi._fetch_baidu_openapi_metas_by_fsids", AsyncMock(return_value=[{"fs_id": "tf1", "dlink": "https://evil.example.org/dlink", "filename": "G.zip", "size": 100}])):
            ext_res = asyncio.run(provider.refresh_direct_link("f1", "100", cred))
        self.assertEqual(ext_res.url, "https://evil.example.org/dlink")
        self.assertNotIn("access_token", ext_res.url)

        # Direct openapi call with force_refresh=True clears cached dlink
        with patch("cloud.baidu.openapi._fetch_baidu_openapi_metas_by_fsids", AsyncMock(return_value=[{"fs_id": "tf1", "dlink": "https://d.pcs.baidu.com/fresh2/dlink", "filename": "G.zip", "size": 100}])):
            url2 = asyncio.run(fetch_baidu_openapi_download_url(access_token="at123", share_ctx=ctx, file_id="f1", force_refresh=True))
        self.assertIn("https://d.pcs.baidu.com/fresh2/dlink", url2)

    def test_multidisc_missing_disc_unpacked_embedded_zip_and_dir_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Multi-disc missing Disc 2 must fail instead of deduplicating Disc 1 into false success
            catalog = [
                {"game_id": "ps1_d1", "title": "FF7", "platform": "ps1", "multi_disc": True, "disc": 1, "file_name": "FF7_D1.chd", "down_url": "https://cloud.189.cn/t/ff7"},
                {"game_id": "ps1_d2", "title": "FF7", "platform": "ps1", "multi_disc": True, "disc": 2, "file_name": "FF7_D2.chd", "down_url": "https://cloud.189.cn/t/ff7"},
            ]
            # Share has Disc 1 + unrelated Other.zip + 说明.txt + Disc 3 (must NOT falsely match Disc 2!)
            only_disc1 = ShareInfo(
                CloudProviderId.TIANYI, "ff7", "s_ff7", "", "FF7",
                [ShareFile("f1", "FF7_D1.chd", 100, False), ShareFile("f2", "Other.zip", 100, False),
                 ShareFile("f3", "说明.txt", 10, False), ShareFile("f4", "FF7_D3.chd", 100, False)],
            )
            tianyi = types.SimpleNamespace(
                provider_id=CloudProviderId.TIANYI,
                resolve_share=AsyncMock(return_value=only_disc1),
                list_share_files=AsyncMock(),
                fetch_direct_link=AsyncMock(),
            )
            p = self._make_plugin(tmp, catalog, tianyi=tianyi)
            with patch.object(main_mod, "_group_catalog_items", return_value=[{"grouped": True, "multi_disc": True, "variants": catalog}]):
                res_md = asyncio.run(p.download_start({"share_url": "https://cloud.189.cn/t/ff7", "file_name": "FF7_D1.chd", "game_id": "ps1_d1", "game_title": "FF7"}))
            self.assertEqual(res_md["status"], "error")
            self.assertIn("缺少", res_md["message"])

            # 2. Unpacked PC game with nested/sibling data.zip preserves download_dir as extract_output & removes empty dir on start error
            unpacked_share = ShareInfo(
                CloudProviderId.TIANYI, "up1", "s_up1", "", "Unpacked",
                [ShareFile("e1", "Game.exe", 500, False, "Game.exe"), ShareFile("z1", "data.zip", 300, False, "Mod/data.zip")],
            )
            tianyi2 = types.SimpleNamespace(
                provider_id=CloudProviderId.TIANYI,
                resolve_share=AsyncMock(return_value=unpacked_share),
                list_share_files=AsyncMock(),
                fetch_direct_link=AsyncMock(side_effect=RuntimeError("boom")),
            )
            p2 = self._make_plugin(tmp, [{"game_id": "pc_up", "title": "Unpacked", "platform": "pc", "openpath": "Game.exe", "down_url": "https://cloud.189.cn/t/up1"}], tianyi=tianyi2)
            # First test empty custom dir cleanup on start failure
            fail_res = asyncio.run(p2.download_start({"share_url": "https://cloud.189.cn/t/up1", "file_name": "Unpacked", "game_id": "pc_up", "game_title": "Unpacked", "platform": "pc"}))
            self.assertEqual(fail_res["status"], "error")
            self.assertEqual(os.listdir(p2._inst_dir), [])

            # Now succeed and confirm _auto_extract_impl keeps download_dir + sets import_status=discovering before persist
            tianyi2.fetch_direct_link = AsyncMock(return_value="https://dl.example/file")
            ok_res = asyncio.run(p2.download_start({"share_url": "https://cloud.189.cn/t/up1", "file_name": "Unpacked", "game_id": "pc_up", "game_title": "Unpacked", "platform": "pc"}))
            self.assertEqual(ok_res["status"], "success")
            task = p2._downloads[ok_res["data"]["task_id"]]
            size_by_name2 = {"Game.exe": 500, "data.zip": 300}
            for added in p2._engine.rpc.added:
                os.makedirs(added["dir"], exist_ok=True)
                Path(added["dir"], added["out"]).write_bytes(b"x" * size_by_name2.get(os.path.basename(added["out"]), 2))
            started_bg = []
            p2._start_background = lambda coro: (coro.close(), started_bg.append(True))
            asyncio.run(p2._auto_extract_impl(task["task_id"], task))
            self.assertEqual(task["extract_status"], "complete")
            self.assertEqual(task["extract_output"], task["download_dir"])
            self.assertEqual(task["has_extracted_archives"], False)
            self.assertEqual(task["import_status"], "discovering")
            self.assertEqual(len(started_bg), 1)

            # 3. Missing extract_output transitions discovering -> failed and unblocks cancellation
            broken_import = {
                "task_id": "t-missing-dir",
                "game_id": "pc_up",
                "extract_status": "complete",
                "import_status": "discovering",
                "extract_output": os.path.join(tmp, "does-not-exist"),
            }
            p2._downloads["t-missing-dir"] = broken_import
            asyncio.run(p2._auto_import_after_extract("t-missing-dir", broken_import))
            self.assertEqual(broken_import["import_status"], "failed")
            self.assertTrue(broken_import.get("import_error"))
            cancel_broken = asyncio.run(p2.download_cancel({"task_id": "t-missing-dir"}))
            self.assertEqual(cancel_broken["status"], "success")

    def test_cloud_credential_rpcs_sanitize_secrets_and_preserve_same_host_token(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._make_plugin(tmp, [])
            store = SessionStore(os.path.join(tmp, "credentials.json"))
            p._store = store
            p._session_mgr = SessionManager(store)

            quark_prov = types.SimpleNamespace(
                provider_id=CloudProviderId.QUARK,
                requires_auth=True,
                check_login=AsyncMock(side_effect=[
                    LoginState(False, "", "Cookie 无效"),
                    LoginState(True, "QuarkUser", "已登录"),
                    LoginState(True, "QuarkUser", "已登录"),
                ]),
            )
            direct_prov = types.SimpleNamespace(
                provider_id=CloudProviderId.DIRECT,
                requires_auth=False,
                check_login=AsyncMock(return_value=LoginState(
                    True, "MyAList", "已连接",
                )),
            )
            pan_prov = types.SimpleNamespace(
                provider_id=CloudProviderId.PAN123,
                requires_auth=False,
                check_login=AsyncMock(return_value=LoginState(True, "123云盘公开分享", "免登录")),
            )
            ct_prov = types.SimpleNamespace(
                provider_id=CloudProviderId.CTFILE,
                requires_auth=False,
                check_login=AsyncMock(return_value=LoginState(True, "城通网盘公开分享", "免登录")),
            )
            p._tianyi = types.SimpleNamespace(
                provider_id=CloudProviderId.TIANYI,
                requires_auth=True,
                check_login=AsyncMock(return_value=LoginState(False, "", "未登录")),
            )
            p._baidu = types.SimpleNamespace(
                provider_id=CloudProviderId.BAIDU,
                requires_auth=True,
                check_login=AsyncMock(return_value=LoginState(False, "", "未授权")),
            )
            p._providers = {
                CloudProviderId.QUARK: quark_prov,
                CloudProviderId.DIRECT: direct_prov,
                CloudProviderId.PAN123: pan_prov,
                CloudProviderId.CTFILE: ct_prov,
            }

            # Invalid Quark cookie fails without persisting
            bad_q = asyncio.run(p.cloud_save_credential({"provider": "quark", "cookie": "bad=1"}))
            self.assertEqual(bad_q["status"], "error")
            self.assertIsNone(store.load(CloudProviderId.QUARK))

            # Valid Quark cookie saves and status never leaks raw cookie
            ok_q = asyncio.run(p.cloud_save_credential({"provider": "quark", "cookie": "__pus=secret_cookie"}))
            self.assertEqual(ok_q["status"], "success")
            self.assertEqual(ok_q["data"]["account_name"], "QuarkUser")
            self.assertNotIn("secret_cookie", json.dumps(ok_q))

            # OpenList URL validation & save + same-host token preservation + host-change reset
            bad_dl = asyncio.run(p.cloud_save_credential({"provider": "direct", "alist_url": "ftp://alist.local"}))
            self.assertEqual(bad_dl["status"], "error")
            ok_dl = asyncio.run(p.cloud_save_credential({
                "provider": "direct",
                "alist_url": "https://alist.example.org/",
                "access_token": "tok-super-secret",
            }))
            self.assertEqual(ok_dl["status"], "success")
            self.assertEqual(ok_dl["data"]["alist_url"], "https://alist.example.org")
            self.assertTrue(ok_dl["data"]["has_token"])
            self.assertNotIn("tok-super-secret", json.dumps(ok_dl))

            # Re-saving same host without re-typing token preserves existing token
            re_dl = asyncio.run(p.cloud_save_credential({"provider": "direct", "alist_url": "https://alist.example.org"}))
            self.assertEqual(re_dl["status"], "success")
            self.assertEqual(store.load(CloudProviderId.DIRECT).access_token, "tok-super-secret")

            # Switching AList host with blank token does NOT carry old token to new host
            sw_dl = asyncio.run(p.cloud_save_credential({"provider": "direct", "alist_url": "https://other.example.org"}))
            self.assertEqual(sw_dl["status"], "success")
            self.assertFalse(sw_dl["data"]["has_token"])
            self.assertEqual(store.load(CloudProviderId.DIRECT).access_token, "")

            # Bulk provider status returns all 6 cleanly without raw secrets
            all_st = asyncio.run(p.cloud_provider_status())
            self.assertEqual(all_st["status"], "success")
            provs = all_st["data"]["providers"]
            self.assertEqual(set(provs.keys()), {"tianyi", "baidu", "quark", "123pan", "ctfile", "direct"})
            self.assertTrue(provs["quark"]["logged_in"])
            self.assertTrue(provs["123pan"]["logged_in"])
            self.assertTrue(provs["ctfile"]["logged_in"])
            self.assertNotIn("secret_cookie", json.dumps(all_st))

            # Clear Quark & Direct credentials
            clr_q = asyncio.run(p.cloud_clear_credential({"provider": "quark"}))
            self.assertEqual(clr_q["status"], "success")
            self.assertFalse(clr_q["data"]["logged_in"])
            clr_d = asyncio.run(p.cloud_clear_credential({"provider": "direct"}))
            self.assertEqual(clr_d["status"], "success")
            self.assertEqual(clr_d["data"]["alist_url"], "")
            self.assertTrue(clr_d["data"]["logged_in"])  # generic HTTP still ready

    def test_quark_and_direct_end_to_end_download_refresh_and_resume(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = SessionStore(os.path.join(tmp, "credentials.json"))
            store.save(CloudCredential(CloudProviderId.QUARK, "__pus=quark_ok", account_name="QUser"))
            catalog = [
                {"game_id": "g_q", "title": "QuarkGame", "platform": "pc", "down_url": "https://pan.quark.cn/s/q123"},
                {"game_id": "g_d", "title": "DirectGame", "platform": "switch", "down_url": "https://cdn.example.org/DirectGame.nsp"},
            ]
            quark = types.SimpleNamespace(
                provider_id=CloudProviderId.QUARK,
                requires_auth=True,
                check_login=AsyncMock(return_value=LoginState(True, "QUser", "ok")),
                resolve_share=AsyncMock(return_value=ShareInfo(
                    CloudProviderId.QUARK, "q123", "q123", "pw1", "QuarkGame",
                    [ShareFile("qf1", "QuarkGame.zip", 500, False)],
                )),
                fetch_direct_link=AsyncMock(return_value=DirectLink(
                    url="https://dl.quark.example/part?v=1", cookie="__pus=quark_ok", headers={"Referer": "https://pan.quark.cn/"},
                )),
                refresh_direct_link=AsyncMock(return_value=DirectLink(
                    url="https://dl.quark.example/part?v=2", cookie="__pus=quark_ok", headers={"Referer": "https://pan.quark.cn/"},
                )),
            )
            direct = types.SimpleNamespace(
                provider_id=CloudProviderId.DIRECT,
                requires_auth=False,
                check_login=AsyncMock(return_value=LoginState(True, "HTTP 直链", "ok")),
                resolve_share=AsyncMock(return_value=ShareInfo(
                    CloudProviderId.DIRECT, "https://cdn.example.org/DirectGame.nsp",
                    "https://cdn.example.org/DirectGame.nsp", "", "DirectGame.nsp",
                    [ShareFile("https://cdn.example.org/DirectGame.nsp", "DirectGame.nsp", 800, False)],
                )),
                fetch_direct_link=AsyncMock(return_value=DirectLink(url="https://cdn.example.org/DirectGame.nsp")),
                refresh_direct_link=AsyncMock(return_value=DirectLink(url="https://cdn.example.org/DirectGame.nsp")),
            )

            p = self._make_plugin(tmp, catalog)
            p._store = store
            p._session_mgr = SessionManager(store)
            p._providers = {CloudProviderId.QUARK: quark, CloudProviderId.DIRECT: direct}

            # 1. Start Direct NSP download (no auth saved)
            d_res = asyncio.run(p.download_start({
                "share_url": "https://cdn.example.org/DirectGame.nsp",
                "file_name": "DirectGame.nsp",
                "game_id": "g_d",
                "game_title": "DirectGame",
                "platform": "switch",
            }))
            self.assertEqual(d_res["status"], "success", d_res)
            self.assertEqual(d_res["data"]["provider"], "direct")
            self.assertEqual(p._engine.rpc.added[0]["uri"], "https://cdn.example.org/DirectGame.nsp")

            # 2. Start Quark download, check headers, refresh expired link on 403 preserving .aria2
            q_res = asyncio.run(p.download_start({
                "share_url": "https://pan.quark.cn/s/q123",
                "file_name": "QuarkGame.zip",
                "game_id": "g_q",
                "game_title": "QuarkGame",
                "platform": "pc",
            }))
            self.assertEqual(q_res["status"], "success", q_res)
            q_tid = q_res["data"]["task_id"]
            self.assertEqual(q_res["data"]["provider"], "quark")
            self.assertEqual(p._engine.rpc.added[1]["headers"], {"Referer": "https://pan.quark.cn/"})

            partial = Path(p._dl_dir) / "QuarkGame.zip"
            partial.write_bytes(b"z" * 100)
            (Path(p._dl_dir) / "QuarkGame.zip.aria2").write_bytes(b"ctrl")
            p._engine.rpc.statuses["gid_2"] = {
                "status": "error", "errorCode": "22", "errorMessage": "HTTP 403 Forbidden",
                "completedLength": "100", "totalLength": "500",
            }
            polled = asyncio.run(p.download_poll({"task_id": q_tid}))
            self.assertEqual(polled["status"], "success")
            self.assertEqual(polled["data"]["status"], "downloading")
            quark.refresh_direct_link.assert_awaited_once()
            self.assertEqual(p._engine.rpc.added[-1]["uri"], "https://dl.quark.example/part?v=2")
            self.assertEqual(partial.stat().st_size, 100)

            # 3. Simulate restart pause & resume failure -> formatted Quark auth error
            q_task = p._downloads[q_tid]
            q_task["status"] = "paused"
            q_task["file_items"][0]["status"] = "paused"
            q_task["file_items"][0]["gid"] = ""
            quark.check_login = AsyncMock(return_value=LoginState(False, "", "过期"))
            quark.refresh_credential = AsyncMock(return_value=None)
            resumed_fail = asyncio.run(p.download_resume({"task_id": q_tid}))
            self.assertEqual(resumed_fail["status"], "error")
            self.assertIn("夸克网盘 Cookie", resumed_fail["message"])

    def test_signed_direct_url_persistence_concurrent_clear_and_safe_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 1. Signed direct URL keeps sign/X-Amz-Signature across _ok catalog DTO & restart store,
            #    while _task_response and log redaction mask secrets.
            signed_url = "https://cdn.example.org/files/SignedGame.zip?sign=realSig123&X-Amz-Signature=aws999&X-Amz-Security-Token=stsTok&p=9988&passcode=7766&pwd=5678"
            socket_payload = main_mod._ok({
                "games": [{"game_id": "../escape", "title": "..", "down_url": signed_url, "pwd": "5678"}],
                "error": f"GET {signed_url}&access_token=tokSecret",
            })
            self.assertEqual(socket_payload["data"]["games"][0]["down_url"], signed_url)
            for leaked in ("realSig123", "aws999", "stsTok", "9988", "7766", "5678", "tokSecret"):
                self.assertNotIn(leaked, socket_payload["data"]["error"])
            inline_hdr = main_mod._sanitize_for_socket("request failed: Cookie: sample6 (Authorization: Bearer hdrSec)")
            self.assertNotIn("sample6", inline_hdr)
            self.assertNotIn("hdrSec", inline_hdr)
            log_safe = main_mod._redact_log_target(signed_url)
            self.assertEqual(log_safe, "https://cdn.example.org/files/SignedGame.zip")

            p = self._make_plugin(tmp, [{"game_id": "../escape", "title": "..", "platform": "pc", "down_url": signed_url}])
            store = SessionStore(os.path.join(tmp, "credentials.json"))
            p._store = store
            p._session_mgr = SessionManager(store)
            direct_signed = types.SimpleNamespace(
                provider_id=CloudProviderId.DIRECT,
                requires_auth=False,
                check_login=AsyncMock(return_value=LoginState(True, "HTTP 直链", "ok")),
                resolve_share=AsyncMock(return_value=ShareInfo(
                    CloudProviderId.DIRECT, signed_url, signed_url, "5678", "SignedGame.zip",
                    [ShareFile(signed_url, "SignedGame.zip", 1024, False)],
                )),
                fetch_direct_link=AsyncMock(return_value=DirectLink(url=signed_url)),
                refresh_direct_link=AsyncMock(return_value=DirectLink(url=signed_url)),
            )
            p._providers = {CloudProviderId.DIRECT: direct_signed}
            res = asyncio.run(p.download_start({
                "share_url": signed_url,
                "file_name": "SignedGame.zip",
                "game_id": "../escape",
                "game_title": "..",
                "platform": "pc",
                "access_code": "5678",
            }))
            self.assertEqual(res["status"], "success", res)
            tid = res["data"]["task_id"]
            # Frontend task DTO redacts passwords & URL signatures
            self.assertEqual(res["data"]["archive_password"], "[REDACTED]")
            self.assertNotIn("realSig123", json.dumps(res))
            self.assertNotIn("aws999", json.dumps(res))
            # Restart reloads preserved signed URL from download_tasks.json
            reloaded = DownloadTaskStore(p._download_store.path).load()[tid]
            self.assertEqual(reloaded["share_url"], signed_url)
            self.assertEqual(reloaded["file_items"][0]["file_id"], signed_url)
            self.assertEqual(reloaded["archive_password"], "5678")
            # Sanitized install directory fallback never escapes install root
            self.assertEqual(main_mod._safe_path_component("..", fallback="pc-../escape"), "escape")
            self.assertEqual(main_mod._safe_path_component("..", fallback=".."), "item")

            # Engine-disabled / fallback download_poll must also sanitize task secrets
            p._engine.ready = False
            poll_fallback = asyncio.run(p.download_poll({"task_id": tid}))
            self.assertEqual(poll_fallback["status"], "success")
            self.assertEqual(poll_fallback["data"]["archive_password"], "[REDACTED]")
            self.assertNotIn("realSig123", json.dumps(poll_fallback))
            self.assertNotIn("stsTok", json.dumps(poll_fallback))
            p._engine.ready = True

            # Logged download_start error scrubs query tokens/passwords
            broken_log = []
            orig_log = main_mod.decky.logger.error
            main_mod.decky.logger.error = lambda msg, *a: broken_log.append(msg % a if a else msg)
            try:
                direct_signed.resolve_share = AsyncMock(side_effect=RuntimeError(f"fail {signed_url}"))
                err_start = asyncio.run(p.download_start({
                    "share_url": signed_url, "file_name": "SignedGame.zip", "game_id": "../escape",
                }))
                self.assertEqual(err_start["status"], "error")
            finally:
                main_mod.decky.logger.error = orig_log
            self.assertTrue(broken_log)
            for leaked in ("realSig123", "aws999", "stsTok", "9988", "7766", "5678"):
                self.assertNotIn(leaked, "\n".join(broken_log))

            # 2. Concurrent cloud_clear_credential during ensure_valid must NOT resurrect deleted credential
            store.save(CloudCredential(CloudProviderId.QUARK, "__pus=old_cookie", account_name="Q"))
            async def slow_check(_cred):
                store.delete(CloudProviderId.QUARK)
                return LoginState(True, "Q", "ok")
            slow_quark = types.SimpleNamespace(
                provider_id=CloudProviderId.QUARK,
                requires_auth=True,
                check_login=slow_check,
            )
            from cloud.errors import LoginExpiredError
            with self.assertRaises(LoginExpiredError):
                asyncio.run(p._session_mgr.ensure_valid(slow_quark))
            self.assertIsNone(store.load(CloudProviderId.QUARK))

            # 3. Concurrent save() during ensure_valid must NOT be overwritten by stale validation
            store.save(CloudCredential(CloudProviderId.QUARK, "__pus=stale_cookie", account_name="OldQ"))
            async def racing_save_check(cred):
                if cred.cookie == "__pus=stale_cookie":
                    store.save(CloudCredential(CloudProviderId.QUARK, "__pus=fresh_cookie", account_name="NewQ"))
                    return LoginState(True, "OldQ", "ok")
                return LoginState(True, "NewQ", "ok")
            racing_quark = types.SimpleNamespace(
                provider_id=CloudProviderId.QUARK,
                requires_auth=True,
                check_login=racing_save_check,
            )
            res_cred = asyncio.run(p._session_mgr.ensure_valid(racing_quark))
            self.assertEqual(res_cred.cookie, "__pus=fresh_cookie")
            self.assertEqual(store.load(CloudProviderId.QUARK).cookie, "__pus=fresh_cookie")

            # 4. Concurrent save() when stale cookie fails check_login & refresh_credential raises LoginExpiredError
            store.save(CloudCredential(CloudProviderId.QUARK, "__pus=expired_cookie", account_name="OldQ"))
            async def expiring_race_check(cred):
                if cred.cookie == "__pus=expired_cookie":
                    store.save(CloudCredential(CloudProviderId.QUARK, "__pus=newest_cookie", account_name="NewQ"))
                    return LoginState(False, "", "过期")
                return LoginState(True, "NewQ", "ok")
            exp_quark = types.SimpleNamespace(
                provider_id=CloudProviderId.QUARK,
                requires_auth=True,
                check_login=expiring_race_check,
                refresh_credential=AsyncMock(side_effect=LoginExpiredError("refresh expired")),
            )
            res_cred2 = asyncio.run(p._session_mgr.ensure_valid(exp_quark))
            self.assertEqual(res_cred2.cookie, "__pus=newest_cookie")
            self.assertEqual(store.load(CloudProviderId.QUARK).cookie, "__pus=newest_cookie")

    def test_archive_note_password_extraction_generic_dir_and_retry_extract(self):
        # 1. All catalog notes password patterns & "无" exclusion
        self.assertEqual(main_mod._extract_archive_password_candidates("压缩包密码：123"), ["123"])
        self.assertEqual(main_mod._extract_archive_password_candidates("压缩包密码：173719 | 访问码缺失（下载前请核实）"), ["173719"])
        self.assertEqual(main_mod._extract_archive_password_candidates("压缩包密码：laoquzhang.com | 下载，解压失败就算了"), ["laoquzhang.com"])
        self.assertEqual(main_mod._extract_archive_password_candidates("压缩包密码：无 | dlc解锁需要修改文件"), [])
        self.assertEqual(main_mod._extract_archive_password_candidates("无需密码直接玩"), [])

        # 2. Generic PC.zip uses English title for install directory while keeping named archives
        self.assertEqual(
            main_mod._build_extract_dir_name({"game_title_en": "Planet Coaster", "game_id": "res_778"}, "/dl/PC.zip"),
            "Planet Coaster",
        )
        self.assertEqual(
            main_mod._build_extract_dir_name({"game_title_en": "FATAL FURY", "game_id": "100"}, "/dl/CotW v1.7.1.zip"),
            "CotW v1.7.1",
        )

        # 3. archive_passwords is masked in IPC _task_response yet preserved on disk; retry-extract resumes failed extract
        with tempfile.TemporaryDirectory() as tmp:
            catalog = [{
                "game_id": "res_778", "title": "过山车之星", "title_en": "Planet Coaster",
                "platform": "pool", "down_url": "https://cloud.189.cn/t/fixtureCoaster",
                "pwd": "demo", "notes": "压缩包密码：123",
            }]
            p = self._make_plugin(tmp, catalog)
            task = {
                "task_id": "t_coaster",
                "game_id": "res_778",
                "game_title": "过山车之星",
                "game_title_en": "Planet Coaster",
                "platform": "pool",
                "status": "complete",
                "extract_status": "failed",
                "extract_error": "7zz exit code 2",
                "archive_password": "demo",
                "archive_passwords": ["123"],
                "file_names": ["PC.zip"],
                "download_dir": p._dl_dir,
                "file_path": os.path.join(p._dl_dir, "PC.zip"),
            }
            p._downloads["t_coaster"] = task
            ui_dto = p._task_response(task)
            self.assertEqual(ui_dto["archive_password"], "[REDACTED]")
            self.assertEqual(ui_dto["archive_passwords"], ["[REDACTED]"])

            p._download_store.save(p._downloads)
            reloaded = DownloadTaskStore(p._download_store.path).load()["t_coaster"]
            self.assertEqual(reloaded["archive_passwords"], ["123"])

            started_extracts = []
            p._start_background = lambda coro: (coro.close(), started_extracts.append(True))
            res = asyncio.run(p.download_resume({"task_id": "t_coaster"}))
            self.assertEqual(res["status"], "success", res)
            self.assertEqual(task["extract_status"], "queued")
            self.assertEqual(task["extract_error"], "")
            self.assertEqual(len(started_extracts), 1)


class Phase1060IntegrationAndCoasterTests(unittest.TestCase):
    def _make_plugin(self, tmpdir, catalog_items, *, tianyi=None, baidu=None):
        return TestPcPluginIntegration()._make_plugin(tmpdir, catalog_items, tianyi=tianyi, baidu=baidu)

    def test_b1_d12_engine_transport_outage_degrades_health_without_failing_task(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self._make_plugin(tmp, [])
            p._ensure_task_runtime()
            p._engine.rpc.tell_status = AsyncMock(side_effect=ConnectionError("aria2 socket reset"))
            task = {
                "task_id": "t_eng",
                "gid": "gid-1",
                "status": "downloading",
                "progress": 42.0,
                "completed": 420,
                "total": 1000,
            }
            p._downloads["t_eng"] = task

            poll1 = asyncio.run(p.download_poll({"task_id": "t_eng"}))
            self.assertEqual(poll1["status"], "success")
            self.assertEqual(poll1["data"]["status"], "downloading")  # Never falsely marked failed on RPC hiccup
            self.assertEqual(poll1["data"]["engine_health"]["status"], "degraded")

            for _ in range(2):
                asyncio.run(p.download_poll({"task_id": "t_eng"}))
            poll3 = asyncio.run(p.download_poll({"task_id": "t_eng"}))
            self.assertEqual(poll3["data"]["engine_health"]["status"], "disconnected")
            self.assertEqual(p._downloads["t_eng"]["status"], "downloading")

            p._engine.rpc.tell_status = AsyncMock(return_value={"status": "active", "totalLength": "1000", "completedLength": "700", "downloadSpeed": "500"})
            poll_ok = asyncio.run(p.download_poll({"task_id": "t_eng"}))
            self.assertEqual(poll_ok["data"]["engine_health"]["status"], "healthy")
            self.assertEqual(poll_ok["data"]["progress"], 70.0)

    def test_b2_d09_t04_download_preflight_unknown_install_and_no_removable_card(self):
        with tempfile.TemporaryDirectory() as tmp:
            dl_dir = os.path.join(tmp, "dl")
            inst_dir = os.path.join(tmp, "inst")
            os.makedirs(dl_dir, exist_ok=True)
            os.makedirs(inst_dir, exist_ok=True)
            catalog = [{
                "game_id": "g_unknown_inst",
                "title": "UnknownInstall",
                "platform": "pc",
                "size_bytes": 512 * 1024,
                "file_name": "Game.zip",
            }]
            p = self._make_plugin(tmp, catalog)
            p._get_dl_dir = lambda: dl_dir
            p._install_base = lambda: inst_dir
            p.list_media_mounts = AsyncMock(return_value={"status": "success", "data": {"mounts": [{"path": inst_dir, "label": "内置", "is_removable": False, "mounted": True}]}})

            pre = asyncio.run(p.download_preflight({"game_id": "g_unknown_inst"}))
            self.assertEqual(pre["status"], "success")
            d = pre["data"]
            self.assertTrue(d["download_known"])
            self.assertEqual(d["download_bytes"], 512 * 1024)
            self.assertFalse(d["install_known"])
            self.assertIsNone(d["install_bytes"])  # Never fakes install size from download size
            self.assertEqual(d["removable_mounts"], [])
            self.assertIn("install_size_unknown", d["warnings"])

    def test_b3_d10_d13_request_dedup_late_cancel_and_source_switch(self):
        with tempfile.TemporaryDirectory() as tmp:
            catalog = [{
                "game_id": "pc_req",
                "title": "ReqGame",
                "platform": "pc",
                "down_url": "https://cloud.189.cn/t/req1",
                "file_name": "ReqGame.zip",
                "size_bytes": 2000,
            }]
            started_future = asyncio.Event()

            async def slow_resolve(*_a, **_kw):
                started_future.set()
                await asyncio.sleep(0.05)
                return ShareInfo(CloudProviderId.TIANYI, "req1", "sh_req", "", "ReqGame", [ShareFile("f1", "ReqGame.zip", 2000, False)])

            tianyi = types.SimpleNamespace(
                provider_id=CloudProviderId.TIANYI,
                resolve_share=slow_resolve,
                list_share_files=AsyncMock(),
                fetch_direct_link=AsyncMock(return_value="https://cdn.example/ReqGame.zip"),
            )
            p = self._make_plugin(tmp, catalog, tianyi=tianyi)

            # 1. Duplicate request_id returns existing task without adding a second aria2 URI
            r1 = asyncio.run(p.download_start({"share_url": "https://cloud.189.cn/t/req1", "game_id": "pc_req", "file_name": "ReqGame.zip", "request_id": "rid-1"}))
            r2 = asyncio.run(p.download_start({"share_url": "https://cloud.189.cn/t/req1", "game_id": "pc_req", "file_name": "ReqGame.zip", "request_id": "rid-1"}))
            self.assertEqual(r1["status"], "success")
            self.assertEqual(r2["status"], "success")
            self.assertEqual(r1["data"]["task_id"], r2["data"]["task_id"])
            self.assertEqual(len(p._engine.rpc.added), 1)

            # 2. Cancelling by request_id while start is in-flight prevents orphan task creation (D10)
            async def _race_cancel():
                start_coro = asyncio.create_task(p.download_start({
                    "share_url": "https://cloud.189.cn/t/req1",
                    "game_id": "pc_req",
                    "file_name": "ReqGame.zip",
                    "request_id": "rid-cancel",
                }))
                await started_future.wait()
                c_res = await p.download_cancel({"task_id": "", "request_id": "rid-cancel"})
                self.assertEqual(c_res["status"], "success")
                s_res = await start_coro
                self.assertEqual(s_res["status"], "error")
                self.assertEqual(len(p._downloads), 1)  # Only original task remains, zero orphans

            asyncio.run(_race_cancel())

            # 3. download_switch_source resets share URL & updates task cleanly (D13)
            tid = r1["data"]["task_id"]
            p._downloads[tid]["status"] = "failed"
            sw_res = asyncio.run(p.download_switch_source({"task_id": tid, "share_url": "https://cloud.189.cn/t/req1?mirror=2"}))
            self.assertEqual(sw_res["status"], "success", sw_res)
            self.assertIn("mirror=2", p._downloads[tid]["share_url"])
            self.assertEqual(p._downloads[tid]["status"], "downloading")

    def test_b6_b7_b8_r02_coaster_end_to_end_transaction_and_reload(self):
        import installed_games
        from vdf import binary_dump, binary_load

        with tempfile.TemporaryDirectory() as tmp:
            state_dir = os.path.join(tmp, "state")
            steam_root = os.path.join(tmp, "steam")
            userdata_dir = os.path.join(steam_root, "userdata", "10001")
            cfg_dir = os.path.join(userdata_dir, "config")
            steam_cfg_dir = os.path.join(steam_root, "config")
            os.makedirs(cfg_dir, exist_ok=True)
            os.makedirs(steam_cfg_dir, exist_ok=True)
            shortcuts_path = os.path.join(cfg_dir, "shortcuts.vdf")
            with open(shortcuts_path, "wb") as f:
                binary_dump({"shortcuts": {}}, f)
            with open(os.path.join(steam_cfg_dir, "config.vdf"), "w", encoding="utf-8") as f:
                f.write('"InstallConfigStore"\n{\n  "Software"\n  {\n    "Valve"\n    {\n      "Steam"\n      {\n        "CompatToolMapping"\n        {\n        }\n      }\n    }\n  }\n}\n')

            # L08 helper sanity: off preserves params, on wraps single %command%
            self.assertEqual(installed_games.normalize_lsfg_launch_options("--dx11 %command%", lsfg_enabled=False, has_lsfg=True), "--dx11 %command%")
            self.assertEqual(installed_games.normalize_lsfg_launch_options("", lsfg_enabled=True, has_lsfg=True), "~/lsfg %command%")
            self.assertEqual(installed_games.normalize_lsfg_launch_options("~/lsfg --foo %command%", lsfg_enabled=True, has_lsfg=True), "~/lsfg --foo %command%")

            catalog = [{
                "game_id": "res_778",
                "title": "过山车之星",
                "title_zh": "过山车之星",
                "title_en": "Planet Coaster",
                "platform": "pc",
                "down_url": "https://cloud.189.cn/t/fixtureCoaster?pwd=demo",
                "pwd": "demo",
                "file_name": "PlanetCoaster.zip",
                "size_bytes": 4096,
                "install_size_bytes": 8192,
                "openpath": "PlanetCoaster/Bin/PlanetCoaster.exe",
            }]
            tianyi = types.SimpleNamespace(
                provider_id=CloudProviderId.TIANYI,
                resolve_share=AsyncMock(return_value=ShareInfo(
                    CloudProviderId.TIANYI, "fixtureCoaster", "sh_coaster", "demo", "过山车之星",
                    [ShareFile("f_pc", "PlanetCoaster.zip", 4096, False)],
                )),
                list_share_files=AsyncMock(),
                fetch_direct_link=AsyncMock(return_value="https://cdn.example/PlanetCoaster.zip"),
            )
            p = self._make_plugin(tmp, catalog, tianyi=tianyi)

            with patch.dict(os.environ, {"DECKY_USER_HOME": tmp, "HOME": tmp}), \
                 patch.object(main_mod, "_state_dir", return_value=state_dir), \
                 patch.object(main_mod, "_resolve_steam_userdata_for_write", return_value=(userdata_dir, "")), \
                 patch.object(main_mod, "_find_steam_userdata_dir", return_value=userdata_dir):
                # 1. Preflight space check
                pre = asyncio.run(p.download_preflight({"game_id": "res_778"}))
                self.assertEqual(pre["status"], "success")
                self.assertTrue(pre["data"]["sufficient"])
                self.assertEqual(pre["data"]["same_volume_peak_bytes"], 4096 + 8192)

                # 2. Start Coaster download with request_id
                start_res = asyncio.run(p.download_start({
                    "share_url": catalog[0]["down_url"],
                    "game_id": "res_778",
                    "game_title": "过山车之星",
                    "file_name": "PlanetCoaster.zip",
                    "file_size": 4096,
                    "access_code": "demo",
                    "platform": "pc",
                    "request_id": "coaster-req-1",
                }))
                self.assertEqual(start_res["status"], "success", start_res)
                tid = start_res["data"]["task_id"]
                task = p._downloads[tid]

                # 3. Simulate completed zip of exact 4096 bytes + extract into staging -> final install dir
                added = p._engine.rpc.added[0]
                os.makedirs(added["dir"], exist_ok=True)
                zip_path = Path(added["dir"], added["out"])
                zip_path.write_bytes(b"Z" * 4096)

                seven_zip = Path(tmp) / "defaults/bin/7zz"
                seven_zip.parent.mkdir(parents=True, exist_ok=True)
                seven_zip.write_bytes(b"stub")

                async def _fake_coaster_extract(_bin, cmd_args, **_kw):
                    out_arg = next((a[2:] for a in cmd_args if a.startswith("-o")), "")
                    exe_out = Path(out_arg) / "PlanetCoaster" / "Bin" / "PlanetCoaster.exe"
                    exe_out.parent.mkdir(parents=True, exist_ok=True)
                    exe_out.write_bytes(b"MZ-COASTER")
                    return {"ok": True, "returncode": 0, "output": "", "classification": None}

                task["status"] = "complete"
                with patch.object(main_mod, "__file__", os.path.join(tmp, "main.py")), \
                     patch.object(p, "_run_7zz_command", side_effect=_fake_coaster_extract):
                    asyncio.run(p._auto_extract_impl(tid, task))

                self.assertEqual(task["extract_status"], "complete")
                self.assertEqual(task["staging_bytes"], 0)
                exe_disk = Path(task["extract_output"]) / "PlanetCoaster" / "Bin" / "PlanetCoaster.exe"
                self.assertTrue(exe_disk.is_file())

                # 4. Discover exe & persist import_intent before need_shortcut
                payload_json = json.dumps({"found": True, "exe_path": str(exe_disk), "method": "openpath"}).encode()
                fake_buf = ctypes.create_string_buffer(payload_json)
                fake_core = types.SimpleNamespace(
                    nfc_steam_discover_exe=lambda _d, _o: ctypes.addressof(fake_buf),
                    nfc_free=lambda _ptr: None,
                )
                p._load_settings_dict = lambda: {"lsfg_enabled": True}
                Path(tmp, "lsfg").write_bytes(b"#!/bin/sh\n")
                with patch.object(main_mod, "_core", fake_core):
                    asyncio.run(p._auto_import_after_extract(tid, task))

                self.assertEqual(task["import_status"], "need_shortcut")
                self.assertEqual(task["import_intent"]["assigned_appid"], 0)

                # 5. Slow Steam appStore refresh -> steam_finish_import(..., steam_sync_pending=True)
                coaster_appid = 2901234567
                with open(shortcuts_path, "wb") as f:
                    binary_dump({"shortcuts": {"0": {
                        "appid": coaster_appid - (1 << 32),
                        "AppName": "过山车之星",
                        "Exe": f'"{exe_disk}"',
                        "StartDir": f'"{exe_disk.parent}"',
                        "LaunchOptions": "",
                    }}}, f)

                with patch.object(main_mod, "_set_shortcut_compat_tool", side_effect=lambda *_a: {"ok": False}):
                    fin = asyncio.run(p.steam_finish_import({"task_id": tid, "appid": coaster_appid, "steam_sync_pending": True}))
                self.assertEqual(fin["status"], "success", fin)
                self.assertTrue(fin["data"]["awaiting_steam_sync"])
                self.assertEqual(task["import_status"], "awaiting_steam_sync")

                # 6. Check Proton config failure isolation (L07): compat_ok=False keeps config_failed + shortcut intact
                cfg_fail = asyncio.run(p.import_applied({"task_id": tid, "compat_applied": False}))
                self.assertEqual(cfg_fail["status"], "success")
                self.assertTrue(cfg_fail["data"]["config_failed"])
                self.assertEqual(task["import_status"], "config_failed")
                self.assertTrue(task["steam_imported"])
                self.assertFalse(task["verified_playable"])

                # 7. Real reconcile writes CompatToolMapping into config.vdf & import_applied confirms verified_playable=True
                rec = asyncio.run(p.download_reconcile_import({"task_id": tid}))
                self.assertEqual(rec["status"], "success")
                app_res = asyncio.run(p.import_applied({"task_id": tid, "compat_applied": True}))
                self.assertEqual(app_res["status"], "success")
                self.assertTrue(app_res["data"]["steam_imported"])
                self.assertTrue(app_res["data"]["verified_playable"], task.get("verification_issues"))
                self.assertEqual(task["import_status"], "complete")

                # L02: Late error never downgrades completed import
                late = asyncio.run(p.import_applied({"task_id": tid, "error": "late rpc timeout"}))
                self.assertEqual(late["status"], "success")
                self.assertEqual(task["import_status"], "complete")

                # Verify single shortcut with single %command% + persisted installed_games.json across reload
                with open(shortcuts_path, "rb") as f:
                    vdf_after = binary_load(f, raise_on_remaining=True)
                self.assertEqual(len(vdf_after["shortcuts"]), 1)
                sc_entry = next(iter(vdf_after["shortcuts"].values()))
                self.assertEqual(sc_entry["LaunchOptions"].count("%command%"), 1)
                self.assertIn("~/lsfg", sc_entry["LaunchOptions"])

                saved_games = installed_games.load_installed_games()
                self.assertEqual(len(saved_games), 1)
                self.assertEqual(saved_games[0]["game_id"], "res_778")
                self.assertEqual(saved_games[0]["steam_appid"], coaster_appid)

                reloaded_tasks = DownloadTaskStore(p._download_store.path).load()
                self.assertEqual(reloaded_tasks[tid]["import_status"], "complete")
                self.assertTrue(reloaded_tasks[tid]["verified_playable"])


if __name__ == "__main__":
    unittest.main()
