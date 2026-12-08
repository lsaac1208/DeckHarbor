"""aria2 下载引擎 — 进程管理 + JSON-RPC 客户端。

基于 aria2-下载引擎方案.md 实现：
  - 内嵌 aria2c 二进制 (defaults/bin/aria2c)
  - JSON-RPC 2.0 over HTTP, 自动分配端口
  - 随机 rpc-secret 保证安全
  - 断点续传 / 分片下载 / 并发控制
"""

from __future__ import annotations

import os
import socket
import logging
import tempfile
import uuid
import asyncio
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

import aiohttp

# ── 常量 ──────────────────────────────────

ARIA2_CONF = {
    "continue": "true",
    "allow-overwrite": "true",
    "auto-file-renaming": "false",
    "max-concurrent-downloads": "5",
    "max-connection-per-server": "8",
    "split": "8",
    "min-split-size": "1M",
    "max-tries": "5",
    "retry-wait": "10",
    "max-file-not-found": "3",
    "log-level": "warn",
    "connect-timeout": "10",
    "timeout": "30",
    "file-allocation": "none",     # Steam Deck SD 卡不预分配
    "disk-cache": "32M",
    "check-integrity": "true",
    "always-resume": "true",
    "summary-interval": "0",       # 不输出摘要日志
}

_LOGGER = logging.getLogger("NewFreedeck")

UA = (
    "Mozilla/5.0 (X11; Linux x86_64; Valve Steam Gamepad) "
    "AppleWebKit/537.36 Chrome/126.0.6478.183 Safari/537.36"
)


# ── 数据模型 ──────────────────────────────

@dataclass
class DownloadState:
    """单个文件的下载状态。"""
    gid: str = ""
    task_id: str = ""
    game_id: str = ""
    game_title: str = ""
    file_name: str = ""
    file_size: int = 0
    status: str = "pending"   # pending | resolving | downloading | complete | failed | paused
    progress: float = 0.0     # 0–100
    speed: int = 0            # bytes/s
    completed: int = 0
    total: int = 0
    error: str = ""


# ── 工具函数 ──────────────────────────────

def _pick_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _binary_path(plugin_dir: str) -> str:
    """查找 aria2c 二进制。"""
    path = os.path.join(plugin_dir, "defaults", "bin", "aria2c")
    if os.path.isfile(path):
        return path
    raise RuntimeError(f"aria2c not found at {path}")


def _prune_session(path: str, active_gids: set[str]) -> None:
    """Keep only session entries owned by DeckHarbor before aria2 can resume them."""
    try:
        with open(path, "rb") as session:
            lines = session.readlines()
    except FileNotFoundError:
        return

    tracked = {gid.encode() for gid in active_gids}
    kept = []
    entry = []
    for line in [*lines, b""]:
        if not line.startswith((b" ", b"\t")):
            if any(option.strip().removeprefix(b"gid=") in tracked
                   for option in entry[1:] if option.strip().startswith(b"gid=")):
                kept.extend(entry)
            entry = []
        entry.append(line)

    fd, temp = tempfile.mkstemp(prefix=".aria2-session-", dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, "wb") as session:
            session.writelines(kept)
        os.replace(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


# ── aria2 JSON-RPC 客户端 ────────────────

class Aria2Rpc:
    """轻量 JSON-RPC 2.0 客户端。"""

    def __init__(self, url: str, secret: str):
        self._url = url
        self._secret = secret
        self._counter = 0
        self._session: aiohttp.ClientSession | None = None

    async def call(self, method: str, params: Optional[List[Any]] = None) -> Any:
        self._counter += 1
        payload = {
            "jsonrpc": "2.0",
            "id": str(self._counter),
            "method": method,
            "params": [f"token:{self._secret}"] + (params or []),
        }
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=12))
        async with self._session.post(self._url, json=payload) as resp:
            data = await resp.json(content_type=None)
        if not isinstance(data, dict):
            raise RuntimeError("aria2 响应格式异常")
        err = data.get("error")
        if err:
            msg = err.get("message", "unknown") if isinstance(err, dict) else str(err)
            raise RuntimeError(f"aria2 RPC error: {msg}")
        return data.get("result")

    async def close(self) -> None:
        if self._session is not None:
            await self._session.close()

    async def reconcile(self, active_gids: set[str]) -> None:
        active = await self.call("aria2.tellActive", [["gid"]])
        tasks = list(active)
        offset = 0
        while True:
            waiting = await self.call("aria2.tellWaiting", [offset, 100, ["gid"]])
            tasks.extend(waiting)
            if len(waiting) < 100:
                break
            offset += len(waiting)
        orphaned = {task["gid"] for task in tasks} - active_gids
        for gid in orphaned:
            await self.remove(gid)
        if orphaned:
            await self.call("aria2.saveSession")

    async def health(self) -> bool:
        try:
            await self.call("aria2.getVersion")
            return True
        except Exception:
            return False

    # ── 便捷方法 ──

    async def add_uri(self, uri: str, dir_: str, out: str,
                      cookie: str = "", split: int = 8) -> str:
        headers = [
            f"User-Agent: {UA}",
            "Referer: https://cloud.189.cn/",
        ]
        if cookie:
            headers.append(f"Cookie: {cookie}")

        options = {
            "dir": dir_,
            "out": out,
            "header": headers,
            "split": str(min(split, int(ARIA2_CONF["split"]))),
            "max-connection-per-server": ARIA2_CONF["max-connection-per-server"],
            "continue": "true",
            "allow-overwrite": "true",
            "auto-file-renaming": "false",
        }
        result = await self.call("aria2.addUri", [[uri], options])
        gid = str(result or "").strip()
        if not gid:
            raise RuntimeError("aria2.addUri 返回空 gid")
        return gid

    async def tell_status(self, gid: str) -> dict:
        keys = ["status", "totalLength", "completedLength", "downloadSpeed",
                "errorMessage", "errorCode", "files"]
        result = await self.call("aria2.tellStatus", [gid, keys])
        return result if isinstance(result, dict) else {}

    async def tell_active(self) -> List[dict]:
        keys = ["gid", "status", "totalLength", "completedLength", "downloadSpeed"]
        result = await self.call("aria2.tellActive", [keys])
        return result if isinstance(result, list) else []

    async def pause(self, gid: str) -> None:
        await self.call("aria2.forcePause", [gid])

    async def resume(self, gid: str) -> None:
        await self.call("aria2.unpause", [gid])

    async def remove(self, gid: str) -> None:
        # Propagate cancellation failures; callers must not discard an active task.
        await self.call("aria2.forceRemove", [gid])


# ── 进程管理器 ────────────────────────────

class DownloadEngine:
    """管理 aria2c 进程生命周期，对外暴露 Aria2Rpc。"""

    def __init__(self, plugin_dir: str, work_dir: str):
        self._plugin_dir = plugin_dir
        self._work_dir = os.path.realpath(work_dir)
        os.makedirs(self._work_dir, exist_ok=True)
        self._proc: asyncio.subprocess.Process | None = None
        self.rpc: Optional[Aria2Rpc] = None

    @property
    def ready(self) -> bool:
        return self.rpc is not None

    async def start(self, active_gids: set[str] | None = None) -> None:
        if self.ready:
            return
        active_gids = set(active_gids or ())
        bin_ = _binary_path(self._plugin_dir)
        try:
            mode = os.stat(bin_).st_mode
            if not (mode & 0o111):
                os.chmod(bin_, mode | 0o755)
        except Exception:
            pass

        port = _pick_port()
        secret = uuid.uuid4().hex
        session_file = os.path.join(self._work_dir, "aria2.session")

        await asyncio.to_thread(_prune_session, session_file, active_gids)

        args = [
            bin_,
            "--enable-rpc=true",
            "--rpc-listen-all=false",
            "--rpc-allow-origin-all=true",
            "--rpc-listen-port", str(port),
            "--rpc-secret", secret,
            "--dir", self._work_dir,
            *(f"--{key}={value}" for key, value in ARIA2_CONF.items()),
            "--daemon=false",
            "--save-session", session_file,
            "--save-session-interval=15",
            "--input-file", session_file if os.path.exists(session_file) else "/dev/null",
            "--log", os.path.join(self._work_dir, "aria2.log"),
        ]
        # CA 证书
        for ca in ("/etc/ssl/certs/ca-certificates.crt",
                   "/etc/pki/tls/certs/ca-bundle.crt",
                   "/etc/ssl/cert.pem"):
            if os.path.isfile(ca):
                args.extend(["--ca-certificate", ca])
                break

        rpc = Aria2Rpc(f"http://127.0.0.1:{port}/jsonrpc", secret)
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *args,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                cwd=self._work_dir,
            )
            for _ in range(30):
                if self._proc.returncode is not None:
                    raise RuntimeError(f"aria2c exited with status {self._proc.returncode}")
                if await rpc.health():
                    await asyncio.wait_for(rpc.reconcile(active_gids), timeout=2)
                    self.rpc = rpc
                    return
                await asyncio.sleep(0.2)
            raise RuntimeError("aria2c RPC 启动超时")
        except BaseException:
            try:
                await rpc.close()
            finally:
                await self.stop()
            raise

    async def stop(self) -> None:
        rpc, self.rpc = self.rpc, None
        proc, self._proc = self._proc, None
        try:
            if rpc is not None:
                await rpc.close()
        finally:
            if proc is not None:
                await self._stop_process(proc)

    @staticmethod
    async def _stop_process(proc: asyncio.subprocess.Process) -> None:
        if proc.returncode is not None:
            return
        try:
            proc.terminate()
        except ProcessLookupError:
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=0.5)
            return
        except asyncio.TimeoutError:
            pass
        finally:
            if proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=0.5)
        except asyncio.TimeoutError:
            _LOGGER.warning("aria2c process exit was not reported after SIGKILL")
