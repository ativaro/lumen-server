"""The parent passes only the registry MIME, leaving file metadata in the fence."""
from contextlib import nullcontext
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from server import db, photo_analysis
from server.data_ownership import DataOwner


def test_parent_passes_mime_and_cleans_temporary_bytes(tmp_path, monkeypatch):
    data = b'Synthetic source bytes'
    row = {'id': uuid4(), 'mime': 'image/x-adobe-dng', 'size': len(data),
           'sha256': hashlib.sha256(data).hexdigest()}
    task={'id':uuid4(),'actor_id':uuid4(),'data_owner':DataOwner(uuid4()),'media_file':row['id']}
    monkeypatch.setattr(photo_analysis, 'original', lambda *_: row)
    monkeypatch.setattr(db, 'connection', lambda *_: nullcontext(SimpleNamespace(execute=lambda *_: SimpleNamespace(fetchone=lambda: None))))
    monkeypatch.setattr(photo_analysis, 'open_content', lambda identity: io.BytesIO(data))
    monkeypatch.setattr(photo_analysis, 'root', lambda: tmp_path/'jobs')
    commands, checks = [], []
    expected = {'faces': [], 'categories': []}
    class Child:
        returncode = 0
        def __init__(self, command, **kwargs):
            commands.append(command)
            directory = Path(command[3])
            assert (directory/'original').read_bytes()==data
            assert not (directory/'source-mime.json').exists()
            assert kwargs['env']['HF_HUB_OFFLINE']=='1'
            kwargs['stdout'].write(json.dumps(expected).encode())
        def poll(self):
            return 0
    monkeypatch.setattr(photo_analysis.subprocess, 'Popen', Child)
    result = photo_analysis.process(task, lambda: checks.append(True), lambda _: None)
    assert result==expected and commands[0][-1]==row['mime'] and len(checks)>=2
    assert not list((tmp_path/'jobs').iterdir())
