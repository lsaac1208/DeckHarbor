"""Regression coverage for the 1.0.0 independent review. Uses a temporary home."""
import asyncio
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'py_modules')]
sys.modules.setdefault('decky', SimpleNamespace(
    logger=SimpleNamespace(**{k: lambda *a, **kw: None for k in ('debug', 'info', 'warning', 'error', 'exception')}),
    emit=lambda *a, **kw: None, emit_event=lambda *a, **kw: None,
))
import main
import build_info
import cloud_save
import installed_games
import save_snapshots
import storage_advisor
from vdf import binary_dumps


class ReleaseReview(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {'HOME': str(self.root), 'DECKY_USER_HOME': str(self.root)}))
        self.state = self.root / '.local/share/NewFreedeck'
        self.state.mkdir(parents=True)
        self.enterContext(patch.object(main, '_state_dir', return_value=str(self.state)))
        self.plugin = main.Plugin()
        self.plugin._catalog_items = []
        self.plugin._downloads = {}
        self.plugin._engine = SimpleNamespace(ready=False)
        self.plugin._persist_downloads = lambda: None
        self.background = []
        def capture(coro):
            self.background.append(coro.cr_code.co_name)
            coro.close()
        self.plugin._start_background = capture

    async def check_siblings(self, a, b):
        saves = self.root / '.local/share/mgba/saves'
        saves.mkdir(parents=True)
        games = []
        for key, title in [('A', a), ('B', b)]:
            rom = self.root / (title + '.gba')
            rom.write_bytes(b'fixture')
            (saves / (title + '.sav')).write_text(key + '1')
            games.append(dict(game_id=key, title=title, game_type='emulator_rom', platform='gba', rom_path=str(rom)))
        installed_games.save_installed_games(games)
        with patch.object(save_snapshots.SaveScanner, 'load_manifest', AsyncMock(return_value={})):
            game = (await save_snapshots.discover_games(str(self.root / 'FreedeckGames'), 'A'))['A']
            snap = save_snapshots.create_snapshot(str(self.state), game, 'snapshot A')
            for key, title in [('A', a), ('B', b)]:
                (saves / (title + '.sav')).write_text(key + '2')
            preview = save_snapshots.preview_snapshot_restore(str(self.state), game, snap['snapshot_id'])
            save_snapshots.restore_snapshot(str(self.state), game, snap['snapshot_id'], expected_token=preview['preview_token'])
            self.assertEqual((saves / (b + '.sav')).read_text(), 'B2', f'{b} changed when restoring {a}')
            self.assertEqual((saves / (a + '.sav')).read_text(), 'A1')

    async def test_control_distinct_names(self):
        await self.check_siblings('GameA', 'GameB')

    async def test_s01_sequel(self):
        await self.check_siblings('Advance Wars', 'Advance Wars 2')

    async def test_s01_hyphen(self):
        await self.check_siblings('Metroid', 'Metroid-Fusion')

    async def test_s01_dot(self):
        await self.check_siblings('Sonic', 'Sonic.2')

    def test_f1_real_state_names(self):
        names = {'download_tasks.json', 'local_emulators.json', 'emulator_verifications.json', 'installed_games.json'}
        for name in names:
            (self.state / name).write_text('{}')
        copied = build_info.backup_runtime_state(self.state, self.root / 'backup')['files']
        self.assertEqual(names - set(copied), set())

    def add_download(self, tid, name, paused=False):
        file = self.root / name
        file.write_bytes(b'bad')
        status = 'paused' if paused else 'complete'
        item = dict(name=name, disk_path=str(file), status=status, completed_bytes=3, size_bytes=3)
        task = dict(task_id=tid, game_id=tid, platform='pc', file_path=str(file), file_names=[name],
                    file_items=[item], status=status, download_dir=str(self.root),
                    extract_status='' if paused else 'failed', extract_task_id='previous',
                    first_failed_file='Assets/level1.pak')
        self.plugin._downloads[tid] = task
        return task

    async def test_d01_shared_old_task_files(self):
        self.add_download('A', 'PC.zip')
        self.add_download('B', 'PC.zip', paused=True)
        files = [self.root / ('PC.zip' + suffix) for suffix in ('', '.aria2', '.partmeta.json')]
        for f in files:
            f.write_bytes(b'owned by B')
        await self.plugin.download_replace_package({'task_id': 'A', 'file_name': 'PC.zip'})
        self.assertEqual([f.name for f in files if not f.exists() or f.read_bytes() != b'owned by B'], [])

    async def test_d06_member_is_not_volume(self):
        task = self.add_download('C', 'Game.part1.rar')
        ret = await self.plugin.download_replace_package({'task_id': 'C', 'file_name': task['first_failed_file']})
        self.assertFalse(ret.get('status') == 'success' and Path(task['file_path']).exists()
                         and task['file_items'][0]['completed_bytes'] == 3,
                         'Replacement claimed success but kept both bad package and old byte count')

    async def test_d06_resume_after_replacement(self):
        task = self.add_download('C', 'Game.part1.rar')
        await self.plugin.download_replace_package({'task_id': 'C', 'file_name': 'Game.part1.rar'})
        Path(task['file_path']).write_bytes(b'new')
        task['status'] = 'complete'
        task['file_items'][0].update(status='complete', completed_bytes=3)
        self.plugin._engine = SimpleNamespace(ready=True, rpc=object())
        self.plugin._get_download_coordinator = lambda: SimpleNamespace(poll_task=AsyncMock(return_value=True))
        self.plugin._link_fetcher_for_task = lambda _: None
        await self.plugin._advance_task('C')
        self.assertIn('_delayed_extract', self.background, str((task.get('extract_task_id'),task.get('extract_status'))))

    async def broken_import(self):
        account = self.root / 'userdata' / '42'
        cfg = account / 'config'
        cfg.mkdir(parents=True)
        (cfg / 'shortcuts.vdf').write_bytes(binary_dumps({'shortcuts': {}}))
        exe = self.root / 'demo.exe'
        exe.write_bytes(b'test')
        task = dict(task_id='D', game_id='demo', game_title='Demo', steam_appid=2147483999,
                    platform='pc', game_type='pc', status='complete', extract_status='complete',
                    import_status='applying', extract_output=str(self.root), steam_exe=str(exe),
                    start_dir=str(self.root), import_intent={'account_dir': str(account)})
        self.plugin._downloads['D'] = task
        idx = cloud_save.LocalIndex()
        idx.mark_confirm('demo', 'conflict', reason='pending')
        with patch.object(main, '_resolve_steam_userdata_for_write', return_value=(str(account), '')):
            await self.plugin.import_applied({'task_id': 'D'})
        self.assertIn('shortcut_not_in_vdf', task['verification_issues'])
        return task, idx

    async def test_l07_no_entry_no_success(self):
        task, _ = await self.broken_import()
        self.assertNotEqual(task['import_status'], 'complete', str(task.get('verification_issues')))

    async def test_s04_reinstall_preserves_decision(self):
        _, idx = await self.broken_import()
        self.assertTrue(idx.get_confirm('demo'), 'Pending cloud conflict disappeared')

    def prepare_backup(self):
        installed_games.save_installed_games([dict(game_id='sample', title='Sample', platform='pc')])
        self.plugin._is_game_running_for_save = lambda *args: False
        self.plugin._load_settings_dict = lambda: {}
        folder = self.root / 'saves'
        folder.mkdir()
        files = [folder / name for name in ('a.sav', 'b.sav')]
        for f in files:
            f.write_text('OLD')
        backup = cloud_save._backup_local_saves('sample', [str(folder)])
        for f in files:
            f.write_text('NEW')
        return files, backup

    async def test_restore_failure_is_atomic(self):
        files, backup = self.prepare_backup()
        real_replace = os.replace
        targets = []
        def fail_second(src, dst):
            if Path(dst) in files:
                targets.append(dst)
                if len(targets) == 2:
                    raise OSError('write interrupted')
            return real_replace(src, dst)
        with patch.object(os, 'replace', fail_second):
            res = await self.plugin.cloud_save_backup_restore({'backup_path': backup})
        self.assertEqual(res['status'], 'error')
        self.assertGreaterEqual(len(targets), 2, res)
        self.assertEqual([f.read_text() for f in files], ['NEW', 'NEW'])

    async def test_s17_restore_while_running(self):
        files, backup = self.prepare_backup()
        self.plugin._is_game_running_for_save = unittest.mock.Mock(return_value=True)
        await self.plugin.cloud_save_backup_restore({'backup_path': backup})
        self.plugin._is_game_running_for_save.assert_called_once()
        self.assertEqual([f.read_text() for f in files], ['NEW', 'NEW'])

    async def test_d10_simultaneous_requests(self):
        entered = asyncio.Event()
        done = asyncio.Event()
        async def start(*args):
            entered.set()
            await done.wait()
            return {'task_id': 'one'}
        self.plugin._download_start_once = AsyncMock(side_effect=start)
        call = lambda: asyncio.create_task(self.plugin.download_start({'request_id': 'r'}))
        a = call()
        await asyncio.wait_for(entered.wait(), 2)
        b = call()
        await asyncio.sleep(0)
        done.set()
        self.assertEqual(await a, await b)
        self.plugin._download_start_once.assert_awaited_once()

    async def test_d07_cancel_prevents_late_extraction(self):
        task = self.add_download('X', 'archive.zip')
        task['extract_status'] = 'queued'
        self.plugin._auto_extract = AsyncMock()
        await self.plugin.download_extract_cancel({'task_id': 'X'})
        self.plugin._reset_extraction('X', task)
        with patch.object(asyncio, 'sleep', AsyncMock()):
            await self.plugin._delayed_extract('X', task, 0)
        self.plugin._auto_extract.assert_not_called()

    async def test_l03_account_switch_before_callback(self):
        task = self.add_download('A', 'demo.zip')
        task['import_intent'] = {'account_dir': str(self.root / '42')}
        with patch.object(main, '_resolve_steam_userdata_for_write', return_value=(str(self.root / '43'), '')):
            for fn in (self.plugin.steam_check_import_account, self.plugin.steam_finish_import):
                res = await fn({'task_id':'A', 'appid':2147483999})
                self.assertEqual(res['status'], 'error')
        self.assertNotIn('steam_appid', task)

    async def test_s16_platform_requires_fresh_confirmation(self):
        self.plugin._ok = True
        self.plugin._session_mgr = self.plugin._tianyi = None
        self.plugin._load_settings_dict = lambda: {}
        self.plugin._is_game_running_for_save = lambda *args: False
        games = []
        for name in ('A', 'B'):
            path = self.root / '.config/ppsspp/PSP/SAVEDATA' / ('ULUS-' + name)
            path.mkdir(parents=True)
            (path / 'DATA.BIN').write_bytes(b'new save')
            games.append(dict(game_id=name, title=name, platform='psp', game_type='emulator_rom', rom_path=str(self.root / (name+'.iso'))))
        installed_games.save_installed_games(games)
        preview = await self.plugin.cloud_save_preview({'game_id':'A'})
        row = preview['data']['games'][0]
        self.assertEqual(row['affected_games'], ['A','B'])
        self.assertEqual(row['file_count'], 2)
        self.assertFalse(row['has_rule'])
        for token in (None, 'expired'):
            res = await self.plugin.cloud_save_download({'game_id':'A', 'platform_token':token})
            self.assertIn('共享平台', str(res))

    async def test_n3_mixed_build_preserves_queue_and_files(self):
        import copy
        task = self.add_download('A', 'demo.zip')
        original = copy.deepcopy(task)
        self.plugin._client_build_info = {'frontend_version':'0.0.1'}
        for fn in (self.plugin.download_cleanup_files, self.plugin.download_cleanup_staging, self.plugin.download_replace_package):
            res = await fn({'task_id':'A', 'file_name':'demo.zip'})
            self.assertIn('混装', str(res))
            self.assertEqual(task, original)
            self.assertEqual(Path(task['file_path']).read_bytes(), b'bad')

    def test_t07_same_volume_quarantine(self):
        file = self.root / '.local/share/Steam/steamapps/compatdata/777/pfx/drive_c/users/steamuser/AppData/Roaming/Game/slot.dat'
        file.parent.mkdir(parents=True)
        file.write_bytes(b'x' * 1048576)
        media = self.root / 'media'
        row = storage_advisor.overview(self.root, self.state, media_root=media)['orphaned_compatdata'][0]
        result = storage_advisor.clean(self.root, self.state, {'orphan_items': [
            dict(appid='777', path=row['canonical_path'], preview_token=row['preview_token'], mode='quarantine')
        ]}, media_root=media)
        self.assertTrue(list((self.state / 'quarantine').rglob('slot.dat')))
        self.assertEqual(result['freed_bytes'], 0, 'Moving a file within the same volume did not release its bytes')


if __name__ == '__main__':
    unittest.main(verbosity=2)
