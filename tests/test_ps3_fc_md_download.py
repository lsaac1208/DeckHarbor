"""Regression tests for PS3 / FC / MD emulator game download, extraction, and import."""

import asyncio
import importlib.util
import logging
import os
from pathlib import Path
import re
import sys
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "py_modules"))

if "decky" not in sys.modules:
    sys.modules["decky"] = types.SimpleNamespace(
        logger=logging.getLogger("test"),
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

spec = importlib.util.spec_from_file_location("plugin_ps3_fc_md_test", ROOT / "main.py")
main_mod = importlib.util.module_from_spec(spec)
with patch("ctypes.CDLL", side_effect=OSError("test isolation")):
    spec.loader.exec_module(main_mod)

from cloud.models import CloudCredential, CloudProviderId, DirectLink, ShareFile, ShareInfo
from cloud.tianyi import resolver as tianyi_resolver


class _FakeRpc:
    def __init__(self):
        self.added = []

    async def add_uri(self, uri, dir_, out):
        gid = f"gid_{len(self.added) + 1}"
        self.added.append((uri, dir_, out))
        return gid


class _FakeEngine:
    def __init__(self):
        self.ready = True
        self.rpc = _FakeRpc()


class _FakeSessionMgr:
    async def ensure_valid(self, _provider):
        return CloudCredential(provider=CloudProviderId.TIANYI, cookie="COOKIE=1")


class TestTianyiResolverFolderList(unittest.TestCase):
    def test_reads_folder_list_and_skips_auto_recurse_on_large_catalog(self):
        """PS3 root share has 194 folders and 0 files; resolver must parse folderList without 194 HTTP calls."""
        folders = [{"id": f"fid_{i}", "name": f"CH{i:03d}"} for i in range(1, 25)]
        calls = []

        async def fake_json_post(_session, _url, _cookie, data=None, **_kw):
            calls.append(dict(data or {}))
            return {
                "res_code": 0,
                "fileListAO": {
                    "count": len(folders),
                    "fileList": [],
                    "folderList": folders,
                },
            }

        with patch.object(tianyi_resolver, "json_post", side_effect=fake_json_post):
            res = asyncio.run(
                tianyi_resolver._list_files(
                    session=None,
                    cookie="c",
                    share_id="sid1",
                    share_code="yeie6rqaQZ3m",
                    access_code="it8h",
                    folder_id="root1",
                )
            )

        self.assertEqual(len(calls), 1, "Must not recursively list >10 subfolders during root resolve")
        self.assertEqual(len(res), len(folders))
        self.assertTrue(all(f.is_directory for f in res))
        self.assertEqual(res[0].name, "CH001")
        self.assertEqual(res[0].path, "CH001")

    def test_small_folder_share_still_auto_recurses(self):
        """Shares with <= 10 folders still expand children cleanly."""
        async def fake_json_post(_session, _url, _cookie, data=None, **_kw):
            fid = (data or {}).get("fileId")
            if fid == "root":
                return {
                    "res_code": 0,
                    "fileListAO": {
                        "count": 1,
                        "fileList": [],
                        "folderList": [{"id": "sub1", "name": "GameDir"}],
                    },
                }
            return {
                "res_code": 0,
                "fileListAO": {
                    "count": 1,
                    "fileList": [{"id": "f1", "name": "game.rar", "size": 1234}],
                    "folderList": [],
                },
            }

        with patch.object(tianyi_resolver, "json_post", side_effect=fake_json_post):
            res = asyncio.run(
                tianyi_resolver._list_files(
                    session=None,
                    cookie="c",
                    share_id="sid1",
                    share_code="code1",
                    folder_id="root",
                )
            )

        self.assertEqual(len(res), 1)
        self.assertFalse(res[0].is_directory)
        self.assertEqual(res[0].name, "game.rar")
        self.assertEqual(res[0].path, "GameDir/game.rar")


class TestPs3FcMdDownloads(unittest.TestCase):
    def _make_plugin(self, catalog_items, tianyi_mock):
        p = object.__new__(main_mod.Plugin)
        p._ok = True
        p._catalog_items = catalog_items
        p._session_mgr = _FakeSessionMgr()
        p._tianyi = tianyi_mock
        p._engine = _FakeEngine()
        p._downloads = {}
        p._dl_dir = tempfile.mkdtemp(prefix="dh_dl_")
        p._get_dl_dir = lambda: p._dl_dir
        p._catalog_item_cover = lambda _item: ""
        return p

    def test_ps3_download_lazily_lists_matched_folder_and_all_parts(self):
        """PS3 download matches folder CH002 and fetches all split archive parts inside it."""
        catalog = [{
            "game_id": "PS3CH002",
            "title": "GT赛车5/Gran Turismo 5",
            "platform": "ps3",
            "down_url": "https://cloud.189.cn/t/yeie6rqaQZ3m",
            "pwd": "it8h",
            "file_name": "CH002",
        }]
        tianyi = types.SimpleNamespace(
            resolve_share=AsyncMock(return_value=ShareInfo(
                provider=CloudProviderId.TIANYI,
                share_code="yeie6rqaQZ3m",
                share_id="12553120299659",
                access_code="it8h",
                title="ps3",
                files=[
                    ShareFile(file_id="f_001", name="CH001", size_bytes=0, is_directory=True, path="CH001"),
                    ShareFile(file_id="f_002", name="CH002", size_bytes=0, is_directory=True, path="CH002"),
                ],
            )),
            list_share_files=AsyncMock(return_value=[
                ShareFile(file_id="p2", name="PS3CH002.part2.rar", size_bytes=200, is_directory=False),
                ShareFile(file_id="p1", name="PS3CH002.part1.rar", size_bytes=300, is_directory=False),
            ]),
            fetch_direct_link=AsyncMock(side_effect=lambda file_id, share_id, credential: types.SimpleNamespace(
                url=f"https://cdn.example/{file_id}"
            )),
        )
        plugin = self._make_plugin(catalog, tianyi)
        res = asyncio.run(plugin.download_start({
            "share_url": "https://cloud.189.cn/t/yeie6rqaQZ3m",
            "file_name": "CH002",
            "game_id": "PS3CH002",
            "game_title": "GT赛车5",
            "access_code": "it8h",
        }))

        self.assertEqual(res["status"], "success", res)
        self.assertEqual(res["data"]["file_names"], ["PS3CH002.part1.rar", "PS3CH002.part2.rar"])
        self.assertEqual(res["data"]["total"], 500)
        tianyi.list_share_files.assert_awaited_once()

    def test_fc_and_md_grouped_variants_not_treated_as_multi_disc_and_match_mb_case(self):
        """FC/MD translation variants (MB in catalog vs Mb in Tianyi) download only the selected variant."""
        catalog = [
            {
                "game_id": "fc_1",
                "title": "敲冰块/Ice Climber",
                "title_zh": "敲冰块",
                "platform": "fc",
                "file_name": "敲冰块(简)[F0REVERD](JP)[ACT](0.18MB).zip",
            },
            {
                "game_id": "fc_2",
                "title": "敲冰块/Ice Climber",
                "title_zh": "敲冰块",
                "platform": "fc",
                "file_name": "敲冰块(简)[NOKOH](JP)[ACT](0.37MB).zip",
            },
        ]
        tianyi = types.SimpleNamespace(
            resolve_share=AsyncMock(return_value=ShareInfo(
                provider=CloudProviderId.TIANYI,
                share_code="3MzqU3YjMn6v",
                share_id="12553120370846",
                access_code="lqe3",
                title="fc",
                files=[
                    ShareFile(file_id="id_1", name="敲冰块(简)[F0REVERD](JP)[ACT](0.18Mb).zip", size_bytes=18263, is_directory=False),
                    ShareFile(file_id="id_2", name="敲冰块(简)[NOKOH](JP)[ACT](0.37Mb).zip", size_bytes=20416, is_directory=False),
                ],
            )),
            fetch_direct_link=AsyncMock(side_effect=lambda file_id, share_id, credential: types.SimpleNamespace(
                url=f"https://cdn.example/{file_id}"
            )),
        )
        plugin = self._make_plugin(catalog, tianyi)
        res = asyncio.run(plugin.download_start({
            "share_url": "https://cloud.189.cn/web/share?code=3MzqU3YjMn6v",
            "file_name": "敲冰块(简)[NOKOH](JP)[ACT](0.37MB).zip",
            "game_id": "fc_2",
            "game_title": "敲冰块",
            "access_code": "lqe3",
        }))

        self.assertEqual(res["status"], "success", res)
        self.assertFalse(res["data"].get("multi_disc", False))
        self.assertEqual(res["data"]["file_names"], ["敲冰块(简)[NOKOH](JP)[ACT](0.37Mb).zip"])
        self.assertEqual(res["data"]["total"], 20416)

    def test_true_multi_disc_matches_case_insensitively(self):
        """True multi-disc games (Disc A + Disc B) still download all discs even with MB/Mb case diff."""
        catalog = [
            {
                "game_id": "ps1_a",
                "title": "北欧女神 Disc A",
                "title_zh": "北欧女神",
                "version": "Disc A",
                "platform": "ps1",
                "file_name": "VP_DiscA(500MB).rar",
            },
            {
                "game_id": "ps1_b",
                "title": "北欧女神 Disc B",
                "title_zh": "北欧女神",
                "version": "Disc B",
                "platform": "ps1",
                "file_name": "VP_DiscB(500MB).rar",
            },
        ]
        tianyi = types.SimpleNamespace(
            resolve_share=AsyncMock(return_value=ShareInfo(
                provider=CloudProviderId.TIANYI,
                share_code="abc",
                share_id="sid",
                access_code="1234",
                title="ps1",
                files=[
                    ShareFile(file_id="fa", name="VP_DiscA(500Mb).rar", size_bytes=100, is_directory=False),
                    ShareFile(file_id="fb", name="VP_DiscB(500Mb).rar", size_bytes=200, is_directory=False),
                ],
            )),
            fetch_direct_link=AsyncMock(side_effect=lambda file_id, share_id, credential: types.SimpleNamespace(
                url=f"https://cdn.example/{file_id}"
            )),
        )
        plugin = self._make_plugin(catalog, tianyi)
        res = asyncio.run(plugin.download_start({
            "share_url": "https://cloud.189.cn/t/abc",
            "file_name": "VP_DiscA(500MB).rar",
            "game_id": "ps1_a",
            "game_title": "北欧女神",
            "access_code": "1234",
        }))

        self.assertEqual(res["status"], "success", res)
        self.assertTrue(res["data"]["multi_disc"])
        self.assertEqual(len(res["data"]["file_names"]), 2)
        self.assertEqual(res["data"]["total"], 300)


class TestSplitDedupAndLsfgLaunchMerge(unittest.TestCase):
    def test_lsfg_prefix_no_double_command_for_ps3_fc_md(self):
        """Emulator launch_opts with env XDG_CONFIG_HOME=... %command% must not produce two %command% tokens."""
        from install_pipeline import emulator_launch_options
        from crt_filter import lsfg_launch_prefix

        for plat, exe, rom in [
            ("ps3", "/home/deck/FreedeckGames/Emulators/ps3/rpcs3.AppImage", "/games/PS3_GAME/USRDIR/EBOOT.BIN"),
            ("fc", "/home/deck/FreedeckGames/Emulators/fc/nestopia.AppImage", "/games/mario.nes"),
            ("md", "/home/deck/FreedeckGames/Emulators/md/blastem64-0.6.2/blastem", "/games/wukong.bin"),
        ]:
            launch_opts = emulator_launch_options(plat, exe, rom)
            prefix = lsfg_launch_prefix(plat)
            if "%command%" in launch_opts:
                clean = prefix.replace("%command%", "").strip()
                merged = launch_opts.replace("%command%", f"{clean} %command%", 1).strip()
            else:
                merged = f"{prefix} {launch_opts}".strip()
            self.assertEqual(merged.count("%command%"), 1, f"{plat}: {merged}")
            self.assertIn("XDG_CONFIG_HOME=", merged)
            self.assertIn("~/lsfg %command%", merged)

    def test_ps3_split_part_rar_dedup_keeps_only_part1(self):
        """Multi-volume .part1.rar..part8.rar should deduplicate to only part1 for 7zz extraction."""
        from install_pipeline import _split_archive_base

        archive_files = [
            "/dl/PS3CH002.part4.rar",
            "/dl/PS3CH002.part2.rar",
            "/dl/PS3CH002.part1.rar",
            "/dl/PS3CH002.part3.rar",
        ]
        archive_names = {os.path.basename(af): af for af in archive_files}
        main_archives = []
        numbered_groups = {}
        for af in archive_files:
            fname = os.path.basename(af)
            base = _split_archive_base(fname)
            if not base:
                main_archives.append(af)
            else:
                main_candidates = [base + ".zip", base + ".7z", base + ".rar", base]
                if not any(mc in archive_names and mc != fname for mc in main_candidates):
                    m_num = re.search(r'(?:\.part(\d+)\.(?:rar|7z|zip)|\.(\d{2,4})|\.[rz](\d{2,4}))$', fname, re.I)
                    part_no = int(next((g for g in m_num.groups() if g), "999999")) if m_num else 999999
                    numbered_groups.setdefault(base.lower(), []).append((part_no, fname.lower(), af))
        for _gbase, _parts in numbered_groups.items():
            _parts.sort(key=lambda item: (item[0], item[1]))
            main_archives.append(_parts[0][2])

        self.assertEqual(main_archives, ["/dl/PS3CH002.part1.rar"])


if __name__ == "__main__":
    unittest.main()
