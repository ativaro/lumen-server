#!/usr/bin/env python3
"""Copy a crate shared with the desktop from one committed Desktop revision, or check the pinned copies.

The crates live under `native/` in the Desktop repository and land unchanged in `rust/shared/<crate>`.
- `document-core` is built here as the same program `lumen-document`, with its own copied `Cargo.lock`;
  the notices of its locked dependencies land in `licenses/document-core` (the Desktop repository freezes
  those dependencies in `vendor/`).
- `sentence-encoder`, `engine`, `persona`, `memory` and `computer-files` are libraries of `lumen-backend`: only their sources are
  copied, their dependencies are bound by `rust/Cargo.lock` and listed in `licenses/rust`.
- `memory` also brings its retrieval set and measurement (`tests/retrieval/`), which the server's measurement with
  the model includes (`rust/src/worker/encoder.rs`).

usage: update_shared_crates.py [<desktop checkout> <crate>]; without arguments every pinned copy is checked."""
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
SHARED, NOTICES = ROOT / 'rust/shared', ROOT / 'licenses/document-core'
# Crates that are programs of their own keep their lock and get a notice folder.
PROGRAMS = {'document-core'}
LIBRARIES = {'sentence-encoder', 'engine', 'persona', 'memory', 'computer-files'}
# Test code and data the server's own tests include from the pinned copy.
SHARED_TESTS = {'memory': ('tests/retrieval/',)}


def digest(data):
    return hashlib.sha256(data).hexdigest()


# Packages published without their notice texts: the texts at the root of their repository.
UPSTREAM = {'zune-core': ('etemesi254/zune-image', ('LICENSE.md', 'LICENSE-ZLIB')),
            'zune-jpeg': ('etemesi254/zune-image', ('LICENSE.md', 'LICENSE-ZLIB')),
            'jni': ('jni-rs/jni-rs', ('LICENSE-MIT', 'LICENSE-APACHE')),
            'jni-macros': ('jni-rs/jni-rs', ('LICENSE-MIT', 'LICENSE-APACHE')),
            'jni-sys-macros': ('jni-rs/jni-sys', ('LICENSE-MIT', 'LICENSE-APACHE')),
            'rustls-platform-verifier-android': ('rustls/rustls-platform-verifier', ('LICENSE-MIT', 'LICENSE-APACHE'))}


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
        names = ('LICENSE', 'LICENCE', 'COPYING', 'NOTICE', 'UNLICENSE', 'COPYRIGHT')
        # A few packages state their terms only in AUTHORS (r-efi).
        if not any(path.name.upper().startswith(names) for path in folder.iterdir()):
            names = ('AUTHORS',)
        for path in sorted(folder.iterdir()):
            if path.is_file() and path.name.upper().startswith(names):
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
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('desktop', nargs='?', type=Path, help='Reviewed Desktop Git checkout; omit to verify the current pins')
    parser.add_argument('crate', nargs='?', choices=sorted(PROGRAMS | LIBRARIES))
    args = parser.parse_args(arguments)
    if args.desktop:
        if not args.crate:
            parser.error('name the crate to copy')
        source, part, copy = args.desktop.resolve(strict=True), f'native/{args.crate}/', SHARED / args.crate

        def git(*command):
            return subprocess.check_output(['git', '-C', str(source), *command])

        revision = git('rev-parse', 'HEAD').decode().strip()
        if git('status', '--porcelain', '--', part):
            raise ValueError('Commit the crate\'s changes before updating the copy')
        kept = ('Cargo.toml', 'README.md') + (('Cargo.lock',) if args.crate in PROGRAMS else ())
        names = [name[len(part):] for name in git('ls-files', '-z', '--', part).decode().split('\0') if name]
        names = [name for name in names if name in kept or name.startswith(('src/', *SHARED_TESTS.get(args.crate, ())))]
        blobs = {name: git('show', f'{revision}:{part}{name}') for name in names}
        if args.crate in PROGRAMS:
            packages, texts = notices(source / part / 'vendor', blobs['Cargo.lock'])
            shutil.rmtree(NOTICES, ignore_errors=True)
            NOTICES.mkdir(parents=True)
            for name, data in texts.items():
                (NOTICES / name).write_bytes(data)
            (NOTICES / 'manifest.json').write_text(json.dumps({
                'cargo_lock_sha256': digest(blobs['Cargo.lock']),
                'scope': 'Every package locked for the document core (lumen-document); original notice texts.',
                'packages': packages}, indent=2) + '\n')
        shutil.rmtree(copy, ignore_errors=True)
        for name, data in blobs.items():
            (copy / name).parent.mkdir(parents=True, exist_ok=True)
            (copy / name).write_bytes(data)
        (copy / 'SOURCE.json').write_text(json.dumps({'version': 1, 'source': {
            'repository': 'lumen-desktop', 'path': part.rstrip('/'), 'revision': revision},
            'files': {name: digest(data) for name, data in sorted(blobs.items())}}, indent=2) + '\n')
    pins = {}
    assert {path.name for path in SHARED.iterdir()} <= PROGRAMS | LIBRARIES, 'Unknown folder under rust/shared'
    for copy in sorted(SHARED.iterdir()):
        pin = pins[copy.name] = json.loads((copy / 'SOURCE.json').read_text())
        present = {str(path.relative_to(copy)) for path in copy.rglob('*') if path.is_file() and 'target' not in path.parts}
        assert present == set(pin['files']) | {'SOURCE.json'}, f'{copy.name}: copy has other files than its pin'
        for name, expected in pin['files'].items():
            assert digest((copy / name).read_bytes()) == expected, f'{copy.name}: copy differs from its pin: {name}'
        # With a Desktop checkout at hand, the pin is also compared with that repository's revision.
        if desktop := os.environ.get('LUMEN_DESKTOP_CHECKOUT'):
            for name, expected in pin['files'].items():
                blob = subprocess.check_output(['git', '-C', desktop, 'show', f"{pin['source']['revision']}:{pin['source']['path']}/{name}"])
                assert digest(blob) == expected, f'{copy.name}: pinned Desktop revision has another {name}'
        if copy.name in PROGRAMS:
            manifest = json.loads((NOTICES / 'manifest.json').read_text())
            assert manifest['cargo_lock_sha256'] == pin['files']['Cargo.lock'], 'Notices belong to another Cargo.lock'
            listed = {notice['file'] for package in manifest['packages'] for notice in package['notices']}
            assert {path.name for path in NOTICES.iterdir()} == listed | {'manifest.json'}, 'Notice folder differs from its manifest'
            for name in listed:
                assert digest((NOTICES / name).read_bytes()) + '.txt' == name, 'Notice text changed: ' + name
            locked = {(row['name'], row['version']) for row in tomllib.loads((copy / 'Cargo.lock').read_text())['package'] if 'source' in row}
            assert locked == {(package['name'], package['version']) for package in manifest['packages']}, 'Notices do not cover the lock'
            print(f"{copy.name} {pin['source']['revision'][:8]}: {len(pin['files'])} files, {len(locked)} dependencies with notices")
        else:
            assert 'Cargo.lock' not in pin['files'], f'{copy.name}: a library is bound by rust/Cargo.lock'
            print(f"{copy.name} {pin['source']['revision'][:8]}: {len(pin['files'])} files")
    return pins


if __name__ == '__main__':
    main()
