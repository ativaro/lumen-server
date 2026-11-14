"""Typed PDF jobs use real isolated PostgreSQL, file reservations and queue execution."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
from uuid import uuid4

import pytest
from fastapi import HTTPException
from psycopg.errors import InsufficientPrivilege

import object_store as storage
import native_worker as task_execution
from database import connection
from service_keys import cipher
from test_compose_pdf_core import document
from test_desktop_app_tasks import environment as environment


@pytest.fixture
def ready(environment, monkeypatch, tmp_path):
    owner, user, device, native, client, actor = environment
    volume = tmp_path / 'volume'
    volume.mkdir(mode=0o700)
    (volume / '.lumen-storage').write_text('pdf-fixture')
    scratch = tmp_path / 'scratch'
    scratch.mkdir(mode=0o700)
    local = Path('/tmp') / ('lumen-pdf-local-' + uuid4().hex)
    monkeypatch.setenv('LUMEN_DATA', str(local))
    monkeypatch.setenv('LUMEN_STORAGE_ROOTS', json.dumps(dict(pdf=dict(path=str(volume), marker='pdf-fixture'))))
    monkeypatch.setenv('LUMEN_COMPOSE_SCRATCH', str(scratch))
    target_id = uuid4().hex
    with connection() as db:
        db.execute("INSERT INTO storage_targets(id,name,kind,config_cipher,checked_at,reserve_bytes,reserve_percent) VALUES(%s,'PDF fixture','filesystem',%s,now(),0,0)",
                   (target_id, cipher().encrypt(json.dumps(dict(root='pdf')).encode()).decode()))
        db.execute("INSERT INTO storage_classes(name,target_id) VALUES('app_data',%s) ON CONFLICT(name) DO UPDATE SET target_id=excluded.target_id", (target_id,))
    assert storage.dedicated(storage.target(target_id))['id'] == target_id
    source = tmp_path / 'original.pdf'
    document(source)
    raw = source.read_bytes()
    monkeypatch.setattr(sys, 'executable', sys.executable if os.getenv('LUMEN_TEST_INSTALLED_PHOTOS') == '1' else '/usr/bin/python3')
    # The native worker starts the isolated PDF reader with the same interpreter.
    monkeypatch.setenv('LUMEN_READER_PYTHON', sys.executable)
    yield dict(user=user, device=device, client=client, actor=actor, raw=raw, original=source, target=target_id,
               scratch=scratch, native=native, owner=owner)
    assert source.read_bytes() == raw
    assert list(scratch.iterdir()) == []
    if local.exists():
        shutil.rmtree(local)


def create(ready, key=None):
    """One PDF translation job through the native upload route, as the Compose app sends it."""
    response = ready['client'].post('/api/translate/pdf?mode=correct', content=ready['raw'],
                                    headers={'Content-Type': 'application/pdf', 'X-Lumen-Operation': key or str(uuid4())})
    assert response.status_code == 200, response.text
    return response.json()
























