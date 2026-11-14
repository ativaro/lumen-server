from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools
import json
from uuid import uuid4

from database import connection
from native_worker import execute
from test_auth import account
from test_inbox_tasks import inbox_target as inbox_target, create
from test_project_watch import due
from test_rust_api import rust_server as rust_server


def test_mobile_observation_routes_keep_source_scopes(isolated_database):
    from test_mobile_scopes import paired_mobile
    owner,user,mobile,device=paired_mobile()
    note=owner.post('/api/documents',json=dict(title='Source',body='Private selected text',ai_allowed=True)).json()
    goal_id=str(uuid4())
    body=dict(revision=0,enabled=True,title='My goal',prompt='Notice relevant changes',source_ids=[note['id']],preparation={'note_collection':''})
    saved=mobile.put('/api/observations/'+goal_id,json=body)
    assert saved.status_code==200,saved.text
    assert mobile.get('/api/observations').json()['items'][0]['id']==goal_id
    access='/api/devices/'+device+'/data-access'
    current=owner.get(access).json()
    owner.put(access,json={'areas':['tasks'],'revision':current['revision']}).raise_for_status()
    assert mobile.put('/api/observations/'+goal_id,json={**body,'revision':saved.json()['revision']}).status_code==403
    paused=mobile.put('/api/observations/'+goal_id,json={**body,'enabled':False,'revision':saved.json()['revision']})
    assert paused.status_code==200 and paused.json()['enabled'] is False




def test_personal_model_proposal_is_reviewed_without_creating_a_goal(isolated_database, monkeypatch, tmp_path,rust_server):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS','false')
    client, user = account()
    note = client.post('/api/documents', json=dict(title='Zusagen',body='Lieferung am Dienstag zugesagt.',ai_allowed=True)).json()
    config = dict(revision=0,enabled=True,title='Meine Zusagen',prompt='Behalte Zusagen im Blick.',source_ids=[note['id']])
    decisions=iter([dict(action='tool',tool='lumen_observation_propose',arguments=dict(configuration=config)),
                    dict(action='answer',text='Der Vorschlag ist bereit.')])
    monkeypatch.setattr('native_worker.respond',lambda *args:json.dumps(next(decisions)))
    task=client.post('/api/tasks',json=dict(prompt='Bereite eine persönliche Beobachtung vor.',idempotency_key=str(uuid4()))).json()
    execute(task['id'])
    assert client.get('/api/tasks/'+task['id']).json()['state']=='completed'
    call=next(row for row in client.get('/api/tasks/'+task['id']+'/tools').json() if row['name']=='lumen_observation_propose')
    proposal=client.get('/api/observations/proposals/'+call['id'])
    assert proposal.status_code==200,proposal.text
    assert proposal.json()['configuration']['prompt']==config['prompt'] and proposal.json()['active'] is False
    assert client.get('/api/observations').json()['items']==[]
    client.patch('/api/documents/'+note['id'],json={**note,'ai_allowed':False}).raise_for_status()
    assert client.get('/api/observations/proposals/'+call['id']).status_code==409
