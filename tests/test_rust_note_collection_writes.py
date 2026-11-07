"""Browser collection operations preserve descendants, identities and exact ownership."""
from concurrent.futures import ThreadPoolExecutor

from server.db import connection
from test_account_sync import share
from test_auth import account
from test_desktop_app_session import connect
from test_rust_api import rust_server as rust_server, auth


ROUTE = '/api/note-collections'


def test_native_browser_collection_create_rename_and_delete(rust_server):
    owner, user, _, _, desktop, _, _ = connect()
    created = rust_server.post(ROUTE,headers=auth(desktop),json={'collection':'Alt/Leer'})
    assert created.status_code == 200 and created.json() == {'name':'Alt/Leer'}
    assert rust_server.post(ROUTE,headers=auth(desktop),json={'collection':'Alt/Leer'}).json() == created.json()
    note = owner.post('/api/documents',json={'title':'Note','body':'Original #keep','collection':'Alt/Grün'}).json()
    renamed = rust_server.patch(ROUTE,headers=auth(desktop),json={'collection':'Alt','target':'Neu'})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json() == {'name':'Neu'}
    current = owner.get('/api/documents/'+note['id']).json()
    assert current['id'] == note['id'] and current['body'] == note['body']
    assert current['collection'] == 'Neu/Grün' and current['revision'] == note['revision']+1
    assert rust_server.get(ROUTE,headers=auth(desktop)).json() == owner.get(ROUTE).json()
    assert rust_server.patch(ROUTE,headers=auth(desktop),json={'collection':'Neu','target':'Neu/Sub'}).status_code == 422
    owner.post(ROUTE,json={'collection':'Occupied'}).raise_for_status()
    assert rust_server.patch(ROUTE,headers=auth(desktop),json={'collection':'Neu','target':'Occupied'}).status_code == 409
    assert rust_server.request('DELETE',ROUTE,headers=auth(desktop),json={'collection':'Neu/Grün'}).status_code == 409
    deleted = rust_server.request('DELETE',ROUTE,headers=auth(desktop),json={'collection':'Neu/Leer'})
    assert deleted.status_code == 200 and deleted.json() == {'ok':True}
    with connection(user['id']) as db:
        assert db.execute("SELECT count(*) n FROM events WHERE kind='collection.renamed'").fetchone()['n'] == 1


def test_native_browser_collection_ambiguity_reader_and_current_project(rust_server):
    owner, user = account()
    member, person = account()
    shared = share(user,person,'reader')
    note = owner.post('/api/documents',json={'title':'Shared','body':'Keep','collection':'Duplicate'}).json()
    private = member.post('/api/documents',json={'title':'Private','body':'Keep','collection':'Duplicate'}).json()
    with connection() as db:
        db.execute('UPDATE documents SET data_owner=%s WHERE id=%s',(shared,note['id']))
    change = {'collection':'Duplicate','target':'Changed'}
    assert rust_server.patch(ROUTE,headers=auth(member),json=change).status_code == 409
    params = {'document_id':note['id']}
    assert rust_server.patch(ROUTE,headers=auth(member),params=params,json=change).status_code == 403
    with connection() as db:
        db.execute("UPDATE project_collection_members SET role='editor' WHERE project_id=%s AND user_id=%s",(shared.project_id,person['id']))
    response = rust_server.patch(ROUTE,headers=auth(member),params=params,json=change)
    assert response.status_code == 200, response.text
    assert owner.get('/api/documents/'+note['id']).json()['collection'] == 'Changed'
    assert member.get('/api/documents/'+private['id']).json()['collection'] == 'Duplicate'
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(shared.project_id,person['id']))
    assert rust_server.patch(ROUTE,headers=auth(member),params=params,json={'collection':'Changed','target':'Gone'}).status_code == 404


def test_native_browser_collection_permission_and_failed_move_are_atomic(rust_server):
    owner, user = account()
    note = owner.post('/api/documents',json={'title':'Keep','body':'Original','collection':'Old'}).json()
    with connection() as db:
        db.execute("INSERT INTO knowledge_permissions(data_owner,collection,allowed,updated_by) VALUES(%s,'Old',true,%s)",(user['data_owner'],user['id']))
    body = {'collection':'Old','target':'New'}
    assert rust_server.patch(ROUTE,headers=auth(owner),json=body).status_code == 409
    assert rust_server.request('DELETE',ROUTE,headers=auth(owner),json={'collection':'Old'}).status_code == 409
    with connection() as db:
        db.execute("UPDATE knowledge_permissions SET allowed=NULL WHERE data_owner=%s AND collection='Old'",(user['data_owner'],))
    long = '/'.join(['a'*190,'b'*190,'c'*100])
    before = owner.get('/api/documents/'+note['id']).json()
    assert rust_server.patch(ROUTE,headers=auth(owner),json={'collection':'Old','target':long}).status_code == 422
    assert owner.get('/api/documents/'+note['id']).json() == before
    assert rust_server.post(ROUTE,headers={**auth(owner),'X-Lumen-CSRF':'wrong'},json={'collection':'No'}).status_code == 403


def test_native_browser_collection_mixed_rename_serializes(rust_server):
    owner, _ = account()
    note = owner.post('/api/documents',json={'title':'Keep','body':'Original','collection':'Source/Sub'}).json()
    def change(native):
        payload = {'collection':'Source','target':'Native' if native else 'Python'}
        return rust_server.patch(ROUTE,headers=auth(owner),json=payload) if native else owner.patch(ROUTE,json=payload)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(change,[True,False]))
    assert sorted(r.status_code for r in results) == [200,409]
    current = owner.get('/api/documents/'+note['id']).json()
    assert current['body'] == 'Original' and current['revision'] == 2


def test_native_collection_bulk_move_keeps_all_sources(rust_server):
    owner, user = account()
    with connection() as db:
        db.execute("INSERT INTO note_collections(data_owner,name) SELECT %s,'Source/k'||n FROM generate_series(1,4999) n",(user['data_owner'],))
        db.execute("INSERT INTO note_collections(data_owner,name) VALUES(%s,'Source/Child')",(user['data_owner'],))
        db.execute("""INSERT INTO documents(id,data_owner,author_id,kind,title,body,note_path)
            SELECT gen_random_uuid(),%s,%s,'note','Bulk','Keep','Source/Child/'||n||'.md'
            FROM generate_series(1,1000) n""",(user['data_owner'],user['id']))
        before = {str(row['id']) for row in db.execute('SELECT id FROM documents WHERE data_owner=%s',(user['data_owner'],))}
    response = rust_server.patch(ROUTE,headers=auth(owner),json={'collection':'Source','target':'Moved'},timeout=10)
    assert response.status_code == 200, response.text
    with connection() as db:
        rows = db.execute('SELECT id,body,note_path,revision FROM documents WHERE data_owner=%s',(user['data_owner'],)).fetchall()
        assert {str(row['id']) for row in rows} == before
        assert len(rows) == 1000 and all(row['body']=='Keep' and row['revision']==2 and row['note_path'].startswith('Moved/Child/') for row in rows)
        assert db.execute("SELECT count(*) n FROM note_collections WHERE data_owner=%s AND starts_with(name,'Moved/')",(user['data_owner'],)).fetchone()['n'] == 5000
