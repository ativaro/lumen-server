from rust_tool_fixture import native_routines as native_routines
from rust_tool_fixture import drive_tools as drive_tools
from test_rust_api import rust_server as rust_server
import json
from uuid import uuid4

from server.task_execution import execute
from server.db import connection
from test_auth import account
from test_calendar_sharing import event_body
from test_projects import collection, save
from test_project_watch import controlled_watch_model, due


def fixture():
    client,user=account()
    project=collection(client)['id']
    root=client.get('/api/projects/'+project).json()['project']
    root=save(client,project,root,goal='Terminänderungen rechtzeitig berücksichtigen.').json()
    calendar=client.post('/api/calendar/local',json=dict(id=str(uuid4()),title='Testkalender')).json()
    url='/api/calendar/local/'+calendar['id']
    event=client.post(url+'/events',json=event_body()).json()
    selection=dict(kind='calendar',calendar_id=calendar['id'],start='2026-10-01',end='2026-11-01')
    response=client.put('/api/projects/'+project+'/watch',json=dict(revision=0,project_revision=root['revision'],
        enabled=True,source_ids=[selection],quiet_start=0,quiet_end=0))
    assert response.status_code==200,response.text
    return client,project,url,event,response.json()


def test_calendar_updates_removal_and_archival(isolated_database,monkeypatch):
    client,project,url,event,routine=fixture()
    monkeypatch.setattr('server.task_execution.respond',controlled_watch_model(lambda *a:json.dumps(dict(summary='Kein Handlungsbedarf',findings=[])), attention='Der Termin wurde verschoben.'))
    execute(due(routine)[0]['id'])
    assert len(due(routine))==1
    payload=event_body();payload.update({k:event[k] for k in payload});payload['title']='Termin verschoben'
    response=client.put(url+'/events/'+event['id'],json=payload);response.raise_for_status();updated=response.json()
    def answer(task,context,check,progress):
        check()
        source=next(s for s in json.loads(context)['sources'] if s['kind']=='calendar')
        quote='Termin verschoben' if 'Termin verschoben' in source['body'] else 'Nicht mehr im gewählten Zeitraum vorhanden'
        return json.dumps(dict(summary='Termin prüfen',findings=[dict(key=source['anchor_id']+':schedule',
            title='Terminänderung',detail='Kalenderstand geändert.',next_step='Plan prüfen.',
            evidence=[dict(id=source['id'],kind='calendar',revision=source['revision'],quote=quote)])]))
    monkeypatch.setattr('server.task_execution.respond',controlled_watch_model(answer, attention='Der Termin wurde verschoben.'))
    task=due(routine)[0];execute(task['id'])
    assert client.get('/api/tasks/'+str(task['id'])).json()['state']=='completed'
    assert client.get('/api/projects/'+project+'/suggestions').json()[0]['evidence'][0]['kind']=='calendar'
    assert len(due(routine))==2
    client.delete(url+'/events/'+event['id']+'?revision='+str(updated['revision'])).raise_for_status()
    task=due(routine)[0];execute(task['id'])
    assert client.get('/api/tasks/'+str(task['id'])).json()['state']=='completed'
    client.put(url,json=dict(revision=1,title='Testkalender',archived=True)).raise_for_status()
    due(routine)
    assert not client.get('/api/projects/'+project+'/watch').json()['routine']['enabled']


def test_foreign_calendar_and_invalid_window_rejected(isolated_database):
    client,project,url,event,routine=fixture()
    stranger,_=account()
    other_project=collection(stranger)['id']
    root=stranger.get('/api/projects/'+other_project).json()['project']
    root=save(stranger,other_project,root,goal='Privat').json()
    payload=dict(revision=0,project_revision=root['revision'],enabled=True,source_ids=routine['source_ids'])
    assert stranger.put('/api/projects/'+other_project+'/watch',json=payload).status_code==404
    payload['source_ids'][0]['end']='2027-11-01'
    assert stranger.put('/api/projects/'+other_project+'/watch',json=payload).status_code==422


def test_archived_calendar_cannot_publish_during_model_run(isolated_database,monkeypatch):
    client,project,url,event,routine=fixture()
    def answer(task,context,check,progress):
        assert 'Teamtermin' in context
        client.put(url,json=dict(revision=1,title='Testkalender',archived=True)).raise_for_status()
        check()
        raise AssertionError('Archived calendar remained readable')
    monkeypatch.setattr('server.task_execution.respond',answer)
    task=due(routine)[0];execute(task['id'])
    assert client.get('/api/tasks/'+str(task['id'])).json()['state']=='failed'
    assert client.get('/api/projects/'+project+'/suggestions').json()==[]


def test_duplicate_calendar_intervals_are_not_ambiguous():
    import pytest
    from server.project_watch_external import selections
    source=dict(kind='calendar',calendar_id=str(uuid4()),start='2026-10-01',end='2026-11-01')
    with pytest.raises(RuntimeError,match='je Kalender'):
        selections([source,{**source,'end':'2026-11-02'}])


def test_temporary_calendar_outage_keeps_the_watch_and_recovers(isolated_database, monkeypatch):
    client, project, url, event, routine = fixture()
    contexts = []
    def answer(task, context, check, progress):
        check()
        contexts.append(context)
        return json.dumps({'summary':'Kein Handlungsbedarf', 'findings':[]})
    monkeypatch.setattr('server.task_execution.respond', controlled_watch_model(answer, attention=None))
    initial = due(routine)[0]
    execute(initial['id'])
    with connection() as db:
        db.execute('REVOKE SELECT ON inbox_calendar_events FROM lumen_app')
    try:
        assert [t['id'] for t in due(routine)] == [initial['id']]
    finally:
        with connection() as db:
            db.execute('GRANT SELECT ON inbox_calendar_events TO lumen_app')
    watch = client.get('/api/projects/'+project+'/watch').json()['routine']
    assert watch['enabled'] and 'vorübergehend' in watch['project_error']
    assert len(contexts) == 1
    updated = {key:event[key] for key in event_body()}
    updated.update(title='Termin nach Wiederherstellung', revision=event['revision'])
    client.put(url+'/events/'+event['id'],json=updated).raise_for_status()
    tasks = due(routine)
    assert len(tasks) == 2
    execute(tasks[0]['id'])
    assert client.get('/api/tasks/'+str(tasks[0]['id'])).json()['state'] == 'completed'
    assert len(contexts) == 2 and updated['title'] in contexts[-1]
    assert not client.get('/api/projects/'+project+'/watch').json()['routine']['project_error']
