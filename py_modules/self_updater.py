"""Download, verify and atomically install a published DeckHarbor release."""

import ctypes
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import time
from threading import Lock
from urllib.parse import unquote, urlsplit
from urllib.request import HTTPSHandler, HTTPRedirectHandler, Request, build_opener
from zipfile import ZipFile

from build_info import backup_runtime_state, inspect_archive_consistency
from cloud._utils import steamos_ssl_context


_REPOSITORY = "lsaac1208/DeckHarbor"
_LATEST_URL = f"https://api.github.com/repos/{_REPOSITORY}/releases/latest"
_CDN_HOSTS = {"release-assets.githubusercontent.com", "objects.githubusercontent.com", "github-releases.githubusercontent.com"}
_VERSION = re.compile(
    r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-([0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*))?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
)
_LOCK = Lock()
_MAX_ZIP_BYTES = 2 * 1024 ** 3
_MAX_UNPACKED_BYTES = 8 * 1024 ** 3


def _version_key(version):
    match = _VERSION.fullmatch(version)
    if not match:
        raise ValueError("Invalid release version")
    major, minor, patch, prerelease = match.groups()
    identifiers = []
    for identifier in prerelease.split(".") if prerelease else ():
        if identifier.isascii() and identifier.isdigit():
            if len(identifier) > 1 and identifier.startswith("0"):
                raise ValueError("Invalid release version")
            identifiers.append((0, int(identifier)))
        else:
            identifiers.append((1, identifier))
    return int(major), int(minor), int(patch), prerelease is None, tuple(identifiers)


def _current_version(plugin_dir):
    version = json.loads((plugin_dir / "package.json").read_text(encoding="utf-8"))["version"]
    _version_key(version)
    return version


def _checked_url(url, filename, version, *, allow_cdn=False):
    if (not isinstance(url, str) or not url.isascii()
            or any(ord(char) <= 32 or ord(char) == 127 for char in url) or "\\" in url):
        raise ValueError("Invalid GitHub release asset URL")
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.fragment:
        raise ValueError("Release assets require an HTTPS GitHub URL")
    if allow_cdn and parts.netloc in _CDN_HOSTS:
        return url
    allowed_paths = {f"/{_REPOSITORY}/releases/download/{tag}/{filename}" for tag in (version, f"v{version}")}
    if parts.netloc != "github.com" or parts.query or unquote(parts.path) not in allowed_paths:
        raise ValueError("Release asset is outside the expected GitHub release")
    return url


class _ReleaseRedirects(HTTPRedirectHandler):
    def __init__(self, filename, version):
        self.filename = filename
        self.version = version

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if self.filename is None:
            raise ValueError("Unexpected GitHub API redirect")
        _checked_url(newurl, self.filename, self.version, allow_cdn=True)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url, *, filename=None, version=None):
    opener = build_opener(HTTPSHandler(context=steamos_ssl_context()), _ReleaseRedirects(filename, version))
    headers = {"User-Agent": "DeckHarbor-Updater", "Accept": "application/vnd.github+json" if filename is None else "*/*"}
    return opener.open(Request(url, headers=headers), timeout=8)


def check_update(plugin_dir):
    current = _current_version(Path(plugin_dir))
    with _open(_LATEST_URL) as response:
        raw = response.read(4 * 1024 ** 2 + 1)
    if len(raw) > 4 * 1024 ** 2:
        raise ValueError("GitHub release response is too large")
    release = json.loads(raw)
    latest = release["tag_name"].removeprefix("v")
    has_update = _version_key(latest) > _version_key(current)
    filename = f"DeckHarbor.v.{latest}.zip"
    assets = {asset.get("name"): asset for asset in release.get("assets", [])}
    binary, checksum = assets.get(filename, {}), assets.get(filename + ".sha256", {})
    asset_url = binary.get("browser_download_url") or ""
    sha256_url = checksum.get("browser_download_url") or ""
    if asset_url:
        _checked_url(asset_url, filename, latest)
    if sha256_url:
        _checked_url(sha256_url, filename + ".sha256", latest)
    return {
        "current_version": current, "latest_version": latest, "has_update": has_update,
        "release_name": release.get("name") or "", "release_notes": release.get("body") or "",
        "release_url": release.get("html_url") or "", "asset_url": asset_url, "sha256_url": sha256_url,
        "asset_size": binary.get("size") or 0,
    }


def _download_archive(asset_url, sha256_url, version, filename, destination):
    with _open(sha256_url, filename=filename + ".sha256", version=version) as response:
        raw = response.read(4097)
    if len(raw) > 4096:
        raise ValueError("Release checksum file is too large")
    match = re.fullmatch(r"([0-9a-fA-F]{64})(?:[ \t]+\*?" + re.escape(filename) + r")?[\r\n]*", raw.decode("ascii"))
    if not match:
        raise ValueError("Invalid release checksum file")

    digest = hashlib.sha256()
    size = 0
    with _open(asset_url, filename=filename, version=version) as response, destination.open("wb") as output:
        for block in iter(lambda: response.read(1024 * 1024), b""):
            size += len(block)
            if size > _MAX_ZIP_BYTES:
                raise ValueError("Release archive is too large")
            digest.update(block)
            output.write(block)
    if not hmac.compare_digest(digest.hexdigest(), match[1].lower()):
        raise ValueError("Release SHA-256 checksum does not match")


def _extract_release(zip_path, stage):
    with ZipFile(zip_path) as archive:
        targets = {}
        size = 0
        for entry in archive.infolist():
            name = entry.orig_filename
            parts = name.removesuffix("/").split("/")
            directory = entry.is_dir()
            mode = entry.external_attr >> 16
            valid_type = stat.S_IFDIR if directory else stat.S_IFREG
            if (parts[0] != "DeckHarbor" or any(part in {"", ".", ".."} for part in parts)
                    or any(char in name for char in ("\\", "\x00", ":"))
                    or stat.S_IFMT(mode) not in {0, valid_type} or (len(parts) == 1 and not directory)):
                raise ValueError(f"Invalid release archive member: {name!r}")
            target = stage.joinpath(*parts[1:])
            if target in targets:
                raise ValueError("Duplicate release archive path")
            targets[target] = (entry, mode)
            size += entry.file_size
            if size > _MAX_UNPACKED_BYTES:
                raise ValueError("Unpacked release is too large")
        for target, (entry, mode) in targets.items():
            if any(parent in targets and not targets[parent][0].is_dir() for parent in target.parents):
                raise ValueError("Release archive path conflicts with a file")
            if entry.is_dir():
                target.mkdir(parents=True, exist_ok=True)
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as source, target.open("xb") as dest:
                    shutil.copyfileobj(source, dest)
                target.chmod(0o755 if mode & 0o111 else 0o644)


def _preserve_runtime(plugin_dir, stage):
    binaries = plugin_dir / "defaults/bin"
    if binaries.is_dir() and not binaries.is_symlink() and binaries.resolve() == binaries:
        for directory, dirs, names in os.walk(binaries):
            parent = Path(directory)
            dirs[:] = [name for name in dirs if not (parent / name).is_symlink()]
            for name in names:
                path = parent / name
                if stat.S_ISREG(path.lstat().st_mode):
                    target = stage / path.relative_to(plugin_dir)
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(path, target)
    core = plugin_dir / "py_modules/libnewfreedeck_core.so"
    if core.is_file() and core.resolve() == core:
        target = stage / core.relative_to(plugin_dir)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(core, target)


def _exchange_directories(live, staged):
    """Use a single filesystem operation to publish the release and retain the old tree."""
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == "linux":
        exchange = libc.renameat2
        exchange.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
        result = exchange(-100, os.fsencode(live), -100, os.fsencode(staged), 2)  # AT_FDCWD, RENAME_EXCHANGE
    elif sys.platform == "darwin":
        exchange = libc.renamex_np
        exchange.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
        result = exchange(os.fsencode(live), os.fsencode(staged), 2)  # RENAME_SWAP
    else:
        raise OSError("The filesystem does not support an atomic directory swap")
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error))


def apply_update(plugin_dir, payload, *, state_dir=None):
    version = payload.get("expected_version")
    if not isinstance(version, str):
        raise ValueError("expected_version must be a release version")
    version_key = _version_key(version)
    filename = f"DeckHarbor.v.{version}.zip"
    asset_url = _checked_url(payload.get("asset_url"), filename, version)
    sha256_url = _checked_url(payload.get("sha256_url"), filename + ".sha256", version)

    plugin_dir = Path(plugin_dir)
    if plugin_dir.is_symlink() or not plugin_dir.is_dir():
        raise ValueError("Invalid DeckHarbor installation directory")
    plugin_dir = plugin_dir.resolve(strict=True)
    with _LOCK:
        if version_key <= _version_key(_current_version(plugin_dir)):
            raise ValueError("The selected version is not newer than the installed version")

        backup_dir = Path(tempfile.mkdtemp(prefix=".DeckHarbor-backup-", dir=plugin_dir.parent))
        staged = backup_dir / "DeckHarbor"
        state_backup_path = ""
        try:
            staged.mkdir(mode=stat.S_IMODE(plugin_dir.stat().st_mode))
            download = backup_dir / filename
            _download_archive(asset_url, sha256_url, version, filename, download)
            _extract_release(download, staged)
            download.unlink()
            if (_current_version(staged) != version
                    or any(not (staged / path).is_file() for path in ("main.py", "plugin.json", "dist/index.js"))
                    or json.loads((staged / "plugin.json").read_text(encoding="utf-8")).get("name") != "DeckHarbor"):
                raise ValueError("Archive is not the expected DeckHarbor release")
            build_check = inspect_archive_consistency(staged)
            if build_check.get("mixed_build"):
                raise ValueError("Release archive failed build consistency check: " + "; ".join(build_check.get("mismatch_reasons", [])))
            _preserve_runtime(plugin_dir, staged)
            if state_dir:
                state_backup_dir = backup_dir / "state_backup"
                backup_runtime_state(state_dir, state_backup_dir)
                state_backup_path = str(state_backup_dir)
            _exchange_directories(plugin_dir, staged)
        except Exception:
            shutil.rmtree(backup_dir)
            raise
    return {
        "updated": True,
        "version": version,
        "backup_path": str(staged),
        "state_backup_path": state_backup_path,
        "needs_reload": True,
    }


def list_update_backups(plugin_dir):
    """列出升级插件时留存的 .DeckHarbor-backup-* 回退目录（路径、大小与保留策略 E2/T12）。"""
    pdir = Path(plugin_dir).resolve(strict=False)
    parent = pdir.parent
    if not parent.is_dir():
        return []
    out = []
    for entry in sorted(parent.iterdir(), reverse=True):
        if not entry.name.startswith(".DeckHarbor-backup-") or not entry.is_dir() or entry.is_symlink():
            continue
        total = 0
        for r, _, files in os.walk(entry):
            for fn in files:
                fp = Path(r) / fn
                try:
                    if not fp.is_symlink() and fp.is_file():
                        total += fp.stat().st_size
                except OSError:
                    pass
        out.append({
            "backup_id": entry.name,
            "kind": "plugin_update",
            "platform": "",
            "path": str(entry),
            "size_bytes": total,
            "created_at": time.strftime("%Y-%m-%d %H:%M", time.localtime(entry.stat().st_mtime)),
            "retention_policy": "升级前旧版本与运行态快照备份，重启确认稳定后可安全清理",
            "restorable": False,
        })
    return out


def delete_update_backup(plugin_dir, backup_id: str):
    if not backup_id or not backup_id.startswith(".DeckHarbor-backup-") or Path(backup_id).name != backup_id:
        raise ValueError("无效的更新备份编号")
    parent = Path(plugin_dir).resolve(strict=False).parent.resolve(strict=False)
    target = (parent / backup_id).resolve(strict=False)
    if not target.is_relative_to(parent) or target == parent or target.is_symlink() or not target.is_dir():
        raise ValueError("更新备份目录不存在")
    freed = 0
    for r, _, files in os.walk(target):
        for fn in files:
            try:
                freed += (Path(r) / fn).stat().st_size
            except OSError:
                pass
    shutil.rmtree(target)
    return {"deleted": True, "freed_bytes": freed}
