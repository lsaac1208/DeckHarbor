"""Regression coverage for the v0.5.0 toolbox and its security boundaries."""

import hashlib
import importlib.util
import io
import json
import logging
import os
from pathlib import Path
import ssl
import stat
import sys
import tarfile
import tempfile
from threading import get_ident
import types
import unittest
from unittest.mock import AsyncMock, Mock, patch
from zipfile import ZipFile, ZipInfo

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "py_modules"))
from cloud._utils import steamos_ssl_context
from cloud.baidu.client import _build_ssl_context
from emulator_manager import EmulatorManager
import emu_discovery
import save_snapshots
import self_updater
import storage_advisor
from tianyi_http import TianyiHttpRoutes

spec = importlib.util.spec_from_file_location("toolbox_plugin_under_test", ROOT / "main.py")
main = importlib.util.module_from_spec(spec)
with patch.dict(sys.modules, decky=types.SimpleNamespace(logger=logging.getLogger("toolbox-test"))):
    with patch("ctypes.CDLL", side_effect=OSError("Optional native core disabled for tests")):
        spec.loader.exec_module(main)


class Workspace:
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.home = Path(directory.name).resolve()
        self.state = self.home / ".local/share/NewFreedeck"
        self.state.mkdir(parents=True)
        env = patch.dict(os.environ, {"DECKY_USER_HOME": str(self.home), "HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)

    def write(self, path, content=b"x"):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        return path

    def games(self, *records):
        self.write(self.state / "installed_games.json", json.dumps(records).encode())


class StorageTests(Workspace, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.media = self.home / "media"
        self.steam = self.home / ".local/share/Steam"
        self.library = self.steam / "steamapps"
        self.mounted_library = self.media / "deck/card/steamapps"

    def test_accounting_and_orphan_save_detection_across_libraries(self):
        self.write(self.library / "appmanifest_11.acf")
        self.write(self.mounted_library / "appmanifest_22.acf")
        self.games({"steam_appid": 33}, {"steam_appid": 44, "_migrated": True})
        for appid in ("0", "11", "22", "33", "44", "2000000001", "not-an-appid"):
            self.write(self.library / "shadercache" / appid / "shader", b"123")
        self.write(self.library / "compatdata/77/pfx/drive_c/users/steamuser/Documents/profile.dat", b"save")
        self.write(self.mounted_library / "compatdata/88/pfx/drive_c/users/steamuser/AppData/LocalLow/Temp/profile.sav")
        self.write(self.steam / "compatibilitytools.d/GE-Proton9/proton", b"GE")
        self.write(self.steam / "compatibilitytools.d/CustomProton/proton")
        self.write(self.state / "cache/covers/ab/aa", b"art")
        self.write(self.state / "downloads/job", b"download")
        self.write(self.state / "downloads/aria2.log", b"log")
        self.write(self.state / "plugin.log.1", b"older")
        self.write(self.state / "save_snapshots/game/archive", b"snapshot")
        downloads = self.home / "custom-downloads"
        self.write(downloads / "task", b"new")
        data = storage_advisor.overview(self.home, self.state, downloads, media_root=self.media)
        self.assertGreater(data["disk_total_bytes"], 0)
        self.assertGreater(data["disk_free_bytes"], 0)
        self.assertEqual(data["deckharbor_cache_bytes"], 3)
        self.assertEqual(data["deckharbor_downloads_bytes"], 14)
        self.assertEqual(data["deckharbor_logs_bytes"], 8)
        self.assertEqual(data["deckharbor_snapshots_bytes"], 8)
        self.assertEqual(data["steam_shadercache_bytes"], 21)
        self.assertEqual(data["steam_compatdata_bytes"], 5)
        self.assertEqual([row["appid"] for row in data["orphaned_shadercache"]], ["44"])
        self.assertEqual({row["appid"]: row["has_saves"] for row in data["orphaned_compatdata"]},
                         {"77": True, "88": False})
        self.assertEqual({row["name"]: row["is_ge"] for row in data["protons"]},
                         {"CustomProton": False, "GE-Proton9": True})

    def test_explicit_cleanup_rechecks_installed_ids_and_path_containment(self):
        removable = self.write(self.library / "shadercache/7/file", b"shader")
        installed = self.write(self.library / "shadercache/8/file")
        keep = self.write(self.library / "shadercache/9/file")
        outside = self.write(self.home / "keep/save.sav", b"keep")
        (self.library / "shadercache/10").symlink_to(outside.parent, target_is_directory=True)
        (self.library / "compatdata").symlink_to(outside.parent, target_is_directory=True)
        self.write(self.mounted_library / "appmanifest_8.acf")
        cover = self.write(self.state / "cache/covers/ab/cd", b"art")
        current_log = self.write(self.state / "plugin.log", b"log")
        aria = self.write(self.state / "downloads/aria2.log", b"aria")
        rotated = self.write(self.state / "plugin.log.1", b"old")
        (self.state / "plugin.log.2").symlink_to(outside)
        with aria.open("a") as writer:
            result = storage_advisor.clean(self.home, self.state, {
                "targets": ["orphaned_shadercache", "orphaned_compatdata", "cover_cache", "logs"],
                "orphan_appids": ["7", "8", "10", "../keep", "0", "9999999999"],
            }, media_root=self.media)
            self.assertEqual(result["freed_bytes"], 19)
            self.assertIn("orphaned_shadercache:7", result["cleaned"])
            self.assertIn("orphaned_shadercache:8", result["skipped"])
            self.assertIn("orphaned_shadercache:10", result["skipped"])
            self.assertEqual(aria.read_bytes(), b"")
            writer.write("logging continues")
        self.assertEqual(aria.read_text(), "logging continues")
        self.assertEqual(current_log.read_bytes(), b"")
        self.assertEqual(outside.read_bytes(), b"keep")
        self.assertTrue(installed.exists())
        self.assertTrue(keep.exists())
        self.assertFalse(removable.exists())
        self.assertFalse(cover.exists())
        self.assertFalse(rotated.exists())

    def test_orphan_cleanup_requires_explicit_ids_and_valid_game_index(self):
        item = self.write(self.library / "compatdata/7/file")
        result = storage_advisor.clean(self.home, self.state, {"targets": ["orphaned_compatdata"]})
        self.assertEqual(result["freed_bytes"], 0)
        self.write(self.state / "installed_games.json", b"not json")
        with self.assertRaises(ValueError):
            storage_advisor.clean(self.home, self.state, {
                "targets": ["orphaned_compatdata"], "orphan_appids": ["7"],
            })
        self.assertTrue(item.is_file())


class EmulatorTests(Workspace, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.manager = EmulatorManager(self.home / "FreedeckGames", self.state)
        self.flatpaks = self.home / "flatpak-system"

    def test_discovers_all_sources_and_persists_working_executables(self):
        duckstation = self.write(self.home / "Applications/DuckStation.AppImage", b"\x7fELF")
        self.write(self.home / "FreedeckGames/Emulators/switch/Eden.AppImage", b"\x7fELF")
        self.write(self.home / ".var/app/org.mgba.mGBA/.marker")
        self.write(self.flatpaks / "net.pcsx2.PCSX2/.marker")
        self.write(self.home / ".var/app/net.retrodeck.retrodeck/.marker")
        rom = self.write(self.home / "Emulation/roms/psx/Favorite.CHD")
        self.write(self.home / "retrodeck/roms/ps3/Sample.pkg")
        rows = emu_discovery.discover(self.manager, self.home, flatpak_system=self.flatpaks)["emulators"]
        choices = {(row["platform"], row["source"]): row for row in rows}
        self.assertEqual(choices["ps1", "emudeck"]["executable"], str(duckstation))
        self.assertEqual(choices["ps1", "emudeck"]["rom_dirs"], [str(rom.parent)])
        self.assertTrue(choices["switch", "deckharbor"]["already_configured"])
        self.assertEqual(choices["ps3", "retrodeck"]["executable"], "flatpak:net.retrodeck.retrodeck")
        self.assertEqual(choices["gba", "flatpak"]["name"], "mGBA")

        self.assertEqual(emu_discovery.apply(self.manager, self.home, {
            "platform": "ps1", "executable": str(duckstation), "rom_dir": str(rom.parent),
        }, flatpak_system=self.flatpaks), {"platform": "ps1", "configured": True})
        self.assertEqual(self.manager.executable("ps1"), str(duckstation))
        self.assertEqual(self.manager.registrations()["ps1"]["rom_dir"], str(rom.parent))
        self.assertTrue(duckstation.stat().st_mode & stat.S_IXUSR)

        options = {"platform": "ps2", "executable": choices["ps2", "flatpak"]["executable"]}
        emu_discovery.apply(self.manager, self.home, options, flatpak_system=self.flatpaks)
        launcher = Path(self.manager.executable("ps2"))
        self.assertIn("/usr/bin/flatpak run net.pcsx2.PCSX2", launcher.read_text())
        self.assertTrue(os.access(launcher, os.X_OK))
        emu_discovery.apply(self.manager, self.home, options, flatpak_system=self.flatpaks)
        self.assertEqual(self.manager.executable("ps2"), str(launcher))
        emu_discovery.apply(self.manager, self.home, dict(options, rom_dir=str(rom.parent)), flatpak_system=self.flatpaks)
        self.assertEqual(self.manager.executable("ps2"), str(launcher))
        rows = emu_discovery.discover(self.manager, self.home, flatpak_system=self.flatpaks)["emulators"]
        self.assertTrue(next(row for row in rows if row["executable"] == str(duckstation))["already_configured"])

    def test_rom_scanner_filters_extension_deduplicates_and_marks_imported(self):
        a = self.write(self.home / "Emulation/roms/psx/A.CHD", b"one")
        self.write(self.home / "Emulation/roms/psx/nested/B.pbp")
        self.write(self.home / "Emulation/roms/psx/nested/C.nsp")
        self.write(self.home / "Emulation/roms/psx/.hidden.iso")
        self.write(self.home / "retrodeck/roms/snes/SNES.sfc")
        (a.parent / "Link.cue").symlink_to(a)
        self.games({"rom_path": str(a), "platform": "ps1"})
        data = emu_discovery.scan_roms(self.manager, self.home, {})
        self.assertEqual([row["title"] for row in data["roms"]], ["A", "B", "SNES"])
        self.assertEqual(data["roms"][0], {"title": "A", "ext": ".chd", "platform": "ps1",
                         "path": str(a), "size_bytes": 3, "already_imported": True})
        self.assertEqual(len(data["scanned_dirs"]), 2)
        self.assertEqual(len(emu_discovery.scan_roms(self.manager, self.home, {"platform": "psx", "limit": 1})["roms"]), 1)
        with self.assertRaises(ValueError):
            emu_discovery.apply(self.manager, self.home, {"platform": "ps1", "executable": "flatpak:unknown"},
                                flatpak_system=self.flatpaks)


class SnapshotTests(Workspace, unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        super().setUp()
        self.plugin = main.Plugin()
        self.save = self.write(self.home / "FreedeckGames/Game/saves/profile.sav", b"original")
        self.games({"game_id": "game", "title": "Game", "platform": "pc", "install_dir": str(self.save.parent.parent)})
        manifest = patch.object(save_snapshots.SaveScanner, "load_manifest", new_callable=AsyncMock, return_value={})
        manifest.start()
        self.addCleanup(manifest.stop)

    async def test_create_prune_restore_list_and_delete(self):
        initial = (await self.plugin.toolbox_save_snapshot_list())["data"]["games"][0]
        self.assertEqual(initial["save_paths"], [str(self.save.parent)])
        self.assertEqual(initial["snapshots"], [])
        snapshots = []
        for number in range(6):
            self.save.write_bytes(str(number).encode())
            created = await self.plugin.toolbox_save_snapshot_create({"game_id": "game", "label": str(number)})
            self.assertEqual(created["status"], "success", created)
            self.assertEqual(created["data"]["file_count"], 1)
            snapshots.append(created["data"]["snapshot_id"])
        result = await self.plugin.toolbox_save_snapshot_list({"game_id": "game"})
        recent = result["data"]["games"][0]["snapshots"]
        self.assertEqual([row["snapshot_id"] for row in recent], snapshots[:0:-1])

        self.save.write_bytes(b"current")
        restored = await self.plugin.toolbox_save_snapshot_restore({"game_id": "game", "snapshot_id": snapshots[1]})
        self.assertEqual(restored["status"], "success", restored)
        self.assertEqual(restored["data"]["restored_files"], 1)
        self.assertEqual(self.save.read_bytes(), b"1")
        backup_id = restored["data"]["backup_snapshot_id"]
        result = await self.plugin.toolbox_save_snapshot_list()
        backup = result["data"]["games"][0]["snapshots"][0]
        self.assertEqual((backup["snapshot_id"], backup["label"]), (backup_id, "auto-before-restore"))
        via_backup = await self.plugin.toolbox_save_snapshot_restore({"game_id": "game", "snapshot_id": backup_id})
        self.assertEqual(via_backup["status"], "success", via_backup)
        self.assertEqual(self.save.read_bytes(), b"current")
        deleted = await self.plugin.toolbox_save_snapshot_delete({"game_id": "game", "snapshot_id": backup_id})
        self.assertEqual(deleted, {"status": "success", "data": {"deleted": True}})
        self.assertFalse((self.state / "save_snapshots/game" / f"{backup_id}.tar.gz").exists())
        self.assertFalse((self.state / "save_snapshots/game" / f"{backup_id}.json").exists())

    async def test_rejects_invalid_archive_members_before_changing_saves(self):
        for name, kind in (("../escape", tarfile.REGTYPE), ("/absolute", tarfile.REGTYPE),
                           ("0/symbolic", tarfile.SYMTYPE), ("0/hardlink", tarfile.LNKTYPE)):
            with self.subTest(name=name):
                snapshot = await self.plugin.toolbox_save_snapshot_create({"game_id": "game"})
                sid = snapshot["data"]["snapshot_id"]
                archive = self.state / "save_snapshots/game" / f"{sid}.tar.gz"
                with tarfile.open(archive, "w:gz") as tar:
                    entry = tarfile.TarInfo(name)
                    entry.type = kind
                    tar.addfile(entry, io.BytesIO(b"") if kind == tarfile.REGTYPE else None)
                result = await self.plugin.toolbox_save_snapshot_restore({"game_id": "game", "snapshot_id": sid})
                self.assertEqual(result["status"], "error")
                self.assertEqual(self.save.read_bytes(), b"original")

    async def test_restore_refuses_symlink_and_restores_deleted_save(self):
        snapshot = await self.plugin.toolbox_save_snapshot_create({"game_id": "game"})
        sid = snapshot["data"]["snapshot_id"]
        untouched = self.write(self.home / "outside.sav", b"untouched")
        self.save.unlink()
        self.save.symlink_to(untouched)
        invalid = await self.plugin.toolbox_save_snapshot_restore({"game_id": "game", "snapshot_id": sid})
        self.assertEqual(invalid["status"], "error")
        self.assertEqual(untouched.read_bytes(), b"untouched")

        self.save.unlink()
        self.save.parent.rmdir()
        restored = await self.plugin.toolbox_save_snapshot_restore({"game_id": "game", "snapshot_id": sid})
        self.assertEqual(restored["status"], "success", restored)
        self.assertEqual(self.save.read_bytes(), b"original")
        rollback = await self.plugin.toolbox_save_snapshot_restore({
            "game_id": "game", "snapshot_id": restored["data"]["backup_snapshot_id"],
        })
        self.assertEqual(rollback["status"], "success", rollback)
        self.assertFalse(self.save.exists())
        invalid = await self.plugin.toolbox_save_snapshot_delete({"game_id": "game", "snapshot_id": "../outside"})
        self.assertEqual(invalid["status"], "error")

    async def test_rollback_when_a_later_save_replacement_fails(self):
        extra = self.write(self.save.parent / "second.sav", b"second-original")
        snapshot = await self.plugin.toolbox_save_snapshot_create({"game_id": "game"})
        self.save.write_bytes(b"current")
        extra.write_bytes(b"second-current")
        replace = os.replace

        def fail_second(source, target):
            if target == extra:
                raise OSError("simulated filesystem error")
            return replace(source, target)

        with patch.object(save_snapshots.os, "replace", side_effect=fail_second):
            result = await self.plugin.toolbox_save_snapshot_restore({
                "game_id": "game", "snapshot_id": snapshot["data"]["snapshot_id"],
            })
        self.assertEqual(result["status"], "error")
        self.assertEqual(self.save.read_bytes(), b"current")
        self.assertEqual(extra.read_bytes(), b"second-current")


class UpdaterTests(Workspace, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.plugin = self.home / "DeckHarbor"
        self.version = "0.5.0"
        self.filename = f"DeckHarbor.v.{self.version}.zip"
        base = f"https://github.com/lsaac1208/DeckHarbor/releases/download/v{self.version}/"
        self.payload = {"asset_url": base + self.filename, "sha256_url": base + self.filename + ".sha256",
                        "expected_version": self.version}
        self.write(self.plugin / "package.json", b'{"version":"0.4.7"}')
        self.write(self.plugin / "main.py", b"# old")
        self.write(self.plugin / "defaults/bin/aria2c", b"local binary").chmod(0o755)
        self.write(self.plugin / "py_modules/libnewfreedeck_core.so", b"local core")

    def package(self, *, invalid=None, package_version=None):
        output = io.BytesIO()
        with ZipFile(output, "w") as archive:
            archive.writestr("DeckHarbor/package.json", json.dumps({"version": package_version or self.version}))
            archive.writestr("DeckHarbor/plugin.json", '{"name":"DeckHarbor"}')
            archive.writestr("DeckHarbor/main.py", "# new")
            archive.writestr("DeckHarbor/dist/index.js", "")
            archive.writestr("DeckHarbor/defaults/bin/aria2c", "release binary")
            if invalid:
                archive.writestr(invalid, "unexpected")
        return output.getvalue()

    def downloads(self, package, *, checksum=None):
        checksum = checksum or hashlib.sha256(package).hexdigest()

        def fetch(url, **kwargs):
            if url == self.payload["sha256_url"]:
                return io.BytesIO(f"{checksum}  {self.filename}\n".encode())
            self.assertEqual(url, self.payload["asset_url"])
            return io.BytesIO(package)

        return patch.object(self_updater, "_open", side_effect=fetch)

    def test_check_update_uses_release_assets_and_semver(self):
        latest = {
            "tag_name": "v0.5.0", "name": "Toolbox", "body": "Release notes",
            "html_url": "https://github.com/lsaac1208/DeckHarbor/releases/tag/v0.5.0",
            "assets": [{"name": self.filename, "browser_download_url": self.payload["asset_url"], "size": 420},
                       {"name": self.filename + ".sha256", "browser_download_url": self.payload["sha256_url"]}],
        }
        with patch.object(self_updater, "_open", return_value=io.BytesIO(json.dumps(latest).encode())) as request:
            result = self_updater.check_update(self.plugin)
        request.assert_called_once_with("https://api.github.com/repos/lsaac1208/DeckHarbor/releases/latest")
        self.assertEqual(result["current_version"], "0.4.7")
        self.assertEqual(result["latest_version"], "0.5.0")
        self.assertTrue(result["has_update"])
        self.assertEqual(result["sha256_url"], self.payload["sha256_url"])
        self.assertEqual(result["asset_size"], 420)
        self.assertLess(self_updater._version_key("0.5.0-rc.2"), self_updater._version_key("0.5.0-rc.10"))
        self.assertLess(self_updater._version_key("0.5.0-rc.10"), self_updater._version_key("0.5.0"))

    def test_verified_update_swaps_directory_and_keeps_runtime_and_backup(self):
        with self.downloads(self.package()):
            result = self_updater.apply_update(self.plugin, self.payload)
        self.assertEqual(result["version"], self.version)
        self.assertTrue(result["needs_reload"])
        self.assertEqual((self.plugin / "main.py").read_bytes(), b"# new")
        self.assertEqual((self.plugin / "defaults/bin/aria2c").read_bytes(), b"local binary")
        self.assertTrue(os.access(self.plugin / "defaults/bin/aria2c", os.X_OK))
        self.assertEqual((self.plugin / "py_modules/libnewfreedeck_core.so").read_bytes(), b"local core")
        self.assertEqual((Path(result["backup_path"]) / "main.py").read_bytes(), b"# old")
        with self.assertRaisesRegex(ValueError, "not newer"):
            self_updater.apply_update(self.plugin, self.payload)

    def test_failed_verification_and_install_leave_old_plugin_intact(self):
        symlink = ZipInfo("DeckHarbor/link")
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        cases = [(self.package(), "0" * 64), (self.package(invalid="DeckHarbor/../bad"), None),
                 (self.package(invalid=symlink), None), (self.package(invalid="other/file"), None),
                 (self.package(package_version="0.4.8"), None)]
        for package, checksum in cases:
            with self.subTest(package_size=len(package)), self.downloads(package, checksum=checksum):
                with self.assertRaises(ValueError):
                    self_updater.apply_update(self.plugin, self.payload)
        with self.downloads(self.package()), patch.object(self_updater, "_exchange_directories", side_effect=OSError("swap unavailable")):
            with self.assertRaises(OSError):
                self_updater.apply_update(self.plugin, self.payload)
        self.assertEqual((self.plugin / "main.py").read_bytes(), b"# old")
        self.assertEqual(list(self.home.glob(".DeckHarbor-backup-*")), [])

    def test_rejects_invalid_origin_and_untrusted_redirect(self):
        for url in ("http://github.com/", "https://github.com.attacker.invalid/",
                    "https://github.com@attacker.invalid/", "https://github.com/other/DeckHarbor/",
                    self.payload["sha256_url"], "https://release-assets.githubusercontent.com/assets"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                self_updater.apply_update(self.plugin, dict(self.payload, asset_url=url))
        redirects = self_updater._ReleaseRedirects(self.filename, self.version)
        request = self_updater.Request(self.payload["asset_url"])
        with self.assertRaises(ValueError):
            redirects.redirect_request(request, None, 302, "Found", {}, "https://example.org/redirect")
        next_request = redirects.redirect_request(request, None, 302, "Found", {},
                                                  "https://release-assets.githubusercontent.com/assets?token=temp")
        self.assertEqual(next_request.host, "release-assets.githubusercontent.com")


class HardeningTests(Workspace, unittest.IsolatedAsyncioTestCase):
    async def test_tianyi_requires_allowed_host_for_all_routes(self):
        app = web.Application()
        routes = TianyiHttpRoutes(Mock())
        routes.setup(app)
        async with TestClient(TestServer(app)) as client:
            for host in ("127.0.0.1:20065", "localhost:20065", "LOCALHOST:20065"):
                response = await client.get("/missing-route", headers={"Host": host})
                self.assertEqual(response.status, 404)
            for host in ("attacker.invalid:20065", "localhost", "localhost:20066", "127.0.0.1:20065.attacker.invalid"):
                response = await client.get("/login_bridge.html", headers={"Host": host})
                self.assertEqual(response.status, 400)
            response = await client.get("/login_bridge.html",
                                        headers=[("Host", "localhost:20065"), ("Host", "bad.invalid")])
            self.assertEqual(response.status, 400)

    async def test_verified_tls_and_callable_response_envelopes(self):
        with patch.dict(os.environ, {"FREEDECK_BAIDU_INSECURE_TLS": "1"}):
            for context in (steamos_ssl_context(), _build_ssl_context()[0]):
                self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
                self.assertTrue(context.check_hostname)
        plugin = main.Plugin()
        with patch.object(storage_advisor, "overview", side_effect=lambda *args: {"thread": get_ident()}):
            response = await plugin.toolbox_storage_overview()
        self.assertEqual(response["status"], "success")
        self.assertNotEqual(response["data"]["thread"], get_ident())
        self.assertEqual((await plugin.toolbox_storage_clean({"targets": "logs"}))["status"], "error")
        self.assertEqual((await plugin.toolbox_scan_roms({"limit": "bad"}))["status"], "error")
        self.assertEqual((await plugin.toolbox_apply_discovered_emulator())["status"], "error")

    async def test_settings_key_and_portrait_cover_win_over_catalog(self):
        plugin = main.Plugin()
        defaults = plugin._default_settings()
        self.assertEqual({name: defaults[name] for name in ("sgdb_api_key", "ui_language", "library_tab_merge")},
                         {"sgdb_api_key": "", "ui_language": "auto", "library_tab_merge": True})
        self.write(self.state / "settings.json", b'{"sgdb_api_key":"settings-key"}')
        with patch.object(main, "SGDB_API_KEY", ""):
            self.assertEqual(await plugin._sgdb_key(), "settings-key")
        with patch.object(main, "SGDB_API_KEY", "env-key"):
            self.assertEqual(await plugin._sgdb_key(), "env-key")

        plugin._sgdb_search = AsyncMock(return_value=7)
        plugin._sgdb_fetch_best = AsyncMock(side_effect=["https://example.com/portrait.png", None, None])
        plugin._download_image = AsyncMock(return_value={"data": b"portrait", "format": "png"})
        with patch.object(main, "_find_steam_userdata_dir", return_value=str(self.home)):
            await plugin._fetch_and_apply_covers(42, "", {"title": "Game", "cover_url": "https://example.com/landscape"}, "")
        self.assertEqual((self.home / "config/grid/42p.png").read_bytes(), b"portrait")
        plugin._download_image.assert_awaited_once_with("https://example.com/portrait.png", timeout=15)


class Gate055RegressionTests(Workspace, unittest.IsolatedAsyncioTestCase):
    """A7 P0/P1 release gate tests routed end-to-end through main.Plugin()."""

    def setUp(self):
        super().setUp()
        self.steam = self.home / ".local/share/Steam"
        self.library = self.steam / "steamapps"
        self.card_library = self.home / "card_lib/steamapps"
        self.library.mkdir(parents=True, exist_ok=True)
        self.card_library.mkdir(parents=True, exist_ok=True)

    def _vdf_path(self, p: Path) -> str:
        return str(p).replace("\\", "\\\\")

    async def test_a7_p0_t01_t02_t03_dual_drive_unrecognized_saves_and_quarantine_roundtrip(self):
        # 0.5.4 bug baseline: clean({"orphan_appids": ["999111"]}) wiped every disk copy of 999111 and marked slot.dat as "no saves".
        # 0.5.5 fix: bind target canonical_path + preview_token, surface unidentified_saves + offline_libraries, quarantine reversibly, leave sibling drive untouched.
        lib_vdf = (
            '"libraryfolders"\n{\n'
            '  "0"\n  {\n'
            f'    "path" "{self._vdf_path(self.steam)}"\n'
            '    "mounted" "1"\n'
            '  }\n'
            '  "1"\n  {\n'
            f'    "path" "{self._vdf_path(self.home / "card_lib")}"\n'
            '    "mounted" "1"\n'
            '  }\n'
            '  "2"\n  {\n'
            '    "path" "/run/media/missing_sd"\n'
            '    "mounted" "0"\n'
            '    "label" "MissingSD"\n'
            '    "apps"\n    {\n'
            '      "555" "100"\n'
            '    }\n'
            '  }\n'
            '}\n'
        )
        self.write(self.library / "libraryfolders.vdf", lib_vdf.encode("utf-8"))

        int_save = self.write(self.library / "compatdata/999111/pfx/drive_c/users/steamuser/AppData/Roaming/MyGame/slot.dat", b"slot-progress")
        card_marker = self.write(self.card_library / "compatdata/999111/pfx/system.reg", b"keep-card-copy")
        offline_copy = self.write(self.library / "compatdata/555/pfx/system.reg", b"offline-protected")

        plugin = main.Plugin()
        with patch.object(main, "_state_dir", return_value=str(self.state)):
            res1 = await plugin.toolbox_storage_overview()
            self.assertEqual(res1["status"], "success", res1)
            data1 = res1["data"]
            self.assertTrue(any(lib.get("label") == "MissingSD" for lib in (data1.get("offline_libraries") or [])))
            orphans_999 = [o for o in data1["orphaned_compatdata"] if str(o["appid"]) == "999111"]
            self.assertEqual(len(orphans_999), 2)
            # AppID 555 lives in MissingSD (offline library) -> must NOT appear as orphan candidate
            self.assertFalse(any(str(o["appid"]) == "555" for o in data1["orphaned_compatdata"]))

            int_item = next(o for o in orphans_999 if "card_lib" not in o["canonical_path"])
            self.assertEqual(int_item["save_status"], "unidentified_saves")
            self.assertTrue(int_item["keep_by_default"])

            # Default legacy clean without explicit delete still leaves unrecognized saves untouched unless targeted
            clean_res = await plugin.toolbox_storage_clean({
                "targets": ["orphaned_compatdata"],
                "orphan_items": [{
                    "appid": "999111",
                    "path": int_item["canonical_path"],
                    "preview_token": int_item["preview_token"],
                    "mode": "quarantine",
                }],
            })
            self.assertEqual(clean_res["status"], "success", clean_res)
            self.assertFalse(int_save.exists())
            self.assertTrue(card_marker.exists())
            self.assertEqual(card_marker.read_bytes(), b"keep-card-copy")
            self.assertTrue(offline_copy.exists())

            # Overview surfaces reversible quarantine item; restore brings slot.dat back identically across consecutive checks
            res2 = await plugin.toolbox_storage_overview()
            q_items = res2["data"].get("quarantine_items") or []
            self.assertEqual(len(q_items), 1)
            qid = q_items[0]["quarantine_id"]

            restored = await plugin.toolbox_storage_quarantine_restore({"quarantine_id": qid})
            self.assertEqual(restored["status"], "success", restored)
            self.assertTrue(restored["data"]["restored"])
            self.assertEqual(int_save.read_bytes(), b"slot-progress")
            self.assertTrue(card_marker.exists())

    async def test_a7_r01_mixed_build_blocks_destructive_plugin_callables(self):
        plugin = main.Plugin()
        with patch.object(main, "_state_dir", return_value=str(self.state)):
            bi = await plugin.get_build_info({"frontend_version": "0.5.3", "frontend_build_id": "deadbeef1234"})
            self.assertEqual(bi["status"], "success")
            self.assertTrue(bi["data"]["mixed_build"])

            for coro in (
                plugin.toolbox_storage_clean({"targets": ["logs"]}),
                plugin.toolbox_storage_quarantine_restore({"quarantine_id": "q1"}),
                plugin.toolbox_save_snapshot_create({"game_id": "g1"}),
                plugin.toolbox_save_snapshot_restore({"game_id": "g1", "snapshot_id": "s1"}),
                plugin.uninstall_game({"game_id": "g1"}),
                plugin.delete_archive({"file_path": "/tmp/a.zip"}),
                plugin.cloud_save_download({"game_id": "g1"}),
            ):
                res = await coro
                self.assertEqual(res["status"], "error", res)

    async def test_a7_p0_s01_s02_s17_snapshot_isolation_and_running_block(self):
        mgba = self.home / ".local/share/mgba/saves"
        rom_a = self.write(self.home / "roms/Pokemon.gba", b"GBA-A")
        rom_b = self.write(self.home / "roms/Zelda.gba", b"GBA-B")
        sav_a = self.write(mgba / "Pokemon.sav", b"PKM-1")
        sav_b = self.write(mgba / "Zelda.sav", b"ZLD-1")
        self.games(
            {"game_id": "gba_a", "title": "Pokemon", "platform": "gba", "game_type": "emulator_rom", "rom_path": str(rom_a)},
            {"game_id": "gba_b", "title": "Zelda", "platform": "gba", "game_type": "emulator_rom", "rom_path": str(rom_b)},
        )

        plugin = main.Plugin()
        with patch.object(main, "_state_dir", return_value=str(self.state)), \
             patch.object(save_snapshots.SaveScanner, "load_manifest", new_callable=AsyncMock, return_value={}):
            created = await plugin.toolbox_save_snapshot_create({"game_id": "gba_a", "label": "before-boss"})
            self.assertEqual(created["status"], "success", created)
            snap_id = created["data"]["snapshot_id"]

            # Simulate player progressing in Zelda & Pokemon BEFORE opening restore preview (matches UI flow)
            sav_a.write_bytes(b"PKM-2")
            sav_b.write_bytes(b"ZLD-2")

            preview = await plugin.toolbox_save_snapshot_preview({"game_id": "gba_a", "snapshot_id": snap_id})
            self.assertEqual(preview["status"], "success", preview)
            self.assertEqual(preview["data"]["scope"], "game")
            self.assertEqual(preview["data"]["affected_games"], ["Pokemon"])

            # S17: while running, both create & restore are blocked
            with patch.object(plugin, "_library_game_running", new_callable=AsyncMock, return_value=True):
                blk_c = await plugin.toolbox_save_snapshot_create({"game_id": "gba_a"})
                blk_r = await plugin.toolbox_save_snapshot_restore({
                    "game_id": "gba_a",
                    "snapshot_id": snap_id,
                    "expected_token": preview["data"]["preview_token"],
                })
                self.assertEqual(blk_c["status"], "error")
                self.assertEqual(blk_r["status"], "error")
                self.assertEqual(sav_a.read_bytes(), b"PKM-2")

            # Once stopped, restoring Pokemon rolls back Pokemon ONLY and leaves Zelda intact across reload
            restored = await plugin.toolbox_save_snapshot_restore({
                "game_id": "gba_a",
                "snapshot_id": snap_id,
                "expected_token": preview["data"]["preview_token"],
            })
            self.assertEqual(restored["status"], "success", restored)
            self.assertEqual(sav_a.read_bytes(), b"PKM-1")
            self.assertEqual(sav_b.read_bytes(), b"ZLD-2")


if __name__ == "__main__":
    unittest.main()
