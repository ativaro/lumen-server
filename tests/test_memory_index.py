from dataclasses import replace
from server.memory_core import Entry
from server.memory_index import Index


def test_bounded_resume_revision_revoke_and_restart(tmp_path):
    class Vector:
        def tobytes(self):
            return b'example'
    class Encoder:
        def encode(self, text, start=0):
            yield from [Vector(), Vector(), Vector()][start:]
    path = tmp_path / 'index.sqlite3'
    row = Entry('a', 'Title', 'Private content', '1', 'alice', allowed=True)
    index = Index(path)
    current = index.prepare([row], 'alice')
    index.advance(current, Encoder(), chunks=1)
    assert index.status() == dict(ready=0, total=1, mode='indexing')
    index.close()
    index = Index(path)
    index.advance(current, Encoder())
    assert index.status()['ready'] == 1
    corrected = replace(row, revision='2', text='New content')
    index.prepare([corrected], 'alice')
    index.advance(current, Encoder())  # stale background work cannot restore old revision
    assert index.status()['ready'] == 0
    assert index.db.execute('SELECT count(*) FROM vectors').fetchone()[0] == 0
    index.advance([corrected], Encoder())
    assert index.status()['ready'] == 1
    index.prepare([replace(corrected, allowed=False)], 'alice')
    index.advance([corrected], Encoder())
    assert index.status()['total'] == 0
    assert index.db.execute('SELECT count(*) FROM vectors').fetchone()[0] == 0
    index.close()


def test_revocation_while_encoder_runs_cannot_restore_vectors(tmp_path):
    path = tmp_path / 'index.sqlite3'
    first, other = Index(path), Index(path)
    row = Entry('a', 'Title', 'Private content', '1', 'alice', allowed=True)
    current = first.prepare([row], 'alice')
    class Vector:
        def tobytes(self):
            return b'example'
    class RevokingEncoder:
        def encode(self, text, start=0):
            other.prepare([], 'alice')
            yield Vector()
    first.advance(current, RevokingEncoder())
    assert first.status()['total'] == 0
    assert first.db.execute('SELECT count(*) FROM vectors').fetchone()[0] == 0
    assert path.stat().st_mode & 0o777 == 0o600
    first.close()
    other.close()
