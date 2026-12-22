"""Regression tests for 0.5.5 A2 (S01, S02, S17) and A3 (S03, S04)."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "py_modules"))

import cloud_save
import gamewatch
import installed_games
import save_snapshots


class SaveSafetyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name).resolve()
        self.state = self.home / ".local/share/NewFreedeck"
        self.state.mkdir(parents=True)
        self.env = patch.dict(os.environ, {"HOME": str(self.home), "DECKY_USER_HOME": str(self.home)})
        self.env.start()
        self.addCleanup(self.env.stop)

    # ── A2 / S01: Shared GBA save folder isolation ──
    async def test_s01_gba_shared_save_dir_does_not_rollback_sibling_game(self):
        mgba_dir = self.home / ".local/share/mgba/saves"
        mgba_dir.mkdir(parents=True)
        rom_a = self.home / "roms/GameA.gba"
        rom_b = self.home / "roms/GameB.gba"
        rom_a.parent.mkdir(parents=True)
        rom_a.write_bytes(b"ROM_A")
        rom_b.write_bytes(b"ROM_B")

        save_a = mgba_dir / "GameA.sav"
        save_b = mgba_dir / "GameB.sav"
        save_a.write_bytes(b"A1")
        save_b.write_bytes(b"B1")

        installed_games.save_installed_games([
            {"game_id": "gba_a", "title": "Game A", "platform": "gba", "game_type": "emulator_rom", "rom_path": str(rom_a)},
            {"game_id": "gba_b", "title": "Game B", "platform": "gba", "game_type": "emulator_rom", "rom_path": str(rom_b)},
        ])

        with patch.object(save_snapshots.SaveScanner, "load_manifest", new_callable=AsyncMock, return_value={}):
            games = await save_snapshots.discover_games(str(self.home / "FreedeckGames"), "gba_a")
            snap = save_snapshots.create_snapshot(str(self.state), games["gba_a"], "snap-a1")
            self.assertEqual(snap["file_count"], 1)
            self.assertEqual(snap["scope"], "game")

            # Sibling B progresses to B2, Game A advances to A2
            save_a.write_bytes(b"A2")
            save_b.write_bytes(b"B2")

            preview = save_snapshots.preview_snapshot_restore(str(self.state), games["gba_a"], snap["snapshot_id"])
            self.assertEqual(preview["files"], [str(save_a)])
            self.assertEqual(preview["scope"], "game")

            res = save_snapshots.restore_snapshot(
                str(self.state),
                games["gba_a"],
                snap["snapshot_id"],
                expected_token=preview["preview_token"],
            )
            self.assertEqual(res["restored_files"], 1)
            self.assertEqual(save_a.read_bytes(), b"A1")
            self.assertEqual(save_b.read_bytes(), b"B2")

            # Platform-wide legacy/shared snapshot must refuse single-game overwrite without explicit opt-in
            games_plat = await save_snapshots.discover_games(str(self.home / "FreedeckGames"), "gba_a", scope="platform")
            plat_snap = save_snapshots.create_snapshot(str(self.state), games_plat["gba_a"], "plat")
            self.assertEqual(plat_snap["scope"], "platform")
            self.assertEqual(plat_snap["file_count"], 2)
            with self.assertRaises(ValueError):
                save_snapshots.restore_snapshot(str(self.state), games["gba_a"], plat_snap["snapshot_id"])

    # ── A2 / S02 & S17: Multi-root same filename + running process guard ──
    async def test_s02_and_s17_multi_root_slot_dat_and_running_guard(self):
        doc_dir = self.home / ".steam/steam/steamapps/compatdata/555/pfx/drive_c/users/steamuser/Documents"
        app_dir = self.home / ".steam/steam/steamapps/compatdata/555/pfx/drive_c/users/steamuser/AppData/Local"
        doc_dir.mkdir(parents=True)
        app_dir.mkdir(parents=True)
        slot_doc = doc_dir / "slot.dat"
        slot_app = app_dir / "slot.dat"
        slot_doc.write_bytes(b"doc-v1")
        slot_app.write_bytes(b"app-v1")

        game = {
            "game_id": "pc_555",
            "title": "PC MultiRoot",
            "platform": "pc",
            "install_dir": str(self.home / "FreedeckGames/PCMultiRoot"),
            "steam_exe": "/opt/games/pc555.exe",
            "steam_appid": 555,
            "game_type": "pc",
            "scope": "game",
            "affected_games": ["PC MultiRoot"],
            "roots": {doc_dir.resolve(): False, app_dir.resolve(): False},
            "restore_roots": {doc_dir.resolve(): False, app_dir.resolve(): False},
        }

        snap = save_snapshots.create_snapshot(str(self.state), game, "both-slots")
        self.assertEqual(snap["file_count"], 2)

        slot_doc.write_bytes(b"doc-v2")
        slot_app.write_bytes(b"app-v2")
        preview = save_snapshots.preview_snapshot_restore(str(self.state), game, snap["snapshot_id"])
        self.assertEqual(preview["file_count"], 2)

        # Fake /proc showing game PID running
        proc_root = self.home / "fake_proc"
        proc_pid = proc_root / "99999"
        proc_pid.mkdir(parents=True)
        (proc_pid / "cmdline").write_bytes(b"/opt/games/pc555.exe\0")
        (proc_pid / "environ").write_bytes(b"SteamAppId=555\0")

        with self.assertRaises(ValueError):
            save_snapshots.create_snapshot(str(self.state), game, "blocked", proc_root=str(proc_root))
        with self.assertRaises(ValueError):
            save_snapshots.restore_snapshot(
                str(self.state), game, snap["snapshot_id"], expected_token=preview["preview_token"], proc_root=str(proc_root)
            )
        # Running check fails closed: files remain at v2
        self.assertEqual(slot_doc.read_bytes(), b"doc-v2")
        self.assertEqual(slot_app.read_bytes(), b"app-v2")

        # Once stopped, restore places both slot.dat files into their distinct roots
        save_snapshots.restore_snapshot(
            str(self.state), game, snap["snapshot_id"], expected_token=preview["preview_token"]
        )
        self.assertEqual(slot_doc.read_bytes(), b"doc-v1")
        self.assertEqual(slot_app.read_bytes(), b"app-v1")

    # ── A3 / S02 & S03: Unified PC save paths, multi-root same.sav, AppData/Local mapping ──
    async def test_s02_s03_pc_cloud_save_preserves_four_same_sav_and_appdata_local(self):
        install_dir = self.home / "FreedeckGames/TestPC"
        (install_dir / "save").mkdir(parents=True)
        appid = 987654
        compat = self.home / ".steam/steam/steamapps/compatdata" / str(appid) / "pfx/drive_c/users/steamuser"
        for sub in ("Documents", "Saved Games", "AppData/Local"):
            (compat / sub).mkdir(parents=True)

        paths = cloud_save.resolve_pc_save_paths("TestPC", str(install_dir), appid)
        f_doc = compat / "Documents/same.sav"
        f_sg = compat / "Saved Games/same.sav"
        f_app_same = compat / "AppData/same.sav"
        f_inst = install_dir / "save/same.sav"
        f_local = compat / "AppData/Local/slot.sav"

        payloads = {
            f_doc: b"DOC_SAME",
            f_sg: b"SG_SAME",
            f_app_same: b"APP_SAME",
            f_inst: b"INST_SAME",
            f_local: b"APPDATA_LOCAL_SLOT",
        }
        for p, data in payloads.items():
            p.write_bytes(data)

        scanned = cloud_save._scan_save_files(paths)
        self.assertEqual(len(scanned), 5, scanned)

        # Build remote manifest as uploaded by upload_game
        manifest = {}
        blobs = {}
        for key, (src_path, md5) in scanned.items():
            fid = f"fid-{len(blobs)}"
            manifest[key] = {"md5": md5, "file_id": fid}
            blobs[fid] = Path(src_path).read_bytes()

        # Wipe local files to simulate clean reinstall before restore
        for p in payloads:
            p.unlink()

        engine = cloud_save.CloudSyncEngine(
            type("S", (), {"ensure_valid": AsyncMock(return_value=object())})(),
            object(),
        )
        engine._ensure_game_dir = AsyncMock(return_value="gdir")
        engine._download_manifest_json = AsyncMock(return_value=manifest)

        async def handle_dl(request):
            fid = request.query["fid"]
            return web.Response(status=200, body=blobs[fid])

        app = web.Application()
        app.router.add_get("/dl", handle_dl)
        async with TestServer(app) as srv:
            engine._tianyi_get_download_url = AsyncMock(side_effect=lambda _c, fid, _d: str(srv.make_url(f"/dl?fid={fid}")))
            dl_res = await engine.download_game("TestPC_id", paths)

        self.assertEqual(dl_res["status"], "ok")
        self.assertEqual(dl_res["count"], 5)
        for p, expected_bytes in payloads.items():
            self.assertEqual(p.read_bytes(), expected_bytes, f"wrong restore at {p}")

        # Also verify legacy "Local/slot.sav" unprefixed key lands in AppData/Local rather than Documents/Local
        t_root, t_rel = cloud_save._game_save_target(paths, "Local/slot.sav")
        self.assertEqual(Path(t_root), compat / "AppData")
        self.assertEqual(t_rel, "Local/slot.sav")

        # Ambiguous unprefixed legacy "same.sav" across multiple roots requires user selection without clobbering
        engine._download_manifest_json = AsyncMock(return_value={"same.sav": hashlib.md5(b"OLD").hexdigest()})
        f_doc.write_bytes(b"KEEP_DOC")
        ambig = await engine.download_game("TestPC_id", paths, force=True)
        self.assertEqual(ambig["status"], "need_root_selection")
        self.assertEqual(f_doc.read_bytes(), b"KEEP_DOC")

    # ── A3 / S04: Pending conflict locks auto-upload & reversible conflict resolve ──
    async def test_s04_pending_conflict_blocks_upload_and_keeps_backup_on_resolve(self):
        save_dir = self.home / "saves"
        save_dir.mkdir()
        sav = save_dir / "slot.sav"
        sav.write_bytes(b"local-unsynced")

        idx = cloud_save.LocalIndex()
        idx.mark_confirm(
            "g_conflict",
            "conflict",
            cloud_files=[{"name": "slot.sav", "md5": "deadbeef"}],
            local_files=[{"name": "slot.sav", "md5": "12345678"}],
        )

        engine = cloud_save.CloudSyncEngine(
            type("S", (), {"ensure_valid": AsyncMock(return_value=object())})(),
            object(),
        )
        engine._ensure_game_dir = AsyncMock()
        engine._tianyi_upload_file = AsyncMock()
        engine._upload_manifest_json = AsyncMock()

        blocked = await engine.upload_game("g_conflict", [str(save_dir)])
        self.assertEqual(blocked["status"], "conflict_pending")
        self.assertTrue(blocked["blocked"])
        engine._tianyi_upload_file.assert_not_called()
        engine._upload_manifest_json.assert_not_called()
        self.assertIsNotNone(cloud_save.LocalIndex().get_confirm("g_conflict"))

        # Resolving with missing local_paths must fail and NOT clear confirm
        failed_res = await engine.resolve_conflict("g_conflict", "use_cloud", [])
        self.assertEqual(failed_res["status"], "error")
        self.assertIsNotNone(cloud_save.LocalIndex().get_confirm("g_conflict"))

        # Resolving with use_cloud creates reversible backup before overwriting and clears confirm only on success
        cloud_bytes = b"cloud-winner"
        engine._download_manifest_json = AsyncMock(
            return_value={"slot.sav": {"md5": hashlib.md5(cloud_bytes).hexdigest(), "file_id": "c1"}}
        )
        app = web.Application()
        app.router.add_get("/c1", lambda _req: web.Response(status=200, body=cloud_bytes))
        async with TestServer(app) as srv:
            engine._tianyi_get_download_url = AsyncMock(return_value=str(srv.make_url("/c1")))
            resolved = await engine.resolve_conflict("g_conflict", "use_cloud", [str(save_dir)])

        self.assertEqual(resolved["status"], "ok")
        self.assertTrue(resolved["resolved"])
        self.assertEqual(sav.read_bytes(), cloud_bytes)
        self.assertTrue(Path(resolved["backup_path"]).is_dir())
        backup_files = list((Path(resolved["backup_path"]) / "files").glob("*"))
        self.assertEqual(len(backup_files), 1)
        self.assertEqual(backup_files[0].read_bytes(), b"local-unsynced")
        self.assertIsNone(cloud_save.LocalIndex().get_confirm("g_conflict"))


if __name__ == "__main__":
    unittest.main()
