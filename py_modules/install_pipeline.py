"""NewFreedeck — 安装管道（文件匹配 / 类型检测 / ROM 导入）
模块化设计，方便后续按平台扩展。"""

import os
import re
from typing import Dict, Any, List, Optional, Tuple

# ── 归档扩展名 ─────────────────────────

ARCHIVE_EXTENSIONS = {
    ".7z", ".zip", ".rar", ".tar", ".gz", ".bz2", ".xz", ".iso",
    ".001", ".002", ".003",  # 分卷后缀（检测时看完整名）
    ".z01", ".z02", ".z03",  # split ZIP 分卷 (.z01-.z99)
}

# ── ROM 扩展名（按平台）────────────────

ROM_EXTENSIONS: Dict[str, set] = {
    "switch":  {".xci", ".nsp", ".nsz", ".xcz"},
    "ps1":     {".cue", ".chd", ".pbp", ".m3u", ".bin", ".iso", ".img"},
    "ps2":     {".iso", ".chd", ".cso", ".gz"},
    "ps3":     {".pkg", ".iso"},  # PS3 多为文件夹格式，单独处理
    "psp":     {".iso", ".cso", ".pbp"},
    "3ds":     {".3ds", ".cia", ".cci", ".cxi"},
    "gba":     {".gba", ".agb", ".gb", ".gbc"},
    "nds":     {".nds", ".ids"},
    "fc":      {".nes", ".fds", ".unf", ".unif"},
    "md":      {".md", ".bin", ".gen", ".smd", ".32x"},
}

# ── 平台别名归一化 ─────────────────────

PLATFORM_ALIASES: Dict[str, str] = {
    "ns": "switch",
    "nes": "fc",
    "famicom": "fc",
    "snes": "sfc",
    "megadrive": "md",
    "genesis": "md",
    "gameboy": "gb",
    "gameboyadvance": "gba",
    "nintendods": "nds",
    "psx": "ps1",
    "playstation": "ps1",
    "playstation2": "ps2",
    "playstation3": "ps3",
    "playstationportable": "psp",
}


def normalize_platform(platform: str) -> str:
    """归一化平台名。ns→switch, nes→fc 等。"""
    p = str(platform or "").strip().lower()
    return PLATFORM_ALIASES.get(p, p)


# ── 平台是否为文件夹分发 ─────────────────

FOLDER_BASED_PLATFORMS = {"ps3"}

# ── ShareFile 兼容 ─────────────────────
# 天翼云盘返回 dataclass 对象，不是 dict。统一用此函数读取属性。

def _fget(file_obj, key: str, default=None):
    """兼容 dict 和 dataclass 的属性读取。"""
    if isinstance(file_obj, dict):
        return file_obj.get(key, default)
    return getattr(file_obj, key, default)


# ── 检测函数 ───────────────────────────

def file_type(filename: str, platform: str = "") -> str:
    """判断文件类型：archive | rom | unknown"""
    name = str(filename or "").strip().lower()
    if not name:
        return "unknown"

    # 分卷包
    if re.search(r"\.(?:7z|zip|rar)\.[\d]{2,4}$", name):
        return "archive"
    if re.search(r"\.part[\d]+\.(?:rar|7z|zip)$", name):
        return "archive"
    if re.search(r"\.r[\d]{2,4}$", name):
        return "archive"
    if re.search(r"\.z[\d]{2,4}$", name):
        return "archive"
    if re.search(r"\.\d{3,4}$", name):
        return "archive"

    # ROM 优先（歧义格式 .iso .bin 等先按 ROM 处理）
    _, ext = os.path.splitext(name)
    platform_norm = normalize_platform(platform)
    exts = ROM_EXTENSIONS.get(platform_norm, set())
    if ext in exts:
        return "rom"

    # 常规归档
    if ext in ARCHIVE_EXTENSIONS:
        return "archive"

    return "unknown"


def is_archive(filename: str) -> bool:
    return file_type(filename) == "archive"


def is_rom(filename: str, platform: str = "") -> bool:
    return file_type(filename, platform) == "rom"


def needs_extraction(filename: str, platform: str = "") -> bool:
    """是否需要解压。

    规则：
    - 纯归档 (.7z .zip .rar .tar .gz .bz2 .xz) → 需要解压
    - 分卷包 (.001 .part1 .r01) → 需要解压
    - ROM 格式 (.xci .nsp .gba .nes 等) → 跳过
    - 歧义格式 (.iso .bin .chd)：如果当前平台把它当 ROM 格式 → 跳过
    """
    if is_rom(filename, platform):
        return False
    return is_archive(filename)


# ── 文件名匹配 ─────────────────────────

def _strip_known_ext(name: str) -> str:
    """仅剥离已知归档、ROM、文档及可执行扩展名，保留版本号中的小数点。"""
    base = name
    for _ in range(2):
        stem, ext = os.path.splitext(base)
        if ext and (ext in _KNOWN_STRIP_EXTENSIONS or _SPLIT_EXT_RE.fullmatch(ext)):
            base = stem
        else:
            break
    return base


def _normalize(name: str) -> str:
    """归一化文件名用于匹配。"""
    n = str(name or "").strip().lower()
    n = re.sub(r"\s+", " ", n)
    n = re.sub(r"[/｜|\\]+", " ", n)
    return _strip_known_ext(n).strip()


def _collect_split_archive_parts(
    base: str,
    filename: str,
    files: List[Dict[str, Any]],
) -> List[Dict[str, Any]]:
    """给定分卷基础名和原始文件名，收集同一分卷包的所有文件。

    支持的格式：
      - .z01/.z02 → 主文件 base.zip + 分卷 base.z01/.z02/...
      - .7z.001/.rar.001 → 主文件 base + 分卷 base.001/.002/...
      - .part1.rar/.part2.rar → 主文件 base.rar + 分卷 base.partN.rar
      - .r01/.r02 → 主文件 base.rar + 分卷 base.rNN
      - .001/.002 → 无扩展名分卷，主文件 base + 分卷 base.001/...
    """
    name = str(filename or "").lower()
    escaped = re.escape(base)

    if re.search(r'\.z\d{2,4}$', name):
        # split ZIP: base.zip + base.z01 + base.z02 + ...
        pat = re.compile(r'^' + escaped + r'\.(zip|z\d{2,4})$', re.I)
    elif re.search(r'\.(?:7z|zip|rar|iso|gz|bz2|xz)\.\d{2,4}$', name):
        # .7z.001 / .rar.005 等：主文件 base(.7z) + 分卷 base.001/.002/...
        pat = re.compile(r'^' + escaped + r'(\.\d{2,4})?$', re.I)
    elif re.search(r'\.part\d+\.(?:rar|7z|zip)$', name):
        # .part1.rar 等：主文件 base.rar + 分卷 base.partN.rar
        pat = re.compile(r'^' + escaped + r'\.(part\d+\.(?:rar|7z|zip)|rar|7z|zip)$', re.I)
    elif re.search(r'\.r\d{2,4}$', name):
        # .r01 等：主文件 base.rar + 分卷 base.rNN
        pat = re.compile(r'^' + escaped + r'\.(r\d{2,4}|rar)$', re.I)
    elif re.search(r'\.\d{3,4}$', name):
        # .001 等：无扩展名分卷
        pat = re.compile(r'^' + escaped + r'(\.\d{3,4})?$', re.I)
    else:
        return []

    result = []
    for f in files:
        fname = _fget(f, "name", _fget(f, "file_name", ""))
        if pat.match(str(fname)):
            result.append(f)
    return result


_DOCUMENT_EXTENSIONS = {".txt", ".docx", ".pdf", ".url", ".html", ".nfo", ".jpg", ".png", ".md"}
_KNOWN_STRIP_EXTENSIONS = (
    ARCHIVE_EXTENSIONS
    | {ext for exts in ROM_EXTENSIONS.values() for ext in exts}
    | _DOCUMENT_EXTENSIONS
    | {".exe", ".appimage", ".bat", ".cmd", ".sh", ".msi", ".dmg", ".lnk"}
)
_SPLIT_EXT_RE = re.compile(r"\.(?:[zr]\d{2}|\d{3})")
_MATCH_WORDS = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]+")


def _openpath_hints(openpath: str) -> Tuple[str, str]:
    parts = [p.strip() for p in re.split(r"[/\\]+", openpath or "") if p.strip() not in ("", ".", "..")]
    if not parts:
        return "", ""
    stem = os.path.splitext(parts[-1])[0].strip()
    dir_hint = parts[0] if len(parts) > 1 else ""
    return dir_hint, stem


def _archive_family(name: str) -> str:
    """同组分卷使用主文件名作键，主文件先出现时也能找到所有分卷。"""
    name = name.lower()
    base = _split_archive_base(name)
    if not base:
        return name
    suffix = name[len(base):]
    if suffix.startswith(".part"):
        return base + os.path.splitext(name)[1]
    if suffix.startswith(".z"):
        return base + ".zip"
    if suffix.startswith(".r"):
        return base + ".rar"
    return base


def match_files(
    target_name: str,
    files: List[Dict[str, Any]],
    platform: str = "",
    openpath: str = "",
) -> List[Dict[str, Any]]:
    """按文件名、标题分段和启动路径匹配，返回同组的所有分卷。"""
    target = str(target_name or "").strip()
    dir_hint, exe_stem = _openpath_hints(openpath)
    hints = [h for h in (dir_hint, exe_stem) if h]
    non_dirs = [f for f in files if not _fget(f, "is_directory")]
    if not non_dirs:
        return []

    def filename(f):
        return str(_fget(f, "name", "") or _fget(f, "file_name", "") or "")

    if normalize_platform(platform) not in ROM_EXTENSIONS and any(
        is_archive(filename(f)) or _split_archive_base(filename(f)) for f in non_dirs
    ):
        non_dirs = [f for f in non_dirs if os.path.splitext(filename(f))[1].lower() not in _DOCUMENT_EXTENSIONS]

    # 先按目录和主文件名分组，避免同名分卷跨游戏目录合并。
    groups = {}
    for f in non_dirs:
        parent = os.path.dirname(str(_fget(f, "path", "") or "").replace("\\", "/"))
        key = (parent, _archive_family(filename(f)))
        groups.setdefault(key, []).append(f)
    if len(groups) == 1:
        return next(iter(groups.values()))

    # 精确文件名优先，尤其是 ROM 译版和多盘游戏。
    for group in groups.values():
        if any(filename(f).lower() == target.lower() for f in group):
            return group

    candidates = [_normalize(_archive_family(t.strip())) for t in re.split(r"[/\\｜|]+", target)]
    candidates.extend(_normalize(h) for h in hints)
    best_score, best_group = 0.3, []
    for candidate in dict.fromkeys(filter(None, candidates)):
        words = set(_MATCH_WORDS.findall(candidate))
        for (_, family), group in groups.items():
            stem = _normalize(family)
            if not stem:
                continue
            if stem == candidate:
                return group
            file_words = set(_MATCH_WORDS.findall(stem))
            score = len(words & file_words) / max(1, len(words | file_words))
            if candidate in stem or stem in candidate:
                score = max(score, min(len(candidate), len(stem)) / max(len(candidate), len(stem)))
            if score > best_score:
                best_score, best_group = score, group
    return best_group


def _split_archive_base(filename: str) -> str:
    """检测分卷压缩包，返回基础名（不含分卷后缀）。

    匹配模式:
      game.7z.001 / game.7z.002 → "game.7z"
      game.part1.rar / game.part2.rar → "game"
      game.zip.001 → "game.zip"
      game.001 / game.002 → "game"
      game.z01 / game.z02 → "game"          ← split ZIP (.z01-.z99)
      game.7z.001 → "game.7z"

    如果不是分卷包，返回空字符串。
    """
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
    if m and not re.search(r"\.v\d+$", m.group(1), re.I):
        return m.group(1)
    # 模式 5: .z01, .z02 ... (split ZIP 分卷，主文件为 base.zip)
    m = re.match(r"^(.+)\.z(\d{2,4})$", name, re.I)
    if m:
        return m.group(1)
    return ""


# ── 文件夹匹配（PS3 等）─────────────────

def match_folder(
    target_name: str,
    files: List[Dict[str, Any]],
    openpath: str = "",
) -> Optional[Dict[str, Any]]:
    """优先匹配启动目录，再尝试文件名或中英文标题。"""
    dirs = [f for f in files if _fget(f, "is_directory")]
    if not dirs:
        return None
    dir_hint, exe_stem = _openpath_hints(openpath)
    raw_names = (
        ([dir_hint] if dir_hint else [])
        + [part.strip() for part in re.split(r"[/\\｜|]+", target_name or "") if part.strip()]
        + ([exe_stem] if exe_stem else [])
    )
    names = list(dict.fromkeys(raw_names))

    # 1. 精确不区分大小写匹配
    for name in names:
        low = name.lower()
        for d in dirs:
            if str(_fget(d, "name", "")).strip().lower() == low:
                return d

    # 2. 归一化精确匹配
    for name in names:
        target = _normalize(name)
        if not target:
            continue
        for d in dirs:
            if _normalize(_fget(d, "name", "")) == target:
                return d

    # 3. 评分最优匹配（要求子串或有效词交集，防止单字符或弱子串误命中）
    best_score = 0.3
    best_dir = None
    for idx, name in enumerate(names):
        target = _normalize(name)
        if not target:
            continue
        twords = set(_MATCH_WORDS.findall(target))
        for d in dirs:
            dnorm = _normalize(_fget(d, "name", ""))
            if not dnorm:
                continue
            dwords = set(_MATCH_WORDS.findall(dnorm))
            score = len(twords & dwords) / max(1, len(twords | dwords))
            if min(len(target), len(dnorm)) >= 2 and (target in dnorm or dnorm in target):
                score = max(score, min(len(target), len(dnorm)) / max(len(target), len(dnorm)))
            # 略微偏向靠前的候选名（目录提示/原标题优先于 exe 兜底）
            rank_bonus = (len(names) - idx) * 1e-4
            if score > 0.3 and (score + rank_bonus) > best_score:
                best_score = score + rank_bonus
                best_dir = d
    return best_dir


# ── 游戏分类 ───────────────────────────

def classify_game(game_id: str, platform: str, file_name: str) -> str:
    """分类游戏安装类型：pc | emulator_tool | emulator_rom"""
    gid = str(game_id or "").strip().lower()
    plat = normalize_platform(platform)

    if gid.endswith("_emulator"):
        return "emulator_tool"

    if plat in ROM_EXTENSIONS:
        return "emulator_rom"

    return "pc"


# ── ROM 导入快捷方式构建 ────────────────

def build_rom_launch_args(platform: str, rom_path: str) -> str:
    """根据平台构建模拟器启动参数。"""
    from emulator_adapters import get_adapter
    platform = normalize_platform(platform)
    adapter = get_adapter(platform)
    if any(c in rom_path for c in ('\x00', '\n', '\r')):
        raise ValueError('ROM 路径包含不支持的换行或空字符')
    # Templates use double quotes. Escape shell expansion and embedded quotes.
    rom_path = rom_path.replace('\\', '\\\\').replace('"', '\\"').replace('$', '\\$').replace('`', '\\`')
    if adapter and adapter.launch_args:
        return adapter.launch_args.replace("{rom}", rom_path)
    return f'"{rom_path}"'


def emulator_launch_options(platform: str, executable: str, rom_path: str = '') -> str:
    """Use the same portable configuration for emulator UI and game shortcuts."""
    import shlex
    root = os.path.dirname(executable)
    args = build_rom_launch_args(platform, rom_path) if rom_path else ''
    if platform == 'psp':
        args = '--memstick=' + shlex.quote(os.path.join(root, 'memstick')) + (' ' + args if args else '')
    if platform in ('ps3', 'fc', 'md'):
        args = 'env XDG_CONFIG_HOME=' + shlex.quote(os.path.join(root, 'config')) + ' %command%' + (' ' + args if args else '')
    return args


def find_emulator_appimage(platform: str, install_base: Optional[str] = None) -> Optional[str]:
    """Only inspect the requested platform. Never fall back to another emulator."""
    import json
    from emulator_manager import EmulatorManager
    home = os.environ.get("DECKY_USER_HOME", os.path.expanduser("~"))
    state_dir = os.path.join(home, ".local", "share", "NewFreedeck")
    if install_base is None:
        try:
            with open(os.path.join(state_dir, "settings.json")) as file:
                install_base = json.load(file).get("install_path")
        except (OSError, ValueError): pass
    return EmulatorManager(install_base or os.path.join(home, "FreedeckGames"), state_dir).executable(normalize_platform(platform))


class BoundedOutputTail:
    """有界输出环形缓冲：仅保留最近行，防止大量 7zz 报错日志阻塞内存 (D03)。"""

    def __init__(self, *, max_lines: int = 120, max_chars: int = 16384):
        self._max_lines = max(1, int(max_lines))
        self._max_chars = max(256, int(max_chars))
        self._chunks: List[str] = []
        self._total_chars = 0

    def append(self, text: str) -> None:
        if not text:
            return
        self._chunks.append(text)
        self._total_chars += len(text)
        if self._total_chars > self._max_chars * 2:
            joined = "".join(self._chunks)[-self._max_chars:]
            self._chunks = [joined]
            self._total_chars = len(joined)

    def text(self) -> str:
        joined = "".join(self._chunks)
        if len(joined) > self._max_chars:
            joined = joined[-self._max_chars:]
        lines = joined.splitlines()
        if len(lines) > self._max_lines:
            lines = lines[-self._max_lines:]
        return "\n".join(lines)


_FIRST_FILE_PATTERNS = (
    re.compile(r"(?im)(?:data\s+error|crc\s+failed|checksum\s+error|headers?\s+error|cannot\s+open(?:\s+file)?)\s*(?:in\s+encrypted\s+file)?\s*[:：]\s*(.+?)\s*$"),
    re.compile(r"(?im)ERROR:\s*(?:CRC Failed|Data Error[^:]*)\s*[:：]\s*(.+?)\s*$"),
    re.compile(r"(?im)Extracting\s+(.+?)\s+Data\s+Error\b"),
)


def extract_first_failed_file(output_text: str) -> str:
    """从 7zz/归档日志中提取首个失败成员文件名或分卷名 (D04)。"""
    text = str(output_text or "")
    for pat in _FIRST_FILE_PATTERNS:
        m = pat.search(text)
        if m:
            candidate = str(m.group(1) or "").strip().strip("'\"")
            if candidate:
                return candidate
    m_vol = re.search(r"(?im)(?:Missing|Cannot\s+find|Can(?:'|not)\s+open)\s+volume\s*[:：]?\s*([^\r\n]+)", text)
    if m_vol:
        return str(m_vol.group(1) or "").strip().strip("'\"")
    return ""


def classify_extract_error(
    output_text: str,
    returncode: int,
    archive_path: str = "",
    *,
    free_bytes: Optional[int] = None,
    stalled: bool = False,
    cancelled: bool = False,
) -> Dict[str, Any]:
    """区分损坏数据、缺卷、密码错误、空间不足、无进展与用户取消，避免盲试密码 (D03/D04)。"""
    pkg_name = os.path.basename(archive_path) if archive_path else ""
    text = str(output_text or "")
    low = text.lower()
    failed_file = extract_first_failed_file(text)

    if cancelled:
        return {
            "category": "cancelled",
            "message": f"解压已安全取消（{pkg_name}）" if pkg_name else "解压已安全取消",
            "first_failed_file": failed_file,
            "retry_passwords": False,
        }
    if stalled:
        return {
            "category": "stalled",
            "message": f"解压长时间无进展，已中止并回收子进程（{pkg_name}）" if pkg_name else "解压长时间无进展，已中止并回收子进程",
            "first_failed_file": failed_file,
            "retry_passwords": False,
        }
    if (
        "no space left on device" in low
        or "not enough space" in low
        or "disk full" in low
        or "there is not enough space on the disk" in low
        or (free_bytes is not None and int(free_bytes) <= 0)
    ):
        return {
            "category": "disk_full",
            "message": f"目标磁盘空间不足，无法继续解压（{pkg_name}）" if pkg_name else "目标磁盘空间不足，无法继续解压",
            "first_failed_file": failed_file,
            "retry_passwords": False,
        }
    if (
        "missing volume" in low
        or "cannot find volume" in low
        or "can not open the file as archive" in low
        or "cannot open the file as archive" in low
        or "unexpected end of archive" in low
        or "unexpected end of data" in low
    ):
        hint = f"（缺少或损坏分卷：{failed_file}）" if failed_file else (f"（{pkg_name}）" if pkg_name else "")
        return {
            "category": "missing_volume",
            "message": f"分卷缺失或归档头损坏，请补下或校验安装包{hint}",
            "first_failed_file": failed_file or pkg_name,
            "retry_passwords": False,
        }
    # 区分"错密码导致的 Wrong password" vs "非加密/纯单个成员 CRC Data Error"
    if "wrong password" in low or "can not open encrypted archive" in low:
        return {
            "category": "wrong_password",
            "message": f"压缩包解压密码错误或缺失，请核对游戏备注（{pkg_name}）" if pkg_name else "压缩包解压密码错误或缺失",
            "first_failed_file": failed_file,
            "retry_passwords": True,
        }
    if "data error" in low or "crc failed" in low or "sub items errors" in low or "headers error" in low:
        target = failed_file or pkg_name
        return {
            "category": "corrupt_data",
            "message": f"文件校验失败或压缩包损坏（{target}），请校验安装包、替换包或重下对应分卷",
            "first_failed_file": target,
            "retry_passwords": False,
        }
    return {
        "category": "extract_failed",
        "message": f"解压失败（退出码 {returncode}" + (f"，{pkg_name}）" if pkg_name else "）"),
        "first_failed_file": failed_file or pkg_name,
        "retry_passwords": False,
    }


def compute_multi_archive_progress(
    archive_sizes: List[int],
    current_index: int,
    current_pct: float,
    previous_overall_pct: float = 0.0,
) -> float:
    """按全部分卷/压缩包已知体积加权汇总单调进度；未知体积时均权计算 (D16)。"""
    count = len(archive_sizes)
    if count <= 0:
        return min(99.0, max(float(previous_overall_pct or 0.0), float(current_pct or 0.0)))
    idx = max(0, min(count - 1, int(current_index)))
    pct = max(0.0, min(100.0, float(current_pct or 0.0)))
    weights = [max(0, int(s or 0)) for s in archive_sizes]
    if any(w <= 0 for w in weights):
        weights = [1] * count
    total_w = sum(weights)
    completed_w = sum(weights[:idx]) + weights[idx] * (pct / 100.0)
    overall = round(min(99.0, completed_w * 100.0 / max(1, total_w)), 1)
    return max(float(previous_overall_pct or 0.0), overall)
