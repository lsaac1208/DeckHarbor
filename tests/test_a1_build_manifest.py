"""Regression tests for 0.5.5 A1 (R01): build manifest, mixed-build guard, and pre-install backup."""

from __future__ import annotations

import importlib.util
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "py_modules"))

import build_info
import self_updater


class BuildManifestTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name).resolve()
        self.plugin = self.root / "DeckHarbor"
        self.state = self.root / "state"
        (self.plugin / "py_modules").mkdir(parents=True)
        (self.plugin / "dist").mkdir(parents=True)
        self.state.mkdir(parents=True)
        (self.plugin / "package.json").write_text(json.dumps({"version": build_info.BACKEND_VERSION}), encoding="utf-8")
        (self.plugin / "plugin.json").write_text(json.dumps({"name": "DeckHarbor"}), encoding="utf-8")
        (self.plugin / "main.py").write_text("# main\n", encoding="utf-8")
        (self.plugin / "py_modules/emulator_adapters.py").write_text("# adapters v1\n", encoding="utf-8")
        (self.plugin / "dist/index.js").write_text("console.log('v1');\n", encoding="utf-8")
        (self.state / "installed_games.json").write_text(json.dumps([{"game_id": "g1"}]), encoding="utf-8")
        (self.state / "settings.json").write_text(json.dumps({"ui_language": "zh-CN"}), encoding="utf-8")

    def test_consistent_manifest_and_detects_mixed_builds(self):
        manifest = build_info.generate_manifest(self.plugin, frontend_build_id="abc123def456")
        (self.plugin / build_info.MANIFEST_FILENAME).write_text(json.dumps(manifest), encoding="utf-8")

        clean = build_info.inspect_runtime_build(
            self.plugin,
            frontend_version=build_info.BACKEND_VERSION,
            frontend_build_id="abc123def456",
        )
        self.assertFalse(clean["mixed_build"], clean)
        self.assertFalse(clean["adapter_mismatch"])
        self.assertEqual(clean["backend_version"], build_info.BACKEND_VERSION)
        self.assertEqual(clean["frontend_build_id"], "abc123def456")

        # 1. Version mismatch (e.g. 0.5.3 frontend + 0.5.5 backend)
        ver_mismatch = build_info.inspect_runtime_build(
            self.plugin,
            frontend_version="0.5.3",
            frontend_build_id="abc123def456",
        )
        self.assertTrue(ver_mismatch["mixed_build"])
        self.assertTrue(any("0.5.3" in r for r in ver_mismatch["mismatch_reasons"]))

        # 2. Modified dist/index.js and py_modules/emulator_adapters.py against manifest
        (self.plugin / "dist/index.js").write_text("console.log('stale 0.5.3');\n", encoding="utf-8")
        (self.plugin / "py_modules/emulator_adapters.py").write_text("# modified adapter\n", encoding="utf-8")
        tampered = build_info.inspect_runtime_build(
            self.plugin,
            frontend_version=build_info.BACKEND_VERSION,
            frontend_build_id="abc123def456",
        )
        self.assertTrue(tampered["mixed_build"])
        self.assertTrue(tampered["adapter_mismatch"])
        self.assertIn("dist/index.js:modified", tampered["mismatched_files"])
        self.assertIn("py_modules/emulator_adapters.py:modified", tampered["mismatched_files"])

    def test_pre_install_backup_preserves_plugin_and_state(self):
        backup_parent = self.root / "backups"
        info = build_info.create_install_backup(self.plugin, self.state, backup_parent)
        self.assertTrue((Path(info["plugin_backup"]) / "main.py").is_file())
        self.assertTrue((Path(info["state_backup"]) / "installed_games.json").is_file())
        self.assertTrue((Path(info["state_backup"]) / "settings.json").is_file())
        self.assertEqual(json.loads((Path(info["state_backup"]) / "settings.json").read_text()), {"ui_language": "zh-CN"})

    async def test_main_get_build_info_and_safety_guard(self):
        with patch.dict(sys.modules, decky=types.SimpleNamespace(logger=logging.getLogger("a1-test"))):
            spec = importlib.util.spec_from_file_location("a1_main_test", ROOT / "main.py")
            main_mod = importlib.util.module_from_spec(spec)
            with patch("ctypes.CDLL", side_effect=OSError("no core")):
                spec.loader.exec_module(main_mod)
        p = main_mod.Plugin()
        res_ok = await p.get_build_info({
            "frontend_version": build_info.BACKEND_VERSION,
            "frontend_build_id": f"dev-{build_info.BACKEND_VERSION}",
        })
        self.assertEqual(res_ok["status"], "success")
        self.assertFalse(res_ok["data"]["mixed_build"])
        self.assertIsNone(p._build_safety_error("cleanup"))

        res_bad = await p.get_build_info({"frontend_version": "0.5.3", "frontend_build_id": "deadbeef1234"})
        self.assertEqual(res_bad["status"], "success")
        self.assertTrue(res_bad["data"]["mixed_build"])
        blocked = p._build_safety_error("cleanup")
        self.assertIsNotNone(blocked)
        self.assertEqual(blocked["status"], "error")
        self.assertIn("混装", blocked["message"])

    def test_package_plugin_script_embeds_consistent_manifest(self):
        import shutil
        import subprocess
        import zipfile

        (self.plugin / "defaults/bin").mkdir(parents=True)
        (self.plugin / "defaults/bin/aria2c").write_bytes(b"#!/bin/sh\n")
        (self.plugin / "defaults/bin/7zz").write_bytes(b"#!/bin/sh\n")
        (self.plugin / "README.md").write_text("# DeckHarbor\n", encoding="utf-8")
        (self.plugin / "LICENSE.md").write_text("MIT\n", encoding="utf-8")
        (self.plugin / "THIRD_PARTY_NOTICES.md").write_text("Notices\n", encoding="utf-8")
        (self.plugin / "CHANGELOG-0.5.md").write_text("# 0.5\n", encoding="utf-8")
        (self.plugin / "docs").mkdir(parents=True)
        for doc in ("catalog-sources.md", "INSTALL.md", "DEVELOPMENT.md"):
            (self.plugin / "docs" / doc).write_text("doc\n", encoding="utf-8")
        (self.plugin / "dist/frontend_build.json").write_text(
            json.dumps({"frontend_build_id": "fedcba987654"}), encoding="utf-8"
        )
        (self.plugin / "tools").mkdir(parents=True)
        shutil.copy2(ROOT / "py_modules/build_info.py", self.plugin / "py_modules/build_info.py")
        shutil.copy2(ROOT / "tools/package_plugin.py", self.plugin / "tools/package_plugin.py")

        out_zip = self.root / "DeckHarbor.v.test.zip"
        subprocess.run(
            [sys.executable, str(self.plugin / "tools/package_plugin.py"), str(out_zip)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.assertTrue(out_zip.is_file())
        self.assertTrue(out_zip.with_suffix(".zip.sha256").is_file())

        unpack_dir = self.root / "unpacked"
        with zipfile.ZipFile(out_zip) as zf:
            zf.extractall(unpack_dir)
        consistency = build_info.inspect_archive_consistency(unpack_dir / "DeckHarbor")
        self.assertFalse(consistency["mixed_build"], consistency)
        self.assertEqual(consistency["package_version"], build_info.BACKEND_VERSION)
        rt = build_info.inspect_runtime_build(
            unpack_dir / "DeckHarbor",
            frontend_version=build_info.BACKEND_VERSION,
            frontend_build_id="fedcba987654",
        )
        self.assertFalse(rt["mixed_build"], rt)
        self.assertTrue(rt["manifest_present"])
        self.assertEqual(rt["frontend_build_id"], "fedcba987654")


if __name__ == "__main__":
    unittest.main()
