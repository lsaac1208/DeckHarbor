"""Local save snapshots for installed games, with checked and reversible restores."""

import asyncio
from contextlib import ExitStack
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tarfile
import tempfile
from threading import Lock
import uuid

from cloud_save import EMULATOR_SAVE_PATHS, SaveScanner, _is_save_file, _scan_common_pc_save_paths
from installed_games import load_installed_games
from library_state import atomic_json


_MAX_SNAPSHOTS = 5
_LOCK = Lock()
_ID = re.compile(r"[0-9a-f]{32}")
_PUBLIC_FIELDS = ("snapshot_id", "created_at", "label", "size_bytes", "file_count")


def _canonical_root(path):
    path = Path(path)
    if not path.is_absolute() or path.is_symlink():
        return None
    return path.resolve()


def _save_roots(paths):
    roots = {}
    for raw in paths:
        if (path := _canonical_root(raw)) is None or path == path.parent:
            continue
        if path.is_file():
            roots[path] = True
        elif path.is_dir() or not path.exists():
            roots[path] = False
    return _without_nested_roots(roots)


def _without_nested_roots(roots):
    ordered = sorted(roots, key=lambda path: (len(path.parts), str(path)))
    return {
        path: roots[path] for path in ordered
        if not any(parent in roots and not roots[parent] for parent in path.parents)
    }


def _local_save_roots(install_dir):
    if not install_dir:
        return {}
    base = Path(install_dir).expanduser()
    if not base.is_absolute() or not base.is_dir():
        return {}
    return _save_roots(base / name for name in ("saves", "save", "savedata", "SaveData"))


async def discover_games(install_base, game_id=None, *, restoring=False):
    installed = await asyncio.to_thread(load_installed_games)
    scanner = SaveScanner()
    games = {}
    for row in installed:
        gid = str(row.get("game_id") or "")
        if not gid or (game_id is not None and gid != game_id):
            continue
        title = str(row.get("title") or row.get("title_zh") or gid)
        platform = str(row.get("platform") or "pc")
        additional_roots = {}
        if platform in EMULATOR_SAVE_PATHS or row.get("game_type") in {"emulator_rom", "emulator_tool", "emulator"}:
            paths = await asyncio.to_thread(scanner.scan_emulator_saves, platform, install_base=install_base)
            if platform in {"ps3", "psp"}:
                broad_dir = "dev_hdd0" if platform == "ps3" else "PSP"
                paths = [path for path in paths if Path(path).name != broad_dir]
            if restoring:
                additional_roots = await asyncio.to_thread(_save_roots, EMULATOR_SAVE_PATHS.get(platform, []))
        else:
            try:
                appid = int(row.get("steam_appid") or 0) & 0xffffffff
            except (TypeError, ValueError):
                appid = 0
            install_dir = str(row.get("install_dir") or "")
            paths = await scanner.scan_pc_game_saves(title, appid, install_dir)
            if not paths or restoring:
                common = await asyncio.to_thread(_scan_common_pc_save_paths, title, install_dir, appid)
                if not paths:
                    paths = common
                if restoring:
                    additional_roots = await asyncio.to_thread(_save_roots, common)
                    additional_roots.update(await asyncio.to_thread(_local_save_roots, install_dir))
        roots = await asyncio.to_thread(_save_roots, paths)
        games[gid] = {
            "game_id": gid, "title": title, "platform": platform,
            "roots": roots, "restore_roots": {**additional_roots, **roots},
        }
    if game_id is not None and game_id not in games:
        raise ValueError("Installed game not found")
    return games


def _game_directory(state, game_id):
    name = game_id if re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", game_id) else (
        "%" + hashlib.sha256(game_id.encode("utf-8")).hexdigest()
    )
    root = Path(state).resolve() / "save_snapshots" / name
    if root.resolve() != root or root.is_symlink():
        raise ValueError("Invalid snapshot directory")
    return root


def _snapshot_paths(directory, snapshot_id):
    if not isinstance(snapshot_id, str) or not _ID.fullmatch(snapshot_id):
        raise ValueError("Invalid snapshot ID")
    paths = (directory / f"{snapshot_id}.tar.gz", directory / f"{snapshot_id}.json")
    if any(path.is_symlink() or path.resolve() != path for path in paths):
        raise ValueError("Invalid snapshot path")
    return paths


def _public(metadata):
    return {key: metadata[key] for key in _PUBLIC_FIELDS}


def _read_metadata(directory, snapshot_id):
    archive, path = _snapshot_paths(directory, snapshot_id)
    if not archive.is_file() or not path.is_file():
        raise ValueError("Snapshot not found")
    metadata = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(metadata, dict) or metadata.get("snapshot_id") != snapshot_id
            or not all(isinstance(metadata.get(key), str) for key in ("created_at", "label"))
            or not all(type(metadata.get(key)) is int and metadata[key] >= 0 for key in ("file_count", "size_bytes"))
            or not isinstance(metadata.get("roots"), list)):
        raise ValueError("Invalid snapshot metadata")
    return archive, metadata


def _snapshots(directory):
    entries = []
    for path in directory.glob("*.json"):
        try:
            _, metadata = _read_metadata(directory, path.stem)
            entries.append(_public(metadata))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return sorted(entries, key=lambda entry: (entry["created_at"], entry["snapshot_id"]), reverse=True)


def list_snapshots(state, games):
    with _LOCK:
        return {"games": [
            {"game_id": gid, "title": game["title"], "platform": game["platform"],
             "save_paths": [str(path) for path in game["roots"]],
             "snapshots": _snapshots(_game_directory(state, gid))}
            for gid, game in games.items()
        ]}


def _remove_snapshot(directory, snapshot_id):
    archive, metadata = _snapshot_paths(directory, snapshot_id)
    if not archive.is_file() and not metadata.is_file():
        raise ValueError("Snapshot not found")
    metadata.unlink(missing_ok=True)
    archive.unlink(missing_ok=True)


def delete_snapshot(state, game_id, snapshot_id):
    with _LOCK:
        _remove_snapshot(_game_directory(state, game_id), snapshot_id)
    return {"deleted": True}


def _prune(directory):
    for metadata in _snapshots(directory)[_MAX_SNAPSHOTS:]:
        _remove_snapshot(directory, metadata["snapshot_id"])


def _try_lstat(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _save_files(root, is_file):
    if root.resolve() != root:
        raise ValueError("Save root changed")
    if not root.exists():
        return
    if is_file:
        yield root, root.name
        return
    for directory, dirs, files in os.walk(root, onerror=_raise):
        parent = Path(directory)
        dirs[:] = [name for name in sorted(dirs) if not (parent / name).is_symlink()]
        for name in sorted(files):
            file = parent / name
            relative = file.relative_to(root).as_posix()
            info = _try_lstat(file)
            if info and stat.S_ISREG(info.st_mode) and _is_save_file("/" + relative.lower()):
                yield file, relative


def _raise(error):
    raise error


def _archive_file(tar, file, member):
    if file.resolve() != file:
        raise ValueError("Save path changed")
    fd = os.open(file, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("Save path is not a regular file")
        entry = tarfile.TarInfo(member)
        entry.size = info.st_size
        entry.mtime = info.st_mtime
        entry.mode = stat.S_IMODE(info.st_mode) & 0o777
        tar.addfile(entry, handle)


def _create(directory, roots, label, *, absent=(), allow_empty=False):
    directory.mkdir(parents=True, exist_ok=True)
    snapshot_id = uuid.uuid4().hex
    archive, descriptor = _snapshot_paths(directory, snapshot_id)
    fd, temporary = tempfile.mkstemp(dir=directory, suffix=".tar.gz.tmp")
    os.close(fd)
    temporary = Path(temporary)
    count = 0
    try:
        with tarfile.open(temporary, "w:gz") as tar:
            for index, (root, is_file) in enumerate(roots.items()):
                for file, relative in _save_files(root, is_file):
                    _archive_file(tar, file, f"{index}/{relative}")
                    count += 1
        if not count and not allow_empty:
            raise ValueError("No save files were found")
        metadata = {
            "snapshot_id": snapshot_id, "created_at": datetime.now(timezone.utc).isoformat(),
            "label": label, "size_bytes": temporary.stat().st_size, "file_count": count,
            "roots": [{"path": str(path), "is_file": is_file} for path, is_file in roots.items()],
            "absent": list(absent),
        }
        os.replace(temporary, archive)
        try:
            atomic_json(descriptor, metadata)
        except BaseException:
            archive.unlink(missing_ok=True)
            raise
        return _public(metadata)
    finally:
        temporary.unlink(missing_ok=True)


def create_snapshot(state, game, label=""):
    if not isinstance(label, str):
        raise ValueError("Snapshot label must be a string")
    with _LOCK:
        directory = _game_directory(state, game["game_id"])
        metadata = _create(directory, game["roots"], label)
        _prune(directory)
        return metadata


def _member_target(name, roots):
    if not isinstance(name, str):
        raise ValueError("Invalid snapshot member name")
    parts = name.split("/")
    if ("\\" in name or "\x00" in name
            or any(part in {"", ".", ".."} for part in parts) or len(parts) < 2
            or not re.fullmatch(r"[0-9]{1,8}", parts[0]) or int(parts[0]) >= len(roots)):
        raise ValueError(f"Invalid snapshot member: {name!r}")
    root, is_file = roots[int(parts[0])]
    if is_file:
        if parts[1:] != [root.name]:
            raise ValueError("Snapshot member does not match its save file")
        target = root
    else:
        target = root.joinpath(*parts[1:])
    if target.resolve() != target:
        raise ValueError("Snapshot target contains a symbolic link")
    return target


def _stage_archive(archive, metadata, allowed, staging):
    roots = []
    for row in metadata["roots"]:
        root = Path(row["path"])
        is_file = row["is_file"]
        if root not in allowed or is_file is not allowed[root]:
            known_parent = any(parent in allowed and not allowed[parent] for parent in root.parents)
            if is_file is not True or not known_parent or root.exists() or root.resolve() != root:
                raise ValueError("A snapshot save path is no longer available")
        roots.append((root, is_file))

    staged = {}
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            if member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE):
                raise ValueError("Snapshot archive contains a non-regular file")
            target = _member_target(member.name, roots)
            if target in staged:
                raise ValueError("Duplicate snapshot target")
            path = staging / str(len(staged))
            with tar.extractfile(member) as source, path.open("wb") as dest:
                shutil.copyfileobj(source, dest)
            staged[target] = (path, member.mode & 0o777)
    if len(staged) != metadata["file_count"]:
        raise ValueError("Snapshot file count does not match")
    restored_files = len(staged)
    absent = metadata.get("absent", [])
    if not isinstance(absent, list):
        raise ValueError("Invalid snapshot metadata")
    for name in absent:
        target = _member_target(name, roots)
        if target in staged:
            raise ValueError("Duplicate snapshot target")
        staged[target] = (None, None)
    for target in staged:
        if any(parent in staged for parent in target.parents):
            raise ValueError("Snapshot target conflicts with a directory")
    return staged, restored_files


def _make_parents(path, created):
    if path.is_dir():
        return
    _make_parents(path.parent, created)
    path.mkdir()
    created.append(path)


def _temporary_file(parent, cleanup):
    fd, path = tempfile.mkstemp(dir=parent, prefix=".save-", suffix=".deckharbor.tmp")
    os.close(fd)
    path = Path(path)
    cleanup.callback(path.unlink, missing_ok=True)
    return path


def _install_files(staged):
    created, committed = [], []
    try:
        with ExitStack() as cleanup:
            replacements = []
            for target, (source, mode) in staged.items():
                if target.resolve() != target:
                    raise ValueError("Snapshot target changed")
                info = _try_lstat(target)
                if info and not stat.S_ISREG(info.st_mode):
                    raise ValueError("Snapshot target is not a regular file")
                incoming = None
                if source is not None:
                    _make_parents(target.parent, created)
                    incoming = _temporary_file(target.parent, cleanup)
                    shutil.copyfile(source, incoming)
                    incoming.chmod(mode)
                old = None
                if info:
                    old = _temporary_file(target.parent, cleanup)
                    shutil.copy2(target, old, follow_symlinks=False)
                replacements.append((incoming, target, old))
            try:
                for incoming, target, old in replacements:
                    if target.resolve() != target:
                        raise ValueError("Snapshot target changed")
                    if incoming is not None:
                        os.replace(incoming, target)
                        committed.append((target, old))
                    elif old is not None:
                        target.unlink()
                        committed.append((target, old))
            except BaseException:
                for target, old in reversed(committed):
                    if old is None:
                        target.unlink()
                    else:
                        os.replace(old, target)
                raise
    finally:
        for directory in reversed(created):
            try:
                directory.rmdir()
            except OSError:
                pass


def _absent_members(staged, roots):
    for target in staged:
        if _try_lstat(target) is not None:
            continue
        for index, (root, is_file) in enumerate(roots.items()):
            if is_file and target == root:
                yield f"{index}/{root.name}"
                break
            if not is_file and target != root and target.is_relative_to(root):
                yield f"{index}/{target.relative_to(root).as_posix()}"
                break


def restore_snapshot(state, game, snapshot_id):
    with _LOCK:
        directory = _game_directory(state, game["game_id"])
        archive, metadata = _read_metadata(directory, snapshot_id)
        with tempfile.TemporaryDirectory(dir=directory) as staging:
            staged, file_count = _stage_archive(archive, metadata, game["restore_roots"], Path(staging))
            roots = {Path(row["path"]): row["is_file"] for row in metadata["roots"]}
            roots = _without_nested_roots({**roots, **game["roots"]})
            backup = _create(directory, roots, "auto-before-restore",
                             absent=_absent_members(staged, roots), allow_empty=True)
            try:
                _install_files(staged)
            finally:
                _prune(directory)
        return {"restored_files": file_count, "backup_snapshot_id": backup["snapshot_id"]}
