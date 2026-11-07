"""Explicit note links resolve locally within the original owner and current client scope."""
from server.db import connection
from test_account_sync import share
from test_auth import account
from test_desktop_app_session import connect
from test_mobile_scopes import paired_mobile
from test_rust_api import rust_server as rust_server, auth


def test_native_note_connections_relative_percent_query_and_markup(rust_server):
    owner, _, _, _, desktop, _, _ = connect()
    source = owner.post('/api/documents',json={'title':'Source','body':'Original'}).json()
    target = owner.post('/api/documents',json={'title':'Target','body':'Original'}).json()
    accented = owner.post('/api/documents',json={'title':'Accented','body':'Original'}).json()
    with connection() as db:
        db.execute("UPDATE documents SET note_path='Folder/a.md' WHERE id=%s",(source['id'],))
        db.execute("UPDATE documents SET note_path='b.md' WHERE id=%s",(target['id'],))
        db.execute("UPDATE documents SET note_path='Folder/Ä b.md' WHERE id=%s",(accented['id'],))
    route = '/api/documents/'+source['id']+'/connections'
    bodies = [
        '[Target](../b.md)',
        '[Accent](%C3%84%20b.md)',
        '[Query](?document='+target['id']+')',
        '[Empty authority](///?document='+target['id']+')',
        '[Empty authority](//?document='+target['id']+')',
        '![Image](?document='+target['id']+')',
        '[External](https://invalid.example/?document='+target['id']+')',
        '[External](//invalid.example/?document='+target['id']+')',
        '[Root](/b.md)',
        '[Escape](../../b.md)',
        chr(96)*3+'\n[Literal](../b.md)\n'+chr(96)*3,
        '[nested [label](../b.md)',
        ' [Odd](\t../b.md)',
        '[Empty]() [Next](../b.md)',
        '[Ignored](https://invalid.example) '*100+'[Late](../b.md)',
    ]
    for body in bodies:
        current = owner.get('/api/documents/'+source['id']).json()
        owner.patch('/api/documents/'+source['id'],json={'revision':current['revision'],'title':'Source','body':body}).raise_for_status()
        for client in (owner,desktop):
            response = rust_server.get(route,headers=auth(client))
            assert response.status_code == 200, response.text
            assert response.json() == client.get(route).json(), body


def test_native_connections_current_source_owner_and_mobile_boundary(rust_server):
    owner, user, mobile, device = paired_mobile()
    owner.put('/api/devices/'+device+'/data-access',json={'areas':['notes'],'revision':1}).raise_for_status()
    other, person = account()
    target = other.post('/api/documents',json={'title':'Foreign','body':'Private'}).json()
    source = owner.post('/api/documents',json={'title':'Source','body':'[Foreign](?document='+target['id']+')'}).json()
    route = '/api/documents/'+source['id']+'/connections'
    assert rust_server.get(route,headers=auth(owner)).json() == []
    assert rust_server.get(route,headers=auth(mobile)).status_code == mobile.get(route).status_code == 403
    assert rust_server.get(route,headers=auth(other)).status_code == 404
    shared = share(user,person,'reader')
    with connection() as db:
        db.execute('UPDATE documents SET data_owner=%s WHERE id=%s',(shared,source['id']))
    assert rust_server.get(route,headers=auth(other)).json() == []
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(shared.project_id,person['id']))
    assert rust_server.get(route,headers=auth(other)).status_code == 404
