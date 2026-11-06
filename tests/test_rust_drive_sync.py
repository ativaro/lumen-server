"""Current and historical Drive journal entries paginate across Rust/Python and restarts."""
from uuid import uuid4

from server.db import connection
from psycopg.types.json import Jsonb
from test_auth import account
from test_project_sync import paired
from test_rust_api import rust_server as rust_server, auth
from test_rust_content import destination as destination
from test_rust_drive_edit import editing as editing, edit_body


def comparable(value):
    return {**value,'items':sorted(value['items'],key=lambda r:r['id']),'folders':sorted(value['folders'],key=lambda r:r['id'])}


def test_journal_paginates_deduplicates_and_survives_process_restart(editing):
    owner, user, rust = editing
    client, _ = paired(owner,['drive'])
    headers = dict(client.headers)
    cursor = client.get('/bridge/drive/inventory').json()['cursor']
    first = owner.post('/api/files',files={'file':('Journal.txt',b'first')}).json()
    file = owner.post('/api/files',data={'replaces':first['id']},files={'file':('Journal.txt',b'second')}).json()
    folder = rust.post('/bridge/drive/folders',headers=headers,json={'name':'Journal'}).json()
    file = rust.post('/bridge/drive/files/'+file['id'],headers=headers,json=edit_body(file,folder_id=folder['id'])).json()
    with connection() as db:
        for i in range(410):
            payload = {'id':first['id']} if i%2 else {'family':file['family'],'id':file['id']}
            db.execute("INSERT INTO events(data_owner,kind,payload) VALUES(%s,'file.updated',%s)",(user['data_owner'],Jsonb(payload)))
        high = db.execute('SELECT max(id) n FROM events').fetchone()['n']
    path = '/bridge/drive/changes'
    pages = 0
    while True:
        native = rust.get(path,headers=headers,params={'cursor':cursor})
        assert native.status_code == 200, native.text
        result = native.json()
        assert comparable(result) == comparable(client.get(path,params={'cursor':cursor}).json())
        assert [v['id'] for v in result['items']] == [file['id']]
        assert int(result['cursor'].rsplit(':',1)[1]) > int(cursor.rsplit(':',1)[1])
        cursor = result['cursor']
        pages += 1
        if not result['more']:
            break
        if pages == 1:
            before, after = rust.rust_restart()
            assert before != after
    assert pages == 3 and int(cursor.rsplit(':',1)[1]) == high
    empty = rust.get(path,headers=headers,params={'cursor':cursor}).json()
    assert empty == {'items':[],'folders':[],'cursor':cursor,'more':False}
    trash = rust.post('/bridge/drive/files/'+file['id'],headers=headers,json=edit_body(file,trashed=True))
    assert trash.status_code == 200, trash.text
    result = rust.get(path,headers=headers,params={'cursor':cursor}).json()
    assert result['items'][0]['trashed']
    assert comparable(result) == comparable(client.get(path,params={'cursor':cursor}).json())


def test_journal_invalidates_grant_role_and_shared_subtree_changes(editing):
    owner, _, rust = editing
    reader, person = account()
    client, _ = paired(reader,['drive'])
    headers = dict(client.headers)
    path = '/bridge/drive/changes'
    old = client.get('/bridge/drive/inventory').json()['cursor']
    folder = owner.post('/api/file-folders',json={'name':'Shared journal'}).json()
    file = owner.post('/api/files',data={'folder':folder['id']},files={'file':('Shared.txt',b'body')}).json()
    share_path = '/api/drive/shares/folder/'+folder['id']
    share = rust.post(share_path,headers=auth(owner),json={'email':person['email'],'revision':1}).json()
    assert rust.get(path,headers=headers,params={'cursor':old}).status_code == 409
    current = rust.get('/bridge/drive/inventory',headers=headers).json()['cursor']
    assert rust.get(path,headers=headers,params={'cursor':current}).status_code == 200
    changed = rust.post(share_path,headers=auth(owner),json={'email':person['email'],'revision':1,'share_id':share['id'],'role':'editor'}).json()
    assert rust.get(path,headers=headers,params={'cursor':current}).status_code == 409
    current = client.get('/bridge/drive/inventory').json()['cursor']
    owner.patch('/api/files/'+file['id'],json=edit_body(file,folder_id=None)).raise_for_status()
    assert rust.get(path,headers=headers,params={'cursor':current}).status_code == 409
    current = client.get('/bridge/drive/inventory').json()['cursor']
    rust.delete(share_path+'/'+changed['id'],headers=auth(owner),params={'revision':1}).raise_for_status()
    assert rust.get(path,headers=headers,params={'cursor':current}).status_code == 409


def test_journal_cursor_actor_capability_and_retired_scope_guards(editing):
    owner, _, rust = editing
    client, device = paired(owner,['drive'])
    headers = dict(client.headers)
    cursor = client.get('/bridge/drive/inventory').json()['cursor']
    path = '/bridge/drive/changes'
    assert rust.get(path,headers=headers).status_code == 422
    assert rust.get(path,headers=headers,params={'cursor':'x'*151}).status_code == 422
    for invalid in ('garbage','1:'+str(uuid4())+':0',cursor.rsplit(':',1)[0]+':-1',cursor.rsplit(':',1)[0]+':9999999999999999999'):
        assert rust.get(path,headers=headers,params={'cursor':invalid}).status_code == 409
    assert rust.get(path,headers=headers,params={'cursor':cursor,'workspace':str(uuid4())}).status_code == 410
    other, _ = paired(account()[0],['drive'])
    assert rust.get(path,headers=dict(other.headers),params={'cursor':cursor}).status_code == 409
    assert rust.get(path,headers=auth(owner),params={'cursor':cursor}).status_code == 401
    with connection() as db:
        db.execute("UPDATE devices SET capabilities='{}' WHERE id=%s",(device['id'],))
    assert rust.get(path,headers=headers,params={'cursor':cursor}).status_code == 403
