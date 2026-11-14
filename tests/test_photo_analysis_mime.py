"""The parent passes only the registry MIME, leaving file metadata in the fence."""
from contextlib import nullcontext
import hashlib
import io
import json
import sys
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import database as db

from server import photo_analysis
from database import DataOwner


def test_parent_passes_mime_and_cleans_temporary_bytes(tmp_path, monkeypatch):
    data = b'Synthetic source bytes'
    row = {'id': uuid4(), 'mime': 'image/x-adobe-dng', 'size': len(data),
           'sha256': hashlib.sha256(data).hexdigest()}
    task={'id':uuid4(),'actor_id':uuid4(),'data_owner':DataOwner(uuid4()),'media_file':row['id']}
    monkeypatch.setattr(photo_analysis, 'original', lambda *_: row)
    monkeypatch.setattr(db, 'connection', lambda *_: nullcontext(SimpleNamespace(execute=lambda *_: SimpleNamespace(fetchone=lambda: None))))
    monkeypatch.setattr(photo_analysis, 'open_content', lambda identity: io.BytesIO(data))
    monkeypatch.setattr(photo_analysis, 'root', lambda: tmp_path/'jobs')
    checks = []
    expected = {'faces': [], 'categories': []}
    marker=tmp_path/'invocation.json'
    decoder=tmp_path/'synthetic-model'
    decoder.write_text("#!" + sys.executable + """
import json,os,sys
from pathlib import Path
directory=Path(sys.argv[3])
assert (directory/'original').read_bytes()==b'Synthetic source bytes'
assert not (directory/'source-mime.json').exists()
assert os.environ['HF_HUB_OFFLINE']=='1' and os.environ['TRANSFORMERS_OFFLINE']=='1'
assert not any(k in os.environ for k in ('LUMEN_DATABASE_URL','LUMEN_SECRET_KEY'))
Path("""+repr(str(marker))+""").write_text(json.dumps(sys.argv[1:]))
print('{"faces":[],"categories":[]}')
""")
    decoder.chmod(0o700)
    monkeypatch.setenv('LUMEN_PHOTO_AI_PYTHON', str(decoder))
    monkeypatch.setattr('server.photo_jobs.original', lambda *_: row)
    result = photo_analysis.process(task, lambda: checks.append(True), lambda _: None)
    command=json.loads(marker.read_text())
    assert result==expected and command[:2]==['-m','server.photo_inference'] and command[-1]==row['mime']
    assert len(checks)>=2 and not list((tmp_path/'jobs').iterdir())
