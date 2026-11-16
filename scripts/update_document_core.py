#!/usr/bin/env python3
"""Copy the document core from one committed Desktop revision, or check the pinned copy.

The core (`native/document-core` in the Desktop repository) is built here as the same program
`lumen-document`. Its sources land unchanged in `rust/shared/document-core`, the notices of its locked
dependencies in `licenses/document-core`. The Desktop repository freezes those dependencies in `vendor/`;
this build takes the same versions through the copied `Cargo.lock`."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tomllib
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
COPY, NOTICES = ROOT / 'rust/shared/document-core', ROOT / 'licenses/document-core'
PART = 'native/document-core/'


def digest(data):
    return hashlib.sha256(data).hexdigest()


# Packages published without their notice texts: the texts at the root of their repository.
UPSTREAM = {'zune-core': ('etemesi254/zune-image', ('LICENSE.md', 'LICENSE-ZLIB')),
            'zune-jpeg': ('etemesi254/zune-image', ('LICENSE.md', 'LICENSE-ZLIB'))}


def upstream(folder):
    """The notice texts of such a package, at the revision its frozen source names."""
    repository, names = UPSTREAM.get(folder.name, ('', ()))
    revision = json.loads((folder / '.cargo_vcs_info.json').read_text())['git']['sha1'] if names else ''
    return [f'https://raw.githubusercontent.com/{repository}/{revision}/{name}' for name in names]


def notices(vendor, lock):
    """Every locked package with the original notice texts its frozen source carries."""
    kept = {}
    if (NOTICES / 'manifest.json').exists():
        kept = {notice['upstream_url']: (NOTICES / notice['file']).read_bytes()
                for package in json.loads((NOTICES / 'manifest.json').read_text())['packages']
                for notice in package['notices'] if 'upstream_url' in notice}
    found = {}
    for folder in vendor.iterdir():
        package = tomllib.loads((folder / 'Cargo.toml').read_text())['package']
        found[package['name'], package['version']] = folder, package
    packages, texts = [], {}
    for row in sorted(tomllib.loads(lock.decode())['package'], key=lambda r: (r['name'], r['version'])):
        if 'source' not in row:
            continue
        folder, package = found[row['name'], row['version']]
        rows = []
        for path in sorted(folder.iterdir()):
            if path.is_file() and path.name.upper().startswith(('LICENSE', 'LICENCE', 'COPYING', 'NOTICE', 'UNLICENSE', 'COPYRIGHT')):
                data = path.read_bytes()
                texts[digest(data) + '.txt'] = data
                rows.append({'upstream_path': path.name, 'file': digest(data) + '.txt', 'sha256': digest(data)})
        for url in upstream(folder) if not rows else ():
            data = kept.get(url) or urllib.request.urlopen(url, timeout=30).read()
            texts[digest(data) + '.txt'] = data
            rows.append({'upstream_url': url, 'file': digest(data) + '.txt', 'sha256': digest(data)})
        assert rows, f'No notice text for {folder.name}'
        packages.append({'name': row['name'], 'version': row['version'], 'license': package.get('license', ''),
                         'repository': package.get('repository', ''), 'notices': rows})
    return packages, texts


def main(arguments=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('desktop', nargs='?', type=Path, help='Reviewed Desktop Git checkout; omit to verify the current pin')
    args = parser.parse_args(arguments)
    if args.desktop:
        source = args.desktop.resolve(strict=True)

        def git(*command):
            return subprocess.check_output(['git', '-C', str(source), *command])

        revision = git('rev-parse', 'HEAD').decode().strip()
        if git('status', '--porcelain', '--', PART):
            raise ValueError('Commit document core changes before updating the copy')
        names = [name[len(PART):] for name in git('ls-files', '-z', '--', PART).decode().split('\0')
                 if name and not name.startswith(PART + 'vendor/')]
        names = [name for name in names if name in ('Cargo.toml', 'Cargo.lock', 'README.md') or name.startswith('src/')]
        blobs = {name: git('show', f'{revision}:{PART}{name}') for name in names}
        packages, texts = notices(source / PART / 'vendor', blobs['Cargo.lock'])
        for folder in (COPY, NOTICES):
            shutil.rmtree(folder, ignore_errors=True)
        for name, data in blobs.items():
            (COPY / name).parent.mkdir(parents=True, exist_ok=True)
            (COPY / name).write_bytes(data)
        (COPY / 'SOURCE.json').write_text(json.dumps({'version': 1, 'source': {
            'repository': 'lumen-desktop', 'path': PART.rstrip('/'), 'revision': revision},
            'files': {name: digest(data) for name, data in sorted(blobs.items())}}, indent=2) + '\n')
        NOTICES.mkdir(parents=True)
        for name, data in texts.items():
            (NOTICES / name).write_bytes(data)
        (NOTICES / 'manifest.json').write_text(json.dumps({
            'cargo_lock_sha256': digest(blobs['Cargo.lock']),
            'scope': 'Every package locked for the document core (lumen-document); original notice texts.',
            'packages': packages}, indent=2) + '\n')
    pin = json.loads((COPY / 'SOURCE.json').read_text())
    present = {str(path.relative_to(COPY)) for path in COPY.rglob('*') if path.is_file() and 'target' not in path.parts}
    assert present == set(pin['files']) | {'SOURCE.json'}, 'Document core copy has other files than its pin'
    for name, expected in pin['files'].items():
        assert digest((COPY / name).read_bytes()) == expected, 'Document core copy differs from its pin: ' + name
    # With a Desktop checkout at hand, the pin is also compared with that repository's revision.
    if desktop := os.environ.get('LUMEN_DESKTOP_CHECKOUT'):
        for name, expected in pin['files'].items():
            blob = subprocess.check_output(['git', '-C', desktop, 'show', f"{pin['source']['revision']}:{PART}{name}"])
            assert digest(blob) == expected, 'Pinned Desktop revision has another ' + name
    manifest = json.loads((NOTICES / 'manifest.json').read_text())
    assert manifest['cargo_lock_sha256'] == pin['files']['Cargo.lock'], 'Notices belong to another Cargo.lock'
    listed = {notice['file'] for package in manifest['packages'] for notice in package['notices']}
    assert {path.name for path in NOTICES.iterdir()} == listed | {'manifest.json'}, 'Notice folder differs from its manifest'
    for name in listed:
        assert digest((NOTICES / name).read_bytes()) + '.txt' == name, 'Notice text changed: ' + name
    locked = {(row['name'], row['version']) for row in tomllib.loads((COPY / 'Cargo.lock').read_text())['package'] if 'source' in row}
    assert locked == {(package['name'], package['version']) for package in manifest['packages']}, 'Notices do not cover the lock'
    print(f"document core {pin['source']['revision'][:8]}: {len(pin['files'])} files, {len(locked)} dependencies with notices")
    return pin


if __name__ == '__main__':
    main()
