#!/usr/bin/env python3
"""Notices of the crates locked for Lumen's own Rust programs with a Cargo.lock of their own, in licenses/<program>.

usage: program_notices.py [<program> <vendor folder>]
<program> is photo-ai (lumen-photo-ai), code-agent (lumen-code-agent) or outpost (lumen-outpost). With the output folder of
`cargo vendor --locked --manifest-path rust/<program>/Cargo.toml <vendor folder>` its notices are collected
anew (same collection as for the document core); without arguments every program's folder is checked
against its lock."""
import json
from pathlib import Path
import shutil
import sys
import tomllib

import update_shared_crates as shared

ROOT = Path(__file__).resolve().parents[1]
# Scope of each manifest, and notice files beside the crates' that a new collection keeps.
PROGRAMS = {
    'photo-ai': ('Every package locked for the photo models (lumen-photo-ai); original notice texts. '
                 'dlib and ONNX Runtime: licenses/photos.', set()),
    'code-agent': ('Every package locked for the program on SSH build machines (lumen-code-agent); original '
                   'notice texts. It links musl 1.2.5 of the Rust musl targets statically: musl-COPYRIGHT is '
                   'https://git.musl-libc.org/cgit/musl/plain/COPYRIGHT?h=v1.2.5.', {'musl-COPYRIGHT'}),
    'outpost': ('Every package locked for the program of an Außenposten (lumen-outpost); original notice texts. '
                'It links musl 1.2.5 of the Rust musl targets statically: musl-COPYRIGHT is '
                'https://git.musl-libc.org/cgit/musl/plain/COPYRIGHT?h=v1.2.5.', {'musl-COPYRIGHT'}),
}


def main(program=None, vendor=None):
    for name in [program] if program else PROGRAMS:
        scope, kept = PROGRAMS[name]
        lock, notices = (ROOT / 'rust' / name / 'Cargo.lock').read_bytes(), ROOT / 'licenses' / name
        if vendor:
            shared.NOTICES = notices
            packages, texts = shared.notices(Path(vendor), lock)
            texts |= {file: (notices / file).read_bytes() for file in kept}
            shutil.rmtree(notices, ignore_errors=True)
            notices.mkdir(parents=True)
            for file, data in texts.items():
                (notices / file).write_bytes(data)
            (notices / 'manifest.json').write_text(json.dumps({
                'cargo_lock_sha256': shared.digest(lock), 'scope': scope, 'packages': packages}, indent=2) + '\n')
        manifest = json.loads((notices / 'manifest.json').read_text())
        assert manifest['cargo_lock_sha256'] == shared.digest(lock), f'{name}: notices belong to another Cargo.lock'
        listed = {notice['file'] for package in manifest['packages'] for notice in package['notices']}
        assert {path.name for path in notices.iterdir()} == listed | kept | {'manifest.json'}, f'{name}: notice folder differs from its manifest'
        for file in listed:
            assert shared.digest((notices / file).read_bytes()) + '.txt' == file, f'{name}: notice text changed: {file}'
        locked = {(row['name'], row['version']) for row in tomllib.loads(lock.decode())['package'] if 'source' in row}
        assert locked == {(package['name'], package['version']) for package in manifest['packages']}, f'{name}: notices do not cover the lock'
        print(f'{name}: {len(locked)} dependencies with notices')


if __name__ == '__main__':
    main(*sys.argv[1:])
