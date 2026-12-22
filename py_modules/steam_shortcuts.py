"""NewFreedeck — Steam 快捷方式导入
使用 vdf 模块正确读写 shortcuts.vdf，不破坏已有条目。"""

import os
import stat
import struct
import tempfile
import threading
from typing import List, Optional

_SHORTCUTS_LOCK = threading.Lock()


def _steam_root_dir(steam_root: Optional[str] = None) -> str:
    if steam_root:
        return os.path.abspath(os.path.expanduser(str(steam_root)))
    home = os.environ.get("DECKY_USER_HOME") or os.path.expanduser("~")
    return os.path.join(home, ".local", "share", "Steam")


def _steam_user_dir(steam_root: Optional[str] = None) -> str:
    return os.path.join(_steam_root_dir(steam_root), "userdata")


def _ci_get(mapping: dict, key: str, default=None):
    target = key.lower()
    for k, v in mapping.items():
        if str(k).lower() == target:
            return v
    return default


def _parse_int(value, default: int = 0) -> int:
    try:
        return int(str(value or "").strip())
    except (TypeError, ValueError):
        return default


def find_active_steam_user_dir(
    steam_root: Optional[str] = None,
    *,
    strict: bool = False,
) -> dict:
    """定位活跃的 Steam userdata 目录，解析 loginusers.vdf 并检测多账号歧义。"""
    root = _steam_root_dir(steam_root)
    base = os.path.join(root, "userdata")
    if not os.path.isdir(base):
        return {
            "user_dir": None,
            "account_id": "",
            "steamid64": "",
            "persona_name": "",
            "ambiguous": False,
            "reason": "userdata_not_found",
        }

    numeric_dirs: dict[str, str] = {}
    try:
        for entry in sorted(os.listdir(base)):
            if entry in ("0", "anonymous") or not entry.isdigit():
                continue
            full = os.path.join(base, entry)
            if os.path.isdir(full):
                numeric_dirs[entry] = full
    except OSError:
        numeric_dirs = {}

    if not numeric_dirs:
        return {
            "user_dir": None,
            "account_id": "",
            "steamid64": "",
            "persona_name": "",
            "ambiguous": False,
            "reason": "no_userdata_accounts",
        }

    accounts_by_id: dict[str, dict] = {}
    most_recent_all: list[dict] = []
    login_path = os.path.join(root, "config", "loginusers.vdf")
    if os.path.isfile(login_path):
        try:
            from vdf import load as vdf_load

            with open(login_path, "r", encoding="utf-8", errors="replace") as fh:
                parsed = vdf_load(fh)
            users_map = _ci_get(parsed, "users", {}) if isinstance(parsed, dict) else {}
            if isinstance(users_map, dict):
                for raw_sid64, info in users_map.items():
                    sid64_str = str(raw_sid64 or "").strip()
                    if not sid64_str.isdigit() or not isinstance(info, dict):
                        continue
                    sid64_int = int(sid64_str)
                    if sid64_int <= 76561197960265728:
                        continue
                    acc_id = str(sid64_int - 76561197960265728)
                    ts = _parse_int(_ci_get(info, "timestamp", 0), 0)
                    persona = str(_ci_get(info, "personaname", "") or "").strip()
                    most_recent = str(_ci_get(info, "mostrecent", "0") or "0").strip() == "1"
                    record = {
                        "account_id": acc_id,
                        "steamid64": sid64_str,
                        "persona_name": persona,
                        "timestamp": ts,
                        "most_recent": most_recent,
                        "user_dir": numeric_dirs.get(acc_id),
                    }
                    prev = accounts_by_id.get(acc_id)
                    if prev is None or ts >= prev["timestamp"]:
                        accounts_by_id[acc_id] = record
                    if most_recent:
                        most_recent_all.append(record)
        except Exception:
            pass

    most_recent_existing = [r for r in most_recent_all if r.get("user_dir")]

    if len(most_recent_all) > 1:
        most_recent_existing.sort(key=lambda r: (-int(r["timestamp"]), r["account_id"]))
        if strict or not most_recent_existing:
            return {
                "user_dir": None,
                "account_id": "",
                "steamid64": "",
                "persona_name": "",
                "ambiguous": True,
                "reason": "ambiguous_steam_accounts",
            }
        chosen = most_recent_existing[0]
        return {
            "user_dir": chosen["user_dir"],
            "account_id": chosen["account_id"],
            "steamid64": chosen["steamid64"],
            "persona_name": chosen["persona_name"],
            "ambiguous": True,
            "reason": "ambiguous_steam_accounts",
        }

    if len(most_recent_existing) == 1:
        chosen = most_recent_existing[0]
        return {
            "user_dir": chosen["user_dir"],
            "account_id": chosen["account_id"],
            "steamid64": chosen["steamid64"],
            "persona_name": chosen["persona_name"],
            "ambiguous": False,
            "reason": "loginusers_mostrecent",
        }

    # 无有效 MostRecent == "1"：若仅有单个非零 userdata 目录则无歧义，多个则有歧义
    if len(numeric_dirs) == 1:
        acc_id, user_dir = next(iter(numeric_dirs.items()))
        rec = accounts_by_id.get(acc_id)
        sid64 = rec["steamid64"] if rec else str(int(acc_id) + 76561197960265728)
        persona = rec["persona_name"] if rec else ""
        return {
            "user_dir": user_dir,
            "account_id": acc_id,
            "steamid64": sid64,
            "persona_name": persona,
            "ambiguous": False,
            "reason": "single_userdata_dir",
        }

    if strict:
        return {
            "user_dir": None,
            "account_id": "",
            "steamid64": "",
            "persona_name": "",
            "ambiguous": True,
            "reason": "ambiguous_steam_accounts",
        }

    # 非严格回退：按 loginusers Timestamp 优先，其次按目录 mtime
    best_acc = ""
    best_key = (-1, -1.0)
    for acc_id, path in numeric_dirs.items():
        rec = accounts_by_id.get(acc_id)
        ts = int(rec["timestamp"]) if rec else 0
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = 0.0
        key = (ts, mtime)
        if key > best_key:
            best_key = key
            best_acc = acc_id

    rec = accounts_by_id.get(best_acc)
    sid64 = rec["steamid64"] if rec else (str(int(best_acc) + 76561197960265728) if best_acc else "")
    persona = rec["persona_name"] if rec else ""
    return {
        "user_dir": numeric_dirs.get(best_acc),
        "account_id": best_acc,
        "steamid64": sid64,
        "persona_name": persona,
        "ambiguous": True,
        "reason": "ambiguous_steam_accounts",
    }


def _find_user_dir() -> Optional[str]:
    """找到当前活跃的 Steam userdata 目录（跳过 0/anonymous）。"""
    return find_active_steam_user_dir(strict=False).get("user_dir")


def _app_id(exe: str, name: str) -> int:
    """CRC32 生成非 Steam 游戏 AppID。"""
    crc = 0xFFFFFFFF
    data = f"{exe}{name}".encode("utf-8")
    for b in data:
        crc ^= b
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xEDB88320
            else:
                crc >>= 1
    return (crc ^ 0xFFFFFFFF) | 0x80000000


def write_shortcuts(path: str, data: dict) -> None:
    from vdf import binary_dump

    directory = os.path.dirname(os.path.abspath(path))
    try:
        existing = os.stat(path)
    except FileNotFoundError:
        existing = None
    owner = existing if existing is not None else os.stat(directory)
    mode = stat.S_IMODE(existing.st_mode) if existing is not None else 0o644
    fd, temporary = tempfile.mkstemp(prefix=".shortcuts-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as file:
            binary_dump(data, file)
            if os.geteuid() == 0:
                os.fchown(file.fileno(), owner.st_uid, owner.st_gid)
            os.fchmod(file.fileno(), mode)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def upsert_shortcut(
    app_name: str = "",
    exe: str = "",
    start_dir: str = "",
    launch_options: str = "",
    tags: List[str] = None,
    icon: str = "",
) -> int:
    """创建 Steam 快捷方式。返回 AppID。使用 vdf 模块正确读写。"""
    user_dir = _find_user_dir()
    if not user_dir:
        raise RuntimeError("未找到 Steam 用户数据目录")

    appid = _app_id(exe, app_name)
    appid_signed = struct.unpack("i", struct.pack("I", appid & 0xFFFFFFFF))[0]

    config_dir = os.path.join(user_dir, "config")
    os.makedirs(config_dir, exist_ok=True)
    vdf_path = os.path.join(config_dir, "shortcuts.vdf")
    grid_dir = os.path.join(config_dir, "grid")
    os.makedirs(grid_dir, exist_ok=True)

    with _SHORTCUTS_LOCK:
        _update_shortcut(vdf_path, appid_signed, app_name, exe, start_dir, launch_options, tags, icon)
    return appid


def _update_shortcut(vdf_path, appid_signed, app_name, exe, start_dir, launch_options, tags, icon):
    from vdf import binary_load

    try:
        file = open(vdf_path, "rb")
    except FileNotFoundError:
        data = {}
    else:
        with file:
            try:
                data = binary_load(file, raise_on_remaining=True) if os.fstat(file.fileno()).st_size else {}
            except Exception as error:
                raise ValueError("无法解析现有 shortcuts.vdf") from error

    shortcuts = data.get("shortcuts", {})
    if not isinstance(shortcuts, dict):
        raise ValueError("现有 shortcuts.vdf 格式无效")

    # 检查是否已存在（按 appid 匹配）
    existing_idx = None
    for idx, entry in shortcuts.items():
        if isinstance(entry, dict):
            entry_appid = entry.get("appid")
            if entry_appid is not None:
                try:
                    if int(entry_appid) == appid_signed:
                        existing_idx = idx
                        break
                except (TypeError, ValueError):
                    pass

    # 确定索引
    if existing_idx is not None:
        new_idx = existing_idx
    else:
        used = set(int(k) for k in shortcuts.keys() if str(k).lstrip("-").isdigit())
        new_idx = 0
        while new_idx in used:
            new_idx += 1
        new_idx = str(new_idx)

    # 构建条目
    entry = {
        "appid": str(appid_signed),
        "AppName": app_name,
        "Exe": f'"{exe}"',
        "StartDir": start_dir,
        "icon": icon,
        "ShortcutPath": "",
        "LaunchOptions": launch_options,
        "IsHidden": "0",
        "AllowDesktopConfig": "1",
        "AllowOverlay": "1",
        "OpenVR": "0",
        "DevkitGameID": "",
        "Devkit": "1",
        "LastPlayTime": "0",
        "FlatpakAppID": "",
    }
    # tags
    for ti, tval in enumerate(tags or []):
        entry[f"tags/{ti}"] = tval

    shortcuts[str(new_idx)] = entry
    data["shortcuts"] = shortcuts

    write_shortcuts(vdf_path, data)
