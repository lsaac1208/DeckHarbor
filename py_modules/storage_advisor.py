"""Measure DeckHarbor and Steam storage and remove explicitly selected data."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shutil
import stat
from threading import Lock


_CACHE_TARGETS = {"orphaned_shadercache": "shadercache", "orphaned_compatdata": "compatdata"}
_CLEAN_LOCK = Lock()


def _steam_appid(value):
    value = str(value)
    return value if re.fullmatch(r"[1-9][0-9]{0,9}", value) and int(value) <= 2_000_000_000 else None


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


def _tree_size(path):
    if path.is_symlink() or not path.is_dir():
        return 0
    return sum(
        _regular_size(Path(directory) / name)
        for directory, _, names in os.walk(path)
        for name in names
    )


def _steam_libraries(home, media_root):
    return list(dict.fromkeys(
        path.resolve() for path in (
            home / ".local/share/Steam/steamapps",
            *sorted(media_root.glob("*/*/steamapps")),
        ) if path.is_dir()
    ))


def _installed_appids(state, libraries):
    appids = set()
    for library in libraries:
        for path in _entries(library):
            match = re.fullmatch(r"appmanifest_([0-9]+)\.acf", path.name)
            if match and (appid := _steam_appid(match[1])):
                appids.add(appid)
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


def _has_saves(prefix):
    user = prefix / "pfx/drive_c/users/steamuser"
    if user.resolve() != user or not user.is_dir():
        return False
    for directory, dirs, files in os.walk(user):
        dirs[:] = [name for name in dirs if name.lower() not in {"temp", "tmp", "cache", "webcache"}]
        parts = tuple(part.lower() for part in Path(directory).relative_to(user).parts)
        known = (any(part in {"documents", "savegames", "saved games"} for part in parts)
                 or parts[:2] == ("appdata", "locallow"))
        for name in files:
            extension = Path(name).suffix.lower()
            if (extension not in {".tmp", ".temp", ".log"} and not name.startswith(("~", "."))
                    and (known or extension in {".sav", ".save"})
                    and (path := Path(directory) / name).is_file() and not path.is_symlink()):
                return True
    return False


def _inside_directory(root, child):
    return child.is_dir() and child.resolve() == child and child.is_relative_to(root) and child != root


def _log_paths(state):
    return [state / "downloads/aria2.log", state / "aria2.log", state / "plugin.log",
            state / "plugin.log.1", state / "plugin.log.2"]


def overview(home, state, download_path=None, *, media_root=Path("/run/media")):
    home, state = Path(home).resolve(), Path(state).resolve()
    libraries = _steam_libraries(home, media_root)
    installed = _installed_appids(state, libraries)
    disk = shutil.disk_usage(state if state.is_dir() else home)
    downloads = {state / "downloads"}
    if download_path:
        downloads.add(Path(download_path).expanduser().resolve())
    result = {
        "disk_total_bytes": disk.total,
        "disk_free_bytes": disk.free,
        "deckharbor_cache_bytes": _tree_size(state / "cache"),
        "deckharbor_downloads_bytes": sum(_tree_size(path) for path in downloads),
        "deckharbor_snapshots_bytes": _tree_size(state / "save_snapshots"),
        "deckharbor_logs_bytes": sum(_regular_size(path) for path in _log_paths(state)
                                     if path.parent.resolve() == path.parent),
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
            for path in _entries(root):
                if not _inside_directory(root, path):
                    continue
                size = _tree_size(path)
                total += size
                if (appid := _steam_appid(path.name)) and appid not in installed:
                    row = {"appid": appid, "size_bytes": size, "path": str(path)}
                    if directory == "compatdata":
                        row["has_saves"] = _has_saves(path)
                    orphans.append(row)
        result[target] = orphans
        result[f"steam_{directory}_bytes"] = total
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
    targets = payload.get("targets")
    selected = [] if payload.get("orphan_appids") is None else payload.get("orphan_appids")
    if not isinstance(targets, list) or not all(isinstance(t, str) for t in targets):
        raise ValueError("targets must be a list of strings")
    if not isinstance(selected, list) or not all(isinstance(appid, str) for appid in selected):
        raise ValueError("orphan_appids must be a list of strings")
    cleaned, skipped = [], []
    freed = 0
    with _CLEAN_LOCK:
        libraries = _steam_libraries(home, media_root)
        installed = _installed_appids(state, libraries) if _CACHE_TARGETS.keys() & set(targets) else set()
        for target in dict.fromkeys(targets):
            if target in _CACHE_TARGETS:
                for appid in dict.fromkeys(selected):
                    item = f"{target}:{appid}"
                    found = False
                    if _steam_appid(appid) and appid not in installed:
                        for library in libraries:
                            root = library / _CACHE_TARGETS[target]
                            path = root / appid
                            if _inside_directory(library, root) and _inside_directory(root, path):
                                try:
                                    freed += _remove_tree(root, path)
                                    found = True
                                except (OSError, ValueError):
                                    skipped.append(str(path))
                    (cleaned if found else skipped).append(item)
                if not selected:
                    skipped.append(target)
            elif target == "cover_cache" or target == "logs":
                try:
                    if target == "logs":
                        freed += _clean_logs(state)
                    else:
                        path = state / "cache/covers"
                        if path.exists() or path.is_symlink():
                            freed += _remove_tree(path.parent, path)
                    cleaned.append(target)
                except (OSError, ValueError):
                    skipped.append(target)
            else:
                skipped.append(target)
    return {"freed_bytes": freed, "cleaned": cleaned, "skipped": skipped}
