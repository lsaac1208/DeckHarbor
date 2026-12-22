"""Offline tests for PC multi-part rolling downloads, link refresh, and restart recovery."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import time
import unittest
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import AsyncMock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "py_modules"))

from cloud.models import CloudProviderId, DirectLink, ShareFile
from download_engine import ARIA2_CONF, UA, Aria2Rpc
from download_queue import (
    DownloadTaskStore,
    RollingDownloadCoordinator,
    build_file_items,
    extract_active_gids,
    is_refreshable_aria2_error,
    should_preserve_partial,
    target_disk_path,
)


@dataclass
class FakeCloudFileTarget:
    file_id: str
    name: str
    size_bytes: int
    rel_dir: str = ""
    share_id: str = ""
    share_url: str = ""
    access_code: str = ""
    provider: CloudProviderId = CloudProviderId.TIANYI
    is_directory: bool = False


class FakeAria2Rpc:
    """In-memory mock matching Aria2Rpc methods for deterministic unit tests."""

    def __init__(self) -> None:
        self._seq = 0
        self.statuses: dict[str, dict] = {}
        self.added: list[dict] = []
        self.removed_results: list[str] = []
        self.removed_gids: list[str] = []
        self.changed_uris: list[dict] = []
        self.resumed_gids: list[str] = []
        self.paused_gids: list[str] = []
        self.change_uri_error: Exception | None = None

    async def add_uri(self, uri: str, dir_: str, out: str, cookie: str = "", split: int = 4, headers=None) -> str:
        self._seq += 1
        gid = f"gid-{self._seq}"
        self.added.append({
            "gid": gid,
            "uri": uri,
            "dir_": dir_,
            "out": out,
            "cookie": cookie,
            "split": split,
            "headers": headers,
        })
        self.statuses[gid] = {
            "status": "active",
            "totalLength": "0",
            "completedLength": "0",
            "downloadSpeed": "1048576",
            "errorCode": "0",
            "errorMessage": "",
            "files": [{"uris": [{"status": "used", "uri": uri}]}],
        }
        return gid

    async def tell_status(self, gid: str) -> dict:
        if gid not in self.statuses:
            raise RuntimeError(f"aria2 RPC error: GID {gid} is not found")
        return dict(self.statuses[gid])

    async def remove_result(self, gid: str) -> None:
        self.removed_results.append(gid)
        self.statuses.pop(gid, None)

    async def remove(self, gid: str) -> None:
        self.removed_gids.append(gid)
        if gid not in self.statuses:
            raise RuntimeError(f"aria2 RPC error: Active Download not found for GID#{gid}")
        self.statuses[gid]["status"] = "removed"

    async def change_uri(self, gid: str, file_index: int = 1, del_uris=None, add_uris=None, position=None):
        if self.change_uri_error is not None:
            raise self.change_uri_error
        self.changed_uris.append({
            "gid": gid,
            "file_index": file_index,
            "del_uris": list(del_uris or []),
            "add_uris": list(add_uris or []),
            "position": position,
        })
        if gid in self.statuses:
            self.statuses[gid]["files"] = [
                {"uris": [{"status": "waiting", "uri": u} for u in (add_uris or [])]}
            ]
        return [len(del_uris or []), len(add_uris or [])]

    async def resume(self, gid: str) -> None:
        self.resumed_gids.append(gid)
        if gid not in self.statuses:
            raise RuntimeError(f"aria2 RPC error: GID {gid} is not found")
        self.statuses[gid]["status"] = "active"

    async def pause(self, gid: str) -> None:
        self.paused_gids.append(gid)
        if gid not in self.statuses:
            raise RuntimeError(f"aria2 RPC error: GID {gid} is not found")
        self.statuses[gid]["status"] = "paused"


class DownloadEngineConfigAndRpcTests(unittest.IsolatedAsyncioTestCase):
    def test_aria2_conf_hardened_settings_and_preserved_flags(self):
        self.assertEqual(ARIA2_CONF["disable-ipv6"], "true")
        self.assertEqual(ARIA2_CONF["user-agent"], UA)
        self.assertEqual(ARIA2_CONF["connect-timeout"], "15")
        self.assertEqual(ARIA2_CONF["timeout"], "60")
        self.assertEqual(ARIA2_CONF["max-concurrent-downloads"], "2")
        self.assertEqual(ARIA2_CONF["max-connection-per-server"], "4")
        self.assertEqual(ARIA2_CONF["split"], "4")
        # Preserved durability flags
        self.assertEqual(ARIA2_CONF["continue"], "true")
        self.assertEqual(ARIA2_CONF["allow-overwrite"], "true")
        self.assertEqual(ARIA2_CONF["auto-file-renaming"], "false")
        self.assertEqual(ARIA2_CONF["check-integrity"], "true")
        self.assertEqual(ARIA2_CONF["always-resume"], "true")

    async def test_add_uri_default_split_and_headers_merging(self):
        rpc = Aria2Rpc("http://127.0.0.1:1/jsonrpc", "secret")
        rpc.call = AsyncMock(return_value="gid-100")

        gid = await rpc.add_uri("https://download.cloud.189.cn/f1", "/tmp/dl", "game.zip")
        self.assertEqual(gid, "gid-100")
        method, params = rpc.call.await_args.args
        self.assertEqual(method, "aria2.addUri")
        opts = params[1]
        self.assertEqual(opts["split"], "4")
        self.assertEqual(opts["max-connection-per-server"], "4")
        self.assertEqual(opts["header"], [f"User-Agent: {UA}", "Referer: https://cloud.189.cn/"])

        # Oversized split is capped and custom headers override cleanly without duplicates
        await rpc.add_uri(
            "https://download.cloud.189.cn/f2",
            "/tmp/dl",
            "game.z01",
            cookie="k=v",
            split=16,
            headers={"Referer": "https://custom.example/", "X-Trace": "abc"},
        )
        opts2 = rpc.call.await_args.args[1][1]
        self.assertEqual(opts2["split"], "4")
        self.assertIn("Referer: https://custom.example/", opts2["header"])
        self.assertNotIn("Referer: https://cloud.189.cn/", opts2["header"])
        self.assertIn("Cookie: k=v", opts2["header"])
        self.assertIn("X-Trace: abc", opts2["header"])

    async def test_change_uri_and_remove_result(self):
        rpc = Aria2Rpc("http://127.0.0.1:1/jsonrpc", "secret")
        rpc.call = AsyncMock(return_value=[1, 1])

        res = await rpc.change_uri(
            "gid-1",
            file_index=1,
            del_uris=["https://old"],
            add_uris=["https://new"],
            position=0,
        )
        self.assertEqual(res, [1, 1])
        rpc.call.assert_awaited_with(
            "aria2.changeUri",
            ["gid-1", 1, ["https://old"], ["https://new"], 0],
        )

        # remove_result ignores not-found errors
        rpc.call = AsyncMock(side_effect=RuntimeError("aria2 RPC error: GID gid-1 is not found in the download result"))
        await rpc.remove_result("gid-1")

        # remove_result still raises unexpected errors
        rpc.call = AsyncMock(side_effect=RuntimeError("aria2 RPC error: internal failure"))
        with self.assertRaises(RuntimeError):
            await rpc.remove_result("gid-1")


class DownloadQueuePrimitivesTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_should_preserve_partial_boundary_cases(self):
        # 1. Valid partial: file + non-empty .aria2, size < expected
        p1 = self.tmp / "part1.z01"
        c1 = self.tmp / "part1.z01.aria2"
        p1.write_bytes(b"12345")
        c1.write_bytes(b"\x00\x01ctrl")
        self.assertTrue(should_preserve_partial(str(p1), 100))
        # Exact size boundary (size == expected)
        self.assertTrue(should_preserve_partial(str(p1), 5))
        # Unknown expected_size (<= 0)
        self.assertTrue(should_preserve_partial(str(p1), 0))
        self.assertTrue(should_preserve_partial(str(p1), -1))

        # 2. Oversized partial (size > expected) -> False, must NOT delete
        self.assertFalse(should_preserve_partial(str(p1), 4))
        self.assertTrue(p1.exists() and c1.exists())

        # 3. Empty (0-byte) .aria2 -> False, must NOT delete
        p2 = self.tmp / "part2.z02"
        c2 = self.tmp / "part2.z02.aria2"
        p2.write_bytes(b"abc")
        c2.write_bytes(b"")
        self.assertFalse(should_preserve_partial(str(p2), 10))
        self.assertTrue(p2.exists() and c2.exists())

        # 4. Missing .aria2 control file -> False
        p3 = self.tmp / "part3.z03"
        p3.write_bytes(b"abc")
        self.assertFalse(should_preserve_partial(str(p3), 10))
        self.assertTrue(p3.exists())

        # 5. Orphan .aria2 without data file -> False
        c4 = self.tmp / "part4.z04.aria2"
        c4.write_bytes(b"meta")
        self.assertFalse(should_preserve_partial(str(self.tmp / "part4.z04"), 10))
        self.assertTrue(c4.exists())

    def test_is_refreshable_aria2_error(self):
        for code in ("1", "2", "3", "6", "19", "22", "24", 22):
            self.assertTrue(is_refreshable_aria2_error({"errorCode": code, "errorMessage": ""}))

        for msg in (
            "SSL/TLS handshake failure: protocol error",
            "The response status is not successful. status=403",
            "HTTP 410 Gone",
            "Signature expired",
            "Operation timed out",
            "Connect timeout",
            "Connection reset by peer",
        ):
            self.assertTrue(is_refreshable_aria2_error({"errorCode": "0", "errorMessage": msg}), msg)

        self.assertFalse(is_refreshable_aria2_error({"errorCode": "9", "errorMessage": "Not enough disk space"}))
        self.assertFalse(is_refreshable_aria2_error({"errorCode": "16", "errorMessage": "Could not create file"}))
        self.assertFalse(is_refreshable_aria2_error({"errorCode": "22", "errorMessage": "The response status is not successful. status=400"}))
        self.assertFalse(is_refreshable_aria2_error({"errorCode": "22", "errorMessage": "status=404"}))
        self.assertFalse(is_refreshable_aria2_error({"errorCode": "22", "errorMessage": "UserStatusFreezed"}))
        self.assertFalse(is_refreshable_aria2_error({"errorCode": "0", "errorMessage": ""}))

    def test_build_file_items_and_target_disk_path_safety(self):
        mixed_files = [
            ShareFile(file_id="dir1", name="Folder", size_bytes=0, is_directory=True, path="Folder"),
            ShareFile(file_id="f1", name="FH5.z01", size_bytes=1000, is_directory=False, path="FH5.z01"),
            FakeCloudFileTarget(file_id="f2", name="FH5.z02", size_bytes=2000, rel_dir="DLC/Pack1"),
            {"file_id": "f3", "name": "FH5.zip", "size_bytes": 3000, "rel_dir": ""},
        ]
        items = build_file_items(
            mixed_files,
            provider_id="tianyi",
            share_id="sh-123",
            share_url="https://cloud.189.cn/t/abc",
            access_code="1234",
        )
        self.assertEqual(len(items), 3)
        expected_keys = {
            "file_id", "share_id", "share_url", "access_code", "provider",
            "name", "rel_dir", "size_bytes", "gid", "status",
            "refresh_attempts", "fetched_at", "completed_bytes", "last_error",
        }
        for item in items:
            self.assertEqual(set(item.keys()), expected_keys)
            self.assertEqual(item["provider"], "tianyi")
            self.assertEqual(item["share_id"], "sh-123")
            self.assertEqual(item["status"], "pending")
            self.assertEqual(item["refresh_attempts"], 0)
            self.assertEqual(item["fetched_at"], 0.0)
            self.assertEqual(item["completed_bytes"], 0)

        dest_dir, basename = target_disk_path(str(self.tmp), items[1])
        self.assertEqual(dest_dir, str(self.tmp / "DLC" / "Pack1"))
        self.assertEqual(basename, "FH5.z02")

        for bad_item in (
            {"name": "a.zip", "rel_dir": "../escape"},
            {"name": "a.zip", "rel_dir": "sub/../../escape"},
            {"name": "a.zip", "rel_dir": "/etc/passwd"},
            {"name": "a.zip", "rel_dir": r"sub\..\escape"},
            {"name": "a.zip", "rel_dir": r"a\b"},
            {"name": "../evil.zip", "rel_dir": ""},
            {"name": "sub/evil.zip", "rel_dir": ""},
        ):
            with self.assertRaises(ValueError, msg=str(bad_item)):
                target_disk_path(str(self.tmp), bad_item)

    def test_download_task_store_persistence_sanitization_and_restart_state(self):
        store_path = self.tmp / "download_tasks.json"
        store = DownloadTaskStore(store_path)

        tasks = {
            "t-downloading": {
                "task_id": "t-downloading",
                "status": "downloading",
                "speed": 999999,
                "error": "transient notice",
                "cookie": "COOKIE_LOGIN_USER=secret",
                "access_token": "tok-secret",
                "archive_password": "zip-pwd-preserved",
                "gids": ["g-active-1", "g-active-2"],
                "file_items": [
                    {
                        "file_id": "1",
                        "name": "p1.z01",
                        "gid": "g-done-0",
                        "status": "complete",
                        "cookie": "nested-secret",
                        "headers": ["User-Agent: UA", "Cookie: a=b", "Authorization: Bearer xyz"],
                    },
                    {
                        "file_id": "2",
                        "name": "p2.z02",
                        "gid": "g-active-1",
                        "status": "active",
                        "access_code": "code123",
                    },
                    {
                        "file_id": "3",
                        "name": "p3.zip",
                        "gid": "",
                        "status": "pending",
                    },
                ],
            },
            "t-resolving": {
                "task_id": "t-resolving",
                "status": "resolving",
                "gid": "g-res-1",
                "refresh_token": "rtok-secret",
            },
            "t-complete": {
                "task_id": "t-complete",
                "status": "complete",
                "gids": ["g-finished"],
            },
            "t-failed": {
                "task_id": "t-failed",
                "status": "failed",
                "error": "磁盘空间不足",
                "gids": ["g-errored"],
            },
        }

        store.save(tasks)
        raw_text = store_path.read_text(encoding="utf-8")
        # Cookies/tokens must never hit disk
        for secret in ("COOKIE_LOGIN_USER", "tok-secret", "nested-secret", "rtok-secret", "Bearer xyz"):
            self.assertNotIn(secret, raw_text)
        # Non-credential fields preserved
        self.assertIn("zip-pwd-preserved", raw_text)
        self.assertIn("code123", raw_text)

        loaded = store.load()
        self.assertEqual(loaded["t-downloading"]["status"], "paused")
        self.assertTrue(loaded["t-downloading"]["resumable_on_restart"])
        self.assertEqual(loaded["t-downloading"]["speed"], 0)
        self.assertEqual(loaded["t-downloading"]["error"], "transient notice")
        self.assertEqual(loaded["t-downloading"]["file_items"][0]["status"], "complete")
        self.assertEqual(loaded["t-downloading"]["file_items"][1]["status"], "paused")
        self.assertEqual(loaded["t-downloading"]["file_items"][0]["headers"], ["User-Agent: UA"])

        self.assertEqual(loaded["t-resolving"]["status"], "paused")
        self.assertTrue(loaded["t-resolving"]["resumable_on_restart"])

        # Terminal states remain terminal
        self.assertEqual(loaded["t-complete"]["status"], "complete")
        self.assertNotIn("resumable_on_restart", loaded["t-complete"])
        self.assertEqual(loaded["t-failed"]["status"], "failed")
        self.assertEqual(loaded["t-failed"]["error"], "磁盘空间不足")
        self.assertNotIn("resumable_on_restart", loaded["t-failed"])

        # Only non-terminal, non-completed gids are extracted for aria2 session retention
        active_gids = store.extract_active_gids(loaded)
        self.assertEqual(active_gids, {"g-active-1", "g-res-1"})
        self.assertEqual(extract_active_gids(loaded), {"g-active-1", "g-res-1"})


class RollingDownloadCoordinatorTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dl_dir = Path(self._tmp.name)
        self.coord = RollingDownloadCoordinator()
        self.rpc = FakeAria2Rpc()

    def tearDown(self):
        self._tmp.cleanup()

    def _make_5part_task(self) -> dict:
        files = [
            ShareFile(file_id=f"f{i}", name=f"FH5.z0{i}" if i < 5 else "FH5.zip", size_bytes=1000 * i, is_directory=False)
            for i in range(1, 6)
        ]
        items = build_file_items(
            files,
            provider_id="tianyi",
            share_id="share-fh5",
            share_url="https://cloud.189.cn/t/fh5",
        )
        return {
            "task_id": "task-fh5",
            "game_id": "fh5",
            "status": "pending",
            "file_items": items,
        }

    async def test_legacy_task_without_file_items_returns_false(self):
        legacy_task = {"task_id": "legacy", "gids": ["a", "b"], "status": "downloading"}
        handled = await self.coord.poll_task(
            legacy_task,
            self.rpc,
            AsyncMock(),
            str(self.dl_dir),
        )
        self.assertFalse(handled)

    async def test_rolling_batch_dispatch_for_5_part_pc_archive(self):
        task = self._make_5part_task()
        fetched_calls: list[tuple[str, bool]] = []

        async def link_fetcher(item: dict, *, refresh: bool = False) -> str:
            fetched_calls.append((item["file_id"], refresh))
            return f"https://download.cloud.189.cn/{item['file_id']}?r={int(refresh)}&n={len(fetched_calls)}"

        # Pre-seed a valid partial for part 1 (must be preserved) and an oversized corrupt partial for part 2 (must be cleaned)
        p1 = self.dl_dir / "FH5.z01"
        c1 = self.dl_dir / "FH5.z01.aria2"
        p1.write_bytes(b"valid-partial")
        c1.write_bytes(b"ctrl-meta")
        from download_queue import _write_partmeta, partial_identity_for_item
        _write_partmeta(str(p1), partial_identity_for_item(task["file_items"][0]))

        p2 = self.dl_dir / "FH5.z02"
        c2 = self.dl_dir / "FH5.z02.aria2"
        p2.write_bytes(b"x" * 2500)  # > expected 2000
        c2.write_bytes(b"ctrl-meta")
        _write_partmeta(str(p2), partial_identity_for_item(task["file_items"][1]))

        await self.coord.start_task(task, self.rpc, link_fetcher, str(self.dl_dir), max_active_files=2)

        # Valid partial kept; invalid .aria2 removed without deleting data file upfront
        self.assertTrue(p1.exists() and c1.exists())
        self.assertTrue(p2.exists())
        self.assertFalse(c2.exists())

        # Only first 2 links fetched upfront
        self.assertEqual(fetched_calls, [("f1", False), ("f2", False)])
        self.assertEqual(task["status"], "downloading")
        self.assertEqual(task["gids"], ["gid-1", "gid-2"])
        self.assertEqual(task["gid"], "gid-1")
        self.assertEqual(task["pending_count"], 3)
        self.assertEqual(task["active_file"], "FH5.z01")

        # Part 1 completes -> Part 3 is dispatched on demand
        self.rpc.statuses["gid-1"].update(status="complete", totalLength="1000", completedLength="1000", downloadSpeed="0")
        self.rpc.statuses["gid-2"].update(status="active", totalLength="2000", completedLength="500", downloadSpeed="5000")
        self.assertTrue(await self.coord.poll_task(task, self.rpc, link_fetcher, str(self.dl_dir), max_active_files=2))
        self.assertEqual(fetched_calls, [("f1", False), ("f2", False), ("f3", False)])
        self.assertEqual(task["gids"], ["gid-2", "gid-3"])
        self.assertEqual(task["pending_count"], 2)
        self.assertEqual(task["completed"], 1500)
        self.assertEqual(task["total"], 15000)
        self.assertEqual(task["progress"], 10.0)
        self.assertEqual(task["speed"], 5000)

        # Part 2 completes -> Part 4 dispatched
        self.rpc.statuses["gid-2"].update(status="complete", totalLength="2000", completedLength="2000", downloadSpeed="0")
        self.rpc.statuses["gid-3"].update(status="active", totalLength="3000", completedLength="1000", downloadSpeed="4000")
        await self.coord.poll_task(task, self.rpc, link_fetcher, str(self.dl_dir), max_active_files=2)
        self.assertEqual([c[0] for c in fetched_calls], ["f1", "f2", "f3", "f4"])
        self.assertEqual(task["pending_count"], 1)

        # Part 3 completes -> Part 5 dispatched
        self.rpc.statuses["gid-3"].update(status="complete", totalLength="3000", completedLength="3000", downloadSpeed="0")
        await self.coord.poll_task(task, self.rpc, link_fetcher, str(self.dl_dir), max_active_files=2)
        self.assertEqual([c[0] for c in fetched_calls], ["f1", "f2", "f3", "f4", "f5"])
        self.assertEqual(task["pending_count"], 0)

        # Parts 4 and 5 complete -> entire task completes
        self.rpc.statuses["gid-4"].update(status="complete", totalLength="4000", completedLength="4000", downloadSpeed="0")
        self.rpc.statuses["gid-5"].update(status="complete", totalLength="5000", completedLength="5000", downloadSpeed="0")
        await self.coord.poll_task(task, self.rpc, link_fetcher, str(self.dl_dir), max_active_files=2)
        self.assertEqual(task["status"], "complete")
        self.assertEqual(task["progress"], 100.0)
        self.assertEqual(task["speed"], 0)
        self.assertEqual(task["pending_count"], 0)
        self.assertEqual(task["completed"], 15000)
        self.assertEqual(len(fetched_calls), 5)

    async def test_auto_refresh_on_ssl_and_403_preserves_partial_files(self):
        items = build_file_items(
            [ShareFile(file_id="f1", name="AOE2.zip", size_bytes=5000, is_directory=False)],
            provider_id="tianyi",
            share_id="sh-aoe",
            share_url="https://cloud.189.cn/t/aoe",
        )
        task = {"task_id": "task-aoe", "status": "pending", "file_items": items}
        calls: list[bool] = []

        async def link_fetcher(item: dict, *, refresh: bool = False) -> str:
            calls.append(refresh)
            return f"https://download.cloud.189.cn/aoe?attempt={len(calls)}"

        await self.coord.start_task(task, self.rpc, link_fetcher, str(self.dl_dir), max_active_files=2)
        # Simulate aria2 having written partial data + .aria2 control file
        part_file = self.dl_dir / "AOE2.zip"
        ctrl_file = self.dl_dir / "AOE2.zip.aria2"
        part_file.write_bytes(b"a" * 2000)
        ctrl_file.write_bytes(b"aria2-control-bytes")

        # 1st error: SSL/TLS handshake failure (errorCode=1)
        self.rpc.statuses["gid-1"].update(
            status="error",
            errorCode="1",
            errorMessage="SSL/TLS handshake failure: protocol error",
            completedLength="2000",
            totalLength="5000",
            downloadSpeed="0",
        )
        await self.coord.poll_task(task, self.rpc, link_fetcher, str(self.dl_dir), max_refreshes_per_file=3)

        self.assertEqual(task["status"], "downloading")
        self.assertEqual(items[0]["gid"], "gid-2")
        self.assertEqual(items[0]["refresh_attempts"], 1)
        self.assertEqual(self.rpc.removed_results, ["gid-1"])
        self.assertEqual(calls, [False, True])
        # .aria2 partial file MUST remain intact
        self.assertTrue(part_file.exists() and ctrl_file.exists())
        self.assertEqual(part_file.read_bytes(), b"a" * 2000)

        # 2nd error: HTTP 403 (errorCode=22)
        self.rpc.statuses["gid-2"].update(
            status="error",
            errorCode="22",
            errorMessage="The response status is not successful. status=403",
            completedLength="3500",
            totalLength="5000",
            downloadSpeed="0",
        )
        await self.coord.poll_task(task, self.rpc, link_fetcher, str(self.dl_dir), max_refreshes_per_file=3)

        self.assertEqual(task["status"], "downloading")
        self.assertEqual(items[0]["gid"], "gid-3")
        self.assertEqual(items[0]["refresh_attempts"], 2)
        self.assertEqual(self.rpc.removed_results, ["gid-1", "gid-2"])
        self.assertEqual(calls, [False, True, True])
        self.assertTrue(part_file.exists() and ctrl_file.exists())

        # Now completes
        self.rpc.statuses["gid-3"].update(status="complete", totalLength="5000", completedLength="5000", downloadSpeed="0")
        await self.coord.poll_task(task, self.rpc, link_fetcher, str(self.dl_dir), max_refreshes_per_file=3)
        self.assertEqual(task["status"], "complete")
        self.assertEqual(task["progress"], 100.0)

    async def test_refresh_exhaustion_marks_failed_and_preserves_partial(self):
        items = build_file_items(
            [ShareFile(file_id="f1", name="Big.z01", size_bytes=10000, is_directory=False)],
            provider_id="tianyi",
            share_id="sh-big",
            share_url="https://cloud.189.cn/t/big",
        )
        task = {"task_id": "task-big", "status": "pending", "file_items": items}
        fetcher = AsyncMock(side_effect=[f"https://download.cloud.189.cn/v{i}" for i in range(1, 10)])

        await self.coord.start_task(task, self.rpc, fetcher, str(self.dl_dir))
        part_file = self.dl_dir / "Big.z01"
        ctrl_file = self.dl_dir / "Big.z01.aria2"
        part_file.write_bytes(b"partial")
        ctrl_file.write_bytes(b"ctrl")

        # 3 allowed refreshes succeed in re-queueing
        for expected_attempt in (1, 2, 3):
            gid = items[0]["gid"]
            self.rpc.statuses[gid].update(
                status="error",
                errorCode="22",
                errorMessage="HTTP 403 Forbidden",
                downloadSpeed="0",
            )
            await self.coord.poll_task(task, self.rpc, fetcher, str(self.dl_dir), max_refreshes_per_file=3)
            self.assertEqual(task["status"], "downloading")
            self.assertEqual(items[0]["refresh_attempts"], expected_attempt)

        # 4th error exhausts max_refreshes_per_file -> task fails cleanly without deleting partial
        gid = items[0]["gid"]
        self.rpc.statuses[gid].update(
            status="error",
            errorCode="22",
            errorMessage="HTTP 403 Forbidden",
            downloadSpeed="0",
        )
        await self.coord.poll_task(task, self.rpc, fetcher, str(self.dl_dir), max_refreshes_per_file=3)
        self.assertEqual(task["status"], "failed")
        self.assertEqual(items[0]["status"], "failed")
        self.assertIn("Big.z01", task["error"])
        self.assertIn("3/3", task["error"])
        self.assertEqual(fetcher.await_count, 4)  # 1 initial + 3 refreshes
        self.assertTrue(part_file.exists() and ctrl_file.exists())

    async def test_concurrent_poll_task_lock_prevents_duplicate_refresh_and_dispatch(self):
        files = [
            ShareFile(file_id="f1", name="P1.z01", size_bytes=1000, is_directory=False),
            ShareFile(file_id="f2", name="P2.z02", size_bytes=1000, is_directory=False),
            ShareFile(file_id="f3", name="P3.zip", size_bytes=1000, is_directory=False),
        ]
        items = build_file_items(files, provider_id="tianyi", share_id="s", share_url="https://cloud.189.cn/t/x")
        task = {"task_id": "task-concurrent", "status": "pending", "file_items": items}

        refresh_calls = 0
        dispatch_calls = 0

        async def slow_link_fetcher(item: dict, *, refresh: bool = False) -> str:
            nonlocal refresh_calls, dispatch_calls
            await asyncio.sleep(0.03)
            if refresh:
                refresh_calls += 1
            else:
                dispatch_calls += 1
            return f"https://download.cloud.189.cn/{item['file_id']}?r={int(refresh)}"

        await self.coord.start_task(task, self.rpc, slow_link_fetcher, str(self.dl_dir), max_active_files=2)
        self.assertEqual(dispatch_calls, 2)

        # Simultaneous SSL error on gid-1 AND completion on gid-2 across 4 concurrent polls
        self.rpc.statuses["gid-1"].update(
            status="error",
            errorCode="1",
            errorMessage="SSL/TLS handshake failure: protocol error",
        )
        self.rpc.statuses["gid-2"].update(
            status="complete",
            totalLength="1000",
            completedLength="1000",
            downloadSpeed="0",
        )

        results = await asyncio.gather(*(
            self.coord.poll_task(task, self.rpc, slow_link_fetcher, str(self.dl_dir), max_active_files=2)
            for _ in range(4)
        ))
        self.assertEqual(results, [True, True, True, True])
        # Lock ensures exactly 1 refresh for f1 and exactly 1 dispatch for f3
        self.assertEqual(refresh_calls, 1)
        self.assertEqual(dispatch_calls, 3)
        self.assertEqual(items[0]["refresh_attempts"], 1)
        self.assertEqual(items[1]["status"], "complete")
        self.assertEqual(items[2]["status"], "active")
        self.assertEqual(len(self.rpc.added), 4)  # f1, f2, f1-refreshed, f3

    async def test_resume_task_refreshes_stale_paused_and_missing_gids(self):
        files = [
            ShareFile(file_id="f1", name="Part1.z01", size_bytes=2000, is_directory=False),
            ShareFile(file_id="f2", name="Part2.z02", size_bytes=2000, is_directory=False),
            ShareFile(file_id="f3", name="Part3.zip", size_bytes=2000, is_directory=False),
        ]
        items = build_file_items(files, provider_id="tianyi", share_id="s", share_url="https://cloud.189.cn/t/r")
        now = time.time()

        # Item 1: paused in aria2 with stale link (>120s) -> should use change_uri + resume
        items[0].update(gid="gid-stale", status="paused", fetched_at=now - 300.0)
        self.rpc.statuses["gid-stale"] = {
            "status": "paused",
            "totalLength": "2000",
            "completedLength": "800",
            "downloadSpeed": "0",
            "files": [{"uris": [{"status": "waiting", "uri": "https://download.cloud.189.cn/expired-1"}]}],
        }

        # Item 2: gid missing in aria2 after restart, valid .aria2 partial on disk -> re-add keeping .aria2
        items[1].update(gid="gid-lost", status="paused", fetched_at=now - 300.0)
        p2 = self.dl_dir / "Part2.z02"
        c2 = self.dl_dir / "Part2.z02.aria2"
        p2.write_bytes(b"keep-this-partial")
        c2.write_bytes(b"aria2-state")
        from download_queue import _write_partmeta, partial_identity_for_item
        _write_partmeta(str(p2), partial_identity_for_item(items[1]))

        task = {
            "task_id": "task-resume",
            "status": "paused",
            "resumable_on_restart": True,
            "file_items": items,
        }

        fetched: list[tuple[str, bool]] = []

        async def link_fetcher(item: dict, *, refresh: bool = False) -> str:
            fetched.append((item["file_id"], refresh))
            return f"https://download.cloud.189.cn/fresh-{item['file_id']}"

        await self.coord.resume_task(
            task,
            self.rpc,
            link_fetcher,
            str(self.dl_dir),
            max_active_files=2,
            stale_after_sec=120.0,
        )

        self.assertEqual(task["status"], "downloading")
        self.assertFalse(task["resumable_on_restart"])
        self.assertEqual(fetched, [("f1", True), ("f2", True)])

        # Item 1 refreshed in-place via change_uri + resume
        self.assertEqual(len(self.rpc.changed_uris), 1)
        self.assertEqual(self.rpc.changed_uris[0]["gid"], "gid-stale")
        self.assertEqual(self.rpc.changed_uris[0]["del_uris"], ["https://download.cloud.189.cn/expired-1"])
        self.assertEqual(self.rpc.changed_uris[0]["add_uris"], ["https://download.cloud.189.cn/fresh-f1"])
        self.assertIn("gid-stale", self.rpc.resumed_gids)
        self.assertEqual(items[0]["status"], "active")

        # Item 2 re-added with fresh URL while keeping .aria2 partial intact
        self.assertEqual(items[1]["status"], "active")
        self.assertNotEqual(items[1]["gid"], "gid-lost")
        self.assertTrue(p2.exists() and c2.exists())
        self.assertEqual(p2.read_bytes(), b"keep-this-partial")

        # Item 3 remains pending (max_active_files=2)
        self.assertEqual(items[2]["status"], "pending")
        self.assertEqual(task["pending_count"], 1)

    async def test_resume_task_unpauses_fresh_link_and_falls_back_on_change_uri_error(self):
        # Fresh paused item: unpause without refetch
        items_fresh = build_file_items(
            [ShareFile(file_id="f1", name="Fresh.zip", size_bytes=1000, is_directory=False)],
            provider_id="tianyi",
            share_id="s",
            share_url="https://cloud.189.cn/t/fresh",
        )
        items_fresh[0].update(gid="gid-fresh", status="paused", fetched_at=time.time() - 10.0)
        self.rpc.statuses["gid-fresh"] = {
            "status": "paused",
            "totalLength": "1000",
            "completedLength": "100",
            "downloadSpeed": "0",
            "files": [{"uris": [{"status": "waiting", "uri": "https://download.cloud.189.cn/still-valid"}]}],
        }
        task_fresh = {"task_id": "t-fresh", "status": "paused", "file_items": items_fresh}
        fetcher = AsyncMock(return_value="https://should-not-be-called")
        await self.coord.resume_task(task_fresh, self.rpc, fetcher, str(self.dl_dir), stale_after_sec=120.0)
        fetcher.assert_not_awaited()
        self.assertIn("gid-fresh", self.rpc.resumed_gids)
        self.assertEqual(task_fresh["status"], "downloading")

        # Stale paused item where change_uri raises -> falls back to re-add keeping .aria2 partial
        rpc2 = FakeAria2Rpc()
        rpc2.change_uri_error = RuntimeError("changeUri rejected")
        items_fb = build_file_items(
            [ShareFile(file_id="f2", name="Fallback.zip", size_bytes=1000, is_directory=False)],
            provider_id="tianyi",
            share_id="s",
            share_url="https://cloud.189.cn/t/fb",
        )
        items_fb[0].update(gid="gid-fb", status="paused", fetched_at=time.time() - 500.0)
        rpc2.statuses["gid-fb"] = {
            "status": "paused",
            "totalLength": "1000",
            "completedLength": "300",
            "downloadSpeed": "0",
            "files": [{"uris": [{"status": "waiting", "uri": "https://old"}]}],
        }
        pf = self.dl_dir / "Fallback.zip"
        cf = self.dl_dir / "Fallback.zip.aria2"
        pf.write_bytes(b"partial-bytes")
        cf.write_bytes(b"ctrl")
        from download_queue import _write_partmeta, partial_identity_for_item
        _write_partmeta(str(pf), partial_identity_for_item(items_fb[0]))

        task_fb = {"task_id": "t-fb", "status": "paused", "file_items": items_fb}
        fetcher2 = AsyncMock(return_value="https://download.cloud.189.cn/new-fb")
        await self.coord.resume_task(task_fb, rpc2, fetcher2, str(self.dl_dir), stale_after_sec=120.0)
        self.assertEqual(task_fb["status"], "downloading")
        self.assertEqual(items_fb[0]["status"], "active")
        self.assertEqual(items_fb[0]["gid"], "gid-1")
        self.assertIn("gid-fb", rpc2.removed_gids)
        self.assertTrue(pf.exists() and cf.exists())

    async def test_add_uri_does_not_duplicate_cookie_and_reconcile_pauses_paused_gids(self):
        rpc = FakeAria2Rpc()
        await rpc.add_uri(
            "https://d.pcs.baidu.com/f1",
            str(self.dl_dir),
            "f1.zip",
            cookie="",
            headers={"Cookie": "BDUSS=secret", "User-Agent": "pan.baidu.com"},
        )
        # Call real Aria2Rpc.add_uri against mocked .call
        real_rpc = Aria2Rpc("http://127.0.0.1:1/jsonrpc", "sec")
        calls = []

        async def fake_call(method, params=None):
            calls.append((method, params))
            if method == "aria2.tellActive":
                return [{"gid": "gid-pause", "status": "active"}, {"gid": "gid-orphan", "status": "active"}]
            if method == "aria2.tellWaiting":
                return []
            return "gid-real"

        real_rpc.call = fake_call
        await real_rpc.add_uri(
            "https://d.pcs.baidu.com/f1",
            str(self.dl_dir),
            "f1.zip",
            cookie="",
            headers={"Cookie": "BDUSS=secret", "User-Agent": "pan.baidu.com"},
        )
        hdrs = calls[0][1][1]["header"]
        cookie_hdrs = [h for h in hdrs if h.lower().startswith("cookie:")]
        self.assertEqual(cookie_hdrs, ["Cookie: BDUSS=secret"])

        calls.clear()
        await real_rpc.reconcile(active_gids={"gid-pause"}, paused_gids={"gid-pause"})
        methods = [(m, p[0] if p else None) for m, p in calls]
        self.assertIn(("aria2.forcePause", "gid-pause"), methods)
        self.assertIn(("aria2.forceRemove", "gid-orphan"), methods)
        self.assertIn(("aria2.saveSession", None), methods)

    async def test_dispatch_failure_preserves_disk_and_failure_pauses_siblings(self):
        # 1. Existing non-.aria2 file and existing .aria2 partial are untouched when link_fetcher raises
        existing_file = self.dl_dir / "SafeFile.iso"
        existing_file.write_bytes(b"precious-rom-bytes")
        items_fail = build_file_items(
            [ShareFile(file_id="f1", name="SafeFile.iso", size_bytes=999, is_directory=False)],
            provider_id="tianyi", share_id="s", share_url="https://cloud.189.cn/t/safe",
        )
        t_fail = {"task_id": "t-safe", "status": "downloading", "file_items": items_fail}
        with self.assertRaises(RuntimeError):
            await self.coord.start_task(t_fail, self.rpc, AsyncMock(side_effect=RuntimeError("network")), str(self.dl_dir))
        self.assertEqual(existing_file.read_bytes(), b"precious-rom-bytes")

        # 2. Permanent failure on item 1 pauses active item 2 in aria2
        files = [
            ShareFile(file_id="f1", name="Part1.zip", size_bytes=100, is_directory=False),
            ShareFile(file_id="f2", name="Part2.zip", size_bytes=100, is_directory=False),
        ]
        items = build_file_items(files, provider_id="tianyi", share_id="s", share_url="https://cloud.189.cn/t/sib")
        task = {"task_id": "t-sib", "status": "downloading", "file_items": items}
        fetcher = AsyncMock(side_effect=["https://example.com/1", "https://example.com/2"])
        await self.coord.start_task(task, self.rpc, fetcher, str(self.dl_dir), max_active_files=2)
        g1, g2 = items[0]["gid"], items[1]["gid"]
        self.rpc.statuses[g1] = {"status": "error", "errorCode": "4", "errorMessage": "file not found"}
        self.rpc.statuses[g2] = {"status": "active", "totalLength": "100", "completedLength": "10", "downloadSpeed": "5"}
        await self.coord.poll_task(task, self.rpc, fetcher, str(self.dl_dir), max_active_files=2)
        self.assertEqual(task["status"], "failed")
        self.assertIn(g2, self.rpc.paused_gids)
        self.assertEqual(items[1]["status"], "paused")

    async def test_resume_skips_change_uri_with_headers_and_raises_on_rpc_timeout(self):
        # 1. Stale paused item with headers/cookie skips changeUri and calls add_uri with new headers
        items = build_file_items(
            [ShareFile(file_id="b1", name="Baidu.zip", size_bytes=1000, is_directory=False)],
            provider_id="baidu", share_id="s", share_url="https://pan.baidu.com/s/1abc",
        )
        items[0].update(gid="gid-b1", status="paused", fetched_at=time.time() - 500.0)
        self.rpc.statuses["gid-b1"] = {"status": "paused", "files": [{"uris": [{"uri": "https://old"}]}]}
        task = {"task_id": "t-baidu", "status": "paused", "file_items": items}
        fetcher = AsyncMock(return_value={
            "url": "https://d.pcs.baidu.com/new",
            "cookie": "BDUSS=new",
            "headers": {"User-Agent": "pan.baidu.com"},
        })
        await self.coord.resume_task(task, self.rpc, fetcher, str(self.dl_dir), stale_after_sec=120.0)
        self.assertEqual(len(self.rpc.changed_uris), 0)
        self.assertEqual(self.rpc.added[-1]["cookie"], "BDUSS=new")

        # 2. RPC timeout on tell_status raises instead of spawning duplicate add_uri
        rpc_err = FakeAria2Rpc()
        async def fail_tell(_gid):
            raise TimeoutError("rpc timed out")
        rpc_err.tell_status = fail_tell
        items2 = build_file_items(
            [ShareFile(file_id="x1", name="X.zip", size_bytes=100, is_directory=False)],
            provider_id="tianyi", share_id="s", share_url="https://cloud.189.cn/t/x",
        )
        items2[0].update(gid="gid-live", status="paused", fetched_at=time.time() - 500.0)
        with self.assertRaises(RuntimeError):
            await self.coord.resume_task({"task_id": "t-timeout", "status": "paused", "file_items": items2}, rpc_err, AsyncMock(), str(self.dl_dir))
        self.assertEqual(len(rpc_err.added), 0)

    def test_store_redacts_url_secrets_and_resets_stuck_extract_import(self):
        store = DownloadTaskStore(self.dl_dir / "tasks.json")
        store.save({
            "t1": {
                "task_id": "t1",
                "status": "complete",
                "extract_status": "running",
                "import_status": "importing",
                "error": "GET https://d.pcs.baidu.com/f?access_token=SECRET123&sig=XYZ",
            }
        })
        raw_text = (self.dl_dir / "tasks.json").read_text(encoding="utf-8")
        self.assertNotIn("SECRET123", raw_text)
        self.assertNotIn("XYZ", raw_text)
        loaded = store.load()["t1"]
        self.assertEqual(loaded["extract_status"], "failed")
        self.assertEqual(loaded["import_status"], "failed")

    async def test_resume_task_rolls_back_first_item_on_second_item_failure(self):
        items = build_file_items(
            [
                ShareFile(file_id="f1", name="P1.zip", size_bytes=100, is_directory=False),
                ShareFile(file_id="f2", name="P2.zip", size_bytes=100, is_directory=False),
            ],
            provider_id="tianyi", share_id="s", share_url="https://cloud.189.cn/t/rb",
        )
        items[0].update(gid="gid-1", status="paused", fetched_at=time.time() - 5.0)
        items[1].update(gid="gid-2", status="paused", fetched_at=time.time() - 5.0)
        rpc = FakeAria2Rpc()
        rpc.statuses["gid-1"] = {"status": "paused"}
        async def tell_boom(gid):
            if gid == "gid-2":
                raise TimeoutError("rpc timed out")
            return dict(rpc.statuses[gid])
        rpc.tell_status = tell_boom
        task = {"task_id": "t-rb", "status": "paused", "resumable_on_restart": True, "file_items": items}
        with self.assertRaises(RuntimeError):
            await self.coord.resume_task(task, rpc, AsyncMock(), str(self.dl_dir), stale_after_sec=120.0)
        # First item must be paused back in aria2 and task metadata rolled back
        self.assertEqual(rpc.statuses["gid-1"]["status"], "paused")
        self.assertEqual(task["status"], "paused")
        self.assertTrue(task["resumable_on_restart"])
        self.assertEqual(items[0]["status"], "paused")
        self.assertEqual(items[1]["status"], "paused")

        # Pending item dispatch failure while item 1 already resumed also rolls back; rollback pause failure surfaces accurately
        items_p = build_file_items(
            [
                ShareFile(file_id="f1", name="P1.zip", size_bytes=100, is_directory=False),
                ShareFile(file_id="f2", name="P2.zip", size_bytes=100, is_directory=False),
            ],
            provider_id="tianyi", share_id="s", share_url="https://cloud.189.cn/t/pend",
        )
        items_p[0].update(gid="gid-p1", status="paused", fetched_at=time.time() - 5.0)
        items_p[1].update(gid="", status="pending")
        rpc_p = FakeAria2Rpc()
        rpc_p.statuses["gid-p1"] = {"status": "paused"}
        task_p = {"task_id": "t-p", "status": "paused", "resumable_on_restart": True, "file_items": items_p}
        with self.assertRaises(RuntimeError):
            await self.coord.resume_task(task_p, rpc_p, AsyncMock(side_effect=RuntimeError("fetch failed")), str(self.dl_dir), stale_after_sec=120.0)
        self.assertEqual(rpc_p.statuses["gid-p1"]["status"], "paused")
        self.assertEqual(task_p["status"], "paused")
        self.assertEqual(items_p[1]["status"], "pending")

        # When rollback pause fails, task surfaces active gid accurately instead of masking as paused
        async def fail_pause(_gid):
            raise RuntimeError("aria2 connection lost")
        rpc_p.pause = fail_pause
        with self.assertRaisesRegex(RuntimeError, "回滚失败"):
            await self.coord.resume_task(task_p, rpc_p, AsyncMock(side_effect=RuntimeError("fetch failed")), str(self.dl_dir), stale_after_sec=120.0)
        self.assertEqual(task_p["status"], "failed")
        self.assertEqual(items_p[0]["status"], "active")
        self.assertIn("gid-p1", task_p["gids"])

        # Pending item 1 dispatches, pending item 2 fails target_disk_path -> item 1 newly added GID is rolled back & removed
        items_path_err = [
            {"file_id": "x1", "name": "Good.zip", "size_bytes": 100, "rel_dir": "", "status": "pending", "gid": ""},
            {"file_id": "x2", "name": "Bad.zip", "size_bytes": 100, "rel_dir": "../evil", "status": "pending", "gid": ""},
        ]
        rpc_pe = FakeAria2Rpc()
        task_pe = {"task_id": "t-pe", "status": "paused", "resumable_on_restart": True, "file_items": items_path_err}
        with self.assertRaises(ValueError):
            await self.coord.resume_task(
                task_pe,
                rpc_pe,
                AsyncMock(return_value="https://download.cloud.189.cn/good"),
                str(self.dl_dir),
                max_active_files=2,
            )
        self.assertEqual(len(rpc_pe.added), 1)
        added_gid = rpc_pe.added[0]["gid"]
        self.assertIn(added_gid, rpc_pe.removed_gids)
        self.assertEqual(task_pe["status"], "paused")
        self.assertEqual(items_path_err[0]["status"], "pending")
        self.assertEqual(items_path_err[0]["gid"], "")

    async def test_resume_rebuilds_gid_when_old_gid_had_auth_and_new_link_switches_to_public(self):
        items = build_file_items(
            [ShareFile(file_id="qf1", name="Quark.zip", size_bytes=1000, is_directory=False)],
            provider_id="quark", share_id="qk", share_url="https://pan.quark.cn/s/qk",
        )
        rpc = FakeAria2Rpc()
        task = {"task_id": "t-quark-auth", "status": "downloading", "file_items": items}
        await self.coord.start_task(
            task,
            rpc,
            AsyncMock(return_value=DirectLink(
                url="https://dl-pc.quark.cn/part?v=1",
                cookie="__pus=secret_cookie",
                headers={"Referer": "https://pan.quark.cn/"},
            )),
            str(self.dl_dir),
        )
        old_gid = items[0]["gid"]
        self.assertTrue(items[0]["gid_has_auth"])
        # Persist and reload to verify gid_has_auth survives task store round-trip
        store = DownloadTaskStore(self.dl_dir / "q_tasks.json")
        store.save({"t-quark-auth": task})
        reloaded = store.load()["t-quark-auth"]
        self.assertTrue(reloaded["file_items"][0]["gid_has_auth"])

        reloaded["file_items"][0]["fetched_at"] = time.time() - 300.0
        rpc.statuses[old_gid] = {
            "status": "paused",
            "totalLength": "1000",
            "completedLength": "200",
            "files": [{"uris": [{"status": "waiting", "uri": "https://dl-pc.quark.cn/part?v=1"}]}],
        }
        await self.coord.resume_task(
            reloaded,
            rpc,
            AsyncMock(return_value=DirectLink(url="https://files.example.org/public-part.zip", cookie="", headers={})),
            str(self.dl_dir),
            stale_after_sec=120.0,
        )
        # Must NOT reuse old_gid via changeUri because old_gid still carries Quark Cookie in aria2!
        self.assertEqual(len(rpc.changed_uris), 0)
        self.assertIn(old_gid, rpc.removed_gids)
        self.assertEqual(len(rpc.added), 2)
        self.assertEqual(rpc.added[-1]["cookie"], "")
        self.assertIsNone(rpc.added[-1]["headers"])
        self.assertFalse(reloaded["file_items"][0]["gid_has_auth"])

        # Legacy item without gid_has_auth keeps None after same-origin changeUri so later cross-origin still rebuilds!
        leg_items = build_file_items(
            [ShareFile(file_id="lf1", name="Legacy.zip", size_bytes=500, is_directory=False)],
            provider_id="direct", share_id="https://a.example/leg.zip", share_url="https://a.example/leg.zip",
        )
        leg_items[0].update(gid="gid-leg", status="paused", fetched_at=time.time() - 300.0)
        rpc.statuses["gid-leg"] = {
            "status": "paused", "totalLength": "500", "completedLength": "100",
            "files": [{"uris": [{"status": "waiting", "uri": "https://a.example/leg.zip?v=1"}]}],
        }
        leg_task = {"task_id": "t-leg", "status": "paused", "file_items": leg_items}
        await self.coord.resume_task(
            leg_task, rpc, AsyncMock(return_value="https://a.example/leg.zip?v=2"), str(self.dl_dir), stale_after_sec=120.0,
        )
        self.assertEqual(len(rpc.changed_uris), 1)
        self.assertNotIn("gid_has_auth", leg_items[0])
        leg_items[0].update(status="paused", fetched_at=time.time() - 300.0)
        rpc.statuses["gid-leg"]["files"] = [{"uris": [{"status": "waiting", "uri": "https://a.example/leg.zip?v=2"}]}]
        await self.coord.resume_task(
            leg_task, rpc, AsyncMock(return_value="https://b.example/leg.zip"), str(self.dl_dir), stale_after_sec=120.0,
        )
        self.assertEqual(len(rpc.changed_uris), 1)
        self.assertIn("gid-leg", rpc.removed_gids)

    async def test_poll_task_http_400_user_status_freezed_fails_immediately_with_chinese(self):
        import io
        from unittest.mock import patch
        from urllib.error import HTTPError

        items = build_file_items(
            [ShareFile(file_id="rf1", name="RAILGRADE.zip", size_bytes=3754, is_directory=False)],
            provider_id="tianyi", share_id="12512", share_url="https://cloud.189.cn/t/rail",
        )
        rpc = FakeAria2Rpc()
        task = {"task_id": "t-400", "status": "downloading", "file_items": items}
        fetcher = AsyncMock(return_value="https://download.cloud.189.cn/file/downloadFile.action?dt=61")
        await self.coord.start_task(task, rpc, fetcher, str(self.dl_dir))
        gid = items[0]["gid"]
        rpc.statuses[gid] = {
            "status": "error",
            "errorCode": "22",
            "errorMessage": "The response status is not successful. status=400",
            "files": [{"uris": [{"status": "error", "uri": "https://download.cloud.189.cn/file/downloadFile.action?dt=61"}]}],
        }
        fetcher.reset_mock()
        xml_err = HTTPError(
            "https://download.cloud.189.cn/file/downloadFile.action?dt=61", 400, "Bad Request", {},
            io.BytesIO(b"<?xml version=\"1.0\"?><error><code>UserStatusFreezed</code></error>"),
        )
        with patch("urllib.request.urlopen", side_effect=xml_err):
            handled = await self.coord.poll_task(task, rpc, fetcher, str(self.dl_dir))
        self.assertTrue(handled)
        self.assertEqual(task["status"], "failed")
        fetcher.assert_not_awaited()
        self.assertEqual(items[0]["refresh_attempts"], 0)
        self.assertIn("UserStatusFreezed", task["error"])
        self.assertIn("冻结", task["error"])


class PluginArchiveIsolationRegressionTests(unittest.TestCase):
    """A7 / D01: Concurrent tasks with identical filenames stay isolated across download_start & delete_archive."""

    def test_a7_p0_d01_concurrent_identical_pc_zip_and_protected_archives(self):
        import importlib.util
        import logging
        import os
        import types
        from unittest.mock import patch
        from cloud.models import CloudCredential, ShareInfo

        decky_stub = types.SimpleNamespace(
            logger=logging.getLogger("test_d01_gate"),
            DECKY_PLUGIN_SETTINGS_DIR=tempfile.gettempdir(),
            DECKY_PLUGIN_DIR=str(ROOT),
            DECKY_USER_HOME=os.path.expanduser("~"),
        )
        spec = importlib.util.spec_from_file_location("plugin_d01_gate", ROOT / "main.py")
        main_mod = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"decky": decky_stub}):
            with patch("ctypes.CDLL", side_effect=OSError("test isolation")):
                spec.loader.exec_module(main_mod)

        with tempfile.TemporaryDirectory() as tmp:
            dl_root = Path(tmp) / "downloads"
            inst_root = Path(tmp) / "installs"
            dl_root.mkdir()
            inst_root.mkdir()

            p = object.__new__(main_mod.Plugin)
            p._ok = True
            p._unloading = False
            p._downloads = {}
            p._background_tasks = set()
            p._start_background = lambda coro: coro.close() if hasattr(coro, "close") else None
            p._settings_lock = asyncio.Lock()
            p._dl_dir = str(dl_root)
            p._inst_dir = str(inst_root)
            p._get_dl_dir = lambda: str(dl_root)
            p._install_base = lambda: str(inst_root)
            p._catalog_item_cover = lambda _item: ""
            p._download_store = DownloadTaskStore(os.path.join(tmp, "download_tasks.json"))
            p._session_mgr = types.SimpleNamespace(
                ensure_valid=AsyncMock(return_value=CloudCredential(CloudProviderId.TIANYI, cookie="COOKIE=1"))
            )
            p._baidu = None
            p._catalog_items = [
                {"game_id": "g_a", "title": "Game A", "platform": "pc", "file_name": "PC.zip", "down_url": "https://cloud.189.cn/t/shareA"},
                {"game_id": "g_b", "title": "Game B", "platform": "pc", "file_name": "PC.zip", "down_url": "https://cloud.189.cn/t/shareB"},
            ]

            rpc = FakeAria2Rpc()
            p._engine = types.SimpleNamespace(ready=True, rpc=rpc, start=AsyncMock())

            shares = {
                "https://cloud.189.cn/t/shareA": ShareInfo(
                    CloudProviderId.TIANYI, "shareA", "s_a", "", "A", [ShareFile("fa1", "PC.zip", 100, False)]
                ),
                "https://cloud.189.cn/t/shareB": ShareInfo(
                    CloudProviderId.TIANYI, "shareB", "s_b", "", "B", [ShareFile("fb1", "PC.zip", 200, False)]
                ),
            }
            p._tianyi = types.SimpleNamespace(
                provider_id=CloudProviderId.TIANYI,
                resolve_share=AsyncMock(side_effect=lambda url, _c, access_code="": shares[url]),
                fetch_direct_link=AsyncMock(side_effect=lambda *, file_id, share_id, credential: DirectLink(f"https://cdn.example/{share_id}/{file_id}")),
            )

            async def _run():
                with patch.dict(os.environ, {"HOME": tmp, "DECKY_USER_HOME": tmp, "DECKY_PLUGIN_SETTINGS_DIR": tmp}), \
                     patch.object(main_mod, "_state_dir", return_value=tmp):
                    ra = await p.download_start({"share_url": "https://cloud.189.cn/t/shareA", "file_name": "PC.zip", "game_id": "g_a", "game_title": "Game A", "platform": "pc"})
                    rb = await p.download_start({"share_url": "https://cloud.189.cn/t/shareB", "file_name": "PC.zip", "game_id": "g_b", "game_title": "Game B", "platform": "pc"})
                    self.assertEqual(ra["status"], "success", ra)
                    self.assertEqual(rb["status"], "success", rb)

                    ta = p._downloads[ra["data"]["task_id"]]
                    tb = p._downloads[rb["data"]["task_id"]]
                    self.assertNotEqual(ta["download_dir"], tb["download_dir"])

                    file_a = Path(ta["file_path"])
                    file_b = Path(tb["file_path"])
                    file_a.parent.mkdir(parents=True, exist_ok=True)
                    file_b.parent.mkdir(parents=True, exist_ok=True)
                    file_a.write_bytes(b"archive-A")
                    file_b.write_bytes(b"archive-B")

                    # Finish A, keep B paused/active; deleting A's archive removes ONLY A and preserves B
                    ta["status"] = "complete"
                    ta["extract_status"] = "complete"
                    ta["has_extracted_archives"] = True
                    ta["extracted_archive_paths"] = [str(file_a)]
                    tb["status"] = "paused"

                    del_a = await p.delete_archive({"file_path": str(file_a), "task_id": ta["task_id"]})
                    self.assertEqual(del_a["status"], "success", del_a)
                    self.assertFalse(file_a.exists())
                    self.assertTrue(file_b.exists())
                    self.assertEqual(file_b.read_bytes(), b"archive-B")

                    # Empty task-isolated dir removed cleanly; now test hardlink & direct-launch ROM protection
                    hard_dir = dl_root / "HardCheck"
                    hard_dir.mkdir(parents=True, exist_ok=True)
                    hard_src = hard_dir / "Hard.zip"
                    hard_dst = dl_root / "KeepHard.zip"
                    hard_src.write_bytes(b"hard")
                    os.link(hard_src, hard_dst)
                    del_hard = await p.delete_archive({"file_path": str(hard_src)})
                    self.assertEqual(del_hard["status"], "success")
                    self.assertEqual(del_hard["data"].get("skipped"), "shared_hardlink")
                    self.assertTrue(hard_src.exists())

                    xci_rom = dl_root / "DirectRom.xci"
                    xci_rom.write_bytes(b"xci")
                    import installed_games
                    installed_games.save_installed_games([{"game_id": "sw_1", "rom_path": str(xci_rom)}])
                    del_xci = await p.delete_archive({"file_path": str(xci_rom)})
                    self.assertEqual(del_xci["status"], "success")
                    self.assertEqual(del_xci["data"].get("skipped"), "direct_launch_rom")
                    self.assertTrue(xci_rom.exists())

            asyncio.run(_run())


class Phase1060RecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def test_b1_d17_store_schema_migration_backup_and_idempotency(self):
        with tempfile.TemporaryDirectory() as tmp:
            store_path = Path(tmp) / "download_tasks.json"
            legacy_payload = {
                "t_done": {
                    "task_id": "t_done",
                    "status": "complete",
                    "extract_status": "complete",
                    "import_status": "complete",
                    "game_id": "g_done",
                },
                "t_import_interrupted": {
                    "task_id": "t_import_interrupted",
                    "status": "complete",
                    "extract_status": "complete",
                    "import_status": "importing",
                    "steam_appid": 123456,
                    "import_intent": {"game_id": "g_imp", "assigned_appid": 123456},
                    "game_id": "g_imp",
                },
                "t_failed": {
                    "task_id": "t_failed",
                    "status": "failed",
                    "error": "disk full",
                },
            }
            store_path.write_text(json.dumps(legacy_payload), encoding="utf-8")

            from download_queue import DownloadTaskStore, TASK_STORE_SCHEMA_VERSION

            store = DownloadTaskStore(str(store_path))
            first = store.load()
            self.assertTrue((Path(tmp) / "download_tasks.backup-pre-v2.json").exists())
            self.assertEqual(first["t_done"]["import_status"], "complete")
            self.assertEqual(first["t_done"]["outcome"], "success")
            self.assertEqual(first["t_import_interrupted"]["import_status"], "awaiting_verification")
            self.assertEqual(first["t_failed"]["status"], "failed")
            self.assertGreaterEqual(int(first["t_failed"].get("revision", 0)), 1)

            raw_saved = json.loads(store_path.read_text(encoding="utf-8"))
            self.assertEqual(raw_saved["schema_version"], TASK_STORE_SCHEMA_VERSION)

            second = store.load()
            self.assertEqual(set(second.keys()), set(first.keys()))
            self.assertEqual(second["t_import_interrupted"]["import_status"], "awaiting_verification")

    async def test_b2_d02_cross_source_and_revision_partial_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            dl_dir = Path(tmp) / "downloads"
            dl_dir.mkdir(parents=True, exist_ok=True)
            item_a = build_file_items(
                [ShareFile(file_id="f1", name="Game.z01", size_bytes=1000, is_directory=False, remote_revision="rev-1")],
                provider_id="tianyi",
                share_id="share-A",
                share_url="https://cloud.189.cn/t/A",
            )[0]
            task_a = {"task_id": "task-A", "target_volume_id": "vol-1", "file_items": [item_a]}
            path_a = RollingDownloadCoordinator._prepare_item_disk(str(dl_dir), "Game.z01", item_a, task=task_a, download_dir=str(dl_dir))
            Path(path_a).write_bytes(b"a" * 400)
            Path(f"{path_a}.aria2").write_bytes(b"ctrl-a")

            # Same name & exact same size from different share must quarantine partial + drop .aria2
            item_b = build_file_items(
                [ShareFile(file_id="f1", name="Game.z01", size_bytes=1000, is_directory=False, remote_revision="rev-1")],
                provider_id="tianyi",
                share_id="share-B",
                share_url="https://cloud.189.cn/t/B",
            )[0]
            task_b = {"task_id": "task-B", "target_volume_id": "vol-1", "file_items": [item_b]}
            path_b = RollingDownloadCoordinator._prepare_item_disk(str(dl_dir), "Game.z01", item_b, task=task_b, download_dir=str(dl_dir))
            self.assertFalse(Path(f"{path_b}.aria2").exists())
            stale_files = list(dl_dir.glob("Game.z01.stale-*"))
            self.assertEqual(len(stale_files), 1)
            self.assertEqual(stale_files[0].read_bytes(), b"a" * 400)

            # Matching provider/share/file/revision/size preserves partial .aria2
            Path(path_b).write_bytes(b"b" * 300)
            Path(f"{path_b}.aria2").write_bytes(b"ctrl-b")
            RollingDownloadCoordinator._prepare_item_disk(str(dl_dir), "Game.z01", item_b, task=task_b, download_dir=str(dl_dir))
            self.assertTrue(Path(f"{path_b}.aria2").exists())

    async def test_missing_or_invalid_metadata_is_never_reused(self):
        with tempfile.TemporaryDirectory() as tmp:
            for n, meta in enumerate((None, "{not-json")):
                name = f"old{n}.zip"
                p = Path(tmp) / name
                p.write_bytes(b"previous")
                Path(str(p)+".aria2").write_bytes(b"partial")
                if meta:
                    Path(str(p)+".partmeta.json").write_text(meta)
                RollingDownloadCoordinator._prepare_item_disk(tmp, name, {"name": name, "file_id": "new"})
                self.assertFalse(p.exists())
                self.assertFalse(Path(str(p)+".aria2").exists())
                self.assertEqual(next(Path(tmp).glob(name+".stale-*")).read_bytes(), b"previous")

    async def test_b2_d08_verify_completed_file_sizes_blocks_single_byte_mismatch(self):
        import main as main_mod
        from download_queue import DownloadTaskStore, verify_completed_file_sizes

        with tempfile.TemporaryDirectory() as tmp:
            dl_dir = Path(tmp) / "downloads"
            inst_dir = Path(tmp) / "installs"
            dl_dir.mkdir(parents=True, exist_ok=True)
            inst_dir.mkdir(parents=True, exist_ok=True)

            item = build_file_items(
                [ShareFile(file_id="f1", name="Clip.zip", size_bytes=1024, is_directory=False)],
                provider_id="tianyi",
                share_id="sh1",
                share_url="https://cloud.189.cn/t/sh1",
                download_dir=str(dl_dir),
                owner_task_id="t_d08",
            )[0]
            (dl_dir / "Clip.zip").write_bytes(b"x" * 1023)  # 1-byte truncated

            task = {
                "task_id": "t_d08",
                "game_id": "pc_clip",
                "platform": "pc",
                "status": "complete",
                "download_dir": str(dl_dir),
                "file_names": ["Clip.zip"],
                "file_items": [item],
            }
            ver = verify_completed_file_sizes(task, str(dl_dir))
            self.assertFalse(ver["ok"])
            self.assertEqual(ver["mismatches"][0]["actual"], 1023)
            self.assertEqual(ver["mismatches"][0]["expected"], 1024)

            p = object.__new__(main_mod.Plugin)
            p._ok = True
            p._downloads = {"t_d08": task}
            p._catalog_items = []
            p._get_dl_dir = lambda: str(dl_dir)
            p._install_base = lambda: str(inst_dir)
            p._download_store = DownloadTaskStore(str(Path(tmp) / "tasks.json"))
            p._start_background = lambda coro: coro.close() if hasattr(coro, "close") else None

            await p._auto_extract_impl("t_d08", task)
            self.assertEqual(task["extract_status"], "failed")
            self.assertEqual(task["error_category"], "size_mismatch")
            self.assertEqual(task["first_failed_file"], "Clip.zip")

    async def test_b4_d03_d04_d05_d06_d07_d16_7zz_and_staging_recovery(self):
        import main as main_mod
        import types
        from unittest.mock import patch
        from download_queue import DownloadTaskStore
        from install_pipeline import compute_multi_archive_progress

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dl_dir = root / "downloads"
            inst_dir = root / "installs"
            dl_dir.mkdir(parents=True, exist_ok=True)
            inst_dir.mkdir(parents=True, exist_ok=True)
            seven_zip = root / "defaults/bin/7zz"
            seven_zip.parent.mkdir(parents=True, exist_ok=True)
            seven_zip.write_bytes(b"stub")

            p = object.__new__(main_mod.Plugin)
            p._ok = True
            p._catalog_items = []
            p._downloads = {}
            p._background_tasks = set()
            p._get_dl_dir = lambda: str(dl_dir)
            p._install_base = lambda: str(inst_dir)
            p._download_store = DownloadTaskStore(str(root / "tasks.json"))
            p._start_background = lambda coro: coro.close() if hasattr(coro, "close") else None

            # 1. D03: Large interleaved stdout & stderr finishes without pipe deadlock
            script = (
                "import sys\n"
                "for i in range(600):\n"
                "    sys.stdout.write(f'{min(99, i // 6)}% ' + ('O' * 500) + '\\n')\n"
                "    sys.stderr.write(f'ERR-{i} ' + ('E' * 500) + '\\n')\n"
                "sys.stdout.flush(); sys.stderr.flush()\n"
            )
            seen_pcts: list[float] = []
            res_noisy = await p._run_7zz_command(
                sys.executable,
                [sys.executable, "-c", script],
                on_progress=seen_pcts.append,
                stall_timeout_sec=10.0,
            )
            self.assertTrue(res_noisy["ok"], res_noisy)
            self.assertGreater(len(seen_pcts), 0)
            self.assertLessEqual(len(res_noisy["output"]), 140000)

            # 2. D04 + D05 + D06: CRC corruption stops password loop after 1 attempt, locates file, cleans old staging
            pkg = dl_dir / "Game.part1.rar"
            pkg.write_bytes(b"fake-rar")
            task = {
                "task_id": "t_crc",
                "game_id": "pc_crc",
                "platform": "pc",
                "status": "complete",
                "download_dir": str(dl_dir),
                "file_names": ["Game.part1.rar"],
                "file_path": str(pkg),
                "archive_passwords": ["pw1", "pw2", "pw3"],
            }
            p._downloads["t_crc"] = task
            stale_staging = inst_dir / ".staging" / "t_crc"
            stale_staging.mkdir(parents=True, exist_ok=True)
            (stale_staging / "old_junk.bin").write_bytes(b"JUNK" * 100)

            call_count = 0

            async def _fake_crc(*_a, **_kw):
                nonlocal call_count
                call_count += 1
                return {
                    "ok": False,
                    "returncode": 2,
                    "output": "ERROR: Data Error : Assets/level1.pak",
                    "classification": {
                        "category": "corrupt_data",
                        "message": "压缩包数据损坏（Assets/level1.pak），无需更换密码，请校验安装包或重下该分包",
                        "first_failed_file": "Assets/level1.pak",
                        "retry_passwords": False,
                    },
                }

            with patch.object(main_mod, "__file__", str(root / "main.py")), \
                 patch.object(p, "_run_7zz_command", side_effect=_fake_crc):
                await p._auto_extract_impl("t_crc", task)

            self.assertEqual(call_count, 1)  # Never loops through remaining passwords on CRC Data Error
            self.assertEqual(task["extract_status"], "failed")
            self.assertEqual(task["error_category"], "corrupt_data")
            self.assertEqual(task["first_failed_file"], "Assets/level1.pak")
            self.assertFalse((stale_staging / "old_junk.bin").exists())  # Cleaned prior failed staging (D05)

            # D05 cleanup_staging & D06 replace_package
            (stale_staging / "partial_new.bin").write_bytes(b"NEW" * 50)
            task["staging_dir"] = str(stale_staging)
            clean_res = await p.download_cleanup_staging({"task_id": "t_crc"})
            self.assertEqual(clean_res["status"], "success")
            self.assertGreater(clean_res["data"]["freed_bytes"], 0)
            self.assertFalse(stale_staging.exists())
            self.assertTrue(pkg.exists())

            # D04 missing first volume check
            split_part2 = dl_dir / "MissingHead.z02"
            split_part2.write_bytes(b"z02")
            t_split = {
                "task_id": "t_split",
                "game_id": "pc_split",
                "platform": "pc",
                "status": "complete",
                "download_dir": str(dl_dir),
                "file_names": ["MissingHead.z02"],
            }
            p._downloads["t_split"] = t_split
            await p._auto_extract_impl("t_split", t_split)
            self.assertEqual(t_split["extract_status"], "failed")
            self.assertEqual(t_split["error_category"], "missing_volume")

            # D16 monotonic multi-archive progress
            prog1 = compute_multi_archive_progress([1000, 3000], 0, 50.0, 0.0)
            prog2 = compute_multi_archive_progress([1000, 3000], 1, 5.0, prog1)
            prog3 = compute_multi_archive_progress([1000, 3000], 1, 100.0, prog2)
            self.assertGreaterEqual(prog2, prog1)
            self.assertGreaterEqual(prog3, prog2)
            self.assertLessEqual(prog3, 99.0)

            # D07 extract_cancel terminates active subprocess cleanly while preserving archive
            proc_res = await asyncio.create_subprocess_exec(
                sys.executable, "-c", "import time; time.sleep(10)",
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            )
            p._ensure_task_runtime()
            p._extract_procs["t_crc"] = proc_res
            cancel_ext = await p.download_extract_cancel({"task_id": "t_crc"})
            self.assertEqual(cancel_ext["status"], "success")
            self.assertEqual(cancel_ext["data"]["error_category"], "cancelled")
            self.assertTrue(pkg.exists())

            # D03 stall watchdog kills silent hung 7zz process
            stall_res = await p._run_7zz_command(
                sys.executable,
                [sys.executable, "-c", "import time; time.sleep(5)"],
                stall_timeout_sec=0.12,
            )
            self.assertFalse(stall_res["ok"])
            self.assertEqual(stall_res["classification"]["category"], "stalled")

            # D06 download_verify_archives surfaces corrupt package; download_replace_package resets only target part
            part2 = dl_dir / "Game.part2.rar"
            part2.write_bytes(b"good-part2")
            items_multi = build_file_items(
                [
                    ShareFile(file_id="f1", name="Game.part1.rar", size_bytes=len(pkg.read_bytes()), is_directory=False),
                    ShareFile(file_id="f2", name="Game.part2.rar", size_bytes=len(part2.read_bytes()), is_directory=False),
                ],
                provider_id="tianyi",
                share_id="sh-multi",
                share_url="https://cloud.189.cn/t/multi",
                download_dir=str(dl_dir),
                owner_task_id="t_crc",
            )
            for it, fp in zip(items_multi, (pkg, part2)):
                it["status"] = "complete"
                it["disk_path"] = str(fp)
            task["file_names"] = ["Game.part1.rar", "Game.part2.rar"]
            task["file_items"] = items_multi
            with patch.object(main_mod, "__file__", str(root / "main.py")), \
                 patch.object(p, "_run_7zz_command", side_effect=_fake_crc):
                ver_res = await p.download_verify_archives({"task_id": "t_crc"})
            self.assertEqual(ver_res["status"], "success")
            self.assertFalse(ver_res["data"]["verified"])
            self.assertEqual(ver_res["data"]["category"], "corrupt_data")
            self.assertEqual(ver_res["data"]["first_failed_file"], "Assets/level1.pak")

            p._engine = types.SimpleNamespace(ready=False)
            bad_choice = await p.download_replace_package({"task_id": "t_crc", "file_name": ver_res["data"]["first_failed_file"]})
            self.assertEqual(bad_choice["status"], "error")
            self.assertTrue(pkg.exists() and part2.exists())
            self.assertEqual(ver_res["data"]["failed_archive"], "Game.part1.rar")
            rep_res = await p.download_replace_package({"task_id": "t_crc", "file_name": ver_res["data"]["failed_archive"]})
            self.assertNotIn("extract_task_id", task)
            self.assertEqual(rep_res["status"], "success")
            self.assertEqual(items_multi[0]["status"], "paused")
            self.assertEqual(items_multi[1]["status"], "complete")
            self.assertFalse(pkg.exists())
            self.assertTrue(part2.exists())


if __name__ == "__main__":
    unittest.main()
