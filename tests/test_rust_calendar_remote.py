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


@pytest.mark.parametrize('kind',['fixed','north','south','rdate','history','until'])
def test_embedded_timezone_matches_calendar_oracle(calendar_account,rust_server,kind):
    from icalendar import Calendar
    from server.calendar_dav import event_fields
    owner,_,account,peer=calendar_account
    zone='Lumen/Test/'+kind
    def block(name,start,before,after,extra=''):
        return f'BEGIN:{name}\r\nDTSTART:{start}\r\nTZOFFSETFROM:{before}\r\nTZOFFSETTO:{after}\r\n{extra}END:{name}\r\n'
    if kind=='fixed':
        rules=block('STANDARD','19700101T000000','+0545','+0545')
    elif kind=='south':
        rules=block('STANDARD','19700405T030000','+1100','+1000','RRULE:FREQ=YEARLY;BYMONTH=4;BYDAY=1SU\r\n')+block('DAYLIGHT','19701004T020000','+1000','+1100','RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=1SU\r\n')
    elif kind=='rdate':
        rules=block('STANDARD','20200101T000000','+0100','+0100')+block('DAYLIGHT','20260329T020000','+0100','+0200','RDATE:20270328T020000,20280326T020000\r\n')+block('STANDARD','20261025T030000','+0200','+0100')
    elif kind=='history':
        rules=block('STANDARD','19700101T000000','+0100','+0100')+block('STANDARD','20250101T000000','+0100','+0300')
    else:
        until=';UNTIL=20260329T010000Z' if kind=='until' else ''
        rules=block('STANDARD','19701025T030000','+0200','+0100','RRULE:FREQ=YEARLY;BYMONTH=10;BYDAY=-1SU\r\n')+block('DAYLIGHT','19700329T020000','+0100','+0200',f'RRULE:FREQ=YEARLY;BYMONTH=3;BYDAY=-1SU{until}\r\n')
    appointments=''.join(f'BEGIN:VEVENT\r\nUID:{day}\r\nDTSTART;TZID={zone}:{day}T120000\r\nDURATION:PT1H\r\nEND:VEVENT\r\n' for day in ['20260328','20260330','20261004','20261026'])
    raw=f'BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VTIMEZONE\r\nTZID:{zone}\r\n{rules}END:VTIMEZONE\r\n{appointments}END:VCALENDAR\r\n'
    peer['data']['ics']=raw
    expected=[event_fields(e) for e in Calendar.from_ical(raw).walk('VEVENT')]
    if kind=='until':
        # RFC 5545 3.3.10: VTIMEZONE UNTIL is inclusive UTC, not the local wall clock.
        # The old parser drops the last +01:00 -> +02:00 transition at exactly UNTIL.
        for event in expected[1:3]:
            for key in ('start','end'):
                assert event[key].endswith('+01:00')
                event[key]=event[key][:-6]+'+02:00'
    response=rust_server.get('/api/calendar/accounts/'+account['id']+'/events',headers=auth(owner),params={'calendar':'/cal/','start':'2026-10-01','end':'2026-11-01'})
    assert response.status_code==200,response.text
    assert [{k:v for k,v in e.items() if k not in ('path','etag')} for e in response.json()]==expected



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


def test_caldav_resource_rejects_multiple_calendar_roots(calendar_account,rust_server):
    owner,_,account,peer=calendar_account
    peer['data']['ics']*=2
    response=rust_server.get('/api/calendar/accounts/'+account['id']+'/events',headers=auth(owner),params={'calendar':'/cal/','start':'2026-10-01','end':'2026-11-01'})
    assert response.status_code==502,response.text


def test_window_near_maximum_year_still_reaches_provider(calendar_account,rust_server):
    owner,_,account,_=calendar_account
    reply=rust_server.get('/api/calendar/accounts/'+account['id']+'/events',headers=auth(owner),params={'calendar':'/cal/','start':'9999-12-01','end':'9999-12-02'})
    assert reply.status_code==200,reply.text


@pytest.mark.parametrize('collection_view',[False,True])
def test_code_caldav_event_proof_reads_original_and_rejects_change(calendar_account,rust_server,collection_view):
    import json
    from datetime import datetime,timedelta,timezone
    from server import service_access
    from test_code_block_v3 import node,plan
    from test_code_runtime_v3 import entry,start,advance
    owner,user,account,peer=calendar_account
    origin='https://192.0.2.71'
    with connection() as db:
        db.execute("INSERT INTO service_origins(origin,approved_by,purpose) VALUES(%s,%s,'service')",(origin,user['id']))
    service=owner.post('/api/services/mcp',json={'id':str(uuid4()),'revision':0,'title':'Code calendar gate','url':origin+'/mcp','headers':{},'allow_tools':True})
    service.raise_for_status();service=service.json()
    day=(datetime.now(timezone.utc)+timedelta(days=1)).date()
    peer['data']['ics']=peer['data']['ics'].replace('20261006',day.strftime('%Y%m%d'))
    trigger={'kind':'calendar','account_id':account['id'],'calendar':'/cal/','event':'upcoming','minutes':0,'sample':{'uid':'fixture','start':day.isoformat()+'T10:00:00+00:00'}}
    if collection_view:
        owner.post('/api/calendar/accounts/'+account['id']+'/sync').raise_for_status()
        selected=next(row for row in owner.get('/api/calendar/overview').json() if row.get('account_id')==account['id'])
        view=owner.get('/api/calendar/view/'+selected['id']+'/events',params={'start':day.isoformat(),'end':(day+timedelta(days=1)).isoformat(),'timezone':'UTC'})
        view.raise_for_status();sample=view.json()['items'][0]
        trigger={'kind':'calendar','calendar_id':selected['id'],'event':'upcoming','minutes':0,'timezone':'UTC','sample':{'uid':sample['id'],'start':sample['start']}}
    source={'kind':'calendar','trigger':trigger}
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
