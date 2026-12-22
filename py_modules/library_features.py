"""Decky callables for the installed library and emulator workspace."""
import asyncio
import hashlib
import os
from pathlib import Path
import time
import uuid

from emulator_manager import EmulatorManager
from emulator_registry import EMULATOR_PLATFORMS
from installed_games import (
    load_installed_games,
    add_installed_game,
    remove_installed_game,
    evaluate_game_availability,
    relocate_installed_game,
)
from library_state import LibraryState


def ok(data): return {'status': 'success', 'data': data}
def error(exc): return {'status': 'error', 'message': str(exc)}


class LibraryFeatures:
    def _library_history(self):
        if not hasattr(self, '_history'):
            self._history = LibraryState(Path(self._settings_path()).parent / 'library_state.json')
        return self._history

    def _emulator_manager(self):
        return EmulatorManager(self._install_base(), Path(self._settings_path()).parent)

    async def library_dashboard(self):
        try:
            result = await self.list_installed_games()
            if result.get('status') != 'success': return result
            games = self._library_history().enrich(result['data']['games'])
            try:
                from save_snapshots import summarize_snapshots_by_game
                state_dir = Path(self._settings_path()).parent
                snap_map = await asyncio.to_thread(summarize_snapshots_by_game, state_dir, games)
                for g in games:
                    gid = str(g.get('game_id') or '')
                    if gid in snap_map:
                        g['snapshot_status'] = snap_map[gid]
            except Exception:
                pass
            return ok({'games': games, 'show_playtime': bool(self._load_settings_dict().get('show_playtime_widget', True))})
        except Exception as exc: return error(exc)

    async def library_favorite(self, payload=None):
        try:
            payload = payload or {}
            gid = str(payload.get('game_id', ''))
            if not any(str(g.get('game_id')) == gid for g in load_installed_games()): raise ValueError('游戏记录不存在')
            self._library_history().patch(gid, payload.get('favorite'))
            return ok({'ok': True})
        except Exception as exc: return error(exc)

    async def library_forget(self, payload=None):
        try:
            payload = payload or {}
            gid = str(payload.get('game_id', ''))
            remove_shortcut = bool(payload.get('remove_shortcut', False))
            if await self._library_game_running(gid): raise ValueError('游戏运行中，请先退出')
            from installed_games import plan_game_removal
            plan = plan_game_removal(gid, mode='forget_with_shortcut' if remove_shortcut else 'forget_only')
            if not plan.get('found'): raise ValueError('游戏记录不存在')
            if not remove_installed_game(gid): raise ValueError('游戏记录不存在')
            return ok({'ok': True, 'remove_shortcut': remove_shortcut})
        except Exception as exc: return error(exc)

    async def library_launch_info(self, payload=None):
        try:
            gid = str((payload or {}).get('game_id', ''))
            game = next((g for g in load_installed_games() if str(g.get('game_id')) == gid), None)
            if not game: raise ValueError('游戏记录不存在')
            platform = str(game.get('platform', '') or '').strip().lower()
            emu_info = None
            if game.get('rom_path') or str(game.get('game_type') or '').lower() == 'emulator_rom':
                exe = self._emulator_manager().executable(platform)
                emu_info = {'platform': platform, 'installed': bool(exe), 'executable': exe or ''}
            availability = evaluate_game_availability(game, emulator_info=emu_info)
            if not availability.get('available'):
                raise ValueError(availability.get('availability_reason') or '游戏当前不可用，请检查安装目录或存储挂载')
            return ok({'game_id': gid, 'title': game.get('title') or game.get('title_zh') or gid,
                       'appid': int(game.get('steam_appid', 0)) & 0xffffffff,
                       'executable': game.get('steam_exe', ''), 'start_dir': game.get('start_dir') or game.get('install_dir', ''),
                       'launch_options': game.get('launch_options', ''), 'compat_tool': game.get('compat_tool', '')})
        except Exception as exc: return error(exc)

    async def library_relocate_game(self, payload=None):
        try:
            payload = payload or {}
            gid = str(payload.get('game_id') or '').strip()
            new_path = str(payload.get('path') or '').strip()
            if not gid or not new_path:
                raise ValueError('请提供游戏 ID 和新的有效文件路径')
            if await self._library_game_running(gid):
                raise ValueError('游戏运行中，请先退出后再重新定位')
            result = await asyncio.to_thread(relocate_installed_game, gid, new_path)
            if not result.get('ok'):
                raise ValueError(result.get('error') or '重新定位失败')
            if hasattr(self, '_installed_appids_cache'):
                self._installed_appids_cache = None
            return ok({'ok': True, 'game': result['game']})
        except Exception as exc: return error(exc)

    async def library_link_shortcut(self, payload=None):
        try:
            payload = payload or {}
            gid = str(payload.get('game_id', '') or '').strip()
            if not gid:
                raise ValueError('缺少 game_id')
            game = next((g for g in load_installed_games() if str(g.get('game_id')) == gid), None)
            if not game:
                raise ValueError('游戏记录不存在')
            updated = dict(game)
            if bool(payload.get('skip', False)):
                updated['shortcut_link_skipped'] = True
                updated['managed_files'] = bool(updated.get('managed_files', False))
                updated['_manual_edit'] = True
                add_installed_game(updated)
                if hasattr(self, '_installed_appids_cache'):
                    self._installed_appids_cache = None
                return ok({'ok': True, 'skipped': True, 'appid': int(updated.get('steam_appid', 0) or 0)})

            appid = int(payload.get('appid', 0) or 0) & 0xffffffff
            if not appid:
                raise ValueError('Steam 快捷方式编号无效')
            updated['steam_appid'] = appid
            updated.pop('shortcut_candidates', None)
            updated.pop('shortcut_link_skipped', None)
            # 非插件安装条目严格保持 managed_files=False，不因重新关联入口误升权为插件托管文件 (M2)
            updated['managed_files'] = bool(game.get('managed_files', False))
            overrides = set(updated.get('manual_overrides') or [])
            if payload.get('title') is not None and str(payload.get('title')).strip():
                custom_title = str(payload.get('title')).strip()
                updated['title'] = custom_title
                updated['title_zh'] = custom_title
                overrides.add('title')
            if payload.get('cover_url') is not None and str(payload.get('cover_url')).strip():
                updated['cover_url'] = str(payload.get('cover_url')).strip()
                updated['manual_cover'] = True
                overrides.add('cover_url')
            if overrides:
                updated['manual_overrides'] = sorted(overrides)
            updated['_manual_edit'] = True
            add_installed_game(updated)
            if hasattr(self, '_installed_appids_cache'):
                self._installed_appids_cache = None
            return ok({'ok': True, 'appid': appid, 'managed_files': bool(updated['managed_files'])})
        except Exception as exc: return error(exc)

    async def library_update_entry(self, payload=None):
        """手工编辑游戏标题或封面，记入 manual_overrides 以防刷新或修复覆盖 (M2)。"""
        try:
            payload = payload or {}
            gid = str(payload.get('game_id') or '').strip()
            if not gid:
                raise ValueError('缺少 game_id')
            game = next((g for g in load_installed_games() if str(g.get('game_id')) == gid), None)
            if not game:
                raise ValueError('游戏记录不存在')
            updated = dict(game)
            overrides = set(updated.get('manual_overrides') or [])
            if 'title' in payload and str(payload.get('title') or '').strip():
                new_title = str(payload['title']).strip()
                updated['title'] = new_title
                updated['title_zh'] = new_title
                overrides.add('title')
            if 'cover_url' in payload:
                new_cover = str(payload.get('cover_url') or '').strip()
                if new_cover:
                    updated['cover_url'] = new_cover
                    updated['manual_cover'] = True
                    overrides.add('cover_url')
                else:
                    updated.pop('manual_cover', None)
                    overrides.discard('cover_url')
            updated['manual_overrides'] = sorted(overrides)
            updated['managed_files'] = bool(game.get('managed_files', False))
            updated['_manual_edit'] = True
            add_installed_game(updated)
            return ok({'ok': True, 'game': {k: v for k, v in updated.items() if k != '_manual_edit'}})
        except Exception as exc: return error(exc)

    async def emulator_inventory(self):
        try:
            manager = self._emulator_manager()
            rows = await asyncio.to_thread(lambda: [manager.status(p) for p in EMULATOR_PLATFORMS])
            return ok({'emulators': rows})
        except Exception as exc: return error(exc)

    async def emulator_register_local(self, payload=None):
        try:
            payload = payload or {}
            platform = str(payload.get('platform', ''))
            async with self._emulator_lock(platform):
                await self._check_emulator_idle(platform)
                return ok(await asyncio.to_thread(self._emulator_manager().register, platform, str(payload.get('path', ''))))
        except Exception as exc: return error(exc)

    async def emulator_configure(self, payload=None):
        try:
            platform = str((payload or {}).get('platform', ''))
            async with self._emulator_lock(platform):
                await self._check_emulator_idle(platform)
                return ok(await asyncio.to_thread(self._emulator_manager().configure, platform))
        except Exception as exc: return error(exc)

    async def emulator_import_firmware(self, payload=None):
        try:
            payload = payload or {}; platform = str(payload.get('platform', ''))
            async with self._emulator_lock(platform):
                await self._check_emulator_idle(platform)
                return ok(await asyncio.to_thread(self._emulator_manager().import_firmware, platform, str(payload.get('path', ''))))
        except Exception as exc: return error(exc)

    async def emulator_restore_config(self, payload=None):
        try:
            payload = payload or {}; platform = str(payload.get('platform', ''))
            async with self._emulator_lock(platform):
                await self._check_emulator_idle(platform)
                return ok(await asyncio.to_thread(self._emulator_manager().restore, platform, str(payload.get('backup', ''))))
        except Exception as exc: return error(exc)

    async def _emulator_running(self, platform):
        from gamewatch import process_snapshot
        executable = self._emulator_manager().executable(platform)
        if not executable: return False
        records = await asyncio.to_thread(process_snapshot)
        return any(executable in r['args'] or r['exe'] == executable for r in records)

    def _emulator_lock(self, platform):
        self._emulator_manager().info(platform)
        if not hasattr(self, '_emulator_locks'): self._emulator_locks = {}
        return self._emulator_locks.setdefault(platform, asyncio.Lock())

    async def _check_emulator_idle(self, platform):
        if await self._emulator_running(platform): raise ValueError('请先关闭模拟器和使用它的游戏')
        if any(t.get('game_id') == platform + '_emulator' and t.get('import_status') not in ('complete', 'failed')
               and t.get('extract_status') != 'failed' and t.get('status') not in ('failed', 'cancelled')
               for t in getattr(self, '_downloads', {}).values()):
            raise ValueError('模拟器正在安装，请等待任务结束或取消下载')

    async def _library_game_running(self, gid):
        from gamewatch import process_snapshot, game_is_running
        if gid in self._library_history().active: return True
        game = next((g for g in load_installed_games() if g.get('game_id') == gid), None)
        return bool(game and game_is_running(game, await asyncio.to_thread(process_snapshot)))

    async def emulator_remove(self, payload=None):
        try:
            platform = str((payload or {}).get('platform', ''))
            async with self._emulator_lock(platform):
                await self._check_emulator_idle(platform)
                result = await asyncio.to_thread(self._emulator_manager().remove, platform)
            removed = [g for g in load_installed_games() if g.get('game_id') == platform + '_emulator']
            remove_installed_game(platform + '_emulator')
            result['appids'] = [int(g.get('steam_appid', 0)) & 0xffffffff for g in removed if g.get('steam_appid')]
            return ok(result)
        except Exception as exc: return error(exc)

    async def emulator_prepare_shortcut(self, payload=None):
        try:
            platform = str((payload or {}).get('platform', ''))
            manager = self._emulator_manager(); info = manager.info(platform)
            executable = manager.executable(platform)
            if not executable: raise ValueError('请先安装或关联模拟器')
            gid = platform + '_emulator'
            from install_pipeline import emulator_launch_options
            existing = next((g for g in load_installed_games() if g.get('game_id') == gid and g.get('steam_exe') == executable), {})
            return ok(self._prepare_library_import({'game_id': gid, 'title': info['display'] + ' 模拟器', 'platform': platform,
                'steam_exe': executable, 'start_dir': str(Path(executable).parent), 'install_dir': str(Path(executable).parent),
                'launch_options': emulator_launch_options(platform, executable), 'game_type': 'emulator', 'managed_files': False, 'steam_appid': existing.get('steam_appid', 0)}))
        except Exception as exc: return error(exc)

    async def emulator_mark_verified(self, payload=None):
        """记录指定平台模拟器已完成启动验证 (E1 / T08)。"""
        try:
            platform = str((payload or {}).get('platform', ''))
            return ok(await asyncio.to_thread(self._emulator_manager().mark_launch_verified, platform))
        except Exception as exc: return error(exc)

    async def emulator_impact_preview(self, payload=None):
        """预览变更模拟器后受影响的游戏与启动入口清单 (E2 / T11)。"""
        try:
            payload = payload or {}
            platform = str(payload.get('platform', ''))
            new_exe = str(payload.get('new_executable', '') or '')
            return ok(await asyncio.to_thread(self._emulator_manager().preview_impact, platform, new_executable=new_exe))
        except Exception as exc: return error(exc)

    async def emulator_repair_shortcuts(self, payload=None):
        """按用户确认列表批量修复关联 ROM 的 Steam 入口与启动参数 (E2 / T11)。"""
        try:
            payload = payload or {}
            platform = str(payload.get('platform', ''))
            game_ids = payload.get('game_ids')
            confirm = bool(payload.get('confirm', False))
            async with self._emulator_lock(platform):
                await self._check_emulator_idle(platform)
                res = await asyncio.to_thread(
                    self._emulator_manager().repair_affected_shortcuts,
                    platform,
                    game_ids=game_ids,
                    confirm=confirm,
                )
                if hasattr(self, '_installed_appids_cache'):
                    self._installed_appids_cache = None
                return ok(res)
        except Exception as exc: return error(exc)

    def _prepare_library_import(self, game):
        if not hasattr(self, '_library_imports'): self._library_imports = {}
        now = time.monotonic()
        self._library_imports = {k: v for k, v in self._library_imports.items() if now - v['created'] < 600}
        token = uuid.uuid4().hex
        self._library_imports[token] = {'game': game, 'created': now}
        return {'token': token, 'game_id': game['game_id'], 'title': game['title'], 'appid': int(game.get('steam_appid', 0)) & 0xffffffff,
                'executable': game['steam_exe'], 'start_dir': game['start_dir'], 'launch_options': game['launch_options']}

    async def library_prepare_rom(self, payload=None):
        try:
            payload = payload or {}; platform = str(payload.get('platform', ''))
            manager = self._emulator_manager(); manager.info(platform)
            path = Path(str(payload.get('path', ''))).expanduser().resolve(strict=True)
            if not path.is_file(): raise ValueError('请选择 ROM 文件')
            from install_pipeline import ROM_EXTENSIONS, emulator_launch_options
            if platform == 'ps3':
                if path.name.upper() != 'EBOOT.BIN': raise ValueError('RPCS3 请选择已解包游戏的 EBOOT.BIN；PKG 和固件请先在模拟器中安装')
            elif path.suffix.lower() not in ROM_EXTENSIONS[platform] or path.suffix.lower() in ('.cia', '.pkg', '.nsz', '.xcz', '.32x'):
                raise ValueError('该文件不能直接启动，请先在模拟器中安装或转换为支持的 ROM 格式')
            if any(c in str(path) for c in ('"', '\n', '\r', '\x00')): raise ValueError('文件路径包含不支持的引号或换行符，请重命名')
            executable = manager.executable(platform)
            if not executable: raise ValueError('请先安装或关联该平台的模拟器')
            gid = 'local_' + platform + '_' + hashlib.sha256(str(path).encode()).hexdigest()[:20]
            existing = next((g for g in load_installed_games() if g.get('game_id') == gid and g.get('steam_exe') == executable), {})
            title = str(payload.get('title') or path.stem).strip()[:200]
            rom_size = path.stat().st_size
            return ok(self._prepare_library_import({'game_id': gid, 'title': title, 'platform': platform, 'game_type': 'emulator_rom',
                'steam_exe': executable, 'rom_path': str(path), 'launch_options': emulator_launch_options(platform, executable, str(path)),
                'start_dir': str(Path(executable).parent), 'install_dir': str(path.parent),
                'download_bytes': 0, 'install_size_bytes': rom_size, 'size_bytes': rom_size,
                'managed_files': False, 'steam_appid': existing.get('steam_appid', 0)}))
        except Exception as exc: return error(exc)

    async def library_commit_import(self, payload=None):
        try:
            payload = payload or {}; token = str(payload.get('token', ''))
            pending = getattr(self, '_library_imports', {}).get(token)
            if not pending or time.monotonic() - pending['created'] >= 600: raise ValueError('导入确认已过期，请重新选择文件')
            appid = int(payload.get('appid', 0)) & 0xffffffff
            if not appid: raise ValueError('Steam 快捷方式编号无效')
            game = dict(pending['game'])
            if not Path(game['steam_exe']).is_file() or (game.get('rom_path') and not Path(game['rom_path']).is_file()): raise ValueError('模拟器或 ROM 文件已移动，请重新导入')
            game['steam_appid'] = appid
            add_installed_game(game)
            self._library_imports.pop(token)
            return ok({'ok': True, 'game_id': game['game_id']})
        except Exception as exc: return error(exc)
