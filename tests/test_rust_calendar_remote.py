"""Native external calendar reads against the existing real TLS DAV peer."""
import time
from uuid import uuid4
import pytest
from database import connection
from test_auth import account as new_account
from test_calendar import dav_server as dav_server
from test_rust_api import rust_server as rust_server,auth
from test_inbox import allowed_target


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


@pytest.fixture
def calendar_account(dav_server,monkeypatch,tmp_path):
    monkeypatch.setenv('LUMEN_SERVICE_KEY_FILE',str(tmp_path/'key'))
    owner,user=new_account()
    with connection() as db:
        db.execute('UPDATE users SET admin=true WHERE id=%s',(user['id'],))
    target=allowed_target({**dav_server['target'],'protocol':'caldav'})
    target.raise_for_status()
    body={'id':str(uuid4()),'title':'DAV sample','target_id':target.json()['id'],**dav_server['cfg'],'store_credentials':True}
    response=owner.post('/api/calendar/accounts',json=body);response.raise_for_status()
    return owner,user,response.json(),dav_server


def initial_read(client, owner, identity):
    until = time.monotonic() + 5
    while True:
        result = client.get('/api/inbox/read-checks/calendar/' + identity, headers=auth(owner))
        result.raise_for_status()
        check = result.json()
        if check['state'] != 'checking':
            assert check['state'] == 'ok' and check['count'] > 0, check
            # The list of calendars has come; a moment later it is saved.
            rows = client.get('/api/calendar/accounts', headers=auth(owner)).json()
            if next(row for row in rows if row['id'] == identity)['checked_at']:
                return check
        assert time.monotonic() < until, check
        time.sleep(.05)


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
    initial_read(rust_server,owner,account['id'])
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


def test_caldav_resource_rejects_multiple_calendar_roots(calendar_account,rust_server):
    owner,_,account,peer=calendar_account
    peer['data']['ics']*=2
    response=rust_server.get('/api/calendar/accounts/'+account['id']+'/events',headers=auth(owner),params={'calendar':'/cal/','start':'2026-10-01','end':'2026-11-01'})
    assert response.status_code==502,response.text


def test_window_near_maximum_year_still_reaches_provider(calendar_account,rust_server):
    owner,_,account,_=calendar_account
    reply=rust_server.get('/api/calendar/accounts/'+account['id']+'/events',headers=auth(owner),params={'calendar':'/cal/','start':'9999-12-01','end':'9999-12-02'})
    assert reply.status_code==200,reply.text




def test_external_calendar_view_reuses_existing_cache_and_stable_references(calendar_account,rust_server):
    owner,user,account,peer=calendar_account
    owner.post('/api/calendar/accounts/'+account['id']+'/sync').raise_for_status()
    selected=next(row for row in owner.get('/api/calendar/overview').json() if row.get('account_id')==account['id'])
    path='/api/calendar/view/'+selected['id']+'/events'
    query={'start':'2026-10-01','end':'2026-11-01','timezone':'UTC'}
    owner.get(path,params=query).raise_for_status()
    expected=owner.get(path,params=query);expected.raise_for_status()
    with connection(user['id']) as db:
        original_cache=db.execute('SELECT sha256,config_cipher FROM calendar_external_ranges WHERE collection_id=%s',(selected['id'],)).fetchone()
    before=len(peer['data']['requests'])
    actual=rust_server.get(path,headers=auth(owner),params=query)
    assert actual.status_code==200,actual.text
    assert actual.json()==expected.json()
    assert actual.json()['cached'] is True
    assert len(peer['data']['requests'])==before
    fresh=rust_server.get(path,headers=auth(owner),params={**query,'fresh':'true'})
    assert fresh.status_code==200,fresh.text
    assert fresh.json()['items']==expected.json()['items']
    assert fresh.json()['cached'] is False
    assert len(peer['data']['requests'])>before
    check=owner.get(path,params=query);check.raise_for_status()
    assert check.json()['items']==fresh.json()['items'] and check.json()['cached'] is True
    with connection(user['id']) as db:
        saved_cache=db.execute('SELECT sha256,config_cipher FROM calendar_external_ranges WHERE collection_id=%s',(selected['id'],)).fetchone()
        assert saved_cache==original_cache
    with connection(user['id']) as db:
        refs=db.execute('SELECT id,source_path,occurrence FROM calendar_external_refs WHERE collection_id=%s',(selected['id'],)).fetchall()
    assert len(refs)==1 and str(refs[0]['id'])==fresh.json()['items'][0]['id']
    stranger,_=new_account()
    assert rust_server.get(path,headers=auth(stranger),params=query).status_code==404


def test_native_calendar_cache_is_readable_by_the_existing_reader(calendar_account,rust_server):
    owner,user,account,peer=calendar_account
    owner.post('/api/calendar/accounts/'+account['id']+'/sync').raise_for_status()
    selected=next(row for row in owner.get('/api/calendar/overview').json() if row.get('account_id')==account['id'])
    path='/api/calendar/view/'+selected['id']+'/events'
    query={'start':'2026-10-01','end':'2026-11-01','timezone':'UTC'}
    response=rust_server.get(path,headers=auth(owner),params=query)
    assert response.status_code==200,response.text
    assert response.json()['cached'] is False
    before=len(peer['data']['requests'])
    existing=owner.get(path,params=query);existing.raise_for_status()
    assert existing.json()['items']==response.json()['items']
    assert existing.json()['cached'] is True
    assert len(peer['data']['requests'])==before
    with connection(user['id']) as db:
        cache=db.execute('SELECT bytes FROM calendar_external_ranges WHERE collection_id=%s',(selected['id'],)).fetchone()
        assert cache['bytes']>0


def test_calendar_view_does_not_publish_stale_rights(calendar_account,rust_server):
    from concurrent.futures import ThreadPoolExecutor
    owner,_,account,peer=calendar_account
    owner.post('/api/calendar/accounts/'+account['id']+'/sync').raise_for_status()
    selected=next(row for row in owner.get('/api/calendar/overview').json() if row.get('account_id')==account['id'])
    peer['data']['ics']=peer['data']['ics'].replace('RECURRENCE-ID:20261006T100000Z\r\n','')
    peer['data']['blocked']=True
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending=executor.submit(rust_server.get,'/api/calendar/view/'+selected['id']+'/events',headers=auth(owner),params={'start':'2026-10-01','end':'2026-11-01','fresh':'true'})
        assert peer['data']['ready'].wait(2)
        with connection() as db:
            db.execute('UPDATE calendar_external_collections SET writable=false,rights_known=true WHERE id=%s',(selected['id'],))
        peer['data']['release'].set()
        response=pending.result(timeout=3)
    assert response.status_code==409,response.text


def test_concurrent_calendar_reads_do_not_invent_content_revisions(calendar_account,rust_server):
    from concurrent.futures import ThreadPoolExecutor
    owner,user,account,_=calendar_account
    owner.post('/api/calendar/accounts/'+account['id']+'/sync').raise_for_status()
    selected=next(row for row in owner.get('/api/calendar/overview').json() if row.get('account_id')==account['id'])
    with connection(user['id']) as db:
        before=db.execute('SELECT content_revision FROM calendar_external_collections WHERE id=%s',(selected['id'],)).fetchone()['content_revision']
    path='/api/calendar/view/'+selected['id']+'/events'
    query={'start':'2026-10-01','end':'2026-11-01','fresh':'true'}
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending=[pool.submit(rust_server.get,path,headers=auth(owner),params=query) for _ in range(2)]
        results=[p.result(timeout=4) for p in pending]
    assert any(r.status_code==200 for r in results)
    assert all(r.status_code in (200,429) for r in results),[(r.status_code,r.text) for r in results]
    with connection(user['id']) as db:
        after=db.execute('SELECT content_revision FROM calendar_external_collections WHERE id=%s',(selected['id'],)).fetchone()['content_revision']
    assert after==before+1


@pytest.mark.parametrize("table,cached", [
    ("calendar_external_ranges", True),
    ("calendar_external_ranges", False),
    ("calendar_external_refs", True),
])
def test_read_calendar_when_cache_cannot_be_written(calendar_account, rust_server, table, cached):
    from test_full_database import full
    owner, _, account, _ = calendar_account
    owner.post('/api/calendar/accounts/' + account['id'] + '/sync').raise_for_status()
    selected = next(row for row in owner.get('/api/calendar/overview').json() if row.get('account_id') == account['id'])
    path = '/api/calendar/view/' + selected['id'] + '/events'
    params = {'start': '2026-10-01', 'end': '2026-11-01', 'timezone': 'UTC'}
    expected = owner.get(path, params=params).raise_for_status().json()["items"]
    assert expected
    full(table)
    if not cached:
        params["fresh"] = "true"
    response = rust_server.get(path, headers=auth(owner), params=params)
    assert response.status_code == 200, response.text
    assert response.json()["items"] == expected and response.json()["cached"] is cached


def test_one_refused_password_does_not_stop_the_next_try(calendar_account,rust_server):
    owner,_,account,peer=calendar_account
    initial_read(rust_server,owner,account['id'])
    path='/api/calendar/accounts/'+account['id']
    listed=lambda:next(a for a in rust_server.get('/api/calendar/accounts',headers=auth(owner)).json() if a['id']==account['id'])
    peer['data']['status']=401
    assert rust_server.post(path+'/sync',headers=auth(owner)).status_code==424
    assert listed()['sign_in_ended'] is True and listed()['read_check']['state']=='failed'
    del peer['data']['status']
    healed=rust_server.post(path+'/sync',headers=auth(owner))
    assert healed.status_code==200,healed.text
    assert 'sign_in_ended' not in listed() and listed()['read_check']['state']=='ok'
    peer['data']['status']=503
    assert rust_server.post(path+'/sync',headers=auth(owner)).status_code==502
    check=listed()['read_check']
    assert check['reason']=='Der Dienst antwortet gerade nicht.' and check['later'] is True,check


def test_one_calendar_that_answers_with_an_error_says_nothing_about_the_account(calendar_account,rust_server):
    owner,_,account,peer=calendar_account
    initial_read(rust_server,owner,account['id'])
    rust_server.post('/api/calendar/accounts/'+account['id']+'/sync',headers=auth(owner)).raise_for_status()
    selected=next(row for row in owner.get('/api/calendar/overview').json() if row.get('account_id')==account['id'])
    peer['data']['status']=403
    period=rust_server.get('/api/calendar/view/'+selected['id']+'/events',headers=auth(owner),
                           params=dict(start='2026-10-01',end='2026-11-01',timezone='UTC',fresh='true'))
    assert period.status_code!=200 or period.json()['cached'],period.text
    rows=rust_server.get('/api/calendar/accounts',headers=auth(owner)).json()
    assert next(a for a in rows if a['id']==account['id'])['read_check']['state']=='ok'
