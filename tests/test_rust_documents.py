"""General documents retain human-read areas and lossless Markdown exports."""
import os
import pytest
from server.db import connection
from test_account_sync import share
from test_auth import account
from test_desktop_app_session import connect
from test_mobile_scopes import paired_mobile
from test_rust_api import rust_server as rust_server, auth


@pytest.mark.skipif(os.getenv('LUMEN_TEST_INSTALLED_PHOTOS') != '1', reason='Latency is measured on the optimized installed artifact, not a debug binary')
def test_notes_page_timing_under_ten_accounts(rust_server, record_testsuite_property):
    import hashlib
    import json
    import math
    import re
    import socket
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor
    import httpx
    import uvicorn
    from gateway_app import app

    identities=[]
    for _ in range(10):
        client,user=account()
        identities.append(auth(client))
        with connection(user['id']) as db:
            db.execute("""INSERT INTO documents(id,data_owner,author_id,kind,title,body,note_path,updated)
                SELECT gen_random_uuid(),%s,%s,'note','Ordinary note '||n,repeat('Plan für die Woche. ',32),
                'Profile/'||n||'.md',now()+n*interval '1 millisecond' FROM generate_series(1,100) n""",(user['data_owner'],user['id']))
    sock=socket.socket()
    sock.bind(('127.0.0.1',0))
    sock.listen(128)
    origin='http://127.0.0.1:'+str(sock.getsockname()[1])
    server=uvicorn.Server(uvicorn.Config(app,log_level='error',lifespan='off'))
    thread=threading.Thread(target=server.run,kwargs={'sockets':[sock]})
    thread.start()
    try:
        end=time.monotonic()+5
        while not server.started:
            assert thread.is_alive() and time.monotonic()<end
            time.sleep(.01)
        reports={}
        reference={}
        for name,url in [('python',origin),('rust',str(rust_server.base_url))]:
            def read(index):
                samples=[]
                with httpx.Client(base_url=url,headers=identities[index],timeout=5) as client:
                    for _ in range(10):
                        start=time.perf_counter()
                        response=client.get('/api/documents')
                        response.raise_for_status()
                        rows=response.json()
                        elapsed=(time.perf_counter()-start)*1000
                        timings=dict(re.findall(r'([a-z_]+);dur=([0-9.]+)',response.headers.get('server-timing','')))
                        samples.append((elapsed,float(timings.get('app',0)),float(timings.get('db_pool',0))))
                        assert len(rows)==100
                        digest=hashlib.sha256(json.dumps(rows,sort_keys=True).encode()).hexdigest()
                        if name=='python':
                            reference[index]=digest
                        else:
                            assert digest==reference[index]
                return samples
            with ThreadPoolExecutor(max_workers=10) as pool:
                samples=[v for rows in pool.map(read,range(10)) for v in rows]
            values=sorted(v[0] for v in samples)
            reports[name]={'n':len(values),'p50_ms':values[49],'p95_ms':values[math.ceil(.95*len(values))-1],'max_ms':values[-1],
                           'app_p95_ms':sorted(v[1] for v in samples)[94],'pool_p95_ms':sorted(v[2] for v in samples)[94]}
        print('NOTES_PROFILE '+json.dumps(reports),flush=True)
        record_testsuite_property('notes_page_profile',json.dumps({'accounts':10,'notes_per_account':100,'results':reports,'scope':'Same installed API artifact and database, loopback HTTP; no WAN/browser latency claim'}))
        assert reports['rust']['p95_ms']<150,reports
        assert reports['rust']['p95_ms']<=max(reports['python']['p95_ms']*1.05,reports['python']['p95_ms']+5),reports
    finally:
        server.should_exit=True
        thread.join(10)
        sock.close()
        assert not thread.is_alive()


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
    assert rust_server.get('/api/documents',headers=auth(reader)).json() == reader.get('/api/documents').json()
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',(shared.project_id,person['id']))
    assert rust_server.get(path,headers=auth(reader)).status_code == 404
    assert rust_server.get(path+'/export',headers=auth(reader)).status_code == 404


def test_native_document_lists_filter_before_pagination(rust_server):
    owner, user, _, _, desktop, _, _ = connect()
    other, foreign = account()
    with connection() as db:
        db.execute("""INSERT INTO documents(id,data_owner,author_id,kind,title,body,note_path)
            SELECT gen_random_uuid(),%s,%s,'note','Bericht '||n,'---'||chr(10)||'tags: [Projekt/Grün, OFFEN]'||chr(10)||'---','Archiv/'||n||'.md'
            FROM generate_series(1,105) n""",(user['data_owner'],user['id']))
        db.execute("""INSERT INTO documents(id,data_owner,author_id,kind,title,body,updated)
            SELECT gen_random_uuid(),%s,%s,'note','Newer','Different',now()+interval '1 second'
            FROM generate_series(1,105)""",(user['data_owner'],user['id']))
        db.execute("""INSERT INTO documents(id,data_owner,author_id,kind,title,body)
            SELECT gen_random_uuid(),%s,%s,'note','Foreign Bericht','#projekt #offen'
            FROM generate_series(1,100)""",(foreign['data_owner'],foreign['id']))
    for client in (owner,desktop):
        for params in ({},{'offset':100},{'q':'Bericht #projekt #OFFEN'},{'q':'Bericht #projekt #OFFEN','offset':100},{'q':'#projekt','collection':'Archiv'},{'q':'#projekt','ai_only':True},{'q':'%Bericht_'},{'q':'#missing'}):
            response = rust_server.get('/api/documents',headers=auth(client),params=params)
            expected = client.get('/api/documents',params=params)
            assert response.status_code == expected.status_code == 200, response.text
            assert response.json() == expected.json(), params
    assert rust_server.get('/api/documents',headers=auth(other),params={'q':'#projekt','offset':100}).json() == []
    for params in ({'offset':5001},{'offset':-1},{'offset':'bad'},{'q':'x'*201},{'q':'#bad//tag'},{'kind':'other'},{'memory_category':'other'}):
        assert rust_server.get('/api/documents',headers=auth(owner),params=params).status_code == 422


def test_native_document_list_memory_categories_and_client_areas(rust_server):
    owner, _, _, _, desktop, _, _ = connect()
    for kind in ('fact','preference','decision','solution'):
        owner.post('/api/documents',json={'kind':'memory','title':kind,'body':'Memory source','memory_kind':kind}).raise_for_status()
    for category in ('fact','preference','decision','solution','profile','correction'):
        params = {'kind':'memory','memory_category':category}
        response = rust_server.get('/api/documents',headers=auth(owner),params=params)
        assert response.status_code == 200
        assert response.json() == owner.get('/api/documents',params=params).json()
    assert rust_server.get('/api/documents',headers=auth(desktop),params={'kind':'memory'}).status_code == 403
    owner, _, mobile, device = paired_mobile()
    access = '/api/devices/'+device+'/data-access'
    owner.put(access,json={'areas':['memory_sync'],'revision':1}).raise_for_status()
    assert rust_server.get('/api/documents',headers=auth(mobile),params={'kind':'memory'}).status_code == 200
    assert rust_server.get('/api/documents',headers=auth(mobile)).status_code == 403


def test_native_tag_search_rejects_scan_overflow_without_partial_results(rust_server):
    owner,user=account()
    with connection() as db:
        db.execute("""INSERT INTO documents(id,data_owner,author_id,kind,title,body)
            SELECT gen_random_uuid(),%s,%s,'note','Large tagged note','#large '||repeat('🙂',199993)
            FROM generate_series(1,100) n""",(user['data_owner'],user['id']))
    params={'q':'#large'}
    response=rust_server.get('/api/documents',headers=auth(owner),params=params)
    assert response.status_code == 422
    assert response.json() == owner.get('/api/documents',params=params).json()
