"""Run with LUMEN_TEST_MEMORY_MODEL pointing at the checksum-verified model."""
import os
import pytest
from server.memory_embedding import Encoder


def test_real_local_model_and_long_note_fragments(tmp_path):
    directory = os.environ.get('LUMEN_TEST_MEMORY_MODEL')
    if not directory:
        pytest.skip('Optional local model not installed')
    encoder = Encoder(directory)
    a = next(encoder.encode('Ich bevorzuge kurze Antworten.'))
    b = next(encoder.encode('I like concise answers.'))
    c = next(encoder.encode('The database backup failed.'))
    assert a.shape == (384,)
    assert a @ b > .5 and a @ b > a @ c
    long = 'Eine lange Notiz. ' * 100 + 'Mein Server verwendet PostgreSQL.'
    fragments = list(encoder.encode(long))
    tokens = encoder.tokenizer.encode(long, add_special_tokens=False).ids
    assert len(fragments) == 1 + max(0, (len(tokens) - 126 + 101) // 102)
    assert len(fragments) > 2
    assert 'PostgreSQL' in encoder.excerpt(long,len(fragments)-1)
    from server.memory_core import Entry, search
    from server.memory_index import Index
    entry = Entry('a', 'Antworten', 'Ich bevorzuge kurze Antworten.', '1', 'alice', allowed=True)
    index = Index(tmp_path / 'vectors.sqlite3')
    current = index.prepare([entry], 'alice')
    index.advance(current, encoder)
    scores, positions = index.scores(current, 'I like concise answers.', encoder)
    assert search(current, 'I like concise answers.', boundary='alice', semantic=scores) == [entry]
    index.prepare([], 'alice')
    assert index.scores(current, 'I like concise answers.', encoder) == ({}, {})
    index.close()


def test_real_worker_finishes_bounded_background_index_and_reports_busy(tmp_path):
    from pathlib import Path
    import time
    import fcntl
    from server.memory_local import retrieve
    from server.memory_core import Entry
    from server.memory_index import Index
    model, runtime = os.getenv('LUMEN_TEST_MEMORY_MODEL'), os.getenv('LUMEN_TEST_MEMORY_ENV')
    if not model or not runtime:
        pytest.skip('Optional local model/runtime not configured')
    (tmp_path/'env').symlink_to(Path(runtime).resolve(),target_is_directory=True)
    (tmp_path/'model').symlink_to(Path(model).resolve(),target_is_directory=True)
    rows=[Entry(str(i),'Antworten','Ich bevorzuge kurze Antworten. '+str(i),'1','alice',allowed=True) for i in range(64)]
    result=retrieve(rows,'I like concise answers.',boundary='alice',home=tmp_path,cache=tmp_path/'cache')
    assert result['mode']=='indexing' and result['ready']<64
    index=Index(next((tmp_path/'cache').glob('*.sqlite3')))
    try:
        deadline=time.monotonic()+5
        while index.status()['ready']<64 and time.monotonic()<deadline:
            time.sleep(.05)
        assert index.status()['ready']==64
    finally:
        index.close()
    with (tmp_path/'model.lock').open('w') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        result=retrieve(rows,'I like concise answers.',boundary='alice',home=tmp_path,cache=tmp_path/'cache')
        assert result['mode']=='text' and result['reason']=='busy' and not result['scores']
