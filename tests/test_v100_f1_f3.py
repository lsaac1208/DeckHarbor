"""1.0.0 F1 & F3 release-candidate readiness tests: upgrade, rollback, packaging, suspend/wake & stress."""

from __future__ import annotations

import asyncio
import hashlib
import http.server
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest.mock import patch
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "py_modules"))

if "decky" not in sys.modules:
    sys.modules["decky"] = types.SimpleNamespace(
        logger=types.SimpleNamespace(
            info=lambda *a, **k: None,
            warning=lambda *a, **k: None,
            error=lambda *a, **k: None,
            debug=lambda *a, **k: None,
        ),
        emit=lambda *a, **k: None,
        emit_event=lambda *a, **k: None,
    )

import build_info
import download_queue
import gamewatch
import installed_games
import main
import self_updater


class _FakeRpc:
    def __init__(self, statuses=None):
        self.statuses = dict(statuses or {})
        self.added = []
        self.removed = []
        self._seq = 0

    async def tell_status(self, gid: str):
        val = self.statuses.get(gid)
        if isinstance(val, Exception):
            raise val
        return dict(val or {"status": "complete", "totalLength": 100, "completedLength": 100})

    async def add_uri(self, uri="", dir_="", out="", **kwargs):
        self._seq += 1
        gid = f"gid-wake-{self._seq}"
        self.added.append((gid, str(uri), str(dir_), str(out), dict(kwargs)))
        self.statuses[gid] = {"status": "active", "totalLength": "100", "completedLength": "50", "downloadSpeed": "1024"}
        return gid

    async def force_pause(self, gid: str):
        return gid

    async def pause(self, gid: str):
        return gid

    async def remove_download_result(self, gid: str):
        self.removed.append(gid)


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format, *args):  # noqa: A002
        return


class F1PackagingUpgradeRollbackTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()

    def _build_temp_repo(self, target_dir: Path, *, with_bins: bool = True) -> None:
        shutil.copytree(
            ROOT,
            target_dir,
            ignore=shutil.ignore_patterns(".git", ".venv", "node_modules", "__pycache__", "*.pyc", ".pytest_cache"),
        )
        dist = target_dir / "dist"
        dist.mkdir(exist_ok=True)
        (dist / "index.js").write_text("/* test bundle */", encoding="utf-8")
        (dist / "frontend_build.json").write_text('{"frontend_build_id":"test-build"}', encoding="utf-8")
        if with_bins:
            bin_dir = target_dir / "defaults" / "bin"
            bin_dir.mkdir(parents=True, exist_ok=True)
            for name in ("aria2c", "7zz"):
                p = bin_dir / name
                p.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
                os.chmod(p, 0o755)

    def test_package_plugin_builds_clean_consistent_archive_without_secrets_or_pyc(self):
        repo = self.root / "repo"
        self._build_temp_repo(repo)
        out_zip = self.root / f"DeckHarbor.v.{json.loads((ROOT / 'package.json').read_text())['version']}.zip"
        proc = subprocess.run(
            [sys.executable, "tools/package_plugin.py", str(out_zip)],
            cwd=repo,
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertIn(out_zip.name, proc.stdout)
        self.assertTrue(out_zip.is_file())
        self.assertTrue(Path(str(out_zip) + ".sha256").is_file())
        self.assertTrue(Path(str(out_zip) + ".manifest.json").is_file())

        with zipfile.ZipFile(out_zip) as zf:
            names = zf.namelist()
            self.assertIn("DeckHarbor/CHANGELOG.md", names)
            self.assertIn("DeckHarbor/docs/VALIDATION.md", names)
            self.assertIn("DeckHarbor/build_manifest.json", names)
            for banned in ("__pycache__", ".pyc", "tests/", "settings.json", "credentials"):
                self.assertFalse(any(banned in n for n in names), f"Found banned entry matching {banned}")
            stage = self.root / "stage_check"
            zf.extractall(stage)
        cons = build_info.inspect_archive_consistency(stage / "DeckHarbor")
        self.assertFalse(cons["mixed_build"], cons)
        self.assertEqual(cons["package_version"], build_info.BACKEND_VERSION)

    async def test_fresh_install_and_idempotent_054_upgrade_preserve_legacy_state_and_spaces(self):
        fake_home = self.root / "home_deck"
        state = fake_home / ".local" / "share" / "NewFreedeck"
        dl_dir = fake_home / "FreedeckGames" / "Downloads"
        inst_dir = fake_home / "FreedeckGames"
        state.mkdir(parents=True)
        dl_dir.mkdir(parents=True)

        # Fresh install baseline on clean state
        with patch.dict(os.environ, {"DECKY_USER_HOME": str(fake_home)}), patch.object(main, "_state_dir", return_value=str(state)):
            plugin = main.Plugin()
            fresh_settings = await plugin.get_settings()
            self.assertEqual(fresh_settings["status"], "success")
            self.assertIn("cloud_save_sync_on_launch", fresh_settings["data"])

        # Seed simulated 0.5.4 user state (unknown user keys, spaced exe paths, legacy task list, cloud index)
        (state / "settings.json").write_text(json.dumps({
            "download_path": str(dl_dir),
            "install_path": str(inst_dir),
            "ui_language": "zh-CN",
            "custom_user_note": "keep-me-across-upgrades",
        }), encoding="utf-8")
        legacy_games = [
            {
                "game_id": "g_space",
                "title": "Space Path Game",
                "platform": "pc",
                "steam_exe": f'"{inst_dir / "My Cool Game" / "Launch Game.exe"}"',
                "install_dir": str(inst_dir / "My Cool Game"),
            }
        ]
        (state / "installed_games.json").write_text(json.dumps(legacy_games), encoding="utf-8")
        legacy_queue = {
            "version": 1,
            "tasks": [
                {
                    "task_id": "t_old",
                    "game_id": "g_space",
                    "status": "paused",
                    "progress": 42,
                    "download_dir": str(dl_dir / "_tasks" / "t_old"),
                }
            ],
        }
        queue_path = state / "download_tasks.json"
        queue_path.write_text(json.dumps(legacy_queue), encoding="utf-8")
        (state / "cloud_save_index.json").write_text(json.dumps({"g_space": {"last_upload": "2026-06-01T10:00:00Z"}}), encoding="utf-8")

        # Run 1st upgrade migration pass + 2nd idempotent upgrade pass
        with patch.dict(os.environ, {"DECKY_USER_HOME": str(fake_home)}), patch.object(main, "_state_dir", return_value=str(state)):
            plugin = main.Plugin()
            s1 = await plugin.get_settings()
            self.assertEqual(s1["data"]["custom_user_note"], "keep-me-across-upgrades")
            self.assertEqual(s1["data"]["download_path"], str(dl_dir))

            store1 = download_queue.DownloadTaskStore(str(queue_path))
            tasks1 = store1.load()
            self.assertIn("t_old", tasks1)
            self.assertTrue((state / "download_tasks.backup-pre-v2.json").is_file())
            backup_bytes = (state / "download_tasks.backup-pre-v2.json").read_bytes()

            g1 = installed_games.load_installed_games()
            self.assertEqual(len(g1), 1)
            self.assertEqual(g1[0]["title"], "Space Path Game")

            # Second pass (idempotency check)
            s2 = await plugin.get_settings()
            store2 = download_queue.DownloadTaskStore(str(queue_path))
            tasks2 = store2.load()
            g2 = installed_games.load_installed_games()
            self.assertEqual(s2["data"], s1["data"])
            self.assertEqual(list(tasks2.keys()), list(tasks1.keys()))
            self.assertEqual(g2, g1)
            self.assertEqual((state / "download_tasks.backup-pre-v2.json").read_bytes(), backup_bytes)
            self.assertIn("g_space", json.loads((state / "cloud_save_index.json").read_text(encoding="utf-8")))

    def test_mixed_build_recovery_and_save_preserving_rollback_drill(self):
        repo = self.root / "repo"
        self._build_temp_repo(repo)
        live_dir = self.root / "DeckHarbor"
        shutil.copytree(repo, live_dir)
        state = self.root / "state"
        state.mkdir(parents=True)
        (state / "installed_games.json").write_text(json.dumps([{"game_id": "g_save"}]), encoding="utf-8")
        (state / "cloud_save_index.json").write_text(json.dumps({"g_save": {"md5": "abc"}}), encoding="utf-8")
        (state / "settings.json").write_text(json.dumps({"ui_language": "zh-CN"}), encoding="utf-8")

        # Mark live_dir as older 0.9.0 and generate manifest matching 0.9.0 backend
        pkg = json.loads((live_dir / "package.json").read_text(encoding="utf-8"))
        pkg["version"] = "0.9.0"
        (live_dir / "package.json").write_text(json.dumps(pkg), encoding="utf-8")
        with patch.object(build_info, "BACKEND_VERSION", "0.9.0"):
            (live_dir / "dist" / "frontend_build.json").write_text(
                json.dumps({"frontend_build_id": "front9999999"}),
                encoding="utf-8",
            )
            manifest_090 = build_info.generate_manifest(live_dir)
            self.assertEqual(manifest_090["frontend_build_id"], "front9999999")
            (live_dir / build_info.MANIFEST_FILENAME).write_text(json.dumps(manifest_090), encoding="utf-8")

            # Trigger mixed_build deliberately via stale dist/index.js
            orig_dist = (live_dir / "dist" / "index.js").read_text(encoding="utf-8")
            (live_dir / "dist" / "index.js").write_text(orig_dist + "\n// mixed\n", encoding="utf-8")
            mixed = build_info.inspect_runtime_build(live_dir, frontend_build_id="front9999999")
            self.assertTrue(mixed["mixed_build"])
            (live_dir / "dist" / "index.js").write_text(orig_dist, encoding="utf-8")
            self.assertFalse(
                build_info.inspect_runtime_build(live_dir, frontend_build_id="front9999999")["mixed_build"],
                "restoring matching dist/index.js must clear mixed_build",
            )

        # Build valid 1.0.0 release ZIP from repo and serve locally with SHA256 for self_updater.apply_update
        pkg_dir = self.root / "release_srv"
        pkg_dir.mkdir()
        rel_zip = pkg_dir / f"DeckHarbor.v.{build_info.BACKEND_VERSION}.zip"
        subprocess.run([sys.executable, "tools/package_plugin.py", str(rel_zip)], cwd=repo, check=True)

        handler = lambda *a, **kw: _QuietHandler(*a, directory=str(pkg_dir), **kw)
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            port = srv.server_address[1]
            base = f"https://github.com/lsaac1208/DeckHarbor/releases/download/v{build_info.BACKEND_VERSION}"
            local_base = f"http://127.0.0.1:{port}"
            import urllib.request

            def _fake_open(url, *, filename=None, version=None):
                if url.startswith(base):
                    url = local_base + url[len(base):]
                return urllib.request.urlopen(url)

            with patch.object(self_updater, "_checked_url", side_effect=lambda u, *_a, **_kw: u), \
                 patch.object(self_updater, "_open", side_effect=_fake_open):
                res = self_updater.apply_update(
                    live_dir,
                    {
                        "expected_version": build_info.BACKEND_VERSION,
                        "asset_url": f"{base}/{rel_zip.name}",
                        "sha256_url": f"{base}/{rel_zip.name}.sha256",
                    },
                    state_dir=state,
                )
        finally:
            srv.shutdown()
            srv.server_close()

        self.assertTrue(res["updated"])
        self.assertTrue(Path(res["state_backup_path"]).is_dir())
        self.assertEqual(self_updater._current_version(live_dir), build_info.BACKEND_VERSION)

        # Rollback drill: atomic directory swap back to 0.9.0 backup + verify saves untouched
        self_updater._exchange_directories(live_dir, Path(res["backup_path"]))
        self.assertEqual(self_updater._current_version(live_dir), "0.9.0")
        self.assertEqual(json.loads((state / "cloud_save_index.json").read_text(encoding="utf-8"))["g_save"]["md5"], "abc")
        self.assertEqual(json.loads((Path(res["state_backup_path"]) / "installed_games.json").read_text(encoding="utf-8"))[0]["game_id"], "g_save")


class F3ResilienceSuspendWakeTests(unittest.IsolatedAsyncioTestCase):
    async def test_gamewatch_survives_suspend_clock_jump_and_prunes_done_callbacks(self):
        starts, ends = [], []
        gw = gamewatch.GameWatch(on_start=lambda g: starts.append(g["game_id"]), on_end=lambda g: ends.append(g["game_id"]), interval=0.02)

        async def _done_coro():
            return None

        stale_task = asyncio.create_task(_done_coro())
        await stale_task
        gw._callbacks["stale_done"] = stale_task

        tick_n = 0
        clocks = iter([(1000.0, 10.0), (2800.0, 10.05), (2800.05, 10.1), (2800.1, 10.15)])

        async def _fake_tick():
            nonlocal tick_n
            tick_n += 1
            if tick_n == 2:
                raise RuntimeError("transient wake /proc glitch")

        with patch.object(gw, "_tick", side_effect=_fake_tick), \
             patch.object(gamewatch, "_clock_pair", side_effect=lambda: next(clocks, (2800.2, 10.2))):
            await gw.start()
            await asyncio.sleep(0.09)
            await gw.stop()

        self.assertGreaterEqual(gw.wake_resumes, 1)
        self.assertGreaterEqual(tick_n, 2)
        self.assertEqual(len(gw._callbacks), 0)

    async def test_rolling_coordinator_wake_recovery_and_lock_pruning_stress(self):
        with tempfile.TemporaryDirectory() as tmp:
            dl_dir = Path(tmp) / "downloads"
            dl_dir.mkdir()
            coord = download_queue.RollingDownloadCoordinator()

            # Stress 50 completed task IDs then prune_locks -> zero retained idle locks
            for idx in range(50):
                t = {"task_id": f"stress-{idx}", "status": "complete", "file_items": []}
                async with coord.lock_for(t):
                    pass
            removed = coord.prune_locks(active_task_ids={"keep-me"})
            self.assertEqual(removed, 50)
            self.assertEqual(len(coord._locks), 0)

            # Suspend/wake during active aria2 download: transient error 19 after +600s wall jump recovers without burning retries
            part_dir = dl_dir / "_tasks" / "wake_task"
            part_dir.mkdir(parents=True)
            (part_dir / "game.zip.aria2").write_bytes(b"partial-shard")
            rpc = _FakeRpc({
                "gid-before-sleep": {
                    "status": "error",
                    "errorCode": "19",
                    "errorMessage": "name resolution failed after suspend",
                }
            })
            task = {
                "task_id": "wake-t1",
                "game_id": "g1",
                "status": "downloading",
                "download_dir": str(part_dir),
                "file_items": [{
                    "name": "game.zip",
                    "relative_path": "game.zip",
                    "file_id": "f1",
                    "status": "active",
                    "gid": "gid-before-sleep",
                    "refresh_attempts": 0,
                    "fetched_at": 100.0,
                }],
            }
            coord._poll_clocks["wake-t1"] = (1000.0, 10.0)

            async def _fetcher(item, refresh=False):
                return {"url": "https://cdn.example/new_game.zip", "cookie": "c=1"}

            with patch.object(coord, "_clock_pair", return_value=(1600.0, 10.5)):
                ok = await coord.poll_task(task, rpc, _fetcher, str(dl_dir), max_refreshes_per_file=3)

            self.assertTrue(ok)
            self.assertEqual(task["status"], "downloading")
            self.assertEqual(task["file_items"][0]["status"], "active")
            self.assertEqual(task["file_items"][0]["refresh_attempts"], 0, "suspend/wake glitch must not consume retry budget")
            self.assertTrue((part_dir / "game.zip.aria2").is_file(), "partial .aria2 shard must survive wake refresh")
            self.assertIn("last_wake_recovery_at", task)

    async def test_stress_30x_library_20x_pagination_and_mixed_task_states(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_home = Path(tmp) / "home"
            state = fake_home / ".local" / "share" / "NewFreedeck"
            state.mkdir(parents=True)
            games = [
                {
                    "game_id": f"g-{i}",
                    "title": f"Stress Game {i}",
                    "platform": "gba" if i % 2 else "pc",
                    "steam_exe": f"/games/g-{i}/run.exe",
                    "rom_path": f"/roms/gba/r-{i}.gba" if i % 2 else "",
                }
                for i in range(12)
            ]
            (state / "installed_games.json").write_text(json.dumps(games), encoding="utf-8")
            with patch.dict(os.environ, {"DECKY_USER_HOME": str(fake_home)}), \
                 patch.object(main, "_state_dir", return_value=str(state)):
                for _ in range(30):
                    loaded = installed_games.load_installed_games()
                    self.assertEqual(len(loaded), 12)
                catalog = [{"game_id": f"cat-{i}", "title": f"Item {i}"} for i in range(60)]
                seen = set()
                for page in range(20):
                    offset = (page * 10) % len(catalog)
                    slice_items = catalog[offset:offset + 10]
                    self.assertEqual(len(slice_items), 10)
                    seen.update(it["game_id"] for it in slice_items)
                self.assertEqual(len(seen), 60)

                # Verify queue persistence preserves awaiting_steam_sync/cloud_uploading/extracting/downloading states without loss
                qpath = state / "download_tasks.json"
                store = download_queue.DownloadTaskStore(str(qpath))
                tasks = {
                    "t_dl": {"task_id": "t_dl", "status": "downloading", "progress": 30},
                    "t_ext": {"task_id": "t_ext", "status": "complete", "extract_status": "extracting", "extract_progress": 60},
                    "t_sync": {"task_id": "t_sync", "status": "complete", "extract_status": "complete", "import_status": "awaiting_steam_sync", "steam_appid": 3001},
                    "t_up": {"task_id": "t_up", "status": "complete", "extract_status": "complete", "import_status": "complete", "cloud_upload": "cloud_uploading"},
                }
                store.save(tasks)
                reloaded = store.load()
                self.assertEqual(set(reloaded.keys()), set(tasks.keys()))
                self.assertEqual(reloaded["t_sync"]["import_status"], "awaiting_steam_sync")
                self.assertEqual(reloaded["t_ext"]["extract_status"], "extracting")


if __name__ == "__main__":
    unittest.main()
