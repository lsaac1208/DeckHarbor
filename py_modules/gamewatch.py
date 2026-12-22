"""Observe Steam game processes once per tick; shared ROM directories are not identities."""
from __future__ import annotations
import asyncio
import os
import time
from pathlib import Path


def _clock_pair() -> tuple[float, float]:
    return time.time(), time.monotonic()

_PLATFORM_PROCESS_HINTS = {
    "gba": ("mgba",),
    "nds": ("melonds",),
    "3ds": ("lime3ds", "azahar", "citra"),
    "ps1": ("duckstation",),
    "ps2": ("pcsx2",),
    "ps3": ("rpcs3",),
    "psp": ("ppsspp",),
    "fc": ("nestopia",),
    "md": ("blastem",),
    "switch": ("eden", "yuzu", "suyu", "ryujinx", "citron"),
}


def process_snapshot(proc_root='/proc'):
    records = []
    try:
        processes = list(Path(proc_root).iterdir())
    except FileNotFoundError:
        return records
    for proc in processes:
        if not proc.name.isdigit() or int(proc.name) == os.getpid(): continue
        try:
            args = [a.decode(errors='replace') for a in (proc / 'cmdline').read_bytes().split(b'\0') if a]
            if not args: continue
            try: exe = os.readlink(proc / 'exe')
            except OSError: exe = ''
            appids = set()
            try:
                for entry in (proc / 'environ').read_bytes().split(b'\0'):
                    key, _, value = entry.partition(b'=')
                    if key in (b'SteamAppId', b'SteamGameId', b'SteamOverlayGameId') and value.isdigit():
                        number = int(value)
                        appids.add((number >> 32 if number > 0xffffffff else number) & 0xffffffff)
            except (OSError, PermissionError): pass
            records.append({'args': args, 'exe': exe, 'appids': appids})
        except (OSError, PermissionError): continue
    return records


def game_is_running(game, processes):
    appid = int(game.get('steam_appid', 0) or 0) & 0xffffffff
    rom = str(game.get('rom_path') or '')
    exe = str(game.get('steam_exe') or '').strip('"')
    for proc in processes:
        if appid and appid in proc['appids']: return True
        if rom and rom in proc['args']: return True
        if not rom and exe and (exe == proc['exe'] or exe in proc['args']): return True
    return False


def emulator_is_running(platform: str, processes, *, steam_exe: str = "", install_base: str = "") -> bool:
    plat = str(platform or "").strip().lower()
    if not plat or plat == "pc":
        return False
    exe_clean = str(steam_exe or "").strip('"')
    hints = _PLATFORM_PROCESS_HINTS.get(plat, ())
    emu_dir = str(Path(install_base) / "Emulators" / plat) if install_base else ""
    for proc in processes:
        proc_exe = str(proc.get("exe") or "")
        args = [str(a) for a in (proc.get("args") or ())]
        if exe_clean and (proc_exe == exe_clean or any(a == exe_clean or a.startswith(exe_clean) for a in args)):
            return True
        if emu_dir and ((proc_exe and proc_exe.startswith(emu_dir)) or any(emu_dir in a for a in args)):
            return True
        haystack = " ".join([Path(proc_exe).name.lower(), *[Path(a).name.lower() for a in args[:2]]])
        if any(hint in haystack for hint in hints):
            return True
    return False


def ensure_game_not_running(game: dict, *, install_base: str = "", proc_root: str = "/proc") -> None:
    """Fail closed before mutating saves if the game or its emulator process is running."""
    processes = process_snapshot(proc_root)
    if game_is_running(game, processes):
        raise ValueError("游戏正在运行，请先退出游戏后再操作存档")
    platform = str(game.get("platform") or "").strip().lower()
    is_emu = bool(game.get("rom_path")) or str(game.get("game_type") or "") in {"emulator_rom", "emulator_tool", "emulator"}
    if is_emu and emulator_is_running(platform, processes, steam_exe=str(game.get("steam_exe") or ""), install_base=install_base):
        raise ValueError("模拟器正在运行，请先关闭模拟器后再操作存档")


def _emit_game_running_changed(running_ids: set[str]) -> None:
    try:
        import decky
        import inspect

        emit = getattr(decky, "emit", None) or getattr(decky, "emit_event", None)
        if emit:
            res = emit("game_running_changed", sorted(str(gid) for gid in running_ids))
            if inspect.isawaitable(res):
                try:
                    asyncio.create_task(res)
                except RuntimeError:
                    pass
    except Exception:
        pass


class GameWatch:
    def __init__(self, on_start=None, on_end=None, interval=10.0, on_observe=None):
        self._on_start, self._on_end = on_start, on_end
        self._interval, self._on_observe = interval, on_observe
        self._prev = {}
        self._task = None
        self._callbacks = {}
        self._last_emitted: set[str] = set()

    async def start(self):
        if self._task is None: self._task = asyncio.create_task(self._loop())

    async def stop(self):
        pending = list(self._callbacks.values())
        if self._task:
            pending.append(self._task)
            self._task = None
        for task in pending:
            task.cancel()
        self._callbacks.clear()
        if pending:
            await asyncio.wait(pending, timeout=0.75)
        if self._on_observe:
            await asyncio.to_thread(self._on_observe, set())

    async def _loop(self):
        last_wall, last_mono = _clock_pair()
        self.wake_resumes = getattr(self, "wake_resumes", 0)
        while True:
            wall_now, mono_now = _clock_pair()
            wall_dt = wall_now - last_wall
            mono_dt = mono_now - last_mono
            last_wall = wall_now
            last_mono = mono_now
            if (wall_dt - mono_dt) > max(15.0, float(self._interval or 10.0) * 3.0):
                self.wake_resumes += 1
                import logging
                logging.getLogger('NewFreedeck').info(
                    'gamewatch detected suspend/wake gap (%.1fs wall vs %.1fs monotonic)',
                    wall_dt,
                    mono_dt,
                )
            for gid, cb_task in list(self._callbacks.items()):
                if cb_task.done():
                    self._callbacks.pop(gid, None)
            try:
                await asyncio.wait_for(
                    self._tick(),
                    timeout=max(30.0, float(self._interval or 10.0) * 3.0),
                )
            except asyncio.CancelledError:
                raise
            except Exception:
                import logging
                logging.getLogger('NewFreedeck').exception('gamewatch tick failed')
            await asyncio.sleep(self._interval)

    async def _tick(self):
        from installed_games import load_installed_games
        games = load_installed_games()
        processes = await asyncio.to_thread(process_snapshot)
        current = {str(g['game_id']): g for g in games if g.get('game_id') and not str(g['game_id']).endswith('_emulator') and game_is_running(g, processes)}
        if self._on_observe: self._on_observe(set(current))
        current_ids = set(current)
        previous, self._prev = self._prev, current
        if current_ids != set(previous) or current_ids != self._last_emitted:
            if current_ids != self._last_emitted:
                self._last_emitted = set(current_ids)
                _emit_game_running_changed(current_ids)
        for group, callback in ((set(current) - set(previous), self._on_start), (set(previous) - set(current), self._on_end)):
            if not callback: continue
            for gid in group:
                game = current.get(gid) or previous[gid]
                previous_task = self._callbacks.get(gid)
                async def notify(callback=callback, game=game, gid=gid, previous_task=previous_task):
                    try:
                        if previous_task: await previous_task
                        await callback(gid, int(game.get('steam_appid', 0)), str(game.get('install_dir', '')))
                    except asyncio.CancelledError: raise
                    except Exception:
                        import logging
                        logging.getLogger('NewFreedeck').exception('gamewatch lifecycle callback failed')
                    finally:
                        if self._callbacks.get(gid) is asyncio.current_task(): self._callbacks.pop(gid, None)
                self._callbacks[gid] = asyncio.create_task(notify())
        # Cloud work can be slow; never delay process observations/playtime recording.
        await asyncio.sleep(0)
