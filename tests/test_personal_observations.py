import json
from uuid import uuid4

from server.db import connection
from server.project_watch_external import InboxTask, identity
from server.worker import execute
from test_auth import account
from test_inbox_tasks import inbox_target, create
from test_project_watch import due


def test_selected_inbox_task_uses_real_body_and_current_revision(inbox_target, monkeypatch):
    client, user = account()
    text = 'Die zugesagten Unterlagen fehlen weiterhin.'
    task = create(client, dict(operation_id=str(uuid4()), title='Unterlagen', body=text))
    goal_id = str(uuid4())
    selected = {'kind':'inbox_task', 'task_id':task['id']}
    response = client.put('/api/observations/'+goal_id, json=dict(revision=0, enabled=True,
        title='Offene Zusagen', prompt='Melde offene Zusagen.', source_ids=[selected], quiet_start=0, quiet_end=0))
    assert response.status_code == 200, response.text
    run = due(response.json())[0]
    def respond(row, context, check, progress):
        check()
        assert text in context
        return json.dumps(dict(summary='Unterlagen nachfassen.',findings=[dict(
            key=identity(InboxTask(**selected))+':promise',title='Unterlagen fehlen',detail='Die zugesagten Unterlagen stehen aus.',
            next_step='Die Zusage prüfen.',evidence=[dict(id=task['id'],kind='inbox_task',revision=task['revision'],quote=text)])]))
    monkeypatch.setattr('server.worker.respond', respond)
    execute(run['id'])
    rows = client.get('/api/notifications/feed?view=proactive').json()['items']
    assert rows[0]['evidence'][0]['kind'] == 'inbox_task'
    assert rows[0]['source_current'] is True
    client.patch('/api/inbox/tasks/'+task['id'], json=dict(revision=task['revision'],done=True,trashed=False)).raise_for_status()
    stale = client.get('/api/notifications/'+str(rows[0]['id'])).json()
    assert stale['source_current'] is False and text not in stale['body']


def test_personal_model_proposal_is_reviewed_without_creating_a_goal(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS','false')
    client, user = account()
    note = client.post('/api/documents', json=dict(title='Zusagen',body='Lieferung am Dienstag zugesagt.',ai_allowed=True)).json()
    config = dict(revision=0,enabled=True,title='Meine Zusagen',prompt='Behalte Zusagen im Blick.',source_ids=[note['id']])
    decisions=iter([dict(action='tool',tool='lumen_observation_propose',arguments=dict(configuration=config)),
                    dict(action='answer',text='Der Vorschlag ist bereit.')])
    monkeypatch.setattr('server.worker.respond',lambda *args:json.dumps(next(decisions)))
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
