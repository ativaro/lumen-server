#!/usr/bin/env python3
"""Notices of the crates locked for `lumen-photo-ai` (rust/photo-ai/Cargo.lock) in licenses/photo-ai.

usage: photo_ai_notices.py [<vendor folder>]
With the output folder of `cargo vendor --locked --manifest-path rust/photo-ai/Cargo.toml <vendor folder>` the
notices are collected anew (same collection as for the document core); without it the folder is checked
against the lock."""
import json
from pathlib import Path
import shutil
import sys
import tomllib

import update_shared_crates as shared

ROOT = Path(__file__).resolve().parents[1]
LOCK, NOTICES = ROOT / 'rust/photo-ai/Cargo.lock', ROOT / 'licenses/photo-ai'


def main(vendor=None):
    lock = LOCK.read_bytes()
    if vendor:
        shared.NOTICES = NOTICES
        packages, texts = shared.notices(Path(vendor), lock)
        shutil.rmtree(NOTICES, ignore_errors=True)
        NOTICES.mkdir(parents=True)
        for name, data in texts.items():
            (NOTICES / name).write_bytes(data)
        (NOTICES / 'manifest.json').write_text(json.dumps({
            'cargo_lock_sha256': shared.digest(lock),
            'scope': 'Every package locked for the photo analysis (lumen-photo-ai); original notice texts. '
                     'dlib and ONNX Runtime: licenses/photos.',
            'packages': packages}, indent=2) + '\n')
    manifest = json.loads((NOTICES / 'manifest.json').read_text())
    assert manifest['cargo_lock_sha256'] == shared.digest(lock), 'Notices belong to another Cargo.lock'
    listed = {notice['file'] for package in manifest['packages'] for notice in package['notices']}
    assert {path.name for path in NOTICES.iterdir()} == listed | {'manifest.json'}, 'Notice folder differs from its manifest'
    for name in listed:
        assert shared.digest((NOTICES / name).read_bytes()) + '.txt' == name, 'Notice text changed: ' + name
    locked = {(row['name'], row['version']) for row in tomllib.loads(lock.decode())['package'] if 'source' in row}
    assert locked == {(package['name'], package['version']) for package in manifest['packages']}, 'Notices do not cover the lock'
    print(f'photo-ai: {len(locked)} dependencies with notices')


if __name__ == '__main__':
    main(*sys.argv[1:])
