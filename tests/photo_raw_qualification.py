"""Explicit RAW qualification against the pinned CC0 camera corpus.

Run with pytest tests/photo_raw_qualification.py after fetching the manifest's
files to LUMEN_PHOTO_RAW_FIXTURES (or ../raw-fixtures). No private photos used.
"""
from server.data_ownership import DataOwner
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


def test_all_format_families_through_folder_import(monkeypatch, tmp_path):
    from test_auth import account
    from test_photos import configure
    from server.db import connection
    from server.task_execution import execute
    from uuid import uuid4
    inputs = tmp_path/'inputs';inputs.mkdir()
    expected = {}
    for directory in (SOURCE.parent/'format-fixtures', FIXTURES):
        for entry in json.loads((directory/'manifest.json').read_text()):
            name = entry['filename'];data = (directory/name).read_bytes()
            (inputs/name).write_bytes(data)
            expected[name] = hashlib.sha256(data).hexdigest()
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path/'data'))
    monkeypatch.setenv('LUMEN_SOURCE_ROOTS', json.dumps({'format-qa':{'path':str(inputs)}}))
    client, user = account();folder = configure(client, DataOwner(user['id']))
    with connection() as db:
        db.execute('UPDATE users SET admin=true WHERE id=%s', (user['id'],))
    attached = client.post('/api/sources',json={'root_key':'format-qa'});attached.raise_for_status()
    scan = client.post('/api/photos/imports', json={'source_id':attached.json()['id'],'folder_id':folder})
    scan.raise_for_status();manifest = scan.json()
    assert len(manifest['items']) == 23 and all(i['state']=='pending' for i in manifest['items'])
    start = client.post('/api/photos/imports/'+manifest['id']+'/start',json={'request_id':str(uuid4())})
    start.raise_for_status();task = start.json();execute(task['id'])
    done = client.get('/api/tasks/'+task['id']).json();assert done['state']=='completed',done
    report = client.get('/api/photos/imports/'+manifest['id']).json()
    assert report['previews_pending']==0
    assert all(i['state'] in ('imported','duplicate') and i['sha256']==expected[i['path']] for i in report['items']),report['items']
    for item in report['items']:
        detail = client.get('/api/photos/'+item['file_id']).json();assert detail['ready']
        assert client.get('/api/photos/'+item['file_id']+'/preview').content.startswith(b'\xff\xd8')
    assert all(hashlib.sha256((inputs/n).read_bytes()).hexdigest()==h for n,h in expected.items())
