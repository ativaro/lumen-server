"""Code event authority uses real saved examples and native source readers."""
import json
from datetime import datetime,timedelta,timezone
from uuid import uuid4
import pytest
from server.db import connection
from server import service_access
from test_auth import account
from test_rust_api import rust_server as rust_server, auth
from test_code_block_v3 import node,plan
from test_code_runtime_v3 import entry,start,advance
from test_calendar_sharing import event_body


@pytest.fixture(autouse=True)
def isolated_case(isolated_database):
    yield


@pytest.fixture
def event_account(monkeypatch,tmp_path):
    monkeypatch.setenv('LUMEN_SERVICE_KEY_FILE',str(tmp_path/'key'))
    origin='https://192.0.2.71'
    monkeypatch.setenv('LUMEN_SERVICE_ORIGINS',origin)
    owner,user=account()
    with connection() as db:
        db.execute("INSERT INTO service_origins(origin,approved_by,purpose) VALUES(%s,%s,'service')",(origin,user['id']))
    service=owner.post('/api/services/mcp',json={'id':str(uuid4()),'revision':0,'title':'Synthetic task service','url':origin+'/mcp','headers':{},'allow_tools':True})
    service.raise_for_status()
    return owner,user,service.json()


@pytest.mark.parametrize("repeat,zone,change",[("none","UTC","edit"),("weekly","Europe/Zurich","delete"),("none","Asia/Kolkata","edit")])
def test_calendar_event_proof_accepts_current_example_and_rejects_change(event_account,rust_server,repeat,zone,change):
    owner,user,service=event_account
    cal=owner.post('/api/calendar/local',json={'id':str(uuid4()),'title':'Event source'}).json()
    stamp=(datetime.now(timezone.utc)+timedelta(days=1)).replace(hour=15,minute=0,second=0,microsecond=0)
    body={**event_body(),"start":stamp.isoformat(),"end":(stamp+timedelta(minutes=30)).isoformat(),"repeat":repeat,"timezone":zone}
    path='/api/calendar/local/'+cal['id']+'/events'
    event=owner.post(path,json=body);event.raise_for_status();event=event.json()
    view=owner.get('/api/calendar/view/'+cal['id']+'/events',params={'start':stamp.date().isoformat(),'end':(stamp+timedelta(days=2)).date().isoformat(),'timezone':zone})
    view.raise_for_status()
    native_view=rust_server.get('/api/calendar/view/'+cal['id']+'/events',headers=auth(owner),params={'start':stamp.date().isoformat(),'end':(stamp+timedelta(days=2)).date().isoformat(),'timezone':zone})
    assert native_view.status_code==200,native_view.text
    assert native_view.json()==view.json()
    sample=view.json()['items'][0]
    source={'kind':'calendar','trigger':{'kind':'calendar','calendar_id':cal['id'],'event':'upcoming','minutes':0,'timezone':zone,'sample':{'uid':sample['id'],'start':sample['start']}}}
    item=entry(owner,plan(source,node('agent','Use the current appointment.')))
    url,run,_=start(owner,item,False)
    run=advance(owner,url,run);run=advance(owner,url,run)
    identity=run['value']['steps'][1]['task_id']
    with connection(user['id']) as db:
        task=db.execute("UPDATE tasks SET state='running',generation=1,lease_until=now()+interval '2 minutes' WHERE id=%s RETURNING *",(identity,)).fetchone()
        from server.remote_mcp import authority
        authority(db,task)
    ticket=service_access.service_cipher().encrypt(json.dumps({'purpose':'remote-mcp','user_id':str(user['id']),'task_id':identity,'generation':1,'connection_id':service['id'],'revision':service['revision']}).encode()).decode()
    headers={'Authorization':'Bearer '+ticket}
    url='/api/internal/remote-mcp/'+service['id']
    from server.code_event_sources import calendar_rows
    original=calendar_rows(source['trigger'],user,datetime.now(timezone.utc))
    lower=datetime.now(timezone.utc).date()-timedelta(days=1)
    native=rust_server.get(path,headers=auth(owner),params={'start':lower.isoformat(),'end':(lower+timedelta(days=90)).isoformat(),'timezone':zone})
    native.raise_for_status()
    value=native.json()['items'][0]
    value.update(uid=value['id'],path=value['id'],etag=str(value['revision']))
    for key in ('created','updated'):
        value[key]=value[key].replace('T',' ',1)
    assert value==json.loads(json.dumps(original[0],default=str))
    response=rust_server.head(url,headers=headers)
    assert response.status_code==204,response.status_code
    with connection(user['id']) as db:
        db.execute("UPDATE code_block_runs SET value=jsonb_set(value,'{remote_proof}','null') WHERE id=%s",(run['id'],))
    assert rust_server.head(url,headers=headers).status_code==409
    with connection(user['id']) as db:
        from psycopg.types.json import Jsonb
        db.execute("UPDATE code_block_runs SET value=jsonb_set(value,'{remote_proof}',%s) WHERE id=%s",(Jsonb(run['value']['remote_proof']),run['id']))
    changed=owner.delete(path+'/'+event['id'],params={'revision':event['revision']}) if change=='delete' else owner.put(path+'/'+event['id'],json={**body,'revision':event['revision'],'description':'The source appointment changed.'})
    changed.raise_for_status()
    assert rust_server.head(url,headers=headers).status_code==409
