"""Build-only measured LGPL Qt closure for Lumen's offline PDF child, not a GUI stack."""
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import re
import subprocess
import sysconfig

VERSION = '6.12.0'
BINDINGS = ('QtCore', 'QtGui', 'QtWidgets')
LIBRARIES = {'libpyside6.abi3.so.6.12', 'libQt6Core.so.6', 'libQt6Gui.so.6',
             'libQt6Widgets.so.6', 'libQt6DBus.so.6', 'libicudata.so.73',
             'libicui18n.so.73', 'libicuuc.so.73'}
PLUGINS = ('Qt/plugins/platforms/libqoffscreen.so', 'Qt/plugins/imageformats/libqjpeg.so')


def main():
    if os.getuid() != 0 or os.getenv('LUMEN_BUILD_QT_COMPACT') != '1':
        raise RuntimeError('This operation is restricted to the explicit container build step.')
    for name in ('pyside6-essentials', 'shiboken6'):
        if version(name) != VERSION:
            raise RuntimeError('Unqualified Qt dependency version: ' + name)
    site = Path(sysconfig.get_path('purelib')).resolve()
    if site != Path('/usr/local/lib/python3.14/site-packages'):
        raise RuntimeError('Unqualified Qt installation directory.')
    root, shiboken = site / 'PySide6', site / 'shiboken6'
    seeds = [root / (name + '.abi3.so') for name in BINDINGS]
    seeds += [root / name for name in PLUGINS]
    keep, system = set(seeds), set()
    for seed in seeds:
        if not seed.is_file() or seed.is_symlink():
            raise RuntimeError('Required Qt runtime entry missing: ' + str(seed))
        result = subprocess.run(['ldd', str(seed)], capture_output=True, text=True, check=True)
        if 'not found' in result.stdout:
            raise RuntimeError('Unresolved Qt runtime dependencies: ' + result.stdout)
        for library in re.findall(r'(?:=>\s*)?(/[^\s(]+)', result.stdout):
            path = Path(library).resolve(strict=True)
            if path.is_relative_to(root):
                if path.name not in LIBRARIES:
                    raise RuntimeError('Unqualified Qt library in ELF closure: ' + path.name)
                keep.add(path)
            elif not path.is_relative_to(shiboken):
                system.add(str(path))
    if {p.name for p in keep if p.name in LIBRARIES} != LIBRARIES:
        raise RuntimeError('The measured Qt ELF closure changed; qualify it before updating the allowlist.')
    # Runtime helpers and upstream metadata remain unmodified; no QML/designer/tools/PDF plugin.
    keep.update(p for p in root.glob('*.py'))
    keep.update(root / (name + '.pyi') for name in BINDINGS)
    keep.update((root / 'py.typed', root / '__feature__.pyi', root / 'PySide6_Essentials.json'))
    keep.update(p for p in (root / 'support').rglob('*') if p.is_file())
    before = sum(p.stat().st_size for p in root.rglob('*') if p.is_file())
    for path in root.rglob('*'):
        if path.is_symlink():
            raise RuntimeError('Unexpected symlink in the pinned Qt wheel.')
    for path in root.rglob('*'):
        if path.is_file() and path not in keep:
            path.unlink()
    for path in sorted(root.rglob('*'), key=lambda p: len(p.parts), reverse=True):
        if path.is_dir() and not any(path.iterdir()):
            path.rmdir()
    files = [dict(path=str(p.relative_to(site)), sha256=hashlib.sha256(p.read_bytes()).hexdigest(),
                  size=p.stat().st_size) for p in sorted(keep) if p.is_file()]
    manifest = dict(version=VERSION, bindings=BINDINGS, plugins=PLUGINS, files=files,
                    system_libraries=sorted(system), original_pyside_bytes=before,
                    retained_pyside_bytes=sum(f['size'] for f in files))
    Path('/app/compose-qt-runtime.json').write_text(json.dumps(manifest, indent=2) + '\n')
    print(json.dumps({k: v for k, v in manifest.items() if k not in ('files', 'system_libraries')}))


if __name__ == '__main__':
    main()
