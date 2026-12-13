"""滚动分卷下载队列、断点续传保护与任务持久化。

解决大体积多卷 PC 游戏（如天翼云盘 5 分钟签名直链过期、IPv6/TLS 握手失败、
插件重启丢状态导致 aria2.session 被清空、重试误删有效 .aria2 分片）问题：
  - DownloadTaskStore: 任务状态脱敏原子持久化 + 重启后安全降级为 paused
  - should_preserve_partial: 校验有效 .aria2 断点文件（只读，不删除）
  - is_refreshable_aria2_error: 识别可刷新直链恢复的 aria2 错误码/错误信息
  - build_file_items / target_disk_path: 标准化多文件清单与安全落盘路径解析
  - RollingDownloadCoordinator: 按需滚动派发 + 自动刷新过期直链 + 并发锁防重入
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import os
import re
import threading
import time
from enum import Enum
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlsplit

from library_state import atomic_json

_LOGGER = logging.getLogger("NewFreedeck")

# ── 常量 ──────────────────────────────────

_TERMINAL_TASK_STATUSES = frozenset({"complete", "failed", "cancelled", "canceled"})
_STALE_ACTIVE_STATUSES = frozenset({"downloading", "pending", "resolving"})
_TERMINAL_ITEM_STATUSES = frozenset({"complete", "failed", "cancelled", "canceled"})

_REFRESHABLE_ERROR_CODES = frozenset({"1", "2", "3", "6", "19", "22", "24"})
_REFRESHABLE_ERROR_PATTERNS = (
    "ssl",
    "tls",
    "protocol error",
    "403",
    "410",
    "expired",
    "timeout",
    "timed out",
    "reset",
    "connection",
)

_SENSITIVE_KEY_TOKENS = (
    "cookie",
    "token",
    "authorization",
    "secret",
)
_SENSITIVE_HEADER_PREFIXES = (
    "cookie:",
    "authorization:",
    "accesstoken:",
    "x-auth-token:",
)
_URL_CREDENTIAL_PARAM_RE = re.compile(
    r"(?i)(^|[?&;\s])(access_token|refresh_token|session_key|sessionkey|session_secret|bduss|stoken|authorization)=([^&\s\"'<>]+)"
)
_URL_SECRET_PARAM_RE = re.compile(
    r"(?i)(?:(^|[?&;\s])(access_token|refresh_token|session_key|sessionkey|session_secret|signature|x-amz-signature|x-amz-security-token|sig|sign|bduss|stoken|token|secret|password|passcode|pwd|authorization)|(^|[?&;])(p))=([^&\s\"'<>]+)"
)
_HEADER_SECRET_RE = re.compile(
    r"(?i)(^|[\r\n\s,(])(cookie|authorization|accesstoken|x-auth-token)\s*:\s*([^\r\n]+)"
)
_URL_USERINFO_RE = re.compile(r"(https?://)([^\s/@:]+):([^\s/@]+)@")
_RESUME_URL_KEYS = {"share_url", "share_id", "file_id"}
_IPC_MASKED_KEYS = {"archive_password", "archive_passwords", "access_code"}
_PERMANENT_HTTP_STATUS_RE = re.compile(r"(?:status\s*=\s*|http[/ ]?\s*)(?:400|404|416|451)\b", re.I)


# ── 工具函数 ──────────────────────────────


def _uri_origin(uri: str) -> str:
    try:
        parts = urlsplit(str(uri or "").strip())
        if not parts.scheme or not parts.hostname:
            return ""
        port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
        return f"{parts.scheme.lower()}://{parts.hostname.lower()}:{port}"
    except ValueError:
        return ""


def _redact_secret_match(m: re.Match) -> str:
    prefix = m.group(1) if m.group(2) else (m.group(3) or "")
    key = m.group(2) or m.group(4) or ""
    return f"{prefix}{key}=[REDACTED]"


def redact_url_credentials(value: str) -> str:
    """仅剥离 URL 用户凭据与 OAuth/会话参数，保留断点续传所需的签名参数。"""
    text = str(value or "")
    if not text:
        return text
    text = _URL_USERINFO_RE.sub(r"\1[REDACTED]@", text)
    text = _URL_CREDENTIAL_PARAM_RE.sub(r"\1\2=[REDACTED]", text)
    text = _HEADER_SECRET_RE.sub(r"\1\2: [REDACTED]", text)
    return text


def redact_text(value: str) -> str:
    """脱敏字符串和 URL 中的凭据、签名与 Token。"""
    text = redact_url_credentials(value)
    if not text:
        return text
    return _URL_SECRET_PARAM_RE.sub(_redact_secret_match, text)

def _is_sensitive_key(key: str) -> bool:
    lowered = str(key or "").strip().lower()
    if not lowered:
        return False
    return any(tok in lowered for tok in _SENSITIVE_KEY_TOKENS)


def _is_sensitive_header_line(value: str) -> bool:
    lowered = str(value or "").strip().lower()
    return any(lowered.startswith(prefix) for prefix in _SENSITIVE_HEADER_PREFIXES)


def _sanitize_value(value: Any, *, key: str = "", preserve_resume_urls: bool = False) -> Any:
    if isinstance(value, str):
        if preserve_resume_urls and key in _RESUME_URL_KEYS:
            return redact_url_credentials(value)
        if not preserve_resume_urls and key in _IPC_MASKED_KEYS and value.strip():
            return "[REDACTED]"
        return redact_text(value)
    if value is None or isinstance(value, (int, float, bool)):
        return value
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, dict):
        cleaned: Dict[str, Any] = {}
        for raw_k, raw_v in value.items():
            k = str(raw_k)
            if k.startswith("_") or _is_sensitive_key(k):
                continue
            sanitized = _sanitize_value(raw_v, key=k.lower(), preserve_resume_urls=preserve_resume_urls)
            if sanitized is _UNSERIALIZABLE:
                continue
            cleaned[k] = sanitized
        return cleaned
    if isinstance(value, (list, tuple)):
        items = []
        for elem in value:
            if isinstance(elem, str) and _is_sensitive_header_line(elem):
                continue
            sanitized = _sanitize_value(elem, key=key, preserve_resume_urls=preserve_resume_urls)
            if sanitized is _UNSERIALIZABLE:
                continue
            items.append(sanitized)
        return items
    return _UNSERIALIZABLE


class _UnserializableSentinel:
    pass


_UNSERIALIZABLE = _UnserializableSentinel()


def sanitize_task(task: dict, *, preserve_resume_urls: bool = False) -> dict:
    """深拷贝并剥离任务字典中的 Cookie/Token/Secret；对持久化的续传链接保留签名参数。"""
    if not isinstance(task, dict):
        return {}
    result = _sanitize_value(task, preserve_resume_urls=preserve_resume_urls)
    return result if isinstance(result, dict) else {}


def should_preserve_partial(file_path: str, expected_size: int) -> bool:
    """判断磁盘上是否存在可安全续传的 aria2 未完成分片。

    仅在以下条件全部满足时返回 True（只读检查，永不删除任何文件）：
      1. file_path + '.aria2' 控制文件存在且非空 (> 0 bytes)
      2. file_path 数据文件存在
      3. expected_size <= 0 或 os.path.getsize(file_path) <= expected_size
    """
    if not file_path:
        return False
    path_str = str(file_path)
    ctrl_path = f"{path_str}.aria2"
    try:
        if not os.path.isfile(ctrl_path) or not os.path.isfile(path_str):
            return False
        if os.path.getsize(ctrl_path) <= 0:
            return False
        expected = int(expected_size or 0)
        if expected > 0 and os.path.getsize(path_str) > expected:
            return False
        return True
    except (OSError, TypeError, ValueError):
        return False


def _inspect_tianyi_400_detail(uri: str) -> str:
    """天翼 CDN 对无效/冻结分享在 HEAD 时不返回 XML 体；用超短 Range GET 获取真实错误码。"""
    fallback = "天翼云盘下载源拒绝请求（HTTP 400，分享可能已被冻结或失效），请更换其他来源"
    try:
        host = (urlsplit(uri).hostname or "").lower()
    except ValueError:
        return fallback
    if not (host == "cloud.189.cn" or host.endswith(".cloud.189.cn")):
        return "下载源拒绝请求（HTTP 400），资源链接可能已失效"
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen
    try:
        req = Request(uri, method="GET", headers={"User-Agent": "Mozilla/5.0", "Range": "bytes=0-0"})
        with urlopen(req, timeout=3.0):
            return fallback
    except HTTPError as exc:
        try:
            body = exc.read(2048).decode("utf-8", "replace")
        except Exception:
            body = ""
        finally:
            exc.close()
        if "userstatusfreezed" in body.lower():
            return "天翼云盘分享者账号已被冻结（UserStatusFreezed），该分享资源暂时无法下载，请更换其他来源"
        return fallback
    except Exception:
        return fallback


def is_refreshable_aria2_error(status_dict: dict) -> bool:
    """判断 aria2 错误状态是否属于直链过期/网络握手类可刷新恢复错误。"""
    if not isinstance(status_dict, dict):
        return False
    error_code = str(status_dict.get("errorCode", "") or "").strip()
    error_message = str(status_dict.get("errorMessage", "") or "").lower()
    if error_message and (
        "userstatusfreezed" in error_message
        or _PERMANENT_HTTP_STATUS_RE.search(error_message)
    ):
        return False
    if error_code in _REFRESHABLE_ERROR_CODES:
        return True
    if not error_message:
        return False
    return any(pattern in error_message for pattern in _REFRESHABLE_ERROR_PATTERNS)


def _get_field(entry: Any, *names: str, default: Any = "") -> Any:
    if isinstance(entry, dict):
        for name in names:
            if name in entry and entry[name] is not None:
                return entry[name]
        return default
    for name in names:
        val = getattr(entry, name, None)
        if val is not None:
            return val
    return default


def _normalize_provider(value: Any) -> str:
    if isinstance(value, Enum):
        return str(value.value or "").strip()
    return str(value or "").strip()


def build_file_items(
    files: Iterable[Any],
    *,
    provider_id: str,
    share_id: str,
    share_url: str,
    access_code: str = "",
) -> List[dict]:
    """将 CloudFileTarget / ShareFile / dict 列表规范化为滚动队列文件项。"""
    default_provider = _normalize_provider(provider_id)
    default_share_id = str(share_id or "").strip()
    default_share_url = str(share_url or "").strip()
    default_access_code = str(access_code or "").strip()

    items: List[dict] = []
    for entry in files or ():
        if bool(_get_field(entry, "is_directory", "is_dir", default=False)):
            continue
        name = str(_get_field(entry, "name", "file_name", default="") or "").strip()
        if not name:
            continue

        file_id = str(_get_field(entry, "file_id", "id", default="") or "").strip()
        item_share_id = str(_get_field(entry, "share_id", default="") or "").strip() or default_share_id
        item_share_url = str(_get_field(entry, "share_url", default="") or "").strip() or default_share_url
        item_access_code = str(_get_field(entry, "access_code", default="") or "").strip() or default_access_code
        item_provider = (
            _normalize_provider(_get_field(entry, "provider", "provider_id", default=""))
            or default_provider
        )

        has_rel_dir = (
            ("rel_dir" in entry) if isinstance(entry, dict) else hasattr(entry, "rel_dir")
        )
        if has_rel_dir:
            rel_dir = str(_get_field(entry, "rel_dir", default="") or "").strip()
        else:
            raw_path = str(_get_field(entry, "path", default="") or "").strip()
            norm_path = raw_path.replace("\\", "/").lstrip("/")
            if norm_path and "/" in norm_path:
                parent, tail = norm_path.rsplit("/", 1)
                rel_dir = parent if tail == name else norm_path
            else:
                rel_dir = ""

        raw_size = _get_field(entry, "size_bytes", "file_size", "size", default=0)
        try:
            size_bytes = max(0, int(raw_size or 0))
        except (TypeError, ValueError):
            size_bytes = 0

        items.append({
            "file_id": file_id,
            "share_id": item_share_id,
            "share_url": item_share_url,
            "access_code": item_access_code,
            "provider": item_provider,
            "name": name,
            "rel_dir": rel_dir,
            "size_bytes": size_bytes,
            "gid": "",
            "status": "pending",
            "refresh_attempts": 0,
            "fetched_at": 0.0,
            "completed_bytes": 0,
            "last_error": "",
        })
    return items


def target_disk_path(download_dir: str, item: dict) -> Tuple[str, str]:
    """将 item 的 rel_dir 与 name 安全解析到 download_dir 内，返回 (dest_dir, basename)。"""
    if not download_dir or not str(download_dir).strip():
        raise ValueError("download_dir 不能为空")
    if not isinstance(item, dict):
        raise ValueError("item 必须为字典")

    basename = str(item.get("name", "") or "").strip()
    if (
        not basename
        or basename in (".", "..")
        or "/" in basename
        or "\\" in basename
        or "\x00" in basename
    ):
        raise ValueError(f"非法文件名: {basename!r}")

    base_abs = os.path.normpath(os.path.abspath(str(download_dir)))
    base_real = os.path.realpath(base_abs)

    rel_dir = str(item.get("rel_dir", "") or "").strip()
    if not rel_dir:
        return base_abs, basename

    if "\x00" in rel_dir:
        raise ValueError("rel_dir 包含非法空字符")
    if "\\" in rel_dir:
        raise ValueError(f"rel_dir 不允许反斜杠路径: {rel_dir!r}")
    if rel_dir.startswith("/") or os.path.isabs(rel_dir):
        raise ValueError(f"rel_dir 不允许绝对路径: {rel_dir!r}")
    if len(rel_dir) >= 2 and rel_dir[1] == ":":
        raise ValueError(f"rel_dir 不允许盘符路径: {rel_dir!r}")

    parts: List[str] = []
    for seg in rel_dir.split("/"):
        if seg == "..":
            raise ValueError(f"rel_dir 不允许路径穿越: {rel_dir!r}")
        if seg in ("", "."):
            continue
        parts.append(seg)

    dest_abs = os.path.normpath(os.path.join(base_abs, *parts)) if parts else base_abs
    if os.path.commonpath([base_abs, dest_abs]) != base_abs:
        raise ValueError(f"rel_dir 超出下载目录范围: {rel_dir!r}")

    dest_real = os.path.realpath(dest_abs)
    if os.path.commonpath([base_real, dest_real]) != base_real:
        raise ValueError(f"rel_dir 符号链接超出下载目录范围: {rel_dir!r}")

    return dest_abs, basename


def extract_active_gids(tasks: Dict[str, dict] | Iterable[dict] | None) -> set[str]:
    """从任务集合中提取所有非终态、可续传的 aria2 GID 集合。"""
    gids: set[str] = set()
    if not tasks:
        return gids
    iterable = tasks.values() if isinstance(tasks, dict) else tasks
    for task in iterable:
        if not isinstance(task, dict):
            continue
        status = str(task.get("status", "") or "").strip().lower()
        if status in _TERMINAL_TASK_STATUSES:
            continue
        file_items = task.get("file_items")
        if isinstance(file_items, list) and file_items:
            for item in file_items:
                if not isinstance(item, dict):
                    continue
                item_status = str(item.get("status", "") or "").strip().lower()
                if item_status in _TERMINAL_ITEM_STATUSES:
                    continue
                gid = str(item.get("gid", "") or "").strip()
                if gid:
                    gids.add(gid)
        else:
            raw_gids = task.get("gids")
            if isinstance(raw_gids, list):
                for gid in raw_gids:
                    gid_s = str(gid or "").strip()
                    if gid_s:
                        gids.add(gid_s)
            single_gid = str(task.get("gid", "") or "").strip()
            if single_gid:
                gids.add(single_gid)
    return gids


# ── 任务持久化存储 ─────────────────────────

def extract_paused_gids(tasks: Dict[str, dict] | List[dict]) -> set[str]:
    """提取处于 paused 状态且需要在重启对账时立即暂停的 aria2 gid。"""
    gids: set[str] = set()
    entries: Iterable[dict]
    if isinstance(tasks, dict):
        entries = tasks.values()
    elif isinstance(tasks, list):
        entries = tasks
    else:
        return gids

    for task in entries:
        if not isinstance(task, dict):
            continue
        task_status = str(task.get("status", "") or "").strip().lower()
        if task_status != "paused":
            continue
        raw_gid = str(task.get("gid", "") or "").strip()
        if raw_gid:
            gids.add(raw_gid)
        for gid in task.get("gids") or ():
            g = str(gid or "").strip()
            if g:
                gids.add(g)
        for item in task.get("file_items") or ():
            if not isinstance(item, dict):
                continue
            item_status = str(item.get("status", "") or "").strip().lower()
            if item_status in _TERMINAL_ITEM_STATUSES:
                continue
            g = str(item.get("gid", "") or "").strip()
            if g:
                gids.add(g)
    return gids


class DownloadTaskStore:
    """持久化下载任务状态（脱敏写入，重启后将未完成任务标记为可续传 paused）。"""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._last_seq = -1

    def save(self, tasks: Dict[str, dict] | List[dict], *, seq: Optional[int] = None) -> None:
        with self._lock:
            if seq is not None and int(seq) < self._last_seq:
                return
            normalized: Dict[str, dict] = {}
            if isinstance(tasks, dict):
                items_snapshot = list(tasks.items())
                for tid, task in items_snapshot:
                    if not isinstance(task, dict):
                        continue
                    sanitized = sanitize_task(dict(task), preserve_resume_urls=True)
                    key = str(sanitized.get("task_id") or tid).strip()
                    if key:
                        sanitized["task_id"] = key
                        normalized[key] = sanitized
            elif isinstance(tasks, list):
                items_snapshot = list(tasks)
                for task in items_snapshot:
                    if not isinstance(task, dict):
                        continue
                    sanitized = sanitize_task(dict(task), preserve_resume_urls=True)
                    key = str(sanitized.get("task_id") or "").strip()
                    if key:
                        normalized[key] = sanitized

            if seq is not None:
                self._last_seq = int(seq)
            else:
                self._last_seq += 1

            payload = {
                "version": 1,
                "tasks": normalized,
            }
            atomic_json(self.path, payload)

    def load(self) -> Dict[str, dict]:
        with self._lock:
            if not self.path.exists():
                return {}
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception as exc:
                _LOGGER.warning("DownloadTaskStore: failed to read %s: %s", self.path, exc)
                return {}

        if isinstance(raw, dict) and isinstance(raw.get("tasks"), dict):
            raw_tasks = raw["tasks"]
        elif isinstance(raw, dict):
            raw_tasks = raw
        elif isinstance(raw, list):
            raw_tasks = {
                str(t.get("task_id", "")): t
                for t in raw
                if isinstance(t, dict) and t.get("task_id")
            }
        else:
            return {}

        loaded: Dict[str, dict] = {}
        for tid, entry in raw_tasks.items():
            if not isinstance(entry, dict):
                continue
            task = sanitize_task(entry, preserve_resume_urls=True)
            key = str(task.get("task_id") or tid).strip()
            if not key:
                continue
            task["task_id"] = key

            status = str(task.get("status", "") or "").strip().lower()
            if status in _STALE_ACTIVE_STATUSES:
                task["status"] = "paused"
                task["speed"] = 0
                task["resumable_on_restart"] = True
                if "error" not in task:
                    task["error"] = ""
                self._pause_active_file_items(task)
            elif status == "paused":
                task["speed"] = 0
                task["resumable_on_restart"] = True
                if "error" not in task:
                    task["error"] = ""
                self._pause_active_file_items(task)
            elif status in _TERMINAL_TASK_STATUSES:
                task["speed"] = 0
                task.pop("resumable_on_restart", None)

            ext_st = str(task.get("extract_status", "") or "").strip().lower()
            if ext_st in ("queued", "running"):
                task["extract_status"] = "failed"
                if not task.get("extract_error"):
                    task["extract_error"] = "插件重启导致解压中断，请重试或取消任务"
            imp_st = str(task.get("import_status", "") or "").strip().lower()
            if imp_st in ("discovering", "need_shortcut", "importing", "applying"):
                task["import_status"] = "failed"
                if not task.get("import_error"):
                    task["import_error"] = "插件重启导致导入中断，请重试或取消任务"

            loaded[key] = task
        return loaded

    def extract_active_gids(self, tasks: Optional[Dict[str, dict]] = None) -> set[str]:
        target = self.load() if tasks is None else tasks
        return extract_active_gids(target)

    def extract_paused_gids(self, tasks: Optional[Dict[str, dict]] = None) -> set[str]:
        target = self.load() if tasks is None else tasks
        return extract_paused_gids(target)

    @staticmethod
    def _pause_active_file_items(task: dict) -> None:
        file_items = task.get("file_items")
        if not isinstance(file_items, list):
            return
        for item in file_items:
            if not isinstance(item, dict):
                continue
            st = str(item.get("status", "") or "").strip().lower()
            if st in ("active", "resolving"):
                item["status"] = "paused"


# ── 滚动下载协调器 ─────────────────────────

def _unwrap_link_result(raw_link: Any) -> Tuple[str, str, Any]:
    """兼容 link_fetcher 返回 str / DirectLink / dict。"""
    if isinstance(raw_link, str):
        return raw_link.strip(), "", None
    if isinstance(raw_link, dict):
        url = str(raw_link.get("url", "") or "").strip()
        cookie = str(raw_link.get("cookie", "") or "").strip()
        headers = raw_link.get("headers")
        return url, cookie, headers
    url = str(getattr(raw_link, "url", "") or "").strip()
    cookie = str(getattr(raw_link, "cookie", "") or "").strip()
    headers = getattr(raw_link, "headers", None)
    return url, cookie, headers


def _extract_aria2_uris(status_dict: dict) -> List[str]:
    uris: List[str] = []
    seen: set[str] = set()
    files = status_dict.get("files") if isinstance(status_dict, dict) else None
    if not isinstance(files, list):
        return uris
    for entry in files:
        if not isinstance(entry, dict):
            continue
        for uri_obj in entry.get("uris") or []:
            if isinstance(uri_obj, dict):
                uri = str(uri_obj.get("uri", "") or "").strip()
            elif isinstance(uri_obj, str):
                uri = uri_obj.strip()
            else:
                uri = ""
            if uri and uri not in seen:
                seen.add(uri)
                uris.append(uri)
    return uris


def _is_not_found_error(exc: Exception) -> bool:
    msg = str(exc).lower()
    return "not found" in msg or "no download result" in msg


class RollingDownloadCoordinator:
    """管理多文件任务的滚动批量派发、过期直链自动刷新与断点续传。"""

    def __init__(self) -> None:
        self._locks: Dict[str, asyncio.Lock] = {}

    def lock_for(self, task: dict | str) -> asyncio.Lock:
        if isinstance(task, dict):
            key = str(task.get("task_id") or id(task))
        else:
            key = str(task)
        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    def _get_lock(self, task: dict) -> asyncio.Lock:
        return self.lock_for(task)

    def cleanup_task(self, task_id: str) -> None:
        self._locks.pop(str(task_id or ""), None)

    @staticmethod
    def _prepare_item_disk(dest_dir: str, basename: str, item: dict) -> str:
        """准备落盘路径：保留有效 .aria2 分片，仅清理损坏/超长残留文件。"""
        os.makedirs(dest_dir, exist_ok=True)
        file_path = os.path.join(dest_dir, basename)
        ctrl_path = f"{file_path}.aria2"
        expected_size = int(item.get("size_bytes", 0) or 0)

        if should_preserve_partial(file_path, expected_size):
            return file_path

        # 仅清理无效/损坏的 .aria2 控制文件；绝不提前删除已有的数据文件（aria2 会自行断点覆盖）。
        if os.path.exists(ctrl_path):
            try:
                os.remove(ctrl_path)
            except OSError as exc:
                _LOGGER.warning("failed to remove invalid .aria2 file %s: %s", ctrl_path, exc)

        return file_path

    @staticmethod
    async def _add_uri(
        rpc: Any,
        url: str,
        dest_dir: str,
        basename: str,
        *,
        cookie: str = "",
        headers: Any = None,
    ) -> str:
        kwargs: Dict[str, Any] = {
            "uri": url,
            "dir_": dest_dir,
            "out": basename,
        }
        if cookie:
            kwargs["cookie"] = cookie
        if headers:
            kwargs["headers"] = headers
        gid = await rpc.add_uri(**kwargs)
        gid_str = str(gid or "").strip()
        if not gid_str:
            raise RuntimeError("aria2.addUri 返回空 gid")
        return gid_str

    @staticmethod
    async def _safe_remove_result(rpc: Any, gid: str) -> None:
        if not gid:
            return
        remove_result = getattr(rpc, "remove_result", None)
        if callable(remove_result):
            try:
                await remove_result(gid)
            except Exception as exc:
                if not _is_not_found_error(exc):
                    _LOGGER.warning("remove_result(%s) failed: %s", gid, exc)

    @staticmethod
    async def _safe_force_remove(rpc: Any, gid: str, *, strict: bool = False) -> None:
        if not gid:
            return
        remove_fn = getattr(rpc, "remove", None)
        if callable(remove_fn):
            try:
                await remove_fn(gid)
            except Exception as exc:
                if _is_not_found_error(exc):
                    return
                if strict:
                    raise RuntimeError(f"移除旧下载句柄失败：{exc}") from exc
                _LOGGER.warning("remove(%s) failed: %s", gid, exc)

    @staticmethod
    async def _pause_active_items(items: List[dict], rpc: Any) -> None:
        pause_fn = getattr(rpc, "pause", None)
        for item in items:
            if not isinstance(item, dict):
                continue
            if str(item.get("status", "") or "").lower() != "active":
                continue
            gid = str(item.get("gid", "") or "").strip()
            if gid and callable(pause_fn):
                try:
                    await pause_fn(gid)
                except Exception as exc:
                    if not _is_not_found_error(exc):
                        _LOGGER.warning("pause(%s) during sibling failure failed: %s", gid, exc)
            item["status"] = "paused"

    @staticmethod
    def _sync_task_summary(task: dict, *, total_speed: int = 0) -> None:
        items: List[dict] = task.get("file_items") or []
        active_gids: List[str] = []
        pending_count = 0
        active_file = ""
        paused_file = ""
        total_bytes = 0
        completed_bytes = 0

        for item in items:
            st = str(item.get("status", "") or "").lower()
            gid = str(item.get("gid", "") or "").strip()
            size = int(item.get("size_bytes", 0) or 0)
            comp = int(item.get("completed_bytes", 0) or 0)

            if st == "complete":
                if size > 0:
                    comp = max(comp, size)
                    size = max(size, comp)
                elif comp > 0:
                    size = comp
                item["completed_bytes"] = comp
            elif st == "active":
                if gid:
                    active_gids.append(gid)
                if not active_file:
                    active_file = str(item.get("name", "") or "")
            elif st == "paused":
                if gid:
                    active_gids.append(gid)
                if not paused_file:
                    paused_file = str(item.get("name", "") or "")
            elif st == "pending":
                pending_count += 1

            effective_size = max(size, comp)
            total_bytes += effective_size
            completed_bytes += min(comp, effective_size) if effective_size > 0 else comp

        task["gids"] = active_gids
        task["gid"] = active_gids[0] if active_gids else ""
        task["pending_count"] = pending_count
        task["active_file"] = active_file or paused_file

        if total_bytes > 0:
            task["total"] = total_bytes
            task["progress"] = round(min(100.0, completed_bytes * 100.0 / total_bytes), 1)
        else:
            task.setdefault("total", 0)
            task["progress"] = 0.0
        task["completed"] = completed_bytes
        task["speed"] = int(total_speed or 0)

    async def _dispatch_pending(
        self,
        task: dict,
        rpc: Any,
        link_fetcher: Callable[..., Awaitable[Any]],
        download_dir: str,
        *,
        max_active_files: int = 2,
        max_refreshes_per_file: Optional[int] = None,
        skip_indices: Optional[set[int]] = None,
        raise_on_first_failure: bool = False,
        dispatched_out: Optional[List[Tuple[int, str]]] = None,
    ) -> List[str]:
        """按并发槽位从未派发的 pending 文件中拉取直链并加入 aria2。"""
        items: List[dict] = task.get("file_items") or []
        limit = max(1, int(max_active_files or 1))
        active_count = sum(1 for it in items if str(it.get("status", "")).lower() == "active")
        slots = max(0, limit - active_count)
        errors: List[str] = []
        skipped = skip_indices or set()

        for idx, item in enumerate(items):
            if slots <= 0:
                break
            if idx in skipped:
                continue
            if str(item.get("status", "")).lower() != "pending":
                continue

            dest_dir, basename = target_disk_path(download_dir, item)
            try:
                raw_link = await link_fetcher(item, refresh=False)
                url, cookie, headers = _unwrap_link_result(raw_link)
                if not url:
                    raise RuntimeError("获取直链返回空地址")
                self._prepare_item_disk(dest_dir, basename, item)
                gid = await self._add_uri(
                    rpc, url, dest_dir, basename, cookie=cookie, headers=headers,
                )
            except Exception as exc:
                item["last_error"] = str(exc)
                if raise_on_first_failure and active_count == 0:
                    raise
                if max_refreshes_per_file is not None:
                    item["refresh_attempts"] = int(item.get("refresh_attempts", 0)) + 1
                    if item["refresh_attempts"] >= int(max_refreshes_per_file):
                        item["status"] = "failed"
                        errors.append(
                            f"文件 {item.get('name', '')} 获取直链失败（已重试 {item['refresh_attempts']} 次）：{exc}"
                        )
                else:
                    errors.append(f"文件 {item.get('name', '')} 派发失败：{exc}")
                continue

            item["gid"] = gid
            item["gid_has_auth"] = bool(cookie or headers)
            item["status"] = "active"
            item["fetched_at"] = time.time()
            item["last_error"] = ""
            if dispatched_out is not None:
                dispatched_out.append((idx, gid))
            active_count += 1
            slots -= 1

        return errors

    async def start_task(
        self,
        task: dict,
        rpc: Any,
        link_fetcher: Callable[..., Awaitable[Any]],
        download_dir: str,
        *,
        max_active_files: int = 2,
    ) -> None:
        """启动滚动队列任务：只为首批 min(max_active_files, len(items)) 个文件获取直链。"""
        async with self._get_lock(task):
            if str(task.get("status", "") or "").lower() in ("cancelled", "canceled"):
                return
            items: List[dict] = task.get("file_items") or []
            if not items:
                raise ValueError("下载任务缺少 file_items")

            started_entries: List[Tuple[int, str]] = []
            try:
                await self._dispatch_pending(
                    task,
                    rpc,
                    link_fetcher,
                    download_dir,
                    max_active_files=max_active_files,
                    raise_on_first_failure=True,
                    dispatched_out=started_entries,
                )
            except Exception:
                for _, sgid in reversed(started_entries):
                    await self._safe_force_remove(rpc, sgid)
                    await self._safe_remove_result(rpc, sgid)
                raise

            task["status"] = "downloading"
            task["error"] = ""
            task["resumable_on_restart"] = False
            self._sync_task_summary(task, total_speed=0)

    async def poll_task(
        self,
        task: dict,
        rpc: Any,
        link_fetcher: Callable[..., Awaitable[Any]],
        download_dir: str,
        *,
        max_active_files: int = 2,
        max_refreshes_per_file: int = 3,
    ) -> bool:
        """轮询滚动队列任务状态；无 file_items 的旧任务立即返回 False。"""
        if not isinstance(task, dict) or not task.get("file_items"):
            return False

        async with self._get_lock(task):
            items: List[dict] = task.get("file_items") or []
            if not items:
                return False

            current_status = str(task.get("status", "") or "").lower()
            if current_status in _TERMINAL_TASK_STATUSES:
                return True
            if current_status == "paused":
                self._sync_task_summary(task, total_speed=0)
                return True

            total_speed = 0
            failed_errors: List[str] = []
            deferred_indices: set[int] = set()

            for idx, item in enumerate(items):
                if str(item.get("status", "")).lower() != "active":
                    continue
                gid = str(item.get("gid", "") or "").strip()
                if not gid:
                    item["status"] = "pending"
                    continue

                try:
                    status = await rpc.tell_status(gid)
                except Exception as exc:
                    if _is_not_found_error(exc):
                        status = {
                            "status": "error",
                            "errorCode": "1",
                            "errorMessage": str(exc),
                        }
                    else:
                        task["error"] = str(exc)
                        self._sync_task_summary(task, total_speed=total_speed)
                        return True

                st = str(status.get("status", "") or "").lower()
                t_len = int(status.get("totalLength", 0) or 0)
                c_len = int(status.get("completedLength", 0) or 0)
                spd = int(status.get("downloadSpeed", 0) or 0)

                if t_len > 0 and int(item.get("size_bytes", 0) or 0) <= 0:
                    item["size_bytes"] = t_len
                if c_len > 0:
                    item["completed_bytes"] = max(c_len, int(item.get("completed_bytes", 0) or 0)) if st != "active" else c_len

                if st == "complete":
                    item["status"] = "complete"
                    item["last_error"] = ""
                    final_size = max(t_len, c_len, int(item.get("size_bytes", 0) or 0))
                    if final_size > 0:
                        item["size_bytes"] = final_size
                        item["completed_bytes"] = final_size
                elif st in ("active", "waiting"):
                    total_speed += spd
                elif st == "paused":
                    item["status"] = "paused"
                elif st in ("error", "removed"):
                    err_msg = str(status.get("errorMessage", "") or "").strip()
                    err_code = str(status.get("errorCode", "") or "").strip()
                    detail = err_msg or (f"错误码 {err_code}" if err_code else st)
                    if err_code and err_msg and err_code not in err_msg:
                        detail = f"{err_msg} (code={err_code})"
                    if st == "error" and err_code == "22" and re.search(r"status\s*=\s*400\b", err_msg, re.I):
                        failed_uris = _extract_aria2_uris(status)
                        if failed_uris:
                            detail = await asyncio.to_thread(_inspect_tianyi_400_detail, failed_uris[0])
                        else:
                            detail = "下载源拒绝请求（HTTP 400），分享资源可能已冻结或失效，请更换来源"
                    item["last_error"] = detail

                    attempts = int(item.get("refresh_attempts", 0) or 0)
                    can_refresh = (
                        st == "error"
                        and is_refreshable_aria2_error(status)
                        and attempts < int(max_refreshes_per_file)
                    )
                    if can_refresh:
                        item["refresh_attempts"] = attempts + 1
                        await self._safe_remove_result(rpc, gid)
                        dest_dir, basename = target_disk_path(download_dir, item)
                        os.makedirs(dest_dir, exist_ok=True)
                        # 不删除有效 .aria2 分片，直接以新直链续传
                        try:
                            raw_link = await link_fetcher(item, refresh=True)
                            url, cookie, headers = _unwrap_link_result(raw_link)
                            if not url:
                                raise RuntimeError("刷新直链返回空地址")
                            new_gid = await self._add_uri(
                                rpc, url, dest_dir, basename, cookie=cookie, headers=headers,
                            )
                            item["gid"] = new_gid
                            item["gid_has_auth"] = bool(cookie or headers)
                            item["status"] = "active"
                            item["fetched_at"] = time.time()
                            item["last_error"] = ""
                        except Exception as refresh_exc:
                            item["gid"] = ""
                            item["last_error"] = str(refresh_exc)
                            if int(item["refresh_attempts"]) >= int(max_refreshes_per_file):
                                item["status"] = "failed"
                                failed_errors.append(
                                    f"文件 {item.get('name', '')} 刷新直链 {item['refresh_attempts']}/{max_refreshes_per_file} 次后仍失败：{refresh_exc}"
                                )
                            else:
                                item["status"] = "pending"
                                deferred_indices.add(idx)
                    else:
                        # 永久错误或刷新次数耗尽：不删除分片文件，标记失败
                        item["status"] = "failed"
                        if st == "error" and is_refreshable_aria2_error(status):
                            failed_errors.append(
                                f"文件 {item.get('name', '')} 直链刷新重试 {attempts}/{max_refreshes_per_file} 次已耗尽：{detail}"
                            )
                        else:
                            failed_errors.append(
                                f"文件 {item.get('name', '')} 下载失败：{detail}"
                            )

            if any(str(it.get("status", "")).lower() == "failed" for it in items):
                await self._pause_active_items(items, rpc)
                task["status"] = "failed"
                task["error"] = "；".join(e for e in failed_errors if e) or task.get("error") or "下载失败"
                self._sync_task_summary(task, total_speed=0)
                return True

            if all(str(it.get("status", "")).lower() == "complete" for it in items):
                task["status"] = "complete"
                task["error"] = ""
                self._sync_task_summary(task, total_speed=0)
                task["progress"] = 100.0
                task["speed"] = 0
                return True

            dispatch_errors = await self._dispatch_pending(
                task,
                rpc,
                link_fetcher,
                download_dir,
                max_active_files=max_active_files,
                max_refreshes_per_file=max_refreshes_per_file,
                skip_indices=deferred_indices,
            )
            if dispatch_errors or any(str(it.get("status", "")).lower() == "failed" for it in items):
                await self._pause_active_items(items, rpc)
                task["status"] = "failed"
                task["error"] = "；".join(dispatch_errors) or task.get("error") or "下载失败"
                self._sync_task_summary(task, total_speed=0)
                return True

            self._sync_task_summary(task, total_speed=total_speed)
            task["status"] = "downloading"
            task["error"] = ""
            return True

    async def resume_task(
        self,
        task: dict,
        rpc: Any,
        link_fetcher: Callable[..., Awaitable[Any]],
        download_dir: str,
        *,
        max_active_files: int = 2,
        stale_after_sec: float = 120.0,
    ) -> None:
        """恢复暂停或重启后的下载任务：过期/缺失 gid 自动刷新直链并保留有效 .aria2 分片。"""
        if not isinstance(task, dict) or not task.get("file_items"):
            return

        async with self._get_lock(task):
            if str(task.get("status", "") or "").lower() in ("cancelled", "canceled"):
                return
            items: List[dict] = task.get("file_items") or []
            if not items:
                return

            now = time.time()
            limit = max(1, int(max_active_files or 1))
            active_count = 0

            orig_status = task.get("status")
            orig_error = task.get("error", "")
            orig_resumable = task.get("resumable_on_restart")
            orig_items = [copy.deepcopy(it) for it in items]
            unpaused_entries: List[Tuple[int, str]] = []
            newly_added_entries: List[Tuple[int, str]] = []

            try:
                for idx, item in enumerate(items):
                    st = str(item.get("status", "") or "").lower()
                    if st == "complete":
                        continue
                    if st == "pending":
                        continue

                    if active_count >= limit:
                        # 超过并发槽位的旧暂停项降回 pending，等前序完成再派发
                        item["status"] = "pending"
                        continue

                    gid = str(item.get("gid", "") or "").strip()
                    fetched_at = float(item.get("fetched_at", 0.0) or 0.0)
                    is_stale = (fetched_at <= 0.0) or ((now - fetched_at) >= float(stale_after_sec))

                    aria_status: Optional[dict] = None
                    if gid:
                        try:
                            res = await rpc.tell_status(gid)
                            if isinstance(res, dict) and res:
                                aria_status = res
                        except Exception as exc:
                            if _is_not_found_error(exc):
                                aria_status = None
                            else:
                                raise RuntimeError(f"查询下载状态失败：{exc}") from exc

                    aria_state = str((aria_status or {}).get("status", "") or "").lower()

                    if aria_status is not None and aria_state == "complete":
                        item["status"] = "complete"
                        item["last_error"] = ""
                        t_len = int(aria_status.get("totalLength", 0) or 0)
                        c_len = int(aria_status.get("completedLength", 0) or 0)
                        final_size = max(t_len, c_len, int(item.get("size_bytes", 0) or 0))
                        if final_size > 0:
                            item["size_bytes"] = final_size
                            item["completed_bytes"] = final_size
                        continue

                    if aria_status is not None and (
                        (aria_state == "active" and (not is_stale or int(aria_status.get("downloadSpeed", 0) or 0) > 0))
                        or (aria_state == "waiting" and not is_stale)
                    ):
                        item["status"] = "active"
                        item["last_error"] = ""
                        active_count += 1
                        continue

                    if aria_status is not None and aria_state == "paused":
                        if not is_stale:
                            await rpc.resume(gid)
                            unpaused_entries.append((idx, gid))
                            item["status"] = "active"
                            item["last_error"] = ""
                            active_count += 1
                            continue

                        # 链接已过期：优先用 aria2.changeUri 替换直链再 unpause
                        raw_link = await link_fetcher(item, refresh=True)
                        url, cookie, headers = _unwrap_link_result(raw_link)
                        if not url:
                            raise RuntimeError("刷新直链返回空地址")

                        old_uris = _extract_aria2_uris(aria_status)
                        change_uri = getattr(rpc, "change_uri", None)
                        replaced = False
                        # 若原 GID 曾携带 Cookie/自定义请求头，或切换目标域名（含 legacy 未知状态），必须重建 GID 防止跨域泄露凭据
                        old_has_auth = item.get("gid_has_auth")
                        new_has_auth = bool(cookie or headers)
                        old_origins = {_uri_origin(u) for u in old_uris if _uri_origin(u)}
                        new_origin = _uri_origin(url)
                        can_reuse_gid = (
                            callable(change_uri)
                            and not new_has_auth
                            and (
                                old_has_auth is False
                                or (
                                    old_has_auth is None
                                    and str(item.get("provider", "") or "").lower() != "quark"
                                    and bool(old_origins)
                                    and bool(new_origin)
                                    and new_origin in old_origins
                                )
                            )
                        )
                        if can_reuse_gid:
                            try:
                                await change_uri(gid, file_index=1, del_uris=old_uris, add_uris=[url])
                                await rpc.resume(gid)
                                unpaused_entries.append((idx, gid))
                                replaced = True
                            except Exception as exc:
                                _LOGGER.warning("change_uri(%s) failed, falling back to re-add: %s", gid, exc)

                        if replaced:
                            if old_has_auth is False:
                                item["gid_has_auth"] = False
                            item["status"] = "active"
                            item["fetched_at"] = time.time()
                            item["last_error"] = ""
                            active_count += 1
                            continue

                        # changeUri 不可用/跨域/需隔离凭据时严格移除旧 gid 并保留 .aria2 分片重新 add_uri
                        await self._safe_force_remove(rpc, gid, strict=True)
                        await self._safe_remove_result(rpc, gid)
                        dest_dir, basename = target_disk_path(download_dir, item)
                        self._prepare_item_disk(dest_dir, basename, item)
                        new_gid = await self._add_uri(
                            rpc, url, dest_dir, basename, cookie=cookie, headers=headers,
                        )
                        newly_added_entries.append((idx, new_gid))
                        item["gid"] = new_gid
                        item["gid_has_auth"] = new_has_auth
                        item["status"] = "active"
                        item["fetched_at"] = time.time()
                        item["last_error"] = ""
                        active_count += 1
                        continue

                    # gid 在 aria2 中不存在、已出错/已移除、或 active 但链接过期 → 先取回新直链再安全移除旧 gid 并续传
                    dest_dir, basename = target_disk_path(download_dir, item)
                    raw_link = await link_fetcher(item, refresh=True)
                    url, cookie, headers = _unwrap_link_result(raw_link)
                    if not url:
                        raise RuntimeError("刷新直链返回空地址")
                    if gid:
                        if aria_state in ("active", "waiting", "paused"):
                            await self._safe_force_remove(rpc, gid, strict=True)
                        await self._safe_remove_result(rpc, gid)
                    self._prepare_item_disk(dest_dir, basename, item)
                    new_gid = await self._add_uri(
                        rpc, url, dest_dir, basename, cookie=cookie, headers=headers,
                    )
                    newly_added_entries.append((idx, new_gid))
                    item["gid"] = new_gid
                    item["gid_has_auth"] = bool(cookie or headers)
                    item["status"] = "active"
                    item["fetched_at"] = time.time()
                    item["refresh_attempts"] = 0
                    item["last_error"] = ""
                    active_count += 1

                # 补足剩余并发槽位
                dispatch_errors = await self._dispatch_pending(
                    task,
                    rpc,
                    link_fetcher,
                    download_dir,
                    max_active_files=limit,
                    raise_on_first_failure=True,
                    dispatched_out=newly_added_entries,
                )
                if dispatch_errors:
                    raise RuntimeError(dispatch_errors[0])
            except Exception as orig_exc:
                pause_fn = getattr(rpc, "pause", None)
                rollback_failures: Dict[int, str] = {}
                for r_idx, ugid in reversed(unpaused_entries):
                    if callable(pause_fn):
                        try:
                            await pause_fn(ugid)
                        except Exception as rb_exc:
                            if not _is_not_found_error(rb_exc):
                                rollback_failures[r_idx] = ugid
                                _LOGGER.warning("rollback pause(%s) failed: %s", ugid, rb_exc)
                for r_idx, ngid in reversed(newly_added_entries):
                    try:
                        await self._safe_force_remove(rpc, ngid, strict=True)
                        await self._safe_remove_result(rpc, ngid)
                    except Exception as rb_exc:
                        rollback_failures[r_idx] = ngid
                        _LOGGER.warning("rollback remove(%s) failed: %s", ngid, rb_exc)
                for i, snap in enumerate(orig_items):
                    if i < len(items):
                        if i in rollback_failures:
                            # 保留无法回滚的真实运行 GID，不伪装成已暂停
                            items[i]["gid"] = rollback_failures[i]
                            items[i]["status"] = "active"
                        else:
                            items[i].clear()
                            items[i].update(snap)
                if rollback_failures:
                    task["status"] = "failed"
                    task["error"] = f"{orig_exc}（部分恢复回滚失败，仍有活动分片：{', '.join(rollback_failures.values())}）"
                    task["resumable_on_restart"] = False
                else:
                    if orig_status is not None:
                        task["status"] = orig_status
                    task["error"] = orig_error
                    if orig_resumable is not None:
                        task["resumable_on_restart"] = orig_resumable
                self._sync_task_summary(task, total_speed=0)
                if rollback_failures:
                    raise RuntimeError(task["error"]) from orig_exc
                raise

            task["resumable_on_restart"] = False
            task["error"] = ""
            if all(str(it.get("status", "")).lower() == "complete" for it in items):
                task["status"] = "complete"
                self._sync_task_summary(task, total_speed=0)
                task["progress"] = 100.0
                task["speed"] = 0
            else:
                task["status"] = "downloading"
                self._sync_task_summary(task, total_speed=0)
