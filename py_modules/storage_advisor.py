"""Measure DeckHarbor and Steam storage and remove explicitly selected data."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tarfile
from threading import Lock
import time
from typing import Optional
import uuid


_CACHE_TARGETS = {"orphaned_shadercache": "shadercache", "orphaned_compatdata": "compatdata"}
_CLEAN_LOCK = Lock()
_EXCLUDED_PREFIX_DIRS = frozenset({"temp", "tmp", "cache", "webcache", "logs"})
_EXCLUDED_PREFIX_EXTS = frozenset({".tmp", ".temp", ".log"})


def _steam_appid(value):
    value = str(value)
    return value if re.fullmatch(r"[1-9][0-9]{0,9}", value) and int(value) <= 2_000_000_000 else None


def _ci_get(mapping, key, default=None):
    target = str(key).lower()
    for k, v in mapping.items():
        if str(k).lower() == target:
            return v
    return default


def _entries(path):
    try:
        return sorted(path.iterdir())
    except (FileNotFoundError, NotADirectoryError):
        return []


def _regular_size(path):
    try:
        info = path.lstat()
        return info.st_size if stat.S_ISREG(info.st_mode) else 0
    except OSError:
        return 0


def _tree_stats(path):
    if path.is_symlink() or not path.is_dir():
        return 0, 0
    try:
        max_mtime = path.lstat().st_mtime_ns
    except OSError:
        return 0, 0
    total = 0
    for directory, _, names in os.walk(path):
        try:
            d_mtime = os.lstat(directory).st_mtime_ns
            if d_mtime > max_mtime:
                max_mtime = d_mtime
        except OSError:
            pass
        for name in names:
            entry = Path(directory) / name
            try:
                info = entry.lstat()
            except OSError:
                continue
            if info.st_mtime_ns > max_mtime:
                max_mtime = info.st_mtime_ns
            if stat.S_ISREG(info.st_mode):
                total += info.st_size
    return total, max_mtime


def _tree_size(path):
    return _tree_stats(path)[0]


def _path_volume_id(path):
    try:
        info = Path(path).lstat()
        return f"dev:{info.st_dev}"
    except OSError:
        return ""


def _is_mountpoint(path):
    return os.path.ismount(str(path))


def _parse_libraryfolders_vdf(home):
    steam_dir = Path(home) / ".local/share/Steam"
    candidates = [
        steam_dir / "steamapps/libraryfolders.vdf",
        steam_dir / "config/libraryfolders.vdf",
    ]
    records = []
    seen_paths = set()
    for vdf_path in candidates:
        if not vdf_path.is_file():
            continue
        try:
            from vdf import load as vdf_load

            with open(vdf_path, "r", encoding="utf-8", errors="replace") as fh:
                parsed = vdf_load(fh)
        except Exception:
            continue
        folders = _ci_get(parsed, "libraryfolders", {}) if isinstance(parsed, dict) else {}
        if not isinstance(folders, dict):
            continue
        for key, entry in folders.items():
            if isinstance(entry, dict):
                raw_path = str(_ci_get(entry, "path", "") or "").strip()
                label = str(_ci_get(entry, "label", "") or "").strip()
                mounted_raw = _ci_get(entry, "mounted", None)
                mounted_flag = None if mounted_raw is None else (str(mounted_raw).strip() != "0")
                raw_apps = _ci_get(entry, "apps", {})
                apps = []
                if isinstance(raw_apps, dict):
                    for aid in raw_apps:
                        if valid := _steam_appid(aid):
                            apps.append(valid)
            elif isinstance(entry, str) and str(key).isdigit():
                raw_path = entry.strip()
                label = ""
                mounted_flag = None
                apps = []
            else:
                continue
            if not raw_path:
                continue
            lib_path = Path(raw_path).expanduser()
            steamapps_path = lib_path if lib_path.name.lower() == "steamapps" else (lib_path / "steamapps")
            norm_key = str(steamapps_path)
            if norm_key in seen_paths:
                continue
            seen_paths.add(norm_key)
            records.append({
                "steamapps_path": steamapps_path,
                "label": label,
                "mounted_flag": mounted_flag,
                "configured_appids": sorted(set(apps)),
            })
    return records


def _library_inventory(home, media_root):
    home = Path(home).resolve()
    media_root = Path(media_root)
    online_paths = []
    seen_online = set()
    library_entries = []
    offline_libraries = []
    offline_appids = set()
    configured_appids = set()

    def _add_online(path, *, source, label="", apps=()):
        resolved = path.resolve()
        if resolved in seen_online:
            for existing in library_entries:
                if existing["path"] == str(resolved):
                    if label and not existing["label"]:
                        existing["label"] = label
                    if apps:
                        merged = sorted(set(existing["configured_appids"]) | set(apps))
                        existing["configured_appids"] = merged
            return
        seen_online.add(resolved)
        online_paths.append(resolved)
        library_entries.append({
            "path": str(resolved),
            "label": label,
            "online": True,
            "source": source,
            "volume_id": _path_volume_id(resolved),
            "configured_appids": sorted(set(apps)),
        })

    default_lib = home / ".local/share/Steam/steamapps"
    if default_lib.is_dir():
        _add_online(default_lib, source="default")

    for path in sorted(media_root.glob("*/*/steamapps")):
        if path.is_dir():
            _add_online(path, source="media")

    for rec in _parse_libraryfolders_vdf(home):
        sp = rec["steamapps_path"]
        apps = rec["configured_appids"]
        configured_appids.update(apps)
        is_online = False
        if rec["mounted_flag"] is not False and sp.is_dir():
            if apps:
                try:
                    is_online = any(sp.iterdir())
                except OSError:
                    is_online = False
            else:
                is_online = True
        if is_online:
            _add_online(sp, source="libraryfolders.vdf", label=rec["label"], apps=apps)
        else:
            offline_appids.update(apps)
            entry = {
                "path": str(sp),
                "label": rec["label"],
                "online": False,
                "source": "libraryfolders.vdf",
                "reason": "offline_library",
                "configured_appids": apps,
            }
            offline_libraries.append(entry)
            library_entries.append(entry)

    return {
        "libraries": online_paths,
        "library_entries": library_entries,
        "offline_libraries": offline_libraries,
        "offline_appids": offline_appids,
        "configured_appids": configured_appids,
    }


def _steam_libraries(home, media_root):
    return _library_inventory(home, media_root)["libraries"]


def _installed_appids(state, libraries, *, offline_appids=None, configured_appids=None):
    appids = set()
    if offline_appids:
        appids.update(offline_appids)
    if configured_appids:
        appids.update(configured_appids)
    for library in libraries:
        for path in _entries(library):
            match = re.fullmatch(r"appmanifest_([0-9]+)\.acf", path.name)
            if match and (appid := _steam_appid(match[1])):
                appids.add(appid)
    recent_manifest = Path(state) / "known_library_manifests.json"
    if recent_manifest.is_file():
        try:
            recent = json.loads(recent_manifest.read_text(encoding="utf-8"))
            if isinstance(recent, list):
                for raw in recent:
                    if valid := _steam_appid(raw):
                        appids.add(valid)
            elif isinstance(recent, dict):
                for raw_list in recent.values():
                    if isinstance(raw_list, list):
                        for raw in raw_list:
                            if valid := _steam_appid(raw):
                                appids.add(valid)
        except Exception:
            pass
    try:
        games = json.loads((state / "installed_games.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return appids
    if not isinstance(games, list):
        raise ValueError("Invalid installed_games.json")
    for game in games:
        if isinstance(game, dict) and not game.get("_migrated"):
            if appid := _steam_appid(game.get("steam_appid")):
                appids.add(appid)
    return appids


def classify_prefix_saves(prefix):
    """分类 Proton prefix 存档状态：has_saves / unidentified_saves / empty_prefix。"""
    prefix_path = Path(prefix).resolve()
    user = prefix_path / "pfx/drive_c/users/steamuser"
    if user.is_symlink() or not user.is_dir() or user.resolve() != user:
        return {
            "has_saves": False,
            "save_status": "empty_prefix",
            "unidentified_count": 0,
            "keep_by_default": False,
        }
    has_known = False
    unidentified_count = 0
    for directory, dirs, files in os.walk(user):
        dirs[:] = [name for name in dirs if name.lower() not in _EXCLUDED_PREFIX_DIRS]
        parts = tuple(part.lower() for part in Path(directory).relative_to(user).parts)
        known = (
            any(part in {"documents", "savegames", "saved games"} for part in parts)
            or parts[:2] == ("appdata", "locallow")
        )
        for name in files:
            extension = Path(name).suffix.lower()
            if extension in _EXCLUDED_PREFIX_EXTS or name.startswith(("~", ".")):
                continue
            path = Path(directory) / name
            if not path.is_file() or path.is_symlink():
                continue
            if known or extension in {".sav", ".save"}:
                has_known = True
            else:
                unidentified_count += 1
    if has_known:
        return {
            "has_saves": True,
            "save_status": "has_saves",
            "unidentified_count": unidentified_count,
            "keep_by_default": True,
        }
    if unidentified_count > 0:
        return {
            "has_saves": False,
            "save_status": "unidentified_saves",
            "unidentified_count": unidentified_count,
            "keep_by_default": True,
        }
    return {
        "has_saves": False,
        "save_status": "empty_prefix",
        "unidentified_count": 0,
        "keep_by_default": False,
    }


def _has_saves(prefix):
    return classify_prefix_saves(prefix)["has_saves"]


def _inside_directory(root, child):
    return child.is_dir() and child.resolve() == child and child.is_relative_to(root) and child != root


def _log_paths(state):
    return [state / "downloads/aria2.log", state / "aria2.log", state / "plugin.log",
            state / "plugin.log.1", state / "plugin.log.2"]


def _compute_preview_token(target, appid, path, *, size_bytes=None, mtime_ns=None, volume_id=None, save_status=""):
    canonical = str(Path(path).resolve())
    if size_bytes is None or mtime_ns is None:
        size_bytes, mtime_ns = _tree_stats(Path(path))
    if volume_id is None:
        volume_id = _path_volume_id(path)
    if not save_status and target == "orphaned_compatdata":
        save_status = classify_prefix_saves(path)["save_status"]
    payload = f"{target}|{appid}|{canonical}|{volume_id}|{int(mtime_ns)}|{int(size_bytes)}|{save_status}"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]


def validate_storage_mount_path(
    path_str: str,
    *,
    media_root: str = "/run/media",
    expected_volume_id: str | None = None,
) -> dict:
    """校验存储路径挂载状态，拒绝向未挂载的可移动介质空壳目录写入。"""
    raw = str(path_str or "").strip()
    if not raw:
        return {
            "ok": False,
            "path": "",
            "is_removable": False,
            "mounted": False,
            "volume_id": "",
            "reason": "empty_path",
        }

    media_root_path = Path(media_root).expanduser().resolve(strict=False)
    target = Path(raw).expanduser().resolve(strict=False)
    is_removable = (target == media_root_path) or target.is_relative_to(media_root_path)

    if is_removable:
        if target == media_root_path:
            return {
                "ok": False,
                "path": str(target),
                "is_removable": True,
                "mounted": False,
                "volume_id": _path_volume_id(target) if target.exists() else "",
                "reason": "unmounted_media_stub",
            }
        mounted = False
        cur = target
        while cur != media_root_path and cur != cur.parent:
            if cur.exists() and _is_mountpoint(cur):
                mounted = True
                break
            cur = cur.parent
        if not mounted:
            return {
                "ok": False,
                "path": str(target),
                "is_removable": True,
                "mounted": False,
                "volume_id": _path_volume_id(target) if target.exists() else "",
                "reason": "unmounted_media_stub",
            }
        if not target.exists():
            return {
                "ok": False,
                "path": str(target),
                "is_removable": True,
                "mounted": True,
                "volume_id": _path_volume_id(cur),
                "reason": "path_not_found",
            }
        vol_id = _path_volume_id(target)
        if expected_volume_id and vol_id != expected_volume_id:
            return {
                "ok": False,
                "path": str(target),
                "is_removable": True,
                "mounted": True,
                "volume_id": vol_id,
                "reason": "volume_mismatch",
            }
        return {
            "ok": True,
            "path": str(target),
            "is_removable": True,
            "mounted": True,
            "volume_id": vol_id,
            "reason": "ok",
        }

    if not target.exists():
        return {
            "ok": False,
            "path": str(target),
            "is_removable": False,
            "mounted": False,
            "volume_id": "",
            "reason": "path_not_found",
        }
    vol_id = _path_volume_id(target)
    if expected_volume_id and vol_id != expected_volume_id:
        return {
            "ok": False,
            "path": str(target),
            "is_removable": False,
            "mounted": True,
            "volume_id": vol_id,
            "reason": "volume_mismatch",
        }
    return {
        "ok": True,
        "path": str(target),
        "is_removable": False,
        "mounted": True,
        "volume_id": vol_id,
        "reason": "ok",
    }


def _volume_label(path: Path, home: Path, lib_label: str = "") -> str:
    if lib_label:
        return lib_label
    try:
        resolved = path.resolve(strict=False)
        if resolved == home or resolved.is_relative_to(home):
            return "内置存储"
        if str(resolved).startswith(("/run/media/", "/media/")):
            return resolved.name or "外置存储"
    except OSError:
        pass
    return path.name or "存储卷"


def _record_freed_volume(
    freed_by_volume: dict[str, dict],
    path: Path,
    size_bytes: int,
    *,
    home: Path,
    label: str = "",
) -> None:
    if size_bytes <= 0:
        return
    vol_id = _path_volume_id(path) or _path_volume_id(path.parent) or "unknown"
    entry = freed_by_volume.get(vol_id)
    if entry is None:
        entry = {
            "volume_id": vol_id,
            "label": _volume_label(path, home, label),
            "freed_bytes": 0,
        }
        freed_by_volume[vol_id] = entry
    entry["freed_bytes"] += int(size_bytes)


def overview(home, state, download_path=None, *, media_root=Path("/run/media")):
    home, state = Path(home).resolve(), Path(state).resolve()
    inv = _library_inventory(home, media_root)
    libraries = inv["libraries"]
    installed = _installed_appids(
        state,
        libraries,
        offline_appids=inv["offline_appids"],
        configured_appids=inv["configured_appids"],
    )
    disk = shutil.disk_usage(state if state.is_dir() else home)
    downloads = {state / "downloads"}
    if download_path:
        downloads.add(Path(download_path).expanduser().resolve())

    volumes_map: dict[str, dict] = {}
    lib_vol_map: dict[str, str] = {}
    for entry in inv.get("library_entries") or ():
        if entry.get("online") is False:
            continue
        lib_p = Path(entry["path"])
        vol_id = str(entry.get("volume_id") or _path_volume_id(lib_p) or f"path:{lib_p}")
        lib_vol_map[str(lib_p)] = vol_id
        try:
            usage = shutil.disk_usage(lib_p)
            v_total, v_free = int(usage.total), int(usage.free)
        except OSError:
            v_total, v_free = 0, 0
        vol_rec = volumes_map.get(vol_id)
        if vol_rec is None:
            vol_rec = {
                "volume_id": vol_id,
                "label": _volume_label(lib_p, home, str(entry.get("label") or "")),
                "mount_path": str(lib_p),
                "is_removable": str(lib_p).startswith(("/run/media/", "/media/")),
                "online": True,
                "disk_total_bytes": v_total,
                "disk_free_bytes": v_free,
                "steam_shadercache_bytes": 0,
                "steam_compatdata_bytes": 0,
                "orphaned_shadercache_bytes": 0,
                "orphaned_compatdata_bytes": 0,
                "library_paths": [],
            }
            volumes_map[vol_id] = vol_rec
        if str(lib_p) not in vol_rec["library_paths"]:
            vol_rec["library_paths"].append(str(lib_p))

    home_probe = state if state.is_dir() else home
    home_vol_id = _path_volume_id(home_probe)
    if home_vol_id and home_vol_id not in volumes_map:
        volumes_map[home_vol_id] = {
            "volume_id": home_vol_id,
            "label": "内置存储",
            "mount_path": str(home),
            "is_removable": False,
            "online": True,
            "disk_total_bytes": int(disk.total),
            "disk_free_bytes": int(disk.free),
            "steam_shadercache_bytes": 0,
            "steam_compatdata_bytes": 0,
            "orphaned_shadercache_bytes": 0,
            "orphaned_compatdata_bytes": 0,
            "library_paths": [],
        }

    result = {
        "disk_total_bytes": disk.total,
        "disk_free_bytes": disk.free,
        "deckharbor_cache_bytes": _tree_size(state / "cache"),
        "deckharbor_downloads_bytes": sum(_tree_size(path) for path in downloads),
        "deckharbor_snapshots_bytes": _tree_size(state / "save_snapshots"),
        "deckharbor_logs_bytes": sum(_regular_size(path) for path in _log_paths(state)
                                     if path.parent.resolve() == path.parent),
        "libraries": inv["library_entries"],
        "offline_libraries": inv["offline_libraries"],
        "protons": [
            {"name": path.name, "path": str(path), "is_ge": "ge-proton" in path.name.lower(),
             "size_bytes": _tree_size(path.resolve())}
            for path in _entries(home / ".local/share/Steam/compatibilitytools.d") if path.is_dir()
        ],
    }
    for target, directory in _CACHE_TARGETS.items():
        total = 0
        orphans = []
        for library in libraries:
            root = library / directory
            if not _inside_directory(library, root):
                continue
            lib_vol_id = lib_vol_map.get(str(library)) or _path_volume_id(library)
            lib_vol_label = volumes_map[lib_vol_id]["label"] if lib_vol_id in volumes_map else (library.name or "SteamLibrary")
            for path in _entries(root):
                if not _inside_directory(root, path):
                    continue
                size, mtime_ns = _tree_stats(path)
                total += size
                if lib_vol_id in volumes_map:
                    volumes_map[lib_vol_id][f"steam_{directory}_bytes"] += size
                if (appid := _steam_appid(path.name)) and appid not in installed:
                    canonical = str(path.resolve())
                    vol_id = _path_volume_id(path) or lib_vol_id
                    save_info = classify_prefix_saves(path) if directory == "compatdata" else None
                    token = _compute_preview_token(
                        target,
                        appid,
                        path,
                        size_bytes=size,
                        mtime_ns=mtime_ns,
                        volume_id=vol_id,
                        save_status=save_info["save_status"] if save_info else "",
                    )
                    row = {
                        "appid": appid,
                        "size_bytes": size,
                        "path": str(path),
                        "canonical_path": canonical,
                        "volume_id": vol_id,
                        "volume_label": lib_vol_label,
                        "mtime_ns": mtime_ns,
                        "preview_token": token,
                    }
                    if save_info is not None:
                        row.update(save_info)
                    orphans.append(row)
                    if vol_id in volumes_map:
                        volumes_map[vol_id][f"orphaned_{directory}_bytes"] += size
        result[target] = orphans
        result[f"steam_{directory}_bytes"] = total
    result["volumes"] = list(volumes_map.values())
    return result


@contextmanager
def _directory_fd(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.stat(path, follow_symlinks=False)
        opened = os.fstat(fd)
        if path.resolve() != path or (info.st_dev, info.st_ino) != (opened.st_dev, opened.st_ino):
            raise ValueError("Storage directory changed during cleanup")
        yield fd
    finally:
        os.close(fd)


def _remove_tree(root, path):
    with _directory_fd(root) as fd:
        if not _inside_directory(root, path):
            raise ValueError("Invalid cleanup directory")
        for directory, _, _ in os.walk(path, onerror=_raise):
            if os.path.ismount(directory):
                raise ValueError("Cleanup directory contains a mount point")
        size = _tree_size(path)
        shutil.rmtree(path.name, dir_fd=fd)
        return size


def quarantine_tree(root, path, quarantine_dir):
    """将待清理目录移入隔离区并写入恢复元数据，而非直接永久删除。"""
    root = Path(root).resolve()
    path = Path(path)
    quarantine_dir = Path(quarantine_dir).resolve()
    with _directory_fd(root):
        if not _inside_directory(root, path):
            raise ValueError("Invalid quarantine directory")
        for directory, _, _ in os.walk(path, onerror=_raise):
            if os.path.ismount(directory):
                raise ValueError("Quarantine directory contains a mount point")
        size = _tree_size(path)
        vol_id = _path_volume_id(path)
        quarantine_dir.mkdir(parents=True, exist_ok=True)
        qid = f"{int(time.time() * 1000)}_{path.name}_{uuid.uuid4().hex[:8]}"
        entry_dir = quarantine_dir / qid
        payload_dir = entry_dir / "data"
        entry_dir.mkdir(parents=True, exist_ok=False)
        try:
            shutil.move(str(path), str(payload_dir))
            meta = {
                "quarantine_id": qid,
                "name": path.name,
                "original_path": str(path.resolve(strict=False)),
                "original_root": str(root),
                "quarantined_path": str(payload_dir),
                "size_bytes": size,
                "volume_id": vol_id,
                "quarantined_at": time.time(),
            }
            meta_tmp = entry_dir / ".meta.json.tmp"
            meta_tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(meta_tmp, entry_dir / "meta.json")
        except Exception:
            if payload_dir.exists() and not path.exists():
                try:
                    shutil.move(str(payload_dir), str(path))
                except Exception:
                    pass
            shutil.rmtree(entry_dir, ignore_errors=True)
            raise
    return meta


def export_prefix(prefix, dest_dir):
    """导出 Proton prefix 到目标目录的 tar.gz 压缩包（跳过符号链接防路径逃逸）。"""
    prefix_path = Path(prefix).resolve()
    dest = Path(dest_dir).resolve()
    if prefix_path.is_symlink() or not prefix_path.is_dir():
        raise ValueError("Invalid prefix directory")
    for directory, _, _ in os.walk(prefix_path, onerror=_raise):
        if os.path.ismount(directory):
            raise ValueError("Prefix contains a mount point")
    dest.mkdir(parents=True, exist_ok=True)
    archive_name = f"prefix_{prefix_path.name}_{int(time.time())}_{uuid.uuid4().hex[:6]}.tar.gz"
    archive_path = dest / archive_name
    tmp_archive = dest / f".{archive_name}.tmp"
    file_count = 0
    try:
        with tarfile.open(tmp_archive, "w:gz") as tar:
            for directory, dirs, files in os.walk(prefix_path):
                dir_path = Path(directory)
                dirs[:] = [d for d in sorted(dirs) if not (dir_path / d).is_symlink()]
                for name in sorted(files):
                    fpath = dir_path / name
                    if fpath.is_symlink() or not fpath.is_file():
                        continue
                    rel = fpath.relative_to(prefix_path)
                    tar.add(fpath, arcname=str(Path(prefix_path.name) / rel), recursive=False)
                    file_count += 1
        os.replace(tmp_archive, archive_path)
    finally:
        if tmp_archive.exists():
            tmp_archive.unlink(missing_ok=True)

    digest = hashlib.sha256()
    with open(archive_path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return {
        "ok": True,
        "appid": prefix_path.name,
        "archive_path": str(archive_path),
        "file_count": file_count,
        "size_bytes": archive_path.stat().st_size,
        "sha256": digest.hexdigest(),
    }


def restore_quarantined(state, quarantine_id):
    """从隔离区恢复指定目录到其原始位置。"""
    state_dir = Path(state).resolve()
    qid = str(quarantine_id or "").strip()
    if not qid or not re.fullmatch(r"[A-Za-z0-9._-]+", qid) or qid in (".", ".."):
        raise ValueError("Invalid quarantine_id")
    quarantine_root = state_dir / "quarantine"
    entry_dir = quarantine_root / qid
    if not _inside_directory(quarantine_root, entry_dir):
        raise ValueError("Quarantine entry not found")
    meta_path = entry_dir / "meta.json"
    data_dir = entry_dir / "data"
    if not meta_path.is_file() or not data_dir.is_dir() or data_dir.is_symlink():
        raise ValueError("Corrupt quarantine entry")
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    original_root = Path(str(meta.get("original_root", "") or "")).resolve()
    original_path = Path(str(meta.get("original_path", "") or ""))
    if not original_root.is_dir() or original_root.is_symlink():
        raise ValueError("Original root directory unavailable")
    if original_path.parent.resolve() != original_root or original_path.name in ("", ".", ".."):
        raise ValueError("Invalid restore destination")
    restore_target = original_root / original_path.name
    if restore_target.exists() or restore_target.is_symlink():
        raise ValueError("Restore destination already exists")
    shutil.move(str(data_dir), str(restore_target))
    shutil.rmtree(entry_dir, ignore_errors=True)
    return {
        "ok": True,
        "quarantine_id": qid,
        "restored_path": str(restore_target),
        "size_bytes": int(meta.get("size_bytes", 0) or 0),
    }


def _raise(error):
    raise error


def _clean_logs(state):
    freed = 0
    for path in _log_paths(state):
        if path.resolve() != path or not path.is_file():
            continue
        with _directory_fd(path.parent) as fd:
            if path.name in {"plugin.log.1", "plugin.log.2"}:
                freed += os.stat(path.name, dir_fd=fd, follow_symlinks=False).st_size
                os.unlink(path.name, dir_fd=fd)
            else:
                file = os.open(path.name, os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
                try:
                    info = os.fstat(file)
                    if stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                        os.ftruncate(file, 0)
                        freed += info.st_size
                finally:
                    os.close(file)
    return freed


def clean(home, state, payload, *, media_root=Path("/run/media")):
    home, state = Path(home).resolve(), Path(state).resolve()
    raw_targets = payload.get("targets")
    raw_orphan_items = payload.get("orphan_items")
    selected = [] if payload.get("orphan_appids") is None else payload.get("orphan_appids")

    if raw_targets is None:
        if raw_orphan_items is not None:
            targets = []
        else:
            raise ValueError("targets must be a list of strings")
    elif not isinstance(raw_targets, list) or not all(isinstance(t, str) for t in raw_targets):
        raise ValueError("targets must be a list of strings")
    else:
        targets = raw_targets

    if not isinstance(selected, list) or not all(isinstance(appid, str) for appid in selected):
        raise ValueError("orphan_appids must be a list of strings")
    if raw_orphan_items is not None:
        if not isinstance(raw_orphan_items, list) or not all(isinstance(it, dict) for it in raw_orphan_items):
            raise ValueError("orphan_items must be a list of dicts")
    orphan_items = list(raw_orphan_items or [])

    cleaned, skipped, skipped_details, failed_details, quarantined = [], [], [], [], []
    freed_by_volume: dict[str, dict] = {}
    needs_repreview = False
    freed = 0
    with _CLEAN_LOCK:
        need_inventory = bool(_CACHE_TARGETS.keys() & set(targets)) or bool(orphan_items)
        inv = _library_inventory(home, media_root) if need_inventory else None
        libraries = inv["libraries"] if inv else []
        installed = (
            _installed_appids(
                state,
                libraries,
                offline_appids=inv["offline_appids"],
                configured_appids=inv["configured_appids"],
            )
            if need_inventory
            else set()
        )
        offline_appids = inv["offline_appids"] if inv else set()

        handled_targets_via_items = set()
        for entry in orphan_items:
            appid = str(entry.get("appid", "") or "").strip()
            raw_path = str(entry.get("path", "") or "").strip()
            token = str(entry.get("preview_token", "") or "").strip()
            explicit_target = str(entry.get("target", "") or "").strip()
            if explicit_target in _CACHE_TARGETS:
                target = explicit_target
            else:
                parent_name = Path(raw_path).parent.name.lower() if raw_path else ""
                target = next((k for k, v in _CACHE_TARGETS.items() if v == parent_name), "")
            if target not in _CACHE_TARGETS:
                skipped.append("invalid_target")
                skipped_details.append({"appid": appid, "path": raw_path, "reason": "invalid_target"})
                continue
            handled_targets_via_items.add(target)
            item_label = f"{target}:{appid}"
            if not _steam_appid(appid):
                skipped.append(item_label)
                skipped_details.append({"target": target, "appid": appid, "path": raw_path, "reason": "invalid_appid"})
                continue
            if appid in offline_appids:
                skipped.append("offline_library")
                skipped_details.append({"target": target, "appid": appid, "path": raw_path, "reason": "offline_library"})
                continue
            if appid in installed:
                skipped.append(item_label)
                skipped_details.append({"target": target, "appid": appid, "path": raw_path, "reason": "installed_appid"})
                continue

            if not raw_path:
                skipped.append("path_mismatch")
                skipped_details.append({"target": target, "appid": appid, "path": raw_path, "reason": "path_mismatch"})
                continue
            req_path = Path(raw_path)
            if req_path.is_symlink():
                skipped.append("path_mismatch")
                skipped_details.append({"target": target, "appid": appid, "path": raw_path, "reason": "path_mismatch"})
                continue
            req_canonical = str(req_path.resolve(strict=False))

            matched_root = None
            matched_path = None
            for library in libraries:
                root = library / _CACHE_TARGETS[target]
                cand = root / appid
                if _inside_directory(library, root) and _inside_directory(root, cand):
                    if str(cand.resolve()) == req_canonical:
                        matched_root = root
                        matched_path = cand
                        break
            if matched_path is None:
                skipped.append("path_mismatch")
                skipped_details.append({"target": target, "appid": appid, "path": raw_path, "reason": "path_mismatch"})
                continue

            current_token = _compute_preview_token(target, appid, matched_path)
            if not token or token != current_token:
                needs_repreview = True
                skipped.append("stale_preview")
                skipped_details.append({"target": target, "appid": appid, "path": raw_path, "reason": "stale_preview"})
                continue

            mode = str(entry.get("mode", "") or "").strip().lower()
            if not mode:
                mode = "quarantine" if target == "orphaned_compatdata" else "delete"
            if mode not in {"quarantine", "delete"}:
                skipped.append("invalid_mode")
                skipped_details.append({"target": target, "appid": appid, "path": raw_path, "reason": "invalid_mode"})
                continue

            try:
                if mode == "quarantine":
                    q_meta = quarantine_tree(matched_root, matched_path, state / "quarantine")
                    # A rename on the same filesystem releases no file blocks.
                    moved_across = q_meta["volume_id"] != _path_volume_id(state / "quarantine")
                    removed_sz = int(q_meta["size_bytes"]) if moved_across else 0
                    freed += removed_sz
                    quarantined.append(q_meta)
                else:
                    removed_sz = int(_remove_tree(matched_root, matched_path))
                    freed += removed_sz
                _record_freed_volume(freed_by_volume, matched_root, removed_sz, home=home)
                cleaned.append(item_label)
            except (OSError, ValueError) as exc:
                skipped.append(str(matched_path))
                skipped_details.append({"target": target, "appid": appid, "path": str(matched_path), "reason": str(exc)})
                failed_details.append({"target": target, "appid": appid, "path": str(matched_path), "reason": str(exc)})

        for target in dict.fromkeys(targets):
            if target in _CACHE_TARGETS:
                if not selected:
                    if target not in handled_targets_via_items:
                        skipped.append(target)
                    continue
                for appid in dict.fromkeys(selected):
                    item = f"{target}:{appid}"
                    if not _steam_appid(appid):
                        skipped.append(item)
                        continue
                    if appid in offline_appids:
                        skipped.append("offline_library")
                        skipped.append(item)
                        skipped_details.append({"target": target, "appid": appid, "reason": "offline_library"})
                        continue
                    if appid in installed:
                        skipped.append(item)
                        continue

                    matches = []
                    for library in libraries:
                        root = library / _CACHE_TARGETS[target]
                        path = root / appid
                        if _inside_directory(library, root) and _inside_directory(root, path):
                            matches.append((root, path))

                    if not matches:
                        skipped.append(item)
                        continue
                    if len(matches) > 1:
                        skipped.append("ambiguous_multi_disk_appid")
                        skipped.append(item)
                        skipped_details.append({
                            "target": target,
                            "appid": appid,
                            "paths": [str(p) for _, p in matches],
                            "reason": "ambiguous_multi_disk_appid",
                        })
                        continue
                    if target == "orphaned_compatdata":
                        needs_repreview = True
                        skipped.append("repreview_required_for_compatdata")
                        skipped.append(item)
                        skipped_details.append({
                            "target": target,
                            "appid": appid,
                            "path": str(matches[0][1]),
                            "reason": "repreview_required_for_compatdata",
                        })
                        continue

                    root, path = matches[0]
                    try:
                        removed_sz = int(_remove_tree(root, path))
                        freed += removed_sz
                        _record_freed_volume(freed_by_volume, root, removed_sz, home=home)
                        cleaned.append(item)
                    except (OSError, ValueError) as exc:
                        skipped.append(str(path))
                        skipped.append(item)
                        failed_details.append({"target": target, "appid": appid, "path": str(path), "reason": str(exc)})
            elif target == "cover_cache" or target == "logs":
                try:
                    if target == "logs":
                        removed_sz = int(_clean_logs(state))
                        freed += removed_sz
                        _record_freed_volume(freed_by_volume, state, removed_sz, home=home)
                    else:
                        path = state / "cache/covers"
                        if path.exists() or path.is_symlink():
                            removed_sz = int(_remove_tree(path.parent, path))
                            freed += removed_sz
                            _record_freed_volume(freed_by_volume, state, removed_sz, home=home)
                    cleaned.append(target)
                except (OSError, ValueError) as exc:
                    skipped.append(target)
                    failed_details.append({"target": target, "appid": "", "path": str(state), "reason": str(exc)})
            else:
                skipped.append(target)
    return {
        "freed_bytes": freed,
        "freed_by_volume": list(freed_by_volume.values()),
        "cleaned": cleaned,
        "skipped": skipped,
        "skipped_details": skipped_details,
        "failed_details": failed_details,
        "needs_repreview": needs_repreview,
        "quarantined": quarantined,
    }


def _nearest_existing_dir(target: Path) -> Optional[Path]:
    cur = target
    while True:
        if cur.exists() and cur.is_dir():
            return cur
        if cur.parent == cur:
            return None
        cur = cur.parent


def volume_info_for_path(path_str: str, *, media_root: str = "/run/media") -> dict:
    """返回目录所在卷的挂载状态、卷标与真实可用空间（不新建目录）。"""
    mount = validate_storage_mount_path(path_str, media_root=media_root)
    raw = str(path_str or "").strip()
    if not raw:
        return {**mount, "free_bytes": 0, "total_bytes": 0, "label": "", "dev": None}

    target = Path(raw).expanduser().resolve(strict=False)
    is_removable = bool(mount.get("is_removable"))
    mounted = bool(mount.get("mounted"))

    # 未挂载的可移动介质必须显示 0 可用空间并阻断写入，绝不借用 rootfs 空间误报可用
    if is_removable and not mounted:
        return {
            **mount,
            "free_bytes": 0,
            "total_bytes": 0,
            "label": target.name or str(target),
            "dev": None,
        }

    probe = _nearest_existing_dir(target)
    free_bytes = 0
    total_bytes = 0
    dev = None
    vol_id = str(mount.get("volume_id", "") or "")
    if probe is not None:
        try:
            usage = shutil.disk_usage(probe)
            free_bytes = int(usage.free)
            total_bytes = int(usage.total)
            dev = int(os.stat(probe).st_dev)
            if not vol_id:
                vol_id = _path_volume_id(probe)
        except OSError:
            pass
    label = target.name if is_removable else "内置存储"
    return {
        "ok": not (is_removable and not mounted),
        "path": str(target),
        "is_removable": is_removable,
        "mounted": mounted if is_removable else (probe is not None),
        "volume_id": vol_id,
        "reason": mount.get("reason", ""),
        "label": label,
        "free_bytes": free_bytes,
        "total_bytes": total_bytes,
        "dev": dev,
    }


def estimate_install_space(
    download_dir: str,
    install_dir: str,
    *,
    download_bytes: Optional[int] = None,
    install_bytes: Optional[int] = None,
    has_archives: bool = True,
    media_root: str = "/run/media",
) -> dict:
    """按实际目标卷估算下载、暂存与安装空间需求，未知体积绝不用下载体积代替。"""
    dl_known = download_bytes is not None and int(download_bytes) > 0
    inst_known = install_bytes is not None and int(install_bytes) > 0
    dl_req = int(download_bytes) if dl_known else None
    inst_req = int(install_bytes) if inst_known else None

    dl_vol = volume_info_for_path(download_dir, media_root=media_root)
    inst_vol = volume_info_for_path(install_dir, media_root=media_root)

    same_volume = False
    if dl_vol.get("dev") is not None and inst_vol.get("dev") is not None:
        same_volume = dl_vol["dev"] == inst_vol["dev"]
    elif dl_vol.get("volume_id") and inst_vol.get("volume_id"):
        same_volume = dl_vol["volume_id"] == inst_vol["volume_id"]
    elif dl_vol.get("path") and inst_vol.get("path"):
        same_volume = dl_vol["path"] == inst_vol["path"]

    if has_archives:
        staging_req = inst_req if inst_known else None
    else:
        staging_req = 0

    if same_volume:
        if dl_known and inst_known:
            same_peak = int(dl_req) + int(inst_req)
        elif dl_known:
            # 未知解压/安装体积：仅知道至少需要下载空间（外加解压目标），保留为未知 Peak + 标注
            same_peak = None
        else:
            same_peak = None
    else:
        same_peak = None

    dl_free = int(dl_vol.get("free_bytes", 0) or 0)
    inst_free = int(inst_vol.get("free_bytes", 0) or 0)

    dl_ok = bool(dl_vol.get("ok")) and (not dl_known or dl_free >= int(dl_req or 0))
    inst_ok = bool(inst_vol.get("ok")) and (not inst_known or inst_free >= int(inst_req or 0))
    peak_ok = True
    if same_volume and same_peak is not None:
        peak_ok = bool(dl_vol.get("ok")) and dl_free >= same_peak
    elif same_volume and dl_known:
        peak_ok = bool(dl_vol.get("ok")) and dl_free >= int(dl_req or 0)

    sufficient = dl_ok and inst_ok and peak_ok
    warnings: list[str] = []
    if dl_vol.get("is_removable") and not dl_vol.get("mounted"):
        warnings.append("download_volume_unmounted")
    elif dl_known and dl_free < int(dl_req or 0):
        warnings.append("download_space_insufficient")
    if inst_vol.get("is_removable") and not inst_vol.get("mounted"):
        warnings.append("install_volume_unmounted")
    elif inst_known and inst_free < int(inst_req or 0):
        warnings.append("install_space_insufficient")
    if same_volume and same_peak is not None and dl_free < same_peak:
        warnings.append("same_volume_peak_insufficient")
    if has_archives and not inst_known:
        warnings.append("install_size_unknown")
    if not dl_known:
        warnings.append("download_size_unknown")

    return {
        "download_bytes": dl_req,
        "download_known": dl_known,
        "install_bytes": inst_req,
        "install_known": inst_known,
        "staging_bytes": staging_req,
        "same_volume": same_volume,
        "same_volume_peak_bytes": same_peak,
        "download_volume": dl_vol,
        "install_volume": inst_vol,
        "sufficient": sufficient,
        "warnings": warnings,
    }
