from rust_tool_fixture import native_routines as native_routines, drive_tools as drive_tools
import json
import pytest
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from test_auth import account
from test_projects import save, collection
from test_rust_api import rust_server as rust_server
from server.db import connection
from native_worker import routine_tick as tick
from server.task_execution import execute
from native_worker import recover_expired
def setup_watch(owner=None):
    client, user = account()
    space = collection(owner or client)["id"]
    if owner is not None:
        with connection() as db:
            db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'editor')",(space,user["id"]))
    project = client.get(f"/api/projects/{space}").json()["project"]
    project = save(client, space, project, goal="Einbau vor dem Liefertermin vermeiden.").json()
    note = client.post(
        "/api/documents",
        json=dict(
            title="Lieferung",
            body="Lieferung am 20. Oktober.",
            ai_allowed=True,
        ),
    ).json()
    response = client.put(
        f"/api/projects/{space}/watch",
        json=dict(
            revision=0,
            project_revision=project["revision"],
            enabled=True,
            source_ids=[note["id"]],
            quiet_start=0,
            quiet_end=0,
        ),
    )
    assert response.status_code == 200, response.text
    return client, user, space, project, note, response.json()


def due(routine):
    from rust_tool_fixture import finish_routine_jobs
    now = datetime.now(timezone.utc)
    with connection() as db:
        db.execute("UPDATE routines SET next_run=%s WHERE id=%s", (now - timedelta(seconds=1), routine["id"]))
    tick(now)
    finish_routine_jobs(routine['id'])
    with connection() as db:
        return db.execute(
            "SELECT * FROM tasks WHERE routine_id=%s ORDER BY created DESC", (routine["id"],)
        ).fetchall()


def controlled_watch_model(reply, *, attention):
    """Supply the declared decision for these fixtures when the worker asks about a change."""
    def respond(task, *args):
        raw = reply(task, *args)
        if task.get('_structured_schema', {}).get('title') != 'ChangeReview':
            return raw
        value = json.loads(raw)
        value.update(new_attention_reason=attention if value['findings'] else None,
                     new_preparation_reason=None)
        return json.dumps(value)
    return respond


def output(note):
    return json.dumps(
        dict(
            summary="Termin prüfen.",
            findings=[
                dict(
                    key=str(note["id"]) + ":delivery",
                    title="Einbau nach Lieferung planen",
                    detail="Der Liefertermin betrifft das Projektziel.",
                    next_step="Einbautermin mit der Lieferung abstimmen.",
                    evidence=[dict(id=str(note["id"]), revision=note["revision"], quote=note["body"])],
                )
            ],
        )
    )


def test_watch_notification_hides_revoked_sources_on_every_read(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    client, user, project_id, _, note, routine = setup_watch()
    task = due(routine)[0]
    monkeypatch.setattr('server.task_execution.respond', lambda *args: output(note))
    execute(task['id'])
    rows = client.get('/api/notifications/feed?view=proactive&limit=5').json()['items']
    assert len(rows) == 1
    notice = rows[0]
    assert notice['origin'] == {'kind': 'project', 'id': project_id}
    assert notice['evidence'][0]['quote'] == note['body']
    client.patch('/api/documents/'+note['id'], json={**note, 'ai_allowed': False}).raise_for_status()
    identity = notice['id']
    for path in ['/api/notifications/feed?view=proactive', '/api/notifications']:
        row = next(item for item in client.get(path).json()['items'] if item['id'] == identity)
        assert row['source_current'] is False
        assert row['evidence'] == [] and row['origin'] == {} and row['task_id'] is None
        assert note['body'] not in row['body']
        assert 'Einbau nach Lieferung' not in row['title']
    row = client.get(f'/api/notifications/{identity}').json()
    assert row['source_current'] is False
    assert client.get(f'/api/notifications/{identity}/context').status_code == 409
    row = client.post(f'/api/notifications/{identity}', json={'revision': row['state_revision'], 'resolved': True}).json()
    assert row['source_current'] is False and row['resolved']
    assert client.post(f'/api/notifications/{identity}', json={'revision': row['state_revision'], 'resolved': False}).status_code == 409


def test_today_feedback_reaches_next_observation_and_project(isolated_database,monkeypatch,tmp_path):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    client,user,project,_,note,routine=setup_watch()
    monkeypatch.setattr('server.task_execution.respond',controlled_watch_model(lambda *args:output(note), attention=None))
    execute(due(routine)[0]['id'])
    notice=client.get('/api/notifications/feed?view=proactive').json()['items'][0]
    response=client.post('/api/notifications/'+str(notice['id']),json=dict(revision=notice['state_revision'],resolved=True))
    response.raise_for_status()
    assert client.get(f'/api/projects/{project}/suggestions').json()[0]['feedback']=='done'
    client.patch('/api/documents/'+note['id'],json={**note,'body':'Die Lieferung verschiebt sich.'}).raise_for_status()
    seen=[]
    def respond(task,context,check,progress):
        state=json.loads(context)['previous_feedback'];seen.extend(state)
        return json.dumps(dict(summary='Keine erneute Vorbereitung nötig.',findings=[]))
    monkeypatch.setattr('server.task_execution.respond',controlled_watch_model(respond, attention=None))
    execute(due(routine)[0]['id'])
    assert seen[0]['feedback']=='done'


def test_today_refreshes_existing_finding_and_resolves_disappeared_condition(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    client, user, project, _, note, routine = setup_watch()
    monkeypatch.setattr('server.task_execution.respond', controlled_watch_model(lambda *args: output(note), attention='Die Lieferung erfordert erneut Abstimmung.'))
    execute(due(routine)[0]['id'])
    first = client.get('/api/notifications/feed?view=proactive').json()['items'][0]
    client.post('/api/notifications/' + str(first['id']), json=dict(revision=first['state_revision'], read=True)).raise_for_status()
    note = client.patch('/api/documents/' + note['id'], json={**note, 'body':'Die Lieferung kommt am 21. Oktober.'}).json()
    execute(due(routine)[0]['id'])
    current = client.get('/api/notifications/' + str(first['id'])).json()
    assert current['source_current'] and current['read'] and not current['resolved']
    assert current['evidence'][0]['quote'] == note['body']
    assert current['task_id'] != first['task_id'] and not current['push_pending']
    note = client.patch('/api/documents/' + note['id'], json={**note, 'body':'Die Lieferung ist da. Keine Abstimmung mehr nötig.'}).json()
    monkeypatch.setattr('server.task_execution.respond', controlled_watch_model(lambda *args: json.dumps(dict(summary='Alles erledigt.', findings=[])), attention='Die Lieferung erfordert erneut Abstimmung.'))
    execute(due(routine)[0]['id'])
    assert client.get('/api/notifications/feed?view=proactive').json()['items'] == []
    assert client.get('/api/notifications/' + str(first['id'])).json()['resolved']
    with connection(user['id']) as db:
        finding = db.execute('SELECT active,feedback FROM routine_findings WHERE routine_id=%s', (routine['id'],)).fetchone()
        assert finding == dict(active=False, feedback='open')
    note = client.patch('/api/documents/' + note['id'], json={**note, 'body':'Eine neue Lieferung kommt am 22. Oktober.'}).json()
    monkeypatch.setattr('server.task_execution.respond', controlled_watch_model(lambda *args: output(note), attention='Die Lieferung erfordert erneut Abstimmung.'))
    execute(due(routine)[0]['id'])
    reopened = client.get('/api/notifications/feed?view=proactive').json()['items']
    assert len(reopened) == 1 and reopened[0]['id'] == first['id'] and not reopened[0]['read']


@pytest.mark.parametrize('state', ['snoozed_until', 'archived', 'resolved'])
def test_silent_refresh_preserves_explicit_notification_decisions(isolated_database, monkeypatch, tmp_path, state):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    client, _, _, _, note, routine = setup_watch()
    monkeypatch.setattr('server.task_execution.respond', controlled_watch_model(lambda *args: output(note), attention=None))
    execute(due(routine)[0]['id'])
    notice = client.get('/api/notifications/feed?view=proactive').json()['items'][0]
    value = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat() if state == 'snoozed_until' else True
    saved = client.post('/api/notifications/' + str(notice['id']), json={'revision':notice['state_revision'], state:value}).json()
    note = client.patch('/api/documents/' + note['id'], json={**note, 'body':'Lieferung erneut bestätigt: 20. Oktober.'}).json()
    execute(due(routine)[0]['id'])
    refreshed = client.get('/api/notifications/' + str(notice['id'])).json()
    assert refreshed['source_current'] and refreshed[state] == saved[state]
    assert refreshed['evidence'][0]['quote'] == note['body']
    assert not refreshed['push_pending']


def test_model_prepares_watch_for_review_without_activating_it(isolated_database, monkeypatch, tmp_path,rust_server):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    monkeypatch.setenv('LUMEN_NATIVE_MEMORY_TOOLS', 'false')
    client, user, project_id, project, note, routine = setup_watch()
    paused = client.put(f'/api/projects/{project_id}/watch', json=dict(
        revision=routine['revision'], project_revision=project['revision'], enabled=False,
        source_ids=[note['id']], quiet_start=0, quiet_end=0)).json()
    config = dict(revision=paused['revision'], project_revision=project['revision'], enabled=True,
                  source_ids=[note['id']], prompt='Behalte die Lieferzusage im Blick.', timezone='Europe/Zurich')
    decisions = iter([
        dict(action='tool', tool='lumen_project_watch_read', arguments=dict(project_id=project_id)),
        dict(action='tool', tool='lumen_project_watch_propose', arguments=dict(project_id=project_id, configuration=config)),
        dict(action='answer', text='Dein Beobachtungsvorschlag ist vorbereitet.'),
    ])
    monkeypatch.setattr('server.task_execution.respond', lambda *args: json.dumps(next(decisions)))
    task = client.post('/api/tasks', json=dict(prompt='Plane Mitdenken für dieses Projekt.', idempotency_key=str(uuid4()))).json()
    execute(task['id'])
    assert client.get('/api/tasks/'+task['id']).json()['state'] == 'completed'
    calls = client.get('/api/tasks/'+task['id']+'/tools').json()
    proposal_id = next(call['id'] for call in calls if call['name']=='lumen_project_watch_propose')
    path = f'/api/projects/{project_id}/watch/proposals/{proposal_id}'
    result = client.get(path)
    assert result.status_code == 200, result.text
    assert result.json()['active'] is False and result.json()['configuration']['prompt'] == config['prompt']
    assert not client.get(f'/api/projects/{project_id}/watch').json()['routine']['enabled']
    other, _ = account()
    assert other.get(path).status_code == 404
    client.patch('/api/documents/'+note['id'], json={**note, 'body':'Die Zusage wurde geändert.'}).raise_for_status()
    assert client.get(path).status_code == 409


def test_personal_observation_reuses_watcher_without_creating_a_project(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    client, user = account()
    note = client.post('/api/documents', json=dict(title='Lieferzusage', body='Die Lieferung kommt am Dienstag.', ai_allowed=True)).json()
    identity = str(uuid4())
    body = dict(revision=0, enabled=True, title='Lieferungen im Blick', prompt='Melde geänderte Liefertermine.',
                source_ids=[note['id']], quiet_start=0, quiet_end=0)
    response = client.put('/api/observations/'+identity, json=body)
    assert response.status_code == 200, response.text
    assert response.json()['project_id'] is None
    assert client.get('/api/project-collections').json()['items'] == []
    assert client.get('/api/observations').json()['items'][0]['id'] == identity
    other, _ = account()
    assert other.get('/api/observations').json()['items'] == []
    assert other.put('/api/observations/'+identity, json=body).status_code in (403, 409)
    own = other.post('/api/documents', json=dict(title='Other',body='Other source',ai_allowed=True)).json()
    assert other.put('/api/observations/'+identity, json={**body,'source_ids':[own['id']]}).status_code == 404
    task = due(response.json())[0]
    def respond(task, context, check, progress):
        check()
        assert body['prompt'] in context and note['body'] in context
        return output(note)
    monkeypatch.setattr('server.task_execution.respond', respond)
    execute(task['id'])
    rows = client.get('/api/notifications/feed?view=proactive').json()['items']
    assert len(rows) == 1 and rows[0]['observation_id'] == identity
    assert rows[0]['evidence'][0]['quote'] == note['body']
    assert rows[0]['source_current'] is True


def test_selected_project_task_uses_same_watch_worker_and_evidence(isolated_database, monkeypatch, tmp_path):
    from server.project_watch import capture
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    client, user, project_id, project, note, routine = setup_watch()
    path = f'/api/project-collections/{project_id}/tasks'
    item = client.post(path, json=dict(id=str(uuid4()), title='Material bestellen')).json()
    item = client.put(path+'/'+item['id'], json=dict(revision=item['revision'], title=item['title'],
        notes='Die Freigabe fehlt.', done=False)).json()
    project = client.get(f'/api/projects/{project_id}').json()['project']
    body = dict(revision=routine['revision'], project_revision=project['revision'], enabled=True,
                source_ids=[item['id']], quiet_start=0, quiet_end=0,
                prompt='Melde offene Freigaben, die den Einbau verhindern.')
    response = client.put(f'/api/projects/{project_id}/watch', json=body)
    assert response.status_code == 200, response.text
    routine = response.json()
    assert routine['prompt'] == body['prompt']

    def respond(task, context, check, progress):
        check()
        assert task['context_ids'] == []
        assert body['prompt'] == task['prompt'] and item['notes'] in context
        with connection(user['id']) as db:
            _, _, sources = capture(db, project_id, [item['id']])
        value = json.loads(output(sources[0]))
        value['findings'][0]['evidence'][0]['kind'] = 'project_task'
        return json.dumps(value)

    monkeypatch.setattr('server.task_execution.respond', respond)
    task = due(routine)[0]
    execute(task['id'])
    assert client.get('/api/tasks/'+str(task['id'])).json()['state'] == 'completed'
    findings = client.get(f'/api/projects/{project_id}/suggestions').json()
    assert findings[0]['evidence'][0]['kind'] == 'project_task'
    assert len(due(routine)) == 1
    item = client.put(path+'/'+item['id'], json=dict(revision=item['revision'], title=item['title'],
        notes='Die Freigabe fehlt weiterhin.', done=False)).json()
    pending = due(routine)
    assert len(pending) == 2
    execute(pending[0]['id'])
    client.patch(path+'/'+item['id']+'/archive', json=dict(revision=item['revision'], archived=True)).raise_for_status()
    due(routine)
    assert not client.get(f'/api/projects/{project_id}/watch').json()['routine']['enabled']


def test_watch_rejects_ambiguous_note_and_task_identity(isolated_database):
    client, user, project_id, project, note, routine = setup_watch()
    item = client.post(f'/api/project-collections/{project_id}/tasks', json=dict(id=str(uuid4()), title='Ambiguous')).json()
    with connection() as db:
        db.execute('''INSERT INTO documents(id,data_owner,author_id,kind,title,body,ai_allowed,ai_override)
            SELECT %s,data_owner,author_id,kind,title,body,ai_allowed,ai_override FROM documents WHERE id=%s''', (item['id'], note['id']))
    with connection(user['id']) as db:
        clone = db.execute('SELECT id,kind,deleted,ai_allowed FROM documents WHERE id=%s', (item['id'],)).fetchone()
        assert clone and clone['kind'] == 'note' and not clone['deleted'] and clone['ai_allowed']
    project = client.get(f'/api/projects/{project_id}').json()['project']
    response = client.put(f'/api/projects/{project_id}/watch', json=dict(
        revision=routine['revision'], project_revision=project['revision'], enabled=True, source_ids=[item['id']]))
    assert response.status_code == 409


@pytest.mark.parametrize('valid_retry', [True, False])
def test_watch_repairs_invalid_goal_citation_once_without_relaxing_evidence(isolated_database, monkeypatch, valid_retry):
    client, _, project_id, project, note, routine = setup_watch()
    task = due(routine)[0]
    invalid = json.loads(output(note))
    invalid['findings'][0]['evidence'].append(dict(id=str(project_id), kind='project_task',
        revision=project['revision'], quote=project['goal']))
    calls = []

    def respond(task, context, check, progress):
        check()
        calls.append(task['prompt'])
        if len(calls) == 1:
            return json.dumps(invalid)
        assert 'sources' in task['prompt'] and 'evidence' in task['prompt']
        return output(note) if valid_retry else json.dumps(invalid)

    monkeypatch.setattr('server.task_execution.respond', respond)
    execute(task['id'])
    assert len(calls) == 2
    assert client.get('/api/tasks/'+str(task['id'])).json()['state'] == ('completed' if valid_retry else 'failed')
    findings = client.get(f'/api/projects/{project_id}/suggestions').json()
    assert len(findings) == (1 if valid_retry else 0)
    if valid_retry:
        assert [item['id'] for item in findings[0]['evidence']] == [note['id']]


def test_watch_does_not_retry_after_source_permission_is_revoked(isolated_database, monkeypatch):
    client, _, project_id, _, note, routine = setup_watch()
    task = due(routine)[0]
    calls = []

    def respond(*args):
        calls.append(True)
        client.patch('/api/documents/'+note['id'], json={**note, 'ai_allowed':False}).raise_for_status()
        return '{}'

    monkeypatch.setattr('server.task_execution.respond', respond)
    execute(task['id'])
    assert calls == [True]
    assert client.get('/api/tasks/'+str(task['id'])).json()['state'] == 'failed'
    assert client.get(f'/api/projects/{project_id}/suggestions').json() == []


def test_watch_change_to_evidence_and_feedback(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user, space, project, note, routine = setup_watch()
    tasks = due(routine)
    assert len(tasks) == 1
    assert len(due(routine)) == 1

    def respond(task, context, check, progress):
        check()
        assert project["goal"] in context and note["body"] in context
        assert task["watch_snapshot"]["notes"][0]["revision"] == note["revision"]
        return output(note)

    monkeypatch.setattr("server.task_execution.respond", controlled_watch_model(respond, attention='Eine ausgewählte Quelle betrifft die Planung.'))
    execute(tasks[0]["id"])
    assert client.get("/api/tasks/" + str(tasks[0]["id"])).json()["state"] == "completed"
    feed = client.get(f"/api/projects/{space}/suggestions").json()
    assert len(feed) == 1 and feed[0]["evidence"][0]["quote"] == note["body"]
    suggestion = feed[0]
    # Saving the same selection invalidates display until reevaluated, but must not alert twice.
    routine = client.put(
        f"/api/projects/{space}/watch",
        json=dict(
            revision=routine["revision"],
            project_revision=project["revision"],
            enabled=True,
            source_ids=[note["id"]],
            quiet_start=0,
            quiet_end=0,
        ),
    ).json()
    assert client.get(f"/api/projects/{space}/suggestions").json() == []
    execute(due(routine)[0]["id"])
    suggestion = client.get(f"/api/projects/{space}/suggestions").json()[0]
    assert suggestion["feedback"] == "open"
    url = f"/api/projects/{space}/suggestions/{routine['id']}"
    response = client.post(
        url, json=dict(key=suggestion["key"], revision=suggestion["revision"], feedback="dismissed")
    )
    assert response.status_code == 200, response.text
    assert client.get(f"/api/projects/{space}/suggestions").json()[0]["feedback"] == "dismissed"
    assert (
        client.post(
            url, json=dict(key=suggestion["key"], revision=suggestion["revision"], feedback="done")
        ).status_code
        == 409
    )
    assert len(due(routine)) == 2
    # An unrelated note is not a project event.
    client.post(
        "/api/documents", json=dict(title="Other", body="unrelated", ai_allowed=True)
    )
    assert len(due(routine)) == 2
    note = client.patch(
        "/api/documents/" + note["id"], json={**note, "body": "Lieferung am 21. Oktober."}
    ).json()
    assert client.get(f"/api/projects/{space}/suggestions").json() == []
    tasks = due(routine)
    assert len(tasks) == 3
    execute(tasks[0]["id"])
    assert client.get(f"/api/projects/{space}/suggestions").json()[0]["feedback"] == "dismissed"
    with connection(user["id"]) as db:
        assert (
            db.execute(
                "SELECT count(*) n FROM notifications WHERE task_id=ANY(%s)", ([t["id"] for t in tasks],)
            ).fetchone()["n"]
            == 1
        )


def test_watch_rejects_foreign_sources_roles_and_stale_configuration(isolated_database):
    client, user, space, project, note, routine = setup_watch()
    stranger, other = account()
    foreign = stranger.post(
        "/api/documents",
        json=dict(title="Private", body="secret", ai_allowed=True),
    ).json()
    config = dict(
        revision=routine["revision"],
        project_revision=project["revision"],
        enabled=True,
        source_ids=[foreign["id"]],
    )
    assert client.put(f"/api/projects/{space}/watch", json=config).status_code in (403, 409)
    assert stranger.get(f"/api/projects/{space}/watch").status_code == 404
    assert stranger.get(f"/api/projects/{space}/suggestions").status_code == 404
    assert (
        client.put(
            f"/api/projects/{space}/watch", json={**config, "source_ids": [note["id"]], "revision": 0}
        ).status_code
        == 409
    )
    assert (
        client.patch(
            "/api/routines/" + routine["id"], json=dict(revision=routine["revision"], enabled=False)
        ).status_code
        == 400
    )
    assert client.delete("/api/routines/" + routine["id"]).status_code == 400
    assert client.get("/api/routines").json() == []
    shared = collection(client, "Shared")["id"]
    with connection() as db:
        db.execute("INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (shared, other["id"]))
    assert stranger.put(f"/api/projects/{shared}/watch", json={**config, "revision": 0}).status_code in (403, 404)


def test_watch_rechecks_versions_revocation_and_model_evidence(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user, space, project, note, routine = setup_watch()
    tasks = due(routine)
    called = []
    monkeypatch.setattr("server.task_execution.respond", lambda *args: called.append(True) or output(note))
    note = client.patch(
        "/api/documents/" + note["id"], json={**note, "body": "Aktuelle Lieferung am 23. Oktober."}
    ).json()
    execute(tasks[0]["id"])
    assert not called and client.get("/api/tasks/" + str(tasks[0]["id"])).json()["state"] == "failed"
    tasks = due(routine)
    invalid = json.loads(output(note))
    invalid["findings"][0]["evidence"][0]["quote"] = "Eine erfundene Quelle."
    monkeypatch.setattr("server.task_execution.respond", lambda *args: json.dumps(invalid))
    execute(tasks[0]["id"])
    assert client.get(f"/api/projects/{space}/suggestions").json() == []
    assert client.get("/api/tasks/" + str(tasks[0]["id"])).json()["state"] == "failed"
    # A changed source during inference invalidates publication as well.
    note = client.patch(
        "/api/documents/" + note["id"], json={**note, "body": "Aktuelle Lieferung am 24. Oktober."}
    ).json()
    task = due(routine)[0]

    def revoke(*args):
        response = client.patch("/api/documents/" + note["id"], json={**note, "ai_allowed": False})
        assert response.status_code == 200
        return output(note)

    monkeypatch.setattr("server.task_execution.respond", revoke)
    execute(task["id"])
    assert client.get("/api/tasks/" + str(task["id"])).json()["state"] == "failed"
    assert client.get(f"/api/projects/{space}/suggestions").json() == []
    due(routine)
    state = client.get(f"/api/projects/{space}/watch").json()["routine"]
    assert not state["enabled"] and state["project_error"]
    with connection(user["id"]) as db:
        notices=db.execute("SELECT kind FROM notifications WHERE user_id=%s", (user["id"],)).fetchall()
        assert len(notices)==3 and all(n["kind"]=="problem" for n in notices)


def test_watch_resolves_snoozes_and_survives_worker_restart(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user, space, project, note, routine = setup_watch()
    monkeypatch.setattr("server.task_execution.respond", controlled_watch_model(lambda *args: output(note), attention='Die neue Lieferung erfordert Planung.'))
    task = due(routine)[0]
    execute(task["id"])
    suggestion = client.get(f"/api/projects/{space}/suggestions").json()[0]
    url = f"/api/projects/{space}/suggestions/{routine['id']}"
    response = client.post(
        url, json=dict(key=suggestion["key"], revision=suggestion["revision"], feedback="later")
    )
    assert response.status_code == 200 and response.json()["snoozed_until"]
    # Completed work is re-evaluated against the fresh project plan.
    project = save(client, space, project, notes="Einbau verschoben.").json()
    assert client.get(f"/api/projects/{space}/suggestions").json() == []
    task = due(routine)[0]
    with connection() as db:
        db.execute(
            "UPDATE tasks SET state='running',lease_until=now()-interval '1 second' WHERE id=%s",
            (task["id"],),
        )
        recover_expired(db)
    assert client.get("/api/tasks/" + str(task["id"])).json()["state"] == "interrupted"
    # The next interval retries the interrupted check against current sources.
    retried = due(routine)
    assert len(retried) == 3 and retried[0]['id'] != task['id']
    execute(retried[0]['id'])
    assert client.get('/api/tasks/' + str(retried[0]['id'])).json()['state'] == 'completed'
    assert client.get(f'/api/projects/{space}/suggestions').json()[0]['snoozed_until']
    response = client.put(
        f"/api/projects/{space}/watch",
        json=dict(
            revision=routine["revision"],
            project_revision=project["revision"],
            enabled=True,
            source_ids=[note["id"]],
            quiet_start=0,
            quiet_end=0,
        ),
    )
    assert response.status_code == 200
    routine = response.json()
    monkeypatch.setattr("server.task_execution.respond", controlled_watch_model(lambda *args: '{"summary":"Erledigt","findings":[]}', attention='Die neue Lieferung erfordert Planung.'))
    execute(due(routine)[0]["id"])
    assert client.get(f"/api/projects/{space}/suggestions").json() == []


def test_watch_respects_quiet_hours_role_revocation_and_archiving(isolated_database, monkeypatch, tmp_path):
    monkeypatch.setenv("LUMEN_DATA", str(tmp_path))
    client, user, space, project, note, routine = setup_watch(owner=account()[0])
    hour = datetime.now(timezone.utc).hour
    with connection() as db:
        db.execute(
            "UPDATE routines SET timezone='UTC',quiet_start=%s,quiet_end=%s WHERE id=%s",
            (hour, (hour + 1) % 24, routine["id"]),
        )
    assert due(routine) == []
    with connection() as db:
        db.execute("UPDATE routines SET quiet_start=0,quiet_end=0 WHERE id=%s", (routine["id"],))
    task = due(routine)[0]
    with connection() as db:
        db.execute("UPDATE project_collection_members SET role='reader' WHERE project_id=%s AND user_id=%s", (space,user["id"]),)
    called = []
    monkeypatch.setattr("server.task_execution.respond", lambda *args: called.append(True) or output(note))
    execute(task["id"])
    assert not called
    assert client.get("/api/tasks/" + str(task["id"])).json()["state"] == "failed"
    with connection() as db:
        db.execute("UPDATE project_collection_members SET role='manager' WHERE project_id=%s AND user_id=%s", (space,user["id"]),)
    response = client.patch(
        f"/api/projects/{space}/items/{space}/archive",
        json=dict(revision=project["revision"], archived=True),
    )
    assert response.status_code == 200, response.text
    assert len(due(routine)) == 1
    assert not client.get(f"/api/projects/{space}/watch").json()["routine"]["enabled"]


def test_watch_rechecks_editor_rights_before_publishing_model_result(isolated_database,monkeypatch,tmp_path):
    monkeypatch.setenv('LUMEN_DATA',str(tmp_path))
    client,user,space,project,note,routine=setup_watch(owner=account()[0])
    task=due(routine)[0]
    def downgrade(*args):
        with connection() as db:
            assert db.execute("UPDATE project_collection_members SET role='reader' WHERE project_id=%s AND user_id=%s",(space,user['id'])).rowcount==1
        return output(note)
    monkeypatch.setattr('server.task_execution.respond',downgrade)
    execute(task['id'])
    saved=client.get('/api/tasks/'+str(task['id'])).json()
    assert saved['state']=='failed' and saved['result']=='' and saved['artifact_id'] is None
    assert client.get(f'/api/projects/{space}/suggestions').json()==[]
    with connection(user['id']) as db:
        assert not db.execute('SELECT 1 FROM routine_findings WHERE routine_id=%s',(routine['id'],)).fetchone()


def test_pausing_watch_does_not_lock_project_while_waiting_for_scheduler(isolated_database, rust_server):
    from concurrent.futures import ThreadPoolExecutor
    import time
    client, user, project_id, project, note, routine = setup_watch()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with connection() as holder:
            pid = holder.execute('SELECT pg_backend_pid() pid').fetchone()['pid']
            holder.execute('SELECT id FROM routines WHERE id=%s FOR UPDATE', (routine['id'],))
            pause = pool.submit(client.put, '/api/projects/'+project_id+'/watch', json=dict(
                revision=routine['revision'],project_revision=project['revision'],enabled=False,source_ids=[]))
            deadline = time.monotonic() + 3
            with connection() as observer:
                while True:
                    waiting = observer.execute('SELECT EXISTS(SELECT 1 FROM pg_stat_activity WHERE %s=ANY(pg_blocking_pids(pid))) waiting', (pid,)).fetchone()['waiting']
                    if waiting:
                        break
                    assert time.monotonic() < deadline, 'Native pause did not reach the routine lock'
                    time.sleep(.01)
            # Other project work can finish while the scheduler owns the routine.
            with connection() as other:
                assert other.execute('SELECT id FROM project_collections WHERE id=%s FOR UPDATE NOWAIT', (project_id,)).fetchone()
        response = pause.result(timeout=5)
    assert response.status_code == 200, response.text
    assert response.json()['enabled'] is False


def test_other_project_change_does_not_start_a_review(isolated_database, monkeypatch):
    from test_projects import create
    client, _, project, _, note, routine = setup_watch()
    other = collection(client, 'Weiteres Projekt')['id']
    root = client.get(f'/api/projects/{other}').json()['project']
    contexts = []
    def answer(task, context, check, progress):
        check()
        contexts.append(context)
        return output(note)
    monkeypatch.setattr('server.task_execution.respond', answer)
    initial = due(routine)[0]
    execute(initial['id'])
    meeting = create(client, other, root['id'], 'Termin im anderen Projekt', kind='manual')
    save(client, other, meeting, due='2026-11-12').raise_for_status()
    assert [r['id'] for r in due(routine)] == [initial['id']]
    assert len(contexts) == 1 and 'Termin im anderen Projekt' not in contexts[0]
    assert len(client.get(f'/api/projects/{project}/suggestions').json()) == 1


def test_equal_note_titles_cannot_cross_account_boundaries(isolated_database, monkeypatch):
    client, _, project, _, note, routine = setup_watch()
    stranger, _ = account()
    hidden = stranger.post('/api/documents', json={
        'title': note['title'], 'body': 'Nur das andere Konto kennt diese Zeichenfolge.', 'ai_allowed': True,
    }).json()
    seen = []
    def answer(task, context, check, progress):
        check()
        seen.append(json.loads(context)['sources'])
        return output(note)
    monkeypatch.setattr('server.task_execution.respond', answer)
    first = due(routine)[0]
    execute(first['id'])
    detail = client.get('/api/tasks/'+str(first['id'])).json()
    assert detail['state'] == 'completed'
    assert len(seen) == 1 and [s['id'] for s in seen[0]] == [note['id']]
    assert hidden['body'] not in json.dumps(seen, ensure_ascii=False)
    assert client.get('/api/documents/'+hidden['id']).status_code in (403, 404)
    stranger.patch('/api/documents/'+hidden['id'], json={**hidden, 'body':'Anderes Konto wurde geändert.'}).raise_for_status()
    assert [row['id'] for row in due(routine)] == [first['id']]
    suggestion = client.get(f'/api/projects/{project}/suggestions').json()[0]
    assert [e['id'] for e in suggestion['evidence']] == [note['id']]
