"""Explicit RAW qualification against the pinned CC0 camera corpus.

Run with pytest tests/photo_raw_qualification.py after fetching the manifest's
files to LUMEN_PHOTO_RAW_FIXTURES (or ../raw-fixtures). No private photos used.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

SOURCE = Path(__file__).resolve().parents[1]
MANIFEST = json.loads(Path(__file__).with_name('photo_raw_manifest.json').read_text())
FIXTURES = Path(os.environ.get('LUMEN_PHOTO_RAW_FIXTURES', SOURCE.parent / 'raw-fixtures'))


@pytest.mark.parametrize('entry', MANIFEST, ids=[entry['extension'] for entry in MANIFEST])
def test_actual_camera_raw_preserves_original_and_builds_preview(tmp_path, entry):
    from server.photo_formats import FORMATS
    original = FIXTURES / entry['filename']
    assert hashlib.sha256(original.read_bytes()).hexdigest() == entry['sha256']
    shutil.copyfile(original, tmp_path / 'original')
    python = os.environ['LUMEN_PHOTO_AI_PYTHON']
    child = subprocess.run([python, '-m', 'server.photo_decode', str(tmp_path), str(os.getpid()),
                            FORMATS[entry['extension']]], cwd=SOURCE,
                           env={'LANG':'C.UTF-8','OPENBLAS_NUM_THREADS':'1','OMP_NUM_THREADS':'2'},
                           capture_output=True, timeout=90)
    assert child.returncode == 0, child.stderr.decode()
    report = subprocess.run([str(SOURCE / 'media-tools/.test-lumen-media'), str(tmp_path / 'original'), str(tmp_path)],
                            capture_output=True, timeout=30)
    assert report.returncode == 0, report.stdout
    metadata = json.loads(report.stdout)
    assert metadata['format'] == 'raw' and min(metadata['width'],metadata['height']) > 0
    assert (tmp_path / 'preview.jpg').read_bytes().startswith(b'\xff\xd8')
    assert hashlib.sha256((tmp_path / 'original').read_bytes()).hexdigest() == entry['sha256']
