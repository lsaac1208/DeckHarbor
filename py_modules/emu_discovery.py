"""Discover local emulator installations and scan their ROM folders."""

import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tempfile
from threading import Lock
import time

from emulator_deploy import detect_emulator_executable_recursive
from emulator_registry import EMULATOR_PLATFORMS
from installed_games import load_installed_games
from install_pipeline import ROM_EXTENSIONS, build_rom_launch_args, normalize_platform
from library_state import atomic_json


SYSTEM_FOLDERS = {
    "switch": ("switch", "ns"), "ps1": ("psx", "ps1"), "ps2": ("ps2",), "ps3": ("ps3",),
    "psp": ("psp",), "3ds": ("n3ds", "3ds"), "gba": ("gba",), "nds": ("nds",),
    "fc": ("nes", "fc", "famicom"), "md": ("genesis", "megadrive", "md"),
    "sfc": ("snes", "sfc"), "gc": ("gc", "gamecube"), "wii": ("wii",),
}

APPIMAGES = {
    "duckstation": ("ps1", "DuckStation"), "pcsx2": ("ps2", "PCSX2"),
    "rpcs3": ("ps3", "RPCS3"), "ppsspp": ("psp", "PPSSPP"), "mgba": ("gba", "mGBA"),
    "melonds": ("nds", "melonDS"), "citra": ("3ds", "Citra"), "lime3ds": ("3ds", "Lime3DS"),
    "azahar": ("3ds", "Azahar"), "ryujinx": ("switch", "Ryujinx"), "eden": ("switch", "Eden"),
    "yuzu": ("switch", "Yuzu"),
}

FLATPAKS = {
    "org.duckstation.DuckStation": "duckstation", "net.pcsx2.PCSX2": "pcsx2",
    "net.rpcs3.RPCS3": "rpcs3", "org.ppsspp.PPSSPP": "ppsspp", "org.mgba.mGBA": "mgba",
    "net.kuribo64.melonDS": "melonds", "org.azahar_emu.Azahar": "azahar",
    "org.libretro.RetroArch": "retroarch",
}
RETRODECK = "net.retrodeck.retrodeck"
RETROARCH_CORES = {
    "fc": "nestopia", "md": "genesis_plus_gx", "gba": "mgba", "nds": "melonds", "ps1": "pcsx_rearmed",
}
ROM_TYPES = set(".nsp .xci .iso .chd .cso .cue .pbp .gba .nds .3ds .cia .nes .sfc .smc .md .bin .gen .zip .7z .pkg .rvz".split())
_REGISTRATION_LOCK = Lock()


def _platform(value, choices):
    platform = normalize_platform(value)
    if platform in {"gamecube", "n3ds"}:
        platform = {"gamecube": "gc", "n3ds": "3ds"}[platform]
    if platform not in choices:
        raise ValueError("Unknown emulator platform")
    return platform


def _flatpak_installed(home, system, app_id):
    return any((root / app_id).is_dir() for root in (
        home / ".var/app", home / ".local/share/flatpak/app", system,
    ))


def _retrodeck_installed(home, system):
    if _flatpak_installed(home, system, RETRODECK):
        return True
    flatpak = shutil.which("flatpak")
    if flatpak:
        try:
            return subprocess.run([flatpak, "info", RETRODECK], timeout=2,
                                  capture_output=True).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            pass
    return False


def _rom_dirs(home, platform):
    return list(dict.fromkeys(
        str(path.resolve())
        for root in (home / "Emulation/roms", home / "retrodeck/roms")
        for name in SYSTEM_FOLDERS[platform]
        if (path := root / name).is_dir()
    ))


def discover(manager, home, *, flatpak_system=Path("/var/lib/flatpak/app")):
    home = Path(home)
    registrations = manager.registrations()
    rows = {}

    def add(platform, name, source, executable, *, retroarch=False, bundled=False):
        entry = registrations.get(platform, {})
        dirs = list(_rom_dirs(home, platform))
        if entry.get("rom_dir") and Path(entry["rom_dir"]).is_dir():
            dirs.insert(0, entry["rom_dir"])
        if source == "retrodeck":
            args = '"{rom}"'
        elif retroarch:
            args = f'-L {RETROARCH_CORES[platform]}_libretro.so "{{rom}}"'
        else:
            args = build_rom_launch_args(platform, "{rom}")
        key = (platform, executable)
        configured = (
            entry.get("discovered_executable", entry.get("executable")) == executable
            and Path(entry["executable"]).is_file()
        )
        ver_map = manager._load_verifications() if hasattr(manager, "_load_verifications") else {}
        ver = ver_map.get(platform, {})
        launch_verified = bool(
            configured and ver and str(ver.get("executable") or "") == str(Path(entry.get("executable") or "").resolve(strict=False))
        )
        if not (configured or bundled):
            readiness_stage = "program_found"
            readiness_label = "已找到程序"
        elif launch_verified:
            readiness_stage = "verified_launch"
            readiness_label = "已验证启动"
        else:
            readiness_stage = "needs_config"
            readiness_label = "待配置 / 待验证"
        row = rows.setdefault(key, {
            "platform": platform, "name": name, "source": source, "executable": executable,
            "launch_args": args, "rom_dirs": list(dict.fromkeys(dirs)),
            "already_configured": configured,
            "readiness_stage": readiness_stage,
            "readiness_label": readiness_label,
        })
        if bundled and not entry:
            row["already_configured"] = True
            row["readiness_stage"] = "needs_launch_verify" if not ver else "verified_launch"
            row["readiness_label"] = "已验证启动" if ver else "待验证"

    for image in sorted((home / "Applications").glob("*")):
        if not image.is_file() or image.suffix.lower() != ".appimage":
            continue
        name = image.name.lower()
        if "retroarch" in name:
            for platform in RETROARCH_CORES:
                add(platform, "RetroArch", "emudeck", str(image.resolve()), retroarch=True)
        else:
            for token, (platform, display) in APPIMAGES.items():
                if token in name:
                    add(platform, display, "emudeck", str(image.resolve()))
                    break

    if _retrodeck_installed(home, flatpak_system):
        for platform in EMULATOR_PLATFORMS:
            add(platform, "RetroDECK", "retrodeck", f"flatpak:{RETRODECK}")

    for app_id, token in FLATPAKS.items():
        if not _flatpak_installed(home, flatpak_system, app_id):
            continue
        if token == "retroarch":
            for platform in RETROARCH_CORES:
                add(platform, "RetroArch", "flatpak", f"flatpak:{app_id}", retroarch=True)
        else:
            platform, name = APPIMAGES[token]
            add(platform, name, "flatpak", f"flatpak:{app_id}")

    for platform, info in EMULATOR_PLATFORMS.items():
        for base in dict.fromkeys((manager.base, home / "FreedeckGames")):
            executable = detect_emulator_executable_recursive(str(base / "Emulators" / platform))
            if executable:
                add(platform, info["display"], "deckharbor", str(Path(executable).resolve()),
                    bundled=(base == manager.base))

    return {"emulators": list(rows.values())}


def _write_launcher(manager, home, platform, executable, retroarch=False):
    directory = manager.state.resolve() / "emulator_launchers"
    directory.mkdir(parents=True, exist_ok=True)
    if directory.is_symlink():
        raise ValueError("Invalid emulator launcher directory")
    if executable.startswith("flatpak:"):
        app_id = executable.removeprefix("flatpak:")
        command = shlex.join(["/usr/bin/flatpak", "run", app_id])
    else:
        command = shlex.quote(executable)
    # The ROM path is last in the existing adapters. Suites and cores use their own CLI.
    if retroarch:
        core = f"{RETROARCH_CORES[platform]}_libretro.so"
        data = home / ".var/app/org.libretro.RetroArch" if executable.startswith("flatpak:") else home
        core_dir = shlex.quote(str(data / ".config/retroarch/cores"))
        body = (
            f'if [ "$#" -eq 0 ]; then exec {command}; fi\n'
            'for rom do :; done\n'
            f'for dir in {core_dir} "$HOME/.config/retroarch/cores" /app/lib/libretro /usr/lib/libretro; do\n'
            f'  if [ -f "$dir/{core}" ]; then exec {command} -L "$dir/{core}" "$rom"; fi\n'
            'done\n'
            f'exec {command} -L {core} "$rom"\n'
        )
    elif executable == f"flatpak:{RETRODECK}":
        body = f'if [ "$#" -eq 0 ]; then exec {command}; fi\nfor rom do :; done\nexec {command} "$rom"\n'
    elif platform == "psp":
        body = f'case "${{1:-}}" in --memstick=*) shift;; esac\nexec {command} "$@"\n'
    else:
        body = f'exec {command} "$@"\n'
    if platform in {"ps3", "fc", "md"}:
        body = "unset XDG_CONFIG_HOME\n" + body
    fd, path = tempfile.mkstemp(dir=directory, prefix=f"{platform}-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\n" + body)
            os.fchmod(handle.fileno(), 0o755)
        return path
    except BaseException:
        Path(path).unlink(missing_ok=True)
        raise


def apply(manager, home, payload, *, flatpak_system=Path("/var/lib/flatpak/app")):
    platform = _platform(payload.get("platform"), EMULATOR_PLATFORMS)
    executable = payload.get("executable")
    rom_dir = payload.get("rom_dir")
    if not isinstance(executable, str) or not executable:
        raise ValueError("Select a discovered emulator")
    if rom_dir:
        rom_dir = Path(rom_dir).expanduser().resolve(strict=True)
        if not rom_dir.is_dir():
            raise ValueError("ROM directory is invalid")

    with _REGISTRATION_LOCK:
        row = next((row for row in discover(manager, home, flatpak_system=flatpak_system)["emulators"]
                    if row["platform"] == platform and row["executable"] == executable), None)
        if row is None:
            raise ValueError("The selected emulator is no longer available")
        registrations = manager.registrations()
        previous = registrations.get(platform, {})
        if rom_dir is None:
            rom_dir = previous.get("rom_dir") if previous.get("discovered_executable") == executable else None
        if row["already_configured"] and previous and previous.get("rom_dir") == (str(rom_dir) if rom_dir else None):
            return {"platform": platform, "configured": True}

        launcher = None
        if not executable.startswith("flatpak:"):
            path = Path(executable)
            with path.open("rb") as handle:
                if handle.read(4) != b"\x7fELF":
                    raise ValueError("Select a Linux AppImage or ELF program")
            path.chmod(path.stat().st_mode | 0o100)
        if row["already_configured"] and previous:
            executable_path = previous["executable"]
        elif executable.startswith("flatpak:") or row["name"] == "RetroArch":
            launcher = _write_launcher(manager, Path(home), platform, executable, row["name"] == "RetroArch")
            executable_path = launcher
        else:
            executable_path = executable
        registration = {
            "executable": executable_path, "registered_at": time.time(), "discovered_executable": executable,
        }
        if rom_dir:
            registration["rom_dir"] = str(rom_dir)
        registrations[platform] = registration
        try:
            atomic_json(manager.registry, registrations)
        except BaseException:
            if launcher:
                Path(launcher).unlink(missing_ok=True)
            raise
    return {"platform": platform, "configured": True}


def _extensions(platform):
    extras = {"sfc": {".sfc", ".smc"}, "gc": {".iso", ".rvz"}, "wii": {".iso", ".rvz"}, "ps3": {".bin"}}
    return ((ROM_EXTENSIONS.get(platform, set()) | extras.get(platform, set())) & ROM_TYPES) | {".zip", ".7z"}


def scan_roms(manager, home, payload):
    home = Path(home)
    platforms = [_platform(payload["platform"], SYSTEM_FOLDERS)] if payload.get("platform") else SYSTEM_FOLDERS
    limit = payload.get("limit", 200)
    if type(limit) is not int or limit < 1:
        raise ValueError("limit must be a positive integer")
    imported = {
        Path(game["rom_path"]).expanduser().resolve() for game in load_installed_games()
        if isinstance(game.get("rom_path"), str) and game["rom_path"]
    }
    registered = manager.registrations()
    scanned, seen, roms = [], set(), []
    for platform in platforms:
        dirs = _rom_dirs(home, platform)
        configured = registered.get(platform, {}).get("rom_dir")
        if configured and Path(configured).is_dir():
            dirs.insert(0, str(Path(configured).resolve()))
        extensions = _extensions(platform)
        for root in dict.fromkeys(dirs):
            if root not in scanned:
                scanned.append(root)
            for directory, directories, files in os.walk(root):
                directories[:] = sorted(name for name in directories if not name.startswith("."))
                for name in sorted(files):
                    path = Path(directory) / name
                    extension = path.suffix.lower()
                    if (name.startswith(".") or extension not in extensions
                            or (platform == "ps3" and extension == ".bin" and name.upper() != "EBOOT.BIN")
                            or path.is_symlink() or (platform, path) in seen):
                        continue
                    try:
                        if not path.is_file():
                            continue
                        size = path.stat().st_size
                    except OSError:
                        continue
                    seen.add((platform, path))
                    roms.append({"platform": platform, "title": path.stem, "path": str(path),
                                 "size_bytes": size, "ext": extension, "already_imported": path in imported})
                    if len(roms) == limit:
                        return {"roms": roms, "scanned_dirs": scanned}
    return {"roms": roms, "scanned_dirs": scanned}
