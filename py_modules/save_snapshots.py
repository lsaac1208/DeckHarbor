"""Local save snapshots for installed games, with per-ROM isolation, running guards, and reversible restores."""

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

from cloud_save import EMULATOR_SAVE_PATHS, SaveScanner, _get_emu_save_paths, _is_save_file, _rom_matches_relative, _scan_common_pc_save_paths, classify_save_root
from gamewatch import ensure_game_not_running
from installed_games import load_installed_games
from library_state import atomic_json


_MAX_SNAPSHOTS = 5
_MAX_AUTO_SNAPSHOTS = 5
_LOCK = Lock()
_ID = re.compile(r"[0-9a-f]{32}")
_PUBLIC_FIELDS = (
    "snapshot_id",
    "created_at",
    "label",
    "size_bytes",
    "file_count",
    "scope",
    "affected_games",
    "kind",
    "pinned",
    "game_id",
    "title",
    "platform",
)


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


def _filter_game_rom_saves(rom_path: str, files: list[tuple[Path, str]]) -> list[tuple[Path, str]]:
    if not rom_path:
        return files
    return [(file, rel) for file, rel in files if _rom_matches_relative(rom_path, rel)]


def _shared_games_for_platform(installed: list[dict], target_row: dict, platform: str) -> list[str]:
    titles: list[str] = []
    target_gid = str(target_row.get("game_id") or "")
    for row in installed:
        gid = str(row.get("game_id") or "")
        if not gid or gid.endswith("_emulator"):
            continue
        if str(row.get("platform") or "pc").lower() == platform.lower() or gid == target_gid:
            title = str(row.get("title") or row.get("title_zh") or gid)
            if title not in titles:
                titles.append(title)
    return titles or [str(target_row.get("title") or target_row.get("title_zh") or target_gid)]


async def discover_games(install_base, game_id=None, *, restoring=False, scope="game"):
    if scope not in ("game", "platform"):
        raise ValueError("Invalid snapshot scope")
    installed = await asyncio.to_thread(load_installed_games)
    scanner = SaveScanner()
    games = {}
    for row in installed:
        gid = str(row.get("game_id") or "")
        if not gid or (game_id is not None and gid != game_id):
            continue
        title = str(row.get("title") or row.get("title_zh") or gid)
        platform = str(row.get("platform") or "pc")
        rom_path = str(row.get("rom_path") or "")
        install_dir = str(row.get("install_dir") or "")
        steam_exe = str(row.get("steam_exe") or "")
        game_type = str(row.get("game_type") or "")
        try:
            appid = int(row.get("steam_appid") or 0) & 0xffffffff
        except (TypeError, ValueError):
            appid = 0

        additional_roots = {}
        is_emu = platform in EMULATOR_SAVE_PATHS or game_type in {"emulator_rom", "emulator_tool", "emulator"}
        if is_emu:
            paths = await asyncio.to_thread(scanner.scan_emulator_saves, platform, install_base=install_base)
            if platform in {"ps3", "psp"}:
                broad_dir = "dev_hdd0" if platform == "ps3" else "PSP"
                paths = [path for path in paths if Path(path).name != broad_dir]
            if restoring:
                additional_roots = await asyncio.to_thread(_save_roots, _get_emu_save_paths(platform, emulator_install_base=install_base))
            shared_titles = _shared_games_for_platform(installed, row, platform)
            effective_scope = scope if rom_path else "platform"
            affected = [title] if (effective_scope == "game" and rom_path) else shared_titles
        else:
            paths = await scanner.scan_pc_game_saves(title, appid, install_dir)
            if not paths or restoring:
                common = await asyncio.to_thread(_scan_common_pc_save_paths, title, install_dir, appid)
                if not paths:
                    paths = common
                if restoring:
                    additional_roots = await asyncio.to_thread(_save_roots, common)
                    additional_roots.update(await asyncio.to_thread(_local_save_roots, install_dir))
            effective_scope = "game"
            affected = [title]

        roots = await asyncio.to_thread(_save_roots, paths)
        games[gid] = {
            "game_id": gid,
            "title": title,
            "platform": platform,
            "install_base": str(install_base or ""),
            "install_dir": install_dir,
            "rom_path": rom_path,
            "steam_exe": steam_exe,
            "steam_appid": appid,
            "game_type": game_type,
            "scope": effective_scope,
            "affected_games": affected,
            "roots": roots,
            "restore_roots": {**additional_roots, **roots},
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


def _index_path(state) -> Path:
    return Path(state).resolve() / "save_snapshots" / "snapshot_index.json"


def _read_snapshot_index(state) -> dict:
    path = _index_path(state)
    if not path.is_file():
        return {"version": 1, "games": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("games"), dict):
            return data
    except Exception:
        pass
    return {"version": 1, "games": {}}


def _save_snapshot_index(state, data: dict) -> None:
    try:
        path = _index_path(state)
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_json(path, data)
    except Exception:
        pass


def _update_index_for_game(state, game_info: dict, directory: Path) -> None:
    idx = _read_snapshot_index(state)
    games_map = idx.setdefault("games", {})
    gid = str(game_info.get("game_id") or "")
    if not gid:
        return
    snaps = _snapshots(directory)
    if not snaps:
        games_map.pop(gid, None)
    else:
        games_map[gid] = {
            "game_id": gid,
            "title": str(game_info.get("title") or gid),
            "platform": str(game_info.get("platform") or "pc"),
            "scope": str(game_info.get("scope") or "game"),
            "affected_games": list(game_info.get("affected_games") or [game_info.get("title") or gid]),
            "save_paths": [str(p) for p in (game_info.get("roots") or ())],
            "directory": directory.name,
            "snapshots": snaps,
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }
    idx["version"] = 1
    _save_snapshot_index(state, idx)


def _find_existing_game_directory(state, game_id: str) -> Path:
    direct = _game_directory(state, game_id)
    if direct.is_dir():
        return direct
    idx = _read_snapshot_index(state)
    entry = (idx.get("games") or {}).get(game_id)
    if isinstance(entry, dict) and entry.get("directory"):
        root = Path(state).resolve() / "save_snapshots" / str(entry["directory"])
        if root.is_dir() and root.resolve() == root and not root.is_symlink():
            return root
    snap_root = Path(state).resolve() / "save_snapshots"
    if snap_root.is_dir():
        for sub in snap_root.iterdir():
            if not sub.is_dir() or sub.is_symlink():
                continue
            for meta_file in sub.glob("*.json"):
                try:
                    raw = json.loads(meta_file.read_text(encoding="utf-8"))
                    if isinstance(raw, dict) and str(raw.get("game_id") or "") == game_id:
                        return sub
                except Exception:
                    continue
    return direct


def _slot_counts(entries: list[dict]) -> dict:
    manual_count = sum(1 for item in entries if str(item.get("kind") or "manual") != "auto" and not item.get("pinned"))
    auto_count = sum(1 for item in entries if str(item.get("kind") or "manual") == "auto" and not item.get("pinned"))
    pinned_count = sum(1 for item in entries if item.get("pinned"))
    return {
        "manual_count": manual_count,
        "manual_limit": _MAX_SNAPSHOTS,
        "manual_remaining": max(0, _MAX_SNAPSHOTS - manual_count),
        "auto_count": auto_count,
        "auto_limit": _MAX_AUTO_SNAPSHOTS,
        "auto_remaining": max(0, _MAX_AUTO_SNAPSHOTS - auto_count),
        "pinned_count": pinned_count,
    }


def _public(metadata):
    out = {
        "snapshot_id": metadata["snapshot_id"],
        "created_at": metadata["created_at"],
        "label": metadata["label"],
        "size_bytes": metadata["size_bytes"],
        "file_count": metadata["file_count"],
        "scope": metadata.get("scope") or "game",
        "affected_games": list(metadata.get("affected_games") or []),
        "kind": str(metadata.get("kind") or ("auto" if metadata.get("label") == "auto-before-restore" else "manual")),
        "pinned": bool(metadata.get("pinned", False)),
    }
    for extra in ("game_id", "title", "platform"):
        if metadata.get(extra):
            out[extra] = metadata[extra]
    return out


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
        rows = []
        seen_dirs: set[str] = set()
        idx = _read_snapshot_index(state)
        index_games = dict(idx.get("games") or {})

        for gid, game in games.items():
            gdir = _game_directory(state, gid)
            seen_dirs.add(gdir.name)
            snaps = _snapshots(gdir)
            slots = _slot_counts(snaps)
            rows.append({
                "game_id": gid,
                "title": game["title"],
                "platform": game["platform"],
                "scope": game.get("scope", "game"),
                "affected_games": list(game.get("affected_games") or [game["title"]]),
                "save_paths": [str(path) for path in game["roots"]],
                "snapshots": snaps,
                "orphaned": False,
                **slots,
            })
            if snaps:
                index_games[gid] = {
                    "game_id": gid,
                    "title": game["title"],
                    "platform": game["platform"],
                    "scope": game.get("scope", "game"),
                    "affected_games": list(game.get("affected_games") or [game["title"]]),
                    "save_paths": [str(path) for path in game["roots"]],
                    "directory": gdir.name,
                    "snapshots": snaps,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }

        # S18: 检索索引与磁盘孤立目录（游戏移除或迁移后的历史快照依然可发现/导出/改绑）
        snap_root = Path(state).resolve() / "save_snapshots"
        dir_to_index = {
            str(entry.get("directory") or ""): entry
            for entry in index_games.values()
            if isinstance(entry, dict) and entry.get("directory")
        }
        if snap_root.is_dir():
            for sub in sorted(snap_root.iterdir(), key=lambda p: p.name):
                if not sub.is_dir() or sub.is_symlink() or sub.name in seen_dirs:
                    continue
                snaps = _snapshots(sub)
                if not snaps:
                    continue
                seen_dirs.add(sub.name)
                idx_entry = dir_to_index.get(sub.name)
                first_meta = {}
                try:
                    _, first_meta = _read_metadata(sub, snaps[0]["snapshot_id"])
                except Exception:
                    pass
                gid = str((idx_entry or {}).get("game_id") or first_meta.get("game_id") or sub.name)
                if gid in games:
                    continue
                title = str((idx_entry or {}).get("title") or first_meta.get("title") or gid)
                platform = str((idx_entry or {}).get("platform") or first_meta.get("platform") or "pc")
                save_paths = list((idx_entry or {}).get("save_paths") or [
                    str(r.get("path")) for r in (first_meta.get("roots") or ()) if isinstance(r, dict) and r.get("path")
                ])
                slots = _slot_counts(snaps)
                rows.append({
                    "game_id": gid,
                    "title": title,
                    "platform": platform,
                    "scope": str((idx_entry or {}).get("scope") or first_meta.get("scope") or "game"),
                    "affected_games": list((idx_entry or {}).get("affected_games") or [title]),
                    "save_paths": save_paths,
                    "snapshots": snaps,
                    "orphaned": True,
                    **slots,
                })
                index_games[gid] = {
                    "game_id": gid,
                    "title": title,
                    "platform": platform,
                    "scope": str((idx_entry or {}).get("scope") or first_meta.get("scope") or "game"),
                    "affected_games": list((idx_entry or {}).get("affected_games") or [title]),
                    "save_paths": save_paths,
                    "directory": sub.name,
                    "snapshots": snaps,
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                }

        if index_games != (idx.get("games") or {}):
            _save_snapshot_index(state, {"version": 1, "games": index_games})

        return {"games": rows}


def _remove_snapshot(directory, snapshot_id):
    archive, metadata = _snapshot_paths(directory, snapshot_id)
    if not archive.is_file() and not metadata.is_file():
        raise ValueError("Snapshot not found")
    metadata.unlink(missing_ok=True)
    archive.unlink(missing_ok=True)


def delete_snapshot(state, game_id, snapshot_id):
    with _LOCK:
        gdir = _find_existing_game_directory(state, game_id)
        _remove_snapshot(gdir, snapshot_id)
        _update_index_for_game(state, {"game_id": game_id}, gdir)
    return {"deleted": True}


def _prune(directory):
    """分池轮转：手动快照与自动恢复备份各自保留独立配额，pinned 永不自动覆盖 (S19)。"""
    all_snaps = _snapshots(directory)
    manual_pool = [s for s in all_snaps if not s.get("pinned") and str(s.get("kind") or "manual") != "auto"]
    auto_pool = [s for s in all_snaps if not s.get("pinned") and str(s.get("kind") or "manual") == "auto"]
    for metadata in manual_pool[_MAX_SNAPSHOTS:]:
        _remove_snapshot(directory, metadata["snapshot_id"])
    for metadata in auto_pool[_MAX_AUTO_SNAPSHOTS:]:
        _remove_snapshot(directory, metadata["snapshot_id"])


def summarize_snapshots_by_game(state, games: list[dict]) -> dict[str, dict]:
    """快速汇总每款游戏在磁盘上的真实快照状态（零保存目录递归扫描）(S21)。"""
    summaries: dict[str, dict] = {}
    snap_base = Path(state).resolve() / "save_snapshots"
    for row in games:
        gid = str(row.get("game_id") or "")
        if not gid or gid.endswith("_emulator"):
            continue
        if not snap_base.is_dir():
            summaries[gid] = {
                "count": 0,
                "latest_at": "",
                "latest_label": "",
                "latest_file_count": 0,
                "reason": "未创建快照" if row.get("available") is not False else str(row.get("availability_reason") or "游戏不可用"),
            }
            continue
        try:
            gdir = _game_directory(state, gid)
            snaps = _snapshots(gdir) if gdir.is_dir() else []
        except Exception:
            snaps = []
        if snaps:
            latest = snaps[0]
            summaries[gid] = {
                "count": len(snaps),
                "latest_at": str(latest.get("created_at") or ""),
                "latest_label": str(latest.get("label") or ""),
                "latest_file_count": int(latest.get("file_count") or 0),
                "reason": "",
            }
        else:
            summaries[gid] = {
                "count": 0,
                "latest_at": "",
                "latest_label": "",
                "latest_file_count": 0,
                "reason": "未创建快照" if row.get("available") is not False else str(row.get("availability_reason") or "游戏不可用"),
            }
    return summaries


def pin_snapshot(state, game_id: str, snapshot_id: str, pinned: bool = True) -> dict:
    with _LOCK:
        gdir = _find_existing_game_directory(state, game_id)
        _, metadata = _read_metadata(gdir, snapshot_id)
        metadata["pinned"] = bool(pinned)
        _, meta_path = _snapshot_paths(gdir, snapshot_id)
        atomic_json(meta_path, metadata)
        _update_index_for_game(state, {"game_id": game_id, "title": metadata.get("title") or game_id, "platform": metadata.get("platform") or "pc"}, gdir)
        return _public(metadata)


def export_snapshot(state, game_id: str, snapshot_id: str, dest_dir: str | None = None) -> dict:
    """将指定快照与元数据打包导出至目标目录（S18）。"""
    with _LOCK:
        gdir = _find_existing_game_directory(state, game_id)
        archive, metadata = _read_metadata(gdir, snapshot_id)
        _, meta_path = _snapshot_paths(gdir, snapshot_id)
        out_root = Path(dest_dir).expanduser().resolve(strict=False) if dest_dir else (Path(state).resolve() / "snapshot_exports")
        if out_root.is_symlink():
            raise ValueError("Invalid export directory")
        out_root.mkdir(parents=True, exist_ok=True)
        safe_gid = re.sub(r"[^a-zA-Z0-9._-]+", "_", str(game_id))[:48] or "game"
        out_name = f"snapshot_{safe_gid}_{snapshot_id[:8]}_{int(datetime.now(timezone.utc).timestamp())}.tar.gz"
        out_path = out_root / out_name
        tmp_path = out_root / f".{out_name}.tmp"
        try:
            with tarfile.open(tmp_path, "w:gz") as tar:
                tar.add(str(archive), arcname=archive.name)
                tar.add(str(meta_path), arcname=meta_path.name)
            os.replace(tmp_path, out_path)
        finally:
            tmp_path.unlink(missing_ok=True)
        return {
            "snapshot_id": snapshot_id,
            "game_id": game_id,
            "archive_path": str(out_path),
            "size_bytes": int(out_path.stat().st_size),
        }


def rebind_snapshot_game(
    state,
    source_game_id: str,
    target_game: dict,
    *,
    snapshot_id: str | None = None,
    confirm: bool = False,
) -> dict:
    """将孤立或旧 ID 下的快照在用户明确确认后重绑到当前已安装游戏 (S18)。"""
    if not confirm:
        raise ValueError("重绑快照必须经过明确确认 (confirm=True)")
    target_gid = str(target_game.get("game_id") or "").strip()
    if not source_game_id or not target_gid:
        raise ValueError("缺少 source_game_id 或 target_game_id")
    if source_game_id == target_gid:
        raise ValueError("源游戏与目标游戏相同")

    with _LOCK:
        src_dir = _find_existing_game_directory(state, source_game_id)
        if not src_dir.is_dir():
            raise ValueError("未找到源游戏的快照目录")
        dst_dir = _game_directory(state, target_gid)
        dst_dir.mkdir(parents=True, exist_ok=True)

        candidates = [snapshot_id] if snapshot_id else [s["snapshot_id"] for s in _snapshots(src_dir)]
        if not candidates:
            raise ValueError("没有可迁移的快照")
        moved_ids: list[str] = []
        for sid in candidates:
            src_arc, src_meta = _snapshot_paths(src_dir, sid)
            _, metadata = _read_metadata(src_dir, sid)
            dst_arc, dst_meta = _snapshot_paths(dst_dir, sid)
            if dst_arc.exists() or dst_meta.exists():
                raise ValueError(f"目标游戏下已存在同 ID 快照: {sid}")
            metadata["game_id"] = target_gid
            metadata["title"] = str(target_game.get("title") or target_gid)
            metadata["platform"] = str(target_game.get("platform") or "pc")
            if target_game.get("rom_path"):
                metadata["rom_path"] = str(target_game["rom_path"])
            tmp_arc = dst_dir / f".{sid}.tar.gz.tmp"
            tmp_meta = dst_dir / f".{sid}.json.tmp"
            try:
                shutil.copy2(src_arc, tmp_arc)
                atomic_json(tmp_meta, metadata)
                os.replace(tmp_arc, dst_arc)
                os.replace(tmp_meta, dst_meta)
            finally:
                tmp_arc.unlink(missing_ok=True)
                tmp_meta.unlink(missing_ok=True)
            _remove_snapshot(src_dir, sid)
            moved_ids.append(sid)

        if src_dir.is_dir():
            try:
                if not any(src_dir.iterdir()):
                    src_dir.rmdir()
            except OSError:
                pass
        _update_index_for_game(state, {"game_id": source_game_id}, src_dir)
        _update_index_for_game(state, target_game, dst_dir)
        return {
            "source_game_id": source_game_id,
            "target_game_id": target_gid,
            "moved_count": len(moved_ids),
            "moved_snapshot_ids": moved_ids,
        }


def _try_lstat(path):
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _save_files(root, is_file, *, rom_path: str = "", scope: str = "game"):
    if root.resolve() != root:
        raise ValueError("Save root changed")
    if not root.exists():
        return
    collected: list[tuple[Path, str]] = []
    if is_file:
        collected.append((root, root.name))
    else:
        for directory, dirs, files in os.walk(root, onerror=_raise):
            parent = Path(directory)
            dirs[:] = [name for name in sorted(dirs) if not (parent / name).is_symlink()]
            for name in sorted(files):
                file = parent / name
                relative = file.relative_to(root).as_posix()
                info = _try_lstat(file)
                if info and stat.S_ISREG(info.st_mode) and _is_save_file("/" + relative.lower()):
                    collected.append((file, relative))
    if scope == "game" and rom_path:
        collected = _filter_game_rom_saves(rom_path, collected)
    for item in collected:
        yield item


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


def _create(directory, roots, label, *, absent=(), allow_empty=False, rom_path: str = "",
            scope: str = "game", affected_games: list[str] | None = None, install_dir: str = "",
            kind: str = "manual", pinned: bool = False, game_id: str = "", title: str = "", platform: str = ""):
    directory.mkdir(parents=True, exist_ok=True)
    snapshot_id = uuid.uuid4().hex
    archive, descriptor = _snapshot_paths(directory, snapshot_id)
    fd, temporary = tempfile.mkstemp(dir=directory, suffix=".tar.gz.tmp")
    os.close(fd)
    temporary = Path(temporary)
    count = 0
    matched_entries: list[tuple[Path, str]] = []
    try:
        with tarfile.open(temporary, "w:gz") as tar:
            for index, (root, is_file) in enumerate(roots.items()):
                for file, relative in _save_files(root, is_file, rom_path=rom_path, scope=scope):
                    _archive_file(tar, file, f"{index}/{relative}")
                    matched_entries.append((file, relative))
                    count += 1
        if not count and not allow_empty:
            if rom_path and scope == "game":
                # Check if directory has files that didn't match this ROM
                raw_count = sum(1 for root, is_file in roots.items() for _ in _save_files(root, is_file, rom_path="", scope="platform"))
                if raw_count > 0:
                    raise ValueError("未找到属于该 ROM 的独立存档文件；共享目录无法安全细分")
            raise ValueError("No save files were found")
        metadata = {
            "snapshot_id": snapshot_id,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "label": label,
            "kind": "auto" if kind == "auto" else "manual",
            "pinned": bool(pinned),
            "game_id": str(game_id or ""),
            "title": str(title or ""),
            "platform": str(platform or ""),
            "size_bytes": temporary.stat().st_size,
            "file_count": count,
            "scope": scope,
            "affected_games": list(affected_games or []),
            "rom_path": rom_path,
            "roots": [
                {
                    "path": str(path),
                    "is_file": is_file,
                    "root_key": classify_save_root(str(path), install_dir=install_dir),
                }
                for path, is_file in roots.items()
            ],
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


def create_snapshot(state, game, label="", *, check_running=True, proc_root="/proc", scope=None, pinned=False):
    if not isinstance(label, str):
        raise ValueError("Snapshot label must be a string")
    if check_running:
        ensure_game_not_running(game, install_base=str(game.get("install_base") or ""), proc_root=proc_root)
    use_scope = scope or game.get("scope", "game")
    if use_scope not in ("game", "platform"):
        raise ValueError("Invalid snapshot scope")
    title = str(game.get("title") or game["game_id"])
    clean_label = label.strip()
    if not clean_label:
        stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
        clean_label = f"{title} · {stamp} · 手动"
    with _LOCK:
        directory = _game_directory(state, game["game_id"])
        metadata = _create(
            directory,
            game["roots"],
            clean_label,
            rom_path=str(game.get("rom_path") or ""),
            scope=use_scope,
            affected_games=list(game.get("affected_games") or [title]),
            install_dir=str(game.get("install_dir") or ""),
            kind="manual",
            pinned=bool(pinned),
            game_id=str(game["game_id"]),
            title=title,
            platform=str(game.get("platform") or "pc"),
        )
        _prune(directory)
        _update_index_for_game(state, game, directory)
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


def _resolve_allowed_roots(metadata, allowed, install_dir=""):
    allowed_by_key = {}
    for root, is_file in allowed.items():
        key = classify_save_root(str(root), install_dir=install_dir)
        allowed_by_key.setdefault((key, is_file), []).append(root)

    roots = []
    for row in metadata["roots"]:
        root = Path(row["path"])
        is_file = row["is_file"]
        row_key = row.get("root_key")
        if root in allowed and is_file is allowed[root]:
            roots.append((root, is_file))
            continue
        if row_key and (row_key, is_file) in allowed_by_key and len(allowed_by_key[(row_key, is_file)]) == 1:
            roots.append((allowed_by_key[(row_key, is_file)][0], is_file))
            continue
        known_parent = any(parent in allowed and not allowed[parent] for parent in root.parents)
        if is_file is True and known_parent and not root.exists() and root.resolve() == root:
            roots.append((root, is_file))
            continue
        raise ValueError("A snapshot save path is no longer available")
    return roots


def _stage_archive(archive, metadata, allowed, staging, *, game=None, allow_platform_scope=False):
    install_dir = str((game or {}).get("install_dir") or "")
    roots = _resolve_allowed_roots(metadata, allowed, install_dir=install_dir)
    rom_path = str((game or {}).get("rom_path") or metadata.get("rom_path") or "")
    meta_scope = metadata.get("scope")

    staged = {}
    member_rels = []
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar:
            if member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE):
                raise ValueError("Snapshot archive contains a non-regular file")
            target = _member_target(member.name, roots)
            rel_inside = member.name.split("/", 1)[1]
            member_rels.append(rel_inside)
            if target in staged:
                raise ValueError("Duplicate snapshot target")
            path = staging / str(len(staged))
            with tar.extractfile(member) as source, path.open("wb") as dest:
                shutil.copyfileobj(source, dest)
            staged[target] = (path, member.mode & 0o777)
    if len(staged) != metadata["file_count"]:
        raise ValueError("Snapshot file count does not match")

    # S01 guard: if this game uses a ROM inside a potentially shared folder, ensure no foreign saves are touched
    if rom_path and not allow_platform_scope:
        if meta_scope == "platform":
            raise ValueError("该快照包含同目录其他游戏的共享存档，请确认受影响游戏列表后再执行平台级恢复")
        foreign = [rel for rel in member_rels if not _rom_matches_relative(rom_path, rel)]
        if foreign:
            raise ValueError(f"快照包含不属于当前 ROM 的文件（{foreign[0]}），已阻止单游戏恢复以免回滚其他游戏")

    restored_files = len(staged)
    absent = metadata.get("absent", [])
    if not isinstance(absent, list):
        raise ValueError("Invalid snapshot metadata")
    for name in absent:
        target = _member_target(name, roots)
        rel_inside = name.split("/", 1)[1]
        if rom_path and not allow_platform_scope and not _rom_matches_relative(rom_path, rel_inside):
            raise ValueError(f"快照删档清单涉及非当前 ROM 文件（{rel_inside}），已阻止恢复")
        if target in staged:
            raise ValueError("Duplicate snapshot target")
        staged[target] = (None, None)
    for target in staged:
        if any(parent in staged for parent in target.parents):
            raise ValueError("Snapshot target conflicts with a directory")
    return staged, restored_files


def _compute_preview_token(snapshot_id: str, targets: list[Path]) -> str:
    h = hashlib.sha256()
    h.update(snapshot_id.encode("utf-8"))
    for target in sorted(set(targets), key=lambda p: str(p)):
        h.update(b"\0" + str(target).encode("utf-8"))
        info = _try_lstat(target)
        if info:
            h.update(f":{info.st_dev}:{info.st_ino}:{info.st_mtime_ns}:{info.st_size}".encode("ascii"))
        else:
            h.update(b":missing")
    return h.hexdigest()[:16]


def preview_snapshot_restore(state, game, snapshot_id):
    with _LOCK:
        directory = _game_directory(state, game["game_id"])
        archive, metadata = _read_metadata(directory, snapshot_id)
        roots = _resolve_allowed_roots(metadata, game["restore_roots"], install_dir=str(game.get("install_dir") or ""))
        targets: list[Path] = []
        files_display: list[str] = []
        has_foreign = False
        rom_path = str(game.get("rom_path") or metadata.get("rom_path") or "")
        with tarfile.open(archive, "r:gz") as tar:
            for member in tar:
                if member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE):
                    raise ValueError("Snapshot archive contains a non-regular file")
                target = _member_target(member.name, roots)
                targets.append(target)
                rel_inside = member.name.split("/", 1)[1]
                files_display.append(str(target))
                if rom_path and not _rom_matches_relative(rom_path, rel_inside):
                    has_foreign = True
        for name in metadata.get("absent", []):
            target = _member_target(name, roots)
            targets.append(target)
            if rom_path and not _rom_matches_relative(rom_path, name.split("/", 1)[1]):
                has_foreign = True
        meta_scope = metadata.get("scope") or ("platform" if has_foreign else "game")
        affected = list(metadata.get("affected_games") or game.get("affected_games") or [game.get("title", game["game_id"])])
        return {
            "snapshot_id": snapshot_id,
            "label": metadata["label"],
            "created_at": metadata["created_at"],
            "file_count": metadata["file_count"],
            "size_bytes": metadata["size_bytes"],
            "scope": "platform" if (meta_scope == "platform" or has_foreign) else "game",
            "affected_games": affected,
            "files": files_display,
            "backup_will_create": True,
            "preview_token": _compute_preview_token(snapshot_id, targets),
        }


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


def restore_snapshot(state, game, snapshot_id, *, expected_token="", check_running=True, proc_root="/proc", allow_platform_scope=False):
    if check_running:
        ensure_game_not_running(game, install_base=str(game.get("install_base") or ""), proc_root=proc_root)
    with _LOCK:
        directory = _game_directory(state, game["game_id"])
        archive, metadata = _read_metadata(directory, snapshot_id)
        with tempfile.TemporaryDirectory(dir=directory) as staging:
            staged, file_count = _stage_archive(
                archive,
                metadata,
                game["restore_roots"],
                Path(staging),
                game=game,
                allow_platform_scope=allow_platform_scope,
            )
            if expected_token:
                live_token = _compute_preview_token(snapshot_id, list(staged.keys()))
                if live_token != expected_token:
                    raise ValueError("存档或游戏状态自预览后已变更，请重新预览再恢复")
            resolved_roots = _resolve_allowed_roots(metadata, game["restore_roots"], install_dir=str(game.get("install_dir") or ""))
            meta_roots = {root: is_file for root, is_file in resolved_roots}
            roots = _without_nested_roots({**meta_roots, **game["roots"]})
            backup_scope = metadata.get("scope") or game.get("scope", "game")
            backup = _create(
                directory,
                roots,
                "auto-before-restore",
                absent=_absent_members(staged, roots),
                allow_empty=True,
                rom_path="" if allow_platform_scope else str(game.get("rom_path") or metadata.get("rom_path") or ""),
                scope=backup_scope if backup_scope in ("game", "platform") else "game",
                affected_games=list(metadata.get("affected_games") or game.get("affected_games") or []),
                install_dir=str(game.get("install_dir") or ""),
                kind="auto",
                pinned=False,
                game_id=str(game["game_id"]),
                title=str(game.get("title") or game["game_id"]),
                platform=str(game.get("platform") or "pc"),
            )
            if check_running:
                ensure_game_not_running(game, install_base=str(game.get("install_base") or ""), proc_root=proc_root)
            try:
                _install_files(staged)
            finally:
                _prune(directory)
                _update_index_for_game(state, game, directory)
        return {
            "restored_files": file_count,
            "backup_snapshot_id": backup["snapshot_id"],
            "scope": backup.get("scope", "game"),
            "affected_games": list(backup.get("affected_games") or []),
        }
