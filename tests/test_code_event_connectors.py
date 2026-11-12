"""Real owned connector/API boundaries; network responses are synthetic fixtures."""
import copy
from datetime import datetime,timedelta,timezone
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from server.app import app
from server.db import connection
from server.data_ownership import DataOwner
from server import calendar_dav,inbox
from test_auth import account
from test_code_block_v3 import node,plan
from test_code_runtime_v3 import entry,start,advance
from code_fixtures import credential

pytestmark=pytest.mark.usefixtures('isolated_database')


def calendar_case(monkeypatch,tmp_path):
    monkeypatch.setenv('LUMEN_SERVICE_KEY_FILE',str(tmp_path/'calendar-key'))
    client,user=account()
    with connection() as db:db.execute('UPDATE users SET admin=true WHERE id=%s',(user['id'],))
    monkeypatch.setattr(inbox,'resolve',lambda _: '192.0.2.1')
    target=client.post('/api/inbox/targets',json=dict(host=uuid4().hex+'.test',port=443,protocol='caldav')).json()
    identity=str(uuid4())
    created=client.post('/api/calendar/accounts',json=dict(id=identity,title='Selected calendar',target_id=target['id'],path='/dav',username='fixture',password='synthetic-calendar-only',store_credentials=True))
    assert created.status_code==200,created.text
    now=datetime.now(timezone.utc)
    rows=[dict(uid='meeting',title='Original calendar title',description='Selected private event body',start=(now+timedelta(minutes=1)).isoformat(),end=(now+timedelta(hours=1)).isoformat(),path='/cal/meeting.ics',etag='"revision-one"')]
    monkeypatch.setattr(calendar_dav,'events',lambda *args:copy.deepcopy(rows))
    monkeypatch.setattr(calendar_dav,'collections',lambda *args:[dict(path='/cal/',name='Selected')])
    source=dict(kind='calendar',text='',trigger=dict(kind='calendar',account_id=identity,calendar='/cal/',event='upcoming',minutes=0,sample=dict(uid='meeting',start=rows[0]['start'])))
    return client,user,source,rows,now


def local_calendar(client):
    """A real Lumen calendar event, read by the same native view as live runs."""
    from test_calendar_sharing import event_body
    chosen=client.post('/api/calendar/local',json={'id':str(uuid4()),'title':'Selected calendar'}).json()
    stamp=(datetime.now(timezone.utc)+timedelta(days=1)).replace(microsecond=0)
    body={**event_body(),'title':'Original calendar title','description':'Selected private event body','start':stamp.isoformat(),'end':(stamp+timedelta(minutes=30)).isoformat()}
    events='/api/calendar/local/'+chosen['id']+'/events'
    event=client.post(events,json=body);assert event.status_code==200,event.text
    view=client.get('/api/calendar/view/'+chosen['id']+'/events',params={'start':stamp.date().isoformat(),'end':(stamp+timedelta(days=1)).date().isoformat(),'timezone':'UTC'}).json()['items'][0]
    source=dict(kind='calendar',text='',trigger=dict(kind='calendar',calendar_id=chosen['id'],timezone='UTC',sample=dict(uid=view['id'],start=view['start'])))
    return source,events+'/'+event.json()['id'],event.json(),body


@pytest.mark.parametrize('change',['edit','delete'])
def test_calendar_waiting_decision_fences_changed_or_deleted_source(change):
    client,user=account();source,path,event,body=local_calendar(client)
    item=entry(client,plan(source,node('approval'),node('save_note','Calendar exact')))
    url,run,_=start(client,item)
    run=advance(client,url,run);assert run['value']['context']['text'].startswith('Original calendar title')
    run=advance(client,url,run);assert run['state']=='waiting_approval'
    if change=='edit':assert client.put(path,json={**body,'revision':event['revision'],'description':'A different body'}).status_code==200
    else:assert client.delete(path,params={'revision':event['revision']}).status_code==200
    shown=client.get(url).json()[0];assert shown['value']['redacted']
    run=advance(client,url,run,'approve');assert run['state']=='failed',run
    with connection(user['id']) as db:assert not db.execute("SELECT 1 FROM documents WHERE title='Calendar exact'").fetchone()


def test_other_own_mobile_needs_inbox_to_read_remote_run():
    owner,user=account();source,_,_,_=local_calendar(owner)
    first,_,_=credential((owner,user),'mobile',['code','tasks','inbox','notes'])
    second,_,_=credential((owner,user),'mobile',['code','tasks'])
    item=entry(first,plan(source,node('approval'),node('save_note','Mobile calendar')))
    url,run,_=start(first,item);run=advance(first,url,run)
    assert 'Selected private event body' in first.get(url).text
    denied=second.get(url);assert denied.status_code==200,denied.text
    assert denied.json()[0]['value']['redacted']
    assert 'Selected private event body' not in denied.text and 'remote_input' not in denied.text
    run=advance(first,url,run);assert run['state']=='waiting_approval'
    assert second.post(url+'/'+run['id'],json=dict(revision=run['revision'],action='approve')).status_code==403
    assert first.get(url).json()[0]['state']=='waiting_approval'


def test_current_project_reader_and_approver_need_projects_in_addition_to_origin_grant():
    from test_projects import collection
    owner,user=account();project=collection(owner)
    private='Private project source marker'
    updated=owner.put('/api/project-collections/'+project['id'],json=dict(revision=project['revision'],title=project['title'],notes=private,archived=False)).json()
    first,_,_=credential((owner,user),'mobile',['code','tasks','projects','notes'])
    second,_,_=credential((owner,user),'mobile',['code','tasks','notes'])
    source=dict(kind='project',project_id=project['id'],revision=updated['revision'])
    item=entry(first,plan(source,node('approval'),node('save_note','Project reader guard')))
    url,run,_=start(first,item);run=advance(first,url,run);run=advance(first,url,run)
    assert run['state']=='waiting_approval' and private in first.get(url).text
    denied=second.get(url);assert denied.status_code==200 and denied.json()[0]['value']['redacted']
    assert private not in denied.text
    assert second.post(url+'/'+run['id'],json=dict(revision=run['revision'],action='approve')).status_code==403
    assert first.get(url).json()[0]['state']=='waiting_approval'


def test_calendar_background_pool_drives_real_due_event_and_later_decision():
    from code_clock import tick as clock
    from test_code_triggers_v3 import enable,due
    owner,user=account();source,_,event,_=local_calendar(owner)
    source['trigger'].update(event='upcoming',minutes=0);rows=[dict(start=event['start'])]
    item=entry(owner,plan(source,node('approval'),node('save_note','Actual due calendar')))
    url,test,_=start(owner,item,True)
    test=advance(owner,url,test);test=advance(owner,url,test);test=advance(owner,url,test,'approve');test=advance(owner,url,test)
    assert test['state']=='completed' and enable(owner,item).status_code==200
    now=datetime.fromisoformat(rows[0]['start'])+timedelta(seconds=1);due(item,now)
    def tick(offset):
        # The calendar read runs beside the one native clock; execution stays in the saved runner.
        clock(now+timedelta(seconds=offset))
    for offset in range(4):tick(offset)
    live=next(r for r in owner.get(url).json() if not r['testing'])
    assert live['state']=='waiting_approval' and live['value']['context']['subject']=='Original calendar title'
    live=advance(owner,url,live,'approve');tick(5);tick(6)
    with connection(user['id']) as db:
        assert db.execute("SELECT count(*) n FROM documents WHERE title='Actual due calendar'").fetchone()['n']==1
    tick(16);tick(17)
    assert len([r for r in owner.get(url).json() if not r['testing']])==1


def test_service_ingress_is_authenticated_revision_bound_and_replay_safe(monkeypatch,tmp_path):
    from test_service_access import setup_service
    monkeypatch.setenv('LUMEN_SERVICE_KEY_FILE',str(tmp_path/'service-key'))
    owner,user,cfg=setup_service(monkeypatch,always=True)
    source=owner.get('/api/services').json()[0]
    setup=owner.post('/api/code-library/service-inputs/'+cfg['id'],json=dict(revision=source['revision']))
    assert setup.status_code==200,setup.text
    proof=setup.json();remote=TestClient(app)
    payload=dict(id='event-1',event='backup.failed',text='Authenticated selected body')
    assert remote.post(proof['path'],json=payload).status_code==403
    headers={'Authorization':'Bearer '+proof['token']}
    first=remote.post(proof['path'],json=payload,headers=headers)
    assert first.status_code==200,first.text
    replay=remote.post(proof['path'],json=payload,headers=headers)
    assert replay.status_code==200 and replay.json()['duplicate']
    assert remote.post(proof['path'],json={**payload,'text':'Different'},headers=headers).status_code==409
    selected=dict(kind='text',text='',trigger=dict(kind='service',service_id=cfg['id'],revision=source['revision'],event='backup.failed',sample_id=first.json()['id']))
    item=entry(owner,plan(selected,node('approval'),node('save_note','Service exact')))
    url,run,_=start(owner,item);run=advance(owner,url,run);run=advance(owner,url,run)
    assert run['state']=='waiting_approval'
    second,_,_=credential((owner,user),'mobile',['code','tasks'])
    denied=second.get(url)
    assert denied.status_code==200 and denied.json()[0]['value']['redacted']
    assert payload['text'] not in denied.text
    assert second.post(url+'/'+run['id'],json=dict(revision=run['revision'],action='approve')).status_code==403
    # Current dedupe IDs cannot be deleted and replayed. Rotation retires the old
    # epoch while retaining samples bound to saved plans/open runs.
    cleared=owner.request('DELETE','/api/code-library/service-inputs/'+cfg['id']+'/events',json=dict(revision=source['revision'],confirm_discard_history=True))
    assert cleared.status_code==200 and cleared.json()['removed']==0
    again=remote.post(proof['path'],json=payload,headers=headers)
    assert again.json()['duplicate']
    rotated=owner.post('/api/code-library/service-inputs/'+cfg['id'],json=dict(revision=source['revision']))
    assert rotated.status_code==200
    assert remote.post(proof['path'],json={**payload,'id':'event-2'},headers=headers).status_code==401
    accepted=remote.post(rotated.json()['path'],json=payload,headers={'Authorization':'Bearer '+rotated.json()['token']})
    assert accepted.status_code==200 and not accepted.json()['duplicate'] and accepted.json()['id']!=first.json()['id']
    assert advance(owner,url,run,'approve')['state']=='failed'
    with connection(user['id']) as db:assert not db.execute("SELECT 1 FROM documents WHERE title='Service exact'").fetchone()


def test_later_condition_is_unknown_without_running_its_ai():
    client,_=account()
    item=entry(client,plan(dict(kind='text',text='hello'),node('ai','Derive a result'),node('condition',dict(field='result',op='contains',value='x')),node('notify')))
    response=client.post('/api/code-library/'+item['id']+'/event-test',json=dict(revision=1,mode='explain'))
    assert response.status_code==200,response.text
    result=response.json();assert result['matched'] is None and result['requires_full_test']
    assert result['trace'][-1]['pending'] and not result['qualified']


def test_catalog_and_folder_picker_never_reveal_photos_without_current_source_grant(monkeypatch,tmp_path):
    from test_photos import upload
    from test_code_folder_triggers import folder
    from code_fixtures import grant_native
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    owner,user=account()
    visible=owner.post('/api/files',files={'file':('Visible drive.txt',b'Drive','text/plain')}).json()
    photo=upload(owner,DataOwner(user['id']),'Private photo fixture.png')
    regular=folder(owner,'Visible folder')
    with connection(user['id']) as db:
        photo_folder=str(db.execute('SELECT folder_id FROM files WHERE id=%s',(photo['id'],)).fetchone()['folder_id'])
    mobile,profile,_=credential((owner,user),'mobile',['code','tasks','artifacts','drive'])
    for path in ('/api/code-library/event-catalog','/api/code-library/event-sources?category=file'):
        result=mobile.get(path);assert result.status_code==200,result.text
        assert visible['id'] in result.text
        assert photo['id'] not in result.text and 'Private photo fixture' not in result.text and photo_folder not in result.text
    picker=mobile.get('/api/code-library/event-sources',params=dict(category='file',folder_id=photo_folder))
    assert picker.status_code==404
    grant_native(owner,profile['device_id'],['code','tasks','artifacts','drive','photos'])
    assert photo['id'] in mobile.get('/api/code-library/event-catalog').text
    grant_native(owner,profile['device_id'],['code','tasks'])
    result=mobile.get('/api/code-library/event-sources?category=file')
    assert result.status_code==403 and regular['id'] not in result.text


def test_notes_created_uses_project_scope_and_late_link_but_never_grants_private_source():
    from code_clock import tick
    from test_code_triggers_v3 import test_saved,enable,due
    from test_projects import collection
    from fastapi import HTTPException
    owner,user=account();project=collection(owner)
    sample=owner.post('/api/documents',json=dict(title='Selected example',body='Allowed',ai_allowed=True)).json()
    linked=owner.post('/api/project-collections/'+project['id']+'/links',json=dict(revision=1,kind='note',resource_id=sample['id']))
    assert linked.status_code==200,linked.text
    source=dict(kind='file',ref=dict(kind='note',id=sample['id'],revision=1,mode='reference'),trigger=dict(kind='note',event='created',project_id=project['id']))
    item=entry(owner,plan(source,node('notify')));test_saved(owner,item);assert enable(owner,item).status_code==200
    def live():
        with connection(user['id']) as db:
            return db.execute("SELECT value FROM code_block_runs WHERE entry_id=%s AND NOT testing ORDER BY created",(item['id'],)).fetchall()
    now=datetime.now(timezone.utc)
    note=owner.post('/api/documents',json=dict(title='Created before linking',body='Real new note',ai_allowed=True)).json()
    due(item,now);tick(now);assert not live()
    linked=owner.post('/api/project-collections/'+project['id']+'/links',json=dict(revision=2,kind='note',resource_id=note['id']))
    assert linked.status_code==200,linked.text
    due(item,now);tick(now);runs=live()
    assert len(runs)==1 and runs[0]['value']['event']['observed']['ref']['id']==note['id']
    assert runs[0]['value']['event']['observed']['key'].endswith(':created')
    for offset in (1,2,3):due(item,now);tick(now+timedelta(seconds=offset))
    assert len(live())==1
    reader,person=account()
    with connection() as db:db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')",(project['id'],person['id']))
    with connection(person['id']) as db:
        with pytest.raises(HTTPException):
            from server.code_block_sources import check
            check(db,plan(source,node('notify')),person)


def test_mobile_note_source_uses_notes_grant_without_unrelated_memory_permission():
    owner,user=account()
    note=owner.post('/api/documents',json=dict(title='Native Notes source',body='Selected note',ai_allowed=True)).json()
    phone,_,_=credential((owner,user),'mobile',['code','tasks','notes'])
    source=dict(kind='file',ref=dict(kind='note',id=note['id'],revision=1,mode='reference'),trigger=dict(kind='note',event='changed'))
    item=entry(phone,plan(source,node('approval'),node('save_note','Native Notes output')))
    url,run,_=start(phone,item);run=advance(phone,url,run)
    assert run['value']['context']['text']=='Selected note'
    run=advance(phone,url,run);assert run['state']=='waiting_approval'


def test_service_backpressure_recovers_by_explicit_epoch_rotation_and_prunes_only_unpinned_history(monkeypatch,tmp_path):
    from test_service_access import setup_service
    monkeypatch.setenv('LUMEN_SERVICE_KEY_FILE',str(tmp_path/'quota-key'))
    owner,user,cfg=setup_service(monkeypatch,always=True)
    service=owner.get('/api/services').json()[0]
    before=owner.get('/api/code-library/event-catalog').json()
    assert next(c for c in before['categories'] if c['id']=='service')['sources'][0]['requires_setup']
    setup=owner.post('/api/code-library/service-inputs/'+cfg['id'],json=dict(revision=service['revision'])).json()
    with connection(user['id']) as db:
        db.execute('''INSERT INTO code_service_events(id,service_id,owner_id,service_revision,input_revision,external_id,event,payload)
            SELECT gen_random_uuid(),%s,%s,%s,1,'quota-'||n,'fixture','{"text":"Synthetic quota content"}'::jsonb
            FROM generate_series(1,5000) n''',(cfg['id'],user['id'],service['revision']))
    remote=TestClient(app);headers={'Authorization':'Bearer '+setup['token']}
    assert remote.post(setup['path'],json=dict(id='beyond-quota',event='fixture',text='New'),headers=headers).status_code==429
    sources=owner.get('/api/code-library/event-sources',params=dict(category='service',account_id=cfg['id'])).json()
    selected=sources['items'][0]['config'];item=entry(owner,plan(selected,node('notify')))
    rotated=owner.post('/api/code-library/service-inputs/'+cfg['id'],json=dict(revision=service['revision'])).json()
    with connection(user['id']) as db:
        rows=db.execute('SELECT id,input_revision FROM code_service_events').fetchall()
        assert len(rows)==5000 and all(row['input_revision']==1 for row in rows)
    # Rotation never silently removes queued data. Only the explicit, confirmed
    # clear action may remove retired history, while preserving the saved sample.
    path='/api/code-library/service-inputs/'+cfg['id']+'/events'
    assert owner.request('DELETE',path,json=dict(revision=service['revision'])).status_code==422
    assert owner.request('DELETE',path,json=dict(revision=service['revision'],confirm_discard_history=False)).status_code==422
    cleared=owner.request('DELETE',path,json=dict(revision=service['revision'],confirm_discard_history=True))
    assert cleared.status_code==200 and cleared.json()['removed']==4999,cleared.text
    with connection(user['id']) as db:
        remaining=db.execute('SELECT id FROM code_service_events').fetchall()
        assert len(remaining)==1 and str(remaining[0]['id'])==selected['trigger']['sample_id']
    assert remote.post(setup['path'],json=dict(id='old',text='Old'),headers=headers).status_code==401
    accepted=remote.post(rotated['path'],json=dict(id='beyond-quota',event='fixture',text='New'),headers={'Authorization':'Bearer '+rotated['token']})
    assert accepted.status_code==200,accepted.text
    response=owner.post('/api/code-library/'+item['id']+'/event-test',json=dict(revision=1))
    assert response.status_code==404  # saved retired sample is retained, never silently rebound
    picker=owner.get('/api/code-library/event-sources',params=dict(category='service',account_id=cfg['id'])).json()
    assert len(picker['items'])==1 and picker['items'][0]['id']==accepted.json()['id']


def test_service_worker_runs_real_authenticated_events_and_rotation_retains_unprocessed_queue(monkeypatch,tmp_path):
    from test_service_access import setup_service
    from test_code_triggers_v3 import enable,due,tick
    monkeypatch.setenv('LUMEN_SERVICE_KEY_FILE',str(tmp_path/'worker-service-key'))
    owner,user,cfg=setup_service(monkeypatch,always=True);service=owner.get('/api/services').json()[0]
    setup=owner.post('/api/code-library/service-inputs/'+cfg['id'],json=dict(revision=service['revision'])).json()
    remote=TestClient(app);headers={'Authorization':'Bearer '+setup['token']}
    def send(identity,event='ready',text='Authenticated body'):
        result=remote.post(setup['path'],headers=headers,json=dict(id=identity,event=event,text=text))
        assert result.status_code==200,result.text
        return result.json()
    sample=send('selected-sample')
    source=dict(kind='text',text='',trigger=dict(kind='service',service_id=cfg['id'],revision=service['revision'],event='ready',sample_id=sample['id']))
    item=entry(owner,plan(source,node('approval'),node('save_note','From selected service')))
    url,test,_=start(owner,item,True)
    test=advance(owner,url,test);test=advance(owner,url,test);test=advance(owner,url,test,'approve');test=advance(owner,url,test)
    assert test['state']=='completed' and enable(owner,item).status_code==200
    send('ignored','other','Ignored event kind');real=send('new-actual',text='Actual later service result')
    now=datetime.now(timezone.utc);due(item,now)
    for offset in range(4):tick(now+timedelta(seconds=offset))
    live=next(r for r in owner.get(url).json() if not r['testing'])
    assert live['state']=='waiting_approval' and live['value']['context']['text']=='Actual later service result'
    assert live['value']['event']['observed']['sample_id']==real['id']
    live=advance(owner,url,live,'approve');tick(now+timedelta(seconds=5))
    with connection(user['id']) as db:
        assert db.execute("SELECT body FROM documents WHERE title='From selected service'").fetchone()['body']=='Actual later service result'
    send('pending-one');send('pending-two')
    rotated=owner.post('/api/code-library/service-inputs/'+cfg['id'],json=dict(revision=service['revision']))
    assert rotated.status_code==200,rotated.text
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) n FROM code_service_events').fetchone()['n']==5
    path='/api/code-library/service-inputs/'+cfg['id']+'/events'
    body=dict(revision=service['revision'],confirm_discard_history=True)
    assert owner.request('DELETE',path,json=body).status_code==409
    assert enable(owner,item,False).status_code==200
    cleared=owner.request('DELETE',path,json=body)
    assert cleared.status_code==200 and cleared.json()['removed']==4,cleared.text
