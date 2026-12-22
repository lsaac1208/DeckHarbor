"""Build a Decky runtime ZIP without dependencies, caches or development artifacts."""
from pathlib import Path
import hashlib
import json
import stat
import sys
import tempfile
import zipfile

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root / 'py_modules'))
from build_info import MANIFEST_FILENAME, generate_manifest, inspect_archive_consistency

plugin_name = json.loads((root / 'plugin.json').read_text())['name']
version = json.loads((root / 'package.json').read_text())['version']
required = ('dist/index.js', 'defaults/bin/aria2c', 'defaults/bin/7zz')
missing = [name for name in required if not (root / name).is_file()]
if missing:
    raise SystemExit('Missing runtime files: ' + ', '.join(missing) + '. See docs/DEVELOPMENT.md')

fe_meta = root / 'dist' / 'frontend_build.json'
frontend_build_id = ''
if fe_meta.is_file():
    try:
        frontend_build_id = str(json.loads(fe_meta.read_text(encoding='utf-8')).get('frontend_build_id', '') or '')
    except (OSError, ValueError):
        frontend_build_id = ''

manifest = generate_manifest(root, frontend_build_id=frontend_build_id, version=version)
# A staged build can contain an adapter different from the source checkout.
# Fingerprint the actual inputs even when there is no clean Git revision.
manifest["runtime_sha256"] = hashlib.sha256(json.dumps(manifest["files"], sort_keys=True).encode()).hexdigest()
manifest_bytes = (json.dumps(manifest, indent=2, ensure_ascii=False) + '\n').encode('utf-8')

output = Path(sys.argv[1]) if len(sys.argv) > 1 else root.parent / f"{plugin_name}.v.{version}.zip"
if not (root / 'dist' / 'index.js').is_file():
    raise RuntimeError('dist/index.js missing; run npm run build before packaging')
entries = [root / name for name in ('main.py', 'plugin.json', 'package.json', 'README.md', 'docs/catalog-sources.md')]
entries.extend(sorted(root.glob('CHANGELOG-*.md')))
entries.extend(root / name for name in ('LICENSE.md', 'THIRD_PARTY_NOTICES.md', 'docs/INSTALL.md', 'docs/DEVELOPMENT.md'))
for optional_doc in ('CHANGELOG.md', 'docs/VALIDATION.md', 'docs/VALIDATION-104.md', 'docs/UAT-1.0.0.md'):
    candidate = root / optional_doc
    if candidate.is_file():
        entries.append(candidate)
manifest_json = root / 'defaults' / 'ludusavi_manifest.json'
skip_ludusavi_yaml = False
if manifest_json.is_file():
    try:
        parsed_manifest = json.loads(manifest_json.read_text(encoding='utf-8'))
        skip_ludusavi_yaml = isinstance(parsed_manifest, dict) and len(parsed_manifest) > 0
    except (OSError, ValueError):
        skip_ludusavi_yaml = False
icon_dir = root / 'dist' / 'emulator_icons'
skip_emulator_assets = icon_dir.is_dir() and any(path.is_file() for path in icon_dir.rglob('*'))
for directory in ('dist', 'defaults', 'py_modules'):
    for path in (root / directory).rglob('*'):
        if not path.is_file() or '__pycache__' in path.parts or path.suffix in ('.pyc', '.pyo', '.map'):
            continue
        relative = path.relative_to(root).as_posix()
        if skip_ludusavi_yaml and relative == 'defaults/ludusavi_manifest.yaml':
            continue
        if skip_emulator_assets and relative.startswith('defaults/emulator_assets/'):
            continue
        entries.append(path)

FORBIDDEN_ARC_PARTS = ('__pycache__', '.pyc', '.pyo', '.map', 'tests/', 'credentials', 'settings.json', 'state.json')
unique_entries = []
seen_arc = set()
for p in sorted(entries):
    relative = p.relative_to(root).as_posix()
    if any(tok in relative for tok in FORBIDDEN_ARC_PARTS):
        raise RuntimeError(f'Refusing to package non-release file: {relative}')
    if relative not in seen_arc:
        seen_arc.add(relative)
        unique_entries.append(p)
entries = unique_entries

with zipfile.ZipFile(output, 'w', compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
    for p in entries:
        relative = p.relative_to(root)
        info = zipfile.ZipInfo.from_file(p, arcname=str(Path(plugin_name) / relative))
        executable = str(relative) in ('defaults/bin/aria2c', 'defaults/bin/7zz')
        info.external_attr = (stat.S_IFREG | (0o755 if executable else 0o644)) << 16
        info.compress_type = zipfile.ZIP_DEFLATED
        archive.writestr(info, p.read_bytes())
    manifest_info = zipfile.ZipInfo(str(Path(plugin_name) / MANIFEST_FILENAME))
    manifest_info.external_attr = (stat.S_IFREG | 0o644) << 16
    manifest_info.compress_type = zipfile.ZIP_DEFLATED
    archive.writestr(manifest_info, manifest_bytes)

with zipfile.ZipFile(output) as archive:
    bad = archive.testzip()
    if bad:
        raise RuntimeError(f'Archive checksum failed: {bad}')
    for p in entries:
        name = str(Path(plugin_name) / p.relative_to(root))
        assert archive.read(name) == p.read_bytes(), name
    assert archive.read(str(Path(plugin_name) / MANIFEST_FILENAME)) == manifest_bytes
    with tempfile.TemporaryDirectory() as tmp_stage:
        archive.extractall(tmp_stage)
        stage_check = inspect_archive_consistency(Path(tmp_stage) / plugin_name)
        if stage_check.get('mixed_build'):
            raise RuntimeError(f'Packaged archive failed consistency check: {stage_check}')

checksum = hashlib.sha256(output.read_bytes()).hexdigest()
output.with_suffix(output.suffix + '.sha256').write_text(f'{checksum}  {output.name}\n')
output.with_suffix(output.suffix + '.manifest.json').write_text(manifest_bytes.decode('utf-8'))
print(f'{output}\n{len(entries) + 1} files, {output.stat().st_size:,} bytes\nSHA256 {checksum}\nmanifest backend={manifest["backend_build_id"]} frontend={manifest["frontend_build_id"]}')
