"""NewFreedeck — 云存档引擎

SaveScanner: 识别已安装游戏的存档路径
  - 模拟器: 硬编码路径映射（10 个平台）
  - PC 游戏: Ludusavi 清单（10,000+ 游戏）

CloudSyncEngine: 与天翼云盘同步存档
  - tar.gz 打包/解包
  - 天翼云盘直传（上传/下载/列表）
  - 本地 JSON 同步历史
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import socket
import tarfile
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional
from weakref import WeakValueDictionary

from library_state import atomic_json

import aiohttp
import ssl


# ── 轻量 XML 解析器（替代 xml.etree.ElementTree，避免 Decky Python 环境缺少该模块）──

def _xml_findall(xml_text: str, tag: str) -> list[str]:
    """返回 XML 中所有 <tag>...</tag> 块的纯文本（不嵌套同名标签时可用）。"""
    import re as _re
    # 匹配 <tag> 或 <tag attr="..."> 到 </tag>
    pattern = _re.compile(
        r'<' + _re.escape(tag) + r'[^>]*>(.*?)</' + _re.escape(tag) + r'>',
        _re.DOTALL | _re.IGNORECASE,
    )
    return [m.group(1) for m in pattern.finditer(xml_text)]


def _xml_child_text(xml_block: str, child_tag: str) -> str:
    """返回 xml_block 中 <child_tag>...</child_tag> 内的文本。"""
    import re as _re
    m = _re.search(
        r'<' + _re.escape(child_tag) + r'[^>]*>(.*?)</' + _re.escape(child_tag) + r'>',
        xml_block,
        _re.DOTALL | _re.IGNORECASE,
    )
    return (m.group(1) or "").strip() if m else ""


def _xml_text(xml_text: str, tag: str) -> str:
    """返回 XML 中第一个 <tag>...</tag> 内的文本。"""
    return _xml_child_text(xml_text, tag)


def _unescape_url(url: str) -> str:
    """解码 URL 中的 HTML 实体（天翼云返回 &amp; → &），否则下载请求失败。"""
    import html
    return html.unescape(url)


def _ssl_context() -> ssl.SSLContext:
    """Steam Deck 兼容的 SSL 上下文（跳过证书验证，避免 CA 缺失导致 SSL 错误）。"""
    try:
        from cloud._utils import steamos_ssl_context
        return steamos_ssl_context()
    except Exception:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx

# ── 模拟器存档路径映射 ──────────────────

_EMU_SAVE_TEMPLATES: Dict[str, list[str]] = {
    "switch": [
        "~/.local/share/eden/nand/user/save",
        "~/.local/share/eden/saves",
    ],
    "ps1": [
        "~/.local/share/duckstation/memcards",
    ],
    "ps2": [
        "~/.config/PCSX2/memcards",
        "~/.local/share/PCSX2/memcards",
    ],
    "ps3": [
        "~/.config/rpcs3/dev_hdd0/home",
        "~/.local/share/rpcs3/dev_hdd0/home",
    ],
    "psp": [
        "~/.config/ppsspp/PSP/SAVEDATA",
        "~/.local/share/ppsspp/PSP/SAVEDATA",
    ],
    "3ds": [
        "~/.local/share/lime3ds-emu",
        "~/.config/lime3ds-emu",
    ],
    "gba": [
        "~/.config/mgba/saves",
        "~/.local/share/mgba/saves",
    ],
    "nds": [
        "~/.config/melonDS/saves",
        "~/.local/share/melonDS/saves",
    ],
    "fc": [
        "~/.local/share/nestopia/saves",
        "~/.config/nestopia/saves",
    ],
    "md": [
        "~/.local/share/blastem/saves",
        "~/.config/blastem/saves",
    ],
}

EMULATOR_SAVE_PATHS: Dict[str, list[str]] = {
    plat: [os.path.expanduser(p) for p in paths]
    for plat, paths in _EMU_SAVE_TEMPLATES.items()
}


def _get_emu_save_paths(
    platform: str,
    emulator_install_base: str | None = None,
    *,
    install_base: str | None = None,
) -> list[str]:
    """获取模拟器的所有存档路径（标准路径 + 便携模式路径）。

    便携模式路径根据实际的模拟器安装目录动态计算。
    """
    effective_install_base = emulator_install_base if emulator_install_base is not None else install_base
    home = os.environ.get("HOME") or os.environ.get("DECKY_USER_HOME") or os.path.expanduser("~")
    paths = [
        p.replace("~", home, 1) if p.startswith("~/") else os.path.expanduser(p)
        for p in _EMU_SAVE_TEMPLATES.get(platform, [])
    ]

    # 便携模式路径：{install_base}/Emulators/{platform}/{save_subdirs}
    if effective_install_base:
        base = os.path.join(os.path.expanduser(effective_install_base), "Emulators", platform)
        portable_subdirs = {
            "ps1": ["memcards"],
            "ps2": ["memcards"],
            "ps3": ["dev_hdd0/home"],
            "psp": ["PSP/SAVEDATA"],
            "switch": ["nand/user/save", "saves"],
        }
        for sub in portable_subdirs.get(platform, []):
            p = os.path.join(base, sub)
            if os.path.isdir(p) and p not in paths:
                paths.append(p)

    return paths


def _device_label() -> str:
    env_name = (os.environ.get("DECKHARBOR_DEVICE_NAME") or "").strip()
    if env_name:
        return env_name
    try:
        host = socket.gethostname().strip()
        if host:
            return host
    except Exception:
        pass
    return "steamdeck"


class CloudOfflineError(ConnectionError):
    """云端网络连接不可用。"""


class CloudTimeoutError(TimeoutError):
    """云端网络请求超时。"""


class CloudAuthError(PermissionError):
    """云盘凭证无效或登录已过期。"""


class CloudManifestCorruptError(ValueError):
    """云端存档清单格式损坏或不可解析。"""


def classify_cloud_error(exc: Exception) -> tuple[str, str]:
    """将异常映射为稳定的同步错误状态与可读消息。"""
    if isinstance(exc, CloudManifestCorruptError):
        return "corrupt_manifest", str(exc) or "云端存档清单已损坏"
    if isinstance(exc, (CloudTimeoutError, asyncio.TimeoutError, TimeoutError, aiohttp.ServerTimeoutError)):
        return "timeout", f"云端请求超时: {exc}" if str(exc) else "云端请求超时"
    if isinstance(exc, CloudAuthError):
        return "auth_error", str(exc) or "云盘登录凭证已过期，请重新登录"
    if isinstance(exc, aiohttp.ClientResponseError):
        if exc.status in (401, 403):
            return "auth_error", f"云盘凭证无效 (HTTP {exc.status})"
        if exc.status in (408, 504):
            return "timeout", f"云端请求超时 (HTTP {exc.status})"
        return "offline", f"云端服务不可达 (HTTP {exc.status})"
    if isinstance(exc, (CloudOfflineError, aiohttp.ClientError, ConnectionError, OSError)):
        return "offline", f"网络连接失败: {exc}" if str(exc) else "网络连接失败"

    msg = str(exc or "").strip()
    low = msg.lower()
    if "timeout" in low or "timed out" in low or "超时" in msg:
        return "timeout", msg or "云端请求超时"
    if any(tok in low for tok in ("cookie", "credential", "unauth", "401", "403", "invalidsessionkey")) or any(
        tok in msg for tok in ("未登录", "凭证", "重新扫码", "过期")
    ):
        return "auth_error", msg or "云盘登录凭证已过期"
    if any(tok in low for tok in ("offline", "network", "dns", "connection", "unreachable", "name or service")):
        return "offline", msg or "网络连接失败"
    return "error", msg or type(exc).__name__


def _state_dir() -> str:
    home = os.path.expanduser("~")
    d = os.path.join(home, ".local", "share", "NewFreedeck")
    os.makedirs(d, exist_ok=True)
    return d


def _history_path() -> str:
    return os.path.join(_state_dir(), "cloud_save_history.json")


# ═══════════════════════════════════════════════
# SaveScanner
# ═══════════════════════════════════════════════

class SaveScanner:
    """发现已安装游戏的存档路径。"""

    # 清单内置于插件 defaults/ 目录（JSON 预编译版，秒加载）
    BUNDLED_JSON = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "defaults", "ludusavi_manifest.json",
    )
    BUNDLED_YAML = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "defaults", "ludusavi_manifest.yaml",
    )

    def __init__(self):
        self._manifest: dict | None = None

    # ── 清单管理 ──────────────────────────

    async def load_manifest(self) -> dict:
        """加载 Ludusavi 清单（预编译 JSON 秒加载）。"""
        if self._manifest is not None:
            return self._manifest

        # 1. 优先读 bundled JSON（< 0.5s）
        if os.path.exists(self.BUNDLED_JSON):
            self._manifest = await asyncio.get_event_loop().run_in_executor(
                None, lambda: _load_json_cache(self.BUNDLED_JSON)
            )
            if self._manifest:
                return self._manifest

        # 2. 回退 bundled YAML（首次 70s，自动存 JSON 缓存）
        if os.path.exists(self.BUNDLED_YAML):
            json_cache = os.path.join(_state_dir(), "ludusavi_manifest.json")
            self._manifest = await asyncio.get_event_loop().run_in_executor(
                None, lambda: _parse_and_cache(self.BUNDLED_YAML, json_cache)
            )
            if self._manifest:
                return self._manifest

        # 3. 最后尝试旧缓存
        old_json = os.path.join(_state_dir(), "ludusavi_manifest.json")
        if os.path.exists(old_json):
            self._manifest = await asyncio.get_event_loop().run_in_executor(
                None, lambda: _load_json_cache(old_json)
            )
            if self._manifest:
                return self._manifest

        self._manifest = {}
        return self._manifest

    # ── 模拟器存档扫描 ──────────────────

    def scan_emulator_saves(self, platform: str, install_base: str | None = None) -> list[str]:
        """扫描指定平台模拟器的存档目录。

        返回实际存在的目录路径列表。
        """
        paths = _get_emu_save_paths(platform, install_base)
        existing: list[str] = []
        for p in paths:
            if os.path.isdir(p):
                existing.append(p)
        return existing

    def scan_all_emulators(self, install_base: str | None = None) -> dict[str, list[str]]:
        """扫描所有模拟器平台的存档。

        返回 {platform: [path, ...]}。
        """
        result: dict[str, list[str]] = {}
        for platform in EMULATOR_SAVE_PATHS:
            saves = self.scan_emulator_saves(platform, install_base)
            if saves:
                result[platform] = saves
        return result

    # ── PC 游戏存档扫描 ─────────────────

    async def scan_pc_game_saves(
        self, game_title: str, steam_appid: int = 0, install_dir: str = ""
    ) -> list[str]:
        """在 Ludusavi 清单中查找 PC 游戏的存档路径。

        匹配优先级: Steam AppID > installDir 名称 > 游戏标题模糊匹配。
        """
        manifest = await self.load_manifest()
        if not manifest:
            return []

        def scan():
            entry = _find_game_in_manifest(game_title, steam_appid, install_dir, manifest)
            return _resolve_save_paths(entry, steam_appid, install_dir) if entry else []

        return await asyncio.to_thread(scan)

    # ── 全量扫描 ──────────────────────────

    def scan_all(
        self,
        shortcuts: list[dict] | None = None,
        emulator_install_dirs: dict[str, str] | None = None,
    ) -> dict[str, list[str]]:
        """同步扫描部分存档（模拟器路径，不依赖网络清单）。

        返回 {game_key: [path, ...]}。
        game_key 格式: "emu:<platform>" 或 "pc:<appid>"
        """
        result: dict[str, list[str]] = {}

        # 模拟器
        for platform, paths in self.scan_all_emulators().items():
            key = f"emu:{platform}"
            result[key] = paths

        # PC 游戏（从 shortcuts.vdf 读取）
        if shortcuts:
            for sc in shortcuts:
                appid = int(sc.get("appid", 0) or 0)
                if not appid:
                    continue
                # 先扫描常见路径
                name = str(sc.get("AppName", ""))
                exe = str(sc.get("Exe", ""))
                install_dir = os.path.dirname(exe) if exe else ""
                key = f"pc:{appid}"
                pc_paths = _scan_common_pc_save_paths(name, install_dir, appid)
                if pc_paths:
                    result[key] = pc_paths

        return result


# ═══════════════════════════════════════════════
# LocalIndex — 本地同步索引
# ═══════════════════════════════════════════════

class LocalIndex:
    """管理本地存档索引 cloud_save_index.json。

    索引文件: ~/.local/share/NewFreedeck/cloud_save_index.json
    """

    def __init__(self):
        self._path = os.path.join(_state_dir(), "cloud_save_index.json")
        self._data: dict = self._load()

    def _load(self) -> dict:
        if os.path.exists(self._path):
            try:
                with open(self._path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    return data if isinstance(data, dict) else {}
            except Exception:
                pass
        return {}

    def _save(self):
        try:
            atomic_json(Path(self._path), self._data)
        except Exception:
            pass

    def get_file(self, game_id: str, rel_path: str) -> dict | None:
        """获取某个文件在索引中的记录。"""
        game = self._data.get(game_id, {})
        return game.get("files", {}).get(rel_path)

    def update(self, game_id: str, files_md5: dict[str, str], *, clear_pending: bool = True):
        """更新索引中的文件 MD5 和同步时间。"""
        self._data = self._load()
        if game_id not in self._data:
            self._data[game_id] = {"files": {}, "last_sync_at": ""}

        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        self._data[game_id]["last_sync_at"] = now
        self._data[game_id]["device"] = _device_label()
        self._data[game_id].pop("last_error", None)
        self._data[game_id].pop("last_error_at", None)
        self._data[game_id].pop("last_error_status", None)

        for rel, md5 in files_md5.items():
            self._data[game_id]["files"][rel] = {
                "md5": md5,
                "size": 0,  # 不存储 size（可选）
                "mtime": now,
            }

        if clear_pending:
            self._data[game_id].pop("pending_upload", None)
            self._data[game_id].pop("pending_since", None)
            self._data[game_id].pop("pending_reason", None)
            self._data[game_id].pop("retry_count", None)
        self._save()

    def touch(self, game_id: str, files: list[str]):
        """标记文件已检查但无变更（仅更新时间）。"""
        self._data = self._load()
        if game_id not in self._data:
            self._data[game_id] = {"files": {}, "last_sync_at": ""}
        self._data[game_id]["last_sync_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        self._data[game_id].pop("last_error", None)
        self._data[game_id].pop("last_error_status", None)
        self._save()

    def mark_pending(
        self,
        game_id: str,
        *,
        reason: str = "",
        last_error: str = "",
        device: str = "",
    ):
        """标记游戏有待上传的存档（持久化以便重连后重新比较再同步）。"""
        self._data = self._load()
        if game_id not in self._data:
            self._data[game_id] = {"files": {}, "last_sync_at": ""}
        entry = self._data[game_id]
        entry["pending_upload"] = True
        if not entry.get("pending_since"):
            entry["pending_since"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        if reason:
            entry["pending_reason"] = reason
        if last_error:
            entry["last_error"] = last_error
            entry["last_error_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        entry["device"] = device or _device_label()
        entry["retry_count"] = int(entry.get("retry_count", 0) or 0) + 1
        self._save()

    def record_error(self, game_id: str, error: str, *, status: str = "error"):
        """记录最近一次同步失败但不清除既有基准或待传队列。"""
        self._data = self._load()
        if game_id not in self._data:
            self._data[game_id] = {"files": {}, "last_sync_at": ""}
        self._data[game_id]["last_error"] = str(error or "")
        self._data[game_id]["last_error_at"] = time.strftime("%Y-%m-%dT%H:%M:%S")
        self._data[game_id]["last_error_status"] = status
        self._save()

    def clear_pending(self, game_id: str):
        """清除待上传标记。"""
        self._data = self._load()
        if game_id in self._data:
            self._data[game_id].pop("pending_upload", None)
            self._data[game_id].pop("pending_since", None)
            self._data[game_id].pop("pending_reason", None)
            self._data[game_id].pop("retry_count", None)
            self._save()

    def is_pending(self, game_id: str) -> bool:
        """检查是否有待上传的存档。"""
        self._data = self._load()
        return bool(self._data.get(game_id, {}).get("pending_upload"))

    def get_all_pending_uploads(self) -> dict[str, dict]:
        """返回所有待重传游戏状态（包含重连队列详情）。"""
        self._data = self._load()
        out = {}
        for gid, g in self._data.items():
            if isinstance(g, dict) and g.get("pending_upload"):
                out[gid] = {
                    "game_id": gid,
                    "pending_since": g.get("pending_since", ""),
                    "pending_reason": g.get("pending_reason", ""),
                    "last_error": g.get("last_error", ""),
                    "last_sync_at": g.get("last_sync_at", ""),
                    "device": g.get("device", ""),
                    "retry_count": int(g.get("retry_count", 0) or 0),
                }
        return out

    def get_game_state(self, game_id: str) -> dict:
        """获取游戏的整体同步状态。"""
        self._data = self._load()
        return self._data.get(game_id, {})

    # ── 挂起确认（覆盖前弹窗）──────────────

    def mark_confirm(
        self,
        game_id: str,
        confirm_type: str,
        cloud_files: list | None = None,
        local_files: list | None = None,
        *,
        local_timestamp: str = "",
        cloud_timestamp: str = "",
        cloud_device: str = "",
        local_summary: str = "",
        cloud_summary: str = "",
        reason: str = "",
    ):
        """标记待确认的同步任务（覆盖前弹窗）。"""
        self._data = self._load()
        if game_id not in self._data:
            self._data[game_id] = {"files": {}, "last_sync_at": ""}
        self._data[game_id]["pending_confirm"] = {
            "type": confirm_type,
            "cloud_files": cloud_files or [],
            "local_files": local_files or [],
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "local_timestamp": local_timestamp,
            "cloud_timestamp": cloud_timestamp,
            "cloud_device": cloud_device,
            "local_device": _device_label(),
            "local_summary": local_summary,
            "cloud_summary": cloud_summary,
            "reason": reason,
        }
        self._save()

    def get_confirm(self, game_id: str) -> dict | None:
        self._data = self._load()
        return self._data.get(game_id, {}).get("pending_confirm")

    def get_all_confirms(self) -> dict:
        self._data = self._load()
        out = {}
        for gid, g in self._data.items():
            pc = g.get("pending_confirm")
            if pc:
                out[gid] = pc
        return out

    def clear_confirm(self, game_id: str):
        self._data = self._load()
        if game_id in self._data:
            self._data[game_id].pop("pending_confirm", None)
            self._save()


# ═══════════════════════════════════════════════
# 工具函数
# ═══════════════════════════════════════════════

def _md5_file(path: str) -> str:
    """计算文件的 MD5 哈希（16 进制字符串）。"""
    import hashlib
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# 运行时文件与非存档大文件拦截（避免 logs/cache/镜像/程序本体污染云存档）
MAX_SAVE_FILE_BYTES = 64 * 1024 * 1024
_RUNTIME_PATTERNS = (
    "/logs/", "/shader_cache/", "/shadercache/", "/shaders/", "/shader/",
    "/dxvk/", ".dxvk.", "/steam_settings/",
    "/cache/", "/crashdumps/", "/crashes/", "/debug/", "/temp/",
    "playtime.txt", "configs.user.ini", ".log", ".dmp", ".tmp",
    "autoexec.lcs", ".deckharbor.tmp",
)
_NON_SAVE_EXTENSIONS = frozenset({
    ".exe", ".dll", ".so", ".dylib", ".msi", ".appimage", ".bat", ".sh", ".cmd",
    ".iso", ".xci", ".nsp", ".nsz", ".xcz", ".cia", ".3ds", ".cci", ".app", ".tmd", ".tik",
    ".gba", ".gbc", ".gb", ".nes", ".sfc", ".smc", ".nds", ".z64", ".n64", ".v64", ".rom",
    ".chd", ".rvz", ".gcz", ".cso", ".pbp", ".cue", ".nro", ".nso",
    ".zip", ".7z", ".rar", ".tar", ".gz", ".xz", ".bz2",
    ".pak", ".pck", ".vpk", ".assets", ".mp4", ".mkv", ".avi", ".mov", ".webm",
    ".wav", ".ogg", ".mp3", ".flac",
})
_ROM_STEM_SAVE_PLATFORMS = frozenset({"gba", "nds", "fc", "md", "ps1"})


def _rom_matches_relative(rom_path: str, relative: str) -> bool:
    """按 ROM 身份精确匹配存档相对路径，避免共享模拟器目录串档。"""
    if not rom_path or not relative:
        return False
    rom_stem = Path(rom_path).stem.strip().lower()
    if not rom_stem:
        return False
    rel_path = Path(relative)
    if any(part.lower() == rom_stem for part in rel_path.parts[:-1]):
        return True
    # A title prefix is not proof of ownership. Only remove the save extension.
    return rel_path.stem.casefold() == rom_stem.casefold()


def classify_save_candidate(
    rel: str,
    size_bytes: int | None = None,
    *,
    rom_path: str = "",
    max_file_bytes: int = MAX_SAVE_FILE_BYTES,
) -> tuple[bool, str]:
    """判定候选文件是否属于当前游戏有效存档范围及排除原因。"""
    norm = "/" + str(rel or "").lstrip("/").replace("\\", "/").lower()
    if any(p in norm for p in _RUNTIME_PATTERNS):
        return False, "runtime_or_cache"
    ext = Path(norm).suffix.lower()
    if ext in _NON_SAVE_EXTENSIONS:
        return False, f"non_save_ext:{ext}"
    if size_bytes is not None and max_file_bytes > 0 and size_bytes > max_file_bytes:
        return False, "oversized_non_save"
    if rom_path and not _rom_matches_relative(rom_path, norm.lstrip("/")):
        return False, "foreign_rom"
    return True, "ok"


def _is_save_file(rel: str) -> bool:
    """判断是否为存档文件（排除运行时文件与明显非存档扩展名）。"""
    ok, _ = classify_save_candidate(rel)
    return ok


def _md5_of(v) -> str:
    """从 manifest value 提取 md5 字符串（兼容字符串或 {"md5":...} dict）。"""
    if isinstance(v, str):
        return v
    if isinstance(v, dict):
        return str(v.get("md5", ""))
    return ""


_SAVE_LOCKS: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
_MANIFEST_VERSION = re.compile(r"manifest-[0-9]{20}-[a-f0-9]{12}\.json")
_APPDATA_SUBDIRS = frozenset({"local", "locallow", "roaming"})
_INSTALL_SAVE_DIR_NAMES = frozenset({"saves", "save", "savedata"})


class AmbiguousSaveRootError(ValueError):
    def __init__(self, relative: str, candidates: list[dict]):
        self.relative = relative
        self.candidates = candidates
        super().__init__(f"Ambiguous legacy save root for {relative!r}")


def classify_save_root(root_path: str, install_dir: str = "") -> str:
    """Return a stable root identifier shared across upload, auto restore, and manual restore."""
    norm = os.path.normpath(str(root_path or "")).rstrip("/")
    low = norm.lower().replace("\\", "/")
    if install_dir:
        inst_norm = os.path.normpath(str(install_dir)).rstrip("/")
        if norm == inst_norm:
            return "install_root"
        if norm.startswith(inst_norm + "/"):
            rel = norm[len(inst_norm) + 1:].lower().replace("/", "_")
            clean_rel = re.sub(r"[^a-z0-9_:-]+", "_", rel).strip("_")
            return f"install_{clean_rel or 'sub'}"
    if low.endswith("/appdata/locallow"):
        return "appdata_locallow"
    if low.endswith("/appdata/roaming"):
        return "appdata_roaming"
    if low.endswith("/appdata/local"):
        return "appdata_local"
    if low.endswith("/appdata"):
        return "appdata"
    if low.endswith("/saved games") or low.endswith("/savegames"):
        return "saved_games"
    if low.endswith("/documents"):
        return "documents"
    base = Path(norm).name.lower()
    if base in _INSTALL_SAVE_DIR_NAMES and len(Path(norm).parts) >= 2:
        clean_base = re.sub(r"[^a-z0-9_:-]+", "_", base)
        return f"install_{clean_base}"
    clean_base = re.sub(r"[^a-z0-9_-]+", "_", base or "root").strip("_") or "root"
    digest = hashlib.sha1(norm.encode("utf-8")).hexdigest()[:6]
    return f"dir_{clean_base}_{digest}"


def _is_structured_pc_root(root_path: str) -> bool:
    low = os.path.normpath(str(root_path or "")).lower().replace("\\", "/")
    if "/compatdata/" in low:
        return True
    key = classify_save_root(root_path)
    return key in {"documents", "saved_games", "appdata", "appdata_local", "appdata_locallow", "appdata_roaming"}


def _assign_root_keys(local_paths: list[str], *, install_dir: str = "") -> list[tuple[str, str]]:
    counts: dict[str, int] = {}
    assigned: list[tuple[str, str]] = []
    for root in local_paths:
        base_key = classify_save_root(root, install_dir=install_dir)
        idx = counts.get(base_key, 0) + 1
        counts[base_key] = idx
        key = base_key if idx == 1 else f"{base_key}_{idx}"
        assigned.append((key, root))
    return assigned


def _uses_root_keys(local_paths: list[str]) -> bool:
    if len(local_paths) > 1:
        return True
    return len(local_paths) == 1 and _is_structured_pc_root(local_paths[0])


def _checked_save_relative(relative: str) -> str:
    if not relative or os.path.isabs(relative) or "\\" in relative or "\x00" in relative:
        raise ValueError(f"Invalid save path: {relative!r}")
    if len(relative) >= 2 and relative[1] == ":":
        raise ValueError(f"Invalid save path: {relative!r}")
    parts = relative.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise ValueError(f"Invalid save path: {relative!r}")
    return relative


def _contained_save_path(root: str, relative: str) -> str:
    relative = _checked_save_relative(relative)
    root = os.path.realpath(root)
    target = os.path.realpath(os.path.join(root, relative))
    if target == root or os.path.commonpath((root, target)) != root:
        raise ValueError(f"Save path escapes its root: {relative!r}")
    return target


def _game_save_target(
    local_paths: list[str],
    relative: str,
    *,
    install_dir: str = "",
    root_choices: dict[str, str] | None = None,
) -> tuple[str, str]:
    clean_rel = _checked_save_relative(relative)
    assigned = _assign_root_keys(local_paths, install_dir=install_dir)

    # New root-qualified key: "@<root_id>/<inner_relative>"
    if clean_rel.startswith("@"):
        head, _, remainder = clean_rel.partition("/")
        root_id = head[1:]
        if not root_id or not remainder:
            raise ValueError(f"Invalid root-qualified save path: {relative!r}")
        for key, root in assigned:
            if key == root_id:
                return root, remainder
        if root_id.startswith("install_") and install_dir:
            sub = root_id.split("_", 1)[1]
            sub_dir = os.path.join(install_dir, "SaveData" if sub == "savedata" else sub)
            return sub_dir, remainder
        # Backward map e.g. @appdata_local/slot.sav into @appdata/Local/slot.sav if needed
        if root_id.startswith("appdata_"):
            sub = root_id.split("_", 1)[1].capitalize()
            if sub.lower() == "locallow":
                sub = "LocalLow"
            for key, root in assigned:
                if key == "appdata":
                    return root, f"{sub}/{remainder}"
        raise ValueError(f"Save root {root_id!r} not available in target paths")

    if root_choices and clean_rel in root_choices:
        chosen = str(root_choices[clean_rel] or "").strip()
        for key, root in assigned:
            if chosen in (key, root):
                return root, clean_rel

    first, _, remainder = clean_rel.partition("/")
    first_lower = first.lower()
    for root in local_paths:
        name = os.path.basename(root.rstrip("/"))
        if first_lower in _APPDATA_SUBDIRS and name.lower() == "appdata":
            return root, clean_rel
        if remainder and first == name:
            return root, remainder

    if len(local_paths) == 1:
        return local_paths[0], clean_rel

    candidates = [{"root_key": key, "path": root} for key, root in assigned]
    raise AmbiguousSaveRootError(clean_rel, candidates)


def _scan_save_files_with_report(
    local_paths: list[str],
    *,
    saves_only: bool = True,
    install_dir: str = "",
    rom_path: str = "",
    max_file_bytes: int = MAX_SAVE_FILE_BYTES,
) -> dict[str, Any]:
    files: dict[str, tuple[str, str]] = {}
    skipped: list[dict[str, Any]] = []
    total_bytes = 0
    newest_mtime = 0.0
    qualify = _uses_root_keys(local_paths)
    assigned = _assign_root_keys(local_paths, install_dir=install_dir)
    for root_key, root in assigned:
        if not os.path.isdir(root):
            continue
        for directory, _, names in os.walk(root):
            for name in sorted(names):
                path = os.path.join(directory, name)
                relative = os.path.relpath(path, root).replace("\\", "/")
                if name.endswith(".deckharbor.tmp"):
                    continue
                try:
                    real_path = _contained_save_path(root, relative)
                    if not os.path.isfile(real_path):
                        continue
                    st = os.stat(real_path)
                except (OSError, ValueError):
                    continue
                if saves_only:
                    ok, reason = classify_save_candidate(
                        "/" + relative,
                        st.st_size,
                        rom_path=rom_path,
                        max_file_bytes=max_file_bytes,
                    )
                    if not ok:
                        skipped.append({
                            "name": relative,
                            "path": real_path,
                            "size_bytes": st.st_size,
                            "reason": reason,
                        })
                        continue
                elif rom_path and not _rom_matches_relative(rom_path, relative):
                    skipped.append({
                        "name": relative,
                        "path": real_path,
                        "size_bytes": st.st_size,
                        "reason": "foreign_rom",
                    })
                    continue

                key = f"@{root_key}/{relative}" if qualify else relative
                if key in files:
                    continue
                try:
                    files[key] = (real_path, _md5_file(real_path))
                    total_bytes += int(st.st_size)
                    if st.st_mtime > newest_mtime:
                        newest_mtime = float(st.st_mtime)
                except OSError:
                    continue
    newest_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(newest_mtime)) if newest_mtime > 0 else ""
    return {
        "files": files,
        "skipped": skipped,
        "total_bytes": total_bytes,
        "file_count": len(files),
        "newest_mtime": newest_mtime,
        "newest_timestamp": newest_iso,
    }


def _scan_save_files(
    local_paths: list[str],
    *,
    saves_only: bool = False,
    install_dir: str = "",
    rom_path: str = "",
    max_file_bytes: int = MAX_SAVE_FILE_BYTES,
) -> dict[str, tuple[str, str]]:
    report = _scan_save_files_with_report(
        local_paths,
        saves_only=saves_only,
        install_dir=install_dir,
        rom_path=rom_path,
        max_file_bytes=max_file_bytes,
    )
    return report["files"]


def _restore_archive(path: str, root: str) -> None:
    with tarfile.open(path, "r:gz") as archive:
        members = archive.getmembers()
        for member in members:
            _contained_save_path(root, member.name)
            if not member.isdir() and not member.isfile():
                raise ValueError(f"Unsupported save archive entry: {member.name!r}")
        for member in members:
            target = _contained_save_path(root, member.name)
            if member.isdir():
                os.makedirs(target, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            temporary = target + ".deckharbor.tmp"
            output = open(temporary, "xb")
            try:
                with output, archive.extractfile(member) as source:
                    shutil.copyfileobj(source, output)
                if _contained_save_path(root, member.name) != target:
                    raise ValueError(f"Save path changed during restore: {member.name!r}")
                os.replace(temporary, target)
            finally:
                Path(temporary).unlink(missing_ok=True)


# ═══════════════════════════════════════════════
# CloudSyncEngine
# ═══════════════════════════════════════════════

class CloudSyncEngine:
    """与天翼云盘同步存档。

    依赖:
      - SessionManager（获取有效凭证）
      - TianyiCloudProvider（天翼云盘 API）
    """

    REMOTE_DIR = "NewFreedeck/cloud_saves"

    def __init__(self, session_mgr, tianyi_provider, plugin_logger=None):
        self._session_mgr = session_mgr
        self._tianyi = tianyi_provider
        self._log = plugin_logger
        self._last_manifest_meta: dict[str, dict] = {}

    def _info(self, msg: str, *args):
        if self._log:
            try:
                self._log.info(msg, *args)
            except Exception:
                pass

    # ── 天翼云盘网盘操作 ─────────────────

    async def _get_credential(self):
        """获取有效凭证。"""
        from cloud import CloudProviderId
        return await self._session_mgr.ensure_valid(self._tianyi)

    async def _ensure_remote_dir(self) -> str:
        """确保云盘上存档目录存在，返回最内层目录的 file_id。"""
        cred = await self._get_credential()
        parent_id = "-11"  # 天翼云盘根目录

        for segment in ["NewFreedeck", "cloud_saves"]:
            dirs = await self._tianyi_list_dir(cred, parent_id)
            found = next((d for d in dirs if d.get("name") == segment), None)
            if found:
                parent_id = found["file_id"]
            else:
                created = await self._tianyi_create_dir(cred, segment, parent_id)
                parent_id = created["file_id"]

        return parent_id

    async def upload(self, local_paths: list[str], label: str = "backup") -> dict:
        """打包并上传存档到天翼云盘。

        参数:
          local_paths: 本地存档目录/文件路径列表
          label: 标签（如 "saves", "states"）

        返回: {"uploaded": [...], "count": N}
        """
        if not local_paths:
            return {"uploaded": [], "count": 0, "message": "无存档路径"}

        cred = await self._get_credential()
        parent_id = await self._ensure_remote_dir()

        timestamp = time.strftime("%Y%m%d_%H%M%S")
        results: list[dict] = []

        for local_path in local_paths:
            if not os.path.exists(local_path):
                self._info("cloud_save upload: skip missing path %s", local_path)
                continue

            # 打包为 tar.gz
            archive_name = f"{label}_{timestamp}_{uuid.uuid4().hex[:6]}.tar.gz"
            with tempfile.TemporaryDirectory() as directory:
                tmp_path = os.path.join(directory, "backup.tar.gz")

                def pack():
                    with tarfile.open(tmp_path, "w:gz") as tar:
                        tar.add(local_path, arcname=os.path.basename(local_path.rstrip("/")))
                    return os.path.getsize(tmp_path)

                archive_size = await asyncio.to_thread(pack)
                self._info(
                    "cloud_save upload: %s -> %s (%d bytes)",
                    local_path, archive_name, archive_size,
                )

                # 上传到天翼云盘
                uploaded = await self._tianyi_upload_file(
                    cred, tmp_path, archive_name, parent_id
                )

                results.append({
                    "file_name": archive_name,
                    "local_path": local_path,
                    "remote_file_id": uploaded.get("file_id", ""),
                    "size": archive_size,
                })

        # 写历史
        for r in results:
            _append_history({
                "id": uuid.uuid4().hex[:12],
                "file_name": r["file_name"],
                "direction": "upload",
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "size": r["size"],
            })

        return {"uploaded": results, "count": len(results)}

    async def download(self, local_paths: list[str] | None = None) -> dict:
        """从天翼云盘下载存档并恢复到指定目录。

        参数:
          local_paths: 恢复目标目录列表（若为 None 则只列出云端文件）

        返回: {"downloaded": [...], "count": N}
        """
        cred = await self._get_credential()
        parent_id = await self._ensure_remote_dir()

        # 列出云端存档文件（按时间倒序）
        remote_files = await self._tianyi_list_dir(cred, parent_id)
        if not remote_files:
            return {"downloaded": [], "count": 0, "message": "云端无存档"}

        # 最新的 tar.gz 排在前面
        archives = sorted(
            [f for f in remote_files if f.get("name", "").endswith(".tar.gz")],
            key=lambda f: f.get("created_at", ""),
            reverse=True,
        )

        if not archives:
            return {"downloaded": [], "count": 0, "message": "云端无 tar.gz 存档"}

        if local_paths is None:
            # 仅列出云端文件信息
            return {
                "downloaded": [],
                "count": 0,
                "remote_files": [
                    {"file_name": f["name"], "size": f.get("size_bytes", 0)}
                    for f in archives
                ],
                "message": f"云端共 {len(archives)} 个存档文件",
            }

        # 下载最新存档
        results: list[dict] = []
        # 取最新一个存档文件
        latest = archives[0]
        with tempfile.TemporaryDirectory() as directory:
            tmp_path = os.path.join(directory, "restore.tar.gz")
            self._info("cloud_save download: fetching %s", latest["name"])
            dl_url = await self._tianyi_get_download_url(cred, latest["file_id"], parent_id)
            await _download_file(dl_url, tmp_path)
            expected = latest.get("md5", "").lower()
            if expected and await asyncio.to_thread(_md5_file, tmp_path) != expected:
                raise ValueError("云存档校验失败")
            size = os.path.getsize(tmp_path)
            for local_path in local_paths:
                await asyncio.to_thread(_restore_archive, tmp_path, local_path)
                self._info("cloud_save download: extracted to %s", local_path)
                results.append({
                    "file_name": latest["name"],
                    "extracted_to": local_path,
                    "size": size,
                })

        # 写历史
        for r in results:
            _append_history({
                "id": uuid.uuid4().hex[:12],
                "file_name": r["file_name"],
                "direction": "download",
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "size": r.get("size", 0),
            })

        return {"downloaded": results, "count": len(results)}

    async def list_remote(self) -> list[dict]:
        """列出云端所有存档文件。"""
        try:
            cred = await self._get_credential()
            parent_id = await self._ensure_remote_dir()
            files = await self._tianyi_list_dir(cred, parent_id)
            return [
                {
                    "file_name": f.get("name", ""),
                    "file_id": f.get("file_id", ""),
                    "size": f.get("size_bytes", 0),
                    "created_at": f.get("created_at", ""),
                }
                for f in files
            ]
        except Exception as e:
            self._info("cloud_save list_remote failed: %s", e)
            return []

    # ── 单游戏粒度同步 ──────────────────

    REMOTE_ROOT = "FreedeckCloudSaves"

    async def _ensure_game_dir(self, game_id: str) -> str:
        """确保 FreedeckCloudSaves/{game_id}/ 目录存在，返回其 file_id。"""
        cred = await self._get_credential()

        # 列出根目录找 FreedeckCloudSaves
        root_dirs = await self._tianyi_list_dir(cred, "-11")
        root_id = None
        for d in root_dirs:
            if d.get("name") == self.REMOTE_ROOT:
                root_id = d["file_id"]
                break

        if not root_id:
            created = await self._tianyi_create_dir(cred, self.REMOTE_ROOT, "-11")
            root_id = created["file_id"]

        # 找/创建 {game_id} 子目录
        sub_dirs = await self._tianyi_list_dir(cred, root_id)
        game_dir_id = None
        safe_game_id = game_id.replace(":", "_").replace("/", "_")
        for d in sub_dirs:
            if d.get("name") == safe_game_id:
                game_dir_id = d["file_id"]
                break

        if not game_dir_id:
            created = await self._tianyi_create_dir(cred, safe_game_id, root_id)
            game_dir_id = created["file_id"]

        return game_dir_id

    async def upload_game(
        self,
        game_id: str,
        local_paths: list[str],
        *,
        force: bool = False,
        install_dir: str = "",
        rom_path: str = "",
        saves_only: bool = True,
    ) -> dict:
        async with _SAVE_LOCKS.setdefault(game_id, asyncio.Lock()):
            return await self._upload_game(
                game_id,
                local_paths,
                force=force,
                install_dir=install_dir,
                rom_path=rom_path,
                saves_only=saves_only,
            )

    async def _upload_game(
        self,
        game_id: str,
        local_paths: list[str],
        *,
        force: bool = False,
        install_dir: str = "",
        rom_path: str = "",
        saves_only: bool = True,
    ) -> dict:
        if not local_paths:
            return {"status": "no_paths", "count": 0, "uploaded_count": 0, "skipped_count": 0, "failed_count": 0, "failed_files": [], "message": "无存档路径"}

        index = LocalIndex()
        pending_confirm = index.get_confirm(game_id)
        if pending_confirm and not force:
            return {
                "status": "conflict_pending",
                "blocked": True,
                "count": 0,
                "uploaded_count": 0,
                "skipped_count": 0,
                "failed_count": 0,
                "failed_files": [],
                "conflict_count": 1,
                "confirm": pending_confirm,
                "message": "存在待确认的存档冲突，已暂停自动上传",
            }

        scan_report = await asyncio.to_thread(
            _scan_save_files_with_report,
            local_paths,
            saves_only=saves_only,
            install_dir=install_dir,
            rom_path=rom_path,
        )
        local_files = scan_report["files"]
        skipped_entries = scan_report["skipped"]
        if not local_files:
            if not skipped_entries:
                index.clear_pending(game_id)
            return {
                "status": "no_files",
                "count": 0,
                "uploaded_count": 0,
                "skipped_count": len(skipped_entries),
                "skipped": skipped_entries,
                "failed_count": 0,
                "failed_files": [],
                "message": "存档目录为空" if not skipped_entries else f"未发现有效存档（已忽略 {len(skipped_entries)} 个非存档/过大文件）",
            }

        try:
            cred = await self._get_credential()
            game_dir_id = await self._ensure_game_dir(game_id)
            raw_manifest = await self._download_manifest_json(cred, game_dir_id)
        except Exception as exc:
            err_kind, err_msg = classify_cloud_error(exc)
            index.mark_pending(game_id, reason=err_kind, last_error=err_msg)
            self._info("cloud_save upload_game(%s) preflight %s: %s", game_id, err_kind, err_msg)
            return {
                "status": err_kind,
                "count": 0,
                "uploaded_count": 0,
                "skipped_count": len(skipped_entries),
                "failed_count": 0,
                "failed_files": [],
                "pending_upload": True,
                "last_sync_at": index.get_game_state(game_id).get("last_sync_at", ""),
                "message": err_msg,
            }

        cloud_manifest = dict(raw_manifest or {})
        synced = {
            rel: md5 for rel, (_, md5) in local_files.items()
            if md5 == _md5_of(cloud_manifest.get(rel))
        }
        unchanged_count = len(synced)
        if len(synced) == len(local_files):
            index.update(game_id, synced)
            return {
                "status": "no_change",
                "count": 0,
                "uploaded_count": 0,
                "skipped_count": unchanged_count + len(skipped_entries),
                "skipped": skipped_entries,
                "failed_count": 0,
                "failed_files": [],
                "last_sync_at": index.get_game_state(game_id).get("last_sync_at", ""),
                "message": "存档无变更",
            }

        uploaded = 0
        uploaded_bytes = 0
        uploaded_rels: list[str] = []
        failed_files: list[dict[str, str]] = []
        last_err_kind = "error"
        new_manifest = dict(cloud_manifest)
        for rel, (path, md5) in local_files.items():
            if rel in synced:
                continue
            # Each published manifest points to immutable uploads, so failed updates
            # leave the previous snapshot and its files accessible.
            remote_name = f"deckharbor-save-{uuid.uuid4().hex}"
            try:
                result = await self._tianyi_upload_file(cred, path, remote_name, game_dir_id)
                remote_md5 = result.get("md5", md5)
                if remote_md5.lower() != md5:
                    raise ValueError("存档在上传期间发生变化")
                entry = {"md5": md5, "remote_name": result.get("file_name") or remote_name}
                if result.get("file_id"):
                    entry["file_id"] = result["file_id"]
                new_manifest[rel] = entry
                synced[rel] = md5
                uploaded += 1
                uploaded_rels.append(rel)
                try:
                    uploaded_bytes += os.path.getsize(path)
                except OSError:
                    pass
                self._info("cloud_save upload_game: %s/%s", game_id, rel)
            except Exception as exc:
                last_err_kind, err_msg = classify_cloud_error(exc)
                failed_files.append({"name": rel, "error": err_msg})
                self._info("cloud_save upload_game failed: %s/%s (%s): %s", game_id, rel, last_err_kind, err_msg)

        if uploaded > 0:
            try:
                await self._upload_manifest_json(cred, game_dir_id, new_manifest, game_id)
            except Exception as exc:
                last_err_kind, err_msg = classify_cloud_error(exc)
                index.mark_pending(game_id, reason=last_err_kind, last_error=err_msg)
                return {
                    "status": last_err_kind,
                    "count": 0,
                    "uploaded_count": 0,
                    "skipped_count": unchanged_count + len(skipped_entries),
                    "failed_count": len(local_files) - unchanged_count,
                    "failed_files": failed_files or [{"name": "manifest.json", "error": err_msg}],
                    "pending_upload": True,
                    "manifest_published": False,
                    "last_sync_at": index.get_game_state(game_id).get("last_sync_at", ""),
                    "message": f"清单发布失败（已保留旧版本）: {err_msg}",
                }

        if uploaded == 0 and failed_files:
            err_msg = failed_files[0].get("error") or "上传失败"
            index.mark_pending(game_id, reason=last_err_kind, last_error=err_msg)
            return {
                "status": last_err_kind,
                "count": 0,
                "uploaded_count": 0,
                "skipped_count": unchanged_count + len(skipped_entries),
                "skipped": skipped_entries,
                "failed_count": len(failed_files),
                "failed_files": failed_files,
                "pending_upload": True,
                "manifest_published": False,
                "last_sync_at": index.get_game_state(game_id).get("last_sync_at", ""),
                "message": f"上传失败（{len(failed_files)} 个文件失败，已保留待上传）: {err_msg}",
            }

        all_done = not failed_files and len(synced) == len(local_files)
        if synced:
            index.update(game_id, synced, clear_pending=all_done)
        if failed_files:
            index.mark_pending(
                game_id,
                reason="partial_error",
                last_error=failed_files[0].get("error", ""),
            )

        if uploaded:
            _append_history({
                "id": uuid.uuid4().hex[:12],
                "file_name": f"{game_id}（{uploaded} 个文件）",
                "direction": "upload",
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "size": uploaded_bytes,
            })

        status_out = "partial_error" if failed_files else "ok"
        msg_out = (
            f"已上传 {uploaded} 个文件，{len(failed_files)} 个失败（其余保持旧版本）"
            if failed_files else f"已上传 {uploaded} 个文件"
        )
        return {
            "status": status_out,
            "count": uploaded,
            "uploaded_count": uploaded,
            "uploaded": [{"name": r, "game_id": game_id} for r in uploaded_rels],
            "skipped_count": unchanged_count + len(skipped_entries),
            "skipped": skipped_entries,
            "failed_count": len(failed_files),
            "failed_files": failed_files,
            "pending_upload": not all_done,
            "manifest_published": uploaded > 0,
            "last_sync_at": index.get_game_state(game_id).get("last_sync_at", ""),
            "message": msg_out,
        }

    async def detect_update(
        self,
        game_id: str,
        local_paths: list[str],
        *,
        install_dir: str = "",
        rom_path: str = "",
        root_choices: dict[str, str] | None = None,
    ) -> dict:
        """检测云端 vs 本地差异，判定同步状态（不执行下载）。"""
        index = LocalIndex()
        last_sync_at = index.get_game_state(game_id).get("last_sync_at", "")
        if not local_paths:
            return {"status": "no_paths", "count": 0, "local_count": 0, "last_sync_at": last_sync_at, "message": "无恢复目录"}

        scanned_report = await asyncio.to_thread(
            _scan_save_files_with_report,
            local_paths,
            saves_only=True,
            install_dir=install_dir,
            rom_path=rom_path,
        )
        local_files = {rel: md5 for rel, (_, md5) in scanned_report["files"].items()}
        local_timestamp = str(scanned_report.get("newest_timestamp") or "")
        local_summary = (
            f"{len(local_files)} 个文件（{scanned_report.get('total_bytes', 0)} B）"
            if local_files else "本地暂无存档"
        )

        try:
            cred = await self._get_credential()
            game_dir_id = await self._ensure_game_dir(game_id)
            cloud_manifest = await self._download_manifest_json(cred, game_dir_id)
        except Exception as exc:
            err_kind, err_msg = classify_cloud_error(exc)
            index.record_error(game_id, err_msg, status=err_kind)
            return {
                "status": err_kind,
                "count": 0,
                "local_count": len(local_files),
                "local_timestamp": local_timestamp,
                "local_summary": local_summary,
                "last_sync_at": last_sync_at,
                "error": err_msg,
                "message": err_msg,
            }

        if not cloud_manifest:
            return {
                "status": "first_play",
                "count": 0,
                "local_count": len(local_files),
                "local_timestamp": local_timestamp,
                "local_summary": local_summary,
                "last_sync_at": last_sync_at,
                "message": "云端无存档",
            }

        manifest_meta = self._last_manifest_meta.get(str(game_dir_id), {})
        cloud_timestamp = str(manifest_meta.get("updated_at") or "")
        cloud_device = str(manifest_meta.get("device") or "")
        qualify = _uses_root_keys(local_paths)
        assigned = _assign_root_keys(local_paths, install_dir=install_dir)

        cloud_newer: list[str] = []
        conflict_files: list[dict] = []
        local_newer: list[str] = []
        ambiguous_files: list[dict] = []
        same_content_updates: dict[str, str] = {}

        for rel, raw_cloud_md5 in cloud_manifest.items():
            ok_candidate, _ = classify_save_candidate("/" + rel, rom_path=rom_path)
            if not ok_candidate:
                continue  # 运行时/非存档/其他ROM文件不参与方向判定
            cloud_md5 = _md5_of(raw_cloud_md5).lower()
            local_key = rel
            if not rel.startswith("@") and qualify:
                try:
                    t_root, t_inner = _game_save_target(local_paths, rel, install_dir=install_dir, root_choices=root_choices)
                    r_key = next((k for k, r in assigned if r == t_root), "")
                    if r_key:
                        local_key = f"@{r_key}/{t_inner}"
                except AmbiguousSaveRootError as err:
                    ambiguous_files.append({"name": rel, "candidates": err.candidates})
                    continue
                except ValueError:
                    ambiguous_files.append({"name": rel, "candidates": [{"root_key": k, "path": r} for k, r in assigned]})
                    continue

            idx_entry = index.get_file(game_id, local_key) or index.get_file(game_id, rel)
            local_md5 = str(local_files.get(local_key, "") or "").lower()

            if not local_md5:
                cloud_newer.append(rel)
            elif local_md5 == cloud_md5:
                # 先比较内容哈希：相同内容即使时间戳或顺序不同也不算冲突 (S14)
                same_content_updates[local_key] = cloud_md5
                continue
            elif idx_entry:
                idx_md5 = str(idx_entry.get("md5", "") or "").lower()
                if cloud_md5 != idx_md5 and local_md5 == idx_md5:
                    cloud_newer.append(rel)
                elif cloud_md5 == idx_md5 and local_md5 != idx_md5:
                    local_newer.append(rel)
                else:
                    conflict_files.append({
                        "name": rel,
                        "local_md5": local_md5,
                        "cloud_md5": cloud_md5,
                    })
            else:
                conflict_files.append({
                    "name": rel,
                    "local_md5": local_md5,
                    "cloud_md5": cloud_md5,
                })

        matched_local_keys = set(same_content_updates)
        for rel in cloud_manifest:
            if rel.startswith("@") or not qualify:
                matched_local_keys.add(rel)
            else:
                try:
                    t_root, t_inner = _game_save_target(local_paths, rel, install_dir=install_dir, root_choices=root_choices)
                    r_key = next((k for k, r in assigned if r == t_root), "")
                    matched_local_keys.add(f"@{r_key}/{t_inner}" if r_key else rel)
                except ValueError:
                    pass
        for lkey in local_files:
            if lkey not in matched_local_keys and lkey not in local_newer:
                local_newer.append(lkey)

        if same_content_updates and not conflict_files and not cloud_newer and not local_newer:
            index.update(game_id, same_content_updates, clear_pending=True)
            last_sync_at = index.get_game_state(game_id).get("last_sync_at", last_sync_at)

        cloud_count = len([r for r in cloud_manifest if classify_save_candidate("/" + r, rom_path=rom_path)[0]])
        cloud_summary = f"{cloud_count} 个文件" + (f"（设备 {cloud_device}）" if cloud_device else "")

        if ambiguous_files:
            return {
                "status": "need_root_selection",
                "ambiguous_files": ambiguous_files,
                "candidate_roots": [{"root_key": k, "path": r} for k, r in assigned],
                "local_count": len(local_files),
                "cloud_count": cloud_count,
                "local_timestamp": local_timestamp,
                "cloud_timestamp": cloud_timestamp,
                "cloud_device": cloud_device,
                "last_sync_at": last_sync_at,
                "message": "旧云端清单存在同名或缺少目录标识的文件，需用户确认目标目录",
            }

        if conflict_files:
            return {
                "status": "conflict",
                "cloud_files": [{"name": f["name"], "md5": _md5_of(f["cloud_md5"])[:16]}
                                for f in conflict_files],
                "local_files": [{"name": f["name"], "md5": _md5_of(f["local_md5"])[:16]}
                                for f in conflict_files],
                "local_count": len(local_files),
                "cloud_count": cloud_count,
                "local_timestamp": local_timestamp,
                "cloud_timestamp": cloud_timestamp,
                "cloud_device": cloud_device,
                "local_summary": local_summary,
                "cloud_summary": cloud_summary,
                "last_sync_at": last_sync_at,
                "message": "存档冲突，需用户选择",
            }

        if cloud_newer:
            return {
                "status": "cloud_newer",
                "cloud_files": [{"name": n, "md5": _md5_of(cloud_manifest.get(n, ""))[:16]}
                                for n in cloud_newer],
                "local_count": len(local_files),
                "cloud_count": cloud_count,
                "local_timestamp": local_timestamp,
                "cloud_timestamp": cloud_timestamp,
                "cloud_device": cloud_device,
                "local_summary": local_summary,
                "cloud_summary": cloud_summary,
                "last_sync_at": last_sync_at,
                "message": f"云端有 {len(cloud_newer)} 个文件更新",
            }

        if local_newer:
            return {
                "status": "local_newer",
                "count": 0,
                "local_count": len(local_files),
                "cloud_count": cloud_count,
                "local_files": [{"name": n, "md5": str(local_files.get(n, ""))[:16]} for n in local_newer],
                "local_timestamp": local_timestamp,
                "cloud_timestamp": cloud_timestamp,
                "cloud_device": cloud_device,
                "local_summary": local_summary,
                "cloud_summary": cloud_summary,
                "last_sync_at": last_sync_at,
                "message": "本地存档较新",
            }

        return {
            "status": "no_change",
            "count": 0,
            "local_count": len(local_files),
            "cloud_count": cloud_count,
            "local_timestamp": local_timestamp,
            "cloud_timestamp": cloud_timestamp,
            "cloud_device": cloud_device,
            "local_summary": local_summary,
            "cloud_summary": cloud_summary,
            "last_sync_at": last_sync_at,
            "message": "存档无变更",
        }

    async def download_game(
        self,
        game_id: str,
        local_paths: list[str],
        force: bool = False,
        *,
        install_dir: str = "",
        rom_path: str = "",
        root_choices: dict[str, str] | None = None,
    ) -> dict:
        async with _SAVE_LOCKS.setdefault(game_id, asyncio.Lock()):
            return await self._download_game(
                game_id,
                local_paths,
                force,
                install_dir=install_dir,
                rom_path=rom_path,
                root_choices=root_choices,
            )

    async def _download_game(
        self,
        game_id: str,
        local_paths: list[str],
        force: bool,
        *,
        install_dir: str = "",
        rom_path: str = "",
        root_choices: dict[str, str] | None = None,
    ) -> dict:
        """从云端下载单游戏的存档（整批暂存校验后再原子替换本地目标）。"""
        index = LocalIndex()
        last_sync_at = index.get_game_state(game_id).get("last_sync_at", "")
        if not local_paths:
            return {"status": "no_paths", "count": 0, "downloaded_count": 0, "failed_count": 0, "failed_files": [], "last_sync_at": last_sync_at, "message": "无恢复目录"}

        try:
            cred = await self._get_credential()
            game_dir_id = await self._ensure_game_dir(game_id)
            cloud_manifest = await self._download_manifest_json(cred, game_dir_id)
        except Exception as exc:
            err_kind, err_msg = classify_cloud_error(exc)
            index.record_error(game_id, err_msg, status=err_kind)
            return {
                "status": err_kind,
                "count": 0,
                "downloaded_count": 0,
                "failed_count": 0,
                "failed_files": [],
                "last_sync_at": last_sync_at,
                "message": err_msg,
            }

        if not cloud_manifest:
            return {"status": "first_play", "count": 0, "downloaded_count": 0, "failed_count": 0, "failed_files": [], "last_sync_at": last_sync_at, "message": "云端无存档"}

        qualify = _uses_root_keys(local_paths)
        assigned = _assign_root_keys(local_paths, install_dir=install_dir)

        def scan_targets():
            targets = {}
            hashes = {}
            key_map = {}
            ambiguous = []
            skipped = []
            for rel in cloud_manifest:
                ok_candidate, reason = classify_save_candidate("/" + rel, rom_path=rom_path)
                if not ok_candidate:
                    skipped.append({"name": rel, "reason": reason})
                    continue
                try:
                    root, relative = _game_save_target(local_paths, rel, install_dir=install_dir, root_choices=root_choices)
                    target = _contained_save_path(root, relative)
                    r_key = next((k for k, r in assigned if r == root), "")
                    idx_key = f"@{r_key}/{relative}" if (qualify and r_key) else rel
                    targets[rel] = (root, relative, target)
                    key_map[rel] = idx_key
                    if os.path.isfile(target):
                        hashes[rel] = _md5_file(target)
                except AmbiguousSaveRootError as error:
                    ambiguous.append({"name": rel, "candidates": error.candidates})
                except (OSError, ValueError) as error:
                    self._info("cloud_save rejected target %s/%r: %s", game_id, rel, error)
            return targets, hashes, key_map, ambiguous, skipped

        targets, local_files, key_map, ambiguous_files, skipped_entries = await asyncio.to_thread(scan_targets)
        if ambiguous_files:
            return {
                "status": "need_root_selection",
                "count": 0,
                "downloaded_count": 0,
                "failed_count": 0,
                "failed_files": [],
                "ambiguous_files": ambiguous_files,
                "candidate_roots": [{"root_key": k, "path": r} for k, r in assigned],
                "last_sync_at": last_sync_at,
                "message": "旧云端清单存在同名文件且缺少目录标识，请先确认恢复目标目录",
            }

        cloud_newer: list[str] = []
        conflict_files: list[dict] = []
        local_newer: list[str] = []
        synced = {}

        for rel in targets:
            cloud_md5 = _md5_of(cloud_manifest[rel])
            if not re.fullmatch(r"[a-fA-F0-9]{32}", cloud_md5):
                self._info("cloud_save missing or invalid MD5: %s/%r", game_id, rel)
                continue
            cloud_md5 = cloud_md5.lower()
            idx_key = key_map.get(rel, rel)
            local_md5 = str(local_files.get(rel, "") or "").lower()
            if local_md5 == cloud_md5:
                synced[idx_key] = cloud_md5
                continue
            idx_entry = index.get_file(game_id, idx_key) or index.get_file(game_id, rel)

            if not local_md5:
                cloud_newer.append(rel)
            elif idx_entry:
                idx_md5 = str(idx_entry.get("md5", "") or "").lower()
                if cloud_md5 != idx_md5 and local_md5 == idx_md5:
                    cloud_newer.append(rel)
                elif cloud_md5 == idx_md5 and local_md5 != idx_md5:
                    local_newer.append(rel)
                else:
                    conflict_files.append({
                        "name": rel,
                        "local_md5": local_md5,
                        "cloud_md5": cloud_md5,
                    })
            else:
                conflict_files.append({
                    "name": rel,
                    "local_md5": local_md5,
                    "cloud_md5": cloud_md5,
                })

        if not cloud_newer and not conflict_files:
            if synced:
                index.update(game_id, synced, clear_pending=not local_newer)
            if local_newer:
                index.mark_pending(game_id, reason="local_newer")
                return {
                    "status": "local_newer",
                    "count": 0,
                    "downloaded_count": 0,
                    "skipped_count": len(synced) + len(skipped_entries),
                    "failed_count": 0,
                    "failed_files": [],
                    "last_sync_at": index.get_game_state(game_id).get("last_sync_at", last_sync_at),
                    "message": "本地存档较新，退出时上传",
                }
            return {
                "status": "no_change",
                "count": 0,
                "downloaded_count": 0,
                "skipped_count": len(synced) + len(skipped_entries),
                "failed_count": 0,
                "failed_files": [],
                "last_sync_at": index.get_game_state(game_id).get("last_sync_at", last_sync_at),
                "message": "存档无变更",
            }

        if conflict_files and not force:
            return {
                "status": "conflict",
                "count": 0,
                "downloaded_count": 0,
                "failed_count": 0,
                "failed_files": [],
                "conflict_count": len(conflict_files),
                "cloud_files": [{"name": f["name"], "md5": f["cloud_md5"][:16]} for f in conflict_files],
                "local_files": [{"name": f["name"], "md5": f["local_md5"][:16]} for f in conflict_files],
                "last_sync_at": last_sync_at,
                "message": "存档冲突，需用户选择",
            }

        if force:
            for cf in conflict_files:
                if cf["name"] not in cloud_newer:
                    cloud_newer.append(cf["name"])

        cloud_file_map = None
        staged_items: list[tuple[str, str, str, str, str, str, int]] = []
        failed_files: list[dict[str, str]] = []
        last_err_kind = "error"

        with tempfile.TemporaryDirectory() as staging_dir:
            for idx_num, rel in enumerate(cloud_newer):
                entry = cloud_manifest[rel]
                file_id = entry.get("file_id") if isinstance(entry, dict) else None
                if not file_id:
                    try:
                        if cloud_file_map is None:
                            all_cloud_files = await self._tianyi_list_dir(cred, game_dir_id)
                            cloud_file_map = {f["name"]: f["file_id"] for f in all_cloud_files if not f.get("is_dir")}
                        legacy_name = rel.replace("/", "_").replace("\\", "_")
                        remote_name = entry.get("remote_name", legacy_name) if isinstance(entry, dict) else legacy_name
                        file_id = cloud_file_map.get(remote_name)
                    except Exception as exc:
                        last_err_kind, err_msg = classify_cloud_error(exc)
                        failed_files.append({"name": rel, "error": err_msg})
                        continue
                if not file_id:
                    failed_files.append({"name": rel, "error": "云端缺少文件 ID"})
                    continue

                root, relative, target = targets[rel]
                expected = _md5_of(entry).lower()
                staged_path = os.path.join(staging_dir, f"stage_{idx_num}.bin")
                try:
                    dl_url = await self._tianyi_get_download_url(cred, file_id, game_dir_id)
                    await _download_file(dl_url, staged_path)
                    actual_md5 = await asyncio.to_thread(_md5_file, staged_path)
                    if actual_md5 != expected:
                        raise ValueError(f"MD5 mismatch (expected={expected}, actual={actual_md5})")
                    fsize = os.path.getsize(staged_path)
                    staged_items.append((rel, root, relative, target, expected, staged_path, fsize))
                except Exception as exc:
                    last_err_kind, err_msg = classify_cloud_error(exc)
                    failed_files.append({"name": rel, "error": err_msg})
                    self._info("cloud_save download_game stage failed: %s/%s: %s", game_id, rel, err_msg)

            # 整批成功才提交到底层目录，失败则完全回退（不半覆盖本地存档）(S12)
            if failed_files or len(staged_items) != len(cloud_newer):
                err_msg = failed_files[0].get("error") if failed_files else "下载校验未通过"
                index.record_error(game_id, err_msg, status=last_err_kind)
                return {
                    "status": last_err_kind,
                    "count": 0,
                    "downloaded_count": 0,
                    "skipped_count": len(synced) + len(skipped_entries),
                    "failed_count": len(failed_files),
                    "failed_files": failed_files,
                    "last_sync_at": last_sync_at,
                    "message": f"恢复已中止，未覆盖本地存档（{len(failed_files)} 个文件失败: {err_msg}）",
                }

            downloaded = 0
            downloaded_bytes = 0
            downloaded_rels: list[str] = []
            committed_backups: list[tuple[str, str | None]] = []
            try:
                for rel, root, relative, target, expected, staged_path, fsize in staged_items:
                    if _contained_save_path(root, relative) != target:
                        raise ValueError("Save path changed before restore")
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    prev_copy: str | None = None
                    if os.path.isfile(target):
                        prev_copy = os.path.join(staging_dir, f"rollback_{len(committed_backups)}.bin")
                        shutil.copy2(target, prev_copy)
                    temporary = target + ".deckharbor.tmp"
                    os.close(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
                    try:
                        await asyncio.to_thread(shutil.copyfile, staged_path, temporary)
                        if await asyncio.to_thread(_md5_file, temporary) != expected:
                            raise ValueError("MD5 mismatch on commit")
                        if _contained_save_path(root, relative) != target:
                            raise ValueError("Save path changed during commit")
                        os.replace(temporary, target)
                    finally:
                        Path(temporary).unlink(missing_ok=True)
                    committed_backups.append((target, prev_copy))
                    synced[key_map.get(rel, rel)] = expected
                    downloaded += 1
                    downloaded_bytes += fsize
                    downloaded_rels.append(rel)
                    self._info("cloud_save download_game: %s/%s", game_id, rel)
            except Exception as exc:
                for tgt, prev_copy in reversed(committed_backups):
                    try:
                        if prev_copy and os.path.isfile(prev_copy):
                            shutil.copy2(prev_copy, tgt)
                        elif prev_copy is None:
                            Path(tgt).unlink(missing_ok=True)
                    except OSError:
                        pass
                err_msg = str(exc) or "写入本地存档失败"
                index.record_error(game_id, err_msg, status="error")
                return {
                    "status": "error",
                    "count": 0,
                    "downloaded_count": 0,
                    "failed_count": len(cloud_newer),
                    "failed_files": [{"name": rel, "error": err_msg} for rel in cloud_newer],
                    "last_sync_at": last_sync_at,
                    "message": f"恢复写入失败，已回滚本地文件: {err_msg}",
                }

        if synced:
            index.update(game_id, synced, clear_pending=not local_newer)

        if downloaded > 0:
            _append_history({
                "id": uuid.uuid4().hex[:12],
                "file_name": f"{game_id}（{downloaded} 个文件）",
                "direction": "download",
                "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "size": downloaded_bytes,
            })

        return {
            "status": "ok",
            "count": downloaded,
            "downloaded_count": downloaded,
            "downloaded": [{"name": r, "game_id": game_id} for r in downloaded_rels],
            "skipped_count": len(skipped_entries) + max(0, len(synced) - downloaded),
            "failed_count": 0,
            "failed_files": [],
            "last_sync_at": index.get_game_state(game_id).get("last_sync_at", last_sync_at),
            "message": f"已下载 {downloaded} 个文件",
        }

    async def resolve_conflict(
        self,
        game_id: str,
        choice: str,
        local_paths: list[str],
        force: bool = False,
        *,
        install_dir: str = "",
        rom_path: str = "",
        root_choices: dict[str, str] | None = None,
    ) -> dict:
        """解决存档冲突，先做本地可逆备份，成功并校验后再清除待确认。"""
        index = LocalIndex()
        pending = index.get_confirm(game_id) or {}

        if choice in ("use_cloud", "keep_both"):
            if not local_paths:
                return {"status": "error", "chosen": choice, "resolved": False, "message": "缺少本地存档路径，无法执行恢复"}
            backup_path = await asyncio.to_thread(_backup_local_saves, game_id, local_paths, rom_path=rom_path)
            result = await self.download_game(
                game_id,
                local_paths,
                force=True,
                install_dir=install_dir,
                rom_path=rom_path,
                root_choices=root_choices,
            )
            st = result.get("status")
            expected_cloud = len(pending.get("cloud_files") or [])
            if st not in ("ok", "no_change") or result.get("failed_count", 0) > 0:
                return {
                    "status": "error",
                    "chosen": choice,
                    "resolved": False,
                    "backup_path": backup_path,
                    **result,
                }
            if expected_cloud > 0 and st == "ok" and int(result.get("count", 0) or 0) == 0:
                return {
                    "status": "error",
                    "chosen": choice,
                    "resolved": False,
                    "backup_path": backup_path,
                    "message": "云端恢复未写入任何文件，保留冲突状态",
                }
            index.clear_confirm(game_id)
            if choice == "keep_both" and backup_path:
                msg = f"已切换为云端存档，原本地进度已安全备份至 {os.path.basename(backup_path)}"
            else:
                msg = result.get("message") or "已使用云端存档"
            return {
                "status": "ok",
                "chosen": choice,
                "resolved": True,
                "verified": True,
                "backup_path": backup_path,
                **{k: v for k, v in result.items() if k != "message"},
                "message": msg,
            }
        elif choice == "keep_local":
            backup_path = await asyncio.to_thread(_backup_local_saves, game_id, local_paths, rom_path=rom_path) if local_paths else ""
            index.mark_pending(game_id, reason="keep_local")
            index.clear_confirm(game_id)
            return {
                "status": "ok",
                "chosen": "keep_local",
                "resolved": True,
                "backup_path": backup_path,
                "message": "已保留本地存档（重连或退出后将重新比较并上传）",
            }
        else:
            return {"status": "error", "resolved": False, "message": f"未知选项: {choice}"}

    async def _download_manifest_json(self, credential, dir_id: str) -> dict[str, str | dict] | None:
        files = await self._tianyi_list_dir(credential, dir_id)
        manifests = [
            file for file in files if not file.get("is_dir")
            and (file.get("name") == "manifest.json" or _MANIFEST_VERSION.fullmatch(file.get("name", "")))
        ]
        if not manifests:
            self._last_manifest_meta.pop(str(dir_id), None)
            return None
        latest = max(manifests, key=lambda file: (
            file["name"] != "manifest.json", file.get("created_at", ""), file["name"],
        ))
        dl_url = await self._tianyi_get_download_url(credential, latest["file_id"], dir_id)
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "manifest.json")
            await _download_file(dl_url, path)

            def read():
                try:
                    with open(path, encoding="utf-8") as file:
                        data = json.load(file)
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise CloudManifestCorruptError(f"云存档索引 JSON 解析失败: {exc}") from exc
                if not isinstance(data, dict) or not isinstance(data.get("files"), dict):
                    raise CloudManifestCorruptError("云存档索引格式无效")
                return data

            parsed = await asyncio.to_thread(read)
            self._last_manifest_meta[str(dir_id)] = {
                "updated_at": str(parsed.get("updated_at") or latest.get("created_at") or ""),
                "device": str(parsed.get("device") or ""),
                "game_id": str(parsed.get("game_id") or ""),
                "file_count": len(parsed.get("files") or {}),
            }
            return parsed["files"]

    async def _upload_manifest_json(self, credential, dir_id: str,
                                    files_md5: dict[str, str | dict], game_id: str):
        manifest = {
            "game_id": game_id,
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "device": _device_label(),
            "file_count": len(files_md5),
            "files": files_md5,
        }
        name = f"manifest-{time.time_ns():020d}-{uuid.uuid4().hex[:12]}.json"
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "manifest.json"
            await asyncio.to_thread(atomic_json, path, manifest)
            await self._tianyi_upload_file(credential, str(path), name, dir_id)

    # ── 天翼云盘底层 HTTP ───────────────

    async def _get_session_key(self, credential) -> str:
        """获取 sessionKey（上传必需）。"""
        import aiohttp as _aiohttp
        async with _aiohttp.ClientSession(connector=_aiohttp.TCPConnector(ssl=_ssl_context())) as session:
            ts = int(time.time() * 1000)
            url = f"https://cloud.189.cn/v2/getUserBriefInfo.action?noCache={ts}"
            headers = {
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
                "Cookie": credential.cookie,
            }
            async with session.get(url, headers=headers) as resp:
                data = await resp.json()
            return str(data.get("sessionKey", ""))

    async def _tianyi_list_dir(self, credential, parent_id: str) -> list[dict]:
        """调用天翼云盘列出目录（XML 响应）。"""
        import aiohttp as _aiohttp

        results = []
        seen = set()
        page_size = 200
        page = 1
        headers = {
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
            "Cookie": credential.cookie,
        }
        url = "https://cloud.189.cn/api/open/file/listFiles.action"
        async with _aiohttp.ClientSession(connector=_aiohttp.TCPConnector(ssl=_ssl_context())) as session:
            while True:
                params = {
                    "folderId": parent_id, "fileType": 0, "pageNum": page,
                    "pageSize": page_size, "noCache": int(time.time() * 1000),
                }
                async with session.get(url, headers=headers, params=params) as resp:
                    resp.raise_for_status()
                    body = await resp.text()
                count = 0
                added = 0
                for tag in ("folder", "file"):
                    for block in _xml_findall(body, tag):
                        count += 1
                        file_id = _xml_child_text(block, "id")
                        key = (tag, file_id)
                        if not file_id or key in seen:
                            continue
                        seen.add(key)
                        added += 1
                        results.append({
                            "name": _xml_child_text(block, "name") or _xml_child_text(block, "fileName"),
                            "file_id": file_id,
                            "size_bytes": int(_xml_child_text(block, "size") or "0"),
                            "is_dir": tag == "folder",
                            "created_at": _xml_child_text(block, "createDate"),
                            "md5": _xml_child_text(block, "md5") or _xml_child_text(block, "MD5"),
                        })
                if count < page_size or not added:
                    return results
                page += 1

    async def _tianyi_create_dir(self, credential, name: str, parent_id: str) -> dict:
        """调用天翼云盘创建目录（去掉 /open/ 前缀，XML 响应）。"""
        import aiohttp as _aiohttp

        async with _aiohttp.ClientSession(connector=_aiohttp.TCPConnector(ssl=_ssl_context())) as session:
            url = "https://cloud.189.cn/api/file/createFolder.action"
            headers = {
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
                "Cookie": credential.cookie,
                "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
            }
            data_str = f"parentFolderId={parent_id}&folderName={name}"
            async with session.post(url, headers=headers, data=data_str) as resp:
                text = await resp.text()

            # 解析 XML 响应（不用 xml.etree，兼容 Decky 精简 Python 环境）
            try:
                err_code = _xml_text(text, "code")
                if err_code:
                    err_msg = _xml_text(text, "message")
                    raise RuntimeError(f"创建目录失败: code={err_code}, msg={err_msg}")

                file_id = _xml_text(text, "id")
                if not file_id:
                    raise RuntimeError(f"创建目录返回无 id: {text[:200]}")
            except RuntimeError:
                raise
            except Exception:
                raise RuntimeError(f"创建目录响应解析失败: {text[:200]}")

            return {"name": name, "file_id": file_id}

    async def _tianyi_delete_file(self, credential, file_ids: list[str]) -> bool:
        """删除天翼云盘文件（同名上传前先删旧，避免自动加时间戳重命名）。"""
        import aiohttp as _aiohttp
        if not file_ids:
            return True
        try:
            async with _aiohttp.ClientSession(connector=_aiohttp.TCPConnector(ssl=_ssl_context())) as session:
                headers = {
                    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
                    "Cookie": credential.cookie,
                    "Content-Type": "application/x-www-form-urlencoded; charset=UTF-8",
                }
                # 天翼云删除 API: /api/batchDeleteFile.action，fileIdList 用分号连接（社区逆向 cloud189 库确认）
                ids = ";".join(str(i) for i in file_ids)
                async with session.post(
                    "https://cloud.189.cn/api/batchDeleteFile.action",
                    headers=headers,
                    data={"fileIdList": ids},
                ) as resp:
                    text = await resp.text()
                self._info("cloud_save delete_files: %s -> %s", ids, text[:120])
                return True
        except Exception as e:
            self._info("cloud_save delete_files failed: %s", e)
            return False

    async def _tianyi_upload_file(
        self, credential, local_path: str, remote_name: str, parent_id: str
    ) -> dict:
        """调用天翼云盘上传文件（旧版 DCIWebUploadAction multipart）。"""
        import aiohttp as _aiohttp
        from aiohttp import FormData

        # 获取 sessionKey
        session_key = await self._get_session_key(credential)

        async with _aiohttp.ClientSession(connector=_aiohttp.TCPConnector(ssl=_ssl_context())) as session:
            with open(local_path, "rb") as fh:
                form = FormData()
                form.add_field("parentId", parent_id)
                form.add_field("sessionKey", session_key)
                form.add_field("opertype", "1")
                form.add_field("fname", remote_name)
                form.add_field("Filedata", fh, filename=remote_name,
                               content_type="application/octet-stream")

                headers = {
                    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
                    "Cookie": credential.cookie,
                }
                async with session.post(
                    "https://hb02.upload.cloud.189.cn/v1/DCIWebUploadAction",
                    headers=headers,
                    data=form,
                ) as resp:
                    resp.raise_for_status()
                    data = await resp.json()

            if data.get("MD5"):
                return {
                    "file_id": str(data.get("id", "")),
                    "file_name": data.get("name", remote_name),
                    "md5": str(data["MD5"]),
                }

            raise RuntimeError(f"上传失败: {data}")

    async def _tianyi_get_download_url(
        self, credential, file_id: str, parent_id: str
    ) -> str:
        """获取天翼云盘文件的下载直链。"""
        import aiohttp as _aiohttp

        async with _aiohttp.ClientSession(connector=_aiohttp.TCPConnector(ssl=_ssl_context())) as session:
            ts = int(time.time() * 1000)
            url = (
                f"https://cloud.189.cn/api/open/file/getFileDownloadUrl.action?"
                f"fileId={file_id}&noCache={ts}"
            )
            headers = {
                "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36",
                "Cookie": credential.cookie,
            }
            async with session.get(url, headers=headers) as resp:
                text = await resp.text()

            # 可能是 JSON 或 XML
            try:
                data = json.loads(text)
                if str(data.get("res_code", "")) == "0":
                    return _unescape_url(str(data.get("fileDownloadUrl", "")))
                raise RuntimeError(f"获取下载链接失败: {data}")
            except (json.JSONDecodeError, ValueError):
                pass

            # XML 响应（不用 xml.etree，兼容 Decky 精简 Python 环境）
            dl_url = _xml_text(text, "fileDownloadUrl")
            if dl_url:
                return _unescape_url(dl_url)
            raise RuntimeError(f"获取下载链接失败: {text[:200]}")


# ═══════════════════════════════════════════════
# 辅助函数
# ═══════════════════════════════════════════════

def _parse_manifest_sync(path: str) -> dict:
    """解析 Ludusavi YAML 清单，返回 {game_name: {steam: {id: ...}, files: {path: {tags: [...]}}}}。"""
    import yaml

    with open(path, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f)

    if not isinstance(raw, dict):
        return {}

    result: dict = {}
    for game_name, entry in raw.items():
        if not isinstance(entry, dict):
            continue
        parsed: dict = {}

        # files: {path_template: {tags: [...], when: [...]}}
        files = entry.get("files")
        if isinstance(files, dict):
            parsed["files"] = files

        # installDir
        install_dir = entry.get("installDir")
        if isinstance(install_dir, dict):
            parsed["installDir"] = install_dir

        # steam.id
        steam = entry.get("steam")
        if isinstance(steam, dict) and steam.get("id"):
            parsed["steam"] = {"id": int(steam["id"])}

        if parsed:
            result[str(game_name)] = parsed

    return result


def _parse_and_cache(yaml_path: str, json_path: str) -> dict:
    """解析 YAML 清单并缓存为 JSON（首次慢，后续秒加载）。"""
    manifest = _parse_manifest_sync(yaml_path)
    if not manifest:
        return {}
    try:
        with open(json_path, "w", encoding="utf-8") as f:
            json.dump(manifest, f, ensure_ascii=False)
    except Exception:
        pass
    return manifest


def _load_json_cache(json_path: str) -> dict:
    """从 JSON 缓存加载清单（秒级）。"""
    with open(json_path, "r", encoding="utf-8") as f:
        return json.load(f)


def _find_game_in_manifest(
    game_title: str, steam_appid: int, install_dir: str, manifest: dict
) -> str | None:
    """在清单中查找游戏（三层匹配）。"""
    if not manifest:
        return None

    # 1. Steam AppID 精确匹配
    if steam_appid:
        for name, entry in manifest.items():
            sid = entry.get("steam", {}).get("id", 0)
            if sid == steam_appid:
                return name

    # 2. installDir 名称匹配
    if install_dir:
        dir_name = os.path.basename(install_dir.rstrip("/")).lower()
        for name, entry in manifest.items():
            install_dirs = entry.get("installDir", {})
            if any(k.lower() == dir_name for k in install_dirs):
                return name

    # 3. 游戏标题模糊匹配
    title_clean = _normalize_for_match(game_title)
    if title_clean:
        for name in manifest:
            if _normalize_for_match(name) == title_clean:
                return name

    return None


def _normalize_for_match(text: str) -> str:
    """标准化名称用于匹配比较。"""
    return re.sub(
        r"[^a-z0-9]", "",
        text.lower()
        .replace(":", "")
        .replace("'", "")
        .replace("-", "")
        .replace(" ", "")
    )


def _compat_dir_for_appid(steam_appid: int) -> str:
    if not steam_appid:
        return ""
    home = os.path.expanduser("~")
    candidates = [
        os.path.join(home, ".steam", "steam", "steamapps", "compatdata", str(steam_appid)),
        os.path.join(home, ".local", "share", "Steam", "steamapps", "compatdata", str(steam_appid)),
    ]
    return next((c for c in candidates if os.path.isdir(c)), candidates[0])


def _is_safe_install_dir(install_dir: str) -> bool:
    if not install_dir:
        return False
    try:
        real = os.path.realpath(os.path.expanduser(install_dir))
    except OSError:
        return False
    home = os.path.realpath(os.path.expanduser("~"))
    if real in {"/", "/home", "/Users", home} or home.startswith(real.rstrip("/") + "/"):
        return False
    return True


def _resolve_save_paths(entry: dict, steam_appid: int, install_dir: str, *, include_missing: bool = False) -> list[str]:
    """解析清单条目中的存档路径模板。"""
    home = os.path.expanduser("~")
    base = install_dir if _is_safe_install_dir(install_dir) else ""
    compat = _compat_dir_for_appid(steam_appid)
    compat_data = os.path.join(compat, "pfx", "drive_c") if compat else ""

    replacements = {
        "<home>": home,
        "<base>": base,
        "<root>": base,
        "<storeUserId>": str(steam_appid),
        "<winAppData>": os.path.join(compat_data, "users", "steamuser", "AppData", "Roaming") if compat_data else "",
        "<winLocalAppData>": os.path.join(compat_data, "users", "steamuser", "AppData", "Local") if compat_data else "",
        "<winLocalLow>": os.path.join(compat_data, "users", "steamuser", "AppData", "LocalLow") if compat_data else "",
        "<winDocuments>": os.path.join(compat_data, "users", "steamuser", "Documents") if compat_data else "",
        "<winUserProfile>": os.path.join(compat_data, "users", "steamuser") if compat_data else "",
        "<xdgData>": os.environ.get("XDG_DATA_HOME", os.path.join(home, ".local", "share")),
        "<xdgConfig>": os.environ.get("XDG_CONFIG_HOME", os.path.join(home, ".config")),
    }

    paths: list[str] = []
    for template in entry.get("files", {}):
        resolved = template
        skipped_empty_token = False
        for placeholder, value in replacements.items():
            if placeholder in resolved:
                if not value:
                    skipped_empty_token = True
                    break
                resolved = resolved.replace(placeholder, value)
        if skipped_empty_token or "<" in resolved:
            continue
        resolved = os.path.normpath(resolved)

        if "*" in resolved:
            import glob as _glob
            expanded = _glob.glob(resolved)
            paths.extend(p for p in expanded if os.path.exists(p))
            if include_missing and not expanded:
                parent = os.path.dirname(resolved.split("*", 1)[0].rstrip("/\\"))
                if parent and parent != home and os.path.isabs(parent):
                    paths.append(parent)
        elif os.path.exists(resolved) or (include_missing and os.path.isabs(resolved) and resolved != home):
            paths.append(resolved)

    return list(dict.fromkeys(paths))


def _scan_common_pc_save_paths(
    game_title: str, install_dir: str, steam_appid: int
) -> list[str]:
    """扫描 PC 游戏的常见存档目录（不带清单，兜底方案）。"""
    candidates: list[str] = []

    if steam_appid:
        compat = _compat_dir_for_appid(steam_appid)
        candidates.extend([
            os.path.join(compat, "pfx", "drive_c", "users", "steamuser", "Documents"),
            os.path.join(compat, "pfx", "drive_c", "users", "steamuser", "Saved Games"),
            os.path.join(compat, "pfx", "drive_c", "users", "steamuser", "AppData"),
        ])

    if _is_safe_install_dir(install_dir):
        for sub in ("saves", "save", "savedata", "SaveData"):
            p = os.path.join(install_dir, sub)
            if os.path.isdir(p):
                candidates.append(p)

    return list(dict.fromkeys(candidates))


def resolve_pc_save_paths(
    game_title: str,
    install_dir: str,
    steam_appid: int,
    *,
    extra_paths: list[str] | None = None,
) -> list[str]:
    """Unified PC save root resolver shared by manual/auto upload, download, and conflict resolution."""
    combined = list(extra_paths or []) + _scan_common_pc_save_paths(game_title, install_dir, steam_appid)
    return list(dict.fromkeys(p for p in combined if p))


async def resolve_game_save_scope(
    game: dict,
    *,
    scanner: SaveScanner | None = None,
    install_base: str | None = None,
    restoring: bool = False,
) -> dict[str, Any]:
    """统一解析单款游戏（模拟器 ROM 或 PC 游戏）的存档路径、ROM 隔离过滤与远端目录 ID。"""
    if not isinstance(game, dict):
        return {"has_rule": False, "paths": [], "cloud_id": "", "rom_path": "", "install_dir": "", "rule_source": "invalid", "reason": "无效游戏条目"}

    game_id = str(game.get("game_id") or "").strip()
    title = str(game.get("title") or game.get("title_zh") or game_id)
    platform = str(game.get("platform") or "").strip().lower()
    game_type = str(game.get("game_type") or "").strip().lower()
    rom_path = str(game.get("rom_path") or "").strip()
    install_dir = str(game.get("install_dir") or "").strip()
    try:
        appid = int(game.get("steam_appid") or 0)
    except (TypeError, ValueError):
        appid = 0

    is_emu = game_type in ("emulator_rom", "emulator_tool", "emulator") or (
        bool(platform) and platform in EMULATOR_SAVE_PATHS and not install_dir
    )
    if is_emu:
        if not platform or platform not in EMULATOR_SAVE_PATHS:
            return {
                "has_rule": False,
                "game_id": game_id,
                "title": title,
                "platform": platform,
                "cloud_id": "",
                "paths": [],
                "rom_path": rom_path,
                "install_dir": "",
                "rule_source": "none",
                "reason": f"未配置的模拟器平台: {platform or 'unknown'}",
            }
        # 始终维持标准路径与便携安装路径的确定性顺序，避免 upload 与 launch/download 根目录键序号翻转
        paths = _get_emu_save_paths(platform, install_base)
        if not restoring and scanner is not None:
            existing = await asyncio.to_thread(scanner.scan_emulator_saves, platform, install_base=install_base)
            paths = list(dict.fromkeys(paths + existing))
        if platform == "ps3":
            paths = [p for p in paths if Path(p).name != "dev_hdd0"]
        elif platform == "psp":
            paths = [p for p in paths if Path(p).name != "PSP"]

        effective_rom = ""
        if rom_path and platform in _ROM_STEM_SAVE_PLATFORMS:
            effective_rom = rom_path
            cloud_id = game_id or platform
            rule_source = "emulator_rom"
        elif rom_path:
            # 序列号/共享记忆卡平台（PSP/3DS/PS2/PS3/Switch）：若按 ROM 名称能命中专属子目录则隔离，否则归并到平台级目录避免漏存
            probe = await asyncio.to_thread(
                _scan_save_files_with_report,
                paths,
                saves_only=True,
                rom_path=rom_path,
            )
            if probe.get("file_count", 0) > 0:
                effective_rom = rom_path
                cloud_id = game_id or platform
                rule_source = "emulator_rom"
            else:
                cloud_id = platform
                rule_source = "emulator_platform"
        else:
            cloud_id = platform
            rule_source = "emulator_platform"

        return {
            "has_rule": bool(paths and cloud_id),
            "game_id": game_id,
            "title": title,
            "platform": platform,
            "cloud_id": cloud_id,
            "paths": paths,
            "rom_path": effective_rom,
            "install_dir": "",
            "rule_source": rule_source,
            "reason": "" if (paths and cloud_id) else "无有效模拟器存档目录",
        }

    # PC 游戏分支：优先 Ludusavi 清单（更精准），无匹配再走受控 compatdata / install saves 路径
    manifest_paths: list[str] = []
    safe_install = install_dir if _is_safe_install_dir(install_dir) else ""
    if scanner is not None:
        try:
            manifest = await scanner.load_manifest()
            entry_name = _find_game_in_manifest(title, appid, safe_install, manifest) if manifest else None
            if entry_name and entry_name in manifest:
                manifest_paths = await asyncio.to_thread(
                    _resolve_save_paths,
                    manifest[entry_name],
                    appid,
                    safe_install,
                    include_missing=restoring,
                )
        except Exception:
            manifest_paths = []

    if manifest_paths:
        return {
            "has_rule": True,
            "game_id": game_id,
            "title": title,
            "platform": platform or "pc",
            "cloud_id": game_id,
            "paths": manifest_paths,
            "rom_path": "",
            "install_dir": safe_install,
            "rule_source": "ludusavi_manifest",
            "reason": "",
        }

    if not safe_install and appid <= 0:
        return {
            "has_rule": False,
            "game_id": game_id,
            "title": title,
            "platform": platform or "pc",
            "cloud_id": game_id,
            "paths": [],
            "rom_path": "",
            "install_dir": "",
            "rule_source": "none",
            "reason": "缺少有效的安装目录或 Steam AppID，已拒绝泛目录同步",
        }

    pc_paths = resolve_pc_save_paths(title, safe_install, appid)
    return {
        "has_rule": bool(pc_paths and game_id),
        "game_id": game_id,
        "title": title,
        "platform": platform or "pc",
        "cloud_id": game_id,
        "paths": pc_paths,
        "rom_path": "",
        "install_dir": safe_install,
        "rule_source": "pc_common_roots" if pc_paths else "none",
        "reason": "" if pc_paths else "未匹配到安全 PC 存档目录",
    }


def preview_game_save_scope(scope: dict[str, Any]) -> dict[str, Any]:
    """预览单款游戏将纳入同步的存档范围、体积及被忽略的无关文件。"""
    paths = scope.get("paths") or []
    rom_path = str(scope.get("rom_path") or "")
    install_dir = str(scope.get("install_dir") or "")
    if not scope.get("has_rule") or not paths:
        return {
            "game_id": scope.get("game_id", ""),
            "title": scope.get("title", ""),
            "has_rule": False,
            "rule_source": scope.get("rule_source", "none"),
            "paths": paths,
            "file_count": 0,
            "total_bytes": 0,
            "skipped_count": 0,
            "skipped": [],
            "files": [],
            "reason": scope.get("reason", "无有效存档规则"),
        }
    report = _scan_save_files_with_report(
        paths,
        saves_only=True,
        install_dir=install_dir,
        rom_path=rom_path,
    )
    return {
        "game_id": scope.get("game_id", ""),
        "title": scope.get("title", ""),
        "platform": scope.get("platform", ""),
        "cloud_id": scope.get("cloud_id", ""),
        "has_rule": True,
        "rule_source": scope.get("rule_source", ""),
        "paths": paths,
        "file_count": report["file_count"],
        "total_bytes": report["total_bytes"],
        "skipped_count": len(report["skipped"]),
        "skipped": report["skipped"][:20],
        "files": list(report["files"].keys())[:50],
        "newest_timestamp": report["newest_timestamp"],
        "reason": "",
    }


def _backup_local_saves(game_id: str, local_paths: list[str], *, rom_path: str = "") -> str:
    """Create a local backup copy before overwriting local saves during conflict resolution."""
    scanned = _scan_save_files(local_paths, saves_only=True, rom_path=rom_path)
    if not scanned:
        return ""
    safe_gid = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(game_id or "game")).strip("_") or "game"
    dest_dir = os.path.join(_state_dir(), "cloud_backups", safe_gid, f"{time.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}")
    os.makedirs(dest_dir, exist_ok=True)
    manifest: dict[str, dict] = {}
    assigned = _assign_root_keys(local_paths)
    key_to_root = {key: root for key, root in assigned}
    for idx, (key, (src_path, md5)) in enumerate(scanned.items()):
        rel_out = key.lstrip("@").replace("/", os.sep)
        dst_path = os.path.join(dest_dir, "files", f"{idx}_{os.path.basename(src_path)}")
        os.makedirs(os.path.dirname(dst_path), exist_ok=True)
        shutil.copy2(src_path, dst_path)
        manifest[key] = {
            "game_id": game_id,
            "source_path": src_path,
            "backup_file": dst_path,
            "md5": md5,
            "root_candidates": key_to_root,
            "rel_hint": rel_out,
        }
    atomic_json(Path(dest_dir) / "backup_manifest.json", manifest)
    return dest_dir


def list_conflict_backups(game_id: str = "") -> list[dict[str, Any]]:
    """列出本地保存的云存档冲突/恢复前备份，供用户随时回滚。"""
    base = Path(_state_dir()) / "cloud_backups"
    if not base.is_dir():
        return []
    safe_filter = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(game_id or "")).strip("_") if game_id else ""
    out: list[dict[str, Any]] = []
    for gdir in sorted(base.iterdir()):
        if not gdir.is_dir():
            continue
        if safe_filter and gdir.name != safe_filter:
            continue
        for bdir in sorted(gdir.iterdir(), reverse=True):
            manifest_path = bdir / "backup_manifest.json"
            if not bdir.is_dir() or not manifest_path.is_file():
                continue
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                if not isinstance(manifest, dict):
                    continue
            except Exception:
                continue
            total_size = 0
            files = []
            for key, info in manifest.items():
                bp = str((info or {}).get("backup_file") or "")
                sz = os.path.getsize(bp) if bp and os.path.isfile(bp) else 0
                total_size += sz
                files.append({"key": key, "source_path": (info or {}).get("source_path", ""), "size_bytes": sz})
            out.append({
                "backup_id": f"{gdir.name}/{bdir.name}",
                "game_key": gdir.name,
                "backup_path": str(bdir),
                "created_at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(manifest_path.stat().st_mtime)),
                "file_count": len(files),
                "size_bytes": total_size,
                "files": files,
            })
    return out


def restore_conflict_backup(backup_path: str, *, before_commit=None) -> dict[str, Any]:
    """将 _backup_local_saves 生成的备份恢复回原始存档槽位（先整批校验后提交）。"""
    bdir = Path(backup_path)
    base_root = (Path(_state_dir()) / "cloud_backups").resolve()
    try:
        resolved_bdir = bdir.resolve()
    except OSError as exc:
        return {"status": "error", "message": f"无效备份路径: {exc}"}
    if resolved_bdir == base_root or os.path.commonpath((str(base_root), str(resolved_bdir))) != str(base_root):
        return {"status": "error", "message": "备份路径不在授权目录内"}
    manifest_path = resolved_bdir / "backup_manifest.json"
    if not manifest_path.is_file():
        return {"status": "error", "message": "找不到 backup_manifest.json"}
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:
        return {"status": "error", "message": f"读取备份清单失败: {exc}"}
    if not isinstance(manifest, dict) or not manifest:
        return {"status": "error", "message": "备份清单为空"}

    plan: list[tuple[str, str, str]] = []
    for key, info in manifest.items():
        if not isinstance(info, dict):
            continue
        src = str(info.get("source_path") or "")
        bak = str(info.get("backup_file") or "")
        expected_md5 = str(info.get("md5") or "").lower()
        if not src or not bak or not os.path.isfile(bak):
            return {"status": "error", "message": f"备份文件缺失: {key}"}
        bak_real = os.path.realpath(bak)
        if os.path.commonpath((str(resolved_bdir), bak_real)) != str(resolved_bdir):
            return {"status": "error", "message": f"备份文件越界: {key}"}
        if expected_md5 and _md5_file(bak_real) != expected_md5:
            return {"status": "error", "message": f"备份校验不通过: {key}"}
        root_candidates = info.get("root_candidates") or {}
        if isinstance(root_candidates, dict) and root_candidates:
            src_real = os.path.realpath(src)
            if not any(
                os.path.commonpath((os.path.realpath(str(cand)), src_real)) == os.path.realpath(str(cand))
                for cand in root_candidates.values() if cand
            ):
                return {"status": "error", "message": f"恢复目标越界: {src}"}
        plan.append((bak_real, src, expected_md5))

    if not plan or len(plan) != len(manifest):
        raise ValueError("备份条目不完整")
    # Stage on the destination volume. Keep originals until the full batch commits.
    with tempfile.TemporaryDirectory(dir=base_root) as scratch:
        prepared = []
        applied = []
        try:
            for i, (bak_real, target, expected_md5) in enumerate(plan):
                os.makedirs(os.path.dirname(target), exist_ok=True)
                old = Path(scratch) / str(i) if os.path.exists(target) else None
                if old is not None:
                    shutil.copy2(target, old)
                fd, tmp = tempfile.mkstemp(dir=os.path.dirname(target), prefix=".dh-restore-")
                os.close(fd)
                prepared.append((tmp, target, old))
                shutil.copyfile(bak_real, tmp)
                if expected_md5 and _md5_file(tmp) != expected_md5:
                    raise ValueError("恢复写入校验失败")
            if before_commit:
                before_commit({str(info.get("game_id") or resolved_bdir.parent.name) for info in manifest.values()})
            for tmp, target, old in prepared:
                os.replace(tmp, target)
                applied.append((target, old))
        except Exception:
            for target, old in reversed(applied):
                if old is None:
                    Path(target).unlink(missing_ok=True)
                else:
                    shutil.copy2(old, target)
            raise
        finally:
            for tmp, _, _ in prepared:
                Path(tmp).unlink(missing_ok=True)
    return {"status": "ok", "restored_files": len(applied), "backup_path": str(resolved_bdir), "message": f"已恢复 {len(applied)} 个备份文件"}


# ═══════════════════════════════════════════════
# 历史记录
# ═══════════════════════════════════════════════

def _load_history() -> dict:
    path = _history_path()
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"records": []}


def _save_history(data: dict):
    path = _history_path()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _append_history(record: dict):
    data = _load_history()
    records: list = data.get("records", [])
    records.insert(0, record)  # 最新的在前
    # 保留最近 200 条
    if len(records) > 200:
        records = records[:200]
    data["records"] = records
    _save_history(data)


def get_history() -> list[dict]:
    """读取同步历史记录（最新的在前）。"""
    data = _load_history()
    return data.get("records", [])


# ═══════════════════════════════════════════════
# HTTP 下载工具
# ═══════════════════════════════════════════════

async def _restore_save_file(url: str, root: str, relative: str, target: str, expected: str) -> int:
    if _contained_save_path(root, relative) != target:
        raise ValueError("Save path changed before restore")
    os.makedirs(os.path.dirname(target), exist_ok=True)
    temporary = target + ".deckharbor.tmp"
    # Reserve the sibling without following links or truncating a different restore.
    os.close(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600))
    try:
        await _download_file(url, temporary)
        if await asyncio.to_thread(_md5_file, temporary) != expected:
            raise ValueError("MD5 mismatch")
        size = os.path.getsize(temporary)
        if _contained_save_path(root, relative) != target:
            raise ValueError("Save path changed during restore")
        os.replace(temporary, target)
        return size
    finally:
        Path(temporary).unlink(missing_ok=True)


async def _download_file(url: str, dest_path: str, *, timeout: float = 300.0):
    """Stream successful HTTP responses to a local staging file."""
    timeout_obj = aiohttp.ClientTimeout(total=timeout)
    connector = aiohttp.TCPConnector(ssl=_ssl_context())
    async with aiohttp.ClientSession(timeout=timeout_obj, connector=connector) as session:
        async with session.get(url) as resp:
            if resp.status != 200:
                raise ValueError(f"云存档下载失败 HTTP {resp.status}")
            fd = os.open(dest_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as file:
                async for chunk in resp.content.iter_chunked(65536):
                    file.write(chunk)
