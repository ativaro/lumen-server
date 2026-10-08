from server.db import connection
from server.memory_retrieval import memories
from test_auth import account


def test_authorized_search_and_current_revisions(isolated_database):
    client, user = account()
    other, stranger = account()
    def add(c, u, title, body, confirmed=True):
        return c.post('/api/documents', json=dict(workspace_id=str(u['workspace_id']),
            kind='memory',title=title,body=body,confirmed=confirmed)).json()
    visible = add(client,user,'Datenbank','Atlas verwendet PostgreSQL 17')
    add(client,user,'Nicht bestätigt','Atlas PostgreSQL',False)
    add(other,stranger,'Fremd','Atlas PostgreSQL')
    state=client.get('/api/memory/search-status',params={'workspace':str(user['workspace_id'])})
    assert state.status_code==200
    assert state.json()['ram_mib']==500
    assert other.get('/api/memory/search-status',params={'workspace':str(user['workspace_id'])}).status_code==403
    with connection(user['id']) as db:
        assert [str(r['id']) for r in memories(db,user['workspace_id'],'Atlas PostgreSQL')] == [visible['id']]
        assert memories(db,user['workspace_id'],'') == []
        assert len(memories(db,user['workspace_id'],'',browse=True)) == 1
    change=client.patch('/api/documents/'+visible['id'],json=dict(title='Datenbank',body='Atlas verwendet SQLite',revision=1,confirmed=True))
    assert change.status_code==200,change.text
    with connection(user['id']) as db:
        assert memories(db,user['workspace_id'],'PostgreSQL') == []
        assert memories(db,user['workspace_id'],'SQLite')[0]['revision'] == 2


def test_real_semantic_recall_correction_and_forget(isolated_database, tmp_path, monkeypatch):
    import os
    from pathlib import Path
    import pytest
    from server.memory_retrieval import cache
    from server.memory_index import Index
    model, runtime = os.getenv('LUMEN_TEST_MEMORY_MODEL'), os.getenv('LUMEN_TEST_MEMORY_ENV')
    if not model or not runtime:
        pytest.skip('Optional local model/runtime not configured')
    home = tmp_path/'model-home'
    home.mkdir()
    (home/'env').symlink_to(Path(runtime).resolve(), target_is_directory=True)
    (home/'model').symlink_to(Path(model).resolve(), target_is_directory=True)
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path/'data'))
    monkeypatch.setenv('LUMEN_MEMORY_HOME', str(home))
    client, user = account()
    note = client.post('/api/documents', json=dict(workspace_id=str(user['workspace_id']), kind='memory',
        title='Antwortlänge',body='Ich bevorzuge kurze Antworten.',confirmed=True)).json()
    with connection(user['id']) as db:
        rows = memories(db,user['workspace_id'],'I like concise answers.')
        assert [str(r['id']) for r in rows] == [note['id']]
    assert client.get('/api/memory/search-status',params={'workspace':str(user['workspace_id'])}).json()['mode']=='hybrid'
    changed = client.patch('/api/documents/'+note['id'],json=dict(title='Antwortlänge',
        body='Ich bevorzuge ausführliche Antworten.',revision=1,confirmed=True))
    assert changed.status_code==200
    for path in cache(user['workspace_id'],user['id']).glob('*.sqlite3'):
        index=Index(path)
        assert index.status()['total']==0
        index.close()
    with connection(user['id']) as db:
        rows = memories(db,user['workspace_id'],'I like detailed answers.')
        assert rows[0]['revision']==2 and 'ausführliche' in rows[0]['body']
    assert client.delete('/api/documents/'+note['id'],params={'revision':2}).status_code==200
    for path in cache(user['workspace_id'],user['id']).glob('*.sqlite3'):
        index=Index(path)
        assert index.status()['total']==0
        index.close()
    with connection(user['id']) as db:
        assert not memories(db,user['workspace_id'],'I like detailed answers.')


def test_note_search_uses_shared_ranking_and_rechecks_consent(isolated_database, monkeypatch):
    from server import memory_retrieval as retrieval
    client, user = account()
    other, stranger = account()
    def add(owner, person, allowed):
        response = owner.post('/api/documents', json=dict(workspace_id=str(person['workspace_id']),
            kind='note',title='Anreise',body='Der Bus fährt zur Station Nord.',ai_allowed=allowed))
        response.raise_for_status(); return response.json()
    visible=add(client,user,True);add(client,user,False);add(other,stranger,True)
    def semantic(entries, query, **kwargs):
        assert [e.id for e in entries]==[visible['id']]
        assert kwargs['project']=='note'
        return dict(scores={(visible['id'],'1'):.9},excerpts={})
    monkeypatch.setattr(retrieval,'retrieve',semantic)
    with connection(user['id']) as db:
        assert str(retrieval.notes(db,user['workspace_id'],'bus to the northern stop')[0]['id'])==visible['id']
    # Revocation invalidates the shared index and excludes subsequent retrieval.
    monkeypatch.setattr(retrieval,'retrieve',lambda *a,**kw:dict(scores={},excerpts={}))
    client.patch('/api/documents/'+visible['id'],json=dict(title=visible['title'],body=visible['body'],revision=1,ai_allowed=False)).raise_for_status()
    with connection(user['id']) as db:
        assert retrieval.notes(db,user['workspace_id'],'bus to the northern stop')==[]
