"""Offline v0.5.1 cover resolution tests. No live network."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import quote

from aiohttp.test_utils import make_mocked_request
from yarl import URL

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "py_modules"))

import cover_resolver
import installed_games
from cover_resolver import CoverResolver, clean_title_candidates, find_steam_grid_file, rewrite_legacy_cover_urls
from tianyi_http import TianyiHttpRoutes, _COVER_DISK_MAX_BYTES, _validate_cover_url

JPEG = b"\xff\xd8\xffcover"


def load_plugin():
    spec = importlib.util.spec_from_file_location("v051_cover_plugin", ROOT / "main.py")
    module = importlib.util.module_from_spec(spec)
    decky = SimpleNamespace(logger=logging.getLogger("test.v051"))
    with patch.dict(sys.modules, {"decky": decky}), patch("ctypes.CDLL", side_effect=OSError):
        spec.loader.exec_module(module)
    return module


class JsonResponse:
    def __init__(self, status, payload):
        self.status = status
        self._raw = json.dumps(payload).encode()

    async def read(self):
        return self._raw

    async def json(self, content_type=None):
        return json.loads(self._raw)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class ImageResponse:
    def __init__(self, status, content_type, body):
        self.status = status
        self.content_type = content_type
        self.content_length = len(body)
        self.headers = {}
        self.content = self
        self.body = body

    async def iter_chunked(self, size):
        for offset in range(0, len(self.body), size):
            yield self.body[offset:offset + size]

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class ScriptedSession:
    def __init__(self):
        self.calls = []

    def get(self, url, **_kwargs):
        text = str(url)
        self.calls.append(text)
        if text.endswith("/HK.zh.json"):
            return JsonResponse(200, {"0100": {"name": "塞尔达传说 旷野之息", "iconUrl": "cafebabehash"}})
        if text.endswith("/US.en.json"):
            return JsonResponse(200, {"0100": {"name": "The Legend of Zelda Breath of the Wild", "iconUrl": "https://img-eshop.cdn.nintendo.net/i/cafebabehash.jpg"}})
        if text.endswith("/git/trees/master"):
            return JsonResponse(200, {"tree": [{"path": "Named_Boxarts", "type": "tree", "sha": "boxsha"}]})
        if text.endswith("/git/trees/boxsha"):
            return JsonResponse(200, {"tree": [
                {"path": "Metroid Fusion (Japan).png", "type": "blob"},
                {"path": "Metroid Fusion (USA).png", "type": "blob"},
                {"path": "readme.txt", "type": "blob"},
            ]})
        if "store.steampowered.com/api/storesearch" in text and "Portal" in text:
            return JsonResponse(200, {"items": [{
                "id": 620,
                "name": "Portal 2",
                "tiny_image": "https://shared.akamai.steamstatic.com/steamcommunity/public/images/apps/620/capsule.jpg",
            }]})
        if "store.steampowered.com/api/storesearch" in text:
            return JsonResponse(200, {"items": []})
        return JsonResponse(404, {})


class CoverResolverTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "home"
        self.state = self.home / ".local" / "share" / "NewFreedeck"
        self.state.mkdir(parents=True)
        self.env = patch.dict(os.environ, {"DECKY_USER_HOME": str(self.home), "HOME": str(self.home)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self._tmp.cleanup()

    def test_clean_title_candidates_strips_editions_brackets_and_width(self):
        mixed = clean_title_candidates(
            "塞尔达传说：王国之泪 数字豪华版 / The Legend of Zelda: Tears of the Kingdom Digital Deluxe Edition",
        )
        self.assertEqual(mixed[:4], [
            "塞尔达传说:王国之泪",
            "The Legend of Zelda: Tears of the Kingdom",
            "塞尔达传说",
            "The Legend of Zelda",
        ])
        self.assertFalse(any("豪华" in item or "Deluxe" in item for item in mixed))
        wide = clean_title_candidates("最终幻想７ [汉化] (v1.0)", "Final Fantasy VII Remastered")
        self.assertIn("最终幻想7", wide)
        self.assertNotIn("最终幻想７", wide)
        self.assertIn("Final Fantasy VII", wide)
        self.assertIn("PORTAL2", clean_title_candidates("ＰＯＲＴＡＬ２ 豪华版"))
        self.assertEqual(clean_title_candidates("Metal Gear (USA)", "Metal Gear (USA)"), ["Metal Gear"])

    def test_rewrite_legacy_cover_urls_fixes_libretro_and_steam_mirrors(self):
        libretro = rewrite_legacy_cover_urls(
            "https://thumbnails.libretro.com/Nintendo%20-%20Game%20Boy%20Advance/Named_Boxarts/Metroid%20Fusion.webp",
        )
        self.assertIn(
            "https://thumbnails.libretro.com/Nintendo%20-%20Game%20Boy%20Advance/Named_Boxarts/Metroid%20Fusion.png",
            libretro,
        )
        self.assertIn(
            "https://raw.githubusercontent.com/libretro-thumbnails/Nintendo_-_Game_Boy_Advance/master/Named_Boxarts/Metroid%20Fusion.png",
            libretro,
        )
        original = "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/620/library_600x900.jpg"
        mirrors = rewrite_legacy_cover_urls(original)
        self.assertEqual(mirrors[0], original)
        for host in (
            "shared.fastly.steamstatic.com",
            "cdn.cloudflare.steamstatic.com",
            "media.st.dl.eccdnx.com",
        ):
            self.assertIn(f"https://{host}/store_item_assets/steam/apps/620/library_600x900.jpg", mirrors)
        header = next(item for item in mirrors if item.endswith("/header.jpg"))
        self.assertLess(mirrors.index(original), mirrors.index(header))
        self.assertEqual(rewrite_legacy_cover_urls("https://panyiwei.xyz/a.jpg"), ["https://panyiwei.xyz/a.jpg"])

    def test_validate_cover_url_allows_new_hosts_and_rejects_ssrf(self):
        self.assertEqual(_COVER_DISK_MAX_BYTES, 300 * 1024 * 1024)
        allowed = (
            "https://switch.cdn.fortheusers.org/icon.png",
            "https://shared.st.dl.eccdnx.com/steam/apps/1/header.jpg",
            "https://cdn.jsdelivr.net/gh/foo/bar.png",
            "https://img-eshop.cdn.nintendo.net/i/abc.jpg",
            "https://raw.githubusercontent.com/libretro-thumbnails/repo/master/Named_Boxarts/a.png",
        )
        for url in allowed:
            self.assertTrue(str(_validate_cover_url(url)).startswith("https://"))
        for url in (
            "http://127.0.0.1/secret",
            "http://169.254.169.254/latest",
            "https://evil.example/a.png",
            "https://panyiwei.xyz:444/a.png",
            "http://thumbnails.libretro.com:8080/a.png",
        ):
            with self.assertRaises(ValueError):
                _validate_cover_url(url)

    def test_find_steam_grid_file_rejects_bad_ids_and_escaping_symlinks(self):
        grid = self.home / ".local" / "share" / "Steam" / "userdata" / "1" / "config" / "grid"
        grid.mkdir(parents=True)
        outside = self.tmp / "outside.jpg"
        outside.write_bytes(JPEG)
        (grid / "55p.jpg").symlink_to(outside)
        good = grid / "77p.jpg"
        good.write_bytes(JPEG)
        self.assertEqual(find_steam_grid_file(77, self.home), good)
        self.assertIsNone(find_steam_grid_file("55", self.home))
        for bad in ("abc", "0", "01", -1, 0, 4294967296):
            self.assertIsNone(find_steam_grid_file(bad, self.home))

    async def test_cover_resolver_matches_switch_libretro_and_steam(self):
        session = ScriptedSession()
        resolver = CoverResolver(self.state, home=self.home)
        with patch("cover_resolver._read_bundled_switch_index", return_value=[]):
            switch_urls, again = await asyncio.gather(
                resolver.resolve_urls(session, title="塞尔达传说 旷野之息 数字豪华版", platform="switch"),
                resolver.resolve_urls(session, title="塞尔达传说 旷野之息 数字豪华版", platform="ns"),
            )
        self.assertEqual(switch_urls, ["https://img-eshop.cdn.nintendo.net/i/cafebabehash.jpg"])
        self.assertEqual(again, switch_urls)
        self.assertEqual(sum(call.endswith("/HK.zh.json") for call in session.calls), 1)
        self.assertTrue((self.state / "cache" / "cover_indexes" / "switch_titles.json").is_file())

        libretro = await resolver.resolve_urls(session, title_en="Metroid Fusion", platform="gba")
        self.assertIn(quote("Metroid Fusion (USA).png", safe="(),.-_'"), libretro[0])
        self.assertNotIn("Japan", libretro[0])
        self.assertIn("Nintendo_-_Game_Boy_Advance", libretro[0])

    async def test_bundled_switch_index_matches_chinese_titles(self):
        session = ScriptedSession()
        resolver = CoverResolver(self.state, home=self.home)
        urls = await resolver.resolve_urls(session, title="塞尔达传说 智慧的再现", platform="switch")
        self.assertTrue(urls and urls[0].startswith("https://img-eshop.cdn.nintendo.net/i/"))
        self.assertEqual(session.calls, [])

        steam = await resolver.resolve_urls(session, title="Portal 2", platform="pc")
        self.assertEqual(steam[0], "https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/620/library_600x900.jpg")
        self.assertIn("https://shared.fastly.steamstatic.com/store_item_assets/steam/apps/620/library_600x900.jpg", steam)
        self.assertTrue(any(item.endswith("/header.jpg") for item in steam))
        self.assertTrue(any(item.endswith("/capsule.jpg") for item in steam))
        before = len(session.calls)
        cached = await resolver.resolve_urls(session, title="Portal 2", platform="pc")
        self.assertEqual(cached[0], steam[0])
        self.assertTrue(any(item.endswith("/header.jpg") for item in cached))
        self.assertEqual(len(session.calls), before)

        missing = await resolver.resolve_urls(session, title="Definitely Missing Cover Zzz", platform="pc")
        self.assertEqual(missing, [])
        after_miss = len(session.calls)
        self.assertEqual(await resolver.resolve_urls(session, title="Definitely Missing Cover Zzz", platform="pc"), [])
        self.assertEqual(len(session.calls), after_miss)

    async def test_repair_installed_covers_writes_grid_and_updates_records(self):
        grid = self.home / ".local" / "share" / "Steam" / "userdata" / "1" / "config" / "grid"
        grid.mkdir(parents=True)
        (grid / "100p.png").write_bytes(JPEG)
        (grid / "300p.jpg").write_bytes(JPEG)
        (grid / "300.jpg").write_bytes(JPEG)
        installed_games.save_installed_games([
            {"game_id": "gba_emulator", "title": "GBA 模拟器", "platform": "gba", "cover_url": "", "steam_appid": 0},
            {"game_id": "local-100", "title": "Already", "platform": "pc", "cover_url": "https://panyiwei.xyz/a.jpg", "steam_appid": 100},
            {"game_id": "local-200", "title": "Portal 2", "platform": "pc", "cover_url": "", "steam_appid": 200},
            {"game_id": "local-300", "title": "Ok", "platform": "pc", "cover_url": "http://127.0.0.1:20065/proxy/steam_grid/300", "steam_appid": 300},
            {"game_id": "local-400", "title": "Definitely Missing Cover Zzz", "platform": "pc", "cover_url": "", "steam_appid": 400},
        ])
        fetched = []

        async def fetch(url):
            fetched.append(url)
            return JPEG, "image/jpeg"

        session = ScriptedSession()

        class FakeClientSession:
            def __init__(self, *args, **kwargs):
                pass

            async def __aenter__(self):
                return session

            async def __aexit__(self, *args):
                return False

        resolver = CoverResolver(self.state, home=self.home)
        with patch.object(cover_resolver.aiohttp, "ClientSession", FakeClientSession):
            stats = await resolver.repair_installed_covers(fetch, home=self.home)
        self.assertEqual(stats, {"total": 5, "already_ok": 1, "repaired": 3, "failed": 1, "updated_records": 3})
        self.assertIn("https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/620/library_600x900.jpg", fetched)
        self.assertIn("https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/620/header.jpg", fetched)
        self.assertEqual((grid / "200p.jpg").read_bytes(), JPEG)
        self.assertEqual((grid / "200.jpg").read_bytes(), JPEG)
        self.assertEqual((grid / "100.jpg").read_bytes(), JPEG)
        saved = {item["game_id"]: item["cover_url"] for item in installed_games.load_installed_games()}
        self.assertEqual(saved["gba_emulator"], "http://127.0.0.1:20065/emulator_icons/gba.webp")
        self.assertEqual(saved["local-100"], "http://127.0.0.1:20065/proxy/steam_grid/100")
        self.assertEqual(saved["local-200"], "http://127.0.0.1:20065/proxy/steam_grid/200")
        self.assertEqual(saved["local-300"], "http://127.0.0.1:20065/proxy/steam_grid/300")
        self.assertEqual(saved["local-400"], "")


class CoverProxyTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.plugin = load_plugin()

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.env = patch.dict(os.environ, {"DECKY_USER_HOME": str(self.home), "HOME": str(self.home)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self._tmp.cleanup()

    def test_proxy_cover_url_never_double_wraps_and_upgrades_placeholders(self):
        proxy = self.plugin.Plugin._proxy_cover_url
        icon = "http://127.0.0.1:20065/emulator_icons/gba.webp"
        grid = "http://127.0.0.1:20065/proxy/steam_grid/42"
        self.assertEqual(proxy(SimpleNamespace(), icon, title="GBA"), icon)
        self.assertEqual(proxy(SimpleNamespace(), grid, title="Game"), grid)
        once = proxy(SimpleNamespace(), "https://panyiwei.xyz/a.jpg", title="Hi", platform="pc", appid=12)
        twice = proxy(SimpleNamespace(), once, title="Hi", platform="pc", appid=12)
        self.assertEqual(once, twice)
        self.assertEqual(once.count("/proxy/cover?"), 1)
        self.assertIn("url=https%3A%2F%2Fpanyiwei.xyz%2Fa.jpg", once)
        self.assertIn("title=Hi", once)
        self.assertIn("platform=pc", once)
        self.assertIn("appid=12", once)
        svg = "data:image/svg+xml;utf8,<svg xmlns='http://www.w3.org/2000/svg'/>"
        upgraded = proxy(SimpleNamespace(), svg, title="塞尔达", title_en="Zelda", platform="switch")
        self.assertNotIn("data:image", upgraded)
        self.assertNotIn("url=", upgraded)
        self.assertIn("title=", upgraded)
        self.assertIn("title_en=", upgraded)
        self.assertEqual(proxy(SimpleNamespace(), svg), svg)
        self.assertEqual(proxy(SimpleNamespace(), ""), "")
        empty = proxy(SimpleNamespace(), "", title="Portal 2", platform="pc")
        self.assertTrue(empty.startswith("http://127.0.0.1:20065/proxy/cover?"))
        self.assertIn("title=Portal%202", empty)
        self.assertNotIn("url=", empty)

    async def test_steam_grid_route_serves_local_file_and_rejects_bad_ids(self):
        grid = self.home / ".local" / "share" / "Steam" / "userdata" / "9" / "config" / "grid"
        grid.mkdir(parents=True)
        (grid / "77p.jpg").write_bytes(JPEG)
        outside = self.tmp / "outside.jpg"
        outside.write_bytes(JPEG)
        (grid / "55p.jpg").symlink_to(outside)
        routes = TianyiHttpRoutes(None)
        ok = await routes._handle_steam_grid(self._grid_request("77"))
        self.assertEqual((ok.status, ok.content_type, ok.body), (200, "image/jpeg", JPEG))
        self.assertEqual(ok.headers["Cache-Control"], "public, max-age=3600")
        for appid in ("0", "01", "abc", "99999999999"):
            self.assertEqual((await routes._handle_steam_grid(self._grid_request(appid))).status, 400)
        self.assertEqual((await routes._handle_steam_grid(self._grid_request("55"))).status, 404)
        self.assertEqual((await routes._handle_steam_grid(self._grid_request("88"))).status, 404)
        via_cover = await routes._handle_cover_proxy(make_mocked_request("GET", str(URL("/proxy/cover").with_query(appid="77"))))
        self.assertEqual(via_cover.body, JPEG)
        await routes.close()

    async def test_proxy_cover_rescues_dead_url_and_serves_disk_cache(self):
        routes = TianyiHttpRoutes(None)
        routes._cover_disk_dir = self.tmp / "covers"
        calls = []

        def get(url, **_kwargs):
            calls.append(str(url))
            if "panyiwei.xyz" in str(url):
                return ImageResponse(404, "text/html", b"missing")
            return ImageResponse(200, "image/jpeg", JPEG)

        routes._cover_session = SimpleNamespace(get=get, close=self._async_close())

        async def fake_resolve(self, session, *, title="", title_en="", platform=""):
            return ["https://shared.akamai.steamstatic.com/store_item_assets/steam/apps/620/library_600x900.jpg"]

        request = make_mocked_request("GET", str(URL("/proxy/cover").with_query(
            url="https://panyiwei.xyz/dead.jpg", title="Portal 2", platform="pc",
        )))
        with patch.object(CoverResolver, "resolve_urls", fake_resolve):
            first = await routes._handle_cover_proxy(request)
        self.assertEqual((first.status, first.body), (200, JPEG))
        self.assertTrue(any("panyiwei.xyz" in call for call in calls))
        self.assertTrue(any("library_600x900.jpg" in call for call in calls))

        cached = TianyiHttpRoutes(None)
        cached._cover_disk_dir = routes._cover_disk_dir
        repeat = await cached._handle_cover_proxy(request)
        self.assertEqual((repeat.status, repeat.body), (200, JPEG))
        self.assertIsNone(cached._cover_session)

        routes._cover_host_failures["panyiwei.xyz"] = (4, 10**12)
        calls.clear()
        backed = make_mocked_request("GET", str(URL("/proxy/cover").with_query(url="https://panyiwei.xyz/other.jpg", title="Portal 2")))
        with patch.object(CoverResolver, "resolve_urls", fake_resolve):
            skipped = await routes._handle_cover_proxy(backed)
        self.assertEqual(skipped.status, 200)
        self.assertFalse(any("panyiwei.xyz" in call for call in calls))

        empty = make_mocked_request("GET", str(URL("/proxy/cover").with_query(title="Portal 2", platform="pc")))
        with patch.object(CoverResolver, "resolve_urls", fake_resolve):
            rescued = await routes._handle_cover_proxy(empty)
        self.assertEqual(rescued.status, 200)
        blocked = await routes._handle_cover_proxy(make_mocked_request(
            "GET", str(URL("/proxy/cover").with_query(url="http://127.0.0.1/secret", title="Portal 2")),
        ))
        self.assertEqual(blocked.status, 400)
        self.assertEqual((await routes._handle_cover_proxy(make_mocked_request("GET", "/proxy/cover"))).status, 400)
        await routes.close()
        await cached.close()

    @staticmethod
    def _grid_request(appid):
        request = make_mocked_request("GET", f"/proxy/steam_grid/{appid}")
        request.match_info["appid"] = appid
        return request

    @staticmethod
    def _async_close():
        async def close():
            return None
        return close
