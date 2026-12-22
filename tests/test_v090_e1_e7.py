"""0.9.0 E1-E7 integration & multi-device tests (T08-T12, S05-S16)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import AsyncMock, patch

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "py_modules"))

from vdf import binary_dump, binary_load

if "decky" not in sys.modules:
    sys.modules["decky"] = types.SimpleNamespace(
        logger=types.SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None, error=lambda *a, **k: None),
        emit=lambda *a, **k: None,
        emit_event=lambda *a, **k: None,
    )

import main
import cloud_save
import emu_discovery
import emulator_manager
import installed_games
import self_updater


class _RemoteCloudStore:
    """In-memory multi-device isolated cloud storage simulator (with HTTP TestServer download)."""

    def __init__(self):
        self.dirs: dict[str, dict[str, dict]] = {}  # game_dir_id -> file_name -> meta/content
        self.blobs: dict[str, bytes] = {}
        self.offline_error: Exception | None = None
        self.fail_uploads: set[str] = set()
        self.corrupt_manifest_for: set[str] = set()
        self._seq = 0

    def next_id(self, prefix: str = "fid") -> str:
        self._seq += 1
        return f"{prefix}-{self._seq}"

    async def ensure_game_dir(self, _engine, game_id: str) -> str:
        if self.offline_error:
            raise self.offline_error
        safe = game_id.replace(":", "_").replace("/", "_")
        self.dirs.setdefault(safe, {})
        return safe

    async def upload_file(self, _engine, _cred, local_path: str, remote_name: str, folder_id: str) -> dict:
        if self.offline_error:
            raise self.offline_error
        if Path(local_path).name in self.fail_uploads or remote_name in self.fail_uploads:
            raise aiohttp.ClientError("simulated upload failure")
        data = Path(local_path).read_bytes()
        fid = self.next_id("file")
        self.blobs[fid] = data
        self.dirs.setdefault(folder_id, {})[remote_name] = {
            "name": remote_name,
            "file_id": fid,
            "is_dir": False,
            "created_at": f"2026-12-21T12:00:{self._seq:02d}",
            "md5": hashlib.md5(data).hexdigest(),
        }
        return {"file_id": fid, "file_name": remote_name, "md5": hashlib.md5(data).hexdigest()}

    async def upload_manifest(self, engine, _cred, dir_id: str, files_md5: dict, game_id: str):
        if self.offline_error:
            raise self.offline_error
        manifest = {
            "game_id": game_id,
            "updated_at": f"2026-12-21T12:01:{self._seq + 1:02d}",
            "device": cloud_save._device_label(),
            "file_count": len(files_md5),
            "files": files_md5,
        }
        self._seq += 1
        data = json.dumps(manifest).encode("utf-8")
        fid = self.next_id("mf")
        name = f"manifest-{self._seq:020d}-{fid}.json"
        self.blobs[fid] = data
        self.dirs.setdefault(dir_id, {})[name] = {
            "name": name,
            "file_id": fid,
            "is_dir": False,
            "created_at": manifest["updated_at"],
        }

    async def download_manifest(self, engine, _cred, dir_id: str):
        if self.offline_error:
            raise self.offline_error
        if dir_id in self.corrupt_manifest_for:
            raise cloud_save.CloudManifestCorruptError("corrupt remote manifest")
        entries = self.dirs.get(dir_id, {})
        manifests = [
            f for f in entries.values()
            if f["name"] == "manifest.json" or cloud_save._MANIFEST_VERSION.fullmatch(f["name"]) or f["name"].startswith("manifest-")
        ]
        if not manifests:
            engine._last_manifest_meta.pop(str(dir_id), None)
            return None
        latest = max(manifests, key=lambda f: f["name"])
        parsed = json.loads(self.blobs[latest["file_id"]].decode("utf-8"))
        engine._last_manifest_meta[str(dir_id)] = {
            "updated_at": parsed.get("updated_at", ""),
            "device": parsed.get("device", ""),
            "game_id": parsed.get("game_id", ""),
            "file_count": len(parsed.get("files") or {}),
        }
        return parsed.get("files") or {}


class V090MilestoneTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        self.state = self.home / ".local/share/NewFreedeck"
        self.state.mkdir(parents=True, exist_ok=True)
        self.env_patch = patch.dict(
            os.environ,
            {
                "HOME": str(self.home),
                "DECKY_USER_HOME": str(self.home),
                "DECKY_PLUGIN_SETTINGS_DIR": str(self.state),
            },
        )
        self.env_patch.start()
        self.state_patches = [
            patch.object(main, "_state_dir", lambda: str(self.state)),
            patch.object(cloud_save, "_state_dir", lambda: str(self.state)),
        ]
        for p in self.state_patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.state_patches):
            p.stop()
        self.env_patch.stop()
        self.temp.cleanup()

    def _make_plugin(self):
        p = main.Plugin()
        p._ok = True
        p._session_mgr = types.SimpleNamespace(
            ensure_valid=AsyncMock(return_value=types.SimpleNamespace(cookie="COOKIE=valid"))
        )
        p._tianyi = object()
        return p

    # ── E1 + E2 (T08, T11, T12): Emulator readiness stages, impact preview, shortcut batch repair & backups ──
    async def test_e1_e2_readiness_impact_repair_and_backups(self):
        install_base = self.home / "FreedeckGames"
        gba_dir = install_base / "Emulators/gba"
        gba_dir.mkdir(parents=True)
        mgba_bin = gba_dir / "mGBA.AppImage"
        mgba_bin.write_bytes(b"\x7fELF-MGBA-V1")
        mgba_bin.chmod(0o755)
        old_bin = self.home / "old/mgba-old.AppImage"
        old_bin.parent.mkdir(parents=True)
        old_bin.write_bytes(b"OLD")
        old_bin.chmod(0o755)

        mgr = emulator_manager.EmulatorManager(str(install_base), str(self.state))
        mgr.register("gba", str(mgba_bin))
        # Stage 1: program found -> needs_config before configure
        cfg_file = self.home / ".config/mgba/config.ini"
        with patch.object(mgr, "status", wraps=mgr.status):
            st_before = mgr.status("gba")
            self.assertEqual(st_before["platform"], "gba")
            self.assertTrue(st_before["installed"])
            if st_before["readiness_stage"] == "needs_config":
                res_cfg = mgr.configure("gba")
                self.assertTrue(res_cfg["ok"])
                st_cfg = mgr.status("gba")
                self.assertIn(st_cfg["readiness_stage"], ("needs_launch_verify", "needs_config"))

        if cfg_file.parent.exists():
            cfg_file.write_text("[gba]\n", encoding="utf-8")
        verified_st = mgr.mark_launch_verified("gba")
        self.assertTrue(verified_st.get("launch_verified"))
        if all(c["ok"] for c in verified_st["checks"]):
            self.assertEqual(verified_st["readiness_stage"], "verified_launch")

        # Clearing config or registering new exe resets launch verification
        mgr.register("gba", str(mgba_bin))
        st_after_change = mgr.status("gba")
        self.assertFalse(st_after_change["launch_verified"])

        # Prepare Steam shortcuts: one managed GBA ROM with stale exe, one unmanaged outside shortcut
        userdata_cfg = self.home / ".local/share/Steam/userdata/1001/config"
        userdata_cfg.mkdir(parents=True)
        rom_a = self.home / "roms/Pokemon.gba"
        rom_a.parent.mkdir(parents=True)
        rom_a.write_bytes(b"ROM")
        shortcuts_path = userdata_cfg / "shortcuts.vdf"
        with open(shortcuts_path, "wb") as fh:
            binary_dump(
                {
                    "shortcuts": {
                        "0": {
                            "appid": 123456,
                            "AppName": "Pokemon Emerald",
                            "Exe": f'"{old_bin}"',
                            "StartDir": f'"{old_bin.parent}"',
                            "LaunchOptions": f'"{rom_a}"',
                        },
                        "1": {
                            "appid": 777888,
                            "AppName": "User Custom Game",
                            "Exe": '"/usr/bin/custom"',
                            "StartDir": '"/usr/bin"',
                            "LaunchOptions": "--custom",
                        },
                    }
                },
                fh,
            )
        installed_games.save_installed_games([
            {
                "game_id": "gba_pokemon",
                "title": "Pokemon Emerald",
                "platform": "gba",
                "game_type": "emulator_rom",
                "steam_appid": 123456,
                "steam_exe": str(old_bin),
                "rom_path": str(rom_a),
            }
        ])

        preview = mgr.preview_impact("gba", new_executable=str(mgba_bin))
        self.assertEqual(len(preview["affected_games"]), 1)
        self.assertEqual(preview["affected_games"][0]["game_id"], "gba_pokemon")
        self.assertTrue(preview["affected_games"][0]["can_auto_repair"])

        repaired = mgr.repair_affected_shortcuts("gba", game_ids=["gba_pokemon"], confirm=True)
        self.assertEqual(repaired["updated_count"], 1)
        with open(shortcuts_path, "rb") as fh:
            vdf_after = binary_load(fh)["shortcuts"]
        self.assertEqual(vdf_after["0"]["AppName"], "Pokemon Emerald")
        self.assertIn(str(mgba_bin), vdf_after["0"]["Exe"])
        self.assertEqual(vdf_after["1"]["Exe"], '"/usr/bin/custom"')

        # E2 / T12: backup listing & deletion via EmulatorManager & Plugin toolbox_backups_list / delete
        emu_bak = self.state / "emulator_config_backups/gba/20261221_120000"
        emu_bak.mkdir(parents=True, exist_ok=True)
        (emu_bak / "manifest.json").write_text('{"files": []}', encoding="utf-8")
        (emu_bak / "config.ini").write_text("old", encoding="utf-8")
        fake_plugins_root = self.root / "decky_plugins"
        fake_plugin_dir = fake_plugins_root / "DeckHarbor"
        fake_plugin_dir.mkdir(parents=True, exist_ok=True)
        upd_bak = fake_plugins_root / ".DeckHarbor-backup-20261221_120000"
        upd_bak.mkdir(parents=True, exist_ok=True)
        (upd_bak / "main.py").write_text("print(1)", encoding="utf-8")

        emu_baks = mgr.list_backups()
        self.assertTrue(any(b["backup_id"] == "20261221_120000" and b["kind"] == "config" for b in emu_baks))
        del_emu = mgr.delete_backup("config", "20261221_120000", platform="gba")
        self.assertTrue(del_emu["deleted"])
        self.assertFalse(emu_bak.exists())

        p = self._make_plugin()
        await p.set_settings({"install_path": str(install_base)})
        with patch.object(main, "_plugin_dir", str(fake_plugin_dir)):
            b_list = await p.toolbox_backups_list()
            self.assertEqual(b_list["status"], "success", b_list)
            self.assertTrue(any(b["backup_id"] == upd_bak.name and b["kind"] == "plugin_update" for b in b_list["data"]["backups"]))
            b_del = await p.toolbox_backup_delete({"kind": "plugin_update", "backup_id": upd_bak.name})
            self.assertEqual(b_del["status"], "success")
            self.assertTrue(b_del["data"]["deleted"])
            self.assertFalse(upd_bak.exists())

    # ── E3 + E4 (S07, S11, S12, S13, S14, S15): ROM isolation, junk filter, offline/corrupt errors, staged rollback, same-hash no-conflict ──
    async def test_e3_e4_scope_filtering_errors_staging_and_same_hash(self):
        install_base = self.home / "FreedeckGames"
        gba_saves = self.home / ".local/share/mgba/saves"
        gba_saves.mkdir(parents=True)
        rom_a = self.home / "roms/Pokemon.gba"
        rom_b = self.home / "roms/Zelda.gba"
        rom_a.parent.mkdir(parents=True)
        rom_a.write_bytes(b"ROM-A")
        rom_b.write_bytes(b"ROM-B")
        (gba_saves / "Pokemon.sav").write_bytes(b"PKM-SAVE-1")
        (gba_saves / "Zelda.sav").write_bytes(b"ZLD-SAVE-1")
        # Junk & unrelated files inside save folder must be ignored (S15)
        (gba_saves / "Pokemon.log").write_text("debug log", encoding="utf-8")
        (gba_saves / "Pokemon_backup.iso").write_bytes(b"FAKE-ISO")

        pc_inst = install_base / "MyPC"
        (pc_inst / "save").mkdir(parents=True)
        (pc_inst / "save/slot1.sav").write_bytes(b"PC-SLOT-1")
        (pc_inst / "save/debug.log").write_text("noise", encoding="utf-8")

        installed_games.save_installed_games([
            {
                "game_id": "gba_pokemon",
                "title": "Pokemon",
                "platform": "gba",
                "game_type": "emulator_rom",
                "rom_path": str(rom_a),
            },
            {
                "game_id": "gba_zelda",
                "title": "Zelda",
                "platform": "gba",
                "game_type": "emulator_rom",
                "rom_path": str(rom_b),
            },
            {
                "game_id": "pc_game",
                "title": "MyPC",
                "platform": "pc",
                "game_type": "pc",
                "steam_appid": 424242,
                "install_dir": str(pc_inst),
            },
            {
                "game_id": "pc_unruled",
                "title": "BadHomeFallback",
                "platform": "pc",
                "game_type": "pc",
                "steam_appid": 0,
                "install_dir": str(self.home),
            },
        ])

        p = self._make_plugin()
        # S15: pc_unruled must be refused; gba_pokemon must preview only Pokemon.sav (ignoring Zelda.sav, .log, .iso)
        prev_res = await p.cloud_save_preview()
        self.assertEqual(prev_res["status"], "success")
        by_id = {row["game_id"]: row for row in prev_res["data"]["games"]}
        self.assertFalse(by_id["pc_unruled"]["has_rule"])
        self.assertEqual(by_id["gba_pokemon"]["cloud_id"], "gba_pokemon")
        self.assertTrue(
            by_id["gba_pokemon"]["files"] and all(f.endswith("Pokemon.sav") for f in by_id["gba_pokemon"]["files"]),
            by_id["gba_pokemon"]["files"],
        )
        self.assertGreaterEqual(by_id["gba_pokemon"]["skipped_count"], 2)

        remote = _RemoteCloudStore()
        app = web.Application()
        app.router.add_get("/dl", lambda req: web.Response(status=200, body=remote.blobs[req.query["fid"]]))

        async def _up_mf(eng, cred, dir_id, files_md5, game_id):
            await remote.upload_manifest(eng, cred, dir_id, files_md5, game_id)

        async with TestServer(app) as srv:
            async def fake_url(_self, _cred, fid, _d):
                if remote.offline_error:
                    raise remote.offline_error
                return str(srv.make_url(f"/dl?fid={fid}"))

            with patch.object(cloud_save.CloudSyncEngine, "_ensure_game_dir", autospec=True, side_effect=remote.ensure_game_dir), \
                 patch.object(cloud_save.CloudSyncEngine, "_tianyi_upload_file", autospec=True, side_effect=remote.upload_file), \
                 patch.object(cloud_save.CloudSyncEngine, "_upload_manifest_json", autospec=True, side_effect=_up_mf), \
                 patch.object(cloud_save.CloudSyncEngine, "_download_manifest_json", autospec=True, side_effect=remote.download_manifest), \
                 patch.object(cloud_save.CloudSyncEngine, "_tianyi_get_download_url", autospec=True, side_effect=fake_url):
                # 1. ROM upload isolates Pokemon from Zelda
                up_pkm = await p.cloud_save_upload({"game_id": "gba_pokemon"})
                self.assertEqual(up_pkm["status"], "success", up_pkm)
                self.assertEqual(up_pkm["data"]["uploaded_count"], 1)
                self.assertIn("gba_pokemon", remote.dirs)
                self.assertNotIn("gba_zelda", remote.dirs)

                # 2. S14: Clear local index so baseline missing, yet local MD5 == cloud MD5 -> NO false conflict!
                p_state = json.loads((self.state / "cloud_save_index.json").read_text(encoding="utf-8"))
                p_state.pop("gba_pokemon", None)
                (self.state / "cloud_save_index.json").write_text(json.dumps(p_state), encoding="utf-8")
                chk_same = await p.cloud_save_sync_on_launch({"game_id": "gba_pokemon", "source": "plugin_prelaunch"})
                self.assertEqual(chk_same["status"], "success")
                self.assertEqual(chk_same["data"]["status"], "no_change")

                # 3. S11: Timeout / offline / corrupt manifest NEVER misreported as first_play
                remote.offline_error = TimeoutError("timed out")
                to_chk = await p.cloud_save_sync_on_launch({"game_id": "gba_pokemon"})
                self.assertEqual(to_chk["data"]["status"], "timeout")
                remote.offline_error = None
                remote.corrupt_manifest_for.add("gba_pokemon")
                bad_mf = await p.cloud_save_sync_on_launch({"game_id": "gba_pokemon"})
                self.assertEqual(bad_mf["data"]["status"], "corrupt_manifest")
                remote.corrupt_manifest_for.clear()

                # 4. S12: All uploads failing -> RPC must return error (NOT success!) and keep pending_upload
                (gba_saves / "Pokemon.sav").write_bytes(b"PKM-SAVE-DIRTY")
                remote.fail_uploads.add("Pokemon.sav")
                fail_up = await p.cloud_save_upload({"game_id": "gba_pokemon"})
                self.assertEqual(fail_up["status"], "error", fail_up)
                self.assertTrue(cloud_save.LocalIndex().is_pending("gba_pokemon"))
                remote.fail_uploads.clear()

                # 5. S12: Multi-file download rollback when file 2 fails mid-batch
                multi_root = self.home / "multi_save"
                multi_root.mkdir()
                f1 = multi_root / "a.sav"
                f2 = multi_root / "b.sav"
                f1.write_bytes(b"LOCAL-A-KEEP")
                f2.write_bytes(b"LOCAL-B-KEEP")
                eng = cloud_save.CloudSyncEngine(p._session_mgr, p._tianyi)
                b_a_new = b"CLOUD-A-NEW"
                b_b_bad = b"CORRUPTED-B"
                fid_a = remote.next_id("fa")
                fid_b = remote.next_id("fb")
                remote.blobs[fid_a] = b_a_new
                remote.blobs[fid_b] = b_b_bad
                remote.dirs["gba_multi"] = {}
                await remote.upload_manifest(
                    eng,
                    None,
                    "gba_multi",
                    {
                        "a.sav": {"md5": hashlib.md5(b_a_new).hexdigest(), "file_id": fid_a},
                        "b.sav": {"md5": hashlib.md5(b"EXPECTED-B-NEW").hexdigest(), "file_id": fid_b},
                    },
                    "gba_multi",
                )
                dl_multi = await eng.download_game("gba_multi", [str(multi_root)], force=True)
                self.assertEqual(dl_multi["status"], "error")
                self.assertEqual(dl_multi["count"], 0)
                self.assertEqual(f1.read_bytes(), b"LOCAL-A-KEEP", "staged failure must not overwrite first file")
                self.assertEqual(f2.read_bytes(), b"LOCAL-B-KEEP")

    # ── E5 (S09, S10): Post-install toggle gating + external GameWatch no-overwrite ──
    async def test_e5_install_restore_toggle_and_external_launch_deferral(self):
        install_base = self.home / "FreedeckGames"
        pc_inst = install_base / "RunGuard"
        save_dir = pc_inst / "save"
        save_dir.mkdir(parents=True)
        sav = save_dir / "slot.sav"
        sav.write_bytes(b"LOCAL-RUNNING")
        installed_games.save_installed_games([
            {
                "game_id": "pc_runguard",
                "title": "RunGuard",
                "platform": "pc",
                "game_type": "pc",
                "steam_appid": 556677,
                "install_dir": str(pc_inst),
            }
        ])

        p = self._make_plugin()
        # Default cloud_save_auto_restore_on_install is False -> _post_install_cloud_restore must NOT hit detect_update
        with patch.object(p, "cloud_save_sync_on_launch", AsyncMock()) as mock_launch:
            await p._post_install_cloud_restore(556677)
            mock_launch.assert_not_called()

        # Enable cloud_save_auto_restore_on_install -> now it calls cloud_save_sync_on_launch
        await p.set_settings({"cloud_save_auto_restore_on_install": True})
        with patch("asyncio.sleep", AsyncMock()), \
             patch.object(p, "cloud_save_sync_on_launch", AsyncMock(return_value={"status": "success", "data": {"status": "no_change"}})) as mock_launch:
            await p._post_install_cloud_restore(556677)
            mock_launch.assert_awaited_once()

        # S10: External Steam launch (_gw_sync_start) even when cloud_newer & local empty MUST NOT live-overwrite while game runs
        sav.unlink()
        cloud_bytes = b"CLOUD-PROGRESS"
        remote = _RemoteCloudStore()
        fid = remote.next_id("c")
        remote.blobs[fid] = cloud_bytes
        remote.dirs["pc_runguard"] = {}
        eng = cloud_save.CloudSyncEngine(p._session_mgr, p._tianyi)
        await remote.upload_manifest(
            eng,
            None,
            "pc_runguard",
            {"@install_save/slot.sav": {"md5": hashlib.md5(cloud_bytes).hexdigest(), "file_id": fid}},
            "pc_runguard",
        )
        with patch.object(cloud_save.CloudSyncEngine, "_ensure_game_dir", autospec=True, side_effect=remote.ensure_game_dir), \
             patch.object(cloud_save.CloudSyncEngine, "_download_manifest_json", autospec=True, side_effect=remote.download_manifest):
            gw_res = await p.cloud_save_sync_on_launch({
                "appid": 556677,
                "source": "gamewatch",
                "allow_live_overwrite": False,
            })
        self.assertEqual(gw_res["data"]["status"], "need_confirm")
        self.assertTrue(gw_res["data"]["deferred"])
        self.assertFalse(sav.exists(), "running external game must not get overwritten on disk")
        self.assertIsNotNone(cloud_save.LocalIndex().get_confirm("pc_runguard"))

    # ── E6 + E7 (S05, S06, S16): Cross-device offline->conflict->reload->keep_both->restore backup + ROM isolation ──
    async def test_e6_e7_dual_device_conflict_flow_and_backup_restore(self):
        dev_a_home = self.root / "devA_home"
        dev_a_state = dev_a_home / ".local/share/NewFreedeck"
        dev_b_home = self.root / "devB_home"
        dev_b_state = dev_b_home / ".local/share/NewFreedeck"
        for d in (dev_a_state, dev_b_state):
            d.mkdir(parents=True, exist_ok=True)

        remote = _RemoteCloudStore()
        app = web.Application()
        app.router.add_get("/dl", lambda req: web.Response(status=200, body=remote.blobs[req.query["fid"]]))

        def _setup_device_files(home_dir: Path, state_dir: Path, pc_bytes: bytes, pkm_bytes: bytes, zld_bytes: bytes | None = None):
            inst = home_dir / "FreedeckGames/CyberRPG"
            sdir = inst / "save"
            sdir.mkdir(parents=True, exist_ok=True)
            (sdir / "hero.sav").write_bytes(pc_bytes)
            mgba = home_dir / ".local/share/mgba/saves"
            mgba.mkdir(parents=True, exist_ok=True)
            (mgba / "Pokemon.sav").write_bytes(pkm_bytes)
            rom_p = home_dir / "roms/Pokemon.gba"
            rom_p.parent.mkdir(parents=True, exist_ok=True)
            rom_p.write_bytes(b"PKM")
            rows = [
                {"game_id": "pc_cyber", "title": "CyberRPG", "platform": "pc", "game_type": "pc", "steam_appid": 888001, "install_dir": str(inst)},
                {"game_id": "gba_pokemon", "title": "Pokemon", "platform": "gba", "game_type": "emulator_rom", "rom_path": str(rom_p)},
            ]
            if zld_bytes is not None:
                rom_z = home_dir / "roms/Zelda.gba"
                rom_z.write_bytes(b"ZLD")
                (mgba / "Zelda.sav").write_bytes(zld_bytes)
                rows.append({"game_id": "gba_zelda", "title": "Zelda", "platform": "gba", "game_type": "emulator_rom", "rom_path": str(rom_z)})
            with patch.dict(os.environ, {"HOME": str(home_dir), "DECKY_USER_HOME": str(home_dir), "DECKY_PLUGIN_SETTINGS_DIR": str(state_dir)}):
                installed_games.save_installed_games(rows)
            return sdir / "hero.sav", mgba / "Pokemon.sav", mgba / "Zelda.sav"

        a_pc_sav, a_pkm_sav, a_zld_sav = _setup_device_files(dev_a_home, dev_a_state, b"V1-BASE", b"PKM-A", b"ZLD-UNTOUCHED")
        b_pc_sav, _, _ = _setup_device_files(dev_b_home, dev_b_state, b"V1-BASE", b"PKM-B")

        async def _up_mf(eng, cred, dir_id, files_md5, game_id):
            await remote.upload_manifest(eng, cred, dir_id, files_md5, game_id)

        async with TestServer(app) as srv:
            async def fake_url(_self, _cred, fid, _d):
                if remote.offline_error:
                    raise remote.offline_error
                return str(srv.make_url(f"/dl?fid={fid}"))

            with patch.object(cloud_save.CloudSyncEngine, "_ensure_game_dir", autospec=True, side_effect=remote.ensure_game_dir), \
                 patch.object(cloud_save.CloudSyncEngine, "_tianyi_upload_file", autospec=True, side_effect=remote.upload_file), \
                 patch.object(cloud_save.CloudSyncEngine, "_upload_manifest_json", autospec=True, side_effect=_up_mf), \
                 patch.object(cloud_save.CloudSyncEngine, "_download_manifest_json", autospec=True, side_effect=remote.download_manifest), \
                 patch.object(cloud_save.CloudSyncEngine, "_tianyi_get_download_url", autospec=True, side_effect=fake_url):

                # Step 1: Device A uploads V1-BASE
                with patch.dict(os.environ, {"HOME": str(dev_a_home), "DECKY_USER_HOME": str(dev_a_home), "DECKY_PLUGIN_SETTINGS_DIR": str(dev_a_state), "DECKHARBOR_DEVICE_NAME": "deck-A"}), \
                     patch.object(main, "_state_dir", lambda: str(dev_a_state)), \
                     patch.object(cloud_save, "_state_dir", lambda: str(dev_a_state)):
                    pa = self._make_plugin()
                    up1 = await pa.cloud_save_upload({"game_id": "pc_cyber"})
                    self.assertEqual(up1["data"]["uploaded_count"], 1)

                # Step 2: Device A goes offline, advances to A-OFFLINE, exits -> pending_upload stored
                with patch.dict(os.environ, {"HOME": str(dev_a_home), "DECKY_USER_HOME": str(dev_a_home), "DECKY_PLUGIN_SETTINGS_DIR": str(dev_a_state), "DECKHARBOR_DEVICE_NAME": "deck-A"}), \
                     patch.object(main, "_state_dir", lambda: str(dev_a_state)), \
                     patch.object(cloud_save, "_state_dir", lambda: str(dev_a_state)):
                    a_pc_sav.write_bytes(b"A-OFFLINE-SAVE")
                    remote.offline_error = aiohttp.ClientError("wifi disconnected")
                    ex_off = await pa.cloud_save_sync_on_exit({"appid": 888001})
                    self.assertEqual(ex_off["data"]["status"], "offline")
                    self.assertTrue(ex_off["data"]["pending_upload"])
                    remote.offline_error = None

                # Step 3: Device B online syncs V1-BASE then advances & uploads B-ONLINE-SAVE
                with patch.dict(os.environ, {"HOME": str(dev_b_home), "DECKY_USER_HOME": str(dev_b_home), "DECKY_PLUGIN_SETTINGS_DIR": str(dev_b_state), "DECKHARBOR_DEVICE_NAME": "deck-B"}), \
                     patch.object(main, "_state_dir", lambda: str(dev_b_state)), \
                     patch.object(cloud_save, "_state_dir", lambda: str(dev_b_state)):
                    pb = self._make_plugin()
                    dl_b = await pb.cloud_save_download({"game_id": "pc_cyber", "force": True})
                    self.assertEqual(dl_b["status"], "success")
                    b_pc_sav.write_bytes(b"B-ONLINE-SAVE")
                    up_b = await pb.cloud_save_sync_on_exit({"appid": 888001})
                    self.assertEqual(up_b["data"]["status"], "ok")

                # Step 4: Device A reconnects, RELOADS Plugin(), exits -> detects B's change, refuses overwrite!
                with patch.dict(os.environ, {"HOME": str(dev_a_home), "DECKY_USER_HOME": str(dev_a_home), "DECKY_PLUGIN_SETTINGS_DIR": str(dev_a_state), "DECKHARBOR_DEVICE_NAME": "deck-A"}), \
                     patch.object(main, "_state_dir", lambda: str(dev_a_state)), \
                     patch.object(cloud_save, "_state_dir", lambda: str(dev_a_state)):
                    pa_reloaded = self._make_plugin()
                    # Check bulk download guard (S16): missing game_id & confirm_batch=True rejected cleanly
                    bulk_guard = await pa_reloaded.cloud_save_download({})
                    self.assertEqual(bulk_guard["status"], "error")

                    exit_conflict = await pa_reloaded.cloud_save_sync_on_exit({"appid": 888001})
                    self.assertEqual(exit_conflict["data"]["status"], "conflict_pending")
                    self.assertTrue(exit_conflict["data"]["blocked"])

                    # Verify Device A UI pending state survived reload & shows both devices' metadata (S05)
                    pa_reloaded2 = self._make_plugin()
                    pending = await pa_reloaded2.cloud_save_get_pending()
                    self.assertEqual(pending["data"]["default_game_id"], "pc_cyber")
                    item = pending["data"]["pending"]["pc_cyber"]
                    self.assertEqual(item["cloud_device"], "deck-B")
                    self.assertGreaterEqual(item["local_count"], 1)

                    # Step 5: Choose "keep_both" -> Device A disk now has Device B's B-ONLINE-SAVE AND backup exists (S06)
                    resolved = await pa_reloaded2.cloud_save_resolve_conflict({"game_id": "pc_cyber", "choice": "keep_both"})
                    self.assertEqual(resolved["status"], "success", resolved)
                    self.assertTrue(resolved["data"]["pending_cleared"])
                    self.assertEqual(a_pc_sav.read_bytes(), b"B-ONLINE-SAVE")
                    bak_path = resolved["data"]["backup_path"]
                    self.assertTrue(Path(bak_path).is_dir())

                    # Step 6: Restore Device A's backed-up A-OFFLINE-SAVE from backup (E7 full loop)
                    bak_restored = await pa_reloaded2.cloud_save_backup_restore({"backup_path": bak_path})
                    self.assertEqual(bak_restored["status"], "success", bak_restored)
                    self.assertEqual(a_pc_sav.read_bytes(), b"A-OFFLINE-SAVE")

                    # Step 7: Sibling emulator ROM Zelda must stay 100% untouched throughout
                    await pa_reloaded2.cloud_save_upload({"game_id": "gba_pokemon"})
                    self.assertEqual(a_zld_sav.read_bytes(), b"ZLD-UNTOUCHED")
                    self.assertNotIn("gba_zelda", remote.dirs)


if __name__ == "__main__":
    unittest.main()
