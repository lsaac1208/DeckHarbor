"""On-device smoke test. Use only bundled tools and a loopback server in a temporary home."""
import asyncio
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory
import threading
from types import SimpleNamespace
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'py_modules')]


async def exercise(root):
    os.environ.update(HOME=str(root), DECKY_USER_HOME=str(root))
    sys.modules['decky'] = SimpleNamespace(logger=logging.getLogger('fixture'))
    import main
    from vdf import binary_dumps
    from download_queue import build_file_items
    from installed_games import load_installed_games
    from cloud_save import LocalIndex

    steam = root / '.local/share/Steam'
    cfg = steam / 'userdata/10001/config'
    cfg.mkdir(parents=True)
    (steam / 'config').mkdir()
    (steam / 'config/config.vdf').write_text('"InstallConfigStore"\n{\n"Software"\n{\n"Valve"\n{\n"Steam"\n{\n"CompatToolMapping"\n{\n}\n}\n}\n}\n}\n')
    shortcuts = cfg / 'shortcuts.vdf'
    shortcuts.write_bytes(binary_dumps({'shortcuts': {}}))
    assert Path(main._resolve_steam_userdata_for_write()[0]) == cfg.parent
    dl = root / 'download'
    server_root = root / 'source'
    dl.mkdir()
    server_root.mkdir()
    exe = 'Demo/bin/DeckHarborFixture.exe'
    assets = 'Demo/Assets/level1.pak'
    files = {'Base.zip':(exe, b'MZ-fixture-only' * 8192), 'Content.zip':(assets, os.urandom(131072))}
    for name, (member, data) in files.items():
        with zipfile.ZipFile(server_root / name, 'w', compression=zipfile.ZIP_STORED) as z:
            z.writestr(member, data)
        shutil.copyfile(server_root / name, dl / name)
    bad = dl / 'Content.zip'
    buf = bytearray(bad.read_bytes())
    buf[len(buf)//2] ^= 127
    bad.write_bytes(buf)
    entries = [dict(name=name, file_id=name, size_bytes=(dl/name).stat().st_size) for name in files]
    tid = 'test-zip'
    items = build_file_items(entries, provider_id='direct', share_id='fixture', share_url='http://127.0.0.1/', download_dir=str(dl), owner_task_id=tid)
    for item in items:
        item.update(status='complete', completed_bytes=item['size_bytes'], disk_path=str(dl/item['name']))
    task = dict(task_id=tid, game_id='fixture', game_title='DeckHarbor Test', game_type='pc', platform='pc',
                download_dir=str(dl), file_names=list(files), file_items=items, file_path=str(dl/'Base.zip'),
                install_root_override=str(root / 'games'), status='complete', extract_status='failed',
                extract_task_id='old', openpath=exe)
    p = main.Plugin()
    p._catalog_items = [dict(game_id='fixture', title='DeckHarbor Test', openpath=exe, platform='pc')]
    p._load_settings_dict = lambda: {'lsfg_enabled': False}
    p._downloads = {tid:task}
    p._engine = SimpleNamespace(ready=False)
    p._persist_downloads = lambda: None
    p._start_background = lambda c: c.close()
    p._ensure_task_runtime()
    result = await p.download_verify_archives({'task_id':tid})
    report = result['data']
    assert report.get('failed_archive') == bad.name and not report['verified'], report
    assert report.get('first_failed_file') == assets, report
    replacement = await p.download_replace_package({'task_id':tid, 'file_name':report['failed_archive']})
    assert replacement['status'] == 'success' and not bad.exists() and 'extract_task_id' not in task, replacement
    assert (dl/'Base.zip').read_bytes() == (server_root/'Base.zip').read_bytes()
    with ThreadingHTTPServer(('127.0.0.1',0), partial(SimpleHTTPRequestHandler,directory=str(server_root))) as server:
        threading.Thread(target=server.serve_forever,daemon=True).start()
        try:
            await asyncio.to_thread(subprocess.run, [str(ROOT / 'defaults/bin/aria2c'), '--no-conf', '--no-proxy=127.0.0.1',
                '--console-log-level=warn', '--download-result=hide', '-d',str(dl),'-o',bad.name,
                f'http://127.0.0.1:{server.server_port}/{bad.name}'], check=True, timeout=15)
        finally:
            server.shutdown()
    assert bad.read_bytes() == (server_root/bad.name).read_bytes()
    items[1].update(status='complete', completed_bytes=bad.stat().st_size)
    task['status']='complete'
    assert (await p.download_verify_archives({'task_id':tid}))['data']['verified']
    await p._auto_extract_impl(tid,task)
    assert task['extract_status']=='complete', task.get('extract_error')
    out=Path(task['extract_output'])
    for member,data in files.values():
        assert (out/member).read_bytes() == data
    await p._auto_import_after_extract(tid,task)
    assert task['import_status']=='need_shortcut', task.get('import_error')
    assert Path(task['steam_exe']) == out/exe
    app=2901234567
    shortcuts.write_bytes(binary_dumps({'shortcuts': {'0': dict(appid=app-(1<<32), AppName=task['game_title'],
        Exe='"'+task['steam_exe']+'"', StartDir='"'+task['start_dir']+'"', LaunchOptions='')}}))
    LocalIndex().mark_confirm('fixture','conflict',reason='pending')
    res=await p.steam_finish_import({'task_id':tid,'appid':app})
    assert res['status']=='success', res
    applied=await p.import_applied({'task_id':tid,'compat_applied':True})
    assert applied['data']['verified_playable'] and task['import_status']=='complete', (applied, task.get('verification_issues'))
    assert len(load_installed_games())==1 and LocalIndex().get_confirm('fixture')
    print(json.dumps(dict(archive=report['failed_archive'],member=report['first_failed_file'],
        extracted_bytes=sum(len(x[1]) for x in files.values()),core=True,verified_config=True,
        isolated_records=1,conflict_preserved=True)))


if __name__ == '__main__':
    if not __debug__:
        raise RuntimeError('Run without Python optimization')
    with TemporaryDirectory(prefix='deckharbor-test-') as tmp:
        asyncio.run(exercise(Path(tmp).resolve()))
