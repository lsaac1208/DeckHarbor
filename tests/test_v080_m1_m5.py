"""0.8.0 M1-M5 integration and safety tests (L09-L14, V10, D14-D15, T06-T07, S18-S21, V13)."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "py_modules"))

if "decky" not in sys.modules:
    sys.modules["decky"] = types.SimpleNamespace(
        logger=types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None, error=lambda *a, **k: None),
        emit=lambda *a, **k: None,
    )

import main
import cover_resolver
import download_queue
import gamewatch
import installed_games
import save_snapshots
import storage_advisor
from vdf import binary_dump, binary_load


def _signed_vdf_appid(appid: int) -> int:
    u = int(appid) & 0xFFFFFFFF
    return u - 0x100000000 if u >= 0x80000000 else u


class V080MilestoneTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.home = self.root / "home"
        self.state = self.home / ".local/share/NewFreedeck"
        self.dl_old = self.root / "downloads_old"
        self.dl_new = self.root / "downloads_new"
        self.home.mkdir(parents=True)
        self.state.mkdir(parents=True)
        self.dl_old.mkdir(parents=True)
        self.dl_new.mkdir(parents=True)
        self.env = patch.dict(os.environ, {
            "HOME": str(self.home),
            "DECKY_USER_HOME": str(self.home),
            "DECKY_PLUGIN_SETTINGS_DIR": str(self.state),
        })
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.temp.cleanup()

    def _setup_steam_account(self, account_id: str = "1001") -> Path:
        steam = self.home / ".local/share/Steam"
        (steam / "config").mkdir(parents=True, exist_ok=True)
        (steam / "config/loginusers.vdf").write_text(
            f'"users"\n{{\n  "{int(account_id) + 76561197960265728}"\n  {{\n    "AccountName" "u1"\n    "PersonaName" "U1"\n    "MostRecent" "1"\n  }}\n}}\n',
            encoding="utf-8",
        )
        sc_path = steam / "userdata" / account_id / "config/shortcuts.vdf"
        sc_path.parent.mkdir(parents=True, exist_ok=True)
        return sc_path

    async def test_m1_l09_l10_l14_unified_availability_relocate_offline_and_gamewatch_event(self):
        sc_path = self._setup_steam_account()
        game_dir = self.home / "FreedeckGames/DemoPC"
        game_dir.mkdir(parents=True)
        exe = game_dir / "Demo.exe"
        exe.write_bytes(b"MZ")
        new_exe = game_dir / "Demo64.exe"
        new_exe.write_bytes(b"MZ64")

        appid = 0x80001234
        with open(sc_path, "wb") as fh:
            binary_dump({"shortcuts": {
                "0": {"appid": _signed_vdf_appid(appid), "AppName": "Demo PC", "Exe": f'"{exe}"', "StartDir": f'"{game_dir}"', "LaunchOptions": ""}
            }}, fh)

        media_card = self.root / "run_media/sdcard"
        rom_file = media_card / "Roms/GBA/test.gba"
        rom_file.parent.mkdir(parents=True)
        rom_file.write_bytes(b"GBA")
        emu_dir = self.home / "FreedeckGames/Emulators/gba"
        emu_dir.mkdir(parents=True)
        emu_exe = emu_dir / "mGBA.AppImage"
        emu_exe.write_bytes(b"\x7fELF")
        emu_exe.chmod(0o755)

        installed_games.save_installed_games([
            {
                "game_id": "pc_demo",
                "title": "Demo PC",
                "platform": "pc",
                "game_type": "pc",
                "steam_appid": appid,
                "install_dir": str(game_dir),
                "steam_exe": str(exe),
                "start_dir": str(game_dir),
                "download_bytes": 100,
                "install_size_bytes": 200,
            },
            {
                "game_id": "gba_card",
                "title": "GBA Card",
                "platform": "gba",
                "game_type": "emulator_rom",
                "steam_appid": 0x80005678,
                "install_dir": str(rom_file.parent),
                "rom_path": str(rom_file),
                "steam_exe": str(emu_exe),
                "mount_root": str(media_card),
            },
        ])

        p = main.Plugin()
        with patch.object(main, "_state_dir", return_value=str(self.state)):
            # Both available -> both appear in installed_shortcut_appids
            ids1 = (await p.installed_shortcut_appids())["data"]["appids"]
            self.assertEqual(set(ids1), {appid, 0x80005678})

            # L09: delete PC executable -> missing_exe, excluded from installed_shortcut_appids, launch blocked
            exe.unlink()
            p._installed_appids_cache = None
            dash = (await p.library_dashboard())["data"]["games"]
            pc_row = next(g for g in dash if g["game_id"] == "pc_demo")
            self.assertFalse(pc_row["available"])
            self.assertEqual(pc_row["availability_status"], "missing_exe")
            self.assertTrue(pc_row["can_relocate"])
            launch_err = await p.library_launch_info({"game_id": "pc_demo"})
            self.assertEqual(launch_err["status"], "error")
            ids2 = (await p.installed_shortcut_appids())["data"]["appids"]
            self.assertEqual(ids2, [0x80005678])

            # Relocate PC binary -> restored available=True & shortcuts.vdf synced
            rel = await p.library_relocate_game({"game_id": "pc_demo", "path": str(new_exe)})
            self.assertEqual(rel["status"], "success", rel)
            self.assertTrue(rel["data"]["game"]["available"])
            with open(sc_path, "rb") as fh:
                sc_after = binary_load(fh)["shortcuts"]["0"]
            self.assertIn("Demo64.exe", sc_after["Exe"])
            self.assertIn(appid, (await p.installed_shortcut_appids())["data"]["appids"])

            # L10: unplug external storage mount -> marked offline & excluded, remount restores it
            media_card.rename(self.root / "run_media/sdcard_unmounted")
            p._installed_appids_cache = None
            dash_off = (await p.library_dashboard())["data"]["games"]
            card_row = next(g for g in dash_off if g["game_id"] == "gba_card")
            self.assertFalse(card_row["available"])
            self.assertEqual(card_row["availability_status"], "offline")
            ids_off = (await p.installed_shortcut_appids())["data"]["appids"]
            self.assertEqual(ids_off, [appid])

            (self.root / "run_media/sdcard_unmounted").rename(media_card)
            p._installed_appids_cache = None
            ids_on = (await p.installed_shortcut_appids())["data"]["appids"]
            self.assertEqual(set(ids_on), {appid, 0x80005678})

        # L14: GameWatch emits game_running_changed on state transitions
        events: list[tuple[str, object]] = []
        watch = gamewatch.GameWatch()
        with patch.object(gamewatch, "_emit_game_running_changed", side_effect=lambda ids: events.append(("changed", sorted(ids)))), \
             patch("gamewatch.process_snapshot", side_effect=[[{"args": [], "exe": str(new_exe), "appids": {appid}}], []]):
            await watch._tick()
            await watch._tick()
        self.assertEqual(events, [("changed", ["pc_demo"]), ("changed", [])])

        # Real-deck legacy records: unquoted spacey exe, *_emulator w/ game_type='emulator_rom', legacy ROM w/o rom_path, unpacked PS3 EBOOT
        space_dir = self.home / "FreedeckGames/Nioh 3/Nioh 3"
        space_dir.mkdir(parents=True)
        space_exe = space_dir / "Nioh 3.exe"
        space_exe.write_bytes(b"MZ")
        legacy_ps1_dir = self.home / "FreedeckGames/PS1CH068"
        legacy_ps1_dir.mkdir(parents=True)
        (legacy_ps1_dir / "disc.bin").write_bytes(b"BIN")
        ps3_dir = self.home / "FreedeckGames/PS3CH019/PS3CH019_extracted/PS3_GAME/USRDIR"
        ps3_dir.mkdir(parents=True)
        (ps3_dir / "EBOOT.BIN").write_bytes(b"ELF")
        emu_ps1_dir = self.home / "FreedeckGames/DuckStation"
        emu_ps1_dir.mkdir(parents=True)
        (emu_ps1_dir / "DuckStation.AppImage").write_bytes(b"\x7fELF")

        checked = installed_games.validate_games([
            {"game_id": "ps1_emulator", "title": "PS1 模拟器", "game_type": "emulator_rom", "platform": "ps1", "install_dir": str(emu_ps1_dir)},
            {"game_id": "PS1CH068", "title": "WE2000", "game_type": "emulator_rom", "platform": "ps1", "install_dir": str(legacy_ps1_dir)},
            {"game_id": "pc_space", "title": "Nioh 3", "game_type": "pc", "platform": "pc", "install_dir": str(space_dir.parent), "steam_exe": str(space_exe)},
            {"game_id": "PS3CH019", "title": "Prince", "game_type": "emulator_rom", "platform": "ps3", "install_dir": str(ps3_dir.parent.parent.parent), "rom_path": str(ps3_dir.parent.parent.parent / "old.iso")},
        ])
        self.assertTrue(all(g["available"] for g in checked), checked)

    async def test_m2_v10_manual_edits_covers_and_shortcut_linking_preserve_unmanaged_ownership(self):
        sc_path = self._setup_steam_account()
        game_dir = self.home / "LocalGames/MyRpg"
        game_dir.mkdir(parents=True)
        exe = game_dir / "game.x86_64"
        exe.write_bytes(b"\x7fELF")

        installed_games.save_installed_games([{
            "game_id": "local_rpg",
            "title": "Auto Name",
            "platform": "pc",
            "game_type": "pc",
            "steam_appid": 0,
            "install_dir": str(game_dir),
            "steam_exe": str(exe),
            "managed_files": False,
            "shortcut_candidates": [
                {"appid": 0x80002222, "app_name": "Custom Entry", "exe": str(exe)},
                {"appid": 0x80003333, "app_name": "Alt Entry", "exe": str(exe)},
            ],
        }])
        with open(sc_path, "wb") as fh:
            binary_dump({"shortcuts": {
                "0": {"appid": _signed_vdf_appid(0x80002222), "AppName": "Manual Title Kept", "Exe": f'"{exe}"', "StartDir": f'"{game_dir}"', "LaunchOptions": ""},
            }}, fh)

        p = main.Plugin()
        with patch.object(main, "_state_dir", return_value=str(self.state)):
            res = await p.library_link_shortcut({
                "game_id": "local_rpg",
                "appid": 0x80002222,
                "title": "Manual Title Kept",
                "cover_url": "http://127.0.0.1:20065/custom.png",
            })
            self.assertEqual(res["status"], "success", res)
            self.assertFalse(res["data"]["managed_files"])

            # Subsequent automatic metadata refresh does NOT clobber manual title/cover/managed_files
            installed_games.add_installed_game({
                "game_id": "local_rpg",
                "title": "Overwrite Attempt",
                "cover_url": "https://cdn.example/other.jpg",
            })
            rec = installed_games.find_by_game_id("local_rpg")
            self.assertEqual(rec["title"], "Manual Title Kept")
            self.assertEqual(rec["cover_url"], "http://127.0.0.1:20065/custom.png")
            self.assertTrue(rec["manual_cover"])
            self.assertFalse(rec["managed_files"])

            # Cover repair skips manual_cover entries even with force=True
            resolver = cover_resolver.CoverResolver(self.state / "cache")
            status = await resolver._repair_one(None, rec, AsyncMock(), self.home, force=True)
            self.assertEqual(status, "already_ok")

            # resolve_shortcut_duplicates preserves manual AppName when manual_overrides contains 'title'
            dedup = installed_games.resolve_shortcut_duplicates(
                str(sc_path), str(exe), "Default Title", game_id="local_rpg", managed_appid=0x80002222
            )
            self.assertEqual(dedup["app_name"], "Manual Title Kept")

    async def test_m3_d14_d15_l13_cleanup_separation_download_dir_delete_and_sizes(self):
        p = main.Plugin()
        with patch.object(main, "_state_dir", return_value=str(self.state)):
            (self.state / "settings.json").write_text(json.dumps({
                "download_path": str(self.dl_new),
                "install_path": str(self.root / "installs"),
            }))

            # D15: task downloaded earlier into dl_old still deletes cleanly after user moved Settings download_path to dl_new
            task_old_dir = self.dl_old / "_tasks/gameA_t1"
            task_old_dir.mkdir(parents=True)
            arch = task_old_dir / "game.zip"
            arch.write_bytes(b"Z" * 512)
            p._downloads["t1"] = {
                "task_id": "t1",
                "game_id": "gameA",
                "download_dir": str(task_old_dir),
                "file_path": str(arch),
                "created_files": [str(arch)],
                "has_extracted_archives": True,
                "status": "complete",
                "extract_status": "complete",
            }
            del_res = await p.delete_archive({"file_path": str(arch), "task_id": "t1"})
            self.assertEqual(del_res["status"], "success", del_res)
            self.assertEqual(del_res["data"]["freed_bytes"], 512)
            self.assertFalse(arch.exists())

            # D14: preview & cleanup exclusive incomplete files while protecting shared file & installed game dir
            task_dir = self.dl_new / "_tasks/fail_t2"
            task_dir.mkdir(parents=True)
            part_file = task_dir / "part1.zip"
            part_file.write_bytes(b"P" * 256)
            aria_file = task_dir / "part1.zip.aria2"
            aria_file.write_bytes(b"A" * 64)
            shared_file = task_dir / "shared.zip"
            shared_file.write_bytes(b"S" * 128)
            staging_dir = self.dl_new / ".staging/fail_t2"
            staging_dir.mkdir(parents=True)
            (staging_dir / "temp.dat").write_bytes(b"T" * 32)

            p._downloads["t2"] = {
                "task_id": "t2",
                "game_id": "failG",
                "status": "failed",
                "download_dir": str(task_dir),
                "file_path": str(part_file),
                "created_files": [str(part_file), str(shared_file)],
                "staging_dir": str(staging_dir),
            }
            p._downloads["t3"] = {
                "task_id": "t3",
                "game_id": "activeG",
                "status": "downloading",
                "download_dir": str(shared_file.parent),
                "file_path": str(shared_file),
                "created_files": [str(shared_file)],
            }

            prev = await p.download_cleanup_files({"task_id": "t2", "preview": True})
            self.assertEqual(prev["status"], "success", prev)
            self.assertEqual(prev["data"]["total_bytes"], 256 + 64 + 32)
            self.assertTrue(any(s["reason"] == "shared_with_active_task" for s in prev["data"]["skipped_details"]))

            cleaned = await p.download_cleanup_files({"task_id": "t2", "preview": False, "remove_record": True})
            self.assertEqual(cleaned["status"], "success", cleaned)
            self.assertEqual(cleaned["data"]["freed_bytes"], 256 + 64 + 32)
            self.assertFalse(part_file.exists())
            self.assertFalse(aria_file.exists())
            self.assertFalse(staging_dir.exists())
            self.assertTrue(shared_file.exists())
            self.assertNotIn("t2", p._downloads)

    async def test_m4_t06_t07_per_volume_stats_and_overview_cache_throttle(self):
        lib0 = self.home / ".local/share/Steam"
        lib1 = self.root / "card_steam_lib"
        (lib0 / "steamapps/shader_dummy").parent.mkdir(parents=True, exist_ok=True)
        (lib0 / "steamapps").mkdir(parents=True, exist_ok=True)
        (lib1 / "steamapps").mkdir(parents=True, exist_ok=True)
        (lib0 / "steamapps/libraryfolders.vdf").write_text(
            '"libraryfolders"\n{\n'
            '  "0"\n  {\n'
            f'    "path" "{lib0}"\n'
            '    "mounted" "1"\n'
            '  }\n'
            '  "1"\n  {\n'
            f'    "path" "{lib1}"\n'
            '    "mounted" "1"\n'
            '    "label" "SDCard"\n'
            '  }\n'
            '}\n',
            encoding="utf-8",
        )
        sh0 = lib0 / "steamapps/shadercache/777111/a.bin"
        sh1 = lib1 / "steamapps/shadercache/888222/b.bin"
        sh0.parent.mkdir(parents=True, exist_ok=True)
        sh1.parent.mkdir(parents=True, exist_ok=True)
        sh0.write_bytes(b"X" * 100)
        sh1.write_bytes(b"Y" * 250)

        p = main.Plugin()
        with patch.object(main, "_state_dir", return_value=str(self.state)):
            ov1 = await p.toolbox_storage_overview()
            self.assertEqual(ov1["status"], "success", ov1)
            self.assertFalse(ov1["data"]["cached"])
            vols = ov1["data"]["volumes"]
            self.assertGreaterEqual(len(vols), 1)
            # Clean via stale preview token triggers needs_repreview + freed_by_volume for valid item
            token0 = next(o["preview_token"] for o in ov1["data"]["orphaned_shadercache"] if o["appid"] == "777111")
            cand1 = next(o for o in ov1["data"]["orphaned_shadercache"] if o["appid"] == "888222")
            clean_res = await p.toolbox_storage_clean({
                "targets": ["orphaned_shadercache"],
                "orphan_items": [
                    {"appid": "777111", "path": str(sh0.parent), "preview_token": token0, "mode": "delete"},
                    {"appid": "888222", "path": str(cand1["canonical_path"]), "preview_token": "badtoken", "mode": "delete"},
                ],
            })
            self.assertEqual(clean_res["status"], "success", clean_res)
            self.assertEqual(clean_res["data"]["freed_bytes"], 100)
            self.assertTrue(clean_res["data"]["needs_repreview"])
            self.assertTrue(any(v["freed_bytes"] == 100 for v in clean_res["data"]["freed_by_volume"]))

            # TTL cache + force throttle check (clean invalidated cache so next scan runs, then cached & throttled)
            ov2 = await p.toolbox_storage_overview()
            self.assertFalse(ov2["data"]["cached"])
            ov3 = await p.toolbox_storage_overview()
            self.assertTrue(ov3["data"]["cached"])
            ov4 = await p.toolbox_storage_overview({"force": True})
            self.assertTrue(ov4["data"]["throttled"])

    async def test_m5_s18_s19_s20_s21_findable_snapshots_pools_export_rebind_and_dashboard_status(self):
        emu_saves = self.home / "FreedeckGames/Emulators/gba/saves"
        emu_saves.mkdir(parents=True)
        rom = self.home / "Roms/hero.gba"
        rom.parent.mkdir(parents=True)
        rom.write_bytes(b"ROM")
        sav = emu_saves / "hero.sav"
        sav.write_bytes(b"SAVE-V1")

        installed_games.save_installed_games([{
            "game_id": "gba_hero",
            "title": "Hero Quest",
            "platform": "gba",
            "game_type": "emulator_rom",
            "rom_path": str(rom),
            "install_dir": str(rom.parent),
            "steam_exe": str(self.home / "FreedeckGames/Emulators/gba/mGBA.AppImage"),
        }])
        emu_bin = self.home / "FreedeckGames/Emulators/gba/mGBA.AppImage"
        emu_bin.write_bytes(b"\x7fELF")
        emu_bin.chmod(0o755)

        p = main.Plugin()
        with patch.object(main, "_state_dir", return_value=str(self.state)), \
             patch.object(save_snapshots.SaveScanner, "load_manifest", AsyncMock(return_value={})), \
             patch.object(save_snapshots.SaveScanner, "scan_emulator_saves", return_value=[str(emu_saves)]):
            # S20: empty label generates descriptive timestamped name + manual kind
            created_auto_label = await p.toolbox_save_snapshot_create({"game_id": "gba_hero"})
            self.assertEqual(created_auto_label["status"], "success", created_auto_label)
            self.assertIn("Hero Quest", created_auto_label["data"]["label"])
            self.assertEqual(created_auto_label["data"]["kind"], "manual")

            # S21: library_dashboard surfaces live disk snapshot_status
            dash = (await p.library_dashboard())["data"]["games"]
            row = next(g for g in dash if g["game_id"] == "gba_hero")
            self.assertEqual(row["snapshot_status"]["count"], 1)
            self.assertEqual(row["snapshot_status"]["latest_file_count"], 1)

            # S19: create 1 pinned manual + 5 unpinned manual snapshots -> auto backups & pinned never evict
            pin_id = created_auto_label["data"]["snapshot_id"]
            await p.toolbox_save_snapshot_pin({"game_id": "gba_hero", "snapshot_id": pin_id, "pinned": True})
            prev = (await p.toolbox_save_snapshot_preview({"game_id": "gba_hero", "snapshot_id": pin_id}))["data"]
            self.assertEqual(len(prev["files"]), 1)
            restored = await p.toolbox_save_snapshot_restore({
                "game_id": "gba_hero",
                "snapshot_id": pin_id,
                "expected_token": prev["preview_token"],
            })
            self.assertEqual(restored["status"], "success", restored)
            auto_id = restored["data"]["backup_snapshot_id"]

            for i in range(6):
                await p.toolbox_save_snapshot_create({"game_id": "gba_hero", "label": f"manual-{i}"})

            listed = (await p.toolbox_save_snapshot_list({}))["data"]["games"][0]
            ids_present = {s["snapshot_id"] for s in listed["snapshots"]}
            self.assertIn(pin_id, ids_present)
            self.assertIn(auto_id, ids_present)
            self.assertEqual(listed["manual_remaining"], 0)
            self.assertEqual(listed["auto_remaining"], save_snapshots._MAX_AUTO_SNAPSHOTS - 1)

            # S18: remove game record -> snapshot remains discoverable as orphaned, exportable, and rebindable with confirm=True
            installed_games.save_installed_games([])
            orphan_list = (await p.toolbox_save_snapshot_list({}))["data"]["games"]
            orphan_entry = next(g for g in orphan_list if g["game_id"] == "gba_hero")
            self.assertTrue(orphan_entry["orphaned"])

            exp = await p.toolbox_save_snapshot_export({"game_id": "gba_hero", "snapshot_id": pin_id})
            self.assertEqual(exp["status"], "success", exp)
            self.assertTrue(Path(exp["data"]["archive_path"]).is_file())

            # Target new game record + reject unconfirmed rebind + succeed with confirm=True
            installed_games.save_installed_games([{
                "game_id": "gba_hero_v2",
                "title": "Hero Quest V2",
                "platform": "gba",
                "game_type": "emulator_rom",
                "rom_path": str(rom),
                "install_dir": str(rom.parent),
                "steam_exe": str(emu_bin),
            }])
            rej = await p.toolbox_save_snapshot_rebind({"source_game_id": "gba_hero", "target_game_id": "gba_hero_v2", "confirm": False})
            self.assertEqual(rej["status"], "error")
            ok_rebind = await p.toolbox_save_snapshot_rebind({"source_game_id": "gba_hero", "target_game_id": "gba_hero_v2", "confirm": True})
            self.assertEqual(ok_rebind["status"], "success", ok_rebind)
            self.assertGreaterEqual(ok_rebind["data"]["moved_count"], 1)


if __name__ == "__main__":
    unittest.main()
