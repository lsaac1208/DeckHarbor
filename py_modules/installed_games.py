"""已安装游戏索引（installed_games.json 持久化 + 迁移 + callable 逻辑）。"""

from __future__ import annotations

import logging
import os
import shlex
import shutil
import time
from typing import Optional

_LOGGER = logging.getLogger("NewFreedeck")


# ═══════════════════════════════════════════════
# JSON 持久化
# ═══════════════════════════════════════════════

def _json_path() -> str:
    home = os.environ.get("DECKY_USER_HOME", os.path.expanduser("~"))
    return os.path.join(home, ".local", "share", "NewFreedeck", "installed_games.json")


def installed_games_stamp() -> tuple[str, int, int, int] | None:
    path = _json_path()
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return path, stat.st_mtime_ns, stat.st_ino, stat.st_size


def load_installed_games() -> list[dict]:
    """读取 installed_games.json，返回游戏列表（不含 _migrated 标记）。"""
    path = _json_path()
    if not os.path.isfile(path):
        return []
    try:
        import json as _json
        with open(path, "r", encoding="utf-8") as f:
            data = _json.load(f)
        return [g for g in data if isinstance(g, dict) and not g.get("_migrated")]
    except Exception:
        return []


def save_installed_games(games: list[dict]):
    """写入 installed_games.json。"""
    import json as _json
    path = _json_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    from library_state import atomic_json
    from pathlib import Path
    atomic_json(Path(path), games)


def is_migrated() -> bool:
    """检查是否已完成首次迁移。

    修正：正式条目（add_installed_game 写入）没有 _migrated 标记，
    原实现导致永远 False、每次 list 都走迁移分支、JSON 旧记录被无视。
    改为：JSON 中存在任何有效游戏记录即视为已迁移。
    """
    path = _json_path()
    if not os.path.isfile(path):
        return False
    try:
        import json as _json
        with open(path, "r", encoding="utf-8") as f:
            data = _json.load(f)
        return isinstance(data, list)
    except Exception:
        return False


def add_installed_game(game: dict):
    """添加一个已安装游戏到 JSON（去重，并保留手工编辑/封面覆盖与托管标记 M2）。"""
    import datetime as _dt
    # 兼容前端渲染：预览页读 game.title，但下载写入的是 title_zh/title_en
    game = dict(game)
    manual_edit = bool(game.pop("_manual_edit", False))
    if not game.get("title") and (game.get("title_zh") or game.get("title_en")):
        game["title"] = game.get("title_zh") or game.get("title_en") or ""
    games = load_installed_games()
    existing = {g.get("game_id"): i for i, g in enumerate(games)}
    game["installed_at"] = _dt.datetime.now().isoformat()
    if game.get("game_id") in existing:
        old = games[existing[game["game_id"]]]
        merged = {**old, **game}
        merged["installed_at"] = old.get("installed_at") or game["installed_at"]
        overrides = set(old.get("manual_overrides") or []) | set(game.get("manual_overrides") or [])
        if overrides:
            merged["manual_overrides"] = sorted(overrides)
        if not manual_edit:
            if "title" in overrides and old.get("title"):
                merged["title"] = old["title"]
                if old.get("title_zh"):
                    merged["title_zh"] = old["title_zh"]
            if ("cover_url" in overrides or old.get("manual_cover")) and old.get("cover_url"):
                merged["cover_url"] = old["cover_url"]
                merged["manual_cover"] = True
            if old.get("managed_files") is False and "managed_files" not in game:
                merged["managed_files"] = False
        games[existing[game["game_id"]]] = merged
    else:
        games.append(game)
    save_installed_games(games)


def remove_installed_game(game_id: str) -> bool:
    """从 JSON 中移除一个游戏。"""
    games = load_installed_games()
    new_games = [g for g in games if g.get("game_id") != game_id]
    if len(new_games) == len(games):
        return False
    save_installed_games(new_games)
    return True


_REMOVABLE_MOUNT_PREFIXES = ("/run/media", "/media")


def _is_mountpoint(path: str) -> bool:
    try:
        return bool(path) and os.path.ismount(path)
    except OSError:
        return False


def _detect_mount_root(path: str) -> str:
    raw = str(path or "").strip().strip('"').strip("'")
    if not raw or not os.path.isabs(raw):
        return ""
    norm = os.path.normpath(raw)
    for prefix in _REMOVABLE_MOUNT_PREFIXES:
        if norm == prefix or norm.startswith(prefix + "/"):
            parts = norm[len(prefix) + 1:].split("/")
            if prefix == "/run/media" and len(parts) >= 2:
                two = os.path.join(prefix, parts[0], parts[1])
                one = os.path.join(prefix, parts[0])
                # SteamOS udev uses /run/media/<dev>; udisks2 uses /run/media/<user>/<label>
                if _is_mountpoint(one) and not _is_mountpoint(two):
                    return one
                if parts[0].startswith(("mmcblk", "nvme", "sd", "vd")):
                    return one
                return two
            if parts and parts[0]:
                return os.path.join(prefix, parts[0])
            return prefix
    return ""


def _storage_mount_offline(game: dict) -> tuple[bool, str]:
    mount_root = str(game.get("mount_root") or "").strip()
    candidates = [
        str(game.get("rom_path") or "").strip(),
        _clean_exe_token(str(game.get("steam_exe") or "")),
        str(game.get("install_dir") or "").strip(),
    ]
    roots: list[str] = []
    if mount_root:
        roots.append(os.path.normpath(mount_root))
    for item in candidates:
        detected = _detect_mount_root(item)
        if detected and detected not in roots:
            roots.append(detected)
    for root in roots:
        if not os.path.isdir(root):
            return True, f"外置存储未挂载: {root}"
        if root.startswith(_REMOVABLE_MOUNT_PREFIXES) and not _is_mountpoint(root):
            try:
                with os.scandir(root) as entries:
                    has_entries = any(entries)
            except OSError:
                has_entries = False
            if not has_entries:
                return True, f"外置存储未挂载: {root}"
    return False, ""


def _clean_exe_token(raw_exe: str) -> str:
    raw = str(raw_exe or "").strip()
    if not raw:
        return ""
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ('"', "'"):
        raw = raw[1:-1].strip()
    elif os.path.isabs(raw) or raw.startswith("~"):
        # steam_exe 在 installed_games.json 中常为含空格未加引号的绝对路径，不可按空格截断
        return os.path.expanduser(raw)
    else:
        try:
            parts = shlex.split(raw)
            if parts:
                raw = parts[0]
        except ValueError:
            raw = raw.strip('"').strip("'").strip()
    return os.path.expanduser(raw) if raw else ""


def _exe_exists(clean_exe: str) -> bool:
    if not clean_exe:
        return False
    if os.path.isabs(clean_exe):
        if os.path.isfile(clean_exe):
            return True
        if os.uname().sysname == "Darwin" and clean_exe.endswith(".app") and os.path.isdir(clean_exe):
            return True
        return False
    return shutil.which(clean_exe) is not None


def _compute_dir_size_bytes(path: str) -> int:
    if not path or os.path.islink(path) or not os.path.isdir(path):
        return 0
    total = 0
    for root, _, names in os.walk(path):
        for name in names:
            fp = os.path.join(root, name)
            try:
                st = os.lstat(fp)
            except OSError:
                continue
            if os.path.stat.S_ISREG(st.st_mode):
                total += int(st.st_size)
    return total


def evaluate_game_availability(
    game: dict,
    *,
    emulator_info: dict | None = None,
) -> dict:
    """统一评估已安装游戏或模拟器 ROM 的真实可用状态 (L09)。"""
    offline, offline_reason = _storage_mount_offline(game)
    if offline:
        return {
            "available": False,
            "availability_status": "offline",
            "availability_reason": offline_reason,
            "can_relocate": False,
        }

    install_dir = str(game.get("install_dir") or "").strip()
    rom_path = str(game.get("rom_path") or "").strip()
    steam_exe = str(game.get("steam_exe") or "").strip()
    game_type = str(game.get("game_type") or "").strip().lower()
    game_id = str(game.get("game_id") or "").strip()
    clean_exe = _clean_exe_token(steam_exe)

    is_emu_tool = game_id.endswith("_emulator") or game_type in ("emulator_tool", "emulator")
    is_rom = (not is_emu_tool) and (bool(rom_path) or game_type == "emulator_rom")
    platform = str(game.get("platform") or "").strip().lower()

    if is_emu_tool:
        if clean_exe and not _exe_exists(clean_exe):
            return {
                "available": False,
                "availability_status": "missing_exe",
                "availability_reason": f"模拟器主程序缺失: {os.path.basename(clean_exe)}",
                "can_relocate": True,
            }
        if not install_dir or not os.path.isdir(install_dir):
            return {
                "available": False,
                "availability_status": "missing_dir",
                "availability_reason": f"模拟器目录不存在{': ' + install_dir if install_dir else ''}",
                "can_relocate": True,
            }
        try:
            with os.scandir(install_dir) as entries:
                if not any(entries):
                    return {
                        "available": False,
                        "availability_status": "missing_dir",
                        "availability_reason": "模拟器目录为空",
                        "can_relocate": True,
                    }
        except OSError:
            return {
                "available": False,
                "availability_status": "missing_dir",
                "availability_reason": "无法读取模拟器目录",
                "can_relocate": True,
            }
        return {
            "available": True,
            "availability_status": "available",
            "availability_reason": "",
            "can_relocate": False,
        }

    if is_rom:
        if rom_path:
            rom_ok = os.path.isfile(rom_path)
            if not rom_ok and platform == "ps3" and install_dir and os.path.isdir(install_dir):
                # 兼容 PS3 ISO 已就地解包为 PS3_GAME/USRDIR/EBOOT.BIN 的既有记录
                direct_eboot = os.path.join(install_dir, "PS3_GAME", "USRDIR", "EBOOT.BIN")
                if os.path.isfile(direct_eboot):
                    rom_ok = True
                else:
                    try:
                        with os.scandir(install_dir) as entries:
                            for entry in entries:
                                if entry.is_dir(follow_symlinks=False):
                                    nested = os.path.join(entry.path, "PS3_GAME", "USRDIR", "EBOOT.BIN")
                                    if os.path.isfile(nested):
                                        rom_ok = True
                                        break
                    except OSError:
                        pass
            if not rom_ok:
                name = os.path.basename(rom_path)
                return {
                    "available": False,
                    "availability_status": "missing_rom",
                    "availability_reason": f"ROM 文件不存在{': ' + name if name else ''}",
                    "can_relocate": True,
                }
        else:
            # 早期 pre-0.5.3 记录仅存 install_dir，未落盘 rom_path
            if not install_dir or not os.path.isdir(install_dir):
                return {
                    "available": False,
                    "availability_status": "missing_dir",
                    "availability_reason": f"游戏目录不存在{': ' + install_dir if install_dir else ''}",
                    "can_relocate": True,
                }
            try:
                with os.scandir(install_dir) as entries:
                    if not any(entries):
                        return {
                            "available": False,
                            "availability_status": "missing_dir",
                            "availability_reason": "游戏目录为空",
                            "can_relocate": True,
                        }
            except OSError:
                return {
                    "available": False,
                    "availability_status": "missing_dir",
                    "availability_reason": "无法读取游戏目录",
                    "can_relocate": True,
                }
        if emulator_info is not None:
            emu_exe = _clean_exe_token(str(emulator_info.get("executable") or ""))
            if emulator_info.get("installed") is False:
                if not clean_exe or not _exe_exists(clean_exe) or os.path.basename(clean_exe).lower() == "flatpak":
                    return {
                        "available": False,
                        "availability_status": "missing_emulator",
                        "availability_reason": "关联模拟器缺失或未安装",
                        "can_relocate": False,
                    }
            elif clean_exe and not _exe_exists(clean_exe):
                return {
                    "available": False,
                    "availability_status": "emulator_mismatch",
                    "availability_reason": f"模拟器位置已改变或启动文件失效: {os.path.basename(clean_exe)}",
                    "can_relocate": True,
                }
            elif clean_exe and emu_exe and _normalize_shortcut_path(clean_exe) != _normalize_shortcut_path(emu_exe):
                return {
                    "available": False,
                    "availability_status": "emulator_mismatch",
                    "availability_reason": "模拟器位置已改变，请在模拟器中心或库内重新关联",
                    "can_relocate": True,
                }
        elif clean_exe and not _exe_exists(clean_exe):
            return {
                "available": False,
                "availability_status": "missing_exe",
                "availability_reason": f"模拟器启动文件缺失: {os.path.basename(clean_exe)}",
                "can_relocate": True,
            }
        if install_dir and not os.path.isdir(install_dir):
            return {
                "available": False,
                "availability_status": "missing_dir",
                "availability_reason": f"游戏目录不存在: {install_dir}",
                "can_relocate": True,
            }
        return {
            "available": True,
            "availability_status": "available",
            "availability_reason": "",
            "can_relocate": False,
        }

    # PC / Standalone game
    if not install_dir or not os.path.isdir(install_dir):
        return {
            "available": False,
            "availability_status": "missing_dir",
            "availability_reason": f"安装目录不存在{': ' + install_dir if install_dir else ''}",
            "can_relocate": True,
        }
    try:
        with os.scandir(install_dir) as entries:
            if not any(entries):
                return {
                    "available": False,
                    "availability_status": "missing_dir",
                    "availability_reason": "安装目录为空",
                    "can_relocate": True,
                }
    except OSError:
        return {
            "available": False,
            "availability_status": "missing_dir",
            "availability_reason": "无法读取安装目录",
            "can_relocate": True,
        }
    if clean_exe and not _exe_exists(clean_exe):
        return {
            "available": False,
            "availability_status": "missing_exe",
            "availability_reason": f"主可执行文件不存在: {os.path.basename(clean_exe)}",
            "can_relocate": True,
        }
    return {
        "available": True,
        "availability_status": "available",
        "availability_reason": "",
        "can_relocate": False,
    }


def relocate_installed_game(game_id: str, new_path: str) -> dict:
    """重新定位已移动或丢失主文件/ROM 的游戏并同步更新 Steam 快捷方式 (L09)。"""
    gid = str(game_id or "").strip()
    raw_target = str(new_path or "").strip()
    if not gid or not raw_target:
        return {"ok": False, "error": "请提供 game_id 和新的有效文件路径"}
    target = os.path.realpath(os.path.expanduser(raw_target))
    if not os.path.isabs(target) or not os.path.isfile(target):
        return {"ok": False, "error": f"目标文件不存在: {raw_target}"}

    games = load_installed_games()
    idx = next((i for i, g in enumerate(games) if str(g.get("game_id") or "") == gid), -1)
    if idx < 0:
        return {"ok": False, "error": "游戏记录不存在"}

    record = dict(games[idx])
    is_rom = bool(record.get("rom_path")) or str(record.get("game_type") or "").lower() == "emulator_rom"
    parent_dir = os.path.dirname(target)
    if is_rom:
        record["rom_path"] = target
        record["install_dir"] = parent_dir
        try:
            record["install_size_bytes"] = int(os.stat(target).st_size)
        except OSError:
            pass
    else:
        record["steam_exe"] = target
        record["start_dir"] = parent_dir
        old_dir = str(record.get("install_dir") or "").strip()
        try:
            inside_old = bool(old_dir and os.path.isdir(old_dir) and os.path.commonpath([os.path.realpath(old_dir), target]) == os.path.realpath(old_dir))
        except ValueError:
            inside_old = False
        if not inside_old or not old_dir or not os.path.isdir(old_dir):
            record["install_dir"] = parent_dir
        record["install_size_bytes"] = _compute_dir_size_bytes(record["install_dir"])
    detected_mount = _detect_mount_root(target)
    if detected_mount:
        record["mount_root"] = detected_mount
    elif "mount_root" in record:
        record.pop("mount_root", None)

    availability = evaluate_game_availability(record)
    record.update(availability)
    games[idx] = record
    save_installed_games(games)

    appid = _normalize_runtime_appid(record.get("steam_appid", 0))
    if appid and not is_rom:
        try:
            from vdf import binary_load
            from steam_shortcuts import find_active_steam_user_dir, write_shortcuts

            user_info = find_active_steam_user_dir(strict=False)
            user_dir = str(user_info.get("user_dir") or "")
            sc_path = os.path.join(user_dir, "config", "shortcuts.vdf") if user_dir else ""
            if sc_path and os.path.isfile(sc_path):
                with open(sc_path, "rb") as fh:
                    vdf_data = binary_load(fh, raise_on_remaining=True)
                for _k, sc in (vdf_data.get("shortcuts") or {}).items():
                    if isinstance(sc, dict) and _normalize_runtime_appid(sc.get("appid", 0)) == appid:
                        sc["Exe"] = f'"{target}"'
                        sc["StartDir"] = f'"{record.get("start_dir") or parent_dir}"'
                        write_shortcuts(sc_path, vdf_data)
                        break
        except Exception as exc:
            _LOGGER.warning("relocate shortcut sync failed for %s: %s", gid, exc)

    return {"ok": True, "game": record}


def validate_games(games: list[dict], *, emulator_infos: dict[str, dict] | None = None) -> list[dict]:
    """统一校验已安装游戏的目录、主程序、ROM、模拟器及挂载可用状态，仅标注不删记录。"""
    valid = []
    for g in games:
        platform = str(g.get("platform") or "").strip().lower()
        emu_info = emulator_infos.get(platform) if isinstance(emulator_infos, dict) and platform else None
        status = evaluate_game_availability(g, emulator_info=emu_info)
        entry = dict(g)
        entry.update(status)
        if not entry.get("download_bytes") and entry.get("size_bytes"):
            entry["download_bytes"] = int(entry.get("size_bytes", 0) or 0)
        valid.append(entry)
    return valid


# ═══════════════════════════════════════════════
# 首次迁移
# ═══════════════════════════════════════════════

async def migrate_from_shortcuts(
    completed_downloads: list[dict],
    shortcuts: list[dict],
) -> list[dict]:
    """从 shortcuts.vdf + 已完成下载任务中迁移 installed_games.json。

    如果 _downloads 为空（插件重启后），则改为从 shortcuts.vdf
    直接提取安装目录在 FreedeckGames 下的快捷方式。
    """
    migrated = []

    if completed_downloads:
        # 有下载任务 → 精确匹配
        for task in completed_downloads:
            raw_appid = int(task.get("steam_appid", 0) or 0)
            # 归一化：将 signed int32 转为 unsigned runtime appid
            appid = (raw_appid & 0xffffffff) | 0x80000000 if raw_appid else 0
            game_title = str(task.get("game_title", ""))
            extract_output = str(task.get("extract_output", ""))
            matched = None

            if appid:
                for sc in shortcuts:
                    if int(sc.get("_appid", 0) or 0) == appid:
                        matched = sc; break

            if not matched and game_title:
                for sc in shortcuts:
                    if str(sc.get("AppName", "")) == game_title:
                        matched = sc; break

            if not matched and extract_output:
                for sc in shortcuts:
                    sc_dir = os.path.dirname(str(sc.get("Exe", "")))
                    if sc_dir and sc_dir.startswith(extract_output):
                        matched = sc; break

            migrated.append({
                "game_id": str(task.get("game_id", "")),
                "title": game_title,
                "steam_appid": appid,
                "install_dir": extract_output,
                "size_bytes": int(task.get("file_size", 0) or 0),
                "cover_url": str(task.get("cover_url", "")),
            })
    else:
        # 无下载任务（插件重启后）→ 从 shortcuts.vdf 中提取
        # 过滤：仅安装目录在 FreedeckGames 下的快捷方式
        home = os.path.expanduser("~")
        freedeck_root = os.path.join(home, "FreedeckGames")
        seen_appids = set()
        for sc in shortcuts:
            raw_appid = int(sc.get("_appid", 0) or 0)
            if not raw_appid or raw_appid in seen_appids:
                continue
            # 将 signed int32 转为 unsigned runtime appid
            appid = (raw_appid & 0xffffffff) | 0x80000000
            exe = str(sc.get("Exe", ""))
            install_dir = os.path.dirname(exe) if exe else ""
            # 仅过滤 FreedeckGames 目录下的游戏
            if not install_dir or not install_dir.startswith(freedeck_root):
                continue
            seen_appids.add(appid)
            # 估算目录大小
            size_bytes = 0
            try:
                import subprocess
                r = subprocess.run(
                    ["du", "-sb", install_dir],
                    capture_output=True, text=True, timeout=5,
                )
                if r.returncode == 0:
                    size_bytes = int(r.stdout.split()[0])
            except Exception:
                pass
            migrated.append({
                "game_id": str(appid),
                "title": str(sc.get("AppName", "")),
                "steam_appid": appid,
                "install_dir": install_dir,
                "size_bytes": size_bytes,
                "cover_url": "",
            })

    # 保存并写入迁移标记
    migrated.append({"_migrated": True})
    save_installed_games(migrated)
    count = len([g for g in migrated if not g.get("_migrated")])
    _LOGGER.info("installed_games migration: %d games saved", count)
    return [g for g in migrated if not g.get("_migrated")]


def _load_raw() -> list[dict]:
    """读取 installed_games.json 原始数据（含 _migrated 标记）。"""
    path = _json_path()
    if not os.path.isfile(path):
        return []
    try:
        import json as _json
        with open(path, "r", encoding="utf-8") as f:
            return _json.load(f)
    except Exception:
        return []


def _migrate_existing(raw_games: list[dict]) -> list[dict]:
    """将旧版 installed_games.json（无游戏元数据键）转为新版。"""
    fixed = []
    changed = False
    for g in raw_games:
        if isinstance(g, dict):
            fixed.append(g)
        else:
            changed = True
    if changed and fixed:
        save_installed_games(fixed)
    return [g for g in fixed if not g.get("_migrated")]


# ═══════════════════════════════════════════════
# Callable 逻辑
# ═══════════════════════════════════════════════

def find_by_appid(appid: int) -> Optional[dict]:
    """通过 steam_appid 查找已安装游戏（用于云存档自动触发）。

    遍历 installed_games.json，O(n) 时间复杂度。
    游戏数量通常 < 100，性能无影响。
    """
    if not appid:
        return None
    for g in load_installed_games():
        if int(g.get("steam_appid", 0) or 0) == appid:
            return g
    return None


def find_by_game_id(game_id: str) -> Optional[dict]:
    """通过 game_id 查找已安装游戏。"""
    if not game_id:
        return None
    for g in load_installed_games():
        if g.get("game_id") == game_id:
            return g
    return None


def get_managed_game_ids() -> set[str]:
    """获取所有通过插件安装的 game_id 集合（用于云存档下载过滤）。"""
    return {g["game_id"] for g in load_installed_games() if g.get("game_id")}


# game_id 前缀 → platform 映射（用于补全旧数据）
_GAME_ID_TO_PLATFORM = {
    "PS1": "ps1", "PS2": "ps2", "PS3": "ps3", "PSP": "psp",
    "3DS": "3ds", "GBA": "gba", "NDS": "nds",
    "FC": "fc", "MD": "md", "SWITCH": "switch", "NS": "switch",
}


def _infer_platform(game_id: str) -> str:
    """从 game_id 前缀推断 platform。"""
    gid = str(game_id or "").upper().strip()
    for prefix, plat in _GAME_ID_TO_PLATFORM.items():
        if gid.startswith(prefix):
            return plat
    return ""


def ensure_platform_field(games: list[dict]) -> list[dict]:
    """为没有 platform 字段的旧数据自动补全 platform 和 game_type；并兜底 title。"""
    changed = False
    for g in games:
        if not g.get("title") and (g.get("title_zh") or g.get("title_en")):
            g["title"] = g.get("title_zh") or g.get("title_en") or ""
            changed = True
        if g.get("platform"):
            continue
        gid = str(g.get("game_id", ""))
        plat = _infer_platform(gid)
        if plat:
            g["platform"] = plat
            if not g.get("game_type"):
                g["game_type"] = "emulator_rom"
            changed = True
    if changed:
        save_installed_games(games)
    return games


def _normalize_shortcut_path(path: str) -> str:
    raw = str(path or "").strip()
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ('"', "'"):
        raw = raw[1:-1].strip()
    raw = raw.strip('"').strip("'").strip()
    if not raw:
        return ""
    return os.path.normpath(os.path.expanduser(raw))


def _normalize_launch_options(opts: str) -> str:
    return " ".join(str(opts or "").strip().split())


def _normalize_runtime_appid(raw_appid) -> int:
    try:
        val = int(raw_appid or 0)
    except (TypeError, ValueError):
        return 0
    if not val:
        return 0
    return (val & 0xFFFFFFFF) | 0x80000000


def _extract_rom_tokens(launch_options: str) -> list[str]:
    text = str(launch_options or "").strip()
    if not text:
        return []
    try:
        tokens = shlex.split(text)
    except ValueError:
        tokens = text.split()
    out: list[str] = []
    for tok in tokens:
        cleaned = tok.strip()
        if not cleaned:
            continue
        if "=" in cleaned and not cleaned.startswith(("/", "~")):
            continue
        if cleaned.startswith(("/", "~")):
            out.append(_normalize_shortcut_path(cleaned))
    return out


def _shortcut_rom_key(shortcut: dict, target_rom: str = "") -> str:
    direct = _normalize_shortcut_path(shortcut.get("rom_path", ""))
    if direct:
        return direct
    tokens = _extract_rom_tokens(shortcut.get("LaunchOptions", ""))
    if target_rom and target_rom in tokens:
        return target_rom
    return tokens[-1] if tokens else ""


def resolve_shortcut_duplicates(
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
    """仅合并插件归属且 (Exe, LaunchOptions, StartDir, rom_path) 完全一致的重复快捷方式。"""
    if not shortcuts_path or not os.path.exists(shortcuts_path):
        return None

    norm_exe = _normalize_shortcut_path(exe_path)
    if not norm_exe:
        return None

    from vdf import binary_load
    from steam_shortcuts import write_shortcuts

    last_error = None
    data = None
    for attempt in range(3):
        try:
            with open(shortcuts_path, "rb") as fh:
                data = binary_load(fh, raise_on_remaining=True)
            break
        except Exception as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(0.1)
    if data is None:
        raise last_error or RuntimeError("read shortcuts.vdf failed")

    shortcuts = data.get("shortcuts", {})
    if not isinstance(shortcuts, dict):
        return None

    norm_target_opts = _normalize_launch_options(launch_options)
    norm_target_rom = _normalize_shortcut_path(rom_path)
    expected_start_dir = _normalize_shortcut_path(os.path.dirname(norm_exe))
    exe_basename = os.path.basename(norm_exe).lower()
    exe_stem = os.path.splitext(exe_basename)[0]
    desired_title_clean = str(desired_title or "").strip()
    desired_title_lower = desired_title_clean.lower()

    norm_managed = _normalize_runtime_appid(managed_appid)
    has_explicit_ownership = (owned_appids is not None) or bool(norm_managed)
    plugin_appids: set[int] = set()
    if norm_managed:
        plugin_appids.add(norm_managed)
    if owned_appids is not None:
        for aid in owned_appids:
            naid = _normalize_runtime_appid(aid)
            if naid:
                plugin_appids.add(naid)
    elif not has_explicit_ownership:
        for g in load_installed_games():
            if game_id and str(g.get("game_id", "")) != str(game_id):
                continue
            naid = _normalize_runtime_appid(g.get("steam_appid", 0))
            if naid:
                plugin_appids.add(naid)

    exe_entries: list[dict] = []
    for key, shortcut in shortcuts.items():
        if not isinstance(shortcut, dict):
            continue
        if _normalize_shortcut_path(shortcut.get("Exe", "")) != norm_exe:
            continue
        sc_appid = _normalize_runtime_appid(shortcut.get("appid", 0))
        sc_name = str(shortcut.get("AppName", "") or "").strip()
        sc_opts = _normalize_launch_options(shortcut.get("LaunchOptions", ""))
        sc_start = _normalize_shortcut_path(shortcut.get("StartDir", ""))
        sc_rom = _shortcut_rom_key(shortcut, norm_target_rom)

        if has_explicit_ownership:
            is_owned = sc_appid in plugin_appids
        elif plugin_appids:
            is_owned = sc_appid in plugin_appids
        else:
            is_owned = sc_name.lower() in {desired_title_lower, exe_basename, exe_stem, ""}

        exe_entries.append({
            "index": str(key),
            "shortcut": shortcut,
            "appid": sc_appid,
            "app_name": sc_name,
            "launch_options": sc_opts,
            "start_dir": sc_start,
            "rom_key": sc_rom,
            "owned": is_owned,
        })

    if not exe_entries:
        return None

    # 筛选与目标 (launch_options, rom_path) 匹配且归属插件的条目
    target_owned: list[dict] = []
    preserved_variants: list[dict] = []

    for entry in exe_entries:
        reason = ""
        if not entry["owned"]:
            reason = "non_plugin_shortcut"
        elif norm_target_rom and entry["rom_key"] != norm_target_rom:
            reason = "different_rom_path"
        elif (launch_options or not norm_target_rom) and entry["launch_options"] != norm_target_opts:
            reason = "different_launch_options"
        elif norm_target_rom and launch_options and entry["launch_options"] != norm_target_opts:
            reason = "different_launch_options"

        if reason:
            preserved_variants.append({
                "appid": entry["appid"],
                "app_name": entry["app_name"],
                "launch_options": entry["launch_options"],
                "start_dir": entry["start_dir"],
                "reason": reason,
            })
        else:
            target_owned.append(entry)

    if not target_owned:
        return {
            "appid": 0,
            "app_name": "",
            "duplicates_removed": 0,
            "preserved_variants": preserved_variants,
        }

    # 按完整 (normalized_exe, normalized_launch_options, normalized_start_dir, rom_key) 分组
    groups: dict[tuple[str, str, str, str], list[dict]] = {}
    for entry in target_owned:
        gkey = (norm_exe, entry["launch_options"], entry["start_dir"], entry["rom_key"])
        groups.setdefault(gkey, []).append(entry)

    def _entry_score(item: dict) -> tuple[int, int]:
        score = 0
        if norm_managed and item["appid"] == norm_managed:
            score += 100
        name_lower = item["app_name"].lower()
        if desired_title_lower and name_lower == desired_title_lower:
            score += 50
        if item["app_name"] and name_lower not in {exe_basename, exe_stem}:
            score += 20
        if item["start_dir"] == expected_start_dir:
            score += 10
        idx_val = int(item["index"]) if item["index"].isdigit() else 10**9
        return (-score, idx_val)

    # 选出主分组；其他 StartDir 不同的分组作为变体完整保留，不跨 StartDir 合并
    best_group_key = None
    best_group_pref = None
    for gkey, members in groups.items():
        members.sort(key=_entry_score)
        cand = members[0]
        if best_group_pref is None or _entry_score(cand) < _entry_score(best_group_pref):
            best_group_pref = cand
            best_group_key = gkey

    for gkey, members in groups.items():
        if gkey == best_group_key:
            continue
        for member in members:
            preserved_variants.append({
                "appid": member["appid"],
                "app_name": member["app_name"],
                "launch_options": member["launch_options"],
                "start_dir": member["start_dir"],
                "reason": "different_start_dir",
            })

    primary_members = groups[best_group_key]
    preferred = primary_members[0]
    preferred_shortcut = preferred["shortcut"]
    changed = False

    manual_title_locked = False
    if game_id:
        for _g in load_installed_games():
            if str(_g.get("game_id", "")) == str(game_id) and "title" in (_g.get("manual_overrides") or ()):
                manual_title_locked = True
                break

    if not manual_title_locked and desired_title_clean and preferred["app_name"] != desired_title_clean:
        preferred_shortcut["AppName"] = desired_title_clean
        preferred["app_name"] = desired_title_clean
        changed = True

    remove_indices = {m["index"] for m in primary_members[1:]}
    removed = 0
    if remove_indices:
        new_shortcuts = {}
        next_index = 0
        for key, shortcut in shortcuts.items():
            if str(key) in remove_indices:
                removed += 1
                continue
            new_shortcuts[str(next_index)] = shortcut
            next_index += 1
        data["shortcuts"] = new_shortcuts
        changed = True

    if changed:
        write_shortcuts(shortcuts_path, data)

    return {
        "appid": preferred["appid"],
        "app_name": preferred["app_name"],
        "duplicates_removed": removed,
        "preserved_variants": preserved_variants,
    }


def _repair_missing_appids(games: list[dict]) -> list[dict]:
    """对于 steam_appid=0 的游戏，从活跃账号 shortcuts.vdf 精确反查真实 appid。

    安全约束：
      - 严格使用 find_active_steam_user_dir(strict=True)，多账号歧义或缺失时直接跳过写入；
      - 结合完整 steam_exe / rom_path / launch_options 精确匹配；
      - 多候选命中时记录 shortcut_candidates，不猜测写入 steam_appid。
    """
    needs_repair = [
        g for g in games
        if int(g.get("steam_appid", 0) or 0) == 0
        and not g.get("shortcut_link_skipped")
        and (g.get("install_dir") or g.get("steam_exe") or g.get("rom_path"))
    ]
    if not needs_repair:
        return games

    try:
        from steam_shortcuts import find_active_steam_user_dir

        user_info = find_active_steam_user_dir(strict=True)
    except Exception:
        _LOGGER.warning("_repair_missing_appids: failed to locate active Steam user dir")
        return games

    if user_info.get("ambiguous") or not user_info.get("user_dir"):
        _LOGGER.warning(
            "_repair_missing_appids: skip repair (ambiguous=%s, reason=%s)",
            user_info.get("ambiguous"),
            user_info.get("reason"),
        )
        return games

    shortcuts_path = os.path.join(user_info["user_dir"], "config", "shortcuts.vdf")
    if not os.path.isfile(shortcuts_path):
        return games

    shortcuts: list[dict] = []
    try:
        from vdf import binary_load

        with open(shortcuts_path, "rb") as f:
            data = binary_load(f)
        for _key, entry in data.get("shortcuts", {}).items():
            if isinstance(entry, dict):
                raw = int(entry.get("appid", 0) or 0)
                entry["_appid"] = raw
                shortcuts.append(entry)
    except Exception:
        _LOGGER.warning("_repair_missing_appids: cannot load shortcuts.vdf")
        return games

    if not shortcuts:
        return games

    repaired = 0
    for g in needs_repair:
        g_exe = _normalize_shortcut_path(g.get("steam_exe", ""))
        g_rom = _normalize_shortcut_path(g.get("rom_path", ""))
        g_opts = _normalize_launch_options(g.get("launch_options", ""))
        g_dir = _normalize_shortcut_path(g.get("install_dir", ""))

        candidates: list[dict] = []
        for sc in shortcuts:
            appid = _normalize_runtime_appid(sc.get("_appid", 0))
            if not appid:
                continue
            sc_exe = _normalize_shortcut_path(sc.get("Exe", ""))
            sc_opts = _normalize_launch_options(sc.get("LaunchOptions", ""))
            sc_start = _normalize_shortcut_path(sc.get("StartDir", ""))
            sc_dir = _normalize_shortcut_path(os.path.dirname(sc_exe)) if sc_exe else ""
            sc_rom_tokens = _extract_rom_tokens(sc.get("LaunchOptions", ""))

            if g_exe:
                if sc_exe != g_exe:
                    continue
            else:
                if not g_dir or sc_dir != g_dir:
                    continue

            if g_rom:
                rom_matched = (g_rom in sc_rom_tokens) or (sc_exe == g_rom) or (g_rom in sc_opts)
                if not rom_matched:
                    continue

            if g_opts:
                if sc_opts != g_opts:
                    continue

            candidates.append({
                "appid": appid,
                "app_name": str(sc.get("AppName", "") or "").strip(),
                "exe": sc_exe,
                "launch_options": sc_opts,
                "start_dir": sc_start,
            })

        if len(candidates) == 1:
            appid = candidates[0]["appid"]
            g["steam_appid"] = appid
            g.pop("shortcut_candidates", None)
            repaired += 1
            _LOGGER.info("_repair_missing_appids: fixed %s → appid=%d", g.get("title", ""), appid)
        elif len(candidates) > 1:
            g["shortcut_candidates"] = candidates
            _LOGGER.info(
                "_repair_missing_appids: multiple shortcut candidates (%d) for %s, skipping auto-bind",
                len(candidates),
                g.get("title", ""),
            )

    if repaired > 0:
        save_installed_games(games)
        _LOGGER.info("_repair_missing_appids: repaired %d games", repaired)

    return games


def plan_game_removal(
    game_id: str,
    *,
    mode: str = "forget_only",
    protected_dirs: list[str] | None = None,
) -> dict:
    """区分仅忘记录、忘记录+删快捷方式、卸载文件三种移除模式并返回安全计划。"""
    valid_modes = {"forget_only", "forget_with_shortcut", "uninstall_files"}
    if mode not in valid_modes:
        raise ValueError(f"不支持的移除模式: {mode!r}")

    gid = str(game_id or "").strip()
    games = load_installed_games()
    target = next((g for g in games if str(g.get("game_id", "")) == gid), None)
    if not target:
        return {
            "ok": False,
            "found": False,
            "game_id": gid,
            "title": "",
            "mode": mode,
            "remove_record": False,
            "remove_shortcut": False,
            "delete_files": False,
            "target_dir": "",
            "steam_appid": 0,
            "managed_files": False,
            "rom_path": "",
            "blocked_reason": "game_not_found",
            "warnings": [],
        }

    steam_appid = _normalize_runtime_appid(target.get("steam_appid", 0))
    install_dir = str(target.get("install_dir", "") or "")
    managed_files = target.get("managed_files") is not False
    rom_path = str(target.get("rom_path", "") or "")
    title = str(target.get("title", "") or "")
    warnings: list[str] = []

    if mode == "forget_only":
        return {
            "ok": True,
            "found": True,
            "game_id": gid,
            "title": title,
            "mode": mode,
            "remove_record": True,
            "remove_shortcut": False,
            "delete_files": False,
            "target_dir": "",
            "steam_appid": steam_appid,
            "managed_files": managed_files,
            "rom_path": rom_path,
            "blocked_reason": "",
            "warnings": warnings,
        }

    if mode == "forget_with_shortcut":
        if not steam_appid:
            warnings.append("no_steam_appid")
        return {
            "ok": True,
            "found": True,
            "game_id": gid,
            "title": title,
            "mode": mode,
            "remove_record": True,
            "remove_shortcut": bool(steam_appid),
            "delete_files": False,
            "target_dir": "",
            "steam_appid": steam_appid,
            "managed_files": managed_files,
            "rom_path": rom_path,
            "blocked_reason": "",
            "warnings": warnings,
        }

    # mode == "uninstall_files"
    blocked_reason = ""
    if not managed_files:
        blocked_reason = "unmanaged_local_files"
    elif not install_dir or not os.path.isabs(install_dir) or os.path.islink(install_dir):
        blocked_reason = "invalid_install_dir"
    else:
        home = os.environ.get("DECKY_USER_HOME", os.path.expanduser("~"))
        root = os.path.realpath(install_dir)
        protected = [
            "/",
            "/home",
            home,
            os.path.join(home, "FreedeckGames"),
            os.path.join(home, "FreedeckGames", "freedeckInstall"),
            os.path.join(home, "FreedeckGames", "Emulators"),
        ] + (protected_dirs or [])
        if any(os.path.commonpath([root, os.path.realpath(p)]) == root for p in protected if p):
            blocked_reason = "protected_directory"
        else:
            for game in games:
                other = game.get("install_dir")
                if game is not target and other:
                    other_real = os.path.realpath(str(other))
                    if os.path.commonpath([root, other_real]) in (root, other_real):
                        blocked_reason = "shared_install_dir"
                        break

    ok = not blocked_reason
    if ok and not steam_appid:
        warnings.append("no_steam_appid")
    return {
        "ok": ok,
        "found": True,
        "game_id": gid,
        "title": title,
        "mode": mode,
        "remove_record": ok,
        "remove_shortcut": bool(steam_appid) if ok else False,
        "delete_files": ok,
        "target_dir": install_dir if ok else "",
        "steam_appid": steam_appid,
        "managed_files": managed_files,
        "rom_path": rom_path,
        "blocked_reason": blocked_reason,
        "warnings": warnings,
    }


async def handle_list_installed_games(
    plugin_instance,  # Plugin class instance for _downloads
    _load_steam_shortcuts_fn,
) -> dict:
    """list_installed_games callable 逻辑。"""
    _LOGGER.info("Decky callable: list_installed_games")

    if not is_migrated():
        _LOGGER.info("list_installed_games: running first-time migration")
        try:
            import asyncio
            shortcuts = await asyncio.to_thread(_load_steam_shortcuts_fn)
            completed = [
                t for t in plugin_instance._downloads.values()
                if t.get("import_status") == "complete" and t.get("steam_appid")
            ]
            games = await migrate_from_shortcuts(completed, shortcuts)
        except Exception as e:
            _LOGGER.warning("list_installed_games: migration failed: %s", e)
            games = load_installed_games()
    else:
        games = load_installed_games()

    # 补全旧数据的 platform 字段
    games = ensure_platform_field(games)

    # 过滤无效目录（已被手动删除的）
    emulator_infos: dict[str, dict] = {}
    emu_mgr_fn = getattr(plugin_instance, "_emulator_manager", None)
    if callable(emu_mgr_fn):
        try:
            mgr = emu_mgr_fn()
            needed_platforms = {
                str(g.get("platform") or "").strip().lower()
                for g in games
                if g.get("rom_path") or str(g.get("game_type") or "").lower() == "emulator_rom"
            } - {"", "pc"}
            for plat in needed_platforms:
                try:
                    exe = mgr.executable(plat)
                    emulator_infos[plat] = {"platform": plat, "installed": bool(exe), "executable": exe or ""}
                except Exception:
                    pass
        except Exception:
            pass
    games = validate_games(games, emulator_infos=emulator_infos or None)

    # 修复 steam_appid=0 的游戏（从 shortcuts.vdf 反查真实 appid）
    games = _repair_missing_appids(games)

    return {"status": "success", "data": {"games": games}}


async def handle_uninstall_game(
    game_id: str,
    protected_dirs: list[str] | None = None,
) -> dict:
    """uninstall_game callable 逻辑。"""
    if not game_id:
        return {"status": "error", "message": "缺少 game_id 参数"}

    _LOGGER.info("Decky callable: uninstall_game game_id=%s", game_id)
    games = load_installed_games()
    target = next((g for g in games if g.get("game_id") == game_id), None)
    if not target:
        return {"status": "error", "message": "未找到该游戏记录"}

    if target.get("managed_files") is False:
        return {"status": "error", "message": "本地关联游戏请使用移除记录，原文件不会删除"}
    install_dir = str(target.get("install_dir", ""))
    home = os.environ.get("DECKY_USER_HOME", os.path.expanduser("~"))
    root = os.path.realpath(install_dir) if install_dir else ""
    protected = ["/", "/home", home, os.path.join(home, "FreedeckGames"),
                 os.path.join(home, "FreedeckGames", "freedeckInstall"),
                 os.path.join(home, "FreedeckGames", "Emulators")] + (protected_dirs or [])
    if not root or not os.path.isabs(install_dir) or os.path.islink(install_dir):
        return {"status": "error", "message": "安装目录无效，不能自动卸载"}
    if any(os.path.commonpath([root, os.path.realpath(p)]) == root for p in protected if p):
        return {"status": "error", "message": "该记录指向共享目录，不能整体删除，请手动管理游戏文件"}
    for game in games:
        other = game.get("install_dir")
        if game is not target and other:
            other = os.path.realpath(str(other))
            if os.path.commonpath([root, other]) in (root, other):
                return {"status": "error", "message": "该目录与其他游戏共用，不能整体删除"}
    if install_dir and os.path.isdir(install_dir):
        try:
            import shutil
            import asyncio
            await asyncio.to_thread(shutil.rmtree, install_dir)
            _LOGGER.info("uninstall_game: removed dir %s", install_dir)
        except Exception as e:
            _LOGGER.warning("uninstall_game: failed to remove dir %s: %s", install_dir, e)
            return {"status": "error", "message": f"删除游戏文件失败：{e}"}

    remove_installed_game(game_id)
    return {"status": "success", "data": {"ok": True}}


def normalize_lsfg_launch_options(
    current_opts: str,
    *,
    lsfg_enabled: bool,
    has_lsfg: bool,
    platform: str = "pc",
) -> str:
    """统一组装 LSFG 启动参数：关闭时不改动原参数；启用时不重复包装 ~/lsfg 或 %command% (L08)。"""
    raw = str(current_opts or "").strip()
    if not lsfg_enabled or not has_lsfg:
        return raw
    from crt_filter import lsfg_launch_prefix
    prefix = str(lsfg_launch_prefix(platform) or "~/lsfg %command%").strip()
    prefix_head = prefix.replace("%command%", "").strip() or "~/lsfg"

    # 若已含 lsfg 或对应命令前缀，只确保至多保留一个 %command%
    if "lsfg" in raw.lower():
        if "%command%" in raw:
            parts = raw.split("%command%")
            cleaned_tail = " ".join(p.strip() for p in parts[1:] if p.strip())
            return f"{parts[0].strip()} %command%" + (f" {cleaned_tail}" if cleaned_tail else "")
        return raw

    if "%command%" in raw:
        if raw.lower().startswith("%command%"):
            return f"{prefix_head} {raw}".strip()
        return raw.replace("%command%", f"{prefix_head} %command%", 1).strip()

    return f"{prefix} {raw}".strip() if raw else prefix


def reconcile_shortcut_import(
    shortcuts_path: str,
    *,
    exe_path: str,
    start_dir: str = "",
    launch_options: str = "",
    rom_path: str = "",
    game_id: str = "",
    desired_title: str = "",
    pre_existing_appids: list[int] | set[int] | None = None,
    assigned_appid: int = 0,
) -> dict:
    """对照创建意图与现存 shortcuts.vdf，严格匹配当前账号下的唯一入口 (B6/L04/L05/L06)。"""
    if not shortcuts_path or not os.path.isfile(shortcuts_path):
        return {"status": "not_found", "appid": 0, "candidates": []}

    norm_exe = _normalize_shortcut_path(exe_path)
    if not norm_exe:
        return {"status": "not_found", "appid": 0, "candidates": []}

    from vdf import binary_load

    try:
        with open(shortcuts_path, "rb") as fh:
            data = binary_load(fh, raise_on_remaining=True)
    except Exception:
        return {"status": "not_found", "appid": 0, "candidates": []}

    shortcuts = data.get("shortcuts", {})
    if not isinstance(shortcuts, dict):
        return {"status": "not_found", "appid": 0, "candidates": []}

    norm_start = _normalize_shortcut_path(start_dir or os.path.dirname(norm_exe))
    norm_opts = _normalize_launch_options(launch_options)
    norm_rom = _normalize_shortcut_path(rom_path)
    pre_set = {_normalize_runtime_appid(a) for a in (pre_existing_appids or ()) if _normalize_runtime_appid(a)}
    norm_assigned = _normalize_runtime_appid(assigned_appid)

    owned_ids: set[int] = set()
    if norm_assigned:
        owned_ids.add(norm_assigned)
    if game_id:
        for g in load_installed_games():
            if str(g.get("game_id", "")) == str(game_id):
                aid = _normalize_runtime_appid(g.get("steam_appid", 0))
                if aid:
                    owned_ids.add(aid)

    matches: list[dict] = []
    for _key, sc in shortcuts.items():
        if not isinstance(sc, dict):
            continue
        aid = _normalize_runtime_appid(sc.get("appid", 0))
        if not aid:
            continue
        if _normalize_shortcut_path(sc.get("Exe", "")) != norm_exe:
            continue
        sc_start = _normalize_shortcut_path(sc.get("StartDir", ""))
        sc_opts = _normalize_launch_options(sc.get("LaunchOptions", ""))
        sc_rom = _shortcut_rom_key(sc, norm_rom)

        if norm_start and sc_start and sc_start != norm_start:
            continue
        if norm_rom and sc_rom != norm_rom:
            continue
        if (norm_opts or not norm_rom) and sc_opts != norm_opts:
            # 容忍仅有 LSFG 前缀差异时再对照严格模式：仅当未指定 launch_options 时严格等于 ""
            if not (norm_opts and "lsfg" in sc_opts and norm_opts in sc_opts):
                continue

        matches.append({
            "appid": aid,
            "app_name": str(sc.get("AppName", "") or "").strip(),
            "exe": norm_exe,
            "launch_options": sc_opts,
            "start_dir": sc_start,
            "newly_created": bool(pre_existing_appids is not None and aid not in pre_set),
            "owned": aid in owned_ids,
        })

    if not matches:
        return {"status": "not_found", "appid": 0, "candidates": []}

    if norm_assigned:
        direct = [m for m in matches if m["appid"] == norm_assigned]
        if len(direct) == 1:
            return {"status": "matched", "appid": direct[0]["appid"], "candidate": direct[0], "candidates": matches}

    newly_created = [m for m in matches if m["newly_created"]]
    if len(newly_created) == 1:
        return {"status": "matched", "appid": newly_created[0]["appid"], "candidate": newly_created[0], "candidates": matches}

    owned = [m for m in matches if m["owned"]]
    if len(owned) == 1:
        return {"status": "matched", "appid": owned[0]["appid"], "candidate": owned[0], "candidates": matches}

    if len(matches) == 1:
        return {"status": "matched", "appid": matches[0]["appid"], "candidate": matches[0], "candidates": matches}

    return {"status": "ambiguous", "appid": 0, "candidates": matches}


def verify_shortcut_launch_config(
    userdata_dir: str,
    appid: int,
    *,
    expected_exe: str = "",
    expected_start_dir: str = "",
    expected_launch_options: str = "",
    require_compat_tool: str = "",
    expected_game_id: str = "",
) -> dict:
    """回读验证 Steam 快捷方式、兼容层与 installed_games 记录，区分已入库与可玩状态 (B7/L07)。"""
    norm_appid = _normalize_runtime_appid(appid)
    issues: list[str] = []
    steam_imported = False
    exe_ok = False
    start_dir_ok = False
    launch_opts_ok = True
    compat_ok = True if not require_compat_tool else False
    record_ok = True if not expected_game_id else False

    shortcuts_path = os.path.join(userdata_dir, "config", "shortcuts.vdf") if userdata_dir else ""
    if shortcuts_path and os.path.isfile(shortcuts_path) and norm_appid:
        try:
            from vdf import binary_load

            with open(shortcuts_path, "rb") as fh:
                vdf_data = binary_load(fh, raise_on_remaining=True)
            entry = None
            for _k, sc in (vdf_data.get("shortcuts") or {}).items():
                if isinstance(sc, dict) and _normalize_runtime_appid(sc.get("appid", 0)) == norm_appid:
                    entry = sc
                    break
            if entry is not None:
                steam_imported = True
                sc_exe = _normalize_shortcut_path(entry.get("Exe", ""))
                sc_start = _normalize_shortcut_path(entry.get("StartDir", ""))
                sc_opts = _normalize_launch_options(entry.get("LaunchOptions", ""))
                exp_exe = _normalize_shortcut_path(expected_exe)
                exp_start = _normalize_shortcut_path(expected_start_dir)
                exp_opts = _normalize_launch_options(expected_launch_options)

                exe_ok = bool(sc_exe) and (not exp_exe or sc_exe == exp_exe)
                start_dir_ok = bool(sc_start) and (not exp_start or sc_start == exp_start)
                if exp_opts and sc_opts != exp_opts:
                    launch_opts_ok = False
                    issues.append("launch_options_mismatch")
                if not exe_ok:
                    issues.append("exe_mismatch")
                if not start_dir_ok:
                    issues.append("start_dir_mismatch")
            else:
                issues.append("shortcut_not_in_vdf")
        except Exception:
            issues.append("shortcuts_vdf_read_failed")
    elif norm_appid:
        issues.append("shortcut_not_in_vdf")

    if require_compat_tool and norm_appid and userdata_dir:
        steam_root = os.path.dirname(os.path.dirname(userdata_dir))
        cfg_path = os.path.join(steam_root, "config", "config.vdf")
        if os.path.isfile(cfg_path):
            try:
                from vdf import load as vdf_load

                with open(cfg_path, "r", encoding="utf-8", errors="ignore") as fh:
                    cfg = vdf_load(fh)

                def _find_compat_map(node):
                    if not isinstance(node, dict):
                        return None
                    for key, val in node.items():
                        if str(key).lower() == "compattoolmapping" and isinstance(val, dict):
                            return val
                    for val in node.values():
                        if isinstance(val, dict):
                            found = _find_compat_map(val)
                            if found is not None:
                                return found
                    return None

                compat_map = _find_compat_map(cfg)
                if isinstance(compat_map, dict) and str(norm_appid) in compat_map:
                    compat_ok = str((compat_map[str(norm_appid)] or {}).get("name", "")).strip() == require_compat_tool
                if not compat_ok:
                    issues.append("compat_tool_missing")
            except Exception:
                issues.append("config_vdf_read_failed")
        else:
            issues.append("config_vdf_missing")

    if expected_game_id:
        rec = next((g for g in load_installed_games() if str(g.get("game_id", "")) == str(expected_game_id)), None)
        if rec and _normalize_runtime_appid(rec.get("steam_appid", 0)) == norm_appid:
            record_ok = True
        else:
            issues.append("installed_record_mismatch")

    verified_playable = steam_imported and exe_ok and start_dir_ok and launch_opts_ok and compat_ok and record_ok
    return {
        "steam_imported": steam_imported,
        "verified_playable": verified_playable,
        "exe_ok": exe_ok,
        "start_dir_ok": start_dir_ok,
        "launch_opts_ok": launch_opts_ok,
        "compat_ok": compat_ok,
        "record_ok": record_ok,
        "issues": issues,
    }
