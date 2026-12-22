"""DeckHarbor — based on NewFreedeck."""
import asyncio, base64, contextlib, ctypes, fcntl, json, os, re, sys, tempfile, traceback, time, uuid
from typing import Optional
import decky

# ── Rust 扩展（可选加载）──────────────────

_core = None
try:
    _plugin_dir = os.path.dirname(os.path.abspath(__file__))
    _so_path = os.path.join(_plugin_dir, "py_modules", "libnewfreedeck_core.so")
    if os.path.exists(_so_path):
        import ctypes
        _core = ctypes.CDLL(_so_path)

        # 设置函数签名
        _core.nfc_load.argtypes = [ctypes.c_char_p, ctypes.c_size_t]
        _core.nfc_load.restype = None

        _core.nfc_query.argtypes = [ctypes.c_uint32, ctypes.c_uint32, ctypes.c_char_p]
        _core.nfc_query.restype = ctypes.c_void_p

        _core.nfc_sign.argtypes = [ctypes.c_char_p]*4 + [ctypes.c_char_p, ctypes.c_uint32]
        _core.nfc_sign.restype = ctypes.c_int32

        _core.nfc_md5.argtypes = [ctypes.c_char_p]
        _core.nfc_md5.restype = ctypes.c_void_p

        _core.nfc_free.argtypes = [ctypes.c_void_p]
        _core.nfc_free.restype = None

        # 下载引擎
        _core.nfc_download_init.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
        _core.nfc_download_init.restype = ctypes.c_int
        _core.nfc_download_start.argtypes = [ctypes.c_char_p]*4
        _core.nfc_download_start.restype = ctypes.c_void_p
        _core.nfc_download_poll.argtypes = [ctypes.c_char_p]
        _core.nfc_download_poll.restype = ctypes.c_void_p
        _core.nfc_download_cancel.argtypes = [ctypes.c_char_p]
        _core.nfc_download_cancel.restype = ctypes.c_int

        # 解压引擎
        _core.nfc_extract_init.argtypes = [ctypes.c_char_p]
        _core.nfc_extract_init.restype = ctypes.c_int
        _core.nfc_extract_detect.argtypes = [ctypes.c_char_p]
        _core.nfc_extract_detect.restype = ctypes.c_void_p
        _core.nfc_extract_start.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_char_p]
        _core.nfc_extract_start.restype = ctypes.c_void_p
        _core.nfc_extract_poll.argtypes = [ctypes.c_char_p]
        _core.nfc_extract_poll.restype = ctypes.c_void_p
        _core.nfc_extract_cancel.argtypes = [ctypes.c_char_p]
        _core.nfc_extract_cancel.restype = ctypes.c_int
        _core.nfc_extract_list.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
        _core.nfc_extract_list.restype = ctypes.c_void_p

        # Steam 导入引擎
        _core.nfc_steam_add_shortcut.argtypes = [ctypes.c_char_p]
        _core.nfc_steam_add_shortcut.restype = ctypes.c_void_p
        _core.nfc_steam_discover_exe.argtypes = [ctypes.c_char_p, ctypes.c_char_p]
        _core.nfc_steam_discover_exe.restype = ctypes.c_void_p
        _core.nfc_steam_get_steam_id.argtypes = []
        _core.nfc_steam_get_steam_id.restype = ctypes.c_void_p

        decky.logger.info("Rust core loaded: nfc_load nfc_query nfc_sign nfc_md5 + download + extract + steam")
except Exception as e:
    decky.logger.warning("Rust core not loaded: %s", e)

from download_engine import DownloadEngine
from steam_shortcuts import write_shortcuts

_rust_download = False

# ── SteamGridDB ───────────────────────────

SGDB_API_KEY = os.environ.get("DECKHARBOR_SGDB_API_KEY", "").strip()
SGDB_API_BASE = "https://www.steamgriddb.com/api/v2"
DEFAULT_SHORTCUT_COMPAT_TOOL = "proton_experimental"
LOGIN_CACHE_TTL_SECONDS = 15.0

# ── JSON 响应辅助 ────────────────────────

def _write_json_cache(path: str, items: list) -> None:
    """线程池安全地将目录写入缓存文件。"""
    import json as _json
    with open(path, "w", encoding="utf-8") as f:
        _json.dump(items, f, ensure_ascii=False)


def _setup_loop_monitor() -> None:
    """监控事件循环卡顿，超过 1 秒的同步操作会记录警告日志。

    不影响性能（仅在 debug 模式下启用慢回调检测）。
    """
    try:
        loop = asyncio.get_event_loop()
        slow_threshold = 1.0  # 超过 1 秒记录警告
        if hasattr(loop, "slow_callback_duration"):
            loop.slow_callback_duration = slow_threshold
            decky.logger.info("event loop slow callback monitor: %.1fs threshold", slow_threshold)
    except Exception:
        pass


_SOCKET_CREDENTIAL_PARAM_RE = re.compile(
    r"(?i)(^|[?&;\s])(access_token|refresh_token|session_key|sessionkey|session_secret|bduss|stoken|authorization)=([^&\s\"'<>]+)"
)
_SOCKET_SECRET_PARAM_RE = re.compile(
    r"(?i)(?:(^|[?&;\s])(access_token|refresh_token|session_key|sessionkey|session_secret|signature|x-amz-signature|x-amz-security-token|sig|sign|bduss|stoken|token|secret|password|passcode|pwd|authorization)|(^|[?&;])(p))=([^&\s\"'<>]+)"
)
_SOCKET_HEADER_SECRET_RE = re.compile(
    r"(?i)(^|[\r\n\s,(])(cookie|authorization|accesstoken|x-auth-token)\s*:\s*([^\r\n]+)"
)
_SOCKET_URL_USERINFO_RE = re.compile(r"(https?://)([^\s/@:]+):([^\s/@]+)@")


def _redact_socket_secret_match(m: re.Match) -> str:
    prefix = m.group(1) if m.group(2) else (m.group(3) or "")
    key = m.group(2) or m.group(4) or ""
    return f"{prefix}{key}=[REDACTED]"


def _redact_log_target(value: str) -> str:
    """日志输出专用：移除 URL 查询参数、片段与账号密码，保留可排障主机与路径。"""
    text = str(value or "").strip()
    if text.lower().startswith(("http://", "https://")):
        from urllib.parse import urlsplit
        try:
            parts = urlsplit(text)
            host = parts.hostname or ""
            port = f":{parts.port}" if parts.port else ""
            safe = f"{parts.scheme}://{host}{port}{parts.path or '/'}"
            return safe[:160]
        except Exception:
            pass
    return _sanitize_for_socket(text)[:160]


def _sanitize_for_socket(obj, _depth=0, _key=""):
    """递归清洗 surrogate 字符与外泄的 URL 凭据，保证可被 utf-8 编码安全写入 socket。"""
    if _depth > 100:
        return str(obj)[:256] if isinstance(obj, str) else "[...]"
    if isinstance(obj, str):
        s = obj
        if not s.isascii() and any(0xD800 <= ord(ch) <= 0xDFFF for ch in s):
            s = ''.join('_' if 0xD800 <= ord(ch) <= 0xDFFF else ch for ch in s)
        if "=" in s or ":" in s:
            s = _SOCKET_URL_USERINFO_RE.sub(r"\1[REDACTED]@", s)
            # 目录条目下发给安装弹层的 down_url 需保留直链签名及公开密码参数，仍剥离会话令牌与凭据头。
            if _key == "down_url":
                s = _SOCKET_CREDENTIAL_PARAM_RE.sub(r"\1\2=[REDACTED]", s)
            else:
                s = _SOCKET_SECRET_PARAM_RE.sub(_redact_socket_secret_match, s)
            s = _SOCKET_HEADER_SECRET_RE.sub(r"\1\2: [REDACTED]", s)
        return s
    if isinstance(obj, dict):
        return {k: _sanitize_for_socket(v, _depth + 1, str(k or "").lower()) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_for_socket(v, _depth + 1, _key) for v in obj]
    return obj

def _fix_fs_path(path_str: str) -> str:
    """还原 os.walk 读到的损坏中文路径（GBK 文件名），并同步将磁盘原文件重命名为 UTF-8。

    7zz 在 UTF-8 系统解压 GBK zip 时，文件名被 surrogateescape 读取（产生 \\udcXX 范围字符）。
    若只返回 UTF-8 字符串却不重命名磁盘上的实际文件/目录，后续模拟器按 UTF-8 路径启动会报文件不存在。
    """
    if not isinstance(path_str, str) or not any(0xDC80 <= ord(ch) <= 0xDCFF for ch in path_str):
        return path_str
    try:
        raw = path_str.encode('utf-8', 'surrogateescape')
    except Exception:
        return path_str
    for enc in ('utf-8', 'gbk', 'gb18030', 'big5'):
        try:
            fixed = raw.decode(enc)
            # 解码成功且没有再次产生 surrogate 才采用
            if not any(0xD800 <= ord(ch) <= 0xDFFF for ch in fixed):
                fixed_bytes = fixed.encode('utf-8')
                if raw != fixed_bytes and os.path.exists(raw) and not os.path.exists(fixed_bytes):
                    try:
                        # 逐级尝试把包含非 UTF-8 字节的路径段重命名为 UTF-8
                        cur_raw = b"/" if raw.startswith(b"/") else b""
                        parts = [p for p in raw.split(b"/") if p]
                        for part in parts:
                            next_raw = os.path.join(cur_raw, part)
                            try:
                                part.decode('utf-8')
                                cur_raw = next_raw
                            except UnicodeDecodeError:
                                dec_part = part.decode(enc).encode('utf-8')
                                next_fixed = os.path.join(cur_raw, dec_part)
                                if os.path.exists(next_raw) and not os.path.exists(next_fixed):
                                    os.rename(next_raw, next_fixed)
                                cur_raw = next_fixed if os.path.exists(next_fixed) else next_raw
                        return cur_raw.decode('utf-8', 'surrogateescape')
                    except OSError:
                        return path_str
                return fixed
        except Exception:
            continue
    return path_str


def _ok(data=None):
    try:
        return {"status": "success", "data": _sanitize_for_socket(data or {})}
    except Exception:
        return {"status": "success", "data": {}}

def _err(message: str, data=None):
    try:
        return {"status": "error", "message": _sanitize_for_socket(str(message)), "data": _sanitize_for_socket(data or {})}
    except Exception:
        return {"status": "error", "message": "internal error", "data": {}}

async def _callable_guard(coro, timeout: float = 15.0, name: str = ""):
    """包装 callable 协程，确保超时返回错误而非永久阻塞。

    所有可能长时间运行的 callable 方法都应使用此防护。
    超时后返回统一错误响应，避免 callable Future 永不 resolve。
    """
    try:
        return await asyncio.wait_for(coro, timeout=timeout)
    except asyncio.TimeoutError:
        if name:
            decky.logger.warning("callable(%s) timed out after %.1fs", name, timeout)
        return _err("操作超时，请重试")
    except Exception as e:
        if name:
            decky.logger.error("callable(%s) error: %s", name, e)
        return _err(str(e))


def _split_archive_base(filename: str) -> str:
    """检测分卷压缩包，返回基础名（不含分卷后缀）。

    匹配模式:
      game.7z.001 / game.7z.002 → "game.7z"
      game.part1.rar / game.part2.rar → "game"
      game.zip.001 → "game.zip"
      game.001 / game.002 → "game"
      game.z01 / game.z02 → "game"          ← split ZIP (.z01-.z99)

    如果不是分卷包，返回空字符串。
    """
    import re
    name = str(filename or "")
    # 模式 1: .xxx.001, .xxx.002 ... (例如 .7z.001, .zip.001, .rar.001)
    m = re.match(r"^(.+\.(?:7z|zip|rar|iso|gz|bz2|xz))\.(\d{2,4})$", name, re.I)
    if m:
        return m.group(1)
    # 模式 2: .partN.rar, .partNN.rar
    m = re.match(r"^(.+)\.part(\d+)\.(rar|7z|zip)$", name, re.I)
    if m:
        return m.group(1)
    # 模式 3: .rNN, .NNN (WinRAR 分卷)
    m = re.match(r"^(.+)\.r(\d{2,4})$", name, re.I)
    if m:
        return m.group(1)
    # 模式 4: .001, .002 (无扩展名分卷)
    m = re.match(r"^(.+)\.(\d{3,4})$", name)
    if m:
        base = m.group(1)
        ext = m.group(2)
        # 排除版本号：.v001 或 .v1 不是分卷
        if not re.search(r"\.v\d+$", base, re.I):
            # 检查是否有同名的非分卷文件
            return base
    # 模式 5: .z01, .z02 ... (split ZIP 分卷，主文件为 base.zip)
    m = re.match(r"^(.+)\.z(\d{2,4})$", name, re.I)
    if m:
        return m.group(1)
    return ""


# ── 状态目录 ─────────────────────────────

def _try_int(val, default=0):
    try: return int(val)
    except (TypeError, ValueError): return default


# ── 游戏分组合并 ────────────────────────

def _normalize_title_key(raw: str) -> str:
    """构造稳定分组键。去掉版本后缀，提取核心英文名或中文标题。"""
    raw = re.sub(r'\s+', ' ', str(raw or '')).strip()
    if not raw:
        return ''
    parts = [p.strip() for p in re.split(r'[/|｜]', raw) if p.strip()]
    eng_parts = [p for p in parts if re.search(r'[A-Za-z]', p)]
    eng = eng_parts[-1] if eng_parts else ''
    if eng and len(eng) > 6:
        key = re.sub(r'[\u2010-\u2015]', '-', eng)
        key = re.sub(r'[^A-Za-z0-9]+', ' ', key).strip().lower()
        key = re.sub(r'\b(digital\s+deluxe|deluxe|gold|ultimate|complete|definitive|collector|premium)\s+edition\b', '', key)
        key = re.sub(r'\s+edition\b', '', key)
        return re.sub(r'\s+', ' ', key).strip()
    cn = parts[0] if parts else raw
    key = re.sub(r'\s+', ' ', cn)
    key = re.sub(r'(?:\s*[（(【\[].*?[）)】\]])+$', '', key).strip()
    key = re.sub(r'(数字豪华版|豪华版|黄金版|终极版|完整版|完全版|决定版|年度版|传奇版|典藏版|加强版)\s*$', '', key).strip()
    return key.lower() if key else ''


def _has_disc_marker(text: str) -> bool:
    """检测文本中是否含有多光盘标记。"""
    return bool(re.search(
        r'(disc|disk|cd|dvd|umd|[ABCD一二三四]盘)',
        str(text or ''),
        re.IGNORECASE
    ))


def _extract_disc_order(text: str) -> int:
    """从文本中提取光盘序号（用于多盘排序）。"""
    t = str(text or '').strip()
    # Disc 1 / Disk 2 / CD 3 / DVD 4 / UMD 5
    m = re.search(r'(?:disc|disk|cd|dvd|umd)[\s._-]*(\d+)', t, re.IGNORECASE)
    if m:
        return int(m.group(1))
    # A盘 / B盘 / C盘 / D盘
    m = re.search(r'([ABCDabcd])盘', t)
    if m:
        return ord(m.group(1).upper()) - 64
    # 一盘 / 二盘 / 三盘 / 四盘
    cn_map = {'一': 1, '二': 2, '三': 3, '四': 4}
    m = re.search(r'([一二三四])盘', t)
    if m:
        return cn_map.get(m.group(1), 999)
    return 999


def _group_catalog_items(items: list[dict]) -> list[dict]:
    """将同一游戏的不同版本合并为一条记录（variants 数组）。"""
    groups: dict[str, list[dict]] = {}
    for g in items:
        plat = str(g.get('platform', '') or '').strip().lower() or 'unknown'
        title_key = str(g.get('title_zh', '') or g.get('title_en', '') or g.get('title', '')).strip()
        key = f'{plat}:{g.get("source_id", "legacy")}:{_normalize_title_key(title_key)}'
        if not key:
            key = f'{plat}:misc:{g.get("game_id", "")}'
        groups.setdefault(key, []).append(g)

    result: list[dict] = []
    for _key, variants in groups.items():
        if len(variants) == 1:
            result.append(variants[0])
            continue

        # 排序：多光盘优先、高级版沉底、大体积优先
        def _sort_key(g):
            title = str(g.get('title', ''))
            version = str(g.get('version', ''))
            ver_match = re.search(r'v?(\d+(?:[._-]\d+)*)', version or title)
            ver_parts = tuple(
                -int(p) for p in
                (ver_match.group(1).replace('.', ' ').replace('_', ' ').replace('-', ' ').split())
                if p.isdigit()
            ) if ver_match else ()
            tlower = title.lower()
            is_premium = 1 if re.search(
                r'(豪华|deluxe|gold|ultimate|complete|collector|premium|definitive|传奇|典藏|年度|加强)',
                tlower
            ) else 0
            disc_order = _extract_disc_order(title)
            disc_order = disc_order if disc_order != 999 else _extract_disc_order(str(g.get('version', '')))
            return (
                0 if disc_order != 999 else 1,  # 有光盘号优先
                disc_order,
                0 if ver_parts else 1,
                ver_parts,
                is_premium,
                len(title),
                -_try_int(g.get('size_bytes')),
            )
        variants.sort(key=_sort_key)

        primary = variants[0].copy()
        primary['grouped'] = True
        primary['variant_count'] = len(variants)
        primary['variants'] = variants
        # 多光盘检测
        disc_count = sum(1 for v in variants if _has_disc_marker(
            str(v.get('title', '')) + str(v.get('version', ''))
        ))
        primary['multi_disc'] = disc_count > 1
        primary['disc_count'] = disc_count if disc_count > 1 else 1
        result.append(primary)

    return result


# steamID64 → steamID3 (AccountID) 之差
STEAM_ID64_BASE = 76561197960265728

def _state_dir():
    home = os.environ.get("DECKY_USER_HOME", os.path.expanduser("~"))
    return os.path.join(home, ".local", "share", "NewFreedeck")

import logging
import logging.handlers

def _setup_plugin_log(state_dir: str) -> None:
    """将所有 decky.logger 输出双写至 plugin.log（每行即时刷盘）。

    文件路径: ~/.local/share/NewFreedeck/plugin.log
    限制: 单文件 5 MiB，保留 2 个备份（总计 15 MiB）。
    """
    log_path = os.path.join(state_dir, "plugin.log")
    try:
        handler = logging.handlers.RotatingFileHandler(
            log_path,
            maxBytes=5 * 1024 * 1024,
            backupCount=2,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter(
            fmt="%(asctime)s [%(levelname)s] %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        ))
        handler.setLevel(logging.DEBUG)
        # 让每条日志立即刷入磁盘，避免缓冲丢失
        try:
            handler.stream.reconfigure(write_through=True)
        except Exception:
            pass

        root_logger = logging.getLogger()
        root_logger.addHandler(handler)
        decky.logger.info("plugin log file: %s", log_path)
    except Exception as e:
        decky.logger.warning("failed to setup plugin log file: %s", e)


def _tail_file(path: str, n: int) -> str:
    """读取文件尾部 N 行（高效，不将整个文件读入内存）。"""
    import collections
    with open(path, "rb") as f:
        # 从文件末尾向前扫描换行符
        f.seek(0, 2)  # EOF
        file_size = f.tell()
        if file_size == 0:
            return ""
        chunk_size = 4096
        lines_found: list[bytes] = []
        pos = file_size
        while pos > 0 and len(lines_found) <= n:
            read_size = min(chunk_size, pos)
            pos -= read_size
            f.seek(pos)
            chunk = f.read(read_size)
            # 在 chunk 中拆分行（反向处理）
            if pos == 0:
                lines_found[0:0] = chunk.split(b"\n")
            else:
                # 第一个元素可能是部分行，需要与之前的数据拼接
                if lines_found:
                    lines_found[0] = chunk.split(b"\n")[-1] + lines_found[0]
                    lines_found[0:0] = chunk.split(b"\n")[:-1]
                else:
                    lines_found[0:0] = chunk.split(b"\n")
        # 返回最后 n 行
        result = b"\n".join(lines_found[-n:]).decode("utf-8", errors="replace")
        return result

def _find_steam_userdata_dir() -> str:
    """返回当前登录 Steam 用户的 userdata 目录。"""
    from steam_shortcuts import find_active_steam_user_dir

    home = os.path.expanduser("~")
    steam_root = os.path.join(home, ".local", "share", "Steam")
    userdata_base = os.path.join(steam_root, "userdata")
    info = find_active_steam_user_dir(steam_root, strict=False)
    user_dir = str(info.get("user_dir") or "").strip()
    return user_dir or userdata_base


_ORIG_FIND_STEAM_USERDATA_DIR = _find_steam_userdata_dir


def _resolve_steam_userdata_for_write() -> tuple[str, str]:
    """写 shortcuts/compatdata 前解析活跃账号；存在多账号歧义时不猜测。"""
    if _find_steam_userdata_dir is not _ORIG_FIND_STEAM_USERDATA_DIR:
        resolved = _find_steam_userdata_dir()
        return (resolved, "" if resolved else "userdata_not_found")
    from steam_shortcuts import find_active_steam_user_dir

    home = os.path.expanduser("~")
    steam_root = os.path.join(home, ".local", "share", "Steam")
    info = find_active_steam_user_dir(steam_root, strict=True)
    if info.get("ambiguous") or not info.get("user_dir"):
        return ("", str(info.get("reason") or "ambiguous_steam_accounts"))
    return (str(info["user_dir"]), "")

def _url_encode_rfc3986(s: str) -> str:
    """URL 编码（RFC 3986），保留安全字符"""
    import urllib.parse
    return urllib.parse.quote(s, safe="")

def _wrap_text(text: str, max_chars: int) -> list:
    """将长文本按 max_chars 拆分为多行"""
    if len(text) <= max_chars:
        return [text]
    lines = []
    current = ""
    for ch in text:
        if len(current) >= max_chars:
            lines.append(current)
            current = ""
        current += ch
    if current:
        lines.append(current)
    return lines


def _safe_path_component(value: str, fallback: str = "item") -> str:
    """清洗路径片段，避免非法字符、目录穿越和过长目录名。"""
    import re
    def _clean(raw: str) -> str:
        text = str(raw or "").strip().replace("\\", "/").split("/")[-1]
        text = re.sub(r'[\x00-\x1f<>:"|?*]+', " ", text)
        text = re.sub(r"\s+", " ", text).strip(" .")
        return "" if text in ("", ".", "..") else text[:80]
    return _clean(value) or _clean(fallback) or "item"


def _archive_display_name(path_or_name: str) -> str:
    """从归档路径推导稳定的展示名。"""
    name = os.path.basename(str(path_or_name or ""))
    split_base = _split_archive_base(name)
    if split_base:
        name = split_base
    known_exts = {".7z", ".zip", ".rar", ".tar", ".gz", ".bz2", ".xz", ".iso"}
    while True:
        stem, ext = os.path.splitext(name)
        if not ext or ext.lower() not in known_exts:
            break
        name = stem
    return name or os.path.basename(str(path_or_name or ""))


_GENERIC_ARCHIVE_NAMES = frozenset({
    "pc", "game", "setup", "install", "data", "pack", "download", "archive", "disk", "cd",
})
_ARCHIVE_NOTE_PWD_RE = re.compile(
    r"(?:压缩包密码|解压密码|提取密码|archive\s*password|unzip\s*password|(?<![不无没])密码(?=\s*[:：=]))\s*[:：=]?\s*([!-~\u4e00-\u9fff]+)",
    re.I,
)
_EMPTY_PWD_MARKERS = frozenset({"", "无", "无密码", "没有", "none", "null", "n/a", "-"})


def _extract_archive_password_candidates(*texts: str) -> list[str]:
    """从目录备注等文本中提取压缩包解压密码候选列表，跳过“无”等占位词。"""
    found: list[str] = []
    seen: set[str] = set()
    for raw in texts:
        text = str(raw or "").strip()
        if not text:
            continue
        for match in _ARCHIVE_NOTE_PWD_RE.finditer(text):
            pwd = str(match.group(1) or "").strip()
            # 备注中经常出现 “压缩包密码：123 | 访问码缺失...” 或带全角分隔符，截断分隔符后部分
            pwd = re.split(r"[|｜,，;；)）\]】]", pwd, maxsplit=1)[0].strip()
            if pwd.lower() in _EMPTY_PWD_MARKERS or pwd in seen:
                continue
            seen.add(pwd)
            found.append(pwd)
    return found


def _build_extract_dir_name(task: dict, archive_file: str) -> str:
    """生成英文安装目录名（不用 game_id 命名）。

    优先级: 压缩包英文名 > 英文标题 (title_en) > game_id 兜底
    避免中文目录名以确保模拟器/Proton 兼容性；若归档名为通用占位名（如 PC.zip）则优先英文标题。
    """
    archive_name = _archive_display_name(archive_file)
    title_en = str(task.get("game_title_en", "") or "").strip()

    # 1. 压缩包名是纯 ASCII 且非通用占位名（如 PC.zip / game.zip）→ 直接使用
    if (
        archive_name
        and archive_name.lower() not in _GENERIC_ARCHIVE_NAMES
        and all(ord(c) < 128 for c in archive_name)
        and not archive_name.isdigit()
    ):
        return _safe_path_component(archive_name, fallback="game")

    # 2. 英文标题
    if title_en and all(ord(c) < 128 for c in title_en):
        return _safe_path_component(title_en, fallback="game")

    # 3. 退回纯 ASCII 压缩包名
    if archive_name and all(ord(c) < 128 for c in archive_name) and not archive_name.isdigit():
        return _safe_path_component(archive_name, fallback="game")

    # 4. 兜底 game_id
    game_id = str(task.get("game_id", "") or "").strip()
    if game_id:
        return _safe_path_component(game_id, fallback="game")

    return _safe_path_component(archive_name, fallback="game")


def _normalize_shortcut_path(value: str) -> str:
    text = str(value or "").strip().strip('"')
    if not text:
        return ""
    return os.path.normcase(os.path.normpath(text))


def _shortcut_runtime_appid(shortcut: dict) -> int:
    return (int(shortcut.get("appid", 0)) & 0xffffffff) | 0x80000000


def _shortcut_appid_matches(entry: dict, appid) -> bool:
    """shortcuts.vdf 的 appid 是 signed int32（负数），前端回传是 unsigned（正数）。
    统一按低 32 位比较，双向兼容。"""
    try:
        v = int(entry.get("appid", 0) or 0)
        a = int(appid or 0)
        return (v & 0xFFFFFFFF) == (a & 0xFFFFFFFF)
    except Exception:
        return False


def _shortcut_display_name(shortcut: dict) -> str:
    return str(shortcut.get("AppName", "") or "").strip()


def _resolve_shortcut_duplicates(
    shortcuts_path: str,
    exe_path: str,
    desired_title: str = "",
    *,
    launch_options: str = "",
    game_id: str = "",
    rom_path: str = "",
    managed_appid: int = 0,
    owned_appids: set[int] | None = None,
) -> dict | None:
    """查找并仅收敛同一程序/参数/工作目录/ROM 的插件归属重复快捷方式。"""
    from installed_games import resolve_shortcut_duplicates

    return resolve_shortcut_duplicates(
        shortcuts_path,
        exe_path,
        desired_title,
        launch_options=launch_options,
        game_id=game_id,
        rom_path=rom_path,
        managed_appid=managed_appid,
        owned_appids=owned_appids,
    )


def _normalize_image_format(value: str) -> str:
    fmt = str(value or "").strip().lower().lstrip(".")
    if fmt == "jpeg":
        return "jpg"
    if fmt in {"png", "jpg", "webp", "gif"}:
        return fmt
    return ""


def _guess_image_format(url: str = "", content_type: str = "", data: bytes = b"") -> str:
    import urllib.parse

    ctype = str(content_type or "").lower()
    if "png" in ctype:
        return "png"
    if "jpeg" in ctype or "jpg" in ctype:
        return "jpg"
    if "webp" in ctype:
        return "webp"
    if "gif" in ctype:
        return "gif"

    path = urllib.parse.urlparse(str(url or "")).path
    ext = _normalize_image_format(os.path.splitext(path)[1])
    if ext:
        return ext

    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "webp"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    return "png"


def _write_grid_artwork(grid_dir: str, appid: int, stem: str, data: bytes, image_format: str) -> str:
    os.makedirs(grid_dir, exist_ok=True)
    normalized = _normalize_image_format(image_format) or "png"
    for ext in ("png", "jpg", "webp", "gif"):
        stale_path = os.path.join(grid_dir, f"{appid}{stem}.{ext}")
        if ext != normalized and os.path.exists(stale_path):
            try:
                os.remove(stale_path)
            except OSError:
                pass
    out_path = os.path.join(grid_dir, f"{appid}{stem}.{normalized}")
    with open(out_path, "wb") as fh:
        fh.write(data)
    return out_path


def _http_ssl_context():
    """为 aiohttp/urllib 提供稳定的 CA 证书上下文。"""
    import ssl
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def _http_connector_lax():
    """宽松 TLS 连接器（不校验证书）。

    deck 上部分主机（steamcommunity 等）证书链校验失败（系统 CA 包
    或网络环境问题），此时降级到不校验通道重试——只用于读取公开的
    搜索/图片接口，不涉及任何凭据。
    """
    import aiohttp, ssl
    try:
        return aiohttp.TCPConnector(ssl=ssl._create_unverified_context())
    except Exception:
        return aiohttp.TCPConnector(ssl=False)


def _http_connectors():
    """返回 (首选校验连接器, 宽松回退连接器) 迭代器。"""
    import aiohttp
    return [aiohttp.TCPConnector(ssl=_http_ssl_context()), _http_connector_lax()]


def _steam_root_from_userdata_dir(userdata_dir: str) -> str:
    normalized = os.path.realpath(os.path.expanduser(str(userdata_dir or "").strip()))
    if not normalized:
        return ""
    return os.path.dirname(os.path.dirname(normalized))


def _steam_config_vdf_path_from_userdata_dir(userdata_dir: str) -> str:
    steam_root = _steam_root_from_userdata_dir(userdata_dir)
    if not steam_root:
        return ""
    return os.path.join(steam_root, "config", "config.vdf")


def _lock_file_path(path: str) -> str:
    normalized = os.path.realpath(os.path.expanduser(str(path or "").strip()))
    directory = os.path.dirname(normalized)
    basename = os.path.basename(normalized)
    return os.path.join(directory, f".newfreedeck-lock-{basename}")


@contextlib.contextmanager
def _exclusive_file_lock(path: str):
    lock_path = _lock_file_path(path)
    os.makedirs(os.path.dirname(lock_path), exist_ok=True)
    with open(lock_path, "a+", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def _atomic_write_text(path: str, content: str) -> None:
    target = os.path.realpath(os.path.expanduser(str(path or "").strip()))
    directory = os.path.dirname(target)
    os.makedirs(directory, exist_ok=True)

    mode = 0o644
    try:
        mode = int(os.stat(target).st_mode) & 0o777
    except Exception:
        pass

    fd, temp_path = tempfile.mkstemp(prefix=".newfreedeck-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(str(content or ""))
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(temp_path, mode)
        os.replace(temp_path, target)
    except Exception:
        try:
            os.remove(temp_path)
        except OSError:
            pass
        raise


def _compat_mapping_entry_text(app_id: int, compat_tool: str) -> str:
    app_id_unsigned = int(app_id) & 0xFFFFFFFF
    tool_name = str(compat_tool or "").strip() or DEFAULT_SHORTCUT_COMPAT_TOOL
    return (
        f'\n\t\t\t\t\t"{app_id_unsigned}"\n'
        f"\t\t\t\t\t{{\n"
        f'\t\t\t\t\t\t"name"\t\t"{tool_name}"\n'
        f'\t\t\t\t\t\t"config"\t\t""\n'
        f'\t\t\t\t\t\t"priority"\t\t"250"\n'
        f"\t\t\t\t\t}}"
    )


def _set_shortcut_compat_tool(userdata_dir: str, app_id: int, compat_tool: str = DEFAULT_SHORTCUT_COMPAT_TOOL) -> dict:
    import re

    config_path = _steam_config_vdf_path_from_userdata_dir(userdata_dir)
    if not config_path or not os.path.isfile(config_path):
        return {"ok": False, "changed": False, "message": f"config.vdf 不存在: {config_path or '(empty)'}"}

    app_id_unsigned = int(app_id) & 0xFFFFFFFF
    app_id_str = str(app_id_unsigned)
    tool_name = str(compat_tool or "").strip() or DEFAULT_SHORTCUT_COMPAT_TOOL

    try:
        with _exclusive_file_lock(config_path):
            with open(config_path, "r", encoding="utf-8", errors="ignore") as fh:
                content = fh.read()

            marker = '"CompatToolMapping"'
            marker_pos = content.find(marker)
            compat_entry = _compat_mapping_entry_text(app_id_unsigned, tool_name)

            if marker_pos >= 0:
                brace_pos = content.find("{", marker_pos)
                if brace_pos < 0:
                    return {"ok": False, "changed": False, "message": "CompatToolMapping 结构异常"}

                entry_pattern = re.compile(rf'\s*"{re.escape(app_id_str)}"\s*\{{[^}}]*\}}', re.DOTALL)
                if entry_pattern.search(content):
                    updated = entry_pattern.sub(compat_entry, content, count=1)
                else:
                    updated = content[: brace_pos + 1] + compat_entry + content[brace_pos + 1 :]
            else:
                steam_marker = '"Steam"'
                steam_pos = content.find(steam_marker)
                if steam_pos < 0:
                    return {"ok": False, "changed": False, "message": 'config.vdf 中缺少 "Steam" 配置块'}
                steam_brace_pos = content.find("{", steam_pos)
                if steam_brace_pos < 0:
                    return {"ok": False, "changed": False, "message": '"Steam" 配置块结构异常'}
                compat_block = (
                    '\n\t\t\t\t"CompatToolMapping"\n'
                    '\t\t\t\t{'
                    f"{compat_entry}\n"
                    '\t\t\t\t}'
                )
                updated = content[: steam_brace_pos + 1] + compat_block + content[steam_brace_pos + 1 :]

            if updated == content:
                return {"ok": True, "changed": False, "compat_tool": tool_name, "message": "兼容层映射保持不变"}

            _atomic_write_text(config_path, updated)
    except Exception as e:
        return {"ok": False, "changed": False, "compat_tool": tool_name, "message": f"写入兼容层映射失败: {e}"}

    return {"ok": True, "changed": True, "compat_tool": tool_name, "message": f"已设置兼容层: {tool_name}"}


def _inject_pc_lsfg_prefix(shortcuts_path: str, appid: int, *, lsfg_enabled: bool | None = None) -> dict:
    """为 PC 游戏快捷方式注入 LSFG 启动前缀（仅在开启且已安装时注入，绝不重复包装）(L08)。"""
    if lsfg_enabled is False:
        return {"ok": True, "injected": False, "message": "LSFG 开关已关闭，保留原启动参数"}
    home = os.environ.get("DECKY_USER_HOME", "") or os.path.expanduser("~")
    lsfg_script = os.path.join(home, "lsfg")
    lsfg_lib = os.path.join(home, ".local", "lib", "liblsfg-vk.so")
    if not (os.path.isfile(lsfg_script) or os.path.isfile(lsfg_lib)):
        return {"ok": False, "injected": False, "message": f"lsfg-vk 未检测到（{lsfg_script} / {lsfg_lib}），跳过 LSFG 注入"}
    try:
        from installed_games import normalize_lsfg_launch_options
        from vdf import binary_load
        with open(shortcuts_path, "rb") as f:
            vdf_data = binary_load(f, raise_on_remaining=True)
        found = False
        changed = False
        for _idx, _entry in vdf_data.get("shortcuts", {}).items():
            if isinstance(_entry, dict) and _shortcut_appid_matches(_entry, appid):
                _cur = str(_entry.get("LaunchOptions") or "").strip()
                _next = normalize_lsfg_launch_options(_cur, lsfg_enabled=True, has_lsfg=True, platform="pc")
                if _next != _cur:
                    _entry["LaunchOptions"] = _next
                    changed = True
                found = True
                break
        if not found:
            return {"ok": False, "injected": False, "message": f"appid={appid} 未在 shortcuts.vdf 中找到"}
        if changed:
            write_shortcuts(shortcuts_path, vdf_data)
        return {"ok": True, "injected": changed, "message": f"已规范化 LSFG 前缀 appid={appid}"}
    except Exception as e:
        return {"ok": False, "injected": False, "message": f"LSFG 注入失败: {e}"}


# ── PC 游戏存档扫描辅助 ──────────────

def _load_steam_shortcuts() -> list[dict]:
    """读取 Steam shortcuts.vdf，返回所有已添加的非 Steam 游戏列表。"""
    userdata = _find_steam_userdata_dir()
    shortcuts_path = os.path.join(userdata, "config", "shortcuts.vdf")
    if not os.path.isfile(shortcuts_path):
        return []
    try:
        from vdf import binary_load
        with open(shortcuts_path, "rb") as f:
            data = binary_load(f)
        result: list[dict] = []
        for key, entry in data.get("shortcuts", {}).items():
            if isinstance(entry, dict):
                appid = int(entry.get("appid", 0) or 0)
                entry["_appid"] = appid
                result.append(entry)
        return result
    except Exception:
        return []


def _get_installed_steam_appids() -> list[int]:
    """获取所有已安装的 Steam 游戏 AppID（通过解析 libraryfolders.vdf）。"""
    home = os.path.expanduser("~")
    steam_root = os.path.join(home, ".local", "share", "Steam")
    library_vdf = os.path.join(steam_root, "steamapps", "libraryfolders.vdf")
    appids: list[int] = []
    if not os.path.isfile(library_vdf):
        return appids
    try:
        from vdf import binary_load
        with open(library_vdf, "rb") as f:
            data = binary_load(f)
        for _key, folder in data.get("libraryfolders", {}).items():
            if isinstance(folder, dict):
                apps = folder.get("apps", {})
                if isinstance(apps, dict):
                    for appid_str in apps:
                        try:
                            appids.append(int(appid_str))
                        except (ValueError, TypeError):
                            pass
    except Exception:
        pass
    return appids


def _get_steam_game_install_dir(appid: int) -> str:
    """获取 Steam 游戏的安装目录（通过 appmanifest）。"""
    home = os.path.expanduser("~")
    steam_root = os.path.join(home, ".local", "share", "Steam")
    manifest_path = os.path.join(steam_root, "steamapps", f"appmanifest_{appid}.acf")
    if not os.path.isfile(manifest_path):
        # 尝试其他 library
        library_vdf = os.path.join(steam_root, "steamapps", "libraryfolders.vdf")
        try:
            from vdf import binary_load
            with open(library_vdf, "rb") as f:
                lib_data = binary_load(f)
            for _key, folder in lib_data.get("libraryfolders", {}).items():
                if isinstance(folder, dict):
                    lib_path = str(folder.get("path", ""))
                    alt_manifest = os.path.join(lib_path, "steamapps", f"appmanifest_{appid}.acf")
                    if os.path.isfile(alt_manifest):
                        manifest_path = alt_manifest
                        break
        except Exception:
            pass

    if not os.path.isfile(manifest_path):
        return ""

    try:
        content = open(manifest_path, "r", encoding="utf-8").read()
        m = re.search(r'"installdir"\s*"([^"]+)"', content)
        if m:
            dir_name = m.group(1)
            lib_dir = os.path.dirname(os.path.dirname(manifest_path))
            install_path = os.path.join(lib_dir, "common", dir_name)
            if os.path.isdir(install_path):
                return install_path
    except Exception:
        pass
    return ""


def _get_steam_game_name(appid: int) -> str:
    """获取 Steam 游戏的名称（通过 appmanifest）。"""
    home = os.path.expanduser("~")
    steam_root = os.path.join(home, ".local", "share", "Steam")
    manifest_path = os.path.join(steam_root, "steamapps", f"appmanifest_{appid}.acf")
    if not os.path.isfile(manifest_path):
        library_vdf = os.path.join(steam_root, "steamapps", "libraryfolders.vdf")
        try:
            from vdf import binary_load
            with open(library_vdf, "rb") as f:
                lib_data = binary_load(f)
            for _key, folder in lib_data.get("libraryfolders", {}).items():
                if isinstance(folder, dict):
                    lib_path = str(folder.get("path", ""))
                    alt = os.path.join(lib_path, "steamapps", f"appmanifest_{appid}.acf")
                    if os.path.isfile(alt):
                        manifest_path = alt
                        break
        except Exception:
            pass

    if not os.path.isfile(manifest_path):
        return ""

    try:
        content = open(manifest_path, "r", encoding="utf-8").read()
        m = re.search(r'"name"\s*"([^"]+)"', content)
        if m:
            return m.group(1)
    except Exception:
        pass
    return ""


def _get_compatdata_save_path(appid: int) -> str:
    """获取 Steam compatdata 下的存档根路径。"""
    home = os.path.expanduser("~")
    compat = os.path.join(
        home, ".steam", "steam", "steamapps", "compatdata", str(appid),
        "pfx", "drive_c", "users", "steamuser",
    )
    if os.path.isdir(compat):
        return compat
    return ""


from library_features import LibraryFeatures
from catalog_features import CatalogFeatures
from catalog_sources import normalize_platform


class Plugin(LibraryFeatures, CatalogFeatures):
    def __init__(self):
        self._store = None
        self._qr = None
        self._server = None
        self._http_routes = None
        self._background_tasks: set[asyncio.Task] = set()
        self._unloading = False
        self._settings_lock = asyncio.Lock()
        self._installed_appids_lock = asyncio.Lock()
        self._installed_appids_cache = None
        from tianyi_http import BaiduOAuthState
        self._baidu_oauth_state = BaiduOAuthState()
        self._ok = False
        self._http_ok = False
        self._catalog_grouper = _group_catalog_items
        self._catalog_state_dir = _state_dir
        self._catalog = None
        self._catalog_items: list[dict] = []
        self._catalog_loaded = False
        self._platform_cache: dict[str, list[dict]] = {}  # platform → games 内存缓存
        self._downloads: dict[str, dict] = {}   # task_id → download state
        self._engine: Optional[DownloadEngine] = None
        self._tianyi = None
        self._baidu = None
        self._providers: dict = {}
        self._download_store = None
        self._download_coordinator = None
        self._cached_login: dict | None = None  # 持久化登录状态缓存
        self._cached_login_checked_at = 0.0
        self._login_refresh_generation = 0
        self._login_refresh_task: Optional[asyncio.Task] = None
        self._pending_artwork: dict = {}         # appid → {grid, hero, logo} => {data, format}
        self._engine_health: dict = {
            "status": "stopped",
            "consecutive_failures": 0,
            "last_success_at": 0.0,
            "last_error": "",
            "ready": False,
        }
        self._inflight_requests: dict[str, str] = {}
        self._cancelled_requests: set[str] = set()
        self._extract_procs: dict = {}
        self._extract_cancelled: set[str] = set()
        self._pump_task: Optional[asyncio.Task] = None

    def _start_background(self, coroutine) -> asyncio.Task | None:
        if self._unloading:
            coroutine.close()
            return None
        task = asyncio.create_task(coroutine)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_finished)
        return task

    def _background_finished(self, task):
        self._background_tasks.discard(task)
        if not task.cancelled() and (error := task.exception()) is not None:
            decky.logger.warning("DeckHarbor background task failed: %s", error)

    def _empty_login_state(self, message: str = "") -> dict:
        return {"logged_in": False, "account_name": "", "message": str(message or "")}

    def _normalize_login_state(self, payload=None, message: str | None = None) -> dict:
        data = payload if isinstance(payload, dict) else {}
        account_name = str(data.get("account_name", data.get("user_account", "")) or "")
        next_state = {
            "logged_in": bool(data.get("logged_in")),
            "account_name": account_name,
            "message": str(data.get("message", "") or ""),
        }
        if message is not None:
            next_state["message"] = str(message or "")
        return next_state

    def _set_cached_login(self, payload=None, message: str | None = None) -> dict:
        self._cached_login = self._normalize_login_state(payload, message=message)
        self._cached_login_checked_at = time.time()
        return dict(self._cached_login)

    async def _prime_login_cache_from_store(self) -> dict:
        if not self._ok or not self._store or not self._session_mgr:
            return self._set_cached_login(self._empty_login_state())
        try:
            from cloud import CloudProviderId
            loop = asyncio.get_event_loop()
            cred = await loop.run_in_executor(
                None, lambda: self._session_mgr.load(CloudProviderId.TIANYI)
            )
        except Exception:
            cred = None
        if cred and str(getattr(cred, "cookie", "") or "").strip():
            return self._set_cached_login(
                {
                    "logged_in": True,
                    "account_name": str(getattr(cred, "account_name", "") or ""),
                    "message": "cached",
                }
            )
        return self._set_cached_login(self._empty_login_state())

    def _login_cache_is_fresh(self, ttl_seconds: float = LOGIN_CACHE_TTL_SECONDS) -> bool:
        if not self._cached_login:
            return False
        return (time.time() - float(self._cached_login_checked_at or 0.0)) < float(ttl_seconds)

    def _invalidate_login_refresh(self) -> None:
        self._login_refresh_generation += 1
        task = self._login_refresh_task
        if task and not task.done():
            task.cancel()
        self._login_refresh_task = None

    def _schedule_login_refresh(self, *, force: bool = False) -> Optional[asyncio.Task]:
        if not self._ok:
            return None
        if not force and self._login_cache_is_fresh():
            return self._login_refresh_task
        task = self._login_refresh_task
        if task and not task.done():
            return task
        generation = self._login_refresh_generation
        self._login_refresh_task = self._start_background(self._refresh_login_cache(generation))
        return self._login_refresh_task

    async def _main(self):
        decky.logger.info("DeckHarbor _main")

        sd = _state_dir()
        os.makedirs(sd, exist_ok=True)

        # ── 事件循环阻塞监控：检测超过 1s 的同步操作 ──
        _setup_loop_monitor()

        # ── 日志文件（设置页可查看）──────────
        _setup_plugin_log(sd)

        # 游戏目录 + 封面索引 — 后台加载，不阻塞 QR 启动
        self._start_background(self._load_catalog_async())

        # 下载引擎
        self._engine = DownloadEngine(
            plugin_dir=os.path.dirname(__file__),
            work_dir=os.path.join(_state_dir(), "downloads"),
        )
        self._start_background(self._init_downloads())

        # 后台预热所有平台数据
        self._start_background(self._warm_platform_cache())

        # 捆绑模拟器后台部署（defaults/emulators → 安装目录）
        self._start_background(self._deploy_bundled_emulators())

        # 云盘子系统
        try:
            from cloud import (
                PROVIDER_CLASSES,
                CloudProviderId,
                SessionManager,
                SessionStore,
            )
            self._store = SessionStore(os.path.join(sd, "credentials.json"))
            self._session_mgr = SessionManager(self._store)
            self._providers = {pid: cls() for pid, cls in PROVIDER_CLASSES.items()}
            self._tianyi = self._providers[CloudProviderId.TIANYI]
            self._baidu = self._providers[CloudProviderId.BAIDU]
            self._ok = True
            decky.logger.info("cloud ready")
        except Exception as e:
            decky.logger.error("cloud init: %s", e)

        # HTTP 服务 (QR 登录)
        try:
            from cloud.tianyi.qr_login import QrLoginManager
            from server_manager import LocalServer
            from tianyi_http import TianyiHttpRoutes

            self._qr = QrLoginManager(self._store) if self._store else None
            if self._qr:
                self._server = LocalServer(port=20065)
                self._http_routes = TianyiHttpRoutes(
                    self._qr, store=self._store, oauth_state=self._baidu_oauth_state,
                    sgdb_key_getter=self._sgdb_api_key,
                )
                self._http_routes.setup(self._server.app())
                await self._server.start()
                self._http_ok = True
                decky.logger.info("HTTP server: %s", self._server.base_url)
        except Exception as e:
            decky.logger.error("HTTP: %s\n%s", e, traceback.format_exc())

        # 预热登录缓存：先从本地凭证做快照，再后台联网校验
        await self._prime_login_cache_from_store()
        self._schedule_login_refresh(force=True)

        # ── 云存档自动同步：后端游戏进程检测（主通道，不依赖前端事件）──
        try:
            from gamewatch import GameWatch
            self._gamewatch = GameWatch(
                on_start=self._gw_sync_start,
                on_end=self._gw_sync_end,
                interval=10.0,
                on_observe=self._on_game_observe,
            )
            self._start_background(self._gamewatch.start())
            decky.logger.info("gamewatch started (interval=10s)")
        except Exception as e:
            decky.logger.error("gamewatch init failed: %s", e)

        decky.logger.info("_main completed")

    async def _unload(self):
        started = time.monotonic()
        self._unloading = True
        self._persist_downloads()
        self._http_ok = False
        tasks = set(self._background_tasks)
        for task in tasks:
            task.cancel()

        async def wait_for_background():
            if tasks:
                try:
                    await asyncio.wait_for(asyncio.wait(tasks), timeout=1.5)
                except asyncio.TimeoutError:
                    decky.logger.warning("DeckHarbor background shutdown timed out")

        cleanups = [wait_for_background(), self._close_catalog()]
        for resource, method in (
            (self._server, "stop"),
            (self._http_routes, "close"),
            (self._qr, "close"),
            (self._engine, "stop"),
            (getattr(self, "_gamewatch", None), "stop"),
        ):
            if resource is not None:
                cleanups.append(getattr(resource, method)())
        pending = [asyncio.create_task(cleanup) for cleanup in cleanups]
        done, expired = await asyncio.wait(pending, timeout=2)
        for task in expired:
            task.cancel()
            task.add_done_callback(self._background_finished)
        if expired:
            decky.logger.warning("DeckHarbor resource shutdown timed out")
        for task in done:
            self._background_finished(task)
        decky.logger.info("DeckHarbor _unload finished in %.2fs", time.monotonic() - started)

    # ── 云存档自动同步：gamewatch 回调 ─────────────

    def _auto_sync_enabled(self) -> bool:
        """退出后自动上传开关（settings.cloud_save_auto_upload）。"""
        try:
            s = self._load_settings_dict()
            return bool(s.get("cloud_save_auto_upload", True))
        except Exception:
            return False

    def _launch_sync_enabled(self) -> bool:
        """启动前检查云端存档开关（settings.cloud_save_sync_on_launch）。"""
        try:
            s = self._load_settings_dict()
            return bool(s.get("cloud_save_sync_on_launch", True))
        except Exception:
            return False

    def _install_restore_enabled(self) -> bool:
        """安装/重装完成后自动检查恢复开关（settings.cloud_save_auto_restore_on_install）。"""
        try:
            s = self._load_settings_dict()
            return bool(s.get("cloud_save_auto_restore_on_install", False))
        except Exception:
            return False

    def _on_game_observe(self, running_ids):
        """观察到运行游戏列表更新时持久化历史；事件推送由 GameWatch._tick 统一处理 (L14)。"""
        self._library_history().observe(running_ids)

    async def _gw_sync_start(self, game_id, appid, install_dir):
        """外部 Steam 启动回调：进程已启动，仅检查并记录待确认状态，运行中绝不覆写文件 (S10)。"""
        if not getattr(self, "_ok", False):
            return
        try:
            if not self._launch_sync_enabled():
                decky.logger.info("gamewatch start %s skipped (cloud_save_sync_on_launch disabled)", game_id)
                return
            r = await self.cloud_save_sync_on_launch({
                "appid": int(appid),
                "game_id": str(game_id or ""),
                "source": "gamewatch",
                "allow_live_overwrite": False,
            })
            st = r.get("status") if isinstance(r, dict) else r
            import json as _j
            data_obj = r.get("data") if isinstance(r, dict) and isinstance(r.get("data"), dict) else {}
            decky.logger.info("gamewatch start %s -> %s data=%s", game_id, st, _j.dumps(data_obj, ensure_ascii=False)[:300])
            try:
                import decky as _d
                if hasattr(_d, "emit_event"):
                    _d.emit_event(
                        "cloud_save_auto", phase="start", game_id=game_id,
                        status=data_obj.get("status", st),
                        confirm_type=data_obj.get("confirm_type", ""),
                        message=data_obj.get("message", r.get("message", "") if isinstance(r, dict) else ""),
                    )
            except Exception as e:
                decky.logger.info("emit_event start failed: %s", e)
        except Exception as e:
            decky.logger.error("gamewatch start %s failed: %s", game_id, e)

    async def _gw_sync_end(self, game_id, appid, install_dir):
        """游戏退出 → 自动上传本地存档。"""
        if not getattr(self, "_ok", False):
            return
        try:
            if not self._auto_sync_enabled():
                decky.logger.info("gamewatch end %s skipped (cloud_save_auto_upload disabled)", game_id)
                return
            r = await self.cloud_save_sync_on_exit({"appid": int(appid), "game_id": str(game_id or ""), "source": "gamewatch"})
            st = r.get("status") if isinstance(r, dict) else r
            import json as _j
            data_obj = r.get("data") if isinstance(r, dict) and isinstance(r.get("data"), dict) else {}
            decky.logger.info("gamewatch end %s -> %s data=%s", game_id, st, _j.dumps(data_obj, ensure_ascii=False)[:300])
            try:
                import decky as _d
                if hasattr(_d, "emit_event"):
                    _d.emit_event(
                        "cloud_save_auto", phase="exit", game_id=game_id,
                        status=data_obj.get("status", st),
                        message=data_obj.get("message", r.get("message", "") if isinstance(r, dict) else ""),
                    )
            except Exception as e:
                decky.logger.info("emit_event exit failed: %s", e)
        except Exception as e:
            decky.logger.error("gamewatch end %s failed: %s", game_id, e)

    # ── 登录相关 ──

    async def tianyi_check_login(self, payload=None, force: bool = False):
        if isinstance(payload, dict):
            force = bool(payload.get("force", force))
        if not self._ok:
            state = self._set_cached_login(self._empty_login_state())
            return _ok(state)
        if not force and self._cached_login:
            cached = dict(self._cached_login)
            self._schedule_login_refresh()
            return _ok(cached)
        try:
            from cloud.errors import LoginExpiredError
            cred = await asyncio.wait_for(
                self._session_mgr.ensure_valid(self._tianyi),
                timeout=5.0,
            )
            return _ok(self._set_cached_login({"logged_in": True, "account_name": cred.account_name, "message": "ok"}))
        except asyncio.TimeoutError:
            decky.logger.warning("tianyi_check_login: ensure_valid timed out, keeping cached state")
            if self._cached_login:
                return _ok(dict(self._cached_login))
            return _ok(self._set_cached_login(self._empty_login_state("登录校验超时")))
        except LoginExpiredError:
            return _ok(self._set_cached_login(self._empty_login_state("已过期")))
        except Exception as e:
            return _err(str(e))

    async def tianyi_clear_login(self):
        if self._ok:
            from cloud import CloudProviderId
            self._session_mgr.delete(CloudProviderId.TIANYI)
        self._invalidate_login_refresh()
        return _ok(self._set_cached_login(self._empty_login_state("已退出")))

    # ── 百度网盘 OAuth ──────────────────

    async def baidu_get_auth_url(self, payload=None) -> dict:
        """获取百度网盘 OAuth 授权 URL。"""
        try:
            from cloud.baidu.openapi import build_baidu_oauth_authorize_url, FREEDECK_BAIDU_APP_KEY, FREEDECK_BAIDU_REDIRECT_URI
            state = self._baidu_oauth_state.issue()
            url = build_baidu_oauth_authorize_url(
                app_key=FREEDECK_BAIDU_APP_KEY,
                redirect_uri=FREEDECK_BAIDU_REDIRECT_URI,
                state=state,
            )
            return _ok({"url": url})
        except Exception as e:
            return _err(str(e))

    async def baidu_exchange_code(self, payload=None) -> dict:
        """用授权码换取 access_token。"""
        try:
            code = str(payload.get("code", "") if isinstance(payload, dict) else "")
            if not code:
                return _err("缺少授权码")
            from cloud.baidu.openapi import (
                exchange_baidu_oauth_code,
                FREEDECK_BAIDU_APP_KEY,
                FREEDECK_BAIDU_SECRET_KEY,
                FREEDECK_BAIDU_REDIRECT_URI,
            )
            token_data = await exchange_baidu_oauth_code(
                app_key=FREEDECK_BAIDU_APP_KEY,
                secret_key=FREEDECK_BAIDU_SECRET_KEY,
                code=code,
                redirect_uri=FREEDECK_BAIDU_REDIRECT_URI,
            )
            # 保存到 credentials
            from cloud.models import CloudCredential, CloudProviderId
            cred = CloudCredential(
                provider=CloudProviderId.BAIDU,
                cookie="",
                access_token=token_data.get("access_token", ""),
                refresh_token=token_data.get("refresh_token", ""),
                account_name="",
                raw_extra={"app_key": "freedeck", "secret_key": ""},
            )
            self._session_mgr.save(cred)
            return _ok({"access_token": token_data.get("access_token", "")[:20] + "...",
                         "expires_in": token_data.get("expires_in", 0)})
        except Exception as e:
            return _err(str(e))

    async def baidu_check_login(self, payload=None) -> dict:
        """检查百度网盘授权状态。"""
        try:
            from cloud.models import CloudProviderId
            cred = self._session_mgr._store.load(CloudProviderId.BAIDU)
            if not cred or not cred.access_token:
                return _ok({"logged_in": False, "account_name": "", "message": "未授权"})
            from cloud.baidu.openapi import fetch_baidu_openapi_user_info
            info = await fetch_baidu_openapi_user_info(access_token=cred.access_token)
            return _ok({
                "logged_in": True,
                "account_name": str(info.get("baidu_name", "") or info.get("netdisk_name", "")),
                "message": "已授权",
            })
        except Exception as e:
            return _ok({"logged_in": False, "account_name": "", "message": str(e)})

    async def baidu_clear_login(self, payload=None) -> dict:
        """清除百度网盘授权。"""
        try:
            from cloud.models import CloudProviderId
            self._session_mgr._store.delete(CloudProviderId.BAIDU)
            return _ok({"ok": True})
        except Exception as e:
            return _err(str(e))

    # ── 统一云盘凭证状态 / 保存 / 清除 RPC ──

    def _credential_store(self):
        store = getattr(self, "_store", None)
        if store is None and getattr(self, "_session_mgr", None) is not None:
            store = getattr(self._session_mgr, "_store", None)
        return store

    async def _bounded_check_login(
        self,
        prov,
        cred,
        pid,
        *,
        timeout: float = 4.0,
        default_account: str = "",
        timeout_msg: str = "校验超时",
    ) -> tuple[bool, str, str]:
        from cloud_download import format_cloud_error

        try:
            state = await asyncio.wait_for(prov.check_login(cred), timeout=timeout)
            return (
                bool(state.logged_in),
                str(state.account_name or default_account),
                str(state.message or ""),
            )
        except asyncio.TimeoutError:
            return False, default_account, timeout_msg
        except Exception as exc:
            return False, default_account, format_cloud_error(exc, pid)

    async def _provider_credential_status(self, pid) -> dict:
        from cloud.errors import LoginExpiredError
        from cloud.models import CloudCredential, CloudProviderId
        from cloud_download import format_cloud_error

        prov = self._get_cloud_provider(pid)
        requires_auth = bool(getattr(prov, "requires_auth", pid in (
            CloudProviderId.TIANYI, CloudProviderId.BAIDU, CloudProviderId.QUARK,
        )))
        status: dict = {
            "provider": pid.value,
            "requires_auth": requires_auth,
            "logged_in": False,
            "account_name": "",
            "message": "",
        }
        if not self._ok or not getattr(self, "_session_mgr", None) or prov is None:
            status["message"] = "云盘子系统未就绪"
            return status

        store = self._credential_store()
        cred = store.load(pid) if store is not None else None

        if pid == CloudProviderId.DIRECT:
            alist_url = str((cred.raw_extra or {}).get("alist_url", "") or "").strip() if cred else ""
            status["alist_url"] = alist_url
            status["has_token"] = bool(cred and (cred.access_token or cred.cookie))
            if not alist_url:
                status.update(logged_in=True, account_name="HTTP / OpenList 直链", message="已就绪")
                return status
            ok_flag, acct, msg = await self._bounded_check_login(
                prov, cred, pid, default_account="OpenList / AList", timeout_msg="OpenList 连接校验超时",
            )
            status.update(logged_in=ok_flag, account_name=acct, message=msg or ("已连接" if ok_flag else "连接失败"))
            return status

        if pid in (CloudProviderId.PAN123, CloudProviderId.CTFILE):
            if pid == CloudProviderId.PAN123:
                status["has_token"] = bool(cred and cred.access_token)
            ok_flag, acct, msg = await self._bounded_check_login(
                prov, cred or CloudCredential(pid, ""), pid, timeout_msg="状态校验超时",
            )
            status.update(logged_in=ok_flag, account_name=acct, message=msg or "免登录公开分享")
            return status

        if pid == CloudProviderId.TIANYI:
            cached = getattr(self, "_cached_login", None)
            if isinstance(cached, dict) and cached:
                status.update(
                    logged_in=bool(cached.get("logged_in", False)),
                    account_name=str(cached.get("account_name", "") or ""),
                    message=str(cached.get("message", "") or ""),
                )
                return status
            try:
                valid = await asyncio.wait_for(self._session_mgr.ensure_valid(prov), timeout=4.0)
                status.update(logged_in=True, account_name=str(valid.account_name or ""), message="ok")
            except asyncio.TimeoutError:
                status["message"] = "登录校验超时"
            except LoginExpiredError:
                status["message"] = "未登录"
            except Exception as exc:
                status["message"] = format_cloud_error(exc, pid)
            return status

        missing_msgs = {
            CloudProviderId.BAIDU: ("access_token", "未授权", "授权校验超时", "已授权", "未授权"),
            CloudProviderId.QUARK: ("cookie", "未配置 Cookie", "夸克校验超时", "已登录", "Cookie 已过期"),
        }
        if pid in missing_msgs:
            attr, empty_msg, tout_msg, ok_msg, bad_msg = missing_msgs[pid]
            has_cred = bool(cred and getattr(cred, attr, ""))
            if pid == CloudProviderId.QUARK:
                status["has_cookie"] = has_cred
            if not has_cred:
                status["message"] = empty_msg
                return status
            ok_flag, acct, msg = await self._bounded_check_login(prov, cred, pid, timeout_msg=tout_msg)
            status.update(logged_in=ok_flag, account_name=acct, message=msg or (ok_msg if ok_flag else bad_msg))
            return status

        return status

    async def cloud_provider_status(self, payload=None, provider: str = "") -> dict:
        """查询多网盘及 OpenList 凭证状态（绝不返回 cookie / access_token 原文）。"""
        from cloud.models import CloudProviderId

        if isinstance(payload, dict):
            provider = str(payload.get("provider", provider) or "").strip().lower()
        else:
            provider = str(provider or "").strip().lower()

        if provider:
            try:
                pid = CloudProviderId(provider)
            except ValueError:
                return _err(f"不支持的云盘类型: {provider}")
            status = await self._provider_credential_status(pid)
            return _ok({"providers": {pid.value: status}})

        results = await asyncio.gather(*(self._provider_credential_status(pid) for pid in CloudProviderId))
        return _ok({"providers": {item["provider"]: item for item in results}})

    async def cloud_save_credential(self, payload=None) -> dict:
        """校验并保存网盘或 OpenList 凭证，仅返回脱敏状态。"""
        from cloud.direct.provider import clean_url
        from cloud.models import CloudCredential, CloudProviderId
        from cloud_download import format_cloud_error, is_alist_url_match

        if not self._ok or not getattr(self, "_session_mgr", None):
            return _err("云盘子系统未就绪")
        data = payload if isinstance(payload, dict) else {}
        provider_raw = str(data.get("provider", "") or "").strip().lower()
        try:
            pid = CloudProviderId(provider_raw)
        except ValueError:
            return _err(f"不支持的云盘类型: {provider_raw or 'unknown'}")

        prov = self._get_cloud_provider(pid)
        if prov is None:
            return _err("网盘服务未就绪")
        store = self._credential_store()
        save_fn = getattr(self._session_mgr, "save", None) or getattr(store, "save", None)
        if save_fn is None:
            return _err("凭证存储未就绪")

        cookie = str(data.get("cookie", "") or "").strip()
        token = str(data.get("access_token", "") or "").strip()
        raw_alist_url = str(data.get("alist_url", "") or "").strip()
        if any(any(c in val for c in ("\r", "\n", "\x00")) for val in (cookie, token, raw_alist_url)):
            return _err("凭证或地址包含非法控制字符")

        if pid == CloudProviderId.QUARK:
            if not cookie:
                return _err("请输入夸克网盘 Cookie")
            candidate = CloudCredential(provider=pid, cookie=cookie)
            fail_fallback = "夸克网盘 Cookie 无效或已过期"
            ok_fallback = "已保存"
        elif pid == CloudProviderId.DIRECT:
            if not raw_alist_url:
                return _err("请输入 OpenList / AList 服务地址")
            cleaned_alist = clean_url(raw_alist_url).rstrip("/")
            if not cleaned_alist:
                return _err("OpenList / AList 地址无效，请使用合法的 http(s):// 地址")
            if not token and store is not None:
                prev = store.load(CloudProviderId.DIRECT)
                prev_alist = str((prev.raw_extra or {}).get("alist_url", "") or "").strip() if prev else ""
                if (
                    prev and prev.access_token and prev_alist
                    and is_alist_url_match(cleaned_alist, prev_alist)
                    and is_alist_url_match(prev_alist, cleaned_alist)
                ):
                    token = prev.access_token
            candidate = CloudCredential(provider=pid, cookie="", access_token=token, raw_extra={"alist_url": cleaned_alist})
            fail_fallback = "OpenList / AList 连接或 Token 验证失败"
            ok_fallback = "已连接"
        elif pid == CloudProviderId.PAN123:
            if not token:
                return _err("请输入 123云盘 Access Token")
            candidate = CloudCredential(provider=pid, cookie="", access_token=token)
            fail_fallback = "123云盘 Token 无效或已过期"
            ok_fallback = "已保存"
        else:
            return _err(f"{pid.value} 请使用专用登录方式")

        try:
            state = await asyncio.wait_for(prov.check_login(candidate), timeout=8.0)
        except asyncio.TimeoutError:
            return _err(f"{pid.value} 校验超时，请检查网络后重试")
        except Exception as exc:
            decky.logger.warning("cloud_save_credential(%s) failed (%s)", pid.value, type(exc).__name__)
            return _err(format_cloud_error(exc, pid))
        if not state.logged_in:
            return _err(str(state.message or fail_fallback))

        saved = CloudCredential(
            provider=pid,
            cookie=candidate.cookie,
            access_token=candidate.access_token,
            account_name=str(state.account_name or ("OpenList / AList" if pid == CloudProviderId.DIRECT else "")),
            raw_extra=dict(candidate.raw_extra or {}),
        )
        save_fn(saved)
        resp: dict = {
            "provider": pid.value,
            "requires_auth": bool(getattr(prov, "requires_auth", pid == CloudProviderId.QUARK)),
            "logged_in": True,
            "account_name": saved.account_name,
            "message": str(state.message or ok_fallback),
        }
        if pid == CloudProviderId.DIRECT:
            resp["alist_url"] = saved.raw_extra["alist_url"]
            resp["has_token"] = bool(token)
        elif pid == CloudProviderId.QUARK:
            resp["has_cookie"] = True
        elif pid == CloudProviderId.PAN123:
            resp["has_token"] = True
        return _ok(resp)

    async def cloud_clear_credential(self, payload=None) -> dict:
        """清除指定网盘或 OpenList 凭证并返回最新脱敏状态。"""
        from cloud.models import CloudProviderId

        if not self._ok or not getattr(self, "_session_mgr", None):
            return _err("云盘子系统未就绪")
        data = payload if isinstance(payload, dict) else {}
        provider_raw = str(data.get("provider", "") or "").strip().lower()
        try:
            pid = CloudProviderId(provider_raw)
        except ValueError:
            return _err(f"不支持的云盘类型: {provider_raw or 'unknown'}")

        store = self._credential_store()
        delete_fn = getattr(self._session_mgr, "delete", None) or getattr(store, "delete", None)
        if delete_fn is None:
            return _err("凭证存储未就绪")
        delete_fn(pid)
        if pid == CloudProviderId.TIANYI:
            self._invalidate_login_refresh()
            self._set_cached_login(self._empty_login_state("已退出"))
        status = await self._provider_credential_status(pid)
        return _ok(status)

    async def tianyi_resolve_share(self, share_url: str = "", access_code: str = ""):
        if not self._ok:
            return _err("云盘子系统中未就绪")
        share_url = str(share_url or "").strip()
        if not share_url:
            return _err("请输入分享链接")
        try:
            from cloud.tianyi.resolver import resolve_share
            from cloud.errors import LoginExpiredError, ShareNotFoundError, ShareAccessDeniedError
            cred = await self._session_mgr.ensure_valid(self._tianyi)
            info = await resolve_share(share_url, cred, access_code=str(access_code or "").strip())
            return _ok({
                "share_code": info.share_code,
                "share_id": info.share_id,
                "access_code": info.access_code,
                "title": info.title,
                "files": [
                    {"file_id": f.file_id, "name": f.name, "size_bytes": f.size_bytes,
                     "is_directory": f.is_directory, "path": f.path}
                    for f in info.files
                ],
            })
        except LoginExpiredError:
            return _err("登录已过期，请重新登录")
        except ShareAccessDeniedError as e:
            return _err(str(e))
        except ShareNotFoundError as e:
            return _err(str(e))
        except Exception as e:
            decky.logger.error("resolve_share failed (%s)", type(e).__name__)
            return _err(str(e))

    async def tianyi_fetch_link(self, file_id: str = "", share_id: str = ""):
        if not self._ok:
            return _err("云盘子系统中未就绪")
        try:
            from cloud.tianyi.link_fetcher import fetch_direct_link
            from cloud.errors import LoginExpiredError
            cred = await self._session_mgr.ensure_valid(self._tianyi)
            link = await fetch_direct_link(
                file_id=str(file_id or "").strip(),
                share_id=str(share_id or "").strip(),
                credential=cred,
            )
            return _ok({"url": link.url, "expires_at": link.expires_at})
        except LoginExpiredError:
            return _err("登录已过期")
        except Exception as e:
            return _err(str(e))

    async def tianyi_login_url(self):
        if self._http_ok and self._server:
            return _ok({"url": f"{self._server.base_url}/login_bridge.html"})
        return _err("HTTP 服务未启动")

    # ── QR 登录 callable 代理 ────────────

    async def _qr_guard(self):
        if not self._qr:
            return _err("QR 服务未初始化")
        return None

    async def tianyi_qr_start(self):
        if (guard := await self._qr_guard()): return guard
        try:
            data = await self._qr.start_qr_login()
            if str(data.get("stage", "") or "") == "completed":
                self._invalidate_login_refresh()
                self._set_cached_login(
                    {
                        "logged_in": True,
                        "account_name": str(data.get("user_account", "") or ""),
                        "message": str(data.get("message", "") or "ok"),
                    }
                )
            sid = data.get("session_id", "")
            if sid and data.get("stage") == "running":
                try:
                    img_bytes, content_type = await self._qr.get_qr_image(session_id=sid)
                    data["qr_data_url"] = f"data:{content_type};base64,{base64.b64encode(img_bytes).decode('ascii')}"
                except Exception:
                    pass
            return _ok(data)
        except Exception as e:
            return _err(str(e))

    async def tianyi_qr_status(self, payload=None, session_id: str = ""):
        if (guard := await self._qr_guard()): return guard
        try:
            if isinstance(payload, dict):
                session_id = str(payload.get("session_id", session_id) or "")
            result = await self._qr.poll_qr_login(session_id=session_id)
            if str(result.get("stage", "") or "") == "completed":
                account_name = str(result.get("user_account", "") or "").strip()
                self._invalidate_login_refresh()
                if account_name:
                    self._set_cached_login(
                        {
                            "logged_in": True,
                            "account_name": account_name,
                            "message": str(result.get("message", "") or "ok"),
                        }
                    )
                else:
                    await self._prime_login_cache_from_store()
            return _ok(result)
        except Exception as e:
            return _err(str(e))

    async def tianyi_qr_stop(self, payload=None, session_id: str = ""):
        if (guard := await self._qr_guard()): return guard
        try:
            if isinstance(payload, dict):
                session_id = str(payload.get("session_id", session_id) or "")
            return _ok(await self._qr.stop_qr_login(session_id=session_id))
        except Exception as e:
            return _err(str(e))

    async def tianyi_qr_image(self, session_id: str = ""):
        if (guard := await self._qr_guard()): return guard
        try:
            img_bytes, content_type = await self._qr.get_qr_image(session_id=session_id)
            b64 = base64.b64encode(img_bytes).decode("ascii")
            return _ok({"data_url": f"data:{content_type};base64,{b64}", "content_type": content_type})
        except Exception as e:
            return _err(str(e))

    async def fetch_remote_catalog(self):
        """返回已在后台加载的远程目录。"""
        return _ok({
            "items": self._catalog_items,
            "total": len(self._catalog_items),
            "loaded": self._catalog_loaded,
        })

    def _enrich_one(self, g: dict) -> dict:
        """补全单条记录。"""
        cover = self._catalog_item_cover(g)
        enriched = {
            "game_id": str(g.get("game_id", "")),
            "title": str(g.get("title", "")),
            "title_zh": str(g.get("title_zh", "")),
            "title_en": str(g.get("title_en", "")),
            "platform": str(g.get("platform", "")).strip(),
            "cover_url": cover,
            "size_text": str(g.get("size_text", "")),
            "genre": str(g.get("genre", "")),
            "down_url": str(g.get("down_url", "")),
            "file_name": str(g.get("file_name", "")),
            "size_bytes": _try_int(g.get("size_bytes")),
            "pwd": str(g.get("pwd", "")),
            "server": str(g.get("server", "")),
            "version": str(g.get("version", "")),
            "validity": str(g.get("validity", "")),
            "install_size_text": str(g.get("install_size_text", "")),
            "install_size_bytes": _try_int(g.get("install_size_bytes")),
            "openpath": str(g.get("openpath", "")),
        }
        for field in ("source_id", "source_name", "source_url", "source_item_id", "action_url", "acquisition", "acquisition_note", "summary", "license", "creator", "verified_at"):
            if g.get(field):
                enriched[field] = str(g[field])
        if g.get("grouped"):
            enriched["grouped"] = True
            enriched["variant_count"] = int(g.get("variant_count", 0))
            enriched["multi_disc"] = bool(g.get("multi_disc"))
            enriched["disc_count"] = int(g.get("disc_count", 1))
            enriched["variants"] = [self._enrich_one(v) for v in (g.get("variants") or [])]
        return enriched

    def _enrich_cover(self, games: list[dict]) -> list[dict]:
        """补全下载所需字段。支持分组后的 variants 嵌套。"""
        return [self._enrich_one(g) for g in games]

    def _catalog_item_cover(self, item) -> str:
        item = item or {}
        return self._proxy_cover_url(
            item.get("cover_url", ""),
            title=str(item.get("title") or item.get("title_zh") or ""),
            title_en=str(item.get("title_en") or ""),
            platform=str(item.get("platform") or ""),
            appid=_try_int(item.get("steam_appid") or 0),
        )

    def _proxy_cover_url(self, url, *, title="", title_en="", platform="", appid=0) -> str:
        """封面 URL 转本地代理，并带上标题以便死链和空封面自动补图。"""
        from urllib.parse import parse_qs, quote, urlsplit

        def clean(value) -> str:
            return str(value or "").strip()

        url = clean(url)
        title = clean(title)
        title_en = clean(title_en)
        platform = clean(platform)
        try:
            appid_int = int(appid or 0)
        except (TypeError, ValueError):
            appid_int = 0
        if appid_int < 1 or appid_int > 4294967295:
            appid_int = 0

        if url.startswith("http://127.0.0.1:20065/emulator_icons/") or url.startswith("http://127.0.0.1:20065/proxy/steam_grid/"):
            return url
        if url.startswith("http://127.0.0.1:20065/proxy/cover?"):
            query = parse_qs(urlsplit(url).query)
            url = clean((query.get("url") or [""])[0])
            title = title or clean((query.get("title") or [""])[0])
            title_en = title_en or clean((query.get("title_en") or [""])[0])
            platform = platform or clean((query.get("platform") or [""])[0])
            if not appid_int:
                try:
                    appid_int = int(clean((query.get("appid") or ["0"])[0]) or 0)
                except ValueError:
                    appid_int = 0
                if appid_int < 1 or appid_int > 4294967295:
                    appid_int = 0
        if url.startswith("data:image/svg+xml") and (title or title_en):
            url = ""
        elif url.startswith("data:"):
            return url

        params = []
        if url.startswith("http://") or url.startswith("https://"):
            params.append("url=" + quote(url, safe=""))
        if title:
            params.append("title=" + quote(title, safe=""))
        if title_en:
            params.append("title_en=" + quote(title_en, safe=""))
        if platform:
            params.append("platform=" + quote(platform, safe=""))
        if appid_int:
            params.append(f"appid={appid_int}")
        if not params:
            return ""
        return "http://127.0.0.1:20065/proxy/cover?" + "&".join(params)

    def _get_download_coordinator(self):
        coord = getattr(self, "_download_coordinator", None)
        if coord is None:
            from download_queue import RollingDownloadCoordinator
            coord = RollingDownloadCoordinator()
            self._download_coordinator = coord
        return coord

    def _ensure_task_runtime(self) -> None:
        if not hasattr(self, "_engine_health") or not isinstance(self._engine_health, dict):
            self._engine_health = {
                "status": "healthy" if getattr(getattr(self, "_engine", None), "ready", False) else "stopped",
                "consecutive_failures": 0,
                "last_success_at": 0.0,
                "last_error": "",
                "ready": bool(getattr(getattr(self, "_engine", None), "ready", False)),
            }
        if not hasattr(self, "_inflight_requests") or not isinstance(self._inflight_requests, dict):
            self._inflight_requests = {}
        if not hasattr(self, "_cancelled_requests") or not isinstance(self._cancelled_requests, set):
            self._cancelled_requests = set()
        if not hasattr(self, "_extract_procs") or not isinstance(self._extract_procs, dict):
            self._extract_procs = {}
        if not hasattr(self, "_extract_cancelled") or not isinstance(self._extract_cancelled, set):
            self._extract_cancelled = set()
        if not hasattr(self, "_background_tasks") or not isinstance(self._background_tasks, set):
            self._background_tasks = set()
        if not hasattr(self, "_pending_artwork") or not isinstance(self._pending_artwork, dict):
            self._pending_artwork = {}

    def _record_engine_ok(self) -> None:
        self._ensure_task_runtime()
        self._engine_health.update({
            "status": "healthy",
            "consecutive_failures": 0,
            "last_success_at": time.time(),
            "last_error": "",
            "ready": bool(getattr(getattr(self, "_engine", None), "ready", False)),
        })

    def _record_engine_failure(self, err: str) -> None:
        self._ensure_task_runtime()
        count = int(self._engine_health.get("consecutive_failures", 0) or 0) + 1
        self._engine_health.update({
            "status": "disconnected" if count >= 3 else "degraded",
            "consecutive_failures": count,
            "last_error": _sanitize_for_socket(str(err or "")),
            "ready": bool(getattr(getattr(self, "_engine", None), "ready", False)),
        })

    def _get_engine_health(self) -> dict:
        self._ensure_task_runtime()
        eng = getattr(self, "_engine", None)
        ready = bool(getattr(eng, "ready", False)) if eng is not None else False
        health = dict(self._engine_health)
        health["ready"] = ready
        if not ready and health.get("status") == "healthy":
            health["status"] = "stopped"
        elif ready and health.get("status") == "stopped":
            health["status"] = "healthy"
        return health

    def _persist_downloads(self) -> None:
        store = getattr(self, "_download_store", None)
        if store is None:
            return
        try:
            store.save(self._downloads)
        except Exception as e:
            decky.logger.warning("persist downloads failed: %s", e)

    @staticmethod
    def _task_response(task: dict) -> dict:
        from download_queue import sanitize_task, sync_task_lifecycle
        sync_task_lifecycle(task)
        return sanitize_task(task)

    def _lookup_catalog_entry(self, game_id: str) -> dict:
        gid = str(game_id or "").strip()
        if not gid:
            return {}
        for item in getattr(self, "_catalog_items", ()) or ():
            if str(item.get("game_id", "")).strip() == gid:
                return item
        return {}

    def _get_baidu_provider(self):
        baidu = getattr(self, "_baidu", None)
        if baidu is not None:
            return baidu
        try:
            from cloud import BaiduOpenApiProvider
            baidu = BaiduOpenApiProvider()
            self._baidu = baidu
            return baidu
        except Exception:
            return None

    def _cloud_provider_map(self) -> dict:
        from cloud import PROVIDER_CLASSES, CloudProviderId

        providers = dict(getattr(self, "_providers", None) or {})
        tianyi = getattr(self, "_tianyi", None)
        if tianyi is not None:
            providers[CloudProviderId.TIANYI] = tianyi
        elif CloudProviderId.TIANYI not in providers:
            providers[CloudProviderId.TIANYI] = None
        baidu = getattr(self, "_baidu", None)
        if baidu is not None:
            providers[CloudProviderId.BAIDU] = baidu
        elif CloudProviderId.BAIDU not in providers:
            providers[CloudProviderId.BAIDU] = self._get_baidu_provider()
        for pid, cls in PROVIDER_CLASSES.items():
            if pid not in providers:
                try:
                    providers[pid] = cls()
                except Exception:
                    pass
        return providers

    def _get_cloud_provider(self, provider_id):
        from cloud import get_provider
        from cloud.models import CloudProviderId

        if not isinstance(provider_id, CloudProviderId):
            provider_id = CloudProviderId(str(provider_id or "").strip().lower())
        if provider_id == CloudProviderId.TIANYI:
            return getattr(self, "_tianyi", None)
        if provider_id == CloudProviderId.BAIDU:
            return self._get_baidu_provider()
        providers = getattr(self, "_providers", None)
        if isinstance(providers, dict) and providers.get(provider_id) is not None:
            return providers[provider_id]
        try:
            prov = get_provider(provider_id)
        except Exception:
            return None
        if not isinstance(providers, dict):
            self._providers = {}
        self._providers[provider_id] = prov
        return prov

    def _link_fetcher_for_task(self, task: dict):
        from cloud.errors import DirectLinkRateLimited, LoginExpiredError, ShareAccessDeniedError, ShareNotFoundError
        from cloud.models import CloudProviderId
        from cloud_download import configured_alist_url, detect_provider_id, format_cloud_error, resolve_provider_credential

        task_share_url = str(task.get("share_url", "") or "").strip()
        task_access_code = str(task.get("archive_password", "") or "").strip()
        task_provider = str(task.get("provider", "") or "").strip().lower()

        async def _fetch(item: dict, *, refresh: bool = False):
            raw_provider = str(item.get("provider", "") or task_provider).strip().lower()
            item_share_url = str(item.get("share_url", "") or task_share_url).strip()
            item_access_code = str(item.get("access_code", "") or task_access_code).strip()
            if not raw_provider and item_share_url:
                try:
                    alist_url = configured_alist_url(getattr(self, "_session_mgr", None))
                    raw_provider = detect_provider_id(item_share_url, alist_url=alist_url).value
                except Exception:
                    raw_provider = CloudProviderId.TIANYI.value
            try:
                pid = CloudProviderId(raw_provider)
            except ValueError:
                pid = CloudProviderId.TIANYI
            provider = self._get_cloud_provider(pid)
            session_mgr = getattr(self, "_session_mgr", None)
            if provider is None or session_mgr is None:
                raise LoginExpiredError(format_cloud_error(LoginExpiredError("未登录"), pid))

            try:
                cred = await resolve_provider_credential(session_mgr, provider, share_url=item_share_url)
            except LoginExpiredError as exc:
                raise LoginExpiredError(format_cloud_error(exc, pid)) from exc

            try:
                fn = provider.refresh_direct_link if refresh and hasattr(provider, "refresh_direct_link") else provider.fetch_direct_link
                if pid == CloudProviderId.TIANYI:
                    return await fn(
                        file_id=str(item.get("file_id", "")),
                        share_id=str(item.get("share_id", "")),
                        credential=cred,
                    )
                return await fn(
                    file_id=str(item.get("file_id", "")),
                    share_id=str(item.get("share_id", "")),
                    credential=cred,
                    share_url=item_share_url,
                    access_code=item_access_code,
                )
            except LoginExpiredError as exc:
                raise LoginExpiredError(format_cloud_error(exc, pid)) from exc
            except DirectLinkRateLimited as exc:
                raise DirectLinkRateLimited(format_cloud_error(exc, pid)) from exc
            except ShareAccessDeniedError as exc:
                raise ShareAccessDeniedError(format_cloud_error(exc, pid)) from exc
            except ShareNotFoundError as exc:
                raise ShareNotFoundError(format_cloud_error(exc, pid)) from exc

        return _fetch

    async def _init_downloads(self):
        """Start Python aria2, restore persisted download queue, and keep extract ready."""
        global _rust_download
        _rust_download = False
        if _core:
            try:
                plugin_dir = os.path.dirname(__file__)
                await asyncio.to_thread(_core.nfc_extract_init, ctypes.c_char_p(plugin_dir.encode()))
                decky.logger.info("extract engine (Rust) ready")
            except Exception as e:
                decky.logger.warning("extract engine init failed: %s", e)

        active_gids = set()
        paused_gids = set()
        try:
            from download_queue import DownloadTaskStore
            store = DownloadTaskStore(os.path.join(_state_dir(), "download_tasks.json"))
            self._download_store = store
            restored = store.load()
            for tid, task in restored.items():
                self._downloads.setdefault(tid, task)
            active_gids = store.extract_active_gids(self._downloads)
            paused_gids = store.extract_paused_gids(self._downloads)
            if restored:
                self._persist_downloads()
                decky.logger.info("restored %d persisted download task(s)", len(restored))
        except Exception as e:
            decky.logger.warning("download store init failed: %s", e)

        try:
            if self._engine:
                for task in self._downloads.values():
                    st = str(task.get("status", "") or "").lower()
                    if st in {"pending", "resolving", "downloading", "paused"}:
                        gids = [gid for gid in (task.get("gids") or [task.get("gid")]) if gid]
                        active_gids.update(gids)
                        if st == "paused":
                            paused_gids.update(gids)
                await self._engine.start(active_gids, paused_gids=paused_gids)
                self._record_engine_ok()
                decky.logger.info("download engine (Python) ready")
        except Exception as e:
            self._record_engine_failure(str(e))
            decky.logger.warning("download engine (Python) init failed: %s", e)

        if not getattr(self, "_unloading", False) and hasattr(self, "_start_background"):
            try:
                self._pump_task = self._start_background(self._download_pump_loop())
            except Exception:
                self._pump_task = None

    async def _download_pump_loop(self) -> None:
        """后台独立推进所有未终态下载任务，脱离前端轮询保活 (B1/D11)。"""
        last_wall = time.time()
        last_mono = time.monotonic()
        while not getattr(self, "_unloading", False):
            wall_now = time.time()
            mono_now = time.monotonic()
            if (wall_now - last_wall) - (mono_now - last_mono) > 15.0:
                decky.logger.info(
                    "_download_pump_loop detected suspend/wake gap (%.1fs wall vs %.1fs monotonic)",
                    wall_now - last_wall,
                    mono_now - last_mono,
                )
            last_wall = wall_now
            last_mono = mono_now
            has_active = False
            try:
                active_ids: set[str] = set()
                for tid in list(self._downloads.keys()):
                    task = self._downloads.get(tid)
                    if not isinstance(task, dict):
                        continue
                    st = str(task.get("status", "") or "").lower()
                    ext_st = str(task.get("extract_status", "") or "").lower()
                    imp_st = str(task.get("import_status", "") or "").lower()
                    if st not in ("complete", "failed", "cancelled", "canceled") or (
                        st == "complete" and ext_st not in ("complete", "failed", "cancelled")
                    ) or (
                        st == "complete" and ext_st == "complete" and imp_st not in ("done", "complete", "failed")
                    ):
                        active_ids.add(str(tid))
                    if st in ("pending", "resolving", "downloading") or (
                        st == "complete" and not ext_st
                    ) or (
                        st == "complete" and ext_st == "complete" and task.get("game_id") and not imp_st
                    ):
                        has_active = True
                        await self._advance_task(tid)
                coord = getattr(self, "_rolling_coordinator", None)
                if coord is not None and hasattr(coord, "prune_locks"):
                    coord.prune_locks(active_ids)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                decky.logger.debug("_download_pump_loop iteration note: %s", exc)
            await asyncio.sleep(1.0 if has_active else 2.0)

    # ── 下载 callable ──────────────────────

    async def download_preflight(self, payload=None):
        """下载/安装前置预检：按实际卷估算下载、暂存、同盘峰值与可用空间，列举真实外置卡 (B2/D09/T04)。"""
        from storage_advisor import estimate_install_space

        data = payload if isinstance(payload, dict) else {}
        game_id = str(data.get("game_id", "") or "").strip()
        catalog_entry = self._lookup_catalog_entry(game_id)
        settings = self._load_settings_dict() if hasattr(self, "_load_settings_dict") else {}

        dl_dir = str(data.get("download_path") or "").strip() or (self._get_dl_dir() if hasattr(self, "_get_dl_dir") else settings.get("download_path", ""))
        inst_dir = str(data.get("install_path") or "").strip() or (self._install_base() if hasattr(self, "_install_base") else settings.get("install_path", dl_dir))

        raw_dl_size = data.get("file_size", catalog_entry.get("size_bytes", 0))
        try:
            dl_bytes = int(raw_dl_size or 0)
        except (TypeError, ValueError):
            dl_bytes = 0

        raw_inst_size = data.get("install_size_bytes", catalog_entry.get("install_size_bytes", 0))
        try:
            inst_bytes = int(raw_inst_size or 0)
        except (TypeError, ValueError):
            inst_bytes = 0

        from install_pipeline import needs_extraction, normalize_platform
        plat = normalize_platform(str(data.get("platform") or catalog_entry.get("platform") or ""))
        fname = str(data.get("file_name") or catalog_entry.get("file_name") or "")
        has_archives = bool(data.get("has_archives", needs_extraction(fname, plat) if fname else (plat == "pc")))

        space = estimate_install_space(
            dl_dir,
            inst_dir,
            download_bytes=dl_bytes if dl_bytes > 0 else None,
            install_bytes=inst_bytes if inst_bytes > 0 else None,
            has_archives=has_archives,
        )
        mounts_res = await self.list_media_mounts()
        all_mounts = list((mounts_res.get("data") or {}).get("mounts") or []) if isinstance(mounts_res, dict) else []
        removable = [m for m in all_mounts if m.get("is_removable") is True and m.get("mounted") is not False]
        return _ok({
            **space,
            "mounts": all_mounts,
            "removable_mounts": removable,
        })

    async def download_start(self, payload=None, share_url: str = "", file_id: str = "",
                             file_name: str = "", file_size: int = 0, game_id: str = "",
                             game_title: str = "", access_code: str = "",
                             openpath: str = "", platform: str = "",
                             request_id: str = ""):
        self._ensure_task_runtime()
        data_p = payload if isinstance(payload, dict) else {}
        share_url = str(data_p.get("share_url", share_url) or "")
        file_id = str(data_p.get("file_id", file_id) or "")
        file_name = str(data_p.get("file_name", file_name) or "")
        file_size = int(data_p.get("file_size", file_size) or 0)
        game_id = str(data_p.get("game_id", game_id) or "")
        game_title = str(data_p.get("game_title", game_title) or "")
        access_code = str(data_p.get("access_code", access_code) or "")
        openpath = str(data_p.get("openpath", openpath) or "").strip()
        platform = str(data_p.get("platform", platform) or "").strip()
        request_id = str(data_p.get("request_id", request_id) or "").strip()
        custom_dl_path = str(data_p.get("download_path", "") or "").strip()
        custom_inst_path = str(data_p.get("install_path", "") or "").strip()

        params = (data_p, share_url, file_id, file_name, file_size, game_id, game_title,
                  access_code, openpath, platform, request_id, custom_dl_path, custom_inst_path)
        if not request_id:
            return await self._download_start_once(*params)
        # Reserve before any await. A disconnected caller must not cancel another caller's transfer.
        if not hasattr(self, "_starting"):
            self._starting = {}
        work = self._starting.get(request_id)
        if work is None:
            work = asyncio.create_task(self._download_start_once(*params))
            self._starting[request_id] = work
            work.add_done_callback(lambda done: self._starting.pop(request_id, None))
        return await asyncio.shield(work)

    async def _download_start_once(self, data_p, share_url, file_id, file_name, file_size, game_id,
                                   game_title, access_code, openpath, platform, request_id,
                                   custom_dl_path, custom_inst_path):
        payload = data_p
        if request_id and request_id in self._cancelled_requests:
            return _err("下载请求已取消")
        if request_id:
            prev_tid = self._inflight_requests.get(request_id)
            if prev_tid and prev_tid in self._downloads:
                return _ok(self._task_response(self._downloads[prev_tid]))

        catalog_entry = self._lookup_catalog_entry(game_id)
        if not openpath:
            openpath = str(catalog_entry.get("openpath", "") or "").strip()
        if not platform:
            platform = str(catalog_entry.get("platform", "") or "").strip()
        title_en = str(catalog_entry.get("title_en", "") or "").strip()
        cover_url = self._catalog_item_cover(catalog_entry) if catalog_entry and hasattr(self, "_catalog_item_cover") else ""

        if not share_url or not (file_name or game_title or openpath):
            decky.logger.error("download_start: missing share URL or file name")
            return _err("参数不足")
        if not self._ok:
            decky.logger.error("download_start: cloud subsystem not ready")
            return _err("云盘子系统未就绪")

        # ── 多盘游戏检测：仅对真正的多光盘游戏（multi_disc=True）一次性下载全部兄弟盘 ──
        # 注意：FC/MD/GBA 等多汉化/多版本分组（multi_disc=False）只下载用户选中的单个版本
        grouped_catalog = _group_catalog_items(self._catalog_items)
        disc_variants: list[dict] = []
        is_multi_disc = False
        for item in grouped_catalog:
            if item.get("grouped") and item.get("multi_disc") and len(item.get("variants", [])) >= 2:
                for v in item.get("variants", []):
                    if str(v.get("game_id", "")) == game_id:
                        is_multi_disc = True
                        disc_variants = item.get("variants", [])
                        decky.logger.info("download_start: multi-disc game detected, %d discs", len(disc_variants))
                        break
            if is_multi_disc:
                break

        if is_multi_disc and disc_variants:
            dl_root = custom_dl_path or self._get_dl_dir()
            if mount_err := self._validate_target_dir_mount(dl_root, "download_path"):
                return _err(mount_err)

            all_disc_names: list[str] = []
            missing_variant_names = False
            for i, disc in enumerate(disc_variants):
                raw_name = disc.get("file_name")
                disc_name = str(raw_name).strip() if raw_name is not None else ""
                if disc_name:
                    all_disc_names.append(disc_name)
                    decky.logger.info("download_start: disc %d/%d %s", i+1, len(disc_variants), disc_name)
                else:
                    missing_variant_names = True

            if not all_disc_names or missing_variant_names:
                decky.logger.error("download_start: multi-disc incomplete names, game_id=%s", game_id)
                return _err("多盘分盘文件名不完整")

            from cloud.models import CloudProviderId
            from cloud_download import configured_alist_url, detect_provider_id, format_cloud_error, resolve_provider_credential
            from download_queue import build_file_items, target_disk_path, task_isolated_dir

            provider_id = None
            try:
                alist_url = configured_alist_url(self._session_mgr)
                provider_id = detect_provider_id(share_url, alist_url=alist_url)
                provider = self._get_cloud_provider(provider_id)
                if provider is None:
                    raise RuntimeError("网盘服务未就绪")
                cred = await resolve_provider_credential(self._session_mgr, provider, share_url=share_url)
                resolved = await provider.resolve_share(share_url, cred, access_code=access_code)
                all_files = [f for f in resolved.files if not f.is_directory]
                if not all_files:
                    decky.logger.error("download_start: multi-disc share contains no files")
                    return _err("分享内没有可下载文件")
            except Exception as e:
                decky.logger.error("download_start: multi-disc share resolution failed (%s)", type(e).__name__)
                return _err(format_cloud_error(e, provider_id))

            from install_pipeline import _normalize as _norm_name
            matched_discs = []
            missing_discs = []
            seen_ids = set()
            for disc_name in all_disc_names:
                remaining_files = [f for f in all_files if f.file_id not in seen_ids]
                target = None
                for f in remaining_files:
                    if f.name == disc_name:
                        target = f
                        break
                if not target:
                    disc_lower = disc_name.lower()
                    for f in remaining_files:
                        if str(f.name or "").lower() == disc_lower:
                            target = f
                            break
                if not target:
                    disc_norm = _norm_name(disc_name)
                    if disc_norm:
                        for f in remaining_files:
                            if _norm_name(f.name) == disc_norm:
                                target = f
                                break
                if not target:
                    decky.logger.warning("download_start: disc file not found: %s", disc_name)
                    missing_discs.append(disc_name)
                    continue
                seen_ids.add(target.file_id)
                matched_discs.append(target)

            if not matched_discs:
                decky.logger.error("download_start: all disc files failed to match")
                return _err("所有盘文件匹配失败")
            if missing_discs or len(matched_discs) != len(disc_variants):
                decky.logger.error("download_start: missing discs %s", missing_discs)
                return _err(f"多盘文件未找全（缺少：{'、'.join(missing_discs[:5])}）")

            disc_pwd = access_code or getattr(resolved, "access_code", "") or ""
            dl_names = [f.name for f in matched_discs]
            dl_sizes = [int(getattr(f, "size_bytes", 0) or 0) for f in matched_discs]
            total_size = sum(dl_sizes)
            decky.logger.info("download_start: multi-disc, %d/%d files matched, total=%d",
                              len(matched_discs), len(all_disc_names), total_size)

            if self._engine and self._engine.ready:
                if request_id and request_id in self._cancelled_requests:
                    return _err("下载请求已取消")
                from storage_advisor import validate_storage_mount_path, estimate_install_space
                vol_id = str(validate_storage_mount_path(dl_root).get("volume_id", "") or "")
                inst_root_check = custom_inst_path or (self._install_base() if hasattr(self, "_install_base") else dl_root)
                space_check = estimate_install_space(
                    dl_root,
                    inst_root_check,
                    download_bytes=total_size if total_size > 0 else None,
                    install_bytes=None,
                    has_archives=True,
                )
                if not space_check["sufficient"] and "download_space_insufficient" in space_check["warnings"]:
                    return _err("下载磁盘可用空间不足，无法启动下载")

                task_id = uuid.uuid4().hex[:12]
                download_dir = task_isolated_dir(
                    dl_root,
                    task_id=task_id,
                    game_id=game_id,
                    provider=provider_id.value,
                    share_id=resolved.share_id,
                )
                os.makedirs(download_dir, exist_ok=True)
                file_items = build_file_items(
                    matched_discs,
                    provider_id=provider_id.value,
                    share_id=resolved.share_id,
                    share_url=share_url,
                    access_code=access_code or getattr(resolved, "access_code", "") or "",
                    download_dir=download_dir,
                    owner_task_id=task_id,
                )
                for it in file_items:
                    if vol_id:
                        it["target_volume_id"] = vol_id
                primary_dir, primary_name = target_disk_path(download_dir, file_items[0])
                task = {
                    "task_id": task_id, "owner_task_id": task_id, "request_id": request_id,
                    "target_volume_id": vol_id, "gids": [], "gid": "",
                    "game_id": game_id, "game_title": game_title,
                    "game_title_en": title_en,
                    "platform": platform or self._get_platform_for_game(game_id),
                    "openpath": openpath,
                    "share_url": share_url,
                    "provider": provider_id.value,
                    "file_names": dl_names, "file_name": dl_names[0] if dl_names else file_name,
                    "file_sizes": dl_sizes, "file_size": total_size,
                    "status": "downloading", "progress": 0.0, "speed": 0,
                    "completed": 0, "total": total_size, "error": "",
                    "archive_password": disc_pwd,
                    "multi_disc": True, "disc_variant_index": 0,
                    "download_dir": download_dir,
                    "install_root_override": custom_inst_path,
                    "file_path": os.path.join(primary_dir, primary_name) if dl_names else "",
                    "file_items": file_items,
                    "cover_url": cover_url,
                }
                if request_id:
                    self._inflight_requests[request_id] = task_id
                try:
                    await self._get_download_coordinator().start_task(
                        task,
                        self._engine.rpc,
                        self._link_fetcher_for_task(task),
                        download_dir,
                    )
                    if request_id and request_id in self._cancelled_requests:
                        for gid_c in list(task.get("gids") or []):
                            try:
                                await self._engine.rpc.remove(gid_c)
                            except Exception:
                                pass
                        return _err("下载请求已取消")
                    self._record_engine_ok()
                except Exception as e:
                    self._record_engine_failure(str(e))
                    try:
                        for r_dir, _d, _f in os.walk(download_dir, topdown=False):
                            if not os.listdir(r_dir):
                                os.rmdir(r_dir)
                    except OSError:
                        pass
                    decky.logger.error("download_start: multi-disc start failed (%s): %s", type(e).__name__, _sanitize_for_socket(str(e)))
                    return _err(format_cloud_error(e, provider_id))

                self._downloads[task_id] = task
                self._persist_downloads()
                return _ok(self._task_response(task))

            decky.logger.error("download_start: engine not ready, game_id=%s", game_id)
            return _err("下载引擎未就绪")

        # ── 单盘/非多盘：正常下载 ──
        provider_id = None
        try:
            from cloud_download import configured_alist_url, detect_provider_id, format_cloud_error, resolve_cloud_download_plan
            from download_queue import build_file_items, target_disk_path, task_isolated_dir
            from install_pipeline import classify_game, needs_extraction, normalize_platform

            alist_url = configured_alist_url(self._session_mgr)
            provider_id = detect_provider_id(share_url, alist_url=alist_url)
            plat = normalize_platform(platform or self._get_platform_for_game(game_id))
            game_type = classify_game(game_id, plat, file_name)

            decky.logger.info("download_start: resolving share (%s)", provider_id.value)
            plan = await resolve_cloud_download_plan(
                share_url=share_url,
                file_name=file_name or game_title,
                game_id=game_id,
                game_title=game_title,
                platform=plat,
                openpath=openpath,
                access_code=access_code,
                session_mgr=self._session_mgr,
                tianyi_provider=self._tianyi,
                baidu_provider=self._get_baidu_provider(),
                providers=self._cloud_provider_map(),
            )
            dl_files = plan.files
            all_names = [f.name for f in dl_files]
            all_sizes = [int(f.size_bytes or 0) for f in dl_files]
            total_size = sum(all_sizes)

            decky.logger.info("download_start: share=%s selected %d files, total_size=%d",
                              _redact_log_target(plan.share_id), len(dl_files), total_size)

            # Python 引擎（优先，asyncio 适配 Decky 环境 + 滚动派发/直链自动刷新）
            if self._engine and self._engine.ready:
                if request_id and request_id in self._cancelled_requests:
                    return _err("下载请求已取消")
                from storage_advisor import validate_storage_mount_path, estimate_install_space

                has_rel_dir = any(bool(f.rel_dir) for f in dl_files)
                has_archives = any(needs_extraction(f.name, plat) for f in dl_files)
                has_unpacked_exe = any(str(f.name or "").lower().endswith(".exe") for f in dl_files)
                task_id = uuid.uuid4().hex[:12]
                created_custom_dir = False
                dl_root_base = custom_dl_path or self._get_dl_dir()
                inst_root_base = custom_inst_path or (self._install_base() if hasattr(self, "_install_base") else dl_root_base)

                if game_type == "pc" and (has_rel_dir or has_unpacked_exe or not has_archives):
                    install_root = inst_root_base
                    if mount_err := self._validate_target_dir_mount(install_root, "install_path"):
                        return _err(mount_err)
                    space_check = estimate_install_space(
                        install_root,
                        install_root,
                        download_bytes=total_size if total_size > 0 else None,
                        install_bytes=None,
                        has_archives=False,
                    )
                    if not space_check["sufficient"] and ("download_space_insufficient" in space_check["warnings"] or "install_space_insufficient" in space_check["warnings"]):
                        return _err("安装磁盘可用空间不足，无法启动下载")
                    os.makedirs(install_root, exist_ok=True)
                    safe_gid_hint = _safe_path_component(game_id, fallback="game")
                    base_dir_name = _safe_path_component(title_en or game_title or safe_gid_hint, fallback=f"pc-{safe_gid_hint}")
                    candidate_dir = os.path.join(install_root, base_dir_name)
                    if os.path.exists(candidate_dir):
                        download_dir = tempfile.mkdtemp(prefix=base_dir_name + "-", dir=install_root)
                        created_custom_dir = True
                    else:
                        os.makedirs(candidate_dir, exist_ok=True)
                        download_dir = candidate_dir
                        created_custom_dir = True
                else:
                    dl_root = dl_root_base
                    if mount_err := self._validate_target_dir_mount(dl_root, "download_path"):
                        return _err(mount_err)
                    space_check = estimate_install_space(
                        dl_root,
                        inst_root_base,
                        download_bytes=total_size if total_size > 0 else None,
                        install_bytes=int(catalog_entry.get("install_size_bytes") or 0) or None,
                        has_archives=bool(has_archives),
                    )
                    if not space_check["sufficient"] and ("download_space_insufficient" in space_check["warnings"] or "same_volume_peak_insufficient" in space_check["warnings"]):
                        return _err("目标磁盘可用空间不足，无法启动下载")
                    download_dir = task_isolated_dir(
                        dl_root,
                        task_id=task_id,
                        game_id=game_id,
                        provider=plan.provider_id.value,
                        share_id=plan.share_id,
                    )
                    os.makedirs(download_dir, exist_ok=True)
                    created_custom_dir = True

                target_vol_id = str(validate_storage_mount_path(download_dir).get("volume_id", "") or "")
                file_items = build_file_items(
                    dl_files,
                    provider_id=plan.provider_id.value,
                    share_id=plan.share_id,
                    share_url=plan.share_url,
                    access_code=plan.access_code,
                    download_dir=download_dir,
                    owner_task_id=task_id,
                )
                for it in file_items:
                    if target_vol_id:
                        it["target_volume_id"] = target_vol_id
                primary_dir, primary_name = target_disk_path(download_dir, file_items[0])

                task = {
                    "task_id": task_id,
                    "owner_task_id": task_id,
                    "request_id": request_id,
                    "target_volume_id": target_vol_id,
                    "install_root_override": custom_inst_path,
                    "gids": [],
                    "gid": "",
                    "game_id": game_id,
                    "game_title": game_title,
                    "game_title_en": title_en,
                    "platform": plat,
                    "openpath": openpath,
                    "share_url": plan.share_url,
                    "provider": plan.provider_id.value,
                    "file_names": all_names,
                    "file_name": all_names[0] if all_names else file_name,
                    "file_sizes": all_sizes,
                    "file_size": total_size,
                    "status": "downloading",
                    "progress": 0.0,
                    "speed": 0,
                    "completed": 0,
                    "total": total_size,
                    "error": "",
                    "archive_password": plan.archive_password or "",
                    "archive_passwords": _extract_archive_password_candidates(
                        str(catalog_entry.get("notes") or catalog_entry.get("note") or ""),
                    ),
                    "download_dir": download_dir,
                    "file_path": os.path.join(primary_dir, primary_name) if all_names else "",
                    "file_items": file_items,
                    "cover_url": cover_url,
                }
                if request_id:
                    self._inflight_requests[request_id] = task_id
                try:
                    await self._get_download_coordinator().start_task(
                        task,
                        self._engine.rpc,
                        self._link_fetcher_for_task(task),
                        download_dir,
                    )
                    if request_id and request_id in self._cancelled_requests:
                        for gid_c in list(task.get("gids") or []):
                            try:
                                await self._engine.rpc.remove(gid_c)
                            except Exception:
                                pass
                        return _err("下载请求已取消")
                    self._record_engine_ok()
                except Exception:
                    self._record_engine_failure("start_task failed")
                    if created_custom_dir and os.path.isdir(download_dir):
                        try:
                            for r_dir, _d, _f in os.walk(download_dir, topdown=False):
                                if not os.listdir(r_dir):
                                    os.rmdir(r_dir)
                        except OSError:
                            pass
                    raise
                self._downloads[task_id] = task
                self._persist_downloads()
                decky.logger.info("download_start: using Python rolling engine (%s), %d/%d active, task=%s",
                                  plan.provider_id.value, len(task.get("gids", [])), len(file_items), task_id)
                return _ok(self._task_response(task))

            # Rust 引擎（回退 — 无 rolling coordinator 时直接批量拉直链）
            if _rust_download and _core:
                fetch_fn = self._link_fetcher_for_task({
                    "share_url": plan.share_url,
                    "archive_password": plan.archive_password,
                })
                all_urls: list[str] = []
                for f in dl_files:
                    link = await fetch_fn({
                        "file_id": f.file_id,
                        "share_id": plan.share_id,
                        "share_url": plan.share_url,
                        "access_code": plan.access_code,
                        "provider": plan.provider_id.value,
                    })
                    u = str(getattr(link, "url", link) or "").strip()
                    if u:
                        all_urls.append(u)
                if not all_urls:
                    return _err("获取直链失败")
                urls_json = ctypes.c_char_p(json.dumps(all_urls).encode())
                names_json = ctypes.c_char_p(json.dumps(all_names).encode())
                sizes_json = ctypes.c_char_p(json.dumps(all_sizes).encode())
                cookie_c = ctypes.c_char_p(b"")
                result_c = _core.nfc_download_start(urls_json, names_json, sizes_json, cookie_c)
                result = ctypes.string_at(result_c).decode() if result_c else ""
                _core.nfc_free(result_c)
                if result.startswith("__err__"):
                    return _err(result[7:])
                task_id = result
                download_dir = self._get_dl_dir()
                task = {
                    "task_id": task_id,
                    "gids": [],
                    "gid": "",
                    "game_id": game_id,
                    "game_title": game_title,
                    "game_title_en": title_en,
                    "platform": plat,
                    "file_names": all_names,
                    "file_name": all_names[0] if all_names else file_name,
                    "file_sizes": all_sizes,
                    "file_size": total_size,
                    "status": "downloading",
                    "progress": 0.0,
                    "speed": 0,
                    "completed": 0,
                    "total": total_size,
                    "error": "",
                    "archive_password": plan.archive_password or "",
                    "archive_passwords": _extract_archive_password_candidates(
                        str(catalog_entry.get("notes") or catalog_entry.get("note") or ""),
                    ),
                    "download_dir": download_dir,
                    "file_path": os.path.join(download_dir, all_names[0]) if all_names else "",
                    "cover_url": cover_url,
                }
                self._downloads[task_id] = task
                self._persist_downloads()
                return _ok(self._task_response(task))

            return _err("下载引擎未就绪")
        except Exception as e:
            decky.logger.error("download_start failed (%s): %s", type(e).__name__, _sanitize_for_socket(str(e)))
            try:
                from cloud_download import format_cloud_error
                return _err(format_cloud_error(e, provider_id))
            except Exception:
                return _err(str(e))

    @staticmethod
    def _is_engine_transport_error(exc: Exception) -> bool:
        if isinstance(exc, (ConnectionError, TimeoutError, asyncio.TimeoutError, OSError)):
            return True
        msg = str(exc or "").lower()
        return any(tok in msg for tok in (
            "connection refused",
            "cannot connect",
            "timed out",
            "timeout",
            "server disconnected",
            "clientconnectorerror",
            "下载引擎",
            "查询下载状态失败",
        ))

    @staticmethod
    def _compute_dir_bytes(path: str) -> int:
        if not path or not os.path.isdir(path):
            return 0
        total = 0
        try:
            for r_dir, _dirs, files in os.walk(path):
                for name in files:
                    fp = os.path.join(r_dir, name)
                    try:
                        if not os.path.islink(fp):
                            total += os.path.getsize(fp)
                    except OSError:
                        pass
        except OSError:
            pass
        return total

    async def _advance_task(self, task_id: str) -> dict | None:
        """推进单个任务状态机（供后台循环与 download_poll 共用）(B1/D08/D11/D12)。"""
        from download_queue import sync_task_lifecycle, verify_completed_file_sizes

        self._ensure_task_runtime()
        task = self._downloads.get(task_id)
        if not task:
            return None

        # ── 滚动队列引擎（支持直链自动刷新 + 分批派发）──
        if task.get("file_items"):
            if not (self._engine and self._engine.ready):
                if str(task.get("status", "") or "").lower() in ("pending", "resolving", "downloading"):
                    self._record_engine_failure("下载引擎未就绪")
                sync_task_lifecycle(task)
                return task

            dl_dir = str(task.get("download_dir") or "").strip() or os.path.dirname(task.get("file_path") or "") or self._get_dl_dir()
            prev_sig = (
                task.get("status"),
                task.get("extract_status"),
                task.get("import_status"),
                task.get("error_category"),
                tuple(task.get("gids") or ()),
                tuple(
                    (it.get("status"), it.get("gid"), it.get("refresh_attempts"))
                    for it in (task.get("file_items") or ())
                ),
            )
            try:
                handled = await self._get_download_coordinator().poll_task(
                    task,
                    self._engine.rpc,
                    self._link_fetcher_for_task(task),
                    dl_dir,
                )
                poll_err = str(task.get("error", "") or "")
                if poll_err and str(task.get("status", "")).lower() != "failed" and self._is_engine_transport_error(RuntimeError(poll_err)):
                    self._record_engine_failure(poll_err)
                else:
                    self._record_engine_ok()
            except Exception as e:
                if self._is_engine_transport_error(e):
                    self._record_engine_failure(str(e))
                if str(task.get("status", "")).lower() != "failed":
                    task["error"] = str(e)
                sync_task_lifecycle(task)
                return task

            if handled:
                if task.get("status") == "complete":
                    # D08: 仅对实盘存在的文件复核可信长度（Mock 无落盘不阻塞排队）
                    existing_items = []
                    for it in (task.get("file_items") or ()):
                        if not isinstance(it, dict):
                            continue
                        dp = str(it.get("disk_path", "") or "").strip()
                        if dp and os.path.isfile(dp):
                            existing_items.append(it)
                    if existing_items:
                        ver = verify_completed_file_sizes({"file_items": existing_items}, dl_dir)
                        if not ver.get("ok"):
                            mm = (ver.get("mismatches") or [{}])[0]
                            task["status"] = "failed"
                            task["error_category"] = "size_mismatch"
                            task["first_failed_file"] = str(mm.get("name", "") or "")
                            task["error"] = (
                                f"文件 {mm.get('name', '')} 实收长度 ({mm.get('actual', 0)}) "
                                f"与预期长度 ({mm.get('expected', 0)}) 不符，请校验或重下"
                            )
                            sync_task_lifecycle(task, bump_revision=True)
                            self._persist_downloads()
                            return task

                if task.get("status") == "complete" and not task.get("extract_task_id") and not task.get("extract_status"):
                    task["extract_status"] = "queued"
                    self._start_background(self._delayed_extract(task_id, task, task.get("extract_generation", 0)))
                elif (
                    task.get("status") == "complete"
                    and task.get("extract_status") == "complete"
                    and task.get("game_id")
                    and not task.get("import_status")
                ):
                    task["import_status"] = "discovering"
                    self._persist_downloads()
                    self._start_background(self._auto_import_after_extract(task_id, task))
                sync_task_lifecycle(task)
                next_sig = (
                    task.get("status"),
                    task.get("extract_status"),
                    task.get("import_status"),
                    task.get("error_category"),
                    tuple(task.get("gids") or ()),
                    tuple(
                        (it.get("status"), it.get("gid"), it.get("refresh_attempts"))
                        for it in (task.get("file_items") or ())
                    ),
                )
                if next_sig != prev_sig:
                    self._persist_downloads()
                return task

        # ── 解压进度（_auto_extract 已用 asyncio 子进程，进度由后台协程直接写入 task）──

        # Python 引擎（优先）— 支持多文件
        gids = task.get("gids", [])
        if not gids:
            gid = task.get("gid", "")
            if gid:
                gids = [gid]
        if gids and self._engine and self._engine.ready:
            try:
                total_completed = 0
                total_size = 0
                total_speed = 0
                all_complete = True
                any_failed = False
                errors: list[str] = []

                for gid in gids:
                    status = await self._engine.rpc.tell_status(gid)
                    t = int(status.get("totalLength", 0) or 0)
                    c = int(status.get("completedLength", 0) or 0)
                    s = int(status.get("downloadSpeed", 0) or 0)
                    st = str(status.get("status", ""))

                    total_completed += c
                    total_size += t
                    total_speed += s

                    if st in ("error", "removed"):
                        all_complete = False
                        any_failed = True
                        errors.append(str(status.get("errorMessage", "")))
                    elif st != "complete":
                        all_complete = False

                self._record_engine_ok()
                if total_size > 0:
                    task["total"] = total_size
                    task["progress"] = round(total_completed * 100.0 / total_size, 1)
                task["completed"] = total_completed
                task["speed"] = total_speed

                if all_complete:
                    task["status"] = "complete"
                    task["progress"] = 100.0
                    # 等 1 秒确保文件刷盘，再触发解压
                    if not task.get("extract_task_id") and not task.get("extract_status"):
                        task["extract_status"] = "queued"
                        self._start_background(self._delayed_extract(task_id, task, task.get("extract_generation", 0)))
                    sync_task_lifecycle(task, bump_revision=True)
                    self._persist_downloads()
                elif any_failed:
                    task["status"] = "failed"
                    task["error"] = "; ".join(e for e in errors if e) or "下载失败"
                    sync_task_lifecycle(task, bump_revision=True)
                    self._persist_downloads()
                elif task.get("status") != "paused":
                    task["status"] = "downloading"
                    sync_task_lifecycle(task)
                return task
            except Exception as e:
                if self._is_engine_transport_error(e):
                    self._record_engine_failure(str(e))
                task["error"] = _sanitize_for_socket(str(e))
                sync_task_lifecycle(task)
                return task

        # Rust 引擎（回退）— 只处理 Rust 下载，不阻挡 Python 引擎
        rust_handled = False
        if _rust_download and _core:
            tid_c = ctypes.c_char_p(task_id.encode())
            result_c = _core.nfc_download_poll(tid_c)
            result = ctypes.string_at(result_c).decode() if result_c else "{}"
            _core.nfc_free(result_c)
            if not result.startswith("__err__") and result != "{}":
                try:
                    import json as _j
                    data = _j.loads(result)
                    if isinstance(data, dict):
                        files = data.get("files", [])
                        if files and isinstance(files, list):
                            f0 = files[0]
                            total = int(f0.get("size_bytes", 0))
                            dl = int(f0.get("downloaded", 0))
                            state = str(f0.get("state", ""))
                            if total > 0:
                                task["total"] = total
                                task["progress"] = round(dl*100.0/total, 1)
                            task["completed"] = dl
                            task["speed"] = 0
                            if "Complete" in state:
                                task["status"] = "complete"
                                task["progress"] = 100.0
                                rust_handled = True
                                if not task.get("extract_task_id") and not task.get("extract_status"):
                                    task["extract_status"] = "queued"
                                    self._start_background(self._auto_extract(task_id, task))
                            elif "Failed" in state:
                                task["status"] = "failed"
                                task["error"] = str(f0.get("state", "失败"))
                                rust_handled = True
                        task_state = data.get("task_state", "")
                        if "Complete" in str(task_state):
                            task["status"] = "complete"
                            rust_handled = True
                            if not task.get("extract_task_id") and not task.get("extract_status"):
                                task["extract_status"] = "queued"
                                self._start_background(self._auto_extract(task_id, task))
                        elif "Failed" in str(task_state):
                            task["status"] = "failed"
                            task["error"] = str(task_state)
                            rust_handled = True
                except Exception:
                    pass
            if rust_handled:
                sync_task_lifecycle(task)
                return task

        # Python 回退
        gid = task.get("gid", "")
        if not gid or not self._engine or not self._engine.ready:
            if gid and not (self._engine and self._engine.ready):
                self._record_engine_failure("下载引擎未就绪")
            sync_task_lifecycle(task)
            return task
        try:
            status = await self._engine.rpc.tell_status(gid)
            self._record_engine_ok()
            total = int(status.get("totalLength", 0) or 0)
            completed = int(status.get("completedLength", 0) or 0)
            speed = int(status.get("downloadSpeed", 0) or 0)
            aria_status = str(status.get("status", ""))
            if total > 0:
                task["total"] = total
                task["progress"] = round(completed * 100.0 / total, 1)
            task["completed"] = completed
            task["speed"] = speed
            if aria_status == "complete":
                task["status"] = "complete"
                task["progress"] = 100.0
                if not task.get("extract_task_id") and not task.get("extract_status"):
                    task["extract_status"] = "queued"
                    self._start_background(self._auto_extract(task_id, task))
            elif aria_status == "error":
                task["status"] = "failed"
                task["error"] = str(status.get("errorMessage", "下载失败"))
            elif aria_status == "paused":
                task["status"] = "paused"
            elif aria_status in ("active", "waiting"):
                task["status"] = "downloading"
        except Exception as e:
            if self._is_engine_transport_error(e):
                self._record_engine_failure(str(e))
            task["error"] = _sanitize_for_socket(str(e))
        sync_task_lifecycle(task)
        return task

    async def download_poll(self, payload=None, task_id: str = ""):
        task_id = str(payload.get("task_id", task_id) if isinstance(payload, dict) else str(task_id or ""))
        if not task_id or task_id not in self._downloads:
            return _err("任务不存在")
        task = await self._advance_task(task_id)
        if not task:
            return _err("任务不存在")
        resp = self._task_response(task)
        resp["engine_health"] = self._get_engine_health()
        return _ok(resp)

    async def _auto_import_after_extract(self, task_id: str, task: dict):
        """解压完成后自动导入 Steam（后台异步）— 支持 PC / 模拟器本体 / ROM"""
        # 多盘游戏：只有第一张盘导入 Steam，其余盘只解压
        if task.get("multi_disc") and task.get("disc_variant_index", 0) > 0:
            task["import_status"] = "complete"
            decky.logger.info("_auto_import: disc %d (multi-disc), skipping Steam import",
                              task.get("disc_variant_index", 0))
            return

        try:
            extract_output = task.get("extract_output", "")
            if not extract_output or not os.path.isdir(extract_output):
                decky.logger.info("_auto_import: no extract output dir")
                task["import_status"] = "failed"
                task["import_error"] = "解压或安装目录不存在，请重试或取消任务"
                return

            game_id = str(task.get("game_id", ""))
            game_title = str(task.get("game_title", ""))
            if not game_id:
                decky.logger.info("_auto_import: no game_id, skip")
                if str(task.get("import_status", "") or "").lower() == "discovering":
                    task["import_status"] = ""
                return
            await self._auto_import_after_extract_inner(task_id, task, extract_output, game_id, game_title)
        finally:
            self._persist_downloads()

    async def _auto_import_after_extract_inner(self, task_id: str, task: dict, extract_output: str, game_id: str, game_title: str):

        if game_id.endswith("_emulator"):
            platform = game_id.removesuffix("_emulator")
            task["import_status"] = "importing"
            staged_dir = ""
            details = {}
            try:
                import shutil
                manager = self._emulator_manager()
                manager.info(platform)
                source = extract_output
                dl_root = self._get_dl_dir()
                task_dl_dir = str(task.get("download_dir") or "").strip() or os.path.dirname(task.get("file_path") or "") or dl_root
                source_real = os.path.realpath(source)
                shared_roots = {
                    os.path.realpath(p)
                    for p in (dl_root, task_dl_dir, os.path.dirname(task.get("file_path") or ""))
                    if p
                }
                # 直接下载（含嵌套目录）的 AppImage 不能将整个下载根目录交给 manager.deploy 移动。
                if task.get("has_extracted_archives") is False or source_real in shared_roots:
                    staged_dir = tempfile.mkdtemp(prefix="emulator-", dir=dl_root)
                    source = staged_dir
                    file_items = task.get("file_items") or []
                    if file_items:
                        from download_queue import target_disk_path
                        for it in file_items:
                            src_dir, src_name = target_disk_path(task_dl_dir, it)
                            dst_dir, dst_name = target_disk_path(staged_dir, it)
                            os.makedirs(dst_dir, exist_ok=True)
                            await asyncio.to_thread(
                                shutil.copy2,
                                os.path.join(src_dir, src_name),
                                os.path.join(dst_dir, dst_name),
                            )
                    else:
                        for name in task.get("file_names", []):
                            if os.path.basename(name) != name:
                                raise ValueError("安装文件名包含目录")
                            await asyncio.to_thread(
                                shutil.copy2,
                                os.path.join(task_dl_dir, name),
                                os.path.join(staged_dir, name),
                            )
                details = await asyncio.to_thread(manager.deploy, platform, source)
                task["extract_output"] = details["install_dir"]
                task["steam_exe"] = details["executable"]
                task["platform"] = platform
                task["game_type"] = "emulator"
                task["import_status"] = "complete"
                task["configuration_message"] = "模拟器已部署，可在模拟器中心应用推荐配置并启动"
                return
            except Exception as e:
                task["import_status"] = "failed"
                task["import_error"] = str(e)
                return
            finally:
                if staged_dir and os.path.isdir(staged_dir):
                    install_real = os.path.realpath(str(details.get("install_dir", "") or ""))
                    if install_real != os.path.realpath(staged_dir):
                        import shutil
                        shutil.rmtree(staged_dir, ignore_errors=True)

        # 优先保留任务自带的变体参数（openpath / platform / game_title），仅缺失时回退目录查找
        openpath = str(task.get("openpath", "") or "").strip()
        platform = str(task.get("platform", "") or "").strip().lower()
        if not openpath or not platform or not game_title:
            for item in self._catalog_items:
                if str(item.get("game_id", "")) == game_id:
                    if not openpath:
                        openpath = str(item.get("openpath", "") or "").strip()
                    if not platform:
                        platform = str(item.get("platform", "") or "").strip().lower()
                    if not game_title:
                        game_title = str(item.get("title_zh", "") or item.get("title", ""))
                    break
        decky.logger.info("_auto_import: game_id=%s platform=%s catalog_items=%d",
                          game_id, platform or "(not found)", len(self._catalog_items))

        try:
            from install_pipeline import classify_game, is_rom, find_emulator_appimage, build_rom_launch_args
        except Exception as _e:
            decky.logger.error("_auto_import: install_pipeline import failed: %s", _e)
            task["import_status"] = "failed"
            task["import_error"] = f"pipeline import: {_e}"
            return

        game_type = classify_game(game_id, platform, str(task.get("file_name", "")))
        task["game_type"] = game_type
        task["platform"] = platform
        decky.logger.info("_auto_import: game_type=%s platform=%s", game_type, platform)

        # ═══ ROM 导入：模拟器作启动器 + ROM 作参数 ═══
        if game_type == "emulator_rom":
            rom_path = task.get("rom_path", "")
            if not rom_path:
                # 在 extract_output 中递归搜索 ROM 文件，多盘游戏优先 Disc 1/A，PS3 兼容 EBOOT.BIN
                found_roms = []
                for root, _, files in os.walk(extract_output):
                    for fname in files:
                        if is_rom(fname, platform) or (platform == "ps3" and fname.upper() == "EBOOT.BIN"):
                            found_roms.append(os.path.join(root, fname))
                if found_roms:
                    if platform == "ps3":
                        def _ps3_rom_rank(p: str):
                            norm = p.replace("\\", "/").lower()
                            if norm.endswith("/ps3_game/usrdir/eboot.bin"):
                                return (0, norm)
                            if os.path.basename(norm) == "eboot.bin":
                                return (1, norm)
                            return (2, norm)
                        found_roms.sort(key=_ps3_rom_rank)
                    else:
                        # 排序：Disc 1/A 排前面
                        found_roms.sort(key=lambda p: os.path.basename(p).lower())
                    rom_path = found_roms[0]
                    decky.logger.info("_auto_import: selected ROM %s (of %d found)",
                                      os.path.basename(rom_path), len(found_roms))
            # 还原 GBK 文件名（7zz 解压中文 zip 产生 surrogate，需还原为磁盘真实路径）
            if rom_path:
                rom_path = _fix_fs_path(rom_path)
            if not rom_path:
                task["import_status"] = "failed"
                task["import_error"] = f"未找到 {platform.upper()} ROM 文件（解压目录: {extract_output}）"
                decky.logger.info("_auto_import: no ROM found in %s", extract_output)
                return

            # 找模拟器 AppImage
            emu_appimage = self._emulator_manager().executable(platform)
            if not emu_appimage:
                task["import_status"] = "failed"
                task["import_error"] = f"未安装 {platform.upper()} 模拟器，请先在设置中安装"
                decky.logger.info("_auto_import: no emulator for platform=%s", platform)
                return

            # 构建启动参数
            from install_pipeline import emulator_launch_options
            launch_opts = emulator_launch_options(platform, emu_appimage, rom_path)
            decky.logger.info("_auto_import: ROM import emu=%s rom=%s launch=%s", emu_appimage, rom_path, launch_opts)

            userdata_dir, userdata_err = _resolve_steam_userdata_for_write()
            if not userdata_dir:
                decky.logger.error("_auto_import: ROM ambiguous or missing Steam userdata (%s)", userdata_err)
                task["import_status"] = "failed"
                task["import_error"] = "检测到多个 Steam 账号或账号未就绪，已暂停写入快捷方式，请先确认目标账号"
                return
            steam_id = os.path.basename(userdata_dir)
            shortcuts_path = os.path.join(userdata_dir, "config", "shortcuts.vdf")

            import subprocess as _sp
            loop = asyncio.get_event_loop()
            _minimal_env = {
                "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
                "HOME": os.environ.get("HOME", os.path.expanduser("~")),
                "USER": os.environ.get("USER", "deck"),
                "LANG": "en_US.UTF-8",
                "LC_ALL": "en_US.UTF-8",
            }

            try:
                from installed_games import reconcile_shortcut_import

                pre_existing_ids: list[int] = []
                if os.path.isfile(shortcuts_path):
                    try:
                        from vdf import binary_load
                        with open(shortcuts_path, "rb") as _sfh:
                            _sdata = binary_load(_sfh, raise_on_remaining=True)
                        for _sc in (_sdata.get("shortcuts") or {}).values():
                            if isinstance(_sc, dict) and _sc.get("appid"):
                                pre_existing_ids.append(int(_sc["appid"]) & 0xFFFFFFFF)
                    except Exception:
                        pass

                intent = dict(task.get("import_intent") or {}) if isinstance(task.get("import_intent"), dict) else {}
                rec_res = reconcile_shortcut_import(
                    shortcuts_path,
                    exe_path=emu_appimage,
                    start_dir=os.path.dirname(emu_appimage),
                    launch_options=launch_opts,
                    rom_path=rom_path,
                    game_id=str(game_id or ""),
                    desired_title=game_title,
                    pre_existing_appids=intent.get("pre_existing_appids") if intent else None,
                    assigned_appid=int(task.get("steam_appid") or intent.get("assigned_appid") or 0),
                )
                if rec_res.get("status") == "ambiguous":
                    task["import_status"] = "awaiting_verification"
                    task["shortcut_candidates"] = rec_res.get("candidates") or []
                    task["import_error"] = "发现多个匹配的 Steam 入口，请核对后选择绑定"
                    self._persist_downloads()
                    return
                if rec_res.get("status") == "matched" and int(rec_res.get("appid") or 0):
                    recovered_appid = int(rec_res["appid"])
                    task["steam_appid"] = recovered_appid
                    task["steam_exe"] = emu_appimage
                    task["game_title"] = game_title
                    task["launch_options"] = launch_opts
                    task["start_dir"] = os.path.dirname(emu_appimage)
                    task["rom_path"] = rom_path
                    if intent:
                        intent["assigned_appid"] = recovered_appid
                        task["import_intent"] = intent
                    self._persist_downloads()
                    await self.steam_finish_import({"task_id": task_id, "appid": recovered_appid})
                    return

                # 写入创建意图再交由前端 AddShortcut，确保中断恢复有凭可依 (B6)
                task["import_intent"] = {
                    "account_dir": userdata_dir,
                    "account_id": steam_id,
                    "game_id": str(game_id or ""),
                    "game_title": game_title,
                    "steam_exe": emu_appimage,
                    "start_dir": os.path.dirname(emu_appimage),
                    "launch_options": launch_opts,
                    "rom_path": rom_path,
                    "pre_existing_appids": intent.get("pre_existing_appids") or pre_existing_ids,
                    "created_at": intent.get("created_at") or time.time(),
                }
                task["import_status"] = "need_shortcut"
                task["steam_exe"] = emu_appimage
                task["game_title"] = game_title
                task["launch_options"] = launch_opts
                task["start_dir"] = os.path.dirname(emu_appimage)
                task["rom_path"] = rom_path
                self._persist_downloads()
                decky.logger.info("_auto_import: ROM need_shortcut exe=%s title=%s", emu_appimage, game_title)
                return

            except Exception as e:
                decky.logger.error("_auto_import: ROM import failed: %s", e)
                task["import_status"] = "failed"
                task["import_error"] = f"ROM 导入失败: {e}"
                return

        # ═══ 以下是 PC 游戏 / 模拟器本体的导入逻辑 ═══

        if not _core:
            task["import_status"] = "failed"
            task["import_error"] = "Rust core not loaded"
            return

        try:
            task["import_status"] = "discovering"
            loop = asyncio.get_event_loop()

            # Step 1: 发现 exe（忽略 .docx/.txt 等非可执行提示，防止误绑定文档为启动文件）
            is_emulator_tool = str(game_id).endswith("_emulator")
            exe_openpath = openpath
            if exe_openpath and not is_emulator_tool:
                lower_op = exe_openpath.lower()
                if not lower_op.endswith((".exe", ".bat", ".cmd", ".com", ".sh")):
                    exe_openpath = ""
            decky.logger.info("_auto_import: discovering exe in %s, openpath=%s", extract_output, exe_openpath or "(heuristic)")
            disc_c = await loop.run_in_executor(
                None,
                lambda: _core.nfc_steam_discover_exe(
                    ctypes.c_char_p(extract_output.encode()),
                    ctypes.c_char_p(exe_openpath.encode()),
                )
            )
            disc_str = ctypes.cast(disc_c, ctypes.c_char_p).value.decode() if disc_c else "{}"
            _core.nfc_free(disc_c)
            disc = json.loads(disc_str) if isinstance(disc_str, str) else {}

            if not disc.get("found"):
                # 模拟器本体回退：搜索可执行文件
                if is_emulator_tool:
                    import glob as _glob
                    # 搜索 .AppImage / .appimage
                    exe_candidates = (
                        _glob.glob(os.path.join(extract_output, "**", "*.AppImage"), recursive=True)
                        + _glob.glob(os.path.join(extract_output, "**", "*.appimage"), recursive=True)
                        + _glob.glob(os.path.join(extract_output, "**", "*.exe"), recursive=True)
                        + _glob.glob(os.path.join(extract_output, "**", "*.bin"), recursive=True)
                    )
                    # 如果没有可执行文件，尝试找 tar.gz/tar 包做二次解压
                    if not exe_candidates:
                        tar_candidates = (
                            _glob.glob(os.path.join(extract_output, "**", "*.tar.gz"), recursive=True)
                            + _glob.glob(os.path.join(extract_output, "**", "*.tar"), recursive=True)
                        )
                        if tar_candidates:
                            decky.logger.info("_auto_import: found tar, extracting %s", tar_candidates[0])
                            try:
                                import tarfile as _tarfile
                                with _tarfile.open(tar_candidates[0], "r") as tf:
                                    tf.extractall(extract_output)
                                # 重新搜索可执行文件
                                exe_candidates = (
                                    _glob.glob(os.path.join(extract_output, "**", "*.AppImage"), recursive=True)
                                    + _glob.glob(os.path.join(extract_output, "**", "*.appimage"), recursive=True)
                                    + _glob.glob(os.path.join(extract_output, "**", "*"), recursive=True)
                                )
                                # 过滤掉目录和非可执行文件
                                import stat as _st
                                exe_candidates = [
                                    f for f in exe_candidates
                                    if os.path.isfile(f) and (f.endswith(".appimage") or f.endswith(".AppImage") or os.access(f, os.X_OK))
                                ]
                            except Exception as e:
                                decky.logger.warning("_auto_import: tar extract failed: %s", e)
                        if not exe_candidates:
                            task["import_status"] = "failed"
                            task["import_error"] = "AppImage not found in extract dir"
                            decky.logger.info("_auto_import: AppImage not found in %s", extract_output)
                            return
                    # 修复：glob 回退分支必须赋值 exe_path（曾因漏赋值
                    # UnboundLocalError 导致 chmod/bootstrap 全部跳过，
                    # AppImage 以 644 留在安装目录，Steam 无法 exec）
                    exe_path = exe_candidates[0]
                    decky.logger.info("_auto_import: emulator exe via glob fallback exe=%s", exe_path)
                else:
                    task["import_status"] = "failed"
                    task["import_error"] = f"exe not found (method={disc.get('method','?')})"
                    decky.logger.info("_auto_import: exe not found, candidates=%s", disc.get("candidates", []))
                    return
            else:
                exe_path = disc.get("exe_path", "")
                decky.logger.info("_auto_import: found exe=%s method=%s", exe_path, disc.get("method"))

            # 模拟器本体：复制到安装目录后重指 exe_path
            if is_emulator_tool:
                import shutil as _shutil
                plat_name = str(game_id).replace("_emulator", "")
                _st2 = self._load_settings_dict()
                emu_install_dir = os.path.join(
                    _st2.get("install_path", os.path.join(os.path.expanduser("~"), "FreedeckGames")),
                    "Emulators", plat_name,
                )
                os.makedirs(emu_install_dir, exist_ok=True)
                # 复制所有文件
                for item in os.listdir(extract_output):
                    src_path = os.path.join(extract_output, item)
                    dst_path = os.path.join(emu_install_dir, item)
                    try:
                        if os.path.isdir(src_path):
                            if not os.path.exists(dst_path):
                                _shutil.copytree(src_path, dst_path)
                        else:
                            _shutil.copy2(src_path, dst_path)
                    except Exception as e:
                        decky.logger.warning("_auto_import: copy failed %s: %s", item, e)
                # 更新 exe_path 指向安装目录；复制只拷解压目录顶层，
                # 若 AppImage 嵌套在子目录里则按真实落盘位置解析，避免指向不存在的路径
                exe_name = os.path.basename(exe_path)
                exe_path = os.path.join(emu_install_dir, exe_name)
                if not os.path.isfile(exe_path):
                    import glob as _glob2
                    _nested = _glob2.glob(os.path.join(emu_install_dir, "**", exe_name), recursive=True)
                    if _nested:
                        exe_path = _nested[0]
                        decky.logger.info("_auto_import: exe nested in subdir, resolved to %s", exe_path)
                # 确保全部可执行体 +x：云盘 7z 解压常丢失执行权限位，
                # Steam AddShortcut 直接 exec exe_path，644 会导致启动失败。
                # 覆盖 AppImage / .sh / 无扩展名文件（md 的原生 blastem 二进制等），
                # 其余数据文件（ROM/BIOS/配置）不动。
                _chmodded = 0
                for _root, _dirs, _files in os.walk(emu_install_dir):
                    for _f in _files:
                        _lp = _f.lower().lstrip(".")
                        _dot = _f.find(".")
                        if not (_lp.endswith("appimage") or _lp.endswith(".sh") or _dot <= 0):
                            continue
                        try:
                            _p = os.path.join(_root, _f)
                            os.chmod(_p, os.stat(_p).st_mode | 0o111)
                            _chmodded += 1
                        except Exception as e:
                            decky.logger.warning("_auto_import: chmod +x failed %s: %s", _p, e)
                decky.logger.info("_auto_import: chmod +x on %d file(s) in %s", _chmodded, emu_install_dir)

                # 运行模拟器配置（语言/手柄/BIOS/便携模式）
                try:
                    from emulator_adapters import bootstrap_emulator
                    boot_result = bootstrap_emulator(plat_name, emu_install_dir)
                    decky.logger.info("_auto_import: emulator bootstrap ok=%s messages=%s",
                                      boot_result.get("ok"), boot_result.get("messages"))
                except Exception as e:
                    decky.logger.warning("_auto_import: emulator bootstrap failed: %s", e)

                # 更新 game_title
                from emulator_registry import EMULATOR_PLATFORMS
                plat_info = EMULATOR_PLATFORMS.get(plat_name, {})
                if not game_title:
                    game_title = plat_info.get("display", plat_name) + " 模拟器"
                decky.logger.info("_auto_import: emulator copied to %s, exe=%s", emu_install_dir, exe_path)

            # Step 2: 先检查是否已存在对应 shortcut，避免重复导入
            userdata_dir, userdata_err = _resolve_steam_userdata_for_write()
            if not userdata_dir:
                decky.logger.error("_auto_import: ambiguous or missing Steam userdata (%s)", userdata_err)
                task["import_status"] = "failed"
                task["import_error"] = "检测到多个 Steam 账号或账号未就绪，已暂停写入快捷方式，请先确认目标账号"
                return
            if not self._import_account_matches(task, userdata_dir):
                task.update(import_status="failed", import_error="请切回安装时的 Steam 账号后继续")
                return
            shortcuts_path = os.path.join(userdata_dir, "config", "shortcuts.vdf")
            steam_id = os.path.basename(userdata_dir)
            decky.logger.info("_auto_import: userdata_dir=%s", userdata_dir)

            from installed_games import normalize_lsfg_launch_options, reconcile_shortcut_import

            _st_cfg = self._load_settings_dict() if hasattr(self, "_load_settings_dict") else {}
            _lsfg_enabled = bool(_st_cfg.get("lsfg_enabled", True))
            _home_cfg = os.environ.get("DECKY_USER_HOME", "") or os.path.expanduser("~")
            _has_lsfg = os.path.isfile(os.path.join(_home_cfg, "lsfg")) or os.path.isfile(os.path.join(_home_cfg, ".local", "lib", "liblsfg-vk.so"))

            # Step 2: 对照 import_intent 与现存 shortcut 统一核对归属 (B6/L04/L06)
            appid = None
            intent = dict(task.get("import_intent") or {}) if isinstance(task.get("import_intent"), dict) else {}
            pre_existing_ids: list[int] = list(intent.get("pre_existing_appids") or [])
            if not pre_existing_ids and os.path.isfile(shortcuts_path):
                try:
                    from vdf import binary_load
                    with open(shortcuts_path, "rb") as _sfh:
                        _sdata = binary_load(_sfh, raise_on_remaining=True)
                    for _sc in (_sdata.get("shortcuts") or {}).values():
                        if isinstance(_sc, dict) and _sc.get("appid"):
                            pre_existing_ids.append(int(_sc["appid"]) & 0xFFFFFFFF)
                except Exception:
                    pass

            if intent or task.get("steam_appid"):
                rec = reconcile_shortcut_import(
                    shortcuts_path,
                    exe_path=exe_path,
                    start_dir=os.path.dirname(exe_path),
                    launch_options=str(task.get("launch_options", "") or ""),
                    rom_path=str(task.get("rom_path", "") or ""),
                    game_id=str(game_id or ""),
                    desired_title=game_title,
                    pre_existing_appids=pre_existing_ids,
                    assigned_appid=int(task.get("steam_appid") or intent.get("assigned_appid") or 0),
                )
                if rec.get("status") == "ambiguous":
                    task["import_status"] = "awaiting_verification"
                    task["shortcut_candidates"] = rec.get("candidates") or []
                    task["import_error"] = "发现多个可能的 Steam 入口，请核对后选择，未做自动覆盖"
                    self._persist_downloads()
                    return
                if rec.get("status") == "matched" and int(rec.get("appid") or 0):
                    appid = int(rec["appid"])

            if not appid:
                try:
                    existing = _resolve_shortcut_duplicates(
                        shortcuts_path,
                        exe_path,
                        game_title,
                        launch_options=str(task.get("launch_options", "") or ""),
                        game_id=str(game_id or ""),
                        rom_path=str(task.get("rom_path", "") or ""),
                        managed_appid=int(task.get("steam_appid", 0) or 0),
                    )
                    if existing:
                        appid = int(existing.get("appid", 0) or 0)
                        removed = int(existing.get("duplicates_removed", 0) or 0)
                        decky.logger.info(
                            "_auto_import: reusing existing shortcut appid=%s removed_duplicates=%s",
                            appid,
                            removed,
                        )
                except Exception as e:
                    decky.logger.warning("_auto_import: existing shortcut lookup failed: %s", e)

            # 前端 AddShortcut 会创建快捷方式并回传 appid：写创建意图后即刻落盘
            if not appid:
                launch_opts_pc = str(task.get("launch_options", "") or "")
                if game_type == "pc":
                    launch_opts_pc = normalize_lsfg_launch_options(
                        launch_opts_pc,
                        lsfg_enabled=_lsfg_enabled,
                        has_lsfg=_has_lsfg,
                        platform="pc",
                    )
                task["steam_exe"] = exe_path
                task["game_title"] = game_title
                task["start_dir"] = os.path.dirname(exe_path)
                task["launch_options"] = launch_opts_pc
                task["import_intent"] = {
                    "account_dir": userdata_dir,
                    "account_id": steam_id,
                    "game_id": str(game_id or ""),
                    "game_title": game_title,
                    "steam_exe": exe_path,
                    "start_dir": os.path.dirname(exe_path),
                    "launch_options": launch_opts_pc,
                    "rom_path": str(task.get("rom_path", "") or ""),
                    "pre_existing_appids": pre_existing_ids,
                    "assigned_appid": 0,
                    "created_at": intent.get("created_at") or time.time(),
                }
                task["import_status"] = "need_shortcut"
                self._persist_downloads()
                decky.logger.info("_auto_import: PC need_shortcut exe=%s title=%s", exe_path, game_title)
                return

            # 已有快捷方式（appid 已存在）：直接走后续配置并保留意图里的 assigned_appid
            task["steam_appid"] = appid
            task["steam_exe"] = exe_path
            task["game_title"] = game_title
            task["start_dir"] = os.path.dirname(exe_path)
            task["steam_imported"] = True
            if intent or pre_existing_ids:
                intent["assigned_appid"] = appid
                task["import_intent"] = intent

            # PC 游戏挂 Proton Experimental 兼容层；模拟器游戏不挂（原生 Linux 模拟器）
            is_pc = (game_type == "pc")
            decky.logger.info("_auto_import: compat decision platform=%r is_pc=%s appid=%s",
                              platform, is_pc, appid)
            if is_pc:
                decky.logger.info("_auto_import: setting compat tool %s for appid=%s userdata=%s",
                                  DEFAULT_SHORTCUT_COMPAT_TOOL, appid, userdata_dir)
                compat_result = _set_shortcut_compat_tool(
                    userdata_dir,
                    appid,
                    DEFAULT_SHORTCUT_COMPAT_TOOL,
                )
                task["compat_tool"] = DEFAULT_SHORTCUT_COMPAT_TOOL
                task["compat_ok"] = bool(compat_result.get("ok"))
                if compat_result.get("ok"):
                    decky.logger.info(
                        "_auto_import: compat tool set ok appid=%s tool=%s changed=%s",
                        appid,
                        DEFAULT_SHORTCUT_COMPAT_TOOL,
                        bool(compat_result.get("changed")),
                    )
                else:
                    decky.logger.warning(
                        "_auto_import: compat tool set FAILED appid=%s msg=%s",
                        appid,
                        compat_result.get("message", "unknown error"),
                    )
            else:
                decky.logger.info("_auto_import: skip compat tool for platform=%s", platform)

            # LSFG：严格受 lsfg_enabled 开关与实装检测控制，不覆盖原参数 (L08)
            if is_pc:
                _lsfg_r = _inject_pc_lsfg_prefix(shortcuts_path, appid, lsfg_enabled=_lsfg_enabled)
                decky.logger.info("_auto_import: LSFG inject ok=%s msg=%s", _lsfg_r.get("injected"), _lsfg_r.get("message"))
            decky.logger.info("_auto_import: appid=%s title=%s", appid, game_title)

            # 模拟器工具：清理同配置重复条目 + 设 QT_QPA_PLATFORM=wayland 防闪退
            if is_emulator_tool:
                try:
                    _resolve_shortcut_duplicates(
                        shortcuts_path,
                        exe_path,
                        game_title,
                        launch_options=str(task.get("launch_options", "") or ""),
                        game_id=str(game_id or ""),
                        managed_appid=int(appid or 0),
                    )
                except Exception as e:
                    decky.logger.warning("_auto_import: dedup failed: %s", e)
                try:
                    from vdf import binary_load
                    with open(shortcuts_path, "rb") as f:
                        vdf_data = binary_load(f, raise_on_remaining=True)
                    shortcuts = vdf_data.get("shortcuts", {})
                    for _idx, _entry in shortcuts.items():
                        if isinstance(_entry, dict) and _shortcut_appid_matches(_entry, appid):
                            _entry["LaunchOptions"] = "QT_QPA_PLATFORM=wayland"
                            break
                    write_shortcuts(shortcuts_path, vdf_data)
                    decky.logger.info("_auto_import: VDF patched LaunchOptions for emulator appid=%s", appid)
                except Exception as e:
                    decky.logger.warning("_auto_import: VDF patch failed: %s", e)

            # 设置 import_status = "applying"，前端会用 SteamClient API 即时应用名称和封面
            task["import_status"] = "applying"

            # Step 4: 后台异步下载封面（不阻塞，完成后前端轮询 get_pending_artwork）
            game_info = {}
            for item in self._catalog_items:
                if str(item.get("game_id", "")) == game_id:
                    game_info = item
                    break
            self._start_background(self._fetch_and_apply_covers_async(
                appid, steam_id, game_info, extract_output, task_id
            ))

        except Exception as e:
            decky.logger.error("_auto_import: %s", e)
            task["import_status"] = "failed"
            task["import_error"] = str(e)

    def _get_platform_for_game(self, game_id: str) -> str:
        """从 game_id 推导平台（已归一化）。"""
        from install_pipeline import normalize_platform
        for item in self._catalog_items:
            if str(item.get("game_id", "")) == str(game_id):
                return normalize_platform(str(item.get("platform", "") or ""))
        return ""

    async def _delayed_extract(self, task_id: str, task: dict, generation=0):
        """等 1 秒确保 aria2 文件刷盘后再解压。"""
        await asyncio.sleep(1)
        if generation != task.get("extract_generation", 0) or task_id in self._extract_cancelled:
            return
        await self._auto_extract(task_id, task)

    async def _auto_extract(self, task_id: str, task: dict):
        try:
            await self._auto_extract_impl(task_id, task)
        except Exception as e:
            task["extract_status"] = "failed"
            task["extract_error"] = f"安装准备或解压失败：{e}"
            decky.logger.exception("_auto_extract failed: %s", task_id)

    async def _run_7zz_command(
        self,
        seven_zip: str,
        cmd_args: list[str],
        *,
        task_id: str = "",
        archive_path: str = "",
        free_bytes: Optional[int] = None,
        on_progress=None,
        stall_timeout_sec: float = 180.0,
    ) -> dict:
        """并行读取 7zz stdout/stderr 的有界环缓冲、监控无进展并分类真实错误 (D03/D04)。"""
        from install_pipeline import BoundedOutputTail, classify_extract_error

        self._ensure_task_runtime()
        proc = await asyncio.create_subprocess_exec(
            *cmd_args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        if task_id:
            self._extract_procs[task_id] = proc

        out_tail = BoundedOutputTail()
        err_tail = BoundedOutputTail()
        last_activity = [time.monotonic()]
        stalled = [False]

        async def _terminate_proc(target_proc) -> None:
            if getattr(target_proc, "returncode", None) is not None:
                return
            term = getattr(target_proc, "terminate", None)
            if callable(term):
                try:
                    term()
                except ProcessLookupError:
                    pass
                await asyncio.sleep(0.3)
            if getattr(target_proc, "returncode", None) is None:
                kill = getattr(target_proc, "kill", None)
                if callable(kill):
                    try:
                        kill()
                    except ProcessLookupError:
                        pass

        async def _read_stream(stream, tail: BoundedOutputTail, *, parse_pct: bool = False) -> None:
            if stream is None:
                return
            pct_buf = ""
            while True:
                try:
                    chunk = await stream.read(4096)
                except Exception:
                    break
                if not chunk:
                    break
                last_activity[0] = time.monotonic()
                text = chunk.decode("utf-8", errors="replace") if isinstance(chunk, (bytes, bytearray)) else str(chunk)
                tail.append(text)
                if parse_pct and on_progress is not None:
                    pct_buf = (pct_buf + text)[-4096:]
                    pcts = re.findall(r"(\d{1,3})\s*%", pct_buf)
                    if pcts:
                        try:
                            on_progress(float(pcts[-1]))
                        except Exception:
                            pass

        async def _watchdog() -> None:
            if not stall_timeout_sec or float(stall_timeout_sec) <= 0:
                return
            while getattr(proc, "returncode", None) is None:
                await asyncio.sleep(min(1.0, max(0.05, float(stall_timeout_sec) / 4.0)))
                if getattr(proc, "returncode", None) is not None:
                    break
                if task_id and task_id in self._extract_cancelled:
                    await _terminate_proc(proc)
                    break
                if (time.monotonic() - last_activity[0]) > float(stall_timeout_sec):
                    stalled[0] = True
                    await _terminate_proc(proc)
                    break

        readers = asyncio.gather(
            _read_stream(getattr(proc, "stdout", None), out_tail, parse_pct=True),
            _read_stream(getattr(proc, "stderr", None), err_tail, parse_pct=False),
            return_exceptions=True,
        )
        wd_task = asyncio.create_task(_watchdog())
        try:
            await proc.wait()
            try:
                await asyncio.wait_for(readers, timeout=5.0)
            except asyncio.TimeoutError:
                pass
        except asyncio.CancelledError:
            await _terminate_proc(proc)
            raise
        finally:
            if not wd_task.done():
                wd_task.cancel()
                try:
                    await wd_task
                except asyncio.CancelledError:
                    pass
            if task_id:
                self._extract_procs.pop(task_id, None)

        combined = "\n".join(part for part in (out_tail.text(), err_tail.text()) if part).strip()
        rc = int(getattr(proc, "returncode", -1) if getattr(proc, "returncode", None) is not None else -1)
        cancelled_flag = bool(task_id and task_id in self._extract_cancelled)
        if rc == 0 and not cancelled_flag and not stalled[0]:
            return {"ok": True, "returncode": 0, "output": combined, "classification": None}

        cls = classify_extract_error(
            combined,
            rc,
            archive_path,
            free_bytes=free_bytes,
            stalled=stalled[0],
            cancelled=cancelled_flag,
        )
        return {"ok": False, "returncode": rc, "output": combined, "classification": cls}

    def _collect_task_archive_files(self, task: dict) -> tuple[list[str], list[str], list[str], str, bool]:
        """收集任务磁盘文件与需解压主归档清单，返回 (disk_paths, all_archive_paths, main_archives, download_dir, is_unpacked_pc)。"""
        from install_pipeline import classify_game, needs_extraction, _split_archive_base as _pipeline_split_base
        from download_queue import target_disk_path

        file_names = task.get("file_names", []) or []
        game_id = str(task.get("game_id", ""))
        platform = str(task.get("platform", "") or "").strip().lower() or self._get_platform_for_game(game_id)
        download_dir = str(task.get("download_dir") or "").strip() or os.path.dirname(task.get("file_path") or "") or self._get_dl_dir()
        file_items = task.get("file_items") or []
        disk_paths: list[str] = []
        if file_items:
            for it in file_items:
                d_dir, b_name = target_disk_path(download_dir, it)
                disk_paths.append(os.path.join(d_dir, b_name))
        else:
            disk_paths = [os.path.join(download_dir, name) for name in file_names]

        is_unpacked_pc = (
            classify_game(game_id, platform, str(task.get("file_name", ""))) == "pc"
            and any(os.path.basename(p).lower().endswith(".exe") for p in disk_paths)
        )
        archive_files: list[str] = []
        if not is_unpacked_pc:
            for fpath in disk_paths:
                fname = os.path.basename(fpath)
                if os.path.isfile(fpath) and needs_extraction(fname, platform):
                    archive_files.append(fpath)
        all_archive_paths = list(archive_files)

        if len(archive_files) >= 2:
            archive_names = {os.path.basename(af): af for af in archive_files}
            main_archives: list[str] = []
            numbered_groups: dict[str, list[tuple[int, str, str]]] = {}
            for af in archive_files:
                fname = os.path.basename(af)
                base = _pipeline_split_base(fname)
                if not base:
                    main_archives.append(af)
                else:
                    main_candidates = [base + ".zip", base + ".7z", base + ".rar", base]
                    is_part = any(mc in archive_names and mc != fname for mc in main_candidates)
                    if is_part:
                        decky.logger.info("_auto_extract: skipping split part %s (main archive present)", fname)
                    else:
                        m_num = re.search(r'(?:\.part(\d+)\.(?:rar|7z|zip)|\.(\d{2,4})|\.[rz](\d{2,4}))$', fname, re.I)
                        part_no = int(next((g for g in m_num.groups() if g), "999999")) if m_num else 999999
                        numbered_groups.setdefault(base.lower(), []).append((part_no, fname.lower(), af))
            for _gbase, _parts in numbered_groups.items():
                _parts.sort(key=lambda item: (item[0], item[1]))
                main_archives.append(_parts[0][2])
            archive_files = main_archives
        return disk_paths, all_archive_paths, archive_files, download_dir, is_unpacked_pc

    async def _auto_extract_impl(self, task_id: str, task: dict):
        """下载完成后在任务专属暂存区校验与解压，通过后才原子提交到安装目录 (B4/B5)。"""
        from download_queue import sync_task_lifecycle, verify_completed_file_sizes
        from install_pipeline import compute_multi_archive_progress, _split_archive_base as _pipeline_split_base
        import shutil

        self._ensure_task_runtime()
        generation = task.get("extract_generation", 0)

        def obsolete():
            return (task_id in self._extract_cancelled or self._downloads.get(task_id) is not task
                    or task.get("extract_generation", 0) != generation)

        if obsolete():
            return
        file_names = task.get("file_names", []) or []
        if not file_names:
            task["extract_status"] = "failed"
            task["error_category"] = "missing_files"
            task["extract_error"] = "下载任务缺少文件列表"
            sync_task_lifecycle(task, bump_revision=True)
            return

        disk_paths, all_archive_paths, archive_files, download_dir, is_unpacked_pc = self._collect_task_archive_files(task)
        game_id = str(task.get("game_id", ""))
        platform = str(task.get("platform", "") or "").strip().lower() or self._get_platform_for_game(game_id)

        missing = [os.path.relpath(p, download_dir) for p in disk_paths if not os.path.isfile(p)]
        if missing:
            task["extract_status"] = "failed"
            task["error_category"] = "missing_volume" if any(_pipeline_split_base(m) for m in missing) else "missing_files"
            task["first_failed_file"] = missing[0]
            task["extract_error"] = "下载文件不存在：" + ", ".join(missing)
            sync_task_lifecycle(task, bump_revision=True)
            self._persist_downloads()
            return

        # D08: 解压前强校验实收文件字节长度
        if task.get("file_items"):
            size_check = verify_completed_file_sizes(task, download_dir)
            if not size_check.get("ok"):
                mm = (size_check.get("mismatches") or [{}])[0]
                task["extract_status"] = "failed"
                task["error_category"] = "size_mismatch"
                task["first_failed_file"] = str(mm.get("name", "") or "")
                task["extract_error"] = (
                    f"安装前校验未通过：{mm.get('name', '')} 实收 {mm.get('actual', 0)} 字节，"
                    f"与预期 {mm.get('expected', 0)} 字节不符"
                )
                sync_task_lifecycle(task, bump_revision=True)
                self._persist_downloads()
                return

        # D04: 分卷缺失前置检查（仅有 .z01/.part2.rar/.002 却缺少首卷或主归档）
        if len(archive_files) == 1:
            only_name = os.path.basename(archive_files[0])
            split_base = _pipeline_split_base(only_name)
            if split_base and (
                re.search(r"\.z\d{2,4}$", only_name, re.I)
                or re.search(r"\.part([2-9]\d*|\d{2,})\.(?:rar|7z|zip)$", only_name, re.I)
                or re.search(r"\.(?!001$)\d{3,4}$", only_name)
            ):
                task["extract_status"] = "failed"
                task["error_category"] = "missing_volume"
                task["first_failed_file"] = only_name
                task["extract_error"] = f"分卷缺失或缺少首卷，无法解压（{only_name}）"
                sync_task_lifecycle(task, bump_revision=True)
                self._persist_downloads()
                return

        # 非归档文件（ROM / 未打包 PC / 直接 AppImage）→ 跳过解压，标记完成并禁止后续当压缩包删除
        if not archive_files:
            decky.logger.info("_auto_extract: no archive, skipping extraction (platform=%s files=%s)",
                              platform, file_names)
            task["extract_status"] = "complete"
            task["extract_progress"] = 100
            task["has_extracted_archives"] = False
            task["extracted_archive_paths"] = []
            task["staging_bytes"] = 0
            first_file = disk_paths[0] if disk_paths else (os.path.join(download_dir, file_names[0]) if file_names else "")
            task["extract_output"] = download_dir
            if first_file and os.path.isfile(first_file):
                task["rom_path"] = first_file
            _should_import = bool(task.get("game_id") and not task.get("import_status"))
            if _should_import:
                task["import_status"] = "discovering"
            sync_task_lifecycle(task, bump_revision=True)
            self._persist_downloads()
            if _should_import:
                self._start_background(self._auto_import_after_extract(task_id, task))
            return

        # 找 7zz 二进制
        plugin_dir = os.path.dirname(os.path.abspath(__file__))
        seven_zip = os.path.join(plugin_dir, "defaults", "bin", "7zz")
        if not os.path.isfile(seven_zip):
            task["extract_status"] = "failed"
            task["error_category"] = "missing_7zz"
            task["extract_error"] = "缺少 7zz 解压程序，请重新安装插件"
            sync_task_lifecycle(task, bump_revision=True)
            return

        extract_root = str(task.get("install_root_override") or "").strip() or self._install_base()
        if mount_err := self._validate_target_dir_mount(extract_root, "install_path"):
            task["extract_status"] = "failed"
            task["error_category"] = "unmounted_storage"
            task["extract_error"] = mount_err
            sync_task_lifecycle(task, bump_revision=True)
            self._persist_downloads()
            return

        os.makedirs(extract_root, exist_ok=True)
        # D05: 固定任务暂存目录，重跑前清空该任务旧暂存残留，确保连续失败不倍增磁盘占用
        staging_dir = os.path.join(extract_root, ".staging", _safe_path_component(task_id, fallback="task"))
        if os.path.exists(staging_dir):
            shutil.rmtree(staging_dir, ignore_errors=True)
        os.makedirs(staging_dir, exist_ok=True)

        task["has_extracted_archives"] = True
        task["extracted_archive_paths"] = all_archive_paths
        task["extract_status"] = "running"
        task["extract_progress"] = 0.0
        task["staging_dir"] = staging_dir
        task["staging_bytes"] = 0
        task["extract_output"] = staging_dir
        task["extract_task_id"] = task_id
        task["error_category"] = ""
        task["first_failed_file"] = ""
        task["archive_total"] = len(archive_files)

        catalog_entry = self._lookup_catalog_entry(game_id)
        notes_text = str(catalog_entry.get("notes") or catalog_entry.get("note") or "").strip()
        raw_passwords = [
            *(task.get("archive_passwords") or []),
            *_extract_archive_password_candidates(notes_text, str(task.get("game_notes", "") or "")),
            str(task.get("archive_password", "") or "").strip(),
            "oldmanemu.net",
            "",
        ]
        passwords_to_try = list(dict.fromkeys(raw_passwords))

        archive_sizes = [os.path.getsize(af) if os.path.isfile(af) else 0 for af in archive_files]
        all_extracted = True
        last_cls = {"category": "extract_failed", "message": "解压失败", "first_failed_file": "", "retry_passwords": False}
        stall_timeout = float(task.get("_stall_timeout_sec") or 180.0)

        # 逐个解压所有归档到暂存目录（单调汇总进度，非密码故障不盲试多密码）
        for af_idx, af in enumerate(archive_files):
            if obsolete():
                all_extracted = False
                last_cls = {
                    "category": "cancelled",
                    "message": f"解压已安全取消（{os.path.basename(af)}）",
                    "first_failed_file": os.path.basename(af),
                    "retry_passwords": False,
                }
                break

            task["archive_index"] = af_idx + 1
            task["archive_name"] = os.path.basename(af)
            task["extract_file"] = os.path.basename(af)
            sync_task_lifecycle(task)
            decky.logger.info("_auto_extract: extracting %d/%d %s -> %s", af_idx + 1, len(archive_files), af, staging_dir)

            try:
                free_now = int(shutil.disk_usage(extract_root).free)
            except OSError:
                free_now = None

            extracted = False
            for pwd in passwords_to_try:
                if obsolete():
                    last_cls = {
                        "category": "cancelled",
                        "message": f"解压已安全取消（{os.path.basename(af)}）",
                        "first_failed_file": os.path.basename(af),
                        "retry_passwords": False,
                    }
                    break
                cmd_args = [seven_zip, "x", f"-p{pwd}", af, f"-o{staging_dir}", "-bsp1", "-y", "-aoa", "-sccUTF-8"]

                def _on_pct(cur_pct: float) -> None:
                    if obsolete():
                        return
                    prev = float(task.get("extract_progress") or 0.0)
                    task["extract_progress"] = compute_multi_archive_progress(archive_sizes, af_idx, cur_pct, prev)

                try:
                    run_res = await self._run_7zz_command(
                        seven_zip,
                        cmd_args,
                        task_id=task_id,
                        archive_path=af,
                        free_bytes=free_now,
                        on_progress=_on_pct,
                        stall_timeout_sec=stall_timeout,
                    )
                except FileNotFoundError:
                    last_cls = {"category": "missing_7zz", "message": "缺少 7zz 解压程序", "first_failed_file": "", "retry_passwords": False}
                    break
                except Exception as exc:
                    last_cls = {"category": "extract_failed", "message": f"解压异常：{exc}", "first_failed_file": os.path.basename(af), "retry_passwords": False}
                    break

                if run_res["ok"]:
                    extracted = True
                    _on_pct(100.0)
                    decky.logger.info("_auto_extract: done %s", af)
                    break

                last_cls = run_res["classification"] or last_cls
                if not last_cls.get("retry_passwords"):
                    decky.logger.warning("_auto_extract: non-password failure (%s) for %s, stopping password retries",
                                         last_cls.get("category"), af)
                    break
                decky.logger.warning("_auto_extract: password retry (%s) for %s", last_cls.get("category"), af)

            if not extracted:
                all_extracted = False
                decky.logger.error("_auto_extract: failed %s: %s", af, last_cls.get("message"))
                break

        if obsolete():
            return
        if not all_extracted:
            task["extract_status"] = "failed"
            task["error_category"] = str(last_cls.get("category", "extract_failed"))
            task["failed_archive"] = os.path.basename(af)
            task["first_failed_file"] = str(last_cls.get("first_failed_file", "") or "")
            task["extract_error"] = str(last_cls.get("message", "解压失败"))
            task["staging_bytes"] = self._compute_dir_bytes(staging_dir)
            sync_task_lifecycle(task, bump_revision=True)
            self._persist_downloads()
            return

        # 原子提交：保留同目录下既有历史游戏目录（不覆盖），将暂存目录提交到最终目录
        final_out_dir = os.path.join(extract_root, _build_extract_dir_name(task, archive_files[0]))
        if os.path.exists(final_out_dir):
            final_out_dir = tempfile.mkdtemp(prefix=os.path.basename(final_out_dir) + "-", dir=extract_root)
            try:
                os.rmdir(final_out_dir)
            except OSError:
                pass
        shutil.move(staging_dir, final_out_dir)

        task["extract_output"] = final_out_dir
        task["staging_dir"] = ""
        task["staging_bytes"] = 0
        task["error_category"] = ""
        task["first_failed_file"] = ""
        task["extract_progress"] = 100.0
        task["extract_status"] = "complete"
        decky.logger.info("_auto_extract: all %d archives committed to %s", len(archive_files), final_out_dir)

        # 触发 Steam 导入（PC 游戏和模拟器都走同一链路）
        _gid = task.get("game_id", "")
        _should_import = bool(_gid and not task.get("import_status"))
        if _should_import:
            task["import_status"] = "discovering"
        sync_task_lifecycle(task, bump_revision=True)
        self._persist_downloads()
        if _should_import:
            self._start_background(self._auto_import_after_extract(task_id, task))

    # ── SGDB 封面匹配 (6-layer fallback) ──

    async def _fetch_and_apply_covers_async(self, appid: int, steam_id: str, game: dict, extract_dir: str, task_id: str):
        """后台异步下载封面，不阻塞导入流程"""
        try:
            await self._fetch_and_apply_covers(appid, steam_id, game, extract_dir)
            decky.logger.info("_fetch_and_apply_covers_async: done for appid=%s", appid)
        except Exception as e:
            decky.logger.warning("_fetch_and_apply_covers_async: failed: %s", e)

    async def _fetch_and_apply_covers(self, appid: int, steam_id: str, game: dict, extract_dir: str):
        """6 层回退封面匹配 → 存入 _pending_artwork + 同步写 grid 目录备份"""
        title_en = str(game.get("title_en", "") or "").strip()
        title_zh = str(game.get("title_zh", "") or "").strip()
        title_full = str(game.get("title", "") or "").strip()
        dir_name = os.path.basename(extract_dir.rstrip("/"))
        cover_url = str(game.get("cover_url", "") or "").strip()

        userdata_dir = _find_steam_userdata_dir()
        grid_dir = os.path.join(userdata_dir, "config", "grid")
        os.makedirs(grid_dir, exist_ok=True)

        def save_asset(key: str, stem: str, data: bytes, image_format: str):
            normalized = _normalize_image_format(image_format) or "png"
            _write_grid_artwork(grid_dir, appid, stem, data, normalized)
            pending[key] = {
                "data": base64.b64encode(data).decode("ascii"),
                "format": normalized,
            }

        pending = {}

        # ── Layer 1-4: SGDB 多关键词搜索 ──
        search_terms = []
        seen = set()
        for t in [title_en, title_zh, title_full, dir_name]:
            t = t.strip()
            if t and t not in seen:
                search_terms.append(t)
                seen.add(t)

        sgdb_game_id = None
        for term in search_terms:
            decky.logger.info("_sgdb: searching term=%s", term[:60])
            sgdb_game_id = await self._sgdb_search(term)
            if sgdb_game_id:
                decky.logger.info("_sgdb: found game_id=%s via term=%s", sgdb_game_id, term[:60])
                break

        if sgdb_game_id:
            tasks_ = [
                self._sgdb_fetch_best("grids", sgdb_game_id),
                self._sgdb_fetch_best("heroes", sgdb_game_id),
                self._sgdb_fetch_best("logos", sgdb_game_id),
            ]
            results = await asyncio.gather(*tasks_, return_exceptions=True)

            asset_keys = [("grid", "p"), ("hero", "_hero"), ("logo", "_logo")]
            for (key, stem), result in zip(asset_keys, results):
                if isinstance(result, Exception) or not result:
                    continue
                try:
                    asset = await self._download_image(result, timeout=15)
                    if asset and asset.get("data"):
                        save_asset(key, stem, asset["data"], asset.get("format", "png"))
                        decky.logger.info("_sgdb: %s ready (SGDB)", key)
                except Exception as e:
                    decky.logger.warning("_sgdb: %s failed: %s", key, e)

            if pending:
                # A catalog cover can fill a missing grid after a partial SGDB match.
                if "grid" not in pending and cover_url:
                    try:
                        asset = await self._download_image(cover_url, timeout=15)
                        if asset and asset.get("data"):
                            save_asset("grid", "p", asset["data"], asset.get("format", "png"))
                            decky.logger.info("_sgdb: portrait filled from cover_url=%s", cover_url[:80])
                    except Exception as e:
                        decky.logger.warning("_sgdb: portrait fill failed: %s", e)
                if "wide" not in pending:
                    wide_src = pending.get("hero") or pending.get("grid")
                    if wide_src and wide_src.get("data"):
                        save_asset("wide", "", base64.b64decode(wide_src["data"]), wide_src.get("format", "png"))
                self._pending_artwork[appid] = pending
                decky.logger.info("_sgdb: SGDB success, %d assets pending", len(pending))
                return

        # ── Layer 2: Steam CDN ──
        decky.logger.info("_sgdb: Layer 2 Steam CDN search for %s", title_en)
        steam_match = await self._steam_search(title_en)
        if not steam_match and title_zh:
            steam_match = await self._steam_search(title_zh)
        steam_appid = int(steam_match.get("appid", 0) or 0) if isinstance(steam_match, dict) else 0
        if steam_appid:
            steam_assets = await self._steam_fetch(steam_appid, steam_match)
            if steam_assets:
                cdn_pending = {}
                for key, asset in steam_assets.items():
                    try:
                        stem = {"grid": "p", "wide": "", "hero": "_hero", "logo": "_logo"}[key]
                        save_asset(key, stem, asset["data"], asset.get("format", "png"))
                        cdn_pending[key] = pending[key]
                    except Exception as e:
                        decky.logger.warning("_sgdb: Steam CDN %s failed: %s", key, e)
                if cdn_pending:
                    # Steam CDN 部分命中时同样补全 portrait 与 wide
                    if "grid" not in cdn_pending and cover_url:
                        try:
                            asset = await self._download_image(cover_url, timeout=15)
                            if asset and asset.get("data"):
                                save_asset("grid", "p", asset["data"], asset.get("format", "png"))
                                cdn_pending["grid"] = pending["grid"]
                                decky.logger.info("_sgdb: portrait filled from cover_url for CDN")
                        except Exception as e:
                            decky.logger.warning("_sgdb: portrait fill failed: %s", e)
                    if "wide" not in cdn_pending:
                        wide_src = cdn_pending.get("hero") or cdn_pending.get("grid")
                        if wide_src and wide_src.get("data"):
                            save_asset("wide", "", base64.b64decode(wide_src["data"]), wide_src.get("format", "png"))
                            cdn_pending["wide"] = pending["wide"]
                    self._pending_artwork[appid] = cdn_pending
                    decky.logger.info("_sgdb: Steam CDN success, %d assets pending", len(cdn_pending))
                    return

        # ── Layer 3: 目录 cover_url 兜底 ──
        if cover_url:
            decky.logger.info("_sgdb: Layer 5 fallback cover_url=%s", cover_url[:80])
            try:
                asset = await self._download_image(cover_url, timeout=15)
                if asset and asset.get("data"):
                    save_asset("grid", "p", asset["data"], asset.get("format", "png"))
                    save_asset("wide", "", asset["data"], asset.get("format", "png"))
                    self._pending_artwork[appid] = pending
                    decky.logger.info("_sgdb: Layer 5 cover ready")
                    return
            except Exception as e:
                decky.logger.warning("_sgdb: Layer 5 failed: %s", e)

        decky.logger.info("_sgdb: no remote artwork resolved for %s", title_zh or title_en or title_full or dir_name)

    async def get_pending_artwork(self, payload=None, appid: int = 0):
        """前端调用：获取待应用的封面数据，读取后释放缓存避免阻塞入库提交 (L12)。"""
        self._ensure_task_runtime()
        appid = int(payload.get("appid", appid) if isinstance(payload, dict) else (appid or 0))
        data = self._pending_artwork.pop(appid, None)
        return {"status": "success", "data": data if data else None}

    async def import_applied(self, payload=None, task_id: str = "", error: str = ""):
        """前端调用：SetShortcutName + Launch 配置完成，核验并持久化入库；封面独立补齐 (L02/L07/L12)。"""
        from download_queue import sync_task_lifecycle

        self._ensure_task_runtime()
        task_id = str(payload.get("task_id", task_id) if isinstance(payload, dict) else str(task_id or ""))
        if not task_id or task_id not in self._downloads:
            return _err("任务不存在")
        task = self._downloads[task_id]
        data = payload if isinstance(payload, dict) else {}
        error = str(data.get("error", error) or "")

        # L02: 已确认入库的完成态绝不因迟到错误通知回滚成 failed
        if task.get("import_status") == "complete":
            return _ok({"ok": True, "steam_imported": True, "verified_playable": bool(task.get("verified_playable", True))})

        if error:
            if task.get("steam_appid"):
                task["steam_imported"] = True
            task["import_status"] = "failed"
            task["import_error"] = error
            sync_task_lifecycle(task, bump_revision=True)
            self._persist_downloads()
            return _ok({"ok": False})

        if not task.get("steam_appid") or task.get("import_status") not in ("applying", "awaiting_steam_sync", "config_failed"):
            return _err("Steam 快捷方式尚未导入成功")

        appid = int(task.get("steam_appid", 0) or 0)
        decky.logger.info("import_applied: task %s confirming import (appid=%s)", task_id, appid)

        from installed_games import add_installed_game, verify_shortcut_launch_config

        game_id = str(task.get("game_id", ""))
        title_zh = str(task.get("game_title", ""))
        title_en = ""
        for item in self._catalog_items:
            if str(item.get("game_id", "")) == game_id:
                title_en = str(item.get("title_en", "") or item.get("title", ""))
                break

        plat = str(task.get("platform") or self._get_platform_for_game(game_id)).strip().lower()
        gtype = str(task.get("game_type", "") or "")
        is_pc = (gtype == "pc") or (plat == "pc")

        current, _ = _resolve_steam_userdata_for_write()
        if not self._import_account_matches(task, current):
            task.update(import_status="config_failed", verified_playable=False, import_error="Steam 账号已切换或未就绪")
            sync_task_lifecycle(task, bump_revision=True)
            self._persist_downloads()
            return _err(task["import_error"])

        # L07: 区分兼容层配置失败 vs 已成功入库
        compat_frontend_ok = data.get("compat_applied")
        if is_pc and task.get("compat_ok") is False and compat_frontend_ok is not True:
            userdata_dir = _find_steam_userdata_dir()
            steam_root = os.path.dirname(os.path.dirname(userdata_dir)) if userdata_dir else ""
            cfg_exists = bool(steam_root and os.path.isfile(os.path.join(steam_root, "config", "config.vdf")))
            if cfg_exists:
                task["steam_imported"] = True
                task["verified_playable"] = False
                task["import_status"] = "config_failed"
                task["import_error"] = "Proton 兼容层写入失败，已保留快捷方式与安装包，请点击重试配置"
                sync_task_lifecycle(task, bump_revision=True)
                self._persist_downloads()
                return _ok({"ok": False, "steam_imported": True, "verified_playable": False, "config_failed": True})

        dl_bytes = int(task.get("file_size", 0) or 0)
        inst_dir = str(task.get("extract_output", "") or "").strip()
        rom_path = str(task.get("rom_path", "") or "").strip()
        if rom_path and os.path.isfile(rom_path):
            install_bytes = int(os.path.getsize(rom_path))
        elif inst_dir and os.path.isdir(inst_dir):
            install_bytes = int(self._compute_dir_bytes(inst_dir))
        else:
            install_bytes = dl_bytes

        # 回读核验 Steam 入口、参数、兼容层与记录 (L07)
        userdata_dir = current
        ver = verify_shortcut_launch_config(
            userdata_dir,
            appid,
            expected_exe=str(task.get("steam_exe", "") or ""),
            expected_start_dir=str(task.get("start_dir", "") or ""),
            expected_launch_options=str(task.get("launch_options", "") or ""),
            require_compat_tool=str(task.get("compat_tool", "") or "") if is_pc else "",

        )
        task["verification_issues"] = list(ver.get("issues") or [])
        task["verified_playable"] = bool(ver.get("verified_playable"))
        if not task["verified_playable"]:
            waiting = "shortcut_not_in_vdf" in task["verification_issues"]
            task.update(steam_imported=bool(ver.get("steam_imported")),
                        import_status="awaiting_steam_sync" if waiting else "config_failed",
                        import_error="等待 Steam 同步" if waiting else "启动配置回读不符，请重试配置")
            sync_task_lifecycle(task, bump_revision=True)
            self._persist_downloads()
            return _ok({"ok": False, "verified_playable": False, "issues": task["verification_issues"]})

        add_installed_game({
            "game_id": game_id,
            "title_zh": title_zh,
            "title_en": title_en,
            "steam_appid": int(appid or 0),
            "install_dir": inst_dir,
            "download_bytes": dl_bytes,
            "install_size_bytes": install_bytes,
            "size_bytes": install_bytes or dl_bytes,
            "cover_url": str(task.get("cover_url", "")),
            "platform": plat,
            "game_type": gtype,
            "steam_exe": str(task.get("steam_exe", "")),
            "start_dir": str(task.get("start_dir", "")),
            "launch_options": str(task.get("launch_options", "")),
            "compat_tool": str(task.get("compat_tool", "")),
            "rom_path": rom_path,
            "steam_imported": True,
        })

        from installed_games import find_by_game_id
        record = find_by_game_id(game_id)
        if not record or int(record.get("steam_appid") or 0) != appid:
            task.update(import_status="config_failed", verified_playable=False, import_error="安装记录回读失败")
            sync_task_lifecycle(task, bump_revision=True)
            self._persist_downloads()
            return _err(task["import_error"])
        task["steam_imported"] = True
        task["import_status"] = "complete"
        task["import_error"] = ""
        sync_task_lifecycle(task, bump_revision=True)
        self._persist_downloads()

        # Reinstall must preserve pending conflicts, uploads and last known content.
        try:
            self._start_background(self._post_install_cloud_restore(int(appid or 0)))
            decky.logger.info("import_applied: post-install cloud restore scheduled (appid=%s)", appid)
        except Exception as e:
            decky.logger.warning("import_applied: post-install restore schedule failed: %s", e)
        return _ok({"ok": True, "steam_imported": True, "verified_playable": task["verified_playable"]})

    async def download_reconcile_import(self, payload=None):
        """统一恢复/对账入库流程：依据创建意图与当前账户核对现存入口，不重复创建快捷方式 (B6)。"""
        from download_queue import sync_task_lifecycle
        from installed_games import reconcile_shortcut_import

        data = payload if isinstance(payload, dict) else {}
        task_id = str(data.get("task_id", "") or "").strip()
        chosen_appid = int(data.get("appid", 0) or 0)
        task = self._downloads.get(task_id)
        if not task:
            return _err("任务不存在")

        userdata_dir, userdata_err = _resolve_steam_userdata_for_write()
        if not userdata_dir:
            return _err(f"无法确认当前 Steam 账号（{userdata_err}），已暂停修改快捷方式")

        intent = dict(task.get("import_intent") or {}) if isinstance(task.get("import_intent"), dict) else {}
        if not self._import_account_matches(task, userdata_dir):
            return _err("检测到 Steam 账号已切换，请切回原安装账号后再继续入库")

        if chosen_appid > 0:
            task["steam_appid"] = chosen_appid
            if intent:
                intent["assigned_appid"] = chosen_appid
                task["import_intent"] = intent
            task.pop("shortcut_candidates", None)
            sync_task_lifecycle(task, bump_revision=True)
            self._persist_downloads()
            return await self.steam_finish_import({"task_id": task_id, "appid": chosen_appid})

        shortcuts_path = os.path.join(userdata_dir, "config", "shortcuts.vdf")
        exe_path = str(intent.get("steam_exe") or task.get("steam_exe") or "")
        if exe_path:
            rec = reconcile_shortcut_import(
                shortcuts_path,
                exe_path=exe_path,
                start_dir=str(intent.get("start_dir") or task.get("start_dir") or ""),
                launch_options=str(intent.get("launch_options") or task.get("launch_options") or ""),
                rom_path=str(intent.get("rom_path") or task.get("rom_path") or ""),
                game_id=str(task.get("game_id") or ""),
                desired_title=str(task.get("game_title") or ""),
                pre_existing_appids=intent.get("pre_existing_appids"),
                assigned_appid=int(task.get("steam_appid") or intent.get("assigned_appid") or 0),
            )
            if rec.get("status") == "ambiguous":
                task["import_status"] = "awaiting_verification"
                task["shortcut_candidates"] = rec.get("candidates") or []
                task["import_error"] = "发现多个候选 Steam 入口，请核对后选择"
                sync_task_lifecycle(task, bump_revision=True)
                self._persist_downloads()
                return _ok(self._task_response(task))
            if rec.get("status") == "matched" and int(rec.get("appid") or 0):
                matched_appid = int(rec["appid"])
                task["steam_appid"] = matched_appid
                if intent:
                    intent["assigned_appid"] = matched_appid
                    task["import_intent"] = intent
                task.pop("shortcut_candidates", None)
                self._persist_downloads()
                return await self.steam_finish_import({"task_id": task_id, "appid": matched_appid})

        if int(task.get("steam_appid") or 0) > 0:
            return await self.steam_finish_import({"task_id": task_id, "appid": int(task["steam_appid"])})

        # 没有快捷方式可复用 → 重新走统一导入检查，复用已解压目录（绝不重解压）
        task["import_status"] = "discovering"
        task["import_error"] = ""
        sync_task_lifecycle(task, bump_revision=True)
        self._persist_downloads()
        await self._auto_import_after_extract(task_id, task)
        return _ok(self._task_response(task))

    async def _post_install_cloud_restore(self, appid: int):
        # 安装/重新下载完成后仅在开启 cloud_save_auto_restore_on_install 时检查云端恢复（本地有旧进度时挂起确认）(S09)
        if not appid:
            return
        if not self._install_restore_enabled():
            decky.logger.info("post-install restore skipped appid=%s (cloud_save_auto_restore_on_install disabled)", appid)
            try:
                if hasattr(decky, "emit_event"):
                    decky.emit_event(
                        "cloud_save_auto",
                        phase="install",
                        appid=int(appid),
                        status="skipped_disabled",
                        message="已按设置跳过安装后自动云端恢复",
                    )
            except Exception:
                pass
            return
        try:
            await asyncio.sleep(2)  # 等 installed_games.json 落盘
            r = await self.cloud_save_sync_on_launch({
                "appid": int(appid),
                "source": "post_install",
                "allow_live_overwrite": True,
            })
            st = r.get("status") if isinstance(r, dict) else r
            data_obj = r.get("data") if isinstance(r, dict) and isinstance(r.get("data"), dict) else {}
            import json as _j
            decky.logger.info(
                "post-install restore appid=%s -> %s data=%s",
                appid, st,
                _j.dumps(data_obj, ensure_ascii=False)[:200],
            )
            try:
                if hasattr(decky, "emit_event"):
                    decky.emit_event(
                        "cloud_save_auto",
                        phase="install",
                        appid=int(appid),
                        game_id=data_obj.get("game_id", ""),
                        status=data_obj.get("status", st),
                        message=data_obj.get("message", ""),
                    )
            except Exception:
                pass
        except Exception as e:
            decky.logger.warning("post-install restore failed appid=%s: %s", appid, e)

    def _sgdb_api_key(self) -> str:
        env = os.environ.get("DECKHARBOR_SGDB_API_KEY", "").strip()
        if env:
            return env
        if SGDB_API_KEY:
            return SGDB_API_KEY
        try:
            return str(self._load_settings_dict().get("sgdb_api_key") or "").strip()
        except Exception:
            return ""

    async def _sgdb_key(self):
        if SGDB_API_KEY:
            return SGDB_API_KEY
        try:
            saved = await asyncio.to_thread(self._read_saved_settings, self._settings_path())
            return str((saved or {}).get("sgdb_api_key") or "").strip()
        except (OSError, ValueError, AttributeError):
            return ""

    async def _sgdb_search(self, term: str):
        """搜索 SGDB，返回第一个匹配的 game id（失败返回 None）"""
        import aiohttp
        key = await self._sgdb_key()
        if not key or key == getattr(self, "_sgdb_rejected_key", None):
            return None
        try:
            url = f"{SGDB_API_BASE}/search/autocomplete/{_url_encode_rfc3986(term)}"
            headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
            timeout = aiohttp.ClientTimeout(total=10, connect=5)
            connector = aiohttp.TCPConnector(ssl=_http_ssl_context())
            async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
                async with session.get(url, headers=headers) as resp:
                    if resp.status == 401:
                        if key != getattr(self, "_sgdb_rejected_key", None):
                            self._sgdb_rejected_key = key
                            decky.logger.warning("SGDB API key rejected (http 401)")
                        return None
                    if resp.status != 200:
                        body = await resp.text()
                        decky.logger.warning("_sgdb_search(%s): http %s body=%s", term[:40], resp.status, body[:160])
                        return None
                    data = await resp.json()
                    if data.get("success") and data.get("data"):
                        return data["data"][0].get("id")
        except Exception as e:
            decky.logger.warning("_sgdb_search(%s): %s", term[:40], e)
        return None

    async def _sgdb_fetch_best(self, asset_type: str, game_id):
        """拉取 SGDB 资产列表，返回第一张图片的 URL（失败返回 None）"""
        import aiohttp
        key = await self._sgdb_key()
        if not key or key == getattr(self, "_sgdb_rejected_key", None):
            return None
        try:
            url = f"{SGDB_API_BASE}/{asset_type}/game/{game_id}?page=0"
            if asset_type == "grids":
                url += "&dimensions=600x900"
            headers = {"Authorization": f"Bearer {key}", "Accept": "application/json"}
            timeout = aiohttp.ClientTimeout(total=10, connect=5)
            connector = aiohttp.TCPConnector(ssl=_http_ssl_context())
            async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
                async with session.get(url, headers=headers) as resp:
                    if resp.status == 401:
                        self._sgdb_rejected_key = key
                        decky.logger.warning("SGDB API key rejected (http 401)")
                        return None
                    if resp.status != 200:
                        body = await resp.text()
                        decky.logger.warning("_sgdb_fetch(%s/%s): http %s body=%s", asset_type, game_id, resp.status, body[:160])
                        return None
                    data = await resp.json()
                    if data.get("success") and data.get("data"):
                        return data["data"][0].get("url")
        except Exception as e:
            decky.logger.warning("_sgdb_fetch(%s/%s): %s", asset_type, game_id, e)
        return None

    async def _download_image(self, url: str, timeout: int = 15):
        """下载图片，返回 {data, content_type, format}。"""
        import aiohttp
        last_error = None
        for connector in _http_connectors():
            try:
                t = aiohttp.ClientTimeout(total=timeout, connect=5)
                async with aiohttp.ClientSession(timeout=t, connector=connector) as session:
                    async with session.get(url) as resp:
                        if resp.status == 200:
                            data = await resp.read()
                            if data:
                                content_type = str(resp.headers.get("Content-Type", "") or "")
                                return {
                                    "data": data,
                                    "content_type": content_type,
                                    "format": _guess_image_format(url=url, content_type=content_type, data=data),
                                }
                        return None
            except (aiohttp.ClientConnectorCertificateError, aiohttp.ClientConnectorSSLError) as e:
                last_error = e
                continue
            except Exception as e:
                last_error = e
                break
        decky.logger.warning("_download_image: %s", last_error)
        return None

    # ── Steam CDN 封面拉取（免费，无 API Key）────

    async def _steam_search(self, name: str):
        """搜索 Steam 商店，返回第一个匹配条目（失败返回 None）"""
        import aiohttp, urllib.parse
        last_error = None
        for connector in _http_connectors():
            try:
                url = f"https://steamcommunity.com/actions/SearchApps/{urllib.parse.quote(name)}"
                timeout = aiohttp.ClientTimeout(total=10, connect=5)
                async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
                    async with session.get(url) as resp:
                        if resp.status != 200:
                            return None
                        results = await resp.json()
                        if not isinstance(results, list) or not results:
                            return None
                        # 精确匹配（大小写不敏感）
                        name_lower = name.strip().lower()
                        for item in results:
                            if not isinstance(item, dict):
                                continue
                            item_name = str(item.get("name", "")).strip().lower()
                            if item_name == name_lower:
                                return item
                        # 模糊匹配：第一个结果的 name 包含搜索词
                        first = results[0]
                        if isinstance(first, dict):
                            fn = str(first.get("name", "")).strip().lower()
                            if name_lower in fn or fn in name_lower:
                                return first
                        return None
            except (aiohttp.ClientConnectorCertificateError, aiohttp.ClientConnectorSSLError) as e:
                last_error = e
                continue
            except Exception as e:
                last_error = e
                break
        decky.logger.warning("_steam_search(%s): %s", name[:40], last_error)
        return None

    async def _steam_fetch(self, steam_appid: int, steam_match: dict | None = None):
        """从 Steam 官方资源拉取 grid/hero/logo，返回 {key: {data, format}}。"""
        import aiohttp, urllib.parse
        cdn_base = f"https://cdn.cloudflare.steamstatic.com/steam/apps/{steam_appid}"
        targets = [
            ("grid", f"{cdn_base}/library_600x900.jpg"),
            ("wide", f"{cdn_base}/header.jpg"),
            ("hero", f"{cdn_base}/library_hero.jpg"),
            ("logo", f"{cdn_base}/logo.png"),
        ]
        timeout = aiohttp.ClientTimeout(total=10, connect=5)
        for connector in _http_connectors():
            assets = {}
            ssl_hit = False
            try:
                async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
                    for key, url in targets:
                        try:
                            async with session.get(url) as resp:
                                if resp.status == 200:
                                    data = await resp.read()
                                    if data and len(data) > 1024:  # 至少 1KB
                                        content_type = str(resp.headers.get("Content-Type", "") or "")
                                        assets[key] = {
                                            "data": data,
                                            "content_type": content_type,
                                            "format": _guess_image_format(url=url, content_type=content_type, data=data),
                                        }
                        except (aiohttp.ClientConnectorCertificateError, aiohttp.ClientConnectorSSLError):
                            ssl_hit = True
                        except Exception:
                            pass

                    missing = {"grid", "wide", "hero", "logo"} - set(assets.keys())
                    if missing:
                        try:
                            appdetails_url = "https://store.steampowered.com/api/appdetails?" + urllib.parse.urlencode({
                                "appids": str(int(steam_appid)),
                                "cc": "US",
                                "l": "english",
                            })
                            async with session.get(appdetails_url, headers={"Accept": "application/json", "User-Agent": "Mozilla/5.0"}) as resp:
                                if resp.status == 200:
                                    payload = await resp.json()
                                    entry = ((payload or {}).get(str(int(steam_appid))) or {}).get("data") or {}
                                    fallback_urls = {
                                        "grid": [
                                            entry.get("library_600x900"),
                                            entry.get("header_image"),
                                            entry.get("capsule_image"),
                                            (steam_match or {}).get("logo"),
                                            (steam_match or {}).get("icon"),
                                        ],
                                        "wide": [
                                            entry.get("header_image"),
                                            entry.get("capsule_image"),
                                            entry.get("library_hero"),
                                        ],
                                        "hero": [
                                            entry.get("library_hero"),
                                            entry.get("background_raw"),
                                            entry.get("background"),
                                            entry.get("header_image"),
                                        ],
                                        "logo": [
                                            entry.get("logo"),
                                            (steam_match or {}).get("logo"),
                                            entry.get("capsule_imagev5"),
                                            entry.get("capsule_image"),
                                            (steam_match or {}).get("icon"),
                                        ],
                                    }
                                    for key in list(missing):
                                        for fallback_url in fallback_urls.get(key, []):
                                            if not fallback_url:
                                                continue
                                            asset = await self._download_image(str(fallback_url), timeout=15)
                                            if asset and asset.get("data"):
                                                assets[key] = asset
                                                break
                        except (aiohttp.ClientConnectorCertificateError, aiohttp.ClientConnectorSSLError):
                            ssl_hit = True
                        except Exception as e:
                            decky.logger.warning("_steam_fetch(%s): appdetails fallback failed: %s", steam_appid, e)
            except (aiohttp.ClientConnectorCertificateError, aiohttp.ClientConnectorSSLError):
                ssl_hit = True
            except Exception as e:
                decky.logger.warning("_steam_fetch(%s): %s", steam_appid, e)
                return assets
            if assets or not ssl_hit:
                return assets
            # SSL 校验失败且一无所获 → 下一个连接器（宽松 TLS）重试
        return {}

    async def download_list(self, payload=None):
        return _ok({
            "tasks": [self._task_response(t) for t in self._downloads.values()],
            "engine_health": self._get_engine_health(),
            "server_ts": time.time(),
        })

    async def _control_download(self, task_id: str, action: str, *, request_id: str = ""):
        self._ensure_task_runtime()
        req_id = str(request_id or "").strip()
        if action == "cancel" and req_id:
            self._cancelled_requests.add(req_id)
            mapped = self._inflight_requests.get(req_id)
            if mapped and not task_id:
                task_id = mapped
        task = self._downloads.get(task_id)
        if not task:
            if action == "cancel" and req_id:
                return _ok({"cancelled": True, "request_cancelled": True})
            return _err("任务不存在")
        coord = self._get_download_coordinator()
        if task.get("extract_status") in ("queued", "running") or task.get("import_status") in ("discovering", "need_shortcut", "importing", "applying"):
            return _err("正在安装游戏，请等待安装结束")
        if action == "resume" and str(task.get("status", "")).lower() == "complete":
            ext_st = str(task.get("extract_status", "") or "").lower()
            imp_st = str(task.get("import_status", "") or "").lower()
            if ext_st == "failed":
                async with coord.lock_for(task_id):
                    task = self._downloads.get(task_id)
                    if not task:
                        return _err("任务不存在")
                    self._reset_extraction(task_id, task)
                    task["extract_status"] = "queued"
                    task["extract_progress"] = 0
                    task["extract_error"] = ""
                    task["error_category"] = ""
                    task["first_failed_file"] = ""
                    task["import_status"] = ""
                    task["import_error"] = ""
                    self._persist_downloads()
                    self._start_background(self._auto_extract(task_id, task))
                return _ok(self._task_response(task))
            if ext_st == "complete" and imp_st in ("failed", "awaiting_verification", "awaiting_steam_sync", "config_failed"):
                async with coord.lock_for(task_id):
                    task = self._downloads.get(task_id)
                    if not task:
                        return _err("任务不存在")
                    task["import_status"] = "discovering"
                    task["import_error"] = ""
                    self._persist_downloads()
                    self._start_background(self._auto_import_after_extract(task_id, task))
                return _ok(self._task_response(task))
        if action == "resume" and task.get("file_items") and self._engine and self._engine.ready:
            dl_dir = str(task.get("download_dir") or "").strip() or os.path.dirname(task.get("file_path") or "") or self._get_dl_dir()
            provider_id = None
            try:
                from cloud.models import CloudProviderId
                p_str = str(task.get("provider", "") or "").strip().lower()
                try:
                    provider_id = CloudProviderId(p_str) if p_str else None
                except ValueError:
                    provider_id = None
                await coord.resume_task(
                    task,
                    self._engine.rpc,
                    self._link_fetcher_for_task(task),
                    dl_dir,
                )
                self._record_engine_ok()
            except Exception as e:
                from cloud_download import format_cloud_error
                if self._is_engine_transport_error(e):
                    self._record_engine_failure(str(e))
                msg = format_cloud_error(e, provider_id)
                task["error"] = msg
                self._persist_downloads()
                return _err(msg)
            if task_id not in self._downloads or str(task.get("status", "")).lower() in ("cancelled", "canceled"):
                return _err("任务不存在")
            self._persist_downloads()
            return _ok(self._task_response(task))

        cancelled_done = False
        try:
            async with coord.lock_for(task_id):
                task = self._downloads.get(task_id)
                if not task:
                    return _err("任务不存在")
                if action != "cancel" and (task.get("extract_status") in ("queued", "running") or task.get("import_status") in ("discovering", "need_shortcut", "importing", "applying")):
                    return _err("正在安装游戏，请等待安装结束")
                if action == "resume" and task.get("file_items") and self._engine and self._engine.ready:
                    return _err("下载引擎正忙，请稍后重试")

                if action == "cancel":
                    task_req = str(task.get("request_id", "") or "").strip()
                    if task_req:
                        self._cancelled_requests.add(task_req)
                    if task_id in self._extract_procs:
                        self._extract_cancelled.add(task_id)
                        proc = self._extract_procs.get(task_id)
                        term = getattr(proc, "terminate", None)
                        if callable(term):
                            try:
                                term()
                            except ProcessLookupError:
                                pass

                from download_queue import _is_not_found_error
                gids = list(dict.fromkeys(task.get("gids") or ([task["gid"]] if task.get("gid") else [])))
                errors = []
                if gids:
                    if not self._engine or not self._engine.ready:
                        if action != "cancel":
                            return _err("下载引擎未就绪")
                    else:
                        for gid in gids:
                            try:
                                status = str((await self._engine.rpc.tell_status(gid)).get("status", "") or "").lower()
                                if status in ("complete", "error", "removed"):
                                    continue
                                if action == "pause" and status in ("active", "waiting"):
                                    await self._engine.rpc.pause(gid)
                                elif action == "resume" and status == "paused":
                                    await self._engine.rpc.resume(gid)
                                elif action == "cancel":
                                    await self._engine.rpc.remove(gid)
                            except Exception as e:
                                if action == "cancel" and _is_not_found_error(e):
                                    continue
                                errors.append(str(e))
                elif action == "cancel" and _rust_download and _core:
                    _core.nfc_download_cancel(task_id.encode())
                elif action != "cancel":
                    return _err("该任务不支持暂停或继续")
                if errors:
                    return _err("部分文件操作失败：" + "; ".join(errors))
                if action == "cancel":
                    task["status"] = "cancelled"
                    self._downloads.pop(task_id, None)
                    self._persist_downloads()
                    cancelled_done = True
                    return _ok({"cancelled": True})
                task["status"] = "paused" if action == "pause" else "downloading"
                task["error"] = ""
                task["speed"] = 0
                if action == "pause" and isinstance(task.get("file_items"), list):
                    for it in task["file_items"]:
                        if isinstance(it, dict) and str(it.get("status", "")).lower() == "active":
                            it["status"] = "paused"
                self._persist_downloads()
                return _ok(self._task_response(task))
        finally:
            if cancelled_done:
                coord.cleanup_task(task_id)

    async def download_cancel(self, payload=None, task_id: str = "", request_id: str = ""):
        if isinstance(payload, dict):
            task_id = str(payload.get("task_id", task_id) or "")
            request_id = str(payload.get("request_id", request_id) or "")
        return await self._control_download(str(task_id or ""), "cancel", request_id=request_id)

    async def download_pause(self, payload=None, task_id: str = ""):
        task_id = str(payload.get("task_id", task_id) if isinstance(payload, dict) else task_id or "")
        return await self._control_download(task_id, "pause")

    async def download_resume(self, payload=None, task_id: str = ""):
        task_id = str(payload.get("task_id", task_id) if isinstance(payload, dict) else task_id or "")
        return await self._control_download(task_id, "resume")

    async def download_retry(self, payload=None, task_id: str = ""):
        """纯下载失败就地重试：将失败分片重置为 paused（保留有效 .aria2 + .partmeta），再调用续传 (D13)。"""
        task_id = str(payload.get("task_id", task_id) if isinstance(payload, dict) else task_id or "")
        task = self._downloads.get(task_id)
        if not task:
            return _err("任务不存在")
        if str(task.get("status", "") or "").lower() == "failed":
            task["status"] = "paused"
            task["error"] = ""
            task["error_category"] = ""
            for it in (task.get("file_items") or ()):
                if isinstance(it, dict) and str(it.get("status", "") or "").lower() == "failed":
                    it["status"] = "paused"
                    it["refresh_attempts"] = 0
                    it["last_error"] = ""
        return await self._control_download(task_id, "resume")

    async def download_switch_source(self, payload=None):
        """更换失败任务的网盘来源：核验新来源文件身份与预期长度，匹配则保留有效分片，否则重下 (D02/D13)。"""
        from download_queue import build_file_items, sync_task_lifecycle, target_disk_path
        from cloud_download import configured_alist_url, detect_provider_id, format_cloud_error, resolve_cloud_download_plan

        data = payload if isinstance(payload, dict) else {}
        task_id = str(data.get("task_id", "") or "").strip()
        new_url = str(data.get("share_url", "") or "").strip()
        new_code = str(data.get("access_code", "") or "").strip()
        if not task_id or task_id not in self._downloads:
            return _err("任务不存在")
        if not new_url:
            return _err("请提供新的分享链接")
        task = self._downloads[task_id]
        provider_id = None
        try:
            alist_url = configured_alist_url(self._session_mgr)
            provider_id = detect_provider_id(new_url, alist_url=alist_url)
            plan = await resolve_cloud_download_plan(
                share_url=new_url,
                file_name=str(task.get("file_name") or task.get("game_title") or ""),
                game_id=str(task.get("game_id") or ""),
                game_title=str(task.get("game_title") or ""),
                platform=str(task.get("platform") or ""),
                openpath=str(task.get("openpath") or ""),
                access_code=new_code,
                session_mgr=self._session_mgr,
                tianyi_provider=self._tianyi,
                baidu_provider=self._get_baidu_provider(),
                providers=self._cloud_provider_map(),
            )
            dl_dir = str(task.get("download_dir") or "").strip() or self._get_dl_dir()
            new_items = build_file_items(
                plan.files,
                provider_id=plan.provider_id.value,
                share_id=plan.share_id,
                share_url=plan.share_url,
                access_code=plan.archive_password or new_code,
                download_dir=dl_dir,
                owner_task_id=task_id,
            )
            for it in new_items:
                it["status"] = "paused"
            task["share_url"] = plan.share_url
            task["provider"] = plan.provider_id.value
            task["archive_password"] = plan.archive_password or new_code
            self._reset_extraction(task_id, task)
            task["file_items"] = new_items
            task["file_names"] = [it["name"] for it in new_items]
            task["file_sizes"] = [it["size_bytes"] for it in new_items]
            task["file_size"] = sum(task["file_sizes"])
            task["status"] = "paused"
            task["extract_status"] = ""
            task["extract_error"] = ""
            task["error"] = ""
            task["error_category"] = ""
            if new_items:
                p_dir, p_name = target_disk_path(dl_dir, new_items[0])
                task["file_path"] = os.path.join(p_dir, p_name)
            sync_task_lifecycle(task, bump_revision=True)
            self._persist_downloads()
            if self._engine and self._engine.ready:
                return await self._control_download(task_id, "resume")
            return _ok(self._task_response(task))
        except Exception as e:
            return _err(format_cloud_error(e, provider_id))

    async def download_verify_archives(self, payload=None):
        """对已下载压缩包运行长度核验与 7zz t 完整性检测，输出精准坏包信息 (B5/D06)。"""
        from download_queue import sync_task_lifecycle, verify_completed_file_sizes
        import shutil

        data = payload if isinstance(payload, dict) else {}
        task_id = str(data.get("task_id", "") or "").strip()
        task = self._downloads.get(task_id)
        if not task:
            return _err("任务不存在")

        self._ensure_task_runtime()
        disk_paths, all_archive_paths, archive_files, download_dir, _ = self._collect_task_archive_files(task)
        missing = [os.path.relpath(p, download_dir) for p in disk_paths if not os.path.isfile(p)]
        if missing:
            task["verify_status"] = "failed"
            task["error_category"] = "missing_volume"
            task["first_failed_file"] = missing[0]
            msg = f"缺少文件：{', '.join(missing)}"
            task["extract_error"] = msg
            sync_task_lifecycle(task, bump_revision=True)
            self._persist_downloads()
            return _ok({"verified": False, "category": "missing_volume", "first_failed_file": missing[0], "message": msg})

        if task.get("file_items"):
            ver = verify_completed_file_sizes(task, download_dir)
            if not ver.get("ok"):
                mm = (ver.get("mismatches") or [{}])[0]
                task["verify_status"] = "failed"
                task["error_category"] = "size_mismatch"
                task["first_failed_file"] = str(mm.get("name", "") or "")
                msg = f"字节长度不符：{mm.get('name', '')} ({mm.get('actual', 0)}/{mm.get('expected', 0)})"
                task["extract_error"] = msg
                sync_task_lifecycle(task, bump_revision=True)
                self._persist_downloads()
                return _ok({"verified": False, "category": "size_mismatch", "first_failed_file": task["first_failed_file"], "message": msg})

        if not archive_files:
            task["verify_status"] = "complete"
            sync_task_lifecycle(task, bump_revision=True)
            self._persist_downloads()
            return _ok({"verified": True, "category": "ok", "first_failed_file": "", "message": "非压缩包文件，长度校验通过"})

        plugin_dir = os.path.dirname(os.path.abspath(__file__))
        seven_zip = os.path.join(plugin_dir, "defaults", "bin", "7zz")
        if not os.path.isfile(seven_zip):
            return _err("缺少 7zz 校验程序")

        task["verify_status"] = "running"
        sync_task_lifecycle(task, bump_revision=True)
        catalog_entry = self._lookup_catalog_entry(str(task.get("game_id", "")))
        notes_text = str(catalog_entry.get("notes") or catalog_entry.get("note") or "").strip()
        pwds = list(dict.fromkeys([
            *(task.get("archive_passwords") or []),
            *_extract_archive_password_candidates(notes_text, str(task.get("game_notes", "") or "")),
            str(task.get("archive_password", "") or "").strip(),
            "oldmanemu.net",
            "",
        ]))

        for af in archive_files:
            ok_one = False
            last_cls = {"category": "corrupt_data", "message": "校验失败", "first_failed_file": os.path.basename(af), "retry_passwords": False}
            for pwd in pwds:
                res = await self._run_7zz_command(
                    seven_zip,
                    [seven_zip, "t", f"-p{pwd}", af, "-y", "-sccUTF-8"],
                    task_id=task_id,
                    archive_path=af,
                    stall_timeout_sec=120.0,
                )
                if res["ok"]:
                    ok_one = True
                    break
                last_cls = res["classification"] or last_cls
                if not last_cls.get("retry_passwords"):
                    break
            if not ok_one:
                task["verify_status"] = "failed"
                task["error_category"] = str(last_cls.get("category", "corrupt_data"))
                task["failed_archive"] = os.path.basename(af)
                task["first_failed_file"] = str(last_cls.get("first_failed_file", "") or os.path.basename(af))
                task["extract_error"] = str(last_cls.get("message", "校验失败"))
                sync_task_lifecycle(task, bump_revision=True)
                self._persist_downloads()
                return _ok({
                    "verified": False,
                    "category": task["error_category"],
                    "first_failed_file": task["first_failed_file"],
                    "failed_archive": task["failed_archive"],
                    "message": task["extract_error"],
                })

        task["verify_status"] = "complete"
        task.pop("failed_archive", None)
        task["error_category"] = ""
        task["first_failed_file"] = ""
        sync_task_lifecycle(task, bump_revision=True)
        self._persist_downloads()
        return _ok({"verified": True, "category": "ok", "first_failed_file": "", "message": "全部压缩包完整性校验通过"})

    async def download_extract_cancel(self, payload=None):
        """安全中止正在运行的 7zz 解压子进程并保留已下载安装包 (B5/D07)。"""
        from download_queue import sync_task_lifecycle

        self._ensure_task_runtime()
        data = payload if isinstance(payload, dict) else {}
        task_id = str(data.get("task_id", "") or "").strip()
        task = self._downloads.get(task_id)
        if not task:
            return _err("任务不存在")
        self._extract_cancelled.add(task_id)
        task["extract_generation"] = int(task.get("extract_generation", 0)) + 1
        proc = self._extract_procs.get(task_id)
        if proc is not None:
            term = getattr(proc, "terminate", None)
            if callable(term):
                try:
                    term()
                except ProcessLookupError:
                    pass
            try:
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except Exception:
                kill = getattr(proc, "kill", None)
                if callable(kill):
                    try:
                        kill()
                    except ProcessLookupError:
                        pass
        task["extract_status"] = "failed"
        task["error_category"] = "cancelled"
        task["extract_error"] = "解压已安全中止，可清理暂存区或重新解压"
        staging_dir = str(task.get("staging_dir", "") or "")
        if staging_dir:
            task["staging_bytes"] = self._compute_dir_bytes(staging_dir)
        sync_task_lifecycle(task, bump_revision=True)
        self._persist_downloads()
        return _ok(self._task_response(task))

    async def download_cleanup_staging(self, payload=None):
        """清理失败解压遗留的任务暂存目录，绝不删除已验证分卷包 (B5/D05)。"""
        if blocked := self._build_safety_error("清理或替换安装文件"):
            return blocked
        from download_queue import sync_task_lifecycle
        import shutil

        data = payload if isinstance(payload, dict) else {}
        task_id = str(data.get("task_id", "") or "").strip()
        task = self._downloads.get(task_id)
        if not task:
            return _err("任务不存在")
        staging_dir = str(task.get("staging_dir", "") or "").strip()
        freed = 0
        if staging_dir and os.path.isdir(staging_dir):
            st_real = os.path.realpath(staging_dir)
            if os.path.basename(os.path.dirname(st_real)) == ".staging":
                freed = self._compute_dir_bytes(st_real)
                shutil.rmtree(st_real, ignore_errors=True)
        task["staging_bytes"] = 0
        if not staging_dir or not os.path.exists(staging_dir):
            task["staging_dir"] = ""
        sync_task_lifecycle(task, bump_revision=True)
        self._persist_downloads()
        return _ok({"freed_bytes": freed, "task": self._task_response(task)})

    async def download_cleanup_files(self, payload=None):
        """预览或安全清理未完成/失败任务的独占下载与暂存文件，绝不删共享文件或已入库文件 (D14)。"""
        from download_queue import collect_task_exclusive_cleanup_plan, _is_not_found_error
        from installed_games import load_installed_games
        import shutil

        data = payload if isinstance(payload, dict) else {}
        task_id = str(data.get("task_id", "") or "").strip()
        preview = bool(data.get("preview", False))
        remove_record = bool(data.get("remove_record", False))
        task = self._downloads.get(task_id)
        if not task:
            return _err("任务不存在")

        if task.get("extract_status") in ("queued", "running") or task.get("import_status") in ("discovering", "need_shortcut", "importing", "applying"):
            return _err("正在安装游戏，无法清理文件")

        if not preview:
            if blocked := self._build_safety_error("清理下载文件"):
                return blocked
            gids = list(dict.fromkeys(task.get("gids") or ([task["gid"]] if task.get("gid") else [])))
            if gids and self._engine and self._engine.ready:
                for gid in gids:
                    try:
                        await self._engine.rpc.remove(gid)
                    except Exception as exc:
                        if not _is_not_found_error(exc):
                            return _err(f"中止活动下载失败: {exc}")

        plan = collect_task_exclusive_cleanup_plan(
            task,
            self._get_dl_dir(),
            all_tasks=self._downloads,
            installed_games=load_installed_games(),
            shortcuts=_load_steam_shortcuts(),
        )
        if preview:
            return _ok({
                "preview": True,
                "files": plan["files"],
                "total_bytes": int(plan["total_bytes"]),
                "skipped_details": plan["skipped"],
            })

        freed = 0
        deleted_paths: list[str] = []
        failed_details: list[dict] = []
        for entry in plan["files"]:
            fp = str(entry.get("path", "") or "")
            if not fp:
                continue
            try:
                sz = int(os.lstat(fp).st_size)
                os.remove(fp)
                freed += sz
                deleted_paths.append(fp)
            except OSError as exc:
                failed_details.append({"path": fp, "reason": str(exc)})

        for rdir in plan["remove_dirs"]:
            if not os.path.isdir(rdir):
                continue
            try:
                if os.path.basename(os.path.dirname(rdir)) == ".staging":
                    if not failed_details:
                        shutil.rmtree(rdir, ignore_errors=True)
                elif not os.listdir(rdir):
                    os.rmdir(rdir)
            except OSError:
                pass

        if remove_record:
            task["status"] = "cancelled"
            self._downloads.pop(task_id, None)
            self._get_download_coordinator().cleanup_task(task_id)
        else:
            task["staging_bytes"] = 0
            if task.get("staging_dir") and not os.path.exists(str(task["staging_dir"])):
                task["staging_dir"] = ""
        self._persist_downloads()
        return _ok({
            "preview": False,
            "freed_bytes": freed,
            "deleted_paths": deleted_paths,
            "skipped_details": plan["skipped"],
            "failed_details": failed_details,
            "removed_record": remove_record,
        })

    def _reset_extraction(self, task_id, task):
        self._ensure_task_runtime()
        self._extract_cancelled.discard(task_id)
        task["extract_generation"] = int(task.get("extract_generation", 0)) + 1
        for key in ("extract_task_id", "first_failed_file", "failed_archive", "verify_status", "verify_error"):
            task.pop(key, None)
        task["extract_progress"] = 0

    async def download_replace_package(self, payload=None):
        """重下损坏或缺失的指定分卷/压缩包，同时保留其余已验证分片 (B5/D06)。"""
        if blocked := self._build_safety_error("清理或替换安装文件"):
            return blocked
        from download_queue import target_disk_path, sync_task_lifecycle

        data = payload if isinstance(payload, dict) else {}
        task_id = str(data.get("task_id", "") or "").strip()
        target_file = str(data.get("file_name") or data.get("target_file") or "").strip()
        task = self._downloads.get(task_id)
        if not task:
            return _err("任务不存在")
        dl_dir = str(task.get("download_dir") or "").strip() or os.path.dirname(task.get("file_path") or "") or self._get_dl_dir()
        items = task.get("file_items") or []
        from download_queue import authorize_archive_deletion
        from installed_games import load_installed_games
        if task.get("extract_status") in ("running", "queued", "complete") or task.get("status") == "downloading":
            return _err("请先暂停下载或等待安装结束")
        selected = [it for it in items if it.get("name") == target_file] if target_file else items
        if len(selected) != 1:
            return _err("无法确认损坏的分卷，请选择要重新下载的安装包")
        item = selected[0]
        if item.get("owner_task_id") and item["owner_task_id"] != task_id:
            return _err("安装包不属于当前任务")
        d_dir, b_name = target_disk_path(dl_dir, item)
        fp = os.path.join(d_dir, b_name)
        paths = [path for path in (fp, fp+".aria2", fp+".partmeta.json") if os.path.lexists(path)]
        other_tasks = [dict(t, status="paused") for t in self._downloads.values() if t is not task]
        auth = authorize_archive_deletion(dl_dir, task, [fp] if os.path.lexists(fp) else [],
            all_tasks=other_tasks, installed_games=load_installed_games(),
            shortcuts=_load_steam_shortcuts(), require_task_ownership=True)
        if auth["skipped"] or any(os.path.islink(p) or not os.path.isfile(p) or os.stat(p).st_nlink > 1 for p in paths):
            return _err("安装包被占用、共享或归属不明，已保留原文件")
        if not item.get("owner_task_id") and paths and not task.get("created_files"):
            # Never unlink an unowned legacy archive. Redownload into a new task directory.
            if len(items) != 1:
                return _err("无法确认旧分卷归属，请在新任务中下载")
            from download_queue import task_isolated_dir
            import tempfile
            folder = task_isolated_dir(dl_dir, task_id=task_id)
            os.makedirs(folder, exist_ok=True)
            dl_dir = tempfile.mkdtemp(prefix="replacement-", dir=folder)
            fp = os.path.join(*target_disk_path(dl_dir, item))
            paths = []
            task.update(download_dir=dl_dir, file_path=fp)
            item.update(owner_task_id=task_id, disk_path=fp)
        if not os.path.realpath(fp).startswith(os.path.realpath(dl_dir) + os.sep):
            return _err("安装包路径不属于本次任务")
        try:
            for path in paths:
                os.remove(path)
        except OSError as exc:
            return _err(f"无法重置分卷: {exc}")
        item.update(status="paused", gid="", completed_bytes=0, refresh_attempts=0, last_error="")
        self._reset_extraction(task_id, task)
        task["status"] = "paused"
        task["extract_status"] = ""
        task["extract_error"] = ""
        task["verify_status"] = ""
        task["error"] = ""
        task["error_category"] = ""
        sync_task_lifecycle(task, bump_revision=True)
        self._persist_downloads()
        if self._engine and self._engine.ready:
            return await self._control_download(task_id, "resume")
        return _ok(self._task_response(task))

    # ── 解压 callable ──────────────────────

    async def extract_detect(self, payload=None, archive_path: str = ""):
        """检测归档信息：格式、是否分卷、主卷路径、同目录所有分卷"""
        archive_path = str(payload.get("archive_path", archive_path) if isinstance(payload, dict) else str(archive_path or ""))
        if not archive_path:
            return _err("archive_path required")
        if not _core:
            return _err("Rust core not loaded")
        try:
            loop = asyncio.get_event_loop()
            result_c = await loop.run_in_executor(
                None,
                lambda: _core.nfc_extract_detect(ctypes.c_char_p(archive_path.encode()))
            )
            result = ctypes.cast(result_c, ctypes.c_char_p).value.decode() if result_c else "{}"
            _core.nfc_free(result_c)
            return _ok(json.loads(result))
        except Exception as e:
            return _err(str(e))

    async def extract_start(self, payload=None, archive_path: str = "",
                            output_dir: str = "", password: str = ""):
        """启动解压（自动处理分卷主卷定位）"""
        archive_path = str(payload.get("archive_path", archive_path) if isinstance(payload, dict) else str(archive_path or ""))
        output_dir = str(payload.get("output_dir", output_dir) if isinstance(payload, dict) else str(output_dir or ""))
        password = str(payload.get("password", password) if isinstance(payload, dict) else str(password or ""))
        if not archive_path:
            return _err("archive_path required")
        if not output_dir:
            output_dir = os.path.join(
                os.path.dirname(archive_path),
                "_extracted",
                _safe_path_component(_archive_display_name(archive_path), fallback="game"),
            )
        if not _core:
            plugin_dir = os.path.dirname(os.path.abspath(__file__))
            seven_zip = os.path.join(plugin_dir, "defaults", "bin", "7zz")
            if not os.path.isfile(seven_zip):
                return _err("缺少 7zz 解压程序（Rust core 未加载）")
            os.makedirs(output_dir, exist_ok=True)
            cmd_args = [seven_zip, "x", f"-p{password}", archive_path, f"-o{output_dir}", "-bsp1", "-y", "-aoa", "-sccUTF-8"]
            res = await self._run_7zz_command(seven_zip, cmd_args, archive_path=archive_path)
            if not res["ok"]:
                cls = res["classification"] or {}
                return _err(str(cls.get("message") or "解压失败"))
            return _ok({"status": "complete", "output_dir": output_dir})
        try:
            loop = asyncio.get_event_loop()
            result_c = await loop.run_in_executor(
                None,
                lambda: _core.nfc_extract_start(
                    ctypes.c_char_p(archive_path.encode()),
                    ctypes.c_char_p(output_dir.encode()),
                    ctypes.c_char_p(password.encode()),
                )
            )
            result = ctypes.cast(result_c, ctypes.c_char_p).value.decode() if result_c else "{}"
            _core.nfc_free(result_c)
            data = json.loads(result)
            if "error" in data:
                return _err(data["error"])
            return _ok(data)
        except Exception as e:
            return _err(str(e))

    async def extract_poll(self, payload=None, task_id: str = ""):
        """轮询解压进度"""
        task_id = str(payload.get("task_id", task_id) if isinstance(payload, dict) else str(task_id or ""))
        if not task_id:
            return _err("task_id required")
        if not _core:
            return _err("Rust core not loaded")
        try:
            loop = asyncio.get_event_loop()
            result_c = await loop.run_in_executor(
                None,
                lambda: _core.nfc_extract_poll(ctypes.c_char_p(task_id.encode()))
            )
            result = ctypes.cast(result_c, ctypes.c_char_p).value.decode() if result_c else "{}"
            _core.nfc_free(result_c)
            return _ok(json.loads(result))
        except Exception as e:
            return _err(str(e))

    async def extract_cancel(self, payload=None, task_id: str = ""):
        """取消解压"""
        task_id = str(payload.get("task_id", task_id) if isinstance(payload, dict) else str(task_id or ""))
        if not task_id:
            return _err("task_id required")
        if not _core:
            return _err("Rust core not loaded")
        try:
            loop = asyncio.get_event_loop()
            rc = await loop.run_in_executor(
                None,
                lambda: _core.nfc_extract_cancel(ctypes.c_char_p(task_id.encode()))
            )
            if rc == 0:
                return _ok({"cancelled": True})
            return _err("task not found")
        except Exception as e:
            return _err(str(e))

    async def extract_list(self, payload=None, archive_path: str = "", password: str = ""):
        """列出归档内文件"""
        archive_path = str(payload.get("archive_path", archive_path) if isinstance(payload, dict) else str(archive_path or ""))
        password = str(payload.get("password", password) if isinstance(payload, dict) else str(password or ""))
        if not archive_path:
            return _err("archive_path required")
        if not _core:
            return _err("Rust core not loaded")
        try:
            loop = asyncio.get_event_loop()
            result_c = await loop.run_in_executor(
                None,
                lambda: _core.nfc_extract_list(
                    ctypes.c_char_p(archive_path.encode()),
                    ctypes.c_char_p(password.encode()),
                )
            )
            result = ctypes.cast(result_c, ctypes.c_char_p).value.decode() if result_c else "[]"
            _core.nfc_free(result_c)
            return _ok({"entries": json.loads(result)})
        except Exception as e:
            return _err(str(e))

    async def tianyi_get_panel_state(self):
        if self._cached_login:
            login = dict(self._cached_login)
        else:
            login = await self._prime_login_cache_from_store()
        self._schedule_login_refresh()
        return _ok({"login": login, "tasks": [], "installed": []})

    async def _refresh_login_cache(self, generation: int | None = None):
        """后台刷新登录状态缓存"""
        try:
            if not self._ok:
                self._set_cached_login(self._empty_login_state())
                return
            cred = await asyncio.wait_for(
                self._session_mgr.ensure_valid(self._tianyi),
                timeout=5.0,
            )
            if generation is not None and generation != self._login_refresh_generation:
                return
            self._set_cached_login({"logged_in": True, "account_name": cred.account_name, "message": "ok"})
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            decky.logger.warning("login refresh timed out, keeping cached state")
            if generation is not None and generation != self._login_refresh_generation:
                return
            # 保持当前缓存状态不变，不清空
        except Exception:
            if generation is not None and generation != self._login_refresh_generation:
                return
            self._set_cached_login(self._empty_login_state("已过期"))
        finally:
            if generation is None or generation == self._login_refresh_generation:
                self._login_refresh_task = None

    # ── 游戏目录 ────────────

    async def list_catalog(self, payload=None, page: int = 1, page_size: int = 30, query: str = "", platform: str = "", genre: str = "", source: str = ""):
        if not self._catalog_loaded:
            try:
                await self._ensure_catalog_ready()
            except Exception:
                pass
        if not self._catalog_loaded:
            return _err("目录未加载")
        try:
            if isinstance(payload, dict):
                page = int(payload.get("page", page) or 1)
                page_size = int(payload.get("page_size", payload.get("pageSize", page_size)) or 30)
                query = str(payload.get("query", payload.get("q", query)) or "")
                platform = str(payload.get("platform", platform) or "")
            elif isinstance(page, dict):
                legacy_payload = page
                page = int(legacy_payload.get("page", 1) or 1)
                page_size = int(legacy_payload.get("page_size", legacy_payload.get("pageSize", page_size)) or 30)
                query = str(legacy_payload.get("query", legacy_payload.get("q", query)) or "")
                platform = str(legacy_payload.get("platform", platform) or "")

            filters = payload if isinstance(payload, dict) else (locals().get("legacy_payload") or {})
            genre = str(filters.get("genre", genre) or "").strip()
            source = str(filters.get("source", source) or "").strip()
            genres = sorted({str(it.get("genre")) for it in self._catalog_items if it.get("genre")})
            sources = sorted({str(it.get("server")) for it in self._catalog_items if it.get("server")})
            # 所有筛选在分组和分页之前完成，避免漏掉后续页面的匹配项。
            items = self._catalog_items
            if genre and genre != "all":
                items = [it for it in items if str(it.get("genre") or "") == genre]
            if source and source != "all":
                items = [it for it in items if str(it.get("server") or "") == source]
            platform = normalize_platform(platform)
            if platform and platform != "all":
                items = [it for it in items if normalize_platform(it.get("platform")) == platform]

            # 搜索筛选
            query = query.strip().lower()
            if query:
                items = [it for it in items if (
                    query in (it.get("title_zh") or "").lower()
                    or query in (it.get("title") or "").lower()
                    or query in (it.get("title_en") or "").lower()
                )]

            total = len(items)
            page = max(1, page)
            page_size = min(100, max(1, page_size))

            # 分组多盘/多版本游戏（按快照版本缓存分组结果，避免翻页/重入重复计算）
            catalog_rev = getattr(getattr(self, "_catalog_refresh_cache", None), "revision", 0)
            cache_store = getattr(self, "_list_catalog_grouped", None)
            if cache_store is None:
                cache_store = {}
                self._list_catalog_grouped = cache_store
            cache_key = (id(self._catalog_items), len(self._catalog_items), catalog_rev, platform or "all", genre or "all", source or "all", query)
            grouped = cache_store.get(cache_key)
            if grouped is None:
                try:
                    import asyncio
                    loop = asyncio.get_event_loop()
                    grouped = await loop.run_in_executor(None, _group_catalog_items, items)
                except Exception:
                    grouped = items
                if len(cache_store) >= 16:
                    cache_store.clear()
                cache_store[cache_key] = grouped
            total = len(grouped)

            start = (page - 1) * page_size
            end = start + page_size

            return _ok({
                "items": self._enrich_cover(grouped[start:end]),
                "genres": genres,
                "sources": sources,
                "page": page,
                "page_size": page_size,
                "total": total,
                "has_more": end < total,
            })
        except Exception as e:
            decky.logger.error("list_catalog failed: %s", e)
            return _err(str(e))

    # ── 已安装游戏 ──────

    async def library_dashboard(self):
        from library_state import decorate_library_cover

        result = await super().library_dashboard()
        if not isinstance(result, dict) or result.get("status") != "success":
            return result
        data = result.get("data") or {}
        games = data.get("games") or []
        home = os.environ.get("DECKY_USER_HOME", os.path.expanduser("~"))
        data["games"] = [decorate_library_cover(game, self._proxy_cover_url, home=home) for game in games]
        result["data"] = data
        return result

    async def list_installed_games(self):
        """返回已安装游戏列表（首次调用时从 shortcuts.vdf 迁移）。"""
        from installed_games import handle_list_installed_games
        result = await handle_list_installed_games(self, _load_steam_shortcuts)
        return _ok(result["data"]) if result.get("status") == "success" else _err(result.get("message", ""))

    async def uninstall_game(self, payload=None, game_id: str = ""):
        """卸载游戏：删除安装目录 + 清理 JSON。"""
        if blocked := self._build_safety_error("卸载游戏"):
            return blocked
        game_id = str(payload.get("game_id", game_id) if isinstance(payload, dict) else str(game_id or ""))
        if await self._library_game_running(game_id):
            return _err("游戏运行中，请先退出再卸载")
        from installed_games import handle_uninstall_game, plan_game_removal
        protected = [self._install_base(), self._get_dl_dir(), os.path.join(self._install_base(), "Emulators")]
        plan = plan_game_removal(game_id, mode="uninstall_files", protected_dirs=protected)
        if plan.get("found") and not plan.get("ok"):
            reason = str(plan.get("blocked_reason", "") or "")
            if reason == "unmanaged_local_files":
                return _err("本地关联游戏请使用移除记录，原文件不会删除")
            if reason == "protected_directory":
                return _err("该记录指向共享目录，不能整体删除，请手动管理游戏文件")
            if reason == "shared_install_dir":
                return _err("该目录与其他游戏共用，不能整体删除")
            return _err("安装目录无效，不能自动卸载")
        result = await handle_uninstall_game(game_id, protected_dirs=protected)
        return _ok(result["data"]) if result.get("status") == "success" else _err(result.get("message", ""))

    def _media_mount_signature(self) -> tuple[str, ...]:
        """快速获取可移动存储根目录与挂载点状态签名（无递归扫描）(L10)。"""
        sig: list[str] = []
        for prefix in ("/run/media", "/media"):
            try:
                if os.path.isdir(prefix):
                    for name in sorted(os.listdir(prefix)):
                        sub = os.path.join(prefix, name)
                        sig.append(f"{sub}:{int(os.path.ismount(sub))}")
            except OSError:
                pass
        return tuple(sig)

    async def installed_shortcut_appids(self):
        """已安装游戏的 Steam shortcut AppID 集合。

        仅包含真实可用（available != False）且拥有 Steam shortcut 的记录；
        外置存储断开或主文件缺失时自动排除，避免 Steam 库标签误显示为可启动 (L10)。
        """
        from installed_games import handle_list_installed_games, installed_games_stamp
        try:
            async with self._installed_appids_lock:
                stamp = installed_games_stamp()
                mount_sig = self._media_mount_signature()
                cache_key = (stamp, mount_sig)
                cached = self._installed_appids_cache
                if cached and cached[0] == cache_key and cached[1] > time.monotonic():
                    return _ok({"appids": list(cached[2])})

                result = await handle_list_installed_games(self, _load_steam_shortcuts)
                games = result.get("data", {}).get("games", []) if result.get("status") == "success" else []
                ids = sorted({
                    int(game.get("steam_appid", 0) or 0)
                    for game in games
                    if game.get("available") is not False
                } - {0})
                if stamp is not None and stamp == installed_games_stamp() and result.get("status") == "success":
                    self._installed_appids_cache = (cache_key, time.monotonic() + 15, tuple(ids))
                return _ok({"appids": ids})
        except Exception as e:
            decky.logger.error("installed_shortcut_appids failed: %s", e)
            return _err(str(e))

    async def log_frontend_diag(self, payload=None, message: str = ""):
        """前端诊断上报：把库 tab 注入等 CEF 侧关键事件写入 plugin.log。

        cef console 在 Steam 库内嵌页面上下文不可靠（日志经常丢失或
        归因到 library.js），走 decky logger 才能稳定留痕。
        """
        try:
            message = str(payload.get("message", message) if isinstance(payload, dict) else message or "")
            if message:
                decky.logger.info("frontend_diag %s", message)
            return _ok({"ok": True})
        except Exception as e:
            return _err(str(e))

    # ── 稍后再玩 ──────

    async def play_later_list(self):
        """返回稍后再玩收藏列表（本地 JSON）。"""
        from play_later import load_play_later_items, play_later_item_to_view
        try:
            items = [play_later_item_to_view(record) for record in load_play_later_items()]
            return _ok({"total": len(items), "items": items})
        except Exception as e:
            decky.logger.error("play_later_list failed: %s", e)
            return _err(str(e))

    async def play_later_add(self, payload=None):
        """添加条目到稍后再玩（幂等，同一条目返回 added=False）。"""
        item = payload.get("item") if isinstance(payload, dict) else None
        from play_later import upsert_play_later_item
        try:
            added, view = upsert_play_later_item(item if isinstance(item, dict) else {})
        except ValueError as e:
            return _err(str(e))
        except Exception as e:
            decky.logger.error("play_later_add failed: %s", e)
            return _err(str(e))
        return _ok({
            "added": added,
            "message": "已加入稍后再玩" if added else "已在稍后再玩列表中",
            "item": view,
        })

    async def play_later_remove(self, payload=None, item_id: str = ""):
        """从稍后再玩移除条目。"""
        item_id = str(payload.get("item_id", item_id) if isinstance(payload, dict) else str(item_id or "")).strip()
        if not item_id:
            return _err("缺少稍后再玩条目 ID")
        from play_later import remove_play_later_item, play_later_item_to_view
        try:
            removed = remove_play_later_item(item_id)
        except Exception as e:
            decky.logger.error("play_later_remove failed: %s", e)
            return _err(str(e))
        if removed is None:
            return _ok({"removed": False, "message": "稍后再玩条目不存在", "item_id": item_id})
        return _ok({
            "removed": True,
            "message": "已从稍后再玩移除",
            "item_id": item_id,
            "title": str(removed.get("title", "") or ""),
            "item": play_later_item_to_view(removed),
        })

    # ── 工具箱 ──────

    async def _toolbox_thread(self, operation, *args):
        try:
            return _ok(await asyncio.to_thread(operation, *args))
        except Exception as exc:
            return {"status": "error", "message": _sanitize_for_socket(str(exc))}

    async def toolbox_storage_overview(self, payload=None):
        from storage_advisor import overview

        data_req = payload if isinstance(payload, dict) else {}
        force = bool(data_req.get("force", False))
        home = os.environ.get("DECKY_USER_HOME", os.path.expanduser("~"))
        settings = self._load_settings_dict()
        dl_path = settings.get("download_path")
        state = _state_dir()
        cache_key = (str(home), str(state), str(dl_path or ""), self._media_mount_signature())
        now = time.monotonic()
        cached = getattr(self, "_storage_overview_cache", None)
        if cached and cached[0] == cache_key:
            expires_at, last_scan_at, cached_data = cached[1], cached[2], cached[3]
            if not force and now < expires_at:
                return _ok({**cached_data, "cached": True})
            if force and (now - last_scan_at) < 2.0:
                return _ok({**cached_data, "cached": True, "throttled": True})

        def report():
            data = overview(home, state, dl_path)
            quarantine_items = []
            q_root = os.path.join(state, "quarantine")
            if os.path.isdir(q_root):
                for entry in os.listdir(q_root):
                    meta_path = os.path.join(q_root, entry, "meta.json")
                    if not os.path.isfile(meta_path):
                        continue
                    try:
                        with open(meta_path, "r", encoding="utf-8") as fh:
                            meta = json.load(fh)
                        quarantine_items.append({
                            "quarantine_id": str(meta.get("quarantine_id") or entry),
                            "appid": str(meta.get("name") or ""),
                            "original_path": str(meta.get("original_path") or ""),
                            "size_bytes": int(meta.get("size_bytes") or 0),
                            "created_at": str(meta.get("created_at") or ""),
                        })
                    except Exception:
                        continue
                quarantine_items.sort(key=lambda item: item.get("created_at", ""), reverse=True)
            if isinstance(data, dict) and "quarantine_items" not in data:
                data["quarantine_items"] = quarantine_items
            elif isinstance(data, dict) and quarantine_items and not data.get("quarantine_items"):
                data["quarantine_items"] = quarantine_items
            return data

        res = await self._toolbox_thread(report)
        if res.get("status") == "success" and isinstance(res.get("data"), dict):
            scan_now = time.monotonic()
            self._storage_overview_cache = (cache_key, scan_now + 15.0, scan_now, dict(res["data"]))
            return _ok({**res["data"], "cached": False})
        return res

    async def toolbox_storage_clean(self, payload=None):
        if blocked := self._build_safety_error("存储清理"):
            return blocked
        from storage_advisor import clean

        def cleanup():
            home = os.environ.get("DECKY_USER_HOME", os.path.expanduser("~"))
            return clean(home, _state_dir(), payload or {})

        self._storage_overview_cache = None
        return await self._toolbox_thread(cleanup)

    async def toolbox_storage_quarantine_restore(self, payload=None):
        if blocked := self._build_safety_error("暂存区还原"):
            return blocked
        from storage_advisor import restore_quarantined

        qid = str((payload or {}).get("quarantine_id", "") if isinstance(payload, dict) else "").strip()
        self._storage_overview_cache = None

        def restore_op():
            res = restore_quarantined(_state_dir(), qid)
            restored_path = str(res.get("restored_path", "") or "")
            file_count = 0
            if restored_path and os.path.isdir(restored_path):
                for _root, _dirs, files in os.walk(restored_path):
                    file_count += len(files)
            return {"restored": bool(res.get("ok")), "path": restored_path, "files": file_count}

        return await self._toolbox_thread(restore_op)

    async def toolbox_discover_emulators(self):
        from emu_discovery import discover

        def inventory():
            home = os.environ.get("DECKY_USER_HOME", os.path.expanduser("~"))
            return discover(self._emulator_manager(), home)

        return await self._toolbox_thread(inventory)

    async def toolbox_apply_discovered_emulator(self, payload=None):
        from emu_discovery import apply

        def configure():
            home = os.environ.get("DECKY_USER_HOME", os.path.expanduser("~"))
            return apply(self._emulator_manager(), home, payload)

        try:
            platform = str((payload or {}).get("platform", ""))
            async with self._emulator_lock(platform):
                await self._check_emulator_idle(platform)
                return await self._toolbox_thread(configure)
        except Exception as exc:
            return {"status": "error", "message": _sanitize_for_socket(str(exc))}

    async def toolbox_scan_roms(self, payload=None):
        from emu_discovery import scan_roms

        def scan():
            home = os.environ.get("DECKY_USER_HOME", os.path.expanduser("~"))
            return scan_roms(self._emulator_manager(), home, payload or {})

        return await self._toolbox_thread(scan)

    async def _toolbox_snapshots(self, operation, payload):
        from save_snapshots import (
            create_snapshot,
            delete_snapshot,
            discover_games,
            export_snapshot,
            list_snapshots,
            pin_snapshot,
            preview_snapshot_restore,
            rebind_snapshot_game,
            restore_snapshot,
        )
        from installed_games import load_installed_games

        try:
            payload = payload or {}
            game_id = payload.get("game_id")
            if operation == "rebind":
                source_gid = str(payload.get("source_game_id") or "").strip()
                target_gid = str(payload.get("target_game_id") or "").strip()
                if not source_gid or not target_gid:
                    raise ValueError("source_game_id and target_game_id are required")
                if blocked := self._build_safety_error("存档快照重绑"):
                    return blocked
                if await self._library_game_running(target_gid):
                    raise ValueError("目标游戏运行中，请先退出后再重绑快照")
                target_row = next((g for g in load_installed_games() if str(g.get("game_id") or "") == target_gid), None)
                if not target_row:
                    raise ValueError("目标游戏记录不存在")
                return await self._toolbox_thread(
                    lambda: rebind_snapshot_game(
                        _state_dir(),
                        source_gid,
                        target_row,
                        snapshot_id=payload.get("snapshot_id"),
                        confirm=bool(payload.get("confirm", False)),
                    )
                )

            if (game_id is not None or operation != "list") and (not isinstance(game_id, str) or not game_id):
                raise ValueError("game_id is required")
            if operation in ("create", "restore", "delete", "pin"):
                if blocked := self._build_safety_error("存档快照"):
                    return blocked
            if operation in ("create", "restore") and await self._library_game_running(game_id):
                raise ValueError("游戏运行中，请先退出后再操作存档")
            state = _state_dir()
            if operation == "delete":
                return await self._toolbox_thread(delete_snapshot, state, game_id, payload.get("snapshot_id"))
            if operation == "pin":
                return await self._toolbox_thread(pin_snapshot, state, game_id, payload.get("snapshot_id"), bool(payload.get("pinned", True)))
            if operation == "export":
                return await self._toolbox_thread(export_snapshot, state, game_id, payload.get("snapshot_id"), payload.get("dest_dir"))
            base = await asyncio.to_thread(self._install_base)
            scope = str(payload.get("scope") or "game")
            games = await discover_games(base, game_id, restoring=(operation in ("restore", "preview")), scope=scope)
            if operation == "list":
                return await self._toolbox_thread(list_snapshots, state, games)
            if operation == "preview":
                return await self._toolbox_thread(preview_snapshot_restore, state, games[game_id], payload.get("snapshot_id"))
            if operation == "create":
                return await self._toolbox_thread(
                    lambda: create_snapshot(
                        state,
                        games[game_id],
                        payload.get("label", ""),
                        pinned=bool(payload.get("pinned", False)),
                    )
                )
            return await self._toolbox_thread(
                lambda: restore_snapshot(
                    state,
                    games[game_id],
                    payload.get("snapshot_id"),
                    expected_token=str(payload.get("expected_token") or ""),
                    allow_platform_scope=bool(payload.get("allow_platform_scope", False)),
                )
            )
        except Exception as exc:
            return {"status": "error", "message": _sanitize_for_socket(str(exc))}

    async def toolbox_save_snapshot_list(self, payload=None):
        return await self._toolbox_snapshots("list", payload)

    async def toolbox_save_snapshot_preview(self, payload=None):
        return await self._toolbox_snapshots("preview", payload)

    async def toolbox_save_snapshot_create(self, payload=None):
        return await self._toolbox_snapshots("create", payload)

    async def toolbox_save_snapshot_restore(self, payload=None):
        return await self._toolbox_snapshots("restore", payload)

    async def toolbox_save_snapshot_delete(self, payload=None):
        return await self._toolbox_snapshots("delete", payload)

    async def toolbox_save_snapshot_pin(self, payload=None):
        return await self._toolbox_snapshots("pin", payload)

    async def toolbox_save_snapshot_export(self, payload=None):
        return await self._toolbox_snapshots("export", payload)

    async def toolbox_save_snapshot_rebind(self, payload=None):
        return await self._toolbox_snapshots("rebind", payload)

    async def toolbox_check_update(self):
        from self_updater import check_update

        return await self._toolbox_thread(check_update, _plugin_dir)

    async def toolbox_apply_update(self, payload=None):
        from self_updater import apply_update

        return await self._toolbox_thread(lambda: apply_update(_plugin_dir, payload or {}, state_dir=_state_dir()))

    async def toolbox_backups_list(self):
        from self_updater import list_update_backups

        def collect():
            emu_backups = self._emulator_manager().list_backups()
            upd_backups = list_update_backups(_plugin_dir)
            return {"backups": [*emu_backups, *upd_backups]}

        return await self._toolbox_thread(collect)

    async def toolbox_backup_delete(self, payload=None):
        if blocked := self._build_safety_error("清理备份"):
            return blocked
        from self_updater import delete_update_backup

        data = payload if isinstance(payload, dict) else {}
        kind = str(data.get("kind") or "").strip()
        bid = str(data.get("backup_id") or "").strip()
        plat = str(data.get("platform") or "").strip()

        def run():
            if kind == "plugin_update":
                return delete_update_backup(_plugin_dir, bid)
            return self._emulator_manager().delete_backup(kind, bid, platform=plat)

        return await self._toolbox_thread(run)

    def _build_safety_error(self, operation: str = "") -> dict | None:
        from build_info import inspect_runtime_build

        client = getattr(self, "_client_build_info", None) or {}
        info = inspect_runtime_build(
            _plugin_dir,
            frontend_version=str(client.get("frontend_version", "") or ""),
            frontend_build_id=str(client.get("frontend_build_id", "") or ""),
        )
        if info.get("mixed_build"):
            reasons = "; ".join(info.get("mismatch_reasons") or ["version mismatch"])
            prefix = f"{operation}: " if operation else ""
            return _err(f"{prefix}检测到插件前后端或文件版本混装（{reasons}），已暂停高风险操作，请重新安装完整发布包")
        return None

    async def get_build_info(self, payload=None):
        from build_info import inspect_runtime_build

        if isinstance(payload, dict):
            self._client_build_info = {
                "frontend_version": str(payload.get("frontend_version", "") or ""),
                "frontend_build_id": str(payload.get("frontend_build_id", "") or ""),
            }
        client = getattr(self, "_client_build_info", None) or {}
        fe_ver = str(client.get("frontend_version", "") or "")
        fe_bid = str(client.get("frontend_build_id", "") or "")
        return await self._toolbox_thread(
            lambda: inspect_runtime_build(
                _plugin_dir,
                frontend_version=fe_ver,
                frontend_build_id=fe_bid,
            )
        )

    async def toolbox_repair_covers(self, payload=None):
        """补全已安装游戏的封面，并把 Steam 网格图写回本机 grid 目录。"""
        from pathlib import Path

        from cover_resolver import CoverResolver
        from tianyi_http import _validate_cover_url

        try:
            force = bool((payload or {}).get("force")) if isinstance(payload, dict) else False
            home = os.environ.get("DECKY_USER_HOME", os.path.expanduser("~"))
            resolver = CoverResolver(Path(_state_dir()), sgdb_key_getter=self._sgdb_api_key, home=Path(home))

            async def fetch_cover(url: str):
                routes = self._http_routes
                if routes is None:
                    raise RuntimeError("封面服务未就绪")
                return await routes._fetch_cover(_validate_cover_url(url))

            return _ok(await resolver.repair_installed_covers(fetch_cover, home=home, force=force))
        except Exception as exc:
            return _err(str(exc))

    # ── 模拟器管理 ──────

    async def emulator_list(self):
        """列出所有可用模拟器及安装状态。"""
        decky.logger.info("Decky callable: emulator_list")
        from emulator_registry import EMULATOR_PLATFORMS, fetch_emulator_sources, init_cache
        try:
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(None, init_cache)
        except Exception:
            pass
        sources = {}
        try:
            sources = await asyncio.to_thread(fetch_emulator_sources)
        except Exception as e:
            decky.logger.warning("emulator_list: csv fetch failed %s", e)
        result = []
        for plat_id, info in EMULATOR_PLATFORMS.items():
            have_appimage = bool(self._find_emulator_appimage(info))
            installed = have_appimage
            src = {}
            for key in (plat_id, info["adapter"], info["game_id"]):
                s = sources.get(key)
                if s: src = s; break
            result.append({
                "platform": plat_id,
                "display": info["display"],
                "adapter": info["adapter"],
                "icon": info["icon"],
                "installed": installed and have_appimage,
                "has_download": bool(src.get("share_url")),
            })
        return _ok({"emulators": result})

    async def emulator_download(self, payload=None, platform: str = ""):
        """下载模拟器安装包（复用现有 download_start 流程）。"""
        try:
            if isinstance(payload, dict):
                platform = str(payload.get("platform", platform) or "")
            async with self._emulator_lock(platform):
                return await self._emulator_download_locked(platform)
        except Exception as e:
            return _err(f"下载启动失败: {e}")

    async def _emulator_download_locked(self, platform):
        try:
            from emulator_registry import get_emulator_source, EMULATOR_PLATFORMS
            plat = EMULATOR_PLATFORMS.get(platform)
            if not plat:
                return _err(f"未知平台: {platform}")
            if self._emulator_manager().executable(platform):
                return _err("该平台已安装，请先在模拟器中心移除或解除关联")
            for task in self._downloads.values():
                if task.get("game_id") == plat["game_id"] and task.get("status") not in ("failed", "cancelled") and task.get("extract_status") != "failed" and task.get("import_status") not in ("complete", "failed"):
                    return _ok(self._task_response(task))
            src = await asyncio.to_thread(get_emulator_source, platform)
            if not src or not src.get("share_url"):
                return _err(f"{plat['display']} 暂无可用下载源（请稍后重试或检查网络）")
            # 复用 download_start 的逻辑
            return await self.download_start(
                payload=None,
                share_url=src["share_url"],
                file_name=src.get("file_name") or f"{plat['adapter']}.7z",
                game_id=plat["game_id"],
                game_title=plat["display"] + " 模拟器",
                access_code=src.get("pwd", ""),
                file_size=src.get("file_size", 0),
            )
        except Exception as e:
            decky.logger.error("emulator_download: exception platform=%s err=%s", platform, e)
            return _err(f"下载启动失败: {e}")

    async def emulator_launch_appimage(self, payload=None, platform: str = ""):
        """获取已安装模拟器 AppImage 路径供前端启动。"""
        if isinstance(payload, dict):
            platform = str(payload.get("platform", platform) or "")
        decky.logger.info("Decky callable: emulator_launch_appimage platform=%s", platform)
        from emulator_registry import EMULATOR_PLATFORMS
        plat = EMULATOR_PLATFORMS.get(platform)
        if not plat:
            return _err(f"未知平台: {platform}")
        appimage = self._find_emulator_appimage(plat)
        if not appimage:
            return _err(f"未找到 {plat['display']} AppImage")
        # 启动前兜底修复执行权限（云盘安装的 AppImage 可能无 x 位，Steam 直接 exec 会失败）
        from emulator_deploy import chmod_exec_recursive
        chmod_exec_recursive(self._emulator_install_dir(plat))
        return _ok({
            "appimage": appimage,
            "install_dir": self._emulator_install_dir(plat),
            "platform": platform,
            "display": plat["display"],
        })

    async def uninstall_emulator(self, payload=None, platform: str = "", emulator_id: str = ""):
        return await self.emulator_remove(payload or {"platform": platform or emulator_id})

    @staticmethod
    def _import_account_matches(task, directory):
        intent = task.get("import_intent") or {}
        original = intent.get("account_dir")
        return bool(directory and (not intent.get("account_id") or str(intent["account_id"]) == os.path.basename(directory))
                    and (not original or os.path.realpath(original) == os.path.realpath(directory)))

    async def steam_check_import_account(self, payload=None):
        task = self._downloads.get(str((payload or {}).get("task_id", "")))
        current, _ = _resolve_steam_userdata_for_write()
        if not task or not self._import_account_matches(task, current):
            return _err("请切回安装时的 Steam 账号后继续")
        return _ok({"account_id": os.path.basename(current)})

    async def steam_finish_import(self, payload=None, task_id: str = "", appid: int = 0):
        """前端 AddShortcut 完成后回传 appid：立即落盘编号，配置兼容层/VDF 并异步补齐封面 (B6/B7)。"""
        from download_queue import sync_task_lifecycle
        from installed_games import normalize_lsfg_launch_options

        steam_sync_pending = False
        if isinstance(payload, dict):
            task_id = str(payload.get("task_id", task_id) or "")
            appid = int(payload.get("appid", appid) or 0)
            steam_sync_pending = bool(payload.get("steam_sync_pending", False))
        decky.logger.info("Decky callable: steam_finish_import task_id=%s appid=%s pending=%s", task_id, appid, steam_sync_pending)
        if not task_id or not appid:
            return _err("参数不足：需要 task_id 和 appid")
        task = self._downloads.get(task_id)
        if not task:
            return _err(f"任务不存在: {task_id}")
        current, _ = _resolve_steam_userdata_for_write()
        if not self._import_account_matches(task, current):
            return _err("Steam 账号已切换或尚未就绪，已暂停入库")
        task["steam_appid"] = appid
        task["steam_imported"] = True
        intent = dict(task.get("import_intent") or {}) if isinstance(task.get("import_intent"), dict) else {}
        if intent:
            intent["assigned_appid"] = appid
            task["import_intent"] = intent
        task["import_status"] = "awaiting_steam_sync" if steam_sync_pending else "applying"
        sync_task_lifecycle(task, bump_revision=True)
        self._persist_downloads()
        decky.logger.info("steam_finish_import: appid=%s saved immediately", appid)

        userdata_dir, userdata_err = _resolve_steam_userdata_for_write()
        if not self._import_account_matches(task, userdata_dir):
            decky.logger.error("steam_finish_import: ambiguous or missing Steam userdata (%s)", userdata_err)
            task["import_status"] = "failed"
            task["import_error"] = "检测到多个 Steam 账号或账号未就绪，已暂停修改快捷方式"
            sync_task_lifecycle(task, bump_revision=True)
            self._persist_downloads()
            return _err(task["import_error"])
        steam_id = os.path.basename(userdata_dir)
        shortcuts_path = os.path.join(userdata_dir, "config", "shortcuts.vdf")
        game_id = str(task.get("game_id", ""))
        game_title = str(task.get("game_title", ""))
        exe_path = str(task.get("steam_exe", ""))
        platform = ""

        for item in self._catalog_items:
            if str(item.get("game_id", "")) == game_id:
                platform = str(item.get("platform", "") or "").lower()
                break

        _st = self._load_settings_dict() if hasattr(self, "_load_settings_dict") else {}
        lsfg_on = bool(_st.get("lsfg_enabled", True))
        _home_cfg = os.environ.get("DECKY_USER_HOME", "") or os.path.expanduser("~")
        _has_lsfg = os.path.isfile(os.path.join(_home_cfg, "lsfg")) or os.path.isfile(os.path.join(_home_cfg, ".local", "lib", "liblsfg-vk.so"))

        # 修复：用 classify_game 判定 PC（catalog platform 可能为空，回退 pc 正确）
        try:
            from install_pipeline import classify_game as _cls
            _game_type = _cls(game_id, platform, str(task.get("file_name", "")))
        except Exception:
            _game_type = "pc" if platform == "pc" else "emulator_rom"
        is_pc = (_game_type == "pc")
        if is_pc:
            compat_result = _set_shortcut_compat_tool(userdata_dir, appid, DEFAULT_SHORTCUT_COMPAT_TOOL)
            task["compat_tool"] = DEFAULT_SHORTCUT_COMPAT_TOOL
            task["compat_ok"] = bool(compat_result.get("ok"))
            decky.logger.info("steam_finish_import: compat tool set ok=%s", compat_result.get("ok"))
            try:
                _lsfg_r = _inject_pc_lsfg_prefix(shortcuts_path, appid, lsfg_enabled=lsfg_on)
                if _lsfg_r.get("injected"):
                    decky.logger.info("steam_finish_import: LSFG prefix set for PC appid=%s", appid)
                else:
                    decky.logger.info("steam_finish_import: LSFG inject skipped: %s", _lsfg_r.get("message"))
            except Exception as e:
                decky.logger.warning("steam_finish_import: PC LSFG patch failed: %s", e)

        # 模拟器工具：设置 LaunchOptions
        is_emulator_tool = str(game_id).endswith("_emulator")
        if is_emulator_tool:
            try:
                _resolve_shortcut_duplicates(
                    shortcuts_path,
                    exe_path,
                    game_title,
                    launch_options=str(task.get("launch_options", "") or ""),
                    game_id=str(game_id or ""),
                    managed_appid=int(appid or 0),
                )
            except Exception:
                pass
            try:
                from vdf import binary_load
                with open(shortcuts_path, "rb") as f:
                    vdf_data = binary_load(f, raise_on_remaining=True)
                for _idx, _entry in vdf_data.get("shortcuts", {}).items():
                    if isinstance(_entry, dict) and _shortcut_appid_matches(_entry, appid):
                        _entry["LaunchOptions"] = "QT_QPA_PLATFORM=wayland"
                        break
                write_shortcuts(shortcuts_path, vdf_data)
            except Exception as e:
                decky.logger.warning("steam_finish_import: VDF patch failed: %s", e)

        # ROM 游戏：VDF 中修改 AppName 和 LaunchOptions（统一用 normalize_lsfg_launch_options，关闭时不改动原参数）
        launch_opts = str(task.get("launch_options", ""))
        rom_path = str(task.get("rom_path", ""))
        crt_wrapper_exe = ""
        try:
            if launch_opts and not is_pc and not is_emulator_tool:
                launch_opts = normalize_lsfg_launch_options(
                    launch_opts,
                    lsfg_enabled=lsfg_on,
                    has_lsfg=_has_lsfg,
                    platform=platform,
                )
                task["launch_options"] = launch_opts
            if exe_path and bool(_st.get("emulator_crt_enabled", True)):
                import crt_filter as _crt
                if _crt.platform_supported(platform):
                    _sr = _crt.install_shader(os.path.dirname(os.path.abspath(__file__)))
                    if _sr.get("ok"):
                        _w = _crt.write_wrapper(
                            os.path.dirname(exe_path), exe_path,
                            _crt.flag_path(_state_dir()))
                        if _w:
                            crt_wrapper_exe = _w
                            decky.logger.info("steam_finish_import: CRT wrapper=%s", _w)
                    else:
                        decky.logger.warning("steam_finish_import: CRT shader failed: %s", _sr.get("message"))
        except Exception as e:
            decky.logger.warning("steam_finish_import: LSFG/CRT setup failed: %s", e)
        if launch_opts or rom_path or crt_wrapper_exe:
            try:
                from vdf import binary_load
                with open(shortcuts_path, "rb") as f:
                    vdf_data = binary_load(f, raise_on_remaining=True)
                for _idx, _entry in vdf_data.get("shortcuts", {}).items():
                    if isinstance(_entry, dict) and _shortcut_appid_matches(_entry, appid):
                        if game_title:
                            _entry["AppName"] = game_title
                        if launch_opts:
                            _entry["LaunchOptions"] = launch_opts
                        if crt_wrapper_exe:
                            _entry["exe"] = crt_wrapper_exe
                        if rom_path:
                            _entry["StartDir"] = str(task.get("start_dir") or os.path.dirname(exe_path))
                        break
                write_shortcuts(shortcuts_path, vdf_data)
                decky.logger.info("steam_finish_import: VDF patched name=%s launch=%s crt=%s", game_title, launch_opts[:60], bool(crt_wrapper_exe))
            except Exception as e:
                decky.logger.warning("steam_finish_import: VDF patch failed: %s", e)

        # 封面独立异步补齐，绝不阻塞快捷方式提交与库刷新 (L12)
        extract_output = str(task.get("extract_output", ""))
        game_info = {}
        for item in self._catalog_items:
            if str(item.get("game_id", "")) == game_id:
                game_info = item
                break
        self._start_background(self._fetch_and_apply_covers_async(appid, steam_id, game_info, extract_output, task_id))

        sync_task_lifecycle(task)
        self._persist_downloads()
        return _ok({"appid": appid, "task_id": task_id, "awaiting_steam_sync": steam_sync_pending})

    async def emulator_bootstrap(self, payload=None, platform: str = ""):
        return await self.emulator_configure(payload or {"platform": platform})

    async def emulator_import_steam(self, payload=None, platform: str = ""):
        """将已安装的模拟器导入 Steam 库。"""
        if isinstance(payload, dict):
            platform = str(payload.get("platform", platform) or "")
        decky.logger.info("Decky callable: emulator_import_steam platform=%s", platform)
        from emulator_adapters import get_adapter
        from emulator_registry import EMULATOR_PLATFORMS
        plat = EMULATOR_PLATFORMS.get(platform)
        if not plat:
            return _err(f"未知平台: {platform}")
        adapter = get_adapter(platform)
        if not adapter:
            return _err(f"未找到 {platform} 适配器")
        install_dir = self._emulator_install_dir(plat)
        appimage = adapter.find_appimage(install_dir)
        if not appimage:
            return _err(f"未找到 {plat['display']} AppImage")
        # 导入前兜底修复执行权限，保证 Steam 快捷方式 exe 可被直接 exec
        from emulator_deploy import chmod_exec_recursive
        chmod_exec_recursive(install_dir)
        # Steam 快捷方式导入
        try:
            from steam_shortcuts import upsert_shortcut
            appid = upsert_shortcut(
                app_name=plat["display"] + " 模拟器",
                exe=appimage,
                start_dir=install_dir,
                launch_options="",
                tags=["Freedeck", "Emulator"],
            )
            decky.logger.info("emulator_import_steam: upsert_shortcut OK appid=%s platform=%s", appid, platform)
            return _ok({"appid": appid, "platform": platform})
        except Exception as e:
            decky.logger.error("emulator_import_steam: upsert_shortcut failed: %s", e)
            return _ok({"appimage": appimage, "platform": platform, "steam_import_failed": str(e)})

    async def _deploy_bundled_emulators(self):
        """把插件捆绑的模拟器部署到安装目录（后台，不阻塞 UI）。"""
        try:
            from emulator_deploy import init as deploy_init, deploy_missing
            deploy_init(os.path.dirname(os.path.abspath(__file__)),
                        mark_file=os.path.join(_state_dir(), "emu_deploy.json"))
            install_path = self._install_base()
            # 仅在启动时单次调用；若与用户卸载/重装并发，deploy_one 的临时目录+rename 机制可保证最终一致
            result = await asyncio.to_thread(deploy_missing, install_path)
            deployed = [p for p, s in result.items() if s == "deployed"]
            failed = {p: s for p, s in result.items() if s == "failed"}
            if deployed:
                decky.logger.info("bundled emulators deployed: %s", deployed)
            if failed:
                decky.logger.warning("bundled emulators deploy failed: %s", failed)
            # 权限自愈：云盘安装的模拟器可能遗留 644 可执行体（deploy 状态机会
            # 对已有本体的平台 skip，覆盖不到），启动时统一补 x 位
            try:
                from emulator_deploy import repair_permissions
                fixed = await asyncio.to_thread(repair_permissions, install_path)
                if fixed:
                    decky.logger.info("emulator permissions repaired: %d file(s)", fixed)
            except Exception as e:
                decky.logger.warning("emulator permissions repair failed: %s", e)
        except Exception as e:
            decky.logger.error("bundled emulators deploy: %s", e)

    def _install_base(self) -> str:
        """安装根目录：设置 install_path 可覆盖，默认 ~/FreedeckGames。"""
        settings = self._load_settings_dict()
        return settings.get("install_path") or os.path.join(os.path.expanduser("~"), "FreedeckGames")

    def _emulator_install_dir(self, info: dict) -> str:
        """模拟器安装目录：{install_path}/Emulators/{platform}"""
        import json as _json
        base = self._install_base()
        d = os.path.join(base, "Emulators", info["id"])
        return d

    def _find_emulator_appimage(self, info: dict) -> Optional[str]:
        return self._emulator_manager().executable(info['id'])

    # ── 模拟器管理中心 callable ──────────

    async def emu_manager_list(self):
        return await self.emulator_inventory()

    async def emu_manager_bootstrap(self, payload=None, platform: str = ""):
        return await self.emulator_configure(payload or {"platform": platform})

    @staticmethod
    def _default_settings():
        home = os.path.expanduser("~")
        dl = os.path.join(home, "FreedeckGames", "freedeckInstall")
        inst = os.path.join(home, "FreedeckGames")
        return {
            "download_path": dl,
            "install_path": inst,
            "auto_delete_after_install": False,
            "auto_suspend_on_download": False,
            "fast_mode": True,
            "force_ipv4": False,
            "auto_switch_line": True,
            "split_count": 4,
            "show_playtime_widget": True,
            "show_freedeck_library_entry": True,
            "screen_off_auto_suspend": False,
            "cloud_save_auto_upload": True,
            "cloud_save_sync_on_launch": True,
            "cloud_save_auto_restore_on_install": False,
            "cloud_save_provider": "",
            "emulator_crt_enabled": True,
            "lsfg_enabled": True,
            "ui_language": "auto",
            "library_tab_merge": True,
            "sgdb_api_key": "",
        }

    def _load_settings_dict(self) -> dict:
        """加载当前设置（合并默认值）。"""
        import json as _json, copy as _copy
        defaults = self._default_settings()
        path = self._settings_path()
        if os.path.exists(path):
            try:
                with open(path, "r") as f:
                    saved = _json.load(f)
                defaults.update(saved)
            except Exception:
                pass
        return defaults

    def _get_dl_dir(self) -> str:
        s = self._load_settings_dict()
        dl = s.get("download_path") or os.path.join(os.path.expanduser("~"), "FreedeckGames", "freedeckInstall")
        return dl

    # ── 设置 ────────────

    def _settings_path(self):
        return os.path.join(_state_dir(), "settings.json")

    def _read_saved_settings(self, path):
        try:
            with open(path, encoding="utf-8") as file:
                return json.load(file)
        except FileNotFoundError:
            return None

    async def get_settings(self):
        """读取所有设置项（缺失键用默认值补齐，旧路径自动迁移）。"""
        defaults = self._default_settings()
        try:
            async with self._settings_lock:
                path = self._settings_path()
                saved = await asyncio.to_thread(self._read_saved_settings, path)
                if saved is None:
                    return _ok(defaults)

                home = os.path.expanduser("~")
                old_bad = {os.path.join(home, "Downloads"), os.path.join(home, "Games"), home, "/home/deck"}
                migrated = dict(defaults, **saved)
                for key in ("download_path", "install_path"):
                    if saved.get(key) in old_bad:
                        migrated[key] = defaults[key]
                if migrated != saved:
                    try:
                        _atomic_write_text(path, json.dumps(migrated, indent=2, ensure_ascii=False))
                    except OSError:
                        pass
                return _ok(migrated)
        except Exception as e:
            decky.logger.error("get_settings: %s", e)
        return _ok(defaults)

    def _validate_target_dir_mount(self, dir_path: str, setting_key: str) -> str:
        """校验目标下载/安装目录所属存储设备是否已挂载及卷标是否匹配，异常返回错误说明。"""
        from storage_advisor import validate_storage_mount_path

        settings = self._load_settings_dict() if hasattr(self, "_load_settings_dict") else {}
        saved_path = str(settings.get(setting_key, "") or "").strip()
        expected_vid = ""
        if saved_path:
            try:
                saved_norm = os.path.abspath(os.path.expanduser(saved_path))
                cand_norm = os.path.abspath(os.path.expanduser(str(dir_path or "")))
                if os.path.commonpath([saved_norm, cand_norm]) == saved_norm:
                    expected_vid = str(settings.get(f"{setting_key}_volume_id", "") or "").strip()
            except Exception:
                expected_vid = ""

        info = validate_storage_mount_path(str(dir_path or ""), expected_volume_id=expected_vid or None)
        if info.get("is_removable") and not info.get("mounted"):
            return "目标外置存储未挂载，已暂停创建目录或写入文件"
        if info.get("reason") == "volume_mismatch":
            return "目标存储设备卷标与已保存配置不一致（可能已换卡），请重新确认路径"
        return ""

    async def set_settings(self, payload=None, **kwargs):
        """保存设置项（合并写入，确保所有键完整，并校验显式修改的路径挂载状态）。"""
        try:
            async with self._settings_lock:
                from storage_advisor import validate_storage_mount_path

                path = self._settings_path()
                current = self._default_settings()
                current.update(await asyncio.to_thread(self._read_saved_settings, path) or {})
                updates: dict = {}
                if isinstance(payload, dict):
                    updates.update(payload)
                updates.update(kwargs)
                current.update(updates)
                for key in ("download_path", "install_path"):
                    if key not in updates:
                        continue
                    val = current.get(key, "")
                    if val and isinstance(val, str):
                        val = os.path.abspath(os.path.expanduser(val))
                        mount_info = validate_storage_mount_path(val)
                        if mount_info.get("is_removable") and not mount_info.get("mounted"):
                            return _err(f"{key} 所在存储卡未挂载，禁止在原挂载点下新建目录")
                        os.makedirs(val, exist_ok=True)
                        post_info = validate_storage_mount_path(val)
                        current[key] = val
                        if post_info.get("volume_id"):
                            current[f"{key}_volume_id"] = str(post_info["volume_id"])
                _atomic_write_text(path, json.dumps(current, indent=2, ensure_ascii=False))
                decky.logger.info("set_settings: saved %s (lsfg_enabled=%s)", os.path.basename(path), current.get("lsfg_enabled"))
                try:
                    from crt_filter import write_flag
                    write_flag(_state_dir(), bool(current.get("emulator_crt_enabled", False)))
                except Exception:
                    pass
                return _ok(current)
        except Exception as e:
            decky.logger.error("set_settings: %s", e)
            return _err(str(e))

    async def delete_archive(self, payload=None, file_path: str = "", task_id: str = ""):
        """安装完成后删除压缩包：锚定任务记录的 download_dir，核验归属、硬链接、其他任务/Steam 引用并返还真实释放统计 (D15)。"""
        if blocked := self._build_safety_error("删除安装包"):
            return blocked
        try:
            if isinstance(payload, dict):
                file_path = payload.get("file_path", file_path)
                task_id = payload.get("task_id", task_id)
            elif isinstance(payload, str):
                file_path = payload
            task_id = str(task_id or "").strip()
            fp = os.path.realpath(str(file_path or "").strip()) if file_path else ""
            global_root = os.path.realpath(self._get_dl_dir())

            task = self._downloads.get(task_id) if task_id else None
            if task is None and fp:
                for candidate in self._downloads.values():
                    c_file = str(candidate.get("file_path", "") or "").strip()
                    c_rom = str(candidate.get("rom_path", "") or "").strip()
                    ext_paths = [str(p or "").strip() for p in (candidate.get("extracted_archive_paths") or ()) if p]
                    item_paths = [str(it.get("disk_path", "") or "").strip() for it in (candidate.get("file_items") or ()) if isinstance(it, dict)]
                    all_cands = [c_file, c_rom, *ext_paths, *item_paths]
                    if any(p and os.path.realpath(p) == fp for p in all_cands):
                        task = candidate
                        break

            # D15: 若任务记录了其创建时的 download_dir，优先以其作为核验根边界（兼容中途更改全局下载目录）
            task_dl_dir_raw = str(task.get("download_dir", "") or "").strip() if isinstance(task, dict) else ""
            root = os.path.realpath(task_dl_dir_raw) if task_dl_dir_raw else global_root

            # 保护未经过解压的直装文件（如 direct .iso ROM / AppImage / 未打包 PC 游戏）
            protected_paths: set[str] = set()
            for candidate in self._downloads.values():
                rom_p = str(candidate.get("rom_path", "") or "").strip()
                if rom_p:
                    protected_paths.add(os.path.realpath(rom_p))
                if candidate.get("has_extracted_archives") is False:
                    f_p = str(candidate.get("file_path", "") or "").strip()
                    if f_p:
                        protected_paths.add(os.path.realpath(f_p))

            if task is not None and task.get("has_extracted_archives") is False:
                return _ok({"deleted": "", "freed_bytes": 0, "skipped": "no_extracted_archives"})

            if fp and fp in protected_paths:
                return _ok({"deleted": "", "freed_bytes": 0, "skipped": "protected_game_file"})

            from download_queue import authorize_archive_deletion
            from install_pipeline import needs_extraction, _split_archive_base as _pipeline_split_base
            from installed_games import load_installed_games

            def _is_archive_file(path_str: str) -> bool:
                return needs_extraction(path_str, "pc") or bool(_pipeline_split_base(os.path.basename(path_str)))

            if task is not None and isinstance(task.get("extracted_archive_paths"), list) and task.get("extracted_archive_paths"):
                raw_targets = [str(p) for p in task.get("extracted_archive_paths") or () if p]
            elif fp:
                raw_targets = [fp]
            else:
                return _ok({"deleted": "", "freed_bytes": 0})

            auth = authorize_archive_deletion(
                root,
                task,
                raw_targets,
                all_tasks=self._downloads,
                installed_games=load_installed_games(),
                shortcuts=_load_steam_shortcuts(),
                require_task_ownership=bool(task is not None),
            )
            skipped = list(auth.get("skipped") or [])
            allowed = [p for p in (auth.get("allowed") or []) if os.path.realpath(p) not in protected_paths]

            if not allowed and skipped:
                reasons = [str(item.get("reason") or "") for item in skipped]
                if len(raw_targets) == 1 and raw_targets[0] == fp and "outside_download_root" in reasons:
                    return _err("只能删除下载目录内的压缩包")
                return _ok({
                    "deleted": "",
                    "deleted_paths": [],
                    "freed_bytes": 0,
                    "skipped": reasons[0] if reasons else "protected",
                    "skipped_details": skipped,
                })

            deleted_paths: list[str] = []
            freed_bytes = 0
            for resolved in allowed:
                if not _is_archive_file(resolved):
                    if len(raw_targets) == 1 and os.path.realpath(raw_targets[0]) == resolved:
                        return _err("该文件不是安装压缩包")
                    continue
                if os.path.isfile(resolved):
                    try:
                        sz = int(os.stat(resolved).st_size)
                    except OSError:
                        sz = 0
                    os.remove(resolved)
                    freed_bytes += sz
                    deleted_paths.append(resolved)
                    decky.logger.info("delete_archive: removed %s (%d bytes)", resolved, sz)

            if task is not None and task_dl_dir_raw and os.path.isdir(task_dl_dir_raw):
                dl_real = os.path.realpath(task_dl_dir_raw)
                parent_real = os.path.dirname(dl_real)
                if os.path.basename(parent_real) == "_tasks":
                    try:
                        if not os.listdir(dl_real):
                            os.rmdir(dl_real)
                    except OSError:
                        pass

            return _ok({
                "deleted": deleted_paths[0] if deleted_paths else "",
                "deleted_paths": deleted_paths,
                "freed_bytes": freed_bytes,
                "skipped_details": skipped,
            })
        except Exception as e:
            decky.logger.error("delete_archive: %s", e)
            return _err(str(e))

    async def list_media_mounts(self):
        """列出可用的外部存储挂载点（有界扫描 /run/media，避免深遍历与错选内置目录）。"""
        def _scan():
            from storage_advisor import validate_storage_mount_path

            mounts = []
            seen: set[str] = set()
            base = "/run/media"
            try:
                if os.path.isdir(base):
                    candidates: list[str] = []
                    for entry in sorted(os.listdir(base)):
                        p1 = os.path.join(base, entry)
                        if not os.path.isdir(p1) or os.path.islink(p1):
                            continue
                        candidates.append(p1)
                        if not os.path.ismount(p1):
                            try:
                                for sub in sorted(os.listdir(p1)):
                                    p2 = os.path.join(p1, sub)
                                    if os.path.isdir(p2) and not os.path.islink(p2):
                                        candidates.append(p2)
                            except Exception:
                                pass
                    for mp in candidates:
                        if mp in seen:
                            continue
                        try:
                            if not os.path.ismount(mp):
                                continue
                            seen.add(mp)
                            info = validate_storage_mount_path(mp)
                            label = os.path.basename(mp) or mp
                            try:
                                st = os.statvfs(mp)
                                free = st.f_frsize * st.f_bavail
                                total = st.f_frsize * st.f_blocks
                            except Exception:
                                free = 0
                                total = 0
                            mounts.append({
                                "path": mp,
                                "label": label,
                                "free_bytes": free,
                                "total_bytes": total,
                                "is_removable": True,
                                "mounted": bool(info.get("mounted", True)),
                                "volume_id": str(info.get("volume_id", "") or ""),
                            })
                        except Exception:
                            pass
            except Exception:
                pass
            home = os.path.expanduser("~")
            try:
                st = os.statvfs(home)
                free = st.f_frsize * st.f_bavail
                total = st.f_frsize * st.f_blocks
                home_info = validate_storage_mount_path(home)
                mounts.append({
                    "path": home,
                    "label": "内置存储",
                    "free_bytes": free,
                    "total_bytes": total,
                    "is_removable": False,
                    "mounted": True,
                    "volume_id": str(home_info.get("volume_id", "") or ""),
                })
            except Exception:
                pass
            return mounts

        loop = asyncio.get_event_loop()
        mounts = await loop.run_in_executor(None, _scan)
        return _ok({"mounts": mounts})

    async def sign_download(self, access_token: str = "", file_id: str = "", share_id: str = ""):
        """使用 Rust crypto 模块生成 MD5 下载签名。"""
        import hashlib
        import time as _time
        ts = str(int(_time.time() * 1000))
        if _core is not None:
            try:
                sig_buf = ctypes.create_string_buffer(64)
                _core.nfc_sign(
                    access_token.encode(), file_id.encode(), share_id.encode(),
                    ts.encode(), sig_buf, 64,
                )
                return _ok({"signature": sig_buf.value.decode(), "timestamp": ts})
            except Exception as e:
                decky.logger.error("Rust sign failed, fallback: %s", e)
        # Python 回退
        source = (
            f"AccessToken={access_token}"
            f"&Timestamp={ts}"
            f"&dt=1"
            f"&fileId={file_id}"
            f"&shareId={share_id}"
        )
        sig = hashlib.md5(source.encode("utf-8")).hexdigest()
        return _ok({"signature": sig, "timestamp": ts})

    async def fetch_remote_catalog(self):
        """返回游戏目录（本地 CSV 或远程）。"""
        if not self._catalog_loaded:
            return _err("目录正在加载，请稍候")
        return _ok({"items": self._catalog_items, "total": len(self._catalog_items)})

    async def read_log(self, payload=None, lines: int = 200):
        """读取最近 N 行插件日志（从本地日志文件）。

        回退：如果日志文件不存在，尝试 journalctl。
        """
        if isinstance(payload, dict):
            lines = int(payload.get("lines", lines) or lines)
        lines = max(10, min(lines, 2000))

        # ── 优先读本地日志文件 ──
        log_path = os.path.join(_state_dir(), "plugin.log")
        try:
            if os.path.exists(log_path):
                content = await asyncio.get_event_loop().run_in_executor(
                    None, lambda: _tail_file(log_path, lines)
                )
                return _ok({"log": content or "暂无日志", "total": content.count(chr(10)) if content else 0})
        except Exception as e:
            decky.logger.warning("read_log from file failed: %s", e)

        # ── 回退 journalctl ──
        import subprocess
        try:
            def _run_journalctl():
                result = subprocess.run(
                    ["journalctl", "-u", "plugin_loader", "--no-pager", "-n", str(lines)],
                    capture_output=True, text=True, timeout=5,
                )
                return result.stdout or ""
            stdout = await asyncio.get_event_loop().run_in_executor(None, _run_journalctl)
            # 清洗 ANSI 转义码
            import re as _re
            cleaned = _re.sub(r"\x1b\[[0-9;]*m", "", stdout)
            return _ok({"log": cleaned or "暂无日志", "total": cleaned.count(chr(10)) if cleaned else 0})
        except Exception as e:
            return _err(str(e))

    # ── 云存档 ─────────────────────────

    async def _resolve_cloud_scope(self, game: dict, scanner=None, *, restoring: bool = False) -> dict:
        from cloud_save import SaveScanner, resolve_game_save_scope
        sc = scanner or SaveScanner()
        base = self._load_settings_dict().get("install_path") or os.path.expanduser("~/FreedeckGames")
        scope = await resolve_game_save_scope(game, scanner=sc, install_base=base, restoring=restoring)
        if scope.get("rule_source") == "emulator_platform":
            # Platform-wide restores require a separate, current preview.
            import hashlib
            from installed_games import load_installed_games
            affected = sorted((str(g.get("game_id")), str(g.get("title") or g.get("game_id")))
                              for g in load_installed_games() if g.get("platform") == scope.get("platform"))
            scope["affected_games"] = [title for _, title in affected]
            from cloud_save import _scan_save_files_with_report
            report = await asyncio.to_thread(_scan_save_files_with_report, scope["paths"], saves_only=True)
            inventory = sorted(report["files"].items())
            scope["platform_token"] = hashlib.sha256(
                repr((affected, scope["cloud_id"], scope["paths"], inventory)).encode()
            ).hexdigest()
            scope["has_rule"] = False
            scope["reason"] = "共享存档目录，仅支持预览后按整个平台恢复"
        return scope

    @staticmethod
    def _is_game_running_for_save(game: dict, install_base: str = "") -> bool:
        try:
            from gamewatch import ensure_game_not_running
            ensure_game_not_running(game, install_base=install_base)
            return False
        except Exception:
            return True

    @staticmethod
    def _latest_save_mtime(paths: list[str], *, rom_path: str = "", install_dir: str = "") -> float:
        from cloud_save import _scan_save_files_with_report
        report = _scan_save_files_with_report(paths, saves_only=True, install_dir=install_dir, rom_path=rom_path)
        return float(report.get("newest_mtime") or 0.0)

    async def cloud_save_preview(self, payload=None) -> dict:
        """预览单款或全部已管理游戏的存档规则、筛选范围、总体积与待处理状态 (S15/S16)。"""
        try:
            from cloud_save import LocalIndex, SaveScanner, preview_game_save_scope
            from installed_games import load_installed_games

            target_game_id = str(payload.get("game_id", "") if isinstance(payload, dict) else "").strip()
            installed = load_installed_games()
            scanner = SaveScanner()
            idx = LocalIndex()
            previews: list[dict] = []
            for game in installed:
                gid = str(game.get("game_id", "") or "")
                if not gid or (target_game_id and gid != target_game_id):
                    continue
                scope = await self._resolve_cloud_scope(game, scanner=scanner, restoring=False)
                if scope.get("platform_token"):
                    scope = await self._resolve_cloud_scope(game, scanner=scanner, restoring=True)
                prev = preview_game_save_scope({**scope, "has_rule": bool(scope.get("has_rule") or scope.get("platform_token"))})
                if scope.get("platform_token"):
                    prev.update(platform_token=scope["platform_token"], affected_games=scope["affected_games"], has_rule=False)
                cloud_id = scope.get("cloud_id") or gid
                state = idx.get_game_state(cloud_id)
                prev["pending_upload"] = bool(state.get("pending_upload"))
                prev["has_conflict"] = bool(state.get("pending_confirm"))
                prev["last_sync_at"] = state.get("last_sync_at", "")
                previews.append(prev)
            default_gid = target_game_id or (previews[0]["game_id"] if previews else "")
            return _ok({"games": previews, "default_game_id": default_gid})
        except Exception as e:
            decky.logger.error("cloud_save_preview failed: %s", e)
            return _err(str(e))

    async def cloud_save_upload(self, payload=None) -> dict:
        """扫描已安装游戏的存档（按统一 PC/ROM 作用域），逐个上传并聚合准确成败明细 (S07/S12/S15)。"""
        if not self._ok:
            return _err("云盘子系统未就绪")

        try:
            from cloud_save import CloudSyncEngine, SaveScanner, get_history
            from installed_games import load_installed_games

            target_game_id = str(payload.get("game_id", "") if isinstance(payload, dict) else "").strip()
            installed = load_installed_games()
            if not installed:
                return _ok({
                    "uploaded": [],
                    "count": 0,
                    "uploaded_count": 0,
                    "skipped_count": 0,
                    "conflict_count": 0,
                    "failed_count": 0,
                    "failed_files": [],
                    "details": [],
                    "message": "还没有通过 DeckHarbor 或旧版 NewFreedeck 安装的游戏。",
                    "history": get_history(),
                })

            has_rom_on_plat = {
                str(g.get("platform") or "").lower()
                for g in installed
                if g.get("game_type") == "emulator_rom" and g.get("rom_path") and g.get("platform")
            }

            scanner = SaveScanner()
            engine = CloudSyncEngine(
                self._session_mgr, self._tianyi,
                plugin_logger=decky.logger,
            )

            total_uploaded = 0
            total_skipped = 0
            total_conflicts = 0
            total_failed = 0
            ok_or_unchanged = 0
            all_results: list[dict] = []
            failed_files: list[dict] = []
            details: list[dict] = []
            seen_cloud_ids: set[str] = set()

            for game in installed:
                gid = str(game.get("game_id", "") or "")
                if not gid or (target_game_id and gid != target_game_id):
                    continue
                if (
                    not target_game_id
                    and game.get("game_type") in ("emulator_tool", "emulator")
                    and not game.get("rom_path")
                    and str(game.get("platform") or "").lower() in has_rom_on_plat
                ):
                    continue

                scope = await self._resolve_cloud_scope(game, scanner=scanner, restoring=False)
                if not scope.get("has_rule"):
                    details.append({
                        "game_id": gid,
                        "title": game.get("title", gid),
                        "status": "skipped_no_rule",
                        "message": scope.get("reason", "无安全存档规则"),
                    })
                    total_skipped += 1
                    continue

                cloud_id = str(scope.get("cloud_id") or gid)
                if cloud_id in seen_cloud_ids:
                    continue
                seen_cloud_ids.add(cloud_id)

                result = await engine.upload_game(
                    cloud_id,
                    scope["paths"],
                    install_dir=scope.get("install_dir", ""),
                    rom_path=scope.get("rom_path", ""),
                    saves_only=True,
                )
                st = result.get("status", "")
                decky.logger.info(
                    "cloud_save_upload: %s (%s) -> %s (up=%d fail=%d)",
                    gid, cloud_id, st, int(result.get("count", 0) or 0), int(result.get("failed_count", 0) or 0),
                )
                details.append({"game_id": gid, "cloud_id": cloud_id, "title": game.get("title", gid), **result})
                up_cnt = int(result.get("count", 0) or 0)
                total_uploaded += up_cnt
                total_skipped += int(result.get("skipped_count", 0) or 0)
                total_failed += int(result.get("failed_count", 0) or 0)
                if result.get("uploaded"):
                    all_results.extend(result["uploaded"])
                if result.get("failed_files"):
                    failed_files.extend(result["failed_files"])
                if st == "conflict_pending":
                    total_conflicts += 1
                elif st in ("ok", "no_change", "no_files", "partial_error"):
                    ok_or_unchanged += 1
                elif st in ("offline", "timeout", "error", "auth_error", "corrupt_manifest"):
                    total_failed = max(total_failed, 1)
                    if not result.get("failed_files"):
                        failed_files.append({"name": game.get("title", gid), "error": result.get("message", st)})

            summary_data = {
                "uploaded": all_results,
                "count": total_uploaded,
                "uploaded_count": total_uploaded,
                "skipped_count": total_skipped,
                "conflict_count": total_conflicts,
                "failed_count": total_failed,
                "failed_files": failed_files,
                "details": details,
                "history": get_history(),
            }
            if total_failed > 0 and total_uploaded == 0 and ok_or_unchanged == 0:
                first_err = (failed_files[0].get("error") if failed_files else "") or (
                    next((d.get("message") for d in details if d.get("status") in ("offline", "timeout", "error", "auth_error")), "")
                ) or "云存档上传失败"
                return _err(first_err, data={**summary_data, "message": first_err})

            msg = f"已上传 {total_uploaded} 个文件"
            if total_failed:
                msg += f"，{total_failed} 个失败"
            if total_conflicts:
                msg += f"，{total_conflicts} 款存在待处理冲突"
            return _ok({**summary_data, "message": msg})
        except Exception as e:
            decky.logger.error("cloud_save_upload failed: %s", e)
            return _err(str(e))

    async def cloud_save_download(self, payload=None) -> dict:
        """从天翼云盘恢复存档（默认单款游戏；多游戏需显式 confirm_batch 并逐项先建本地备份）(S07/S12/S16)。"""
        if not self._ok:
            return _err("云盘子系统未就绪")
        if blocked := self._build_safety_error("云存档恢复"):
            return blocked

        try:
            from cloud_save import CloudSyncEngine, SaveScanner, _backup_local_saves, get_history
            from installed_games import load_installed_games

            installed = load_installed_games()
            if not installed:
                return _ok({
                    "downloaded": [],
                    "count": 0,
                    "downloaded_count": 0,
                    "skipped_count": 0,
                    "conflict_count": 0,
                    "failed_count": 0,
                    "failed_files": [],
                    "details": [],
                    "message": "还没有通过 DeckHarbor 或旧版 NewFreedeck 安装的游戏。",
                    "history": get_history(),
                })

            p = payload if isinstance(payload, dict) else {}
            target_game_id = str(p.get("game_id", "") or "").strip()
            confirm_batch = bool(p.get("confirm_batch", False))
            force_restore = bool(p.get("force", False))
            root_choices = p.get("root_choices") if isinstance(p.get("root_choices"), dict) else None

            selected_games = [g for g in installed if g.get("game_id") and (not target_game_id or g.get("game_id") == target_game_id)]
            if target_game_id and not selected_games:
                return _err(f"未找到已安装游戏: {target_game_id}")
            if not target_game_id and len(selected_games) > 1 and not confirm_batch:
                return _err("请先选择单个游戏进行恢复，或在预览受影响目录后确认批量恢复")

            scanner = SaveScanner()
            engine = CloudSyncEngine(
                self._session_mgr, self._tianyi,
                plugin_logger=decky.logger,
            )

            total_downloaded = 0
            total_skipped = 0
            total_conflicts = 0
            total_failed = 0
            ok_or_unchanged = 0
            all_results: list[dict] = []
            failed_files: list[dict] = []
            details: list[dict] = []
            backups: list[dict] = []
            seen_cloud_ids: set[str] = set()

            for game in selected_games:
                gid = str(game.get("game_id", "") or "")
                scope = await self._resolve_cloud_scope(game, scanner=scanner, restoring=True)
                if scope.get("platform_token"):
                    if target_game_id:
                        if p.get("platform_token") != scope["platform_token"]:
                            return _err("共享平台存档，请重新预览所有受影响游戏并确认")
                        base = self._load_settings_dict().get("install_path", "")
                        if any(self._is_game_running_for_save(other, base) for other in installed
                               if other.get("platform") == scope.get("platform")):
                            return _err("请先退出该平台的所有游戏和模拟器")
                        scope["has_rule"] = True
                if self._is_game_running_for_save(game, self._load_settings_dict().get("install_path", "")):
                    return _err("请先退出游戏或模拟器")
                if not scope.get("has_rule"):
                    details.append({
                        "game_id": gid,
                        "title": game.get("title", gid),
                        "status": "skipped_no_rule",
                        "message": scope.get("reason", "无恢复目录规则"),
                    })
                    total_skipped += 1
                    continue

                cloud_id = str(scope.get("cloud_id") or gid)
                if cloud_id in seen_cloud_ids:
                    continue
                seen_cloud_ids.add(cloud_id)

                backup_path = ""
                if scope.get("paths"):
                    backup_path = await asyncio.to_thread(
                        _backup_local_saves,
                        cloud_id,
                        scope["paths"],
                        rom_path=scope.get("rom_path", ""),
                    )
                    if backup_path:
                        backups.append({"game_id": gid, "cloud_id": cloud_id, "backup_path": backup_path})

                result = await engine.download_game(
                    cloud_id,
                    scope["paths"],
                    force=force_restore,
                    install_dir=scope.get("install_dir", ""),
                    rom_path=scope.get("rom_path", ""),
                    root_choices=root_choices,
                )
                st = result.get("status", "")
                decky.logger.info(
                    "cloud_save_download: %s (%s) -> %s (dl=%d fail=%d)",
                    gid, cloud_id, st, int(result.get("count", 0) or 0), int(result.get("failed_count", 0) or 0),
                )
                details.append({
                    "game_id": gid,
                    "cloud_id": cloud_id,
                    "title": game.get("title", gid),
                    "backup_path": backup_path,
                    **result,
                })
                dl_cnt = int(result.get("count", 0) or 0)
                total_downloaded += dl_cnt
                total_skipped += int(result.get("skipped_count", 0) or 0)
                total_failed += int(result.get("failed_count", 0) or 0)
                if result.get("downloaded"):
                    all_results.extend(result["downloaded"])
                if result.get("failed_files"):
                    failed_files.extend(result["failed_files"])
                if st == "conflict":
                    total_conflicts += 1
                elif st in ("ok", "no_change", "first_play", "local_newer"):
                    ok_or_unchanged += 1
                elif st in ("offline", "timeout", "error", "auth_error", "corrupt_manifest"):
                    total_failed = max(total_failed, 1)
                    if not result.get("failed_files"):
                        failed_files.append({"name": game.get("title", gid), "error": result.get("message", st)})

            summary_data = {
                "downloaded": all_results,
                "count": total_downloaded,
                "downloaded_count": total_downloaded,
                "skipped_count": total_skipped,
                "conflict_count": total_conflicts,
                "failed_count": total_failed,
                "failed_files": failed_files,
                "backups": backups,
                "details": details,
                "history": get_history(),
            }
            if total_failed > 0 and total_downloaded == 0 and ok_or_unchanged == 0:
                first_err = (failed_files[0].get("error") if failed_files else "") or (
                    next((d.get("message") for d in details if d.get("status") in ("offline", "timeout", "error", "auth_error", "corrupt_manifest")), "")
                ) or "云存档恢复失败"
                return _err(first_err, data={**summary_data, "message": first_err})

            msg = f"已恢复 {total_downloaded} 个文件"
            if total_failed:
                msg += f"，{total_failed} 个失败"
            if total_conflicts:
                msg += f"，{total_conflicts} 款存在冲突需手动处理"
            return _ok({**summary_data, "message": msg})
        except Exception as e:
            decky.logger.error("cloud_save_download failed: %s", e)
            return _err(str(e))

    async def cloud_save_history(self, payload=None) -> dict:
        """返回同步历史记录。"""
        try:
            from cloud_save import get_history
            return _ok({"records": get_history()})
        except Exception as e:
            return _err(str(e))

    # ── 云存档 自动同步 ─────────────────

    async def cloud_save_sync_on_launch(self, payload=None) -> dict:
        """启动前/启动时云存档核验。支持 game_id 或 appid，插件启动前允许空目录恢复，外部 Steam 启动运行中仅标记确认不覆盖 (S07/S10/S13)。"""
        if not self._ok:
            return _err("云盘子系统未就绪")

        p = payload if isinstance(payload, dict) else {}
        game_id_arg = str(p.get("game_id", "") or "").strip()
        appid = int(p.get("appid", 0) or 0)
        source = str(p.get("source", "plugin_prelaunch") or "plugin_prelaunch")
        explicit_allow = p.get("allow_live_overwrite")
        if not game_id_arg and not appid:
            return _err("game_id or appid required")

        from installed_games import find_by_appid, find_by_game_id
        game = find_by_game_id(game_id_arg) if game_id_arg else None
        if not game and appid:
            game = find_by_appid(appid)
        if not game:
            return _ok({"status": "not_managed", "message": "非插件安装的游戏"})

        game_id = str(game.get("game_id", ""))
        title = str(game.get("title") or game.get("title_zh") or game_id)
        try:
            from cloud_save import CloudSyncEngine, LocalIndex, SaveScanner

            scanner = SaveScanner()
            scope = await self._resolve_cloud_scope(game, scanner=scanner, restoring=True)
            if not scope.get("has_rule"):
                return _ok({
                    "status": "no_paths",
                    "game_id": game_id,
                    "message": scope.get("reason", "无安全存档规则，跳过自动同步"),
                })

            cloud_id = str(scope.get("cloud_id") or game_id)
            local_paths = scope["paths"]
            install_dir = scope.get("install_dir", "")
            rom_path = scope.get("rom_path", "")
            base = self._load_settings_dict().get("install_path") or os.path.expanduser("~/FreedeckGames")
            engine = CloudSyncEngine(self._session_mgr, self._tianyi, plugin_logger=decky.logger)

            running_now = source == "gamewatch" or self._is_game_running_for_save(game, install_base=base)
            allow_live_overwrite = (False if explicit_allow is False else (not running_now and source != "gamewatch"))
            pre_mtime = self._latest_save_mtime(local_paths, rom_path=rom_path, install_dir=install_dir)

            decky.logger.info("cloud_save_sync_on_launch: %s (%s) source=%s paths=%s", game_id, cloud_id, source, local_paths)
            detect = await engine.detect_update(cloud_id, local_paths, install_dir=install_dir, rom_path=rom_path)
            status = detect.get("status")
            post_mtime = self._latest_save_mtime(local_paths, rom_path=rom_path, install_dir=install_dir)
            wrote_during_check = post_mtime > pre_mtime and pre_mtime >= 0 and post_mtime > 0

            idx = LocalIndex()
            pending_retry = idx.is_pending(cloud_id)
            pending = idx.get_confirm(cloud_id)
            if pending:
                return _ok({**pending, "status": "conflict", "game_id": game_id, "cloud_id": cloud_id,
                            "title": title, "pending_upload": pending_retry})
            if source == "post_install" and pending_retry:
                return _ok({"status": "pending_upload", "game_id": game_id, "cloud_id": cloud_id,
                            "pending_upload": True})

            # 网络离线 / 超时 / 清单异常：严格保留本地当前状态与待传队列，绝不伪造 first_play (S11/S13)
            if status in ("offline", "timeout", "corrupt_manifest", "auth_error", "error"):
                return _ok({
                    **detect,
                    "game_id": game_id,
                    "cloud_id": cloud_id,
                    "pending_upload": pending_retry,
                })

            if status in ("cloud_newer", "conflict"):
                # 本地无任何有效存档 + 非外部运行中 + 未发生并发写盘 → 安全自动恢复
                can_auto_apply = (
                    status == "cloud_newer"
                    and not pending_retry
                    and detect.get("local_count", 1) == 0
                    and allow_live_overwrite
                    and not wrote_during_check
                    and not self._is_game_running_for_save(game, install_base=base)
                )
                if can_auto_apply:
                    if blocked := self._build_safety_error("云存档自动恢复"):
                        return blocked
                    dl = await engine.download_game(
                        cloud_id,
                        local_paths,
                        force=True,
                        install_dir=install_dir,
                        rom_path=rom_path,
                    )
                    if dl.get("status") in ("offline", "timeout", "error", "auth_error", "corrupt_manifest"):
                        return _ok({
                            **dl,
                            "game_id": game_id,
                            "cloud_id": cloud_id,
                        })
                    decky.logger.info("cloud_save_sync_on_launch: %s -> auto_downloaded", game_id)
                    return _ok({
                        "status": "auto_downloaded",
                        "game_id": game_id,
                        "cloud_id": cloud_id,
                        "count": dl.get("count", 0),
                        "last_sync_at": dl.get("last_sync_at", ""),
                        "message": dl.get("message", "已从云端恢复存档"),
                    })

                confirm_reason = "game_running" if (not allow_live_overwrite or wrote_during_check) else status
                idx.mark_confirm(
                    cloud_id,
                    status if status == "conflict" else ("running_conflict" if confirm_reason == "game_running" else status),
                    cloud_files=detect.get("cloud_files", []),
                    local_files=detect.get("local_files", []),
                    local_timestamp=str(detect.get("local_timestamp") or ""),
                    cloud_timestamp=str(detect.get("cloud_timestamp") or ""),
                    cloud_device=str(detect.get("cloud_device") or ""),
                    local_summary=str(detect.get("local_summary") or ""),
                    cloud_summary=str(detect.get("cloud_summary") or ""),
                    reason=confirm_reason,
                )
                return _ok({
                    "status": "need_confirm",
                    "confirm_type": status,
                    "deferred": confirm_reason == "game_running",
                    "reason": confirm_reason,
                    "game_id": game_id,
                    "cloud_id": cloud_id,
                    "title": title,
                    "cloud_files": detect.get("cloud_files", []),
                    "local_files": detect.get("local_files", []),
                    "local_timestamp": detect.get("local_timestamp", ""),
                    "cloud_timestamp": detect.get("cloud_timestamp", ""),
                    "cloud_device": detect.get("cloud_device", ""),
                    "local_summary": detect.get("local_summary", ""),
                    "cloud_summary": detect.get("cloud_summary", ""),
                    "last_sync_at": detect.get("last_sync_at", ""),
                    "message": (
                        "游戏已开始运行，为避免覆盖写入只记录待处理冲突"
                        if confirm_reason == "game_running"
                        else detect.get("message", "云端存档待确认")
                    ),
                })

            # 若之前离线留有 pending_upload，且重连检查确认是 local_newer / first_play，可按需保留待传或返还重连比较状态 (S13)
            if status in ("local_newer", "first_play") and pending_retry and p.get("flush_pending"):
                up = await engine.upload_game(cloud_id, local_paths, install_dir=install_dir, rom_path=rom_path, saves_only=True)
                return _ok({**up, "game_id": game_id, "cloud_id": cloud_id, "reconnected_retry": True})

            if status == "no_change" and pending_retry:
                idx.clear_pending(cloud_id)

            decky.logger.info("cloud_save_sync_on_launch: %s -> %s", game_id, status)
            return _ok({**detect, "game_id": game_id, "cloud_id": cloud_id, "pending_upload": idx.is_pending(cloud_id)})
        except Exception as e:
            decky.logger.error("cloud_save_sync_on_launch failed: %s", e)
            return _err(str(e))

    async def cloud_save_sync_on_exit(self, payload=None) -> dict:
        """游戏退出时执行上传同步：先与云端比对避免盲传覆盖，冲突自动锁止，离线保留重试队列 (S07/S11/S13/S14)。"""
        if not self._ok:
            return _err("云盘子系统未就绪")

        p = payload if isinstance(payload, dict) else {}
        game_id_arg = str(p.get("game_id", "") or "").strip()
        appid = int(p.get("appid", 0) or 0)
        if not game_id_arg and not appid:
            return _err("game_id or appid required")

        from installed_games import find_by_appid, find_by_game_id
        game = find_by_game_id(game_id_arg) if game_id_arg else None
        if not game and appid:
            game = find_by_appid(appid)
        if not game:
            return _ok({"status": "not_managed", "message": "非插件安装的游戏"})

        game_id = str(game.get("game_id", ""))
        title = str(game.get("title") or game.get("title_zh") or game_id)
        try:
            from cloud_save import CloudSyncEngine, LocalIndex, SaveScanner

            scanner = SaveScanner()
            scope = await self._resolve_cloud_scope(game, scanner=scanner, restoring=False)
            if not scope.get("has_rule"):
                return _ok({
                    "status": "no_paths",
                    "game_id": game_id,
                    "message": scope.get("reason", "未找到有效存档规则，跳过退出上传"),
                })

            cloud_id = str(scope.get("cloud_id") or game_id)
            local_paths = scope["paths"]
            install_dir = scope.get("install_dir", "")
            rom_path = scope.get("rom_path", "")
            idx = LocalIndex()
            engine = CloudSyncEngine(self._session_mgr, self._tianyi, plugin_logger=decky.logger)

            # 若已存在待确认冲突，立即止损不上传
            if pending_confirm := idx.get_confirm(cloud_id):
                return _ok({
                    "status": "conflict_pending",
                    "blocked": True,
                    "game_id": game_id,
                    "cloud_id": cloud_id,
                    "confirm": pending_confirm,
                    "message": "存在待确认的存档冲突，已暂停自动上传",
                })

            # 退出前比对两端版本（离线时保留待传队列；远端同时有他人改动时转入冲突等待确认）(S13/E7)
            detect = await engine.detect_update(cloud_id, local_paths, install_dir=install_dir, rom_path=rom_path)
            d_status = detect.get("status")
            if d_status in ("offline", "timeout", "corrupt_manifest", "auth_error", "error"):
                idx.mark_pending(cloud_id, reason=d_status, last_error=detect.get("message", ""))
                return _ok({
                    "status": d_status,
                    "count": 0,
                    "pending_upload": True,
                    "game_id": game_id,
                    "cloud_id": cloud_id,
                    "last_sync_at": detect.get("last_sync_at", ""),
                    "message": f"网络异常，已保存待上传队列（{detect.get('message', d_status)}）",
                })

            if d_status in ("conflict", "cloud_newer"):
                idx.mark_confirm(
                    cloud_id,
                    "conflict" if d_status == "conflict" else "cloud_newer",
                    cloud_files=detect.get("cloud_files", []),
                    local_files=detect.get("local_files", []),
                    local_timestamp=str(detect.get("local_timestamp") or ""),
                    cloud_timestamp=str(detect.get("cloud_timestamp") or ""),
                    cloud_device=str(detect.get("cloud_device") or ""),
                    local_summary=str(detect.get("local_summary") or ""),
                    cloud_summary=str(detect.get("cloud_summary") or ""),
                    reason="remote_changed_before_exit",
                )
                return _ok({
                    "status": "conflict_pending",
                    "blocked": True,
                    "conflict_type": d_status,
                    "game_id": game_id,
                    "cloud_id": cloud_id,
                    "title": title,
                    "message": "检测到云端也有更新，已暂停自动上传并保留冲突供选择",
                })

            if d_status == "no_change":
                idx.clear_pending(cloud_id)
                return _ok({
                    "status": "no_change",
                    "count": 0,
                    "game_id": game_id,
                    "cloud_id": cloud_id,
                    "last_sync_at": detect.get("last_sync_at", ""),
                    "message": "存档无变更",
                })

            result = await engine.upload_game(
                cloud_id,
                local_paths,
                install_dir=install_dir,
                rom_path=rom_path,
                saves_only=True,
            )
            decky.logger.info("cloud_save_sync_on_exit: %s -> %s (%s)", game_id, result.get("status"), result)
            return _ok({**result, "game_id": game_id, "cloud_id": cloud_id})
        except Exception as e:
            decky.logger.error("cloud_save_sync_on_exit failed: %s", e)
            return _err(str(e))

    async def cloud_save_resolve_conflict(self, payload=None) -> dict:
        """解决存档冲突：使用统一 PC/ROM 存档作用域，先建立可逆备份，校验写入成功后才清除待办 (S05/S06)。"""
        if not self._ok:
            return _err("云盘子系统未就绪")
        if blocked := self._build_safety_error("解决存档冲突"):
            return blocked

        try:
            p = payload if isinstance(payload, dict) else {}
            game_id = str(p.get("game_id", "") or "").strip()
            choice = str(p.get("choice", "") or "").strip()
            root_choices = p.get("root_choices") if isinstance(p.get("root_choices"), dict) else None

            if not game_id or not choice:
                return _err("game_id and choice required")

            from cloud_save import CloudSyncEngine, SaveScanner
            from installed_games import find_by_game_id, load_installed_games

            scanner = SaveScanner()
            engine = CloudSyncEngine(self._session_mgr, self._tianyi, plugin_logger=decky.logger)

            game = find_by_game_id(game_id)
            if not game:
                # 兼容平台级冲突 key
                for row in load_installed_games():
                    if str(row.get("platform") or "").lower() == game_id.lower() and not row.get("rom_path"):
                        game = row
                        break

            if game:
                scope = await self._resolve_cloud_scope(game, scanner=scanner, restoring=True)
                if not scope.get("has_rule") or self._is_game_running_for_save(game, self._load_settings_dict().get("install_path", "")):
                    return _err("请先退出游戏，并确认存档仅属于此游戏")
                local_paths = scope.get("paths") or []
                install_dir = scope.get("install_dir", "")
                rom_path = scope.get("rom_path", "")
                cloud_id = str(scope.get("cloud_id") or game_id)
            else:
                return _err("无法确认存档归属，请先重新关联游戏")

            result = await engine.resolve_conflict(
                cloud_id,
                choice,
                local_paths,
                force=True,
                install_dir=install_dir,
                rom_path=rom_path,
                root_choices=root_choices,
            )
            decky.logger.info("cloud_save_resolve_conflict: %s (%s) -> %s resolved=%s", game_id, cloud_id, choice, result.get("resolved"))
            if result.get("status") != "ok":
                return _err(str(result.get("message") or "解决冲突失败"), data=result)

            return _ok({**result, "game_id": game_id, "cloud_id": cloud_id, "pending_cleared": bool(result.get("resolved"))})
        except Exception as e:
            decky.logger.error("cloud_save_resolve_conflict failed: %s", e)
            return _err(str(e))

    async def cloud_save_get_pending(self, payload=None) -> dict:
        """返回所有待确认冲突、待重传任务及可恢复本地冲突备份（包含时间、设备、文件数等摘要）(S05/S13)。"""
        try:
            from cloud_save import LocalIndex, SaveScanner, _scan_save_files_with_report, list_conflict_backups
            from installed_games import load_installed_games

            idx = LocalIndex()
            raw_confirms = idx.get_all_confirms()
            installed = {str(g.get("game_id") or ""): g for g in load_installed_games() if g.get("game_id")}
            scanner = SaveScanner()
            enriched_pending: dict[str, dict] = {}
            pending_list: list[dict] = []

            for gid, entry in raw_confirms.items():
                game = installed.get(gid)
                title = str((game or {}).get("title") or (game or {}).get("title_zh") or gid)
                platform = str((game or {}).get("platform") or ("pc" if game else "")).lower()
                state = idx.get_game_state(gid)
                local_count = len(entry.get("local_files") or [])
                local_ts = str(entry.get("local_timestamp") or "")
                local_summary = str(entry.get("local_summary") or "")
                if game:
                    try:
                        scope = await self._resolve_cloud_scope(game, scanner=scanner, restoring=False)
                        if scope.get("paths"):
                            rep = await asyncio.to_thread(
                                _scan_save_files_with_report,
                                scope["paths"],
                                saves_only=True,
                                install_dir=scope.get("install_dir", ""),
                                rom_path=scope.get("rom_path", ""),
                            )
                            local_count = max(local_count, int(rep.get("file_count", 0) or 0))
                            if rep.get("newest_timestamp"):
                                local_ts = rep["newest_timestamp"]
                            if rep.get("file_count"):
                                local_summary = f"{rep['file_count']} 个文件（{rep.get('total_bytes', 0)} B）"
                    except Exception:
                        pass

                item = {
                    **entry,
                    "game_id": gid,
                    "title": title,
                    "platform": platform,
                    "cloud_count": len(entry.get("cloud_files") or []),
                    "local_count": local_count,
                    "local_timestamp": local_ts,
                    "local_summary": local_summary or f"{local_count} 个文件",
                    "cloud_summary": str(entry.get("cloud_summary") or f"{len(entry.get('cloud_files') or [])} 个文件"),
                    "last_sync_at": state.get("last_sync_at", ""),
                }
                enriched_pending[gid] = item
                pending_list.append(item)

            pending_uploads_raw = idx.get_all_pending_uploads()
            pending_uploads: list[dict] = []
            for gid, pu in pending_uploads_raw.items():
                game = installed.get(gid)
                pending_uploads.append({
                    **pu,
                    "title": str((game or {}).get("title") or (game or {}).get("title_zh") or gid),
                    "platform": str((game or {}).get("platform") or ""),
                })

            return _ok({
                "pending": enriched_pending,
                "pending_list": pending_list,
                "default_game_id": pending_list[0]["game_id"] if pending_list else "",
                "pending_uploads": pending_uploads,
                "backups": list_conflict_backups(),
            })
        except Exception as e:
            decky.logger.error("cloud_save_get_pending failed: %s", e)
            return _err(str(e))

    async def cloud_save_backups_list(self, payload=None) -> dict:
        """列出冲突解决/批量恢复生成的本地可逆备份。"""
        try:
            from cloud_save import list_conflict_backups
            game_id = str(payload.get("game_id", "") if isinstance(payload, dict) else "").strip()
            return _ok({"backups": list_conflict_backups(game_id)})
        except Exception as e:
            return _err(str(e))

    async def cloud_save_backup_restore(self, payload=None) -> dict:
        """将冲突处理前保留的本地备份恢复回原始存档槽位。"""
        if blocked := self._build_safety_error("恢复云存档冲突备份"):
            return blocked
        try:
            from cloud_save import restore_conflict_backup
            backup_path = str(payload.get("backup_path", "") if isinstance(payload, dict) else "").strip()
            if not backup_path:
                return _err("backup_path required")
            from installed_games import load_installed_games
            def guard(ids):
                games = load_installed_games()
                for gid in ids:
                    matches = [g for g in games if g.get("game_id") == gid or g.get("platform") == gid]
                    if not matches:
                        raise ValueError("未能确认备份所属游戏，请先重新关联")
                    for game in matches:
                        if self._is_game_running_for_save(game, self._load_settings_dict().get("install_path", "")):
                            raise ValueError("请先退出游戏或模拟器")
            res = await asyncio.to_thread(restore_conflict_backup, backup_path, before_commit=guard)
            if res.get("status") != "ok":
                return _err(str(res.get("message") or "备份恢复失败"))
            return _ok(res)
        except Exception as e:
            return _err(str(e))

    async def sync_diag_report(self, payload=None) -> dict:
        """前端诊断上报：SteamClient 状态/事件注册/触发记录（写入 plugin.log）。"""
        import json as _json
        try:
            decky.logger.info("SYNC_DIAG: %s", _json.dumps(payload or {}, ensure_ascii=False))
        except Exception:
            decky.logger.info("SYNC_DIAG: %r", payload)
        return _ok({"ok": True})

    async def ping(self):
        return _ok({"ok": True, "http": self._http_ok, "rust": _core is not None})
