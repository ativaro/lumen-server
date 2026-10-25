from test_auth import account
from server.db import connection


def test_note_versions_restore_and_trash_preserve_content_and_consent(isolated_database):
    owner, user = account()
    note = owner.post('/api/documents', json={'title':'First','body':'original\n\n![asset](attachment)','collection':'Journal','ai_override':True}).json()
    identity = note['id']
    edited = owner.patch('/api/documents/'+identity, json={'revision':1,'title':'Second','body':'revised','collection':'Journal','ai_override':False}).json()
    versions = owner.get('/api/notes/'+identity+'/versions'); versions.raise_for_status()
    assert [v['revision'] for v in versions.json()] == [2,1]
    assert owner.get('/api/notes/'+identity+'/versions/1').json()['body'] == note['body']
    assert owner.post('/api/notes/'+identity+'/restore',json={'revision':1,'version':1}).status_code == 409
    restored = owner.post('/api/notes/'+identity+'/restore',json={'revision':2,'version':1}); restored.raise_for_status()
    assert restored.json()['body'] == note['body'] and restored.json()['revision'] == 3
    assert restored.json()['ai_override'] is False and restored.json()['collection'] == 'Journal'
    response = owner.delete('/api/documents/'+identity, params={'revision':3}); response.raise_for_status()
    assert owner.get('/api/documents/'+identity).status_code == 404
    assert not any(n['id']==identity for n in owner.get('/api/documents').json())
    trashed = owner.get('/api/notes/trash'); trashed.raise_for_status()
    assert trashed.json()[0]['title']=='First' and trashed.json()[0]['body']==note['body'] and trashed.json()[0]['restorable']
    response = owner.post('/api/notes/'+identity+'/restore',json={'revision':4}); response.raise_for_status()
    assert response.json()['revision']==5 and response.json()['body']==note['body']
    assert owner.get('/api/notes/trash').json()==[]
    # Read access does not grant the database role a way to rewrite history.
    import pytest, psycopg
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        with connection(user['id']) as db:
            db.execute('DELETE FROM note_versions WHERE document_id=%s',(identity,))


def test_note_versions_follow_current_access_and_do_not_record_memory(isolated_database):
    owner, user = account()
    other, other_user = account()
    note = owner.post('/api/documents',json={'title':'Private','body':'secret'}).json()
    identity=note['id']
    assert other.get('/api/notes/'+identity+'/versions').status_code==404
    assert other.get('/api/notes/'+identity+'/versions/1').status_code==404
    assert other.post('/api/notes/'+identity+'/restore',json={'revision':1,'version':1}).status_code==404
    assert other.get('/api/notes/trash').json()==[]
    memory=owner.post('/api/documents',json={'kind':'memory','title':'Memory','body':'forget me'}).json()
    owner.delete('/api/documents/'+memory['id'],params={'revision':1}).raise_for_status()
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) n FROM note_versions WHERE document_id=%s',(memory['id'],)).fetchone()['n']==0
        assert db.execute('SELECT body FROM documents WHERE id=%s',(memory['id'],)).fetchone()['body']==''


def test_restore_rejects_path_collision_and_old_erased_notes(isolated_database):
    owner, user=account()
    note=owner.post('/api/documents',json={'title':'Old','body':'kept'}).json()
    owner.delete('/api/documents/'+note['id'],params={'revision':1}).raise_for_status()
    with connection() as db:
        path=db.execute('SELECT note_path FROM documents WHERE id=%s',(note['id'],)).fetchone()['note_path']
        other=owner.post('/api/documents',json={'title':'New','body':'current'}).json()
        db.execute('UPDATE documents SET note_path=%s WHERE id=%s',(path,other['id']))
    assert owner.post('/api/notes/'+note['id']+'/restore',json={'revision':2}).status_code==409
    with connection() as db:
        db.execute('DELETE FROM note_versions WHERE document_id=%s',(note['id'],))
    trashed=owner.get('/api/notes/trash').json()[0]
    assert trashed['restorable'] is False
    assert owner.post('/api/notes/'+note['id']+'/restore',json={'revision':2}).status_code==404


def test_mobile_note_history_requires_current_notes_grant(isolated_database):
    from test_mobile_scopes import paired_mobile
    owner,user,mobile,identity=paired_mobile()
    access='/api/devices/'+identity+'/data-access'
    def allow(areas):
        owner.put(access,json={'areas':areas,'revision':owner.get(access).json()['revision']}).raise_for_status()
    allow(['notes'])
    note=owner.post('/api/documents',json={'title':'Mobile','body':'history'}).json()
    path='/api/notes/'+note['id']
    assert mobile.get(path+'/versions').status_code==200
    assert mobile.get('/api/notes/trash').status_code==200
    allow(['drive'])
    assert mobile.get(path+'/versions').status_code==403
    assert mobile.get(path+'/versions/1').status_code==403
    assert mobile.post(path+'/restore',json={'revision':1,'version':1}).status_code==403


def test_shared_reader_history_is_revoked_with_note_membership(isolated_database):
    owner,user=account()
    reader,person=account()
    note=owner.post('/api/documents',json={'title':'Shared','body':'Readable'}).json()
    path='/api/notes/'+note['id']
    from test_account_sync import share
    shared = share(user,person)
    with connection() as db:
        db.execute("UPDATE documents SET data_owner=%s WHERE id=%s",(shared,note["id"]))
    assert reader.get(path+'/versions/1').json()['body']=='Readable'
    assert reader.post(path+'/restore',json={'revision':1,'version':1}).status_code==403
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(shared.project_id,person['id']))
    assert reader.get(path+'/versions').status_code==404
    assert reader.get(path+'/versions/1').status_code==404
    with connection(person['id']) as db:
        assert db.execute('SELECT * FROM note_versions WHERE document_id=%s',(note['id'],)).fetchall()==[]
