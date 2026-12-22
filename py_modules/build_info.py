"""Build identity manifest, mixed-build detection, and pre-install backups (A1/R01)."""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


BACKEND_VERSION = "1.0.4"
MANIFEST_FILENAME = "build_manifest.json"
CRITICAL_STATE_FILES = (
    "installed_games.json",
    "settings.json",
    "download_tasks.json",
    "download_tasks.backup-pre-v2.json",
    "download_queue.json",
    "cloud_save_index.json",
    "cloud_save_history.json",
    "library_state.json",
    "play_later.json",
    "local_emulators.json",
    "emulator_verifications.json",
    "emulator_registrations.json",
)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _runtime_files(plugin_dir: Path) -> list[Path]:
    files: list[Path] = []
    for rel in ("main.py", "package.json", "plugin.json", "dist/index.js"):
        candidate = plugin_dir / rel
        if candidate.is_file():
            files.append(candidate)
    py_root = plugin_dir / "py_modules"
    if py_root.is_dir():
        for path in sorted(py_root.rglob("*.py")):
            if "__pycache__" not in path.parts and path.is_file():
                files.append(path)
    return sorted(set(files), key=lambda p: p.relative_to(plugin_dir).as_posix())


def compute_backend_build_id(plugin_dir: str | Path) -> str:
    root = Path(plugin_dir).resolve()
    digest = hashlib.sha256()
    candidates: list[Path] = []
    main_py = root / "main.py"
    if main_py.is_file():
        candidates.append(main_py)
    py_root = root / "py_modules"
    if py_root.is_dir():
        for path in sorted(py_root.rglob("*.py")):
            if "__pycache__" not in path.parts and path.is_file():
                candidates.append(path)
    for path in candidates:
        rel = path.relative_to(root).as_posix().encode("utf-8")
        digest.update(rel + b"\0" + _sha256_file(path).encode("ascii") + b"\n")
    return digest.hexdigest()[:12]


def compute_frontend_bundle_id(plugin_dir: str | Path) -> str:
    root = Path(plugin_dir).resolve()
    entry = root / "dist/index.js"
    if not entry.is_file():
        return ""
    return _sha256_file(entry)[:12]


def _read_git_commit(plugin_dir: Path) -> str:
    try:
        if subprocess.check_output(
            ["git", "status", "--porcelain"], cwd=plugin_dir, stderr=subprocess.DEVNULL, timeout=2
        ).strip():
            return ""
        out = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=plugin_dir,
            stderr=subprocess.DEVNULL,
            timeout=2,
        ).decode("utf-8").strip()
        if out:
            return out
    except Exception:
        pass
    return ""


def generate_manifest(
    plugin_dir: str | Path,
    *,
    frontend_build_id: str = "",
    git_commit: str = "",
    version: str = "",
) -> dict:
    root = Path(plugin_dir).resolve()
    pkg_version = version
    if not pkg_version:
        pkg_path = root / "package.json"
        if pkg_path.is_file():
            try:
                pkg_version = str(json.loads(pkg_path.read_text(encoding="utf-8")).get("version", "") or "")
            except (OSError, ValueError):
                pkg_version = ""
    pkg_version = pkg_version or BACKEND_VERSION

    resolved_fe = frontend_build_id
    if not resolved_fe:
        fe_meta = root / "dist" / "frontend_build.json"
        if fe_meta.is_file():
            try:
                resolved_fe = str(json.loads(fe_meta.read_text(encoding="utf-8")).get("frontend_build_id", "") or "")
            except (OSError, ValueError):
                resolved_fe = ""

    files_map = {
        path.relative_to(root).as_posix(): _sha256_file(path)
        for path in _runtime_files(root)
    }
    return {
        "schema": 1,
        "version": pkg_version,
        "backend_version": BACKEND_VERSION,
        "backend_build_id": compute_backend_build_id(root),
        "frontend_build_id": resolved_fe or compute_frontend_bundle_id(root),
        "frontend_bundle_sha256": files_map.get("dist/index.js", ""),
        "git_commit": git_commit or _read_git_commit(root),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "files": files_map,
    }


def load_manifest(plugin_dir: str | Path) -> dict | None:
    root = Path(plugin_dir).resolve()
    for candidate in (root / MANIFEST_FILENAME, root / "defaults" / MANIFEST_FILENAME):
        if candidate.is_file():
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(data, dict) and isinstance(data.get("files"), dict):
                    return data
            except (OSError, ValueError):
                return {"_corrupt": True, "_path": str(candidate)}
    return None


def inspect_runtime_build(
    plugin_dir: str | Path,
    *,
    frontend_version: str = "",
    frontend_build_id: str = "",
) -> dict:
    """Compare live backend, package.json, frontend runtime, and manifest hashes."""
    root = Path(plugin_dir).resolve()
    package_version = ""
    pkg_path = root / "package.json"
    if pkg_path.is_file():
        try:
            package_version = str(json.loads(pkg_path.read_text(encoding="utf-8")).get("version", "") or "")
        except (OSError, ValueError):
            package_version = ""

    manifest = load_manifest(root)
    live_backend_id = compute_backend_build_id(root)
    live_bundle_id = compute_frontend_bundle_id(root)

    reasons: list[str] = []
    adapter_mismatch = False
    files_checked = 0
    mismatched_files: list[str] = []

    if package_version and package_version != BACKEND_VERSION:
        reasons.append(f"package_version={package_version} != backend_version={BACKEND_VERSION}")

    clean_fe_ver = str(frontend_version or "").strip()
    if clean_fe_ver and package_version and clean_fe_ver != package_version:
        reasons.append(f"frontend_version={clean_fe_ver} != package_version={package_version}")
    if clean_fe_ver and clean_fe_ver != BACKEND_VERSION:
        msg = f"frontend_version={clean_fe_ver} != backend_version={BACKEND_VERSION}"
        if msg not in reasons:
            reasons.append(msg)

    clean_fe_build = str(frontend_build_id or "").strip()
    if manifest is not None:
        if manifest.get("_corrupt"):
            reasons.append("build_manifest_corrupt")
        else:
            m_ver = str(manifest.get("version", "") or "")
            if m_ver and m_ver != BACKEND_VERSION:
                reasons.append(f"manifest_version={m_ver} != backend_version={BACKEND_VERSION}")
            m_be = str(manifest.get("backend_build_id", "") or "")
            if m_be and m_be != live_backend_id:
                reasons.append(f"backend_build_id mismatch ({live_backend_id} != {m_be})")
            m_fe = str(manifest.get("frontend_build_id", "") or "")
            if (
                clean_fe_build
                and not clean_fe_build.startswith("dev-")
                and m_fe
                and clean_fe_build != m_fe
            ):
                reasons.append(f"frontend_build_id mismatch ({clean_fe_build} != {m_fe})")
            expected_files = manifest.get("files", {})
            for rel, expected_sha in expected_files.items():
                target = root / rel
                files_checked += 1
                if not target.is_file():
                    mismatched_files.append(f"{rel}:missing")
                    if rel == "py_modules/emulator_adapters.py":
                        adapter_mismatch = True
                    continue
                actual_sha = _sha256_file(target)
                if actual_sha != expected_sha:
                    mismatched_files.append(f"{rel}:modified")
                    if rel == "py_modules/emulator_adapters.py":
                        adapter_mismatch = True
            if mismatched_files:
                reasons.append("manifest_files_mismatch:" + ",".join(mismatched_files[:6]))

    effective_fe_version = clean_fe_ver or (str(manifest.get("version", "")) if isinstance(manifest, dict) else "") or package_version or BACKEND_VERSION
    effective_fe_build = clean_fe_build or (str(manifest.get("frontend_build_id", "")) if isinstance(manifest, dict) else "") or live_bundle_id or "unknown"

    return {
        "version": BACKEND_VERSION,
        "package_version": package_version,
        "backend_version": BACKEND_VERSION,
        "backend_build_id": live_backend_id,
        "frontend_version": effective_fe_version,
        "frontend_build_id": effective_fe_build,
        "frontend_bundle_id": live_bundle_id,
        "manifest_present": manifest is not None and not bool(manifest.get("_corrupt")),
        "manifest_version": str(manifest.get("version", "")) if isinstance(manifest, dict) else "",
        "git_commit": str(manifest.get("git_commit", "")) if isinstance(manifest, dict) else _read_git_commit(root),
        "mixed_build": bool(reasons),
        "adapter_mismatch": adapter_mismatch,
        "mismatched_files": mismatched_files,
        "mismatch_reasons": reasons,
        "files_checked": files_checked,
    }


def inspect_archive_consistency(staged_dir: str | Path) -> dict:
    """Validate internal build consistency of an extracted update directory before swapping."""
    root = Path(staged_dir).resolve()
    reasons: list[str] = []
    pkg_version = ""
    pkg_path = root / "package.json"
    if pkg_path.is_file():
        try:
            pkg_version = str(json.loads(pkg_path.read_text(encoding="utf-8")).get("version", "") or "")
        except (OSError, ValueError):
            reasons.append("package_json_invalid")
    manifest = load_manifest(root)
    if manifest is not None:
        if manifest.get("_corrupt"):
            reasons.append("build_manifest_corrupt")
        else:
            m_ver = str(manifest.get("version", "") or "")
            if m_ver and pkg_version and m_ver != pkg_version:
                reasons.append(f"manifest_version={m_ver} != package_version={pkg_version}")
            for rel, expected_sha in manifest.get("files", {}).items():
                target = root / rel
                if not target.is_file():
                    reasons.append(f"{rel}:missing")
                elif _sha256_file(target) != expected_sha:
                    reasons.append(f"{rel}:modified")
    return {"mixed_build": bool(reasons), "mismatch_reasons": reasons, "package_version": pkg_version}


def backup_runtime_state(state_dir: str | Path, backup_dir: str | Path) -> dict:
    """Copy existing critical DeckHarbor runtime JSON files into backup_dir cleanly."""
    src_root = Path(state_dir).resolve()
    dst_root = Path(backup_dir)
    dst_root.mkdir(parents=True, exist_ok=True)
    copied: list[str] = []
    for name in CRITICAL_STATE_FILES:
        src = src_root / name
        if src.is_file() and not src.is_symlink():
            shutil.copy2(src, dst_root / name)
            copied.append(name)
    meta = {
        "created_at": datetime.now(timezone.utc).isoformat(),
        "state_dir": str(src_root),
        "files": copied,
    }
    meta_path = dst_root / "state_backup_manifest.json"
    fd, tmp = tempfile.mkstemp(dir=dst_root, prefix=".state-meta-", suffix=".tmp")
    os.close(fd)
    try:
        Path(tmp).write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, meta_path)
    finally:
        Path(tmp).unlink(missing_ok=True)
    return meta


def create_install_backup(plugin_dir: str | Path, state_dir: str | Path, backup_parent: str | Path) -> dict:
    """Create a pre-install/update snapshot containing the previous plugin bundle + state files."""
    plugin_root = Path(plugin_dir).resolve()
    state_root = Path(state_dir).resolve()
    parent = Path(backup_parent).resolve()
    parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    dest = Path(tempfile.mkdtemp(prefix=f"DeckHarbor-backup-{stamp}-", dir=parent))
    plugin_dst = dest / "plugin"
    if plugin_root.is_dir():
        shutil.copytree(
            plugin_root,
            plugin_dst,
            symlinks=True,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
        )
    state_meta = backup_runtime_state(state_root, dest / "state")
    info = {
        "backup_dir": str(dest),
        "plugin_backup": str(plugin_dst),
        "state_backup": str(dest / "state"),
        "state_files": state_meta["files"],
        "build": inspect_runtime_build(plugin_root),
    }
    (dest / "backup_info.json").write_text(json.dumps(info, indent=2, ensure_ascii=False), encoding="utf-8")
    return info
