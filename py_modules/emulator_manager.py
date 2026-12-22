"""Emulator inventory, local registration and reversible configuration operations."""
from __future__ import annotations
import json
import os
from pathlib import Path
import shutil
import stat
import time
import uuid
from emulator_registry import EMULATOR_PLATFORMS
from emulator_deploy import detect_emulator_executable_recursive
from library_state import atomic_json

CONFIGS = {
    'switch': ['user/config/qt-config.ini'],
    'ps1': ['settings.ini', 'portable.txt'],
    'ps2': ['inis/PCSX2.ini', 'inis/PCSX2_ui.ini', 'portable.ini'],
    'ps3': ['config/rpcs3/config.yml', 'config/rpcs3/input_configs/global/Default.yml'],
    'psp': ['memstick/PSP/SYSTEM/ppsspp.ini', 'portable.txt'],
    '3ds': ['user/config/qt-config.ini'], 'gba': ['config.ini', 'portable.ini'],
    'nds': ['melonDS.ini', 'melonDS.toml'],
    'fc': ['config/nestopia/nestopia.conf', 'config/nestopia/input.conf'], 'md': ['config/blastem/blastem.cfg'],
}
GUIDANCE = {
    'switch': '密钥放在 user/keys；固件请在模拟器中安装。',
    'ps1': 'BIOS 放在 bios；在 DuckStation 中选择正确区域的 BIOS。',
    'ps2': 'BIOS 放在 bios；在 PCSX2 中选择 BIOS。',
    'ps3': '请在 RPCS3 中安装固件和 PKG；目录游戏选择 PS3_GAME/USRDIR/EBOOT.BIN 导入。',
    'psp': '无需外置 BIOS。', '3ds': 'CIA 请先在模拟器中安装；直接启动可用 .3ds/.cci/.cxi。',
    'gba': '通常无需外置 BIOS；可在模拟器中指定可选 BIOS。',
    'nds': '可使用模拟器内置 BIOS；外置文件放在模拟器目录并在设置中选择。',
    'fc': 'FDS 游戏需要在模拟器内指定磁碟系统 BIOS。',
    'md': '使用 BlastEm 支持的 Mega Drive ROM；不支持的扩展硬件需另选模拟器。',
}


class EmulatorManager:
    def __init__(self, install_base, state_dir):
        self.base = Path(install_base).expanduser().resolve()
        self.state = Path(state_dir)
        self.registry = self.state / 'local_emulators.json'
        self.verifications_file = self.state / 'emulator_verifications.json'

    def info(self, platform):
        if platform not in EMULATOR_PLATFORMS:
            raise ValueError('未知模拟器平台')
        return EMULATOR_PLATFORMS[platform]

    def registrations(self):
        if not self.registry.exists(): return {}
        data = json.loads(self.registry.read_text())
        if not isinstance(data, dict): raise ValueError('本地模拟器登记文件格式异常')
        return data

    def executable(self, platform):
        self.info(platform)
        entry = self.registrations().get(platform, {})
        if entry:
            path = Path(entry['executable'])
            return str(path) if path.is_file() else None
        return detect_emulator_executable_recursive(str(self.base / 'Emulators' / platform))

    def runtime_root(self, platform):
        executable = self.executable(platform)
        return Path(executable).parent if executable else self.base / 'Emulators' / platform

    def register(self, platform, path):
        self.info(platform)
        executable = Path(path).expanduser().resolve(strict=True)
        if not executable.is_file(): raise ValueError('请选择模拟器可执行文件')
        with executable.open('rb') as file: header = file.read(4)
        if header != b'\x7fELF': raise ValueError('请选择 Linux AppImage 或 ELF 程序')
        executable.chmod(executable.stat().st_mode | stat.S_IXUSR)
        data = self.registrations()
        data[platform] = {'executable': str(executable), 'registered_at': time.time()}
        atomic_json(self.registry, data)
        self.clear_launch_verification(platform)
        return self.status(platform)

    def _load_verifications(self):
        if not self.verifications_file.exists():
            return {}
        try:
            data = json.loads(self.verifications_file.read_text(encoding='utf-8'))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def mark_launch_verified(self, platform, executable=None):
        self.info(platform)
        exe = str(executable or self.executable(platform) or '').strip()
        if not exe:
            raise ValueError('请先安装或关联模拟器程序')
        data = self._load_verifications()
        data[platform] = {
            'executable': str(Path(exe).expanduser().resolve(strict=False)),
            'verified_at': time.time(),
        }
        atomic_json(self.verifications_file, data)
        return self.status(platform)

    def clear_launch_verification(self, platform):
        data = self._load_verifications()
        if platform in data:
            del data[platform]
            atomic_json(self.verifications_file, data)

    def status(self, platform):
        info = self.info(platform)
        executable = self.executable(platform)
        root = self.runtime_root(platform)
        checks = [{'label': '模拟器程序', 'path': executable or str(root), 'ok': bool(executable)},
                  {'label': '执行权限', 'path': executable or '', 'ok': bool(executable and os.access(executable, os.X_OK))}]
        for rel in CONFIGS[platform]:
            if platform == 'nds' and rel == ('melonDS.ini' if (root / 'melonDS.toml').exists() else 'melonDS.toml'): continue
            path = root / rel
            checks.append({'label': '配置文件', 'path': str(path), 'ok': path.is_file() and (rel in ('portable.txt', 'portable.ini') or path.stat().st_size > 0)})
        # Presence checks deliberately do not claim that firmware has been validated.
        firmware = []
        candidates = {'switch': ['user/keys/prod.keys'], 'nds': ['bios7.bin', 'bios9.bin', 'firmware.bin']}.get(platform, [])
        if platform in ('ps1', 'ps2'):
            bios = root / 'bios'
            firmware = [str(p) for p in sorted(bios.glob('*')) if p.is_file() and p.suffix.lower() in ('.bin', '.rom', '.bios')] if bios.is_dir() else []
        else:
            firmware = [str(root / rel) for rel in candidates if (root / rel).is_file()]
        backup_root = self.state / 'emulator_config_backups' / platform
        backups = sorted(p.name for p in backup_root.iterdir() if (p / 'manifest.json').is_file()) if backup_root.exists() else []
        config_ok = all(c['ok'] for c in checks[2:]) if len(checks) > 2 else True
        ver = self._load_verifications().get(platform, {})
        norm_exe = str(Path(executable).expanduser().resolve(strict=False)) if executable else ''
        launch_verified = bool(executable and ver and str(ver.get('executable') or '') == norm_exe)
        if not executable:
            readiness_stage = 'not_found'
            readiness_label = '未找到程序'
            next_step = '请先下载安装或关联本地模拟器程序'
        elif not config_ok:
            readiness_stage = 'needs_config'
            readiness_label = '待配置'
            next_step = '已找到程序与权限；请点击「备份并应用推荐配置」'
        elif not launch_verified:
            readiness_stage = 'needs_launch_verify'
            readiness_label = '待验证'
            next_step = '配置已就绪；请在模拟器中心点击「启动模拟器」或实机启动一款游戏完成验证'
        else:
            readiness_stage = 'verified_launch'
            readiness_label = '已验证启动'
            next_step = '已通过启动与配置检查'
        return {'platform': platform, 'name': info['display'], 'adapter': info['adapter'], 'icon': info['icon'],
                'installed': bool(executable), 'executable': executable or '', 'install_dir': str(root),
                'external': platform in self.registrations(), 'checks': checks, 'firmware_files': firmware,
                'guidance': GUIDANCE[platform], 'backup_count': len(backups), 'latest_backup': backups[-1] if backups else '',
                'readiness_stage': readiness_stage, 'readiness_label': readiness_label,
                'launch_verified': launch_verified, 'next_step': next_step}

    def backup(self, platform):
        self.info(platform)
        root = self.runtime_root(platform).resolve()
        if str(root) in ('/', '/usr', '/usr/bin', '/bin', '/opt', '/usr/local/bin'):
            raise ValueError('请在模拟器独立目录中使用便携配置，系统共享目录不可写入预设')
        if not self.executable(platform): raise ValueError('请先安装或关联模拟器')
        name = time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:6]
        folder = self.state / 'emulator_config_backups' / platform / name
        folder.mkdir(parents=True)
        entries = []
        for rel in CONFIGS[platform]:
            path = root / rel
            if not path.resolve().is_relative_to(root): raise ValueError('配置路径超出模拟器目录')
            exists = path.is_file()
            entries.append({'path': rel, 'existed': exists})
            if exists:
                dest = folder / rel; dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, dest)
        atomic_json(folder / 'manifest.json', {'root': str(root), 'entries': entries})
        return name

    def configure(self, platform):
        from emulator_adapters import bootstrap_emulator
        backup = self.backup(platform)
        try:
            result = bootstrap_emulator(platform, str(self.runtime_root(platform)), {'executable': self.executable(platform)})
        except Exception as exc:
            result = {'ok': False, 'messages': [f'配置失败：{exc}；可恢复备份 {backup}']}
        result['backup'] = backup
        # Some adapters catch write failures themselves.
        result['ok'] = bool(result.get('ok')) and not any('失败' in m for m in result.get('messages', []))
        return result

    def restore(self, platform, backup):
        self.info(platform)
        if not backup or Path(backup).name != backup: raise ValueError('无效的备份编号')
        folder = self.state / 'emulator_config_backups' / platform / backup
        manifest = json.loads((folder / 'manifest.json').read_text())
        root = self.runtime_root(platform).resolve()
        if str(root) != manifest['root']: raise ValueError('模拟器位置已经改变，无法恢复该配置')
        entries = manifest['entries']
        for entry in entries:
            if entry['path'] not in CONFIGS[platform]: raise ValueError('备份包含未知配置文件')
            if not (root / entry['path']).resolve().is_relative_to(root): raise ValueError('配置路径超出目录')
            if entry['existed'] and not (folder / entry['path']).is_file(): raise ValueError('备份文件缺失')
        before_restore = self.backup(platform)
        for entry in entries:
            path = root / entry['path']
            if entry['existed']:
                path.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(folder / entry['path'], path)
            elif path.is_file(): path.unlink()
        return {'ok': True, 'backup': before_restore, 'messages': ['配置已恢复，恢复前的配置也已备份']}

    def import_firmware(self, platform, path):
        self.info(platform)
        if not self.executable(platform): raise ValueError('请先安装或关联模拟器')
        source = Path(path).expanduser().resolve(strict=True)
        if not source.is_file(): raise ValueError('请选择 BIOS 或密钥文件')
        name = source.name.lower()
        size = source.stat().st_size
        if platform in ('ps1', 'ps2'):
            if source.suffix.lower() not in ('.bin', '.rom', '.bios') or not 128 * 1024 <= size <= 16 * 1024 * 1024:
                raise ValueError('请选择有效大小的 BIOS 文件（.bin/.rom/.bios）')
            relative = Path('bios') / source.name
        elif platform == 'switch':
            if name not in ('prod.keys', 'title.keys') or not 0 < size <= 4 * 1024 * 1024:
                raise ValueError('请选择 prod.keys 或 title.keys')
            relative = Path('user/keys') / name
        elif platform == 'nds':
            if name not in ('bios7.bin', 'bios9.bin', 'firmware.bin') or not 0 < size <= 16 * 1024 * 1024:
                raise ValueError('请选择 bios7.bin、bios9.bin 或 firmware.bin')
            relative = Path(name)
        else:
            raise ValueError('该平台请在模拟器内安装固件或选择 BIOS')
        root = self.runtime_root(platform).resolve()
        target = root / relative
        if not target.resolve().is_relative_to(root): raise ValueError('目标路径超出模拟器目录')
        if target.resolve() == source: return {'ok': True, 'message': '文件已在正确位置'}
        if target.exists():
            backup = self.state / 'firmware_backups' / platform / (time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:6])
            backup.mkdir(parents=True)
            shutil.copy2(target, backup / target.name)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + '.' + uuid.uuid4().hex[:6] + '.tmp')
        try:
            shutil.copy2(source, temporary)
            os.replace(temporary, target)
        finally:
            if temporary.exists(): temporary.unlink()
        return {'ok': True, 'message': '已复制到 ' + str(target) + '；请在模拟器内验证并选择，原文件保留'}

    def deploy(self, platform, source):
        """Move a verified extracted bundle into an unused platform directory."""
        self.info(platform)
        if platform in self.registrations() or self.executable(platform):
            raise ValueError('该平台已有模拟器，请先移除或解除关联后重装')
        source = Path(source).resolve(strict=True)
        if not detect_emulator_executable_recursive(str(source)):
            raise ValueError('安装包中没有可用的模拟器程序，请选择本地 AppImage 关联')
        target = self.base / 'Emulators' / platform
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists():
            if any(target.iterdir()): raise ValueError('安装目录含有现有文件，请先在管理页移除并备份')
            target.rmdir()
        if target.is_symlink(): raise ValueError('安装目标不能是符号链接')
        shutil.move(str(source), str(target))
        executable = self.executable(platform)
        if not executable: raise ValueError('部署后未找到模拟器程序')
        path = Path(executable)
        path.chmod(path.stat().st_mode | 0o111)
        from emulator_deploy import mark_deployed
        mark_deployed(platform, str(self.base))
        return self.status(platform)

    def remove(self, platform):
        self.info(platform)
        data = self.registrations()
        if platform in data:
            del data[platform]; atomic_json(self.registry, data)
            return {'ok': True, 'message': '已解除关联，本地模拟器与存档保留', 'backup': ''}
        path = self.base / 'Emulators' / platform
        if path.is_symlink() or path.resolve() != self.base / 'Emulators' / platform:
            raise ValueError('模拟器目录包含符号链接，不能自动移除')
        if not path.exists(): return {'ok': True, 'message': '模拟器尚未安装', 'backup': ''}
        backup = self.state / 'removed_emulators' / (platform + '-' + time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:6])
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(backup))
        from emulator_deploy import mark_user_removed
        mark_user_removed(platform)
        self.clear_launch_verification(platform)
        return {'ok': True, 'message': '模拟器已移出安装目录，配置与存档保留在备份中', 'backup': str(backup)}

    def preview_impact(self, platform, *, new_executable=''):
        """更换/修复模拟器前预览受影响游戏、路径、参数及是否可安全批量修复 (E2 / T11)。"""
        self.info(platform)
        from installed_games import load_installed_games
        target_exe = str(new_executable or self.executable(platform) or '').strip()
        affected = []
        for g in load_installed_games():
            gid = str(g.get('game_id') or '')
            if not gid or gid.endswith('_emulator'):
                continue
            plat = str(g.get('platform') or '').strip().lower()
            if plat != platform:
                continue
            overrides = set(g.get('manual_overrides') or [])
            rom_path = str(g.get('rom_path') or '').strip()
            can_auto = ('launch_options' not in overrides and 'steam_exe' not in overrides and bool(rom_path))
            reason = '' if can_auto else ('存在手工启动项覆盖，需玩家确认' if ('launch_options' in overrides or 'steam_exe' in overrides) else '缺少 ROM 路径记录，请单独重定位')
            affected.append({
                'game_id': gid,
                'title': str(g.get('title') or gid),
                'steam_appid': int(g.get('steam_appid', 0) or 0),
                'steam_exe': str(g.get('steam_exe') or ''),
                'rom_path': rom_path,
                'launch_options': str(g.get('launch_options') or ''),
                'can_auto_repair': can_auto,
                'reason': reason,
            })
        return {
            'platform': platform,
            'current_executable': target_exe,
            'affected_games': affected,
        }

    def repair_affected_shortcuts(self, platform, *, game_ids=None, confirm=False):
        """更换模拟器后对用户确认且归属明确的关联 ROM 批量更新入口并保留布局/封面 (E2 / T11)。"""
        if not confirm:
            raise ValueError('批量更新模拟器入口必须经过用户确认 (confirm=True)')
        self.info(platform)
        new_exe = self.executable(platform)
        if not new_exe:
            raise ValueError('请先安装或关联该平台模拟器')
        from installed_games import load_installed_games, save_installed_games, _normalize_runtime_appid
        from install_pipeline import emulator_launch_options
        from steam_shortcuts import find_active_steam_user_dir, write_shortcuts
        from vdf import binary_load

        target_ids = {str(x) for x in game_ids} if game_ids is not None else None
        games = load_installed_games()
        updated_games = []
        skipped = []
        sc_updates = {}
        new_start_dir = str(Path(new_exe).parent)

        for idx, g in enumerate(games):
            gid = str(g.get('game_id') or '')
            if not gid or gid.endswith('_emulator') or str(g.get('platform') or '').lower() != platform:
                continue
            if target_ids is not None and gid not in target_ids:
                continue
            overrides = set(g.get('manual_overrides') or [])
            rom_path = str(g.get('rom_path') or '').strip()
            if 'steam_exe' in overrides or 'launch_options' in overrides or not rom_path:
                skipped.append({'game_id': gid, 'reason': 'manual_override_or_missing_rom'})
                continue
            new_opts = emulator_launch_options(platform, new_exe, rom_path)
            rec = dict(g)
            rec['steam_exe'] = new_exe
            rec['start_dir'] = new_start_dir
            rec['launch_options'] = new_opts
            games[idx] = rec
            updated_games.append(gid)
            appid = _normalize_runtime_appid(rec.get('steam_appid', 0))
            if appid:
                sc_updates[appid] = (new_exe, new_start_dir, new_opts)

        if updated_games:
            save_installed_games(games)
            user_info = find_active_steam_user_dir(strict=True)
            user_dir = str(user_info.get('user_dir') or '')
            sc_path = os.path.join(user_dir, 'config', 'shortcuts.vdf') if user_dir else ''
            if sc_updates and sc_path and os.path.isfile(sc_path):
                with open(sc_path, 'rb') as fh:
                    vdf_data = binary_load(fh, raise_on_remaining=True)
                sc_changed = False
                for _k, sc in (vdf_data.get('shortcuts') or {}).items():
                    if not isinstance(sc, dict):
                        continue
                    aid = _normalize_runtime_appid(sc.get('appid', 0))
                    if aid in sc_updates:
                        exe_u, sdir_u, opts_u = sc_updates[aid]
                        sc['Exe'] = f'"{exe_u}"'
                        sc['StartDir'] = f'"{sdir_u}"'
                        sc['LaunchOptions'] = opts_u
                        sc_changed = True
                if sc_changed:
                    write_shortcuts(sc_path, vdf_data)

        return {
            'updated_count': len(updated_games),
            'updated_games': updated_games,
            'skipped': skipped,
        }

    def list_backups(self):
        """列出模拟器配置备份、固件备份与已移除模拟器备份（含路径、大小与保留策略 E2/T12）。"""
        entries = []

        def _dir_size(path_obj: Path) -> int:
            total = 0
            for r, _, files in os.walk(path_obj):
                for fn in files:
                    fp = Path(r) / fn
                    try:
                        if not fp.is_symlink() and fp.is_file():
                            total += fp.stat().st_size
                    except OSError:
                        pass
            return total

        cfg_root = self.state / 'emulator_config_backups'
        if cfg_root.is_dir():
            for plat_dir in sorted(cfg_root.iterdir()):
                if not plat_dir.is_dir():
                    continue
                for bdir in sorted(plat_dir.iterdir(), reverse=True):
                    if bdir.is_dir() and (bdir / 'manifest.json').is_file():
                        entries.append({
                            'backup_id': bdir.name,
                            'kind': 'config',
                            'platform': plat_dir.name,
                            'path': str(bdir),
                            'size_bytes': _dir_size(bdir),
                            'created_at': bdir.name[:15],
                            'retention_policy': '按版本时间保留，可在还原后按需手动清理',
                            'restorable': True,
                        })

        fw_root = self.state / 'firmware_backups'
        if fw_root.is_dir():
            for plat_dir in sorted(fw_root.iterdir()):
                if not plat_dir.is_dir():
                    continue
                for bdir in sorted(plat_dir.iterdir(), reverse=True):
                    if bdir.is_dir():
                        entries.append({
                            'backup_id': bdir.name,
                            'kind': 'firmware',
                            'platform': plat_dir.name,
                            'path': str(bdir),
                            'size_bytes': _dir_size(bdir),
                            'created_at': bdir.name[:15],
                            'retention_policy': '覆盖导入 BIOS/密钥前自动留存',
                            'restorable': False,
                        })

        rem_root = self.state / 'removed_emulators'
        if rem_root.is_dir():
            for bdir in sorted(rem_root.iterdir(), reverse=True):
                if bdir.is_dir():
                    plat = bdir.name.split('-', 1)[0]
                    entries.append({
                        'backup_id': bdir.name,
                        'kind': 'removed_emulator',
                        'platform': plat,
                        'path': str(bdir),
                        'size_bytes': _dir_size(bdir),
                        'created_at': bdir.name[len(plat) + 1:len(plat) + 16] if '-' in bdir.name else '',
                        'retention_policy': '移除模拟器时保留配置与存档，确认无需回退后可清理',
                        'restorable': False,
                    })
        return entries

    def delete_backup(self, kind: str, backup_id: str, *, platform: str = ''):
        if not backup_id or Path(backup_id).name != backup_id:
            raise ValueError('无效的备份编号')
        if kind == 'config':
            self.info(platform)
            base = (self.state / 'emulator_config_backups' / platform).resolve()
        elif kind == 'firmware':
            self.info(platform)
            base = (self.state / 'firmware_backups' / platform).resolve()
        elif kind == 'removed_emulator':
            base = (self.state / 'removed_emulators').resolve()
        else:
            raise ValueError('不支持的备份类型')
        target = (base / backup_id).resolve()
        if not target.is_relative_to(base) or target == base or target.is_symlink() or not target.is_dir():
            raise ValueError('备份目录不存在')
        freed = 0
        for r, _, files in os.walk(target):
            for fn in files:
                try:
                    freed += (Path(r) / fn).stat().st_size
                except OSError:
                    pass
        shutil.rmtree(target)
        return {'deleted': True, 'freed_bytes': freed}
