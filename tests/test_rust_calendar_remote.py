"""Native external calendar reads against the existing real TLS DAV peer."""
from uuid import uuid4
import pytest
from server import inbox
from server.db import connection
from test_auth import account as new_account
from test_calendar import dav_server as dav_server
from test_rust_api import rust_server as rust_server,auth


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


@pytest.fixture
def calendar_account(dav_server,monkeypatch,tmp_path):
    monkeypatch.setenv('LUMEN_SERVICE_KEY_FILE',str(tmp_path/'key'))
    owner,user=new_account()
    with connection() as db:
        db.execute('UPDATE users SET admin=true WHERE id=%s',(user['id'],))
    monkeypatch.setattr(inbox,'resolve',lambda _:dav_server['target']['host'])
    target=owner.post('/api/inbox/targets',json={**dav_server['target'],'protocol':'caldav'})
    target.raise_for_status()
    body={'id':str(uuid4()),'title':'DAV sample','target_id':target.json()['id'],**dav_server['cfg'],'store_credentials':True}
    response=owner.post('/api/calendar/accounts',json=body);response.raise_for_status()
    return owner,user,response.json(),dav_server


def test_native_discovery_and_bounded_event_read_match_original(calendar_account,rust_server):
    owner,_,account,peer=calendar_account
    path='/api/calendar/accounts/'+account['id']
    for route,query in [('/calendars',{}),('/events',{'calendar':'/cal/','start':'2026-10-01','end':'2026-11-01'})]:
        original=owner.get(path+route,params=query);original.raise_for_status()
        response=rust_server.get(path+route,headers=auth(owner),params=query)
        assert response.status_code==200,response.text
        assert response.json()==original.json()
    assert not peer['writes']
    assert peer['cfg']['password'] not in response.text
    stranger,_=new_account()
    before=len(peer['data']['requests'])
    assert rust_server.get(path+'/calendars',headers=auth(stranger)).status_code==404
    assert len(peer['data']['requests'])==before



@pytest.mark.parametrize('fault',['redirect','doctype','outside','oversized'])
def test_dav_rejects_untrusted_responses_before_returning_data(calendar_account,rust_server,fault):
    owner,_,account,peer=calendar_account
    data=peer['data']
    if fault=='redirect':
        data.update(status=302,location='https://outside.example.test/calendar')
    elif fault=='doctype':
        data['response_override']=b'<!DOCTYPE multistatus [<!ENTITY x SYSTEM "file:///does-not-exist">]><d:multistatus xmlns:d="DAV:">&x;</d:multistatus>'
    elif fault=='outside':
        data['response_override']=b'<d:multistatus xmlns:d="DAV:"><d:response><d:href>https://outside.example.test/calendar</d:href></d:response></d:multistatus>'
    else:
        data['response_override']=b'x'*(4*1024*1024+1)
    before=len(data['requests'])
    response=rust_server.get('/api/calendar/accounts/'+account['id']+'/calendars',headers=auth(owner))
    assert response.status_code==502,response.text
    assert len(data['requests'])==before+1
    assert peer['cfg']['password'] not in response.text


def test_calendar_revocation_during_network_read_prevents_publication(calendar_account,rust_server):
    from concurrent.futures import ThreadPoolExecutor
    owner,_,account,peer=calendar_account
    data=peer['data'];data['blocked']=True
    path='/api/calendar/accounts/'+account['id']+'/events'
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending=pool.submit(rust_server.get,path,headers=auth(owner),params={'calendar':'/cal/','start':'2026-10-01','end':'2026-11-01'})
        assert data['ready'].wait(2)
        owner.delete('/api/calendar/accounts/'+account['id']).raise_for_status()
        data['release'].set()
        response=pending.result(timeout=3)
    assert response.status_code==404,response.text
    assert 'Expanded occurrence' not in response.text


def test_invalid_windows_do_not_contact_calendar(calendar_account,rust_server):
    owner,_,account,peer=calendar_account
    before=len(peer['data']['requests'])
    for start,end in [('2026-10-01','2026-10-01'),('2026-10-01','2027-10-01'),('2026-02-30','2026-03-01'),('-0001-10-01','-0001-11-01')]:
        response=rust_server.get('/api/calendar/accounts/'+account['id']+'/events',headers=auth(owner),params={'calendar':'/cal/','start':start,'end':end})
        assert response.status_code in (400,422),response.text
    assert len(peer['data']['requests'])==before


def test_window_near_maximum_year_still_reaches_provider(calendar_account,rust_server):
    owner,_,account,_=calendar_account
    reply=rust_server.get('/api/calendar/accounts/'+account['id']+'/events',headers=auth(owner),params={'calendar':'/cal/','start':'9999-12-01','end':'9999-12-02'})
    assert reply.status_code==200,reply.text


def test_code_caldav_event_proof_reads_original_and_rejects_change(calendar_account,rust_server):
    import json
    from server import service_access
    from test_code_block_v3 import node,plan
    from test_code_runtime_v3 import entry,start,advance
    owner,user,account,peer=calendar_account
    origin='https://192.0.2.71'
    with connection() as db:
        db.execute("INSERT INTO service_origins(origin,approved_by,purpose) VALUES(%s,%s,'service')",(origin,user['id']))
    service=owner.post('/api/services/mcp',json={'id':str(uuid4()),'revision':0,'title':'Code calendar gate','url':origin+'/mcp','headers':{},'allow_tools':True})
    service.raise_for_status();service=service.json()
    source={'kind':'calendar','trigger':{'kind':'calendar','account_id':account['id'],'calendar':'/cal/','event':'upcoming','minutes':0,'sample':{'uid':'fixture','start':'2026-10-06T10:00:00+00:00'}}}
    item=entry(owner,plan(source,node('agent','Use the actual appointment.')))
    url,run,_=start(owner,item,False)
    run=advance(owner,url,run);run=advance(owner,url,run)
    identity=run['value']['steps'][1]['task_id']
    with connection(user['id']) as db:
        task=db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes' WHERE id=%s RETURNING *",(identity,)).fetchone()
        from server.remote_mcp import authority
        authority(db,task)
    ticket=service_access.service_cipher().encrypt(json.dumps({'purpose':'remote-mcp','user_id':str(user['id']),'task_id':identity,'generation':1,'connection_id':service['id'],'revision':service['revision']}).encode()).decode()
    headers={'Authorization':'Bearer '+ticket};path='/api/internal/remote-mcp/'+service['id']
    response=rust_server.head(path,headers=headers)
    assert response.status_code==204,response.status_code
    peer['data']['ics']=peer['data']['ics'].replace('Expanded occurrence','Changed appointment')
    assert rust_server.head(path,headers=headers).status_code==409
