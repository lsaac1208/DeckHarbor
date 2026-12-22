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
import hashlib
import json
import logging
import os
import re
import shlex
import stat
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

TASK_STORE_SCHEMA_VERSION = 2
TASK_STAGES = (
    "downloading",
    "paused",
    "verifying",
    "extracting",
    "importing",
    "awaiting_steam_sync",
    "awaiting_verification",
    "complete",
    "failed",
    "cancelled",
)


def derive_task_phase(task: dict) -> str:
    """将分散的 status/verify_status/extract_status/import_status 归一化为单一阶段。"""
    if not isinstance(task, dict):
        return "downloading"
    st = str(task.get("status", "") or "").strip().lower()
    ext = str(task.get("extract_status", "") or "").strip().lower()
    imp = str(task.get("import_status", "") or "").strip().lower()
    ver = str(task.get("verify_status", "") or "").strip().lower()
    gid = str(task.get("game_id", "") or "").strip()

    if st in {"cancelled", "canceled"}:
        return "cancelled"
    if st == "failed" or ext == "failed" or imp == "failed" or ver == "failed":
        return "failed"
    if imp == "awaiting_steam_sync":
        return "awaiting_steam_sync"
    if imp in {"awaiting_verification", "config_failed"}:
        return "awaiting_verification"
    if imp in {"discovering", "need_shortcut", "importing", "applying"}:
        return "importing"
    if ver == "running":
        return "verifying"
    if ext in {"queued", "running"}:
        return "extracting"
    if st == "complete" and ext in {"", "complete"} and (not gid or imp == "complete"):
        return "complete"
    if st == "paused":
        return "paused"
    return "downloading"


def derive_task_outcome(task: dict) -> str:
    """归一化任务结果：success | failed | paused | cancelled | needs_action | in_progress。"""
    phase = derive_task_phase(task)
    if phase == "complete":
        return "success"
    if phase == "failed":
        return "failed"
    if phase == "paused":
        return "paused"
    if phase == "cancelled":
        return "cancelled"
    if phase in {"awaiting_steam_sync", "awaiting_verification"}:
        return "needs_action"
    return "in_progress"


def allowed_actions_for_task(task: dict) -> List[str]:
    """根据当前归一化阶段与错误类别计算允许执行的操作列表。"""
    if not isinstance(task, dict):
        return []
    phase = derive_task_phase(task)
    st = str(task.get("status", "") or "").strip().lower()
    ext = str(task.get("extract_status", "") or "").strip().lower()
    imp = str(task.get("import_status", "") or "").strip().lower()
    ver = str(task.get("verify_status", "") or "").strip().lower()
    err_cat = str(task.get("error_category", "") or "").strip().lower()

    if phase == "downloading":
        return ["pause", "cancel"]
    if phase == "paused":
        return ["resume", "cancel"]
    if phase == "verifying":
        return ["cancel_extract"]
    if phase == "extracting":
        return ["cancel_extract"]
    if phase == "importing":
        return ["reconcile_steam"]
    if phase in {"awaiting_steam_sync", "awaiting_verification"}:
        return ["reconcile_steam", "retry_import", "dismiss"]
    if phase == "complete":
        return ["launch_game", "dismiss"]
    if phase == "cancelled":
        return ["dismiss"]

    # failed
    actions: List[str] = []
    if st == "failed" or err_cat == "size_mismatch":
        if err_cat in {"corrupt_data", "missing_volume"}:
            actions.extend(["verify_archives", "switch_source", "retry_download"])
        else:
            actions.extend(["retry_download", "switch_source", "verify_archives"])
    elif ver == "failed" or ext == "failed":
        actions.extend(["verify_archives", "retry_extract", "replace_package", "switch_source"])
        if task.get("staging_dir") or task.get("extract_output"):
            actions.append("cleanup_staging")
    elif imp == "failed":
        if task.get("import_intent") or task.get("steam_appid"):
            actions.append("reconcile_steam")
        actions.extend(["retry_import", "verify_archives"])
    if not actions:
        actions.append("retry_download")
    actions.append("dismiss")
    return list(dict.fromkeys(actions))


def sync_task_lifecycle(task: dict, *, bump_revision: bool = False) -> dict:
    """同步写入 phase/stage/outcome/allowed_actions 并单调递增 revision。"""
    if not isinstance(task, dict):
        return task
    new_phase = derive_task_phase(task)
    new_outcome = derive_task_outcome(task)
    new_actions = allowed_actions_for_task(task)
    prev_sig = (
        str(task.get("phase", "") or ""),
        str(task.get("status", "") or ""),
        str(task.get("extract_status", "") or ""),
        str(task.get("import_status", "") or ""),
        str(task.get("verify_status", "") or ""),
        str(task.get("error", "") or ""),
        str(task.get("extract_error", "") or ""),
        str(task.get("import_error", "") or ""),
    )
    prev_rev = int(task.get("revision", 0) or 0)
    task["phase"] = new_phase
    task["stage"] = new_phase
    task["outcome"] = new_outcome
    task["allowed_actions"] = new_actions
    next_sig = (
        new_phase,
        str(task.get("status", "") or ""),
        str(task.get("extract_status", "") or ""),
        str(task.get("import_status", "") or ""),
        str(task.get("verify_status", "") or ""),
        str(task.get("error", "") or ""),
        str(task.get("extract_error", "") or ""),
        str(task.get("import_error", "") or ""),
    )
    if prev_rev <= 0:
        task["revision"] = 1
    elif bump_revision or next_sig != prev_sig:
        task["revision"] = prev_rev + 1
    else:
        task["revision"] = prev_rev
    task["updated_at"] = time.time()
    return task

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


def partial_identity_for_item(item: dict, *, target_volume_id: str = "") -> dict:
    """构建分片旁路元数据 (.partmeta.json)，绑定来源、文件ID、远端版本与预期长度 (D02)。"""
    expected = int(item.get("expected_size_bytes") or item.get("size_bytes") or 0)
    vol = str(target_volume_id or item.get("target_volume_id") or "").strip()
    return {
        "provider": str(item.get("provider", "") or "").strip().lower(),
        "share_id": str(item.get("share_id", "") or "").strip(),
        "file_id": str(item.get("file_id", "") or "").strip(),
        "remote_revision": str(item.get("remote_revision", "") or "").strip(),
        "rel_dir": str(item.get("rel_dir", "") or "").strip(),
        "name": str(item.get("name", "") or "").strip(),
        "expected_size_bytes": expected,
        "target_volume_id": vol,
    }


def partial_identity_matches(existing_meta: dict, current_meta: dict) -> Tuple[bool, str]:
    """核验已有分片身份是否与当前任务完全一致；同名同大小跨来源/版本必须拒绝复用 (D02)。"""
    if not isinstance(existing_meta, dict) or not isinstance(current_meta, dict):
        return False, "invalid_metadata"
    if not existing_meta or not current_meta:
        return False, "invalid_metadata"
    for field, reason in (
        ("provider", "source_mismatch"),
        ("share_id", "share_mismatch"),
        ("file_id", "file_id_mismatch"),
        ("remote_revision", "revision_mismatch"),
        ("rel_dir", "rel_dir_mismatch"),
        ("name", "name_mismatch"),
    ):
        a = str(existing_meta.get(field, "") or "").strip()
        b = str(current_meta.get(field, "") or "").strip()
        if (a or b) and a != b:
            return False, reason
    e_size = int(existing_meta.get("expected_size_bytes", 0) or 0)
    c_size = int(current_meta.get("expected_size_bytes", 0) or 0)
    if e_size > 0 and c_size > 0 and e_size != c_size:
        return False, "size_mismatch"
    e_vol = str(existing_meta.get("target_volume_id", "") or "").strip()
    c_vol = str(current_meta.get("target_volume_id", "") or "").strip()
    if e_vol and c_vol and e_vol != c_vol:
        return False, "volume_mismatch"
    return True, "match"


def _partmeta_path(file_path: str) -> str:
    return f"{file_path}.partmeta.json"


def _read_partmeta(file_path: str) -> Optional[dict]:
    meta_path = _partmeta_path(file_path)
    if not os.path.isfile(meta_path):
        return None
    try:
        data = json.loads(Path(meta_path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _write_partmeta(file_path: str, meta: dict) -> None:
    try:
        atomic_json(Path(_partmeta_path(file_path)), meta)
    except Exception as exc:
        _LOGGER.warning("failed to write partmeta %s: %s", file_path, exc)


def verify_completed_file_sizes(task: dict, download_dir: str) -> dict:
    """核验任务已落盘文件字节数与可信清单长度是否一致 (D08)。"""
    items = task.get("file_items") or []
    mismatches: List[dict] = []
    checked = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        expected = int(item.get("expected_size_bytes") or item.get("size_bytes") or 0)
        if expected <= 0:
            continue
        disk_path = str(item.get("disk_path", "") or "").strip()
        if not disk_path:
            try:
                d_dir, b_name = target_disk_path(str(item.get("download_dir") or download_dir), item)
                disk_path = os.path.join(d_dir, b_name)
            except ValueError:
                continue
        if not os.path.isfile(disk_path):
            mismatches.append({
                "name": str(item.get("name", "") or ""),
                "path": disk_path,
                "expected": expected,
                "actual": 0,
                "reason": "file_missing",
            })
            continue
        checked += 1
        actual = os.path.getsize(disk_path)
        if actual != expected:
            mismatches.append({
                "name": str(item.get("name", "") or ""),
                "path": disk_path,
                "expected": expected,
                "actual": actual,
                "reason": "size_mismatch",
            })
    return {"ok": not mismatches, "checked": checked, "mismatches": mismatches}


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


def _safe_path_token(value: str, fallback: str, max_len: int = 40) -> str:
    raw = str(value or "").strip()
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", raw)
    cleaned = re.sub(r"\.{2,}", "_", cleaned).strip("._-")
    if not cleaned:
        return fallback
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip("._-") or fallback
    return cleaned


def task_isolated_dir(
    download_root: str,
    *,
    task_id: str,
    game_id: str = "",
    provider: str = "",
    share_id: str = "",
) -> str:
    """为下载任务分配隔离落盘子目录，防止并发任务同名文件相互覆盖。"""
    if not download_root or not str(download_root).strip():
        raise ValueError("download_root 不能为空")
    raw_task_id = str(task_id or "").strip()
    if not raw_task_id:
        raise ValueError("task_id 不能为空")

    base_abs = os.path.normpath(os.path.abspath(str(download_root)))
    tasks_root = os.path.normpath(os.path.join(base_abs, "_tasks"))

    safe_game = _safe_path_token(game_id, "game", max_len=36)
    safe_task = _safe_path_token(raw_task_id, "task", max_len=36)
    if safe_task != raw_task_id:
        task_suffix = hashlib.sha256(raw_task_id.encode("utf-8")).hexdigest()[:6]
        safe_task = f"{safe_task}_{task_suffix}"

    share_seed = f"{_normalize_provider(provider).lower()}|{str(share_id or '').strip()}"
    if share_seed == "|":
        share_seed = f"{str(game_id or '').strip()}|{raw_task_id}"
    share_hash = hashlib.sha256(share_seed.encode("utf-8")).hexdigest()[:10]

    folder_name = f"{safe_game}_{share_hash}_{safe_task}"
    isolated = os.path.normpath(os.path.join(tasks_root, folder_name))
    if os.path.commonpath([tasks_root, isolated]) != tasks_root or isolated == tasks_root:
        raise ValueError(f"隔离目录超出下载根目录范围: {isolated!r}")
    return isolated


def _normalize_inode(value: Any) -> Optional[Tuple[int, int]]:
    if isinstance(value, (list, tuple)) and len(value) == 2:
        try:
            return int(value[0]), int(value[1])
        except (TypeError, ValueError):
            return None
    return None


def _lstat_inode(path: str) -> Optional[Tuple[int, int]]:
    try:
        st = os.lstat(path)
        return int(st.st_dev), int(st.st_ino)
    except OSError:
        return None


def _canonical_path(path: str) -> str:
    raw = str(path or "").strip()
    if not raw:
        return ""
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ('"', "'"):
        raw = raw[1:-1].strip()
    if not raw:
        return ""
    return os.path.realpath(os.path.abspath(os.path.expanduser(raw)))


def _is_contained_in(root_real: str, candidate_real: str) -> bool:
    if not root_real or not candidate_real:
        return False
    try:
        return os.path.commonpath([root_real, candidate_real]) == root_real and candidate_real != root_real
    except ValueError:
        return False


def _extract_shortcut_candidate_paths(shortcut: dict) -> List[str]:
    paths: List[str] = []
    for key in ("Exe", "exe", "rom_path"):
        val = str(shortcut.get(key, "") or "").strip()
        if val:
            paths.append(val)
    launch_opts = str(shortcut.get("LaunchOptions", "") or shortcut.get("launch_options", "") or "").strip()
    if launch_opts:
        try:
            tokens = shlex.split(launch_opts)
        except ValueError:
            tokens = launch_opts.split()
        for tok in tokens:
            cleaned = tok.strip()
            if not cleaned:
                continue
            if "=" in cleaned and not cleaned.startswith(("/", "~")):
                _, rhs = cleaned.split("=", 1)
                cleaned = rhs.strip().strip('"').strip("'")
            if cleaned.startswith(("/", "~")):
                paths.append(cleaned)
    return paths


def _collect_task_paths_and_inodes(
    task: dict,
    fallback_root: str,
    *,
    owner_task_id: str = "",
) -> Tuple[set[str], set[Tuple[int, int]]]:
    paths: set[str] = set()
    inodes: set[Tuple[int, int]] = set()
    if not isinstance(task, dict):
        return paths, inodes

    task_dl_dir = str(task.get("download_dir", "") or "").strip()
    if not task_dl_dir and task.get("file_path"):
        task_dl_dir = os.path.dirname(str(task.get("file_path") or ""))
    effective_dir = task_dl_dir or fallback_root

    def _add_path(p: str) -> None:
        cp = _canonical_path(p)
        if cp:
            paths.add(cp)
            ino = _lstat_inode(cp)
            if ino is not None:
                inodes.add(ino)

    if task.get("file_path"):
        _add_path(str(task["file_path"]))

    for list_key in ("created_files", "archive_paths", "disk_paths", "extracted_archive_paths"):
        raw_list = task.get(list_key)
        if isinstance(raw_list, (list, tuple, set)):
            for entry in raw_list:
                if isinstance(entry, str) and entry.strip():
                    _add_path(entry)

    raw_inodes = task.get("created_file_inodes")
    if isinstance(raw_inodes, dict):
        for p_key, ino_val in raw_inodes.items():
            if isinstance(p_key, str) and p_key.strip():
                _add_path(p_key)
            ino = _normalize_inode(ino_val)
            if ino is not None:
                inodes.add(ino)
    elif isinstance(raw_inodes, (list, tuple)):
        for ino_val in raw_inodes:
            ino = _normalize_inode(ino_val)
            if ino is not None:
                inodes.add(ino)

    file_items = task.get("file_items")
    if isinstance(file_items, list):
        for item in file_items:
            if not isinstance(item, dict):
                continue
            item_owner = str(item.get("owner_task_id", "") or "").strip()
            if owner_task_id and item_owner and item_owner != owner_task_id:
                continue
            disk_path = str(item.get("disk_path", "") or "").strip()
            if disk_path:
                _add_path(disk_path)
            item_dir = str(item.get("download_dir", "") or "").strip() or effective_dir
            if item_dir and item.get("name"):
                try:
                    d_dir, b_name = target_disk_path(item_dir, item)
                    _add_path(os.path.join(d_dir, b_name))
                except ValueError:
                    pass
            ino = _normalize_inode(item.get("inode"))
            if ino is not None:
                inodes.add(ino)

    file_names = task.get("file_names")
    if isinstance(file_names, list) and effective_dir:
        for fname in file_names:
            name_s = str(fname or "").strip()
            if name_s and "/" not in name_s and "\\" not in name_s and name_s not in (".", ".."):
                _add_path(os.path.join(effective_dir, name_s))

    return paths, inodes


def _is_task_active_for_deletion_guard(task: dict) -> bool:
    if not isinstance(task, dict):
        return False
    status = str(task.get("status", "") or "").strip().lower()
    ext_status = str(task.get("extract_status", "") or "").strip().lower()
    imp_status = str(task.get("import_status", "") or "").strip().lower()
    if ext_status in {"queued", "running", "extracting", "paused"}:
        return True
    if imp_status in {"discovering", "need_shortcut", "importing", "applying"}:
        return True
    if status in {"downloading", "active", "pending", "paused", "resolving", "extracting", "queued", "running"}:
        return True
    return False


def authorize_archive_deletion(
    download_root: str,
    task: dict | None,
    candidate_paths: list[str],
    *,
    all_tasks: dict | list | None = None,
    installed_games: list[dict] | None = None,
    shortcuts: list[dict] | None = None,
    require_task_ownership: bool = False,
) -> dict:
    """删除归档前进行归属、并发共享、硬链接与直连 ROM/快捷方式安全校验。"""
    root_real = _canonical_path(download_root)
    task_dl_dir_real = ""
    current_task_id = ""
    if isinstance(task, dict):
        current_task_id = str(task.get("task_id") or task.get("owner_task_id") or "").strip()
        raw_task_dir = str(task.get("download_dir", "") or "").strip()
        if raw_task_dir:
            task_dl_dir_real = _canonical_path(raw_task_dir)

    # 1. 收集其他活跃/等待/暂停/解压中任务引用的路径与 inode
    active_other_paths: set[str] = set()
    active_other_inodes: set[Tuple[int, int]] = set()
    if all_tasks:
        iterable = all_tasks.values() if isinstance(all_tasks, dict) else all_tasks
        for other in iterable:
            if not isinstance(other, dict):
                continue
            if task is not None and other is task:
                continue
            other_id = str(other.get("task_id") or other.get("owner_task_id") or "").strip()
            if current_task_id and other_id and other_id == current_task_id:
                continue
            if not _is_task_active_for_deletion_guard(other):
                continue
            other_root = _canonical_path(str(other.get("download_dir") or "").strip()) or root_real
            o_paths, o_inodes = _collect_task_paths_and_inodes(other, other_root)
            active_other_paths.update(o_paths)
            active_other_inodes.update(o_inodes)

    # 2. 收集已安装游戏与 Steam 快捷方式直连引用的路径与 inode
    direct_launch_paths: set[str] = set()
    direct_launch_inodes: set[Tuple[int, int]] = set()
    for game in installed_games or ():
        if not isinstance(game, dict):
            continue
        for key in ("rom_path", "steam_exe"):
            raw = str(game.get(key, "") or "").strip()
            if raw:
                cp = _canonical_path(raw)
                if cp:
                    direct_launch_paths.add(cp)
                    ino = _lstat_inode(cp)
                    if ino is not None:
                        direct_launch_inodes.add(ino)
    for sc in shortcuts or ():
        if not isinstance(sc, dict):
            continue
        for raw in _extract_shortcut_candidate_paths(sc):
            cp = _canonical_path(raw)
            if cp:
                direct_launch_paths.add(cp)
                ino = _lstat_inode(cp)
                if ino is not None:
                    direct_launch_inodes.add(ino)

    # 3. 收集当前任务显式归属信息
    task_owned_paths: set[str] = set()
    task_owned_inodes: set[Tuple[int, int]] = set()
    has_explicit_files = False
    has_task_ownership_scope = False
    if isinstance(task, dict):
        has_explicit_files = bool(
            task.get("created_files")
            or task.get("created_file_inodes")
            or task.get("file_items")
            or task.get("file_path")
            or task.get("file_names")
            or task.get("extracted_archive_paths")
        )
        has_task_ownership_scope = has_explicit_files or bool(task_dl_dir_real)
        if has_explicit_files:
            task_owned_paths, task_owned_inodes = _collect_task_paths_and_inodes(
                task,
                task_dl_dir_real or root_real,
                owner_task_id=current_task_id,
            )

    allowed: List[str] = []
    skipped: List[dict] = []
    seen_allowed: set[str] = set()

    for raw_cand in candidate_paths or ():
        cand_str = str(raw_cand or "").strip()
        if not cand_str:
            skipped.append({"path": cand_str, "reason": "invalid_path"})
            continue

        try:
            lst = os.lstat(cand_str)
        except OSError:
            skipped.append({"path": cand_str, "reason": "not_found"})
            continue

        if not stat.S_ISREG(lst.st_mode):
            skipped.append({"path": cand_str, "reason": "not_regular_file"})
            continue

        cand_real = _canonical_path(cand_str)
        in_root = _is_contained_in(root_real, cand_real) if root_real else False
        in_task_dir = _is_contained_in(task_dl_dir_real, cand_real) if task_dl_dir_real else False
        if not (in_root or in_task_dir):
            skipped.append({"path": cand_str, "reason": "outside_download_root"})
            continue

        inode = (int(lst.st_dev), int(lst.st_ino))

        if cand_real in active_other_paths or inode in active_other_inodes:
            skipped.append({"path": cand_str, "reason": "shared_with_active_task"})
            continue

        if cand_real in direct_launch_paths or inode in direct_launch_inodes:
            skipped.append({"path": cand_str, "reason": "direct_launch_rom"})
            continue

        if int(lst.st_nlink) > 1:
            skipped.append({"path": cand_str, "reason": "shared_hardlink"})
            continue

        enforce_ownership = bool(require_task_ownership) or has_task_ownership_scope
        if enforce_ownership:
            if task is None:
                skipped.append({"path": cand_str, "reason": "unknown_ownership"})
                continue
            owned = False
            if has_explicit_files:
                if cand_real in task_owned_paths or inode in task_owned_inodes:
                    owned = (not task_dl_dir_real) or in_task_dir
            elif task_dl_dir_real:
                owned = in_task_dir
            if not owned:
                skipped.append({"path": cand_str, "reason": "unknown_ownership"})
                continue

        if cand_real not in seen_allowed:
            seen_allowed.add(cand_real)
            allowed.append(cand_real)

    return {"allowed": allowed, "skipped": skipped}


def collect_task_exclusive_cleanup_plan(
    task: dict,
    fallback_root: str,
    *,
    all_tasks: dict | list | None = None,
    installed_games: list[dict] | None = None,
    shortcuts: list[dict] | None = None,
) -> dict:
    """收集仅归属指定未完成/失败任务的独占文件及 staging 临时文件，排除跨任务与已安装文件共享 (D14)。"""
    if not isinstance(task, dict):
        return {"files": [], "total_bytes": 0, "skipped": [], "remove_dirs": []}

    task_dl_dir = str(task.get("download_dir", "") or "").strip()
    dl_root = task_dl_dir or fallback_root
    candidates: list[str] = []

    def _add_with_sidecars(path_str: str) -> None:
        raw = str(path_str or "").strip()
        if not raw:
            return
        for cand in (raw, f"{raw}.aria2", f"{raw}.partmeta.json"):
            if cand not in candidates:
                candidates.append(cand)

    for cf in task.get("created_files") or ():
        _add_with_sidecars(str(cf))
    if task.get("file_path"):
        _add_with_sidecars(str(task["file_path"]))
    for it in task.get("file_items") or ():
        if not isinstance(it, dict):
            continue
        dp = str(it.get("disk_path", "") or "").strip()
        if dp:
            _add_with_sidecars(dp)
        elif it.get("name"):
            sub_dir, base_name = target_disk_path(dl_root, it)
            _add_with_sidecars(os.path.join(sub_dir, base_name))

    # Do not check `require_task_ownership` against .aria2/.partmeta if created_files only stored archive paths;
    # keep all task_dl_dir containment and shared-inode/other-task/installed-game guards active.
    expanded_task = dict(task)
    expanded_files = list(task.get("created_files") or ())
    for p in candidates:
        cp = _canonical_path(p)
        if cp and cp not in expanded_files:
            expanded_files.append(cp)
    expanded_task["created_files"] = expanded_files

    # Also protect extract_output / install_dir files referenced by installed_games
    extra_protected: set[str] = set()
    for g in installed_games or ():
        if not isinstance(g, dict):
            continue
        inst = str(g.get("install_dir", "") or "").strip()
        if inst and os.path.isdir(inst):
            extra_protected.add(_canonical_path(inst))

    auth = authorize_archive_deletion(
        dl_root,
        expanded_task,
        candidates,
        all_tasks=all_tasks,
        installed_games=installed_games,
        shortcuts=shortcuts,
        require_task_ownership=True,
    )
    skipped = list(auth.get("skipped") or [])
    files: list[dict] = []
    seen: set[str] = set()

    def _add_file_entry(resolved: str) -> None:
        if resolved in seen:
            return
        for prot in extra_protected:
            if prot and _is_contained_in(prot, resolved):
                skipped.append({"path": resolved, "reason": "installed_game_dir"})
                return
        try:
            st = os.lstat(resolved)
        except OSError:
            return
        if not stat.S_ISREG(st.st_mode):
            return
        seen.add(resolved)
        files.append({"path": resolved, "size_bytes": int(st.st_size)})

    for resolved in auth.get("allowed") or ():
        _add_file_entry(resolved)

    remove_dirs: list[str] = []
    staging_dir = str(task.get("staging_dir", "") or "").strip()
    if staging_dir and os.path.isdir(staging_dir):
        st_real = _canonical_path(staging_dir)
        if os.path.basename(os.path.dirname(st_real)) == ".staging":
            for r_root, _, names in os.walk(st_real):
                for nm in names:
                    _add_file_entry(_canonical_path(os.path.join(r_root, nm)))
            remove_dirs.append(st_real)

    if task_dl_dir and os.path.isdir(task_dl_dir):
        dl_real = _canonical_path(task_dl_dir)
        parent_name = os.path.basename(os.path.dirname(dl_real))
        if parent_name == "_tasks":
            remove_dirs.append(dl_real)

    return {
        "files": files,
        "total_bytes": sum(int(f["size_bytes"]) for f in files),
        "skipped": skipped,
        "remove_dirs": remove_dirs,
    }


def build_file_items(
    files: Iterable[Any],
    *,
    provider_id: str,
    share_id: str,
    share_url: str,
    access_code: str = "",
    download_dir: str = "",
    owner_task_id: str = "",
) -> List[dict]:
    """将 CloudFileTarget / ShareFile / dict 列表规范化为滚动队列文件项。"""
    default_provider = _normalize_provider(provider_id)
    default_share_id = str(share_id or "").strip()
    default_share_url = str(share_url or "").strip()
    default_access_code = str(access_code or "").strip()
    default_download_dir = str(download_dir or "").strip()
    default_owner_task_id = str(owner_task_id or "").strip()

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
        item_download_dir = str(_get_field(entry, "download_dir", default="") or "").strip() or default_download_dir
        item_owner_task_id = str(_get_field(entry, "owner_task_id", default="") or "").strip() or default_owner_task_id
        item_revision = str(_get_field(entry, "remote_revision", "revision", "etag", default="") or "").strip()
        item_volume_id = str(_get_field(entry, "target_volume_id", default="") or "").strip()
        item_size_known = _get_field(entry, "size_known", default=None)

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

        item_dict: Dict[str, Any] = {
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
        }
        if item_download_dir:
            item_dict["download_dir"] = item_download_dir
        if item_owner_task_id:
            item_dict["owner_task_id"] = item_owner_task_id
        if item_revision:
            item_dict["remote_revision"] = item_revision
        if item_volume_id:
            item_dict["target_volume_id"] = item_volume_id
        if item_size_known is not None:
            item_dict["size_known"] = bool(item_size_known)
        items.append(item_dict)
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
    """持久化下载任务状态（脱敏写入，旧队列迁移前备份，重启后安全收敛活跃阶段）。"""

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._last_seq = -1
        self.last_migration_backup_path: Optional[Path] = None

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
                    sync_task_lifecycle(task, bump_revision=False)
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
                    sync_task_lifecycle(task, bump_revision=False)
                    sanitized = sanitize_task(dict(task), preserve_resume_urls=True)
                    key = str(sanitized.get("task_id") or "").strip()
                    if key:
                        normalized[key] = sanitized

            if seq is not None:
                self._last_seq = int(seq)
            else:
                self._last_seq += 1

            payload = {
                "version": TASK_STORE_SCHEMA_VERSION,
                "schema_version": TASK_STORE_SCHEMA_VERSION,
                "tasks": normalized,
            }
            atomic_json(self.path, payload)

    def _backup_legacy_queue(self, raw_text: str, raw_parsed: Any) -> Optional[Path]:
        if isinstance(raw_parsed, dict):
            ver = int(raw_parsed.get("version", 0) or 0)
            schema_ver = int(raw_parsed.get("schema_version", ver) or ver)
            if schema_ver >= TASK_STORE_SCHEMA_VERSION and isinstance(raw_parsed.get("tasks"), dict):
                return None
        backup_path = self.path.with_name(f"{self.path.stem}.backup-pre-v{TASK_STORE_SCHEMA_VERSION}.json")
        if not backup_path.exists():
            os.makedirs(backup_path.parent, exist_ok=True)
            backup_path.write_text(raw_text, encoding="utf-8")
        self.last_migration_backup_path = backup_path
        return backup_path

    def load(self) -> Dict[str, dict]:
        with self._lock:
            if not self.path.exists():
                return {}
            try:
                raw_text = self.path.read_text(encoding="utf-8")
                raw = json.loads(raw_text)
            except Exception as exc:
                _LOGGER.warning("DownloadTaskStore: failed to read %s: %s", self.path, exc)
                return {}

        migrated_backup = self._backup_legacy_queue(raw_text, raw)

        if isinstance(raw, dict) and isinstance(raw.get("tasks"), dict):
            raw_tasks = raw["tasks"]
        elif isinstance(raw, dict) and isinstance(raw.get("tasks"), list):
            raw_tasks = {
                str(t.get("task_id", "")): t
                for t in raw["tasks"]
                if isinstance(t, dict) and t.get("task_id")
            }
        elif isinstance(raw, dict):
            raw_tasks = {
                k: v for k, v in raw.items()
                if isinstance(v, dict)
            }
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
            ver_st = str(task.get("verify_status", "") or "").strip().lower()
            if ver_st == "running":
                task["verify_status"] = "failed"
                if not task.get("error"):
                    task["error"] = "插件重启导致校验中断，请重新校验"
            imp_st = str(task.get("import_status", "") or "").strip().lower()
            if imp_st in ("discovering", "need_shortcut", "importing", "applying"):
                if task.get("import_intent") or task.get("steam_appid"):
                    task["import_status"] = "awaiting_verification"
                    if not task.get("import_error"):
                        task["import_error"] = "插件重启前已开始入库，请核对 Steam 入口后继续"
                else:
                    task["import_status"] = "failed"
                    if not task.get("import_error"):
                        task["import_error"] = "插件重启导致导入中断，请重试或取消任务"

            sync_task_lifecycle(task, bump_revision=False)
            loaded[key] = task
        if migrated_backup is not None:
            self.save(loaded)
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
        self._poll_clocks: Dict[str, Tuple[float, float]] = {}

    @staticmethod
    def _clock_pair() -> Tuple[float, float]:
        return time.time(), time.monotonic()

    def prune_locks(self, active_task_ids: Optional[set[str]] = None) -> int:
        """清理已完成任务残留的并发锁与时钟记录，防止长时间运行内存缓慢增长。"""
        removed = 0
        for key in list(self._locks.keys()):
            if active_task_ids is not None and key in active_task_ids:
                continue
            lock = self._locks.get(key)
            if lock is not None and not lock.locked():
                self._locks.pop(key, None)
                self._poll_clocks.pop(key, None)
                removed += 1
        return removed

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
    def _record_item_ownership(
        task: dict,
        item: dict,
        download_dir: str,
        file_path: str,
    ) -> None:
        norm_dir = os.path.normpath(os.path.abspath(str(download_dir)))
        norm_path = os.path.normpath(os.path.abspath(str(file_path)))
        owner_id = str(task.get("task_id") or task.get("owner_task_id") or "").strip()

        if norm_dir:
            task.setdefault("download_dir", norm_dir)
            item["download_dir"] = norm_dir
        if owner_id:
            task.setdefault("owner_task_id", owner_id)
            item["owner_task_id"] = owner_id
        item["disk_path"] = norm_path

        created_files = task.setdefault("created_files", [])
        if isinstance(created_files, list) and norm_path not in created_files:
            created_files.append(norm_path)

        ino = _lstat_inode(norm_path)
        if ino is not None:
            item["inode"] = ino
            inodes_map = task.setdefault("created_file_inodes", {})
            if isinstance(inodes_map, dict):
                inodes_map[norm_path] = ino

    @staticmethod
    def _prepare_item_disk(dest_dir: str, basename: str, item: dict, task: Optional[dict] = None, download_dir: str = "") -> str:
        """准备落盘路径：严格核验分片身份后保留有效 .aria2，不一致则隔离旧文件重下 (D02)。"""
        os.makedirs(dest_dir, exist_ok=True)
        file_path = os.path.join(dest_dir, basename)
        ctrl_path = f"{file_path}.aria2"
        expected_size = int(item.get("expected_size_bytes") or item.get("size_bytes") or 0)
        vol_id = str((task or {}).get("target_volume_id") or item.get("target_volume_id") or "").strip()
        cur_meta = partial_identity_for_item(item, target_volume_id=vol_id)
        existing_meta = _read_partmeta(file_path)

        identity_conflict = existing_meta is None
        conflict_reason = "unverified_partial"
        if existing_meta is not None:
            matched, reason = partial_identity_matches(existing_meta, cur_meta)
            if not matched:
                identity_conflict = True
                conflict_reason = reason

        if identity_conflict and (os.path.exists(file_path) or os.path.exists(ctrl_path)):
            _LOGGER.warning("partial identity mismatch (%s) for %s; isolating stale partial", conflict_reason, file_path)
            # Keep each unknown partial intact, including its original resume state.
            # Do not overwrite an earlier isolation copy or continue after a failed move.
            import uuid
            suffix = ".stale-" + uuid.uuid4().hex
            for old in (file_path, ctrl_path, _partmeta_path(file_path)):
                if os.path.lexists(old):
                    os.rename(old, old + suffix)

        if not identity_conflict and should_preserve_partial(file_path, expected_size):
            _write_partmeta(file_path, cur_meta)
            if task is not None:
                RollingDownloadCoordinator._record_item_ownership(
                    task, item, download_dir or dest_dir, file_path
                )
            else:
                ino = _lstat_inode(file_path)
                if ino is not None:
                    item["inode"] = ino
            return file_path

        # 仅清理无效/损坏的 .aria2 控制文件；同任务下未冲突残留让 aria2 接管，再刷新 .partmeta.json
        if os.path.exists(ctrl_path):
            try:
                os.remove(ctrl_path)
            except OSError as exc:
                _LOGGER.warning("failed to remove invalid .aria2 file %s: %s", ctrl_path, exc)

        _write_partmeta(file_path, cur_meta)
        if task is not None:
            RollingDownloadCoordinator._record_item_ownership(
                task, item, download_dir or dest_dir, file_path
            )
        else:
            ino = _lstat_inode(file_path)
            if ino is not None:
                item["inode"] = ino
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
        sync_task_lifecycle(task)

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
                self._prepare_item_disk(dest_dir, basename, item, task=task, download_dir=download_dir)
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

            norm_dl_dir = os.path.normpath(os.path.abspath(str(download_dir)))
            task["download_dir"] = norm_dl_dir
            owner_id = str(task.get("task_id") or task.get("owner_task_id") or "").strip()
            if owner_id:
                task.setdefault("owner_task_id", owner_id)
            task.setdefault("created_files", [])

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
            task_key = str(task.get("task_id") or id(task))
            if current_status in _TERMINAL_TASK_STATUSES:
                self._poll_clocks.pop(task_key, None)
                return True
            if current_status == "paused":
                self._sync_task_summary(task, total_speed=0)
                return True

            wall_now, mono_now = self._clock_pair()
            prev_clocks = self._poll_clocks.get(task_key)
            self._poll_clocks[task_key] = (wall_now, mono_now)
            wake_gap = bool(
                prev_clocks is not None
                and ((wall_now - prev_clocks[0]) - (mono_now - prev_clocks[1])) > 15.0
            )
            if wake_gap:
                task["last_wake_recovery_at"] = round(wall_now, 3)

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
                    expected_len = int(item.get("expected_size_bytes") or item.get("size_bytes") or 0)
                    disk_p = str(item.get("disk_path", "") or "").strip()
                    if not disk_p:
                        try:
                            c_dir, c_base = target_disk_path(download_dir, item)
                            disk_p = os.path.join(c_dir, c_base)
                        except ValueError:
                            disk_p = ""
                    if expected_len > 0 and t_len > 0 and t_len != expected_len:
                        item["status"] = "failed"
                        item["completed_bytes"] = t_len
                        item["last_error"] = (
                            f"文件 {item.get('name', '')} 实收长度 ({t_len}) 与预期长度 ({expected_len}) 不符，请校验或重下"
                        )
                        task["error_category"] = "size_mismatch"
                        task["first_failed_file"] = str(item.get("name", "") or "")
                        failed_errors.append(item["last_error"])
                        continue
                    item["status"] = "complete"
                    item["last_error"] = ""
                    final_size = max(t_len, c_len, int(item.get("size_bytes", 0) or 0))
                    if final_size > 0:
                        item["size_bytes"] = final_size
                        item["completed_bytes"] = final_size
                    if disk_p:
                        try:
                            self._record_item_ownership(task, item, download_dir, disk_p)
                        except ValueError:
                            pass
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
                        and (attempts < int(max_refreshes_per_file) or wake_gap)
                    )
                    if can_refresh:
                        if not wake_gap:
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
                            if (not wake_gap) and int(item.get("refresh_attempts", 0) or 0) >= int(max_refreshes_per_file):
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
            orig_created_files = copy.deepcopy(task.get("created_files")) if "created_files" in task else None
            orig_created_inodes = copy.deepcopy(task.get("created_file_inodes")) if "created_file_inodes" in task else None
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
                        try:
                            c_dir, c_base = target_disk_path(download_dir, item)
                            self._record_item_ownership(task, item, download_dir, os.path.join(c_dir, c_base))
                        except ValueError:
                            pass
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
                        self._prepare_item_disk(dest_dir, basename, item, task=task, download_dir=download_dir)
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
                    self._prepare_item_disk(dest_dir, basename, item, task=task, download_dir=download_dir)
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
                    if orig_created_files is None:
                        task.pop("created_files", None)
                    else:
                        task["created_files"] = orig_created_files
                    if orig_created_inodes is None:
                        task.pop("created_file_inodes", None)
                    else:
                        task["created_file_inodes"] = orig_created_inodes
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
