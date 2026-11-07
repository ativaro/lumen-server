"""General documents retain human-read areas and lossless Markdown exports."""
from server.db import connection
from test_account_sync import share
from test_auth import account
from test_desktop_app_session import connect
from test_mobile_scopes import paired_mobile
from test_rust_api import rust_server as rust_server, auth


def test_native_document_detail_and_export_all_kinds(rust_server):
    owner, _, _, _, desktop, _, _ = connect()
    for kind in ('note','memory','project'):
        note = owner.post('/api/documents',json={'kind':kind,'title':'Grüezi 🙂','body':'# Exact\n\n字 #Plan'}).json()
        for suffix in ('','/export'):
            path = '/api/documents/'+note['id']+suffix
            actual = rust_server.get(path,headers=auth(owner))
            expected = owner.get(path)
            assert actual.status_code == expected.status_code == 200
            if suffix:
                assert actual.content == expected.content
                for header in ('content-type','content-disposition','content-security-policy'):
                    assert actual.headers[header] == expected.headers[header]
            else:
                assert actual.json() == expected.json()
            bounded = rust_server.get(path,headers=auth(desktop))
            assert bounded.status_code == (200 if kind=='note' else 404)
        owner.delete('/api/documents/'+note['id'],params={'revision':note['revision']}).raise_for_status()
        assert rust_server.get('/api/documents/'+note['id'],headers=auth(owner)).status_code == 404
    assert rust_server.get('/api/documents/not-uuid',headers=auth(owner)).status_code == 422
    assert rust_server.get('/api/documents/not-uuid',headers=auth(desktop)).status_code == 404
    assert rust_server.get('/api/documents/00000000-0000-0000-0000-000000000001').status_code == 401


def test_native_document_detail_respects_mobile_kind_and_current_share(rust_server):
    owner, user, mobile, device = paired_mobile()
    access = '/api/devices/'+device+'/data-access'
    notes = {kind:owner.post('/api/documents',json={'kind':kind,'title':kind,'body':'Actual source'}).json() for kind in ('note','memory','project')}
    for kind,area in [('note','notes'),('memory','memory_sync'),('project','projects')]:
        owner.put(access,json={'areas':[area],'revision':owner.get(access).json()['revision']}).raise_for_status()
        for other,row in notes.items():
            response = rust_server.get('/api/documents/'+row['id'],headers=auth(mobile))
            assert response.status_code == (200 if kind==other else 403)
    assert rust_server.get('/api/documents/not-uuid',headers=auth(mobile)).status_code == 404
    reader, person = account()
    shared = share(user,person,'reader')
    with connection() as db:
        db.execute('UPDATE documents SET data_owner=%s WHERE id=%s',(shared,notes['note']['id']))
    path = '/api/documents/'+notes['note']['id']
    assert rust_server.get(path,headers=auth(reader)).json()['can_write'] is False
    assert rust_server.get(path,headers=auth(reader)).json() == reader.get(path).json()
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(shared.project_id,person['id']))
    assert rust_server.get(path,headers=auth(reader)).status_code == 404
    assert rust_server.get(path+'/export',headers=auth(reader)).status_code == 404
