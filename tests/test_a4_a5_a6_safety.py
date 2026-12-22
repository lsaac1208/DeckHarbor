"""Safety tests for 0.5.5 Tasks A4 (D01), A5 (L01/L03/L15), and A6 (T01/T02/T03/T05)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import struct
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "py_modules"))

from cloud.models import ShareFile
from download_queue import (
    RollingDownloadCoordinator,
    authorize_archive_deletion,
    build_file_items,
    task_isolated_dir,
)
import installed_games
import steam_shortcuts
import storage_advisor
from vdf import binary_load


def _signed_appid(unsigned_appid: int) -> int:
    return struct.unpack("i", struct.pack("I", unsigned_appid & 0xFFFFFFFF))[0]


def _write_shortcuts_vdf(path: Path, entries: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    shortcuts = {}
    for idx, entry in enumerate(entries):
        item = {
            "appid": _signed_appid(entry["appid"]),
            "AppName": entry.get("AppName", ""),
            "Exe": f'"{entry["Exe"]}"',
            "StartDir": entry.get("StartDir", os.path.dirname(entry["Exe"])),
            "icon": "",
            "ShortcutPath": "",
            "LaunchOptions": entry.get("LaunchOptions", ""),
            "IsHidden": 0,
            "AllowDesktopConfig": 1,
            "AllowOverlay": 1,
            "OpenVR": 0,
            "DevkitGameID": "",
            "Devkit": 1,
            "LastPlayTime": 0,
            "FlatpakAppID": "",
        }
        shortcuts[str(idx)] = item
    steam_shortcuts.write_shortcuts(str(path), {"shortcuts": shortcuts})


class FakeRpc:
    def __init__(self) -> None:
        self._seq = 0
        self.statuses: dict[str, dict] = {}

    async def add_uri(self, uri: str, dir_: str, out: str, cookie: str = "", headers=None) -> str:
        self._seq += 1
        gid = f"gid-{self._seq}"
        self.statuses[gid] = {
            "status": "active",
            "totalLength": "10",
            "completedLength": "0",
            "downloadSpeed": "100",
            "errorCode": "0",
            "errorMessage": "",
            "files": [{"uris": [{"status": "used", "uri": uri}]}],
        }
        return gid

    async def tell_status(self, gid: str) -> dict:
        return dict(self.statuses[gid])


class A4DownloadIsolationAndDeletionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name).resolve()
        self.dl_root = self.root / "downloads"
        self.dl_root.mkdir(parents=True)

    def tearDown(self):
        self._tmp.cleanup()

    def test_task_isolated_dir_prevents_concurrent_collision_and_traversal(self):
        dir_a = task_isolated_dir(
            str(self.dl_root),
            task_id="task-1",
            game_id="game-alpha",
            provider="tianyi",
            share_id="share-A",
        )
        dir_b = task_isolated_dir(
            str(self.dl_root),
            task_id="task-2",
            game_id="game-alpha",
            provider="tianyi",
            share_id="share-B",
        )
        dir_c = task_isolated_dir(
            str(self.dl_root),
            task_id="../../escape/id",
            game_id="../黑神话",
            provider="baidu",
            share_id="s1",
        )
        self.assertNotEqual(dir_a, dir_b)
        self.assertNotEqual(dir_a, dir_c)
        for d in (dir_a, dir_b, dir_c):
            p = Path(d)
            self.assertTrue(p.is_relative_to(self.dl_root / "_tasks"))
            self.assertNotIn("..", p.parts)

    async def test_coordinator_records_download_dir_owner_created_files_and_inode(self):
        iso_dir = task_isolated_dir(
            str(self.dl_root), task_id="t-100", game_id="pc1", provider="tianyi", share_id="sh1"
        )
        items = build_file_items(
            [ShareFile(file_id="f1", name="PC.zip", size_bytes=10, is_directory=False)],
            provider_id="tianyi",
            share_id="sh1",
            share_url="https://cloud.189.cn/t/sh1",
            download_dir=iso_dir,
            owner_task_id="t-100",
        )
        self.assertEqual(items[0]["download_dir"], iso_dir)
        self.assertEqual(items[0]["owner_task_id"], "t-100")

        task = {"task_id": "t-100", "status": "pending", "file_items": items}
        coord = RollingDownloadCoordinator()
        rpc = FakeRpc()

        async def fetcher(_item, *, refresh=False):
            return "https://download.cloud.189.cn/pc.zip"

        await coord.start_task(task, rpc, fetcher, iso_dir)
        disk_file = Path(iso_dir) / "PC.zip"
        disk_file.write_bytes(b"0123456789")
        expected_st = os.lstat(disk_file)

        rpc.statuses[items[0]["gid"]].update(status="complete", completedLength="10", totalLength="10", downloadSpeed="0")
        await coord.poll_task(task, rpc, fetcher, iso_dir)

        self.assertEqual(task["download_dir"], iso_dir)
        self.assertEqual(task["owner_task_id"], "t-100")
        self.assertIn(str(disk_file), task["created_files"])
        self.assertEqual(items[0]["inode"], (expected_st.st_dev, expected_st.st_ino))

    def test_authorize_archive_deletion_guards_active_hardlink_rom_and_ownership(self):
        task_a_dir = Path(task_isolated_dir(str(self.dl_root), task_id="task-a", game_id="gA"))
        task_b_dir = Path(task_isolated_dir(str(self.dl_root), task_id="task-b", game_id="gB"))
        task_a_dir.mkdir(parents=True)
        task_b_dir.mkdir(parents=True)

        owned_archive = task_a_dir / "PC.zip"
        owned_archive.write_bytes(b"archive-a")

        shared_with_active = task_a_dir / "shared.zip"
        shared_with_active.write_bytes(b"shared")
        active_other_link = task_b_dir / "shared_link.zip"
        os.link(shared_with_active, active_other_link)

        external_hardlink_src = task_a_dir / "linked.zip"
        external_hardlink_src.write_bytes(b"hardlink")
        external_hardlink_dst = self.root / "backup_linked.zip"
        os.link(external_hardlink_src, external_hardlink_dst)

        rom_archive = task_a_dir / "ArcadeRom.zip"
        rom_archive.write_bytes(b"rom-zip")

        shortcut_rom = task_a_dir / "ShortcutRom.zip"
        shortcut_rom.write_bytes(b"sc-rom")

        unowned_file = task_a_dir / "stranger.zip"
        unowned_file.write_bytes(b"not-owned")

        symlink_file = task_a_dir / "sym.zip"
        symlink_file.symlink_to(owned_archive)

        outside_file = self.root / "outside.zip"
        outside_file.write_bytes(b"outside")

        task_a = {
            "task_id": "task-a",
            "status": "complete",
            "download_dir": str(task_a_dir),
            "created_files": [
                str(owned_archive),
                str(shared_with_active),
                str(external_hardlink_src),
                str(rom_archive),
                str(shortcut_rom),
            ],
        }
        task_b_extracting = {
            "task_id": "task-b",
            "status": "complete",
            "extract_status": "running",
            "download_dir": str(task_b_dir),
            "created_files": [str(active_other_link)],
        }
        task_c_done = {
            "task_id": "task-c",
            "status": "complete",
            "extract_status": "complete",
            "download_dir": str(task_a_dir),
            "created_files": [str(owned_archive)],
        }

        res = authorize_archive_deletion(
            str(self.dl_root),
            task_a,
            [
                str(owned_archive),
                str(shared_with_active),
                str(external_hardlink_src),
                str(rom_archive),
                str(shortcut_rom),
                str(unowned_file),
                str(symlink_file),
                str(outside_file),
            ],
            all_tasks={"task-a": task_a, "task-b": task_b_extracting, "task-c": task_c_done},
            installed_games=[{"game_id": "mame1", "rom_path": str(rom_archive)}],
            shortcuts=[{"Exe": '"/usr/bin/retroarch"', "LaunchOptions": f'-L core.so "{shortcut_rom}"'}],
            require_task_ownership=True,
        )

        self.assertEqual(res["allowed"], [str(owned_archive.resolve())])
        reasons = {entry["path"]: entry["reason"] for entry in res["skipped"]}
        self.assertEqual(reasons[str(shared_with_active)], "shared_with_active_task")
        self.assertEqual(reasons[str(external_hardlink_src)], "shared_hardlink")
        self.assertEqual(reasons[str(rom_archive)], "direct_launch_rom")
        self.assertEqual(reasons[str(shortcut_rom)], "direct_launch_rom")
        self.assertEqual(reasons[str(unowned_file)], "unknown_ownership")
        self.assertEqual(reasons[str(symlink_file)], "not_regular_file")
        self.assertEqual(reasons[str(outside_file)], "outside_download_root")

        # Standalone orphan deletion when task is None & require_task_ownership=False
        orphan = self.dl_root / "orphan_old.zip"
        orphan.write_bytes(b"orphan")
        res_orphan = authorize_archive_deletion(
            str(self.dl_root),
            None,
            [str(orphan), str(rom_archive)],
            all_tasks={"task-b": task_b_extracting},
            installed_games=[{"game_id": "mame1", "rom_path": str(rom_archive)}],
            require_task_ownership=False,
        )
        self.assertEqual(res_orphan["allowed"], [str(orphan.resolve())])
        self.assertEqual(res_orphan["skipped"], [{"path": str(rom_archive), "reason": "direct_launch_rom"}])

        # require_task_ownership=True rejects when task is None
        res_strict_none = authorize_archive_deletion(
            str(self.dl_root), None, [str(orphan)], require_task_ownership=True
        )
        self.assertEqual(res_strict_none["allowed"], [])
        self.assertEqual(res_strict_none["skipped"][0]["reason"], "unknown_ownership")


class A5SteamAccountShortcutAndRemovalTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name).resolve()
        self.steam = self.home / ".local/share/Steam"
        (self.steam / "config").mkdir(parents=True)
        (self.steam / "userdata").mkdir(parents=True)
        self._env = patch.dict(os.environ, {"DECKY_USER_HOME": str(self.home), "HOME": str(self.home)})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def test_find_active_steam_user_dir_case_insensitive_and_ambiguity(self):
        u1 = self.steam / "userdata/1001"
        u2 = self.steam / "userdata/2002"
        (self.steam / "userdata/0").mkdir()
        u1.mkdir()
        u2.mkdir()

        sid1 = str(76561197960265728 + 1001)
        sid2 = str(76561197960265728 + 2002)

        # Single MostRecent (mixed case) -> unambiguous
        (self.steam / "config/loginusers.vdf").write_text(
            f'''"Users"
{{
    "{sid1}"
    {{
        "PersonaName" "Alice"
        "MostRecent" "0"
        "Timestamp" "1700000100"
    }}
    "{sid2}"
    {{
        "PersonaName" "Bob"
        "MostRecent" "1"
        "Timestamp" "1700000200"
    }}
}}
''',
            encoding="utf-8",
        )
        info = steam_shortcuts.find_active_steam_user_dir(str(self.steam), strict=True)
        self.assertFalse(info["ambiguous"])
        self.assertEqual(info["user_dir"], str(u2))
        self.assertEqual(info["account_id"], "2002")
        self.assertEqual(info["steamid64"], sid2)
        self.assertEqual(info["persona_name"], "Bob")
        self.assertEqual(steam_shortcuts._find_user_dir(), str(u2))

        # Two MostRecent == "1" -> ambiguous! strict=True returns None
        (self.steam / "config/loginusers.vdf").write_text(
            f'''"users"
{{
    "{sid1}"
    {{
        "personaname" "Alice"
        "mostrecent" "1"
        "timestamp" "1700000900"
    }}
    "{sid2}"
    {{
        "personaname" "Bob"
        "MostRecent" "1"
        "Timestamp" "1700000200"
    }}
}}
''',
            encoding="utf-8",
        )
        strict_info = steam_shortcuts.find_active_steam_user_dir(str(self.steam), strict=True)
        self.assertTrue(strict_info["ambiguous"])
        self.assertIsNone(strict_info["user_dir"])
        self.assertEqual(strict_info["reason"], "ambiguous_steam_accounts")

        non_strict = steam_shortcuts.find_active_steam_user_dir(str(self.steam), strict=False)
        self.assertTrue(non_strict["ambiguous"])
        self.assertEqual(non_strict["user_dir"], str(u1))  # higher timestamp

        # Zero MostRecent == "1" with multiple userdata dirs -> ambiguous!
        (self.steam / "config/loginusers.vdf").write_text(
            f'''"users"
{{
    "{sid1}"
    {{
        "mostrecent" "0"
        "timestamp" "100"
    }}
    "{sid2}"
    {{
        "mostrecent" "0"
        "timestamp" "200"
    }}
}}
''',
            encoding="utf-8",
        )
        zero_strict = steam_shortcuts.find_active_steam_user_dir(str(self.steam), strict=True)
        self.assertTrue(zero_strict["ambiguous"])
        self.assertIsNone(zero_strict["user_dir"])
        self.assertEqual(zero_strict["reason"], "ambiguous_steam_accounts")

    def test_resolve_shortcut_duplicates_preserves_variants_and_user_shortcuts(self):
        vdf_path = self.steam / "userdata/1001/config/shortcuts.vdf"
        exe = str(self.home / "Games/Hades/Hades.exe")
        alt_start = str(self.home / "Games/Hades/AltDir")
        _write_shortcuts_vdf(vdf_path, [
            {"appid": 0x80000101, "AppName": "Hades", "Exe": exe, "LaunchOptions": ""},
            {"appid": 0x80000102, "AppName": "Hades.exe", "Exe": exe, "LaunchOptions": ""},
            {"appid": 0x80000103, "AppName": "Hades Modded", "Exe": exe, "LaunchOptions": "-mod"},
            {"appid": 0x80000104, "AppName": "Hades AltDir", "Exe": exe, "StartDir": alt_start, "LaunchOptions": ""},
            {"appid": 0x80000999, "AppName": "My Custom Vanilla", "Exe": exe, "LaunchOptions": ""},
        ])

        result = installed_games.resolve_shortcut_duplicates(
            str(vdf_path),
            exe,
            desired_title="Hades",
            launch_options="",
            managed_appid=0x80000101,
            owned_appids={0x80000101, 0x80000102, 0x80000103, 0x80000104},
        )
        self.assertIsNotNone(result)
        self.assertEqual(result["appid"], 0x80000101)
        self.assertEqual(result["duplicates_removed"], 1)
        preserved_names = {v["app_name"]: v["reason"] for v in result["preserved_variants"]}
        self.assertEqual(preserved_names["Hades Modded"], "different_launch_options")
        self.assertEqual(preserved_names["Hades AltDir"], "different_start_dir")
        self.assertEqual(preserved_names["My Custom Vanilla"], "non_plugin_shortcut")

        with open(vdf_path, "rb") as fh:
            after = binary_load(fh, raise_on_remaining=True)["shortcuts"]
        remaining_names = {entry["AppName"] for entry in after.values()}
        self.assertEqual(remaining_names, {"Hades", "Hades Modded", "Hades AltDir", "My Custom Vanilla"})

        # Emulator shortcuts with same Exe but different ROM paths must NOT merge
        emu_exe = str(self.home / "Emulators/mGBA.AppImage")
        rom_a = str(self.home / "Roms/PokemonA.gba")
        rom_b = str(self.home / "Roms/PokemonB.gba")
        _write_shortcuts_vdf(vdf_path, [
            {"appid": 0x80000201, "AppName": "Pokemon A", "Exe": emu_exe, "LaunchOptions": f'-f "{rom_a}"'},
            {"appid": 0x80000202, "AppName": "Pokemon A dup", "Exe": emu_exe, "LaunchOptions": f'-f "{rom_a}"'},
            {"appid": 0x80000203, "AppName": "Pokemon B", "Exe": emu_exe, "LaunchOptions": f'-f "{rom_b}"'},
        ])
        emu_res = installed_games.resolve_shortcut_duplicates(
            str(vdf_path),
            emu_exe,
            desired_title="Pokemon A",
            rom_path=rom_a,
            managed_appid=0x80000201,
            owned_appids={0x80000201, 0x80000202, 0x80000203},
        )
        self.assertEqual(emu_res["duplicates_removed"], 1)
        self.assertEqual(len(emu_res["preserved_variants"]), 1)
        self.assertEqual(emu_res["preserved_variants"][0]["app_name"], "Pokemon B")

    def test_repair_missing_appids_respects_ambiguity_and_candidates(self):
        u1 = self.steam / "userdata/1001"
        u2 = self.steam / "userdata/2002"
        u1.mkdir()
        u2.mkdir()
        exe = str(self.home / "Games/Game1/game.exe")
        _write_shortcuts_vdf(u1 / "config/shortcuts.vdf", [
            {"appid": 0x80000301, "AppName": "Game1", "Exe": exe, "LaunchOptions": ""},
        ])

        # Ambiguous userdata (2 dirs, no loginusers.vdf) -> must skip repair and not write JSON
        games = [{"game_id": "g1", "title": "Game1", "install_dir": os.path.dirname(exe), "steam_exe": exe, "steam_appid": 0}]
        installed_games.save_installed_games(games)
        repaired = installed_games._repair_missing_appids(games)
        self.assertEqual(repaired[0]["steam_appid"], 0)

        # Resolve active account unambiguously
        sid1 = str(76561197960265728 + 1001)
        (self.steam / "config/loginusers.vdf").write_text(
            f'''"users"
{{
    "{sid1}"
    {{
        "MostRecent" "1"
        "Timestamp" "1700000000"
    }}
}}
''',
            encoding="utf-8",
        )
        # Multiple candidates (vanilla + -mod) -> store shortcut_candidates instead of guessing!
        _write_shortcuts_vdf(u1 / "config/shortcuts.vdf", [
            {"appid": 0x80000301, "AppName": "Game1", "Exe": exe, "LaunchOptions": ""},
            {"appid": 0x80000302, "AppName": "Game1 Mod", "Exe": exe, "LaunchOptions": "-mod"},
        ])
        games_multi = [{"game_id": "g1", "title": "Game1", "install_dir": os.path.dirname(exe), "steam_exe": exe, "steam_appid": 0}]
        repaired_multi = installed_games._repair_missing_appids(games_multi)
        self.assertEqual(repaired_multi[0]["steam_appid"], 0)
        self.assertEqual(len(repaired_multi[0]["shortcut_candidates"]), 2)

        # Matching with explicit launch_options disambiguates to single shortcut
        games_exact = [{
            "game_id": "g1-mod",
            "title": "Game1 Mod",
            "install_dir": os.path.dirname(exe),
            "steam_exe": exe,
            "launch_options": "-mod",
            "steam_appid": 0,
        }]
        installed_games.save_installed_games(games_exact)
        repaired_exact = installed_games._repair_missing_appids(games_exact)
        self.assertEqual(repaired_exact[0]["steam_appid"], 0x80000302)
        self.assertNotIn("shortcut_candidates", repaired_exact[0])

    def test_plan_game_removal_modes_and_safety_blocks(self):
        managed_dir = self.home / "FreedeckGames/ManagedGame"
        managed_dir.mkdir(parents=True)
        shared_dir = self.home / "FreedeckGames/SharedDir"
        shared_dir.mkdir(parents=True)

        installed_games.save_installed_games([
            {
                "game_id": "managed",
                "title": "Managed Game",
                "steam_appid": 0x80000401,
                "install_dir": str(managed_dir),
                "managed_files": True,
            },
            {
                "game_id": "local-rom",
                "title": "Local ROM",
                "steam_appid": 0x80000402,
                "install_dir": str(self.home / "Roms"),
                "rom_path": str(self.home / "Roms/a.gba"),
                "managed_files": False,
            },
            {
                "game_id": "shared-1",
                "title": "Shared 1",
                "steam_appid": 0x80000403,
                "install_dir": str(shared_dir),
                "managed_files": True,
            },
            {
                "game_id": "shared-2",
                "title": "Shared 2",
                "steam_appid": 0x80000404,
                "install_dir": str(shared_dir),
                "managed_files": True,
            },
        ])

        p_forget = installed_games.plan_game_removal("managed", mode="forget_only")
        self.assertTrue(p_forget["ok"])
        self.assertTrue(p_forget["remove_record"])
        self.assertFalse(p_forget["remove_shortcut"])
        self.assertFalse(p_forget["delete_files"])

        p_sc = installed_games.plan_game_removal("managed", mode="forget_with_shortcut")
        self.assertTrue(p_sc["ok"])
        self.assertTrue(p_sc["remove_record"])
        self.assertTrue(p_sc["remove_shortcut"])
        self.assertFalse(p_sc["delete_files"])

        p_uninst = installed_games.plan_game_removal("managed", mode="uninstall_files")
        self.assertTrue(p_uninst["ok"])
        self.assertTrue(p_uninst["delete_files"])
        self.assertEqual(p_uninst["target_dir"], str(managed_dir))

        p_local = installed_games.plan_game_removal("local-rom", mode="uninstall_files")
        self.assertFalse(p_local["ok"])
        self.assertFalse(p_local["delete_files"])
        self.assertEqual(p_local["blocked_reason"], "unmanaged_local_files")

        p_shared = installed_games.plan_game_removal("shared-1", mode="uninstall_files")
        self.assertFalse(p_shared["ok"])
        self.assertFalse(p_shared["delete_files"])
        self.assertEqual(p_shared["blocked_reason"], "shared_install_dir")

        with self.assertRaises(ValueError):
            installed_games.plan_game_removal("managed", mode="invalid_mode")


class A6StorageAdvisorSafetyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name).resolve()
        self.state = self.home / ".local/share/NewFreedeck"
        self.state.mkdir(parents=True)
        self.media = self.home / "media"
        self.steam = self.home / ".local/share/Steam"
        self.library = self.steam / "steamapps"
        self.sd_library = self.media / "deck/sd1/steamapps"

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, path: Path, content: bytes = b"x") -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def test_t03_libraryfolders_vdf_protects_offline_libraries(self):
        self.library.mkdir(parents=True, exist_ok=True)
        offline_root = self.media / "deck/detached_sd"
        (self.library / "libraryfolders.vdf").write_text(
            f'''"libraryfolders"
{{
    "0"
    {{
        "path" "{self.steam}"
        "apps"
        {{
            "101" "1234"
        }}
    }}
    "1"
    {{
        "path" "{offline_root}"
        "label" "Detached SD"
        "apps"
        {{
            "555" "9999"
        }}
    }}
}}
''',
            encoding="utf-8",
        )
        self._write(self.library / "shadercache/555/shader.bin", b"offline-game")
        self._write(self.library / "shadercache/999/shader.bin", b"true-orphan")

        ov = storage_advisor.overview(self.home, self.state, media_root=self.media)
        self.assertEqual(len(ov["offline_libraries"]), 1)
        self.assertEqual(ov["offline_libraries"][0]["label"], "Detached SD")
        self.assertEqual(ov["offline_libraries"][0]["configured_appids"], ["555"])
        self.assertEqual([r["appid"] for r in ov["orphaned_shadercache"]], ["999"])
        self.assertTrue(any(lib["online"] is False for lib in ov["libraries"]))

        res = storage_advisor.clean(
            self.home,
            self.state,
            {"targets": ["orphaned_shadercache"], "orphan_appids": ["555"]},
            media_root=self.media,
        )
        self.assertEqual(res["freed_bytes"], 0)
        self.assertIn("offline_library", res["skipped"])
        self.assertTrue((self.library / "shadercache/555/shader.bin").is_file())

    def test_t02_classify_prefix_saves_distinguishes_known_unidentified_and_temp(self):
        p_known = self.library / "compatdata/10"
        self._write(p_known / "pfx/drive_c/users/steamuser/Documents/save1.dat", b"save")
        c_known = storage_advisor.classify_prefix_saves(p_known)
        self.assertEqual(c_known["has_saves"], True)
        self.assertEqual(c_known["save_status"], "has_saves")
        self.assertTrue(c_known["keep_by_default"])

        p_unid = self.library / "compatdata/20"
        self._write(p_unid / "pfx/drive_c/users/steamuser/AppData/Roaming/Example/slot.dat", b"slot")
        c_unid = storage_advisor.classify_prefix_saves(p_unid)
        self.assertEqual(c_unid["has_saves"], False)
        self.assertEqual(c_unid["save_status"], "unidentified_saves")
        self.assertEqual(c_unid["unidentified_count"], 1)
        self.assertTrue(c_unid["keep_by_default"])

        p_temp = self.library / "compatdata/30"
        self._write(p_temp / "pfx/drive_c/users/steamuser/AppData/LocalLow/Temp/profile.sav", b"tmp")
        self._write(p_temp / "pfx/drive_c/users/steamuser/AppData/Roaming/debug.log", b"log")
        c_temp = storage_advisor.classify_prefix_saves(p_temp)
        self.assertEqual(c_temp["has_saves"], False)
        self.assertEqual(c_temp["save_status"], "empty_prefix")
        self.assertEqual(c_temp["unidentified_count"], 0)
        self.assertFalse(c_temp["keep_by_default"])

    def test_t01_preview_token_quarantine_export_restore_and_multidisk_safety(self):
        disk1_prefix = self._write(
            self.library / "compatdata/777/pfx/drive_c/users/steamuser/AppData/Roaming/Game/slot.dat",
            b"disk1-save",
        )
        disk2_prefix = self._write(
            self.sd_library / "compatdata/777/pfx/drive_c/users/steamuser/Documents/keep.sav",
            b"disk2-save",
        )
        disk1_shader = self._write(self.library / "shadercache/888/cache.bin", b"shader-1")
        disk2_shader = self._write(self.sd_library / "shadercache/888/cache.bin", b"shader-2")
        single_shader = self._write(self.library / "shadercache/889/cache.bin", b"single")

        ov = storage_advisor.overview(self.home, self.state, media_root=self.media)
        compat_rows = {row["canonical_path"]: row for row in ov["orphaned_compatdata"]}
        self.assertEqual(len(compat_rows), 2)
        row1 = compat_rows[str((self.library / "compatdata/777").resolve())]
        for key in ("volume_id", "canonical_path", "mtime_ns", "preview_token", "save_status", "keep_by_default"):
            self.assertIn(key, row1)
        self.assertEqual(row1["save_status"], "unidentified_saves")

        # Export prefix before cleanup
        exported = storage_advisor.export_prefix(self.library / "compatdata/777", self.home / "exports")
        self.assertTrue(exported["ok"])
        self.assertEqual(exported["file_count"], 1)
        with tarfile.open(exported["archive_path"], "r:gz") as tar:
            names = tar.getnames()
            self.assertTrue(any(n.endswith("slot.dat") for n in names))

        # Stale preview token after content mutation -> skipped with "stale_preview"
        disk1_prefix.write_bytes(b"disk1-save-modified")
        stale_res = storage_advisor.clean(
            self.home,
            self.state,
            {
                "orphan_items": [{
                    "appid": "777",
                    "path": row1["canonical_path"],
                    "preview_token": row1["preview_token"],
                }],
            },
            media_root=self.media,
        )
        self.assertIn("stale_preview", stale_res["skipped"])
        self.assertTrue(disk1_prefix.is_file())

        # Re-preview -> quarantine ONLY disk1 prefix; disk2 prefix with same appid stays untouched!
        ov2 = storage_advisor.overview(self.home, self.state, media_root=self.media)
        row1_fresh = next(
            r for r in ov2["orphaned_compatdata"]
            if r["canonical_path"] == str((self.library / "compatdata/777").resolve())
        )
        q_res = storage_advisor.clean(
            self.home,
            self.state,
            {
                "orphan_items": [{
                    "appid": "777",
                    "path": row1_fresh["canonical_path"],
                    "preview_token": row1_fresh["preview_token"],
                }],
            },
            media_root=self.media,
        )
        self.assertIn("orphaned_compatdata:777", q_res["cleaned"])
        self.assertEqual(len(q_res["quarantined"]), 1)
        self.assertFalse(disk1_prefix.exists())
        self.assertTrue(disk2_prefix.is_file())  # Other disk untouched!

        # Restore quarantined prefix cleanly
        qid = q_res["quarantined"][0]["quarantine_id"]
        restored = storage_advisor.restore_quarantined(self.state, qid)
        self.assertTrue(restored["ok"])
        self.assertEqual(disk1_prefix.read_bytes(), b"disk1-save-modified")

        # Legacy orphan_appids without orphan_items:
        # 1) Multi-disk shadercache -> refused with ambiguous_multi_disk_appid
        # 2) Compatdata -> refused with repreview_required_for_compatdata
        # 3) Single-library unambiguous shadercache -> cleaned normally
        legacy_res = storage_advisor.clean(
            self.home,
            self.state,
            {
                "targets": ["orphaned_shadercache", "orphaned_compatdata"],
                "orphan_appids": ["888", "889"],
            },
            media_root=self.media,
        )
        self.assertIn("ambiguous_multi_disk_appid", legacy_res["skipped"])
        self.assertIn("orphaned_shadercache:889", legacy_res["cleaned"])
        self.assertTrue(disk1_shader.is_file())
        self.assertTrue(disk2_shader.is_file())
        self.assertFalse(single_shader.exists())

        single_compat = self._write(
            self.library / "compatdata/778/pfx/drive_c/users/steamuser/AppData/Roaming/App/data.bin",
            b"data",
        )
        legacy_compat_res = storage_advisor.clean(
            self.home,
            self.state,
            {"targets": ["orphaned_compatdata"], "orphan_appids": ["778"]},
            media_root=self.media,
        )
        self.assertIn("repreview_required_for_compatdata", legacy_compat_res["skipped"])
        self.assertTrue(single_compat.is_file())

    def test_t05_validate_storage_mount_path_refuses_unmounted_media_stub(self):
        stub = self.media / "deck/sd_card/DeckHarbor"
        stub.mkdir(parents=True)

        # Unmounted stub under media_root -> refused
        res_stub = storage_advisor.validate_storage_mount_path(str(stub), media_root=str(self.media))
        self.assertFalse(res_stub["ok"])
        self.assertTrue(res_stub["is_removable"])
        self.assertFalse(res_stub["mounted"])
        self.assertEqual(res_stub["reason"], "unmounted_media_stub")

        # Mounted volume -> accepted; volume mismatch -> refused
        mount_root = self.media / "deck/sd_card"
        with patch.object(storage_advisor, "_is_mountpoint", side_effect=lambda p: Path(p) == mount_root):
            res_ok = storage_advisor.validate_storage_mount_path(str(stub), media_root=str(self.media))
            self.assertTrue(res_ok["ok"])
            self.assertTrue(res_ok["is_removable"])
            self.assertTrue(res_ok["mounted"])
            self.assertTrue(res_ok["volume_id"].startswith("dev:"))

            res_mismatch = storage_advisor.validate_storage_mount_path(
                str(stub),
                media_root=str(self.media),
                expected_volume_id="dev:999999999",
            )
            self.assertFalse(res_mismatch["ok"])
            self.assertEqual(res_mismatch["reason"], "volume_mismatch")

        # Non-removable local directory -> accepted
        local_dir = self.home / "LocalGames"
        local_dir.mkdir()
        res_local = storage_advisor.validate_storage_mount_path(str(local_dir), media_root=str(self.media))
        self.assertTrue(res_local["ok"])
        self.assertFalse(res_local["is_removable"])
        self.assertTrue(res_local["mounted"])


if __name__ == "__main__":
    unittest.main()
