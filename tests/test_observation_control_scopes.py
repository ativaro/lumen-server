"""Existing observation controls cannot expand a task's current authority."""
from rust_tool_fixture import native_routines as native_routines
from rust_tool_fixture import drive_tools as drive_tools
from test_rust_api import rust_server as rust_server
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest
from fastapi import HTTPException

import tool_dispatch as tools
from database import connection
from test_mobile_scopes import paired_mobile
from test_observation_preparation import prepared_watch
from test_project_chat import setup as project_chat_setup, start as start_project_chat
from test_project_collections import create as create_project
from test_project_watch import due
from test_projects import save as save_project
from rust_tool_fixture import invoke_project_tool
from accounts import no_quiet


def personal_watch(client, note):
    identity = str(uuid4())
    no_quiet(client)
    response = client.put('/api/observations/' + identity, json=dict(
        revision=0, enabled=True, title='Selected observation',
        prompt='Notice relevant changes in the selected note.',
        source_ids=[note['id']],
    ))
    response.raise_for_status()
    return response.json()


def project_watch(client, project_id, note):
    project = client.get('/api/projects/' + project_id).json()['project']
    saved = save_project(client, project_id, project, goal='Track relevant source changes.')
    saved.raise_for_status()
    project = saved.json()
    no_quiet(client)
    response = client.put('/api/projects/' + project_id + '/watch', json=dict(
        revision=0, project_revision=project['revision'], enabled=True,
        prompt='Notice relevant changes in the selected note.',
        source_ids=[note['id']],
    ))
    response.raise_for_status()
    return response.json()


def running(user, identity):
    with connection(user['id']) as db:
        return db.execute(
            "UPDATE tasks SET state='running',lease_until=now()+interval '60 seconds' "
            'WHERE id=%s RETURNING *', (identity,),
        ).fetchone()


def routine_state(user, *identities):
    with connection(user['id']) as db:
        return db.execute(
            'SELECT id,revision,enabled,next_review_at,next_run,source_ids,prompt,preparation '
            'FROM routines WHERE id=ANY(%s::uuid[]) ORDER BY id', (list(identities),),
        ).fetchall()


def arguments(action, revision, **identity):
    result = dict(**identity, revision=revision, action=action)
    if action == 'schedule':
        result['next_review_at'] = (datetime.now(timezone.utc) + timedelta(hours=2)).isoformat()
    return result


def mobile_case():
    owner, user, mobile, device = paired_mobile()
    access = '/api/devices/' + device + '/data-access'
    owner.put(access, json=dict(
        areas=['notes', 'tasks'], revision=owner.get(access).json()['revision'],
    )).raise_for_status()
    note = owner.post('/api/documents', json=dict(
        title='Selected note', body='Synthetic source text.', ai_allowed=True,
    )).json()
    routine = personal_watch(owner, note)
    response = mobile.post('/api/tasks', json=dict(
        prompt='Change the review time of my existing observation.', idempotency_key=str(uuid4()),
    ))
    response.raise_for_status()
    task = running(user, response.json()['id'])
    assert 'lumen_observation_control' in {item['name'] for item in tools.catalogue(task)}
    return owner, user, access, routine, task


@pytest.mark.parametrize('action', ['schedule', 'pause'])
def test_mobile_control_rechecks_revoked_tasks_scope(isolated_database, action):
    owner, user, access, routine, task = mobile_case()
    before = routine_state(user, routine['id'])
    owner.put(access, json=dict(
        areas=['notes'], revision=owner.get(access).json()['revision'],
    )).raise_for_status()

    with pytest.raises(HTTPException) as catalogue_error:
        tools.catalogue(task)
    assert catalogue_error.value.status_code in (403, 409, 503)
    with pytest.raises(HTTPException) as error:
        invoke_project_tool(task, 'lumen_observation_control',
                     arguments(action, routine['revision'], id=routine['id']), uuid4())
    # Refused before any change: the withdrawn area or the phone's changed grant revision.
    assert error.value.status_code in (403, 409)
    assert routine_state(user, routine['id']) == before


def test_mobile_schedule_rechecks_revoked_note_source_scope(isolated_database):
    owner, user, access, routine, task = mobile_case()
    before = routine_state(user, routine['id'])
    owner.put(access, json=dict(
        areas=['tasks'], revision=owner.get(access).json()['revision'],
    )).raise_for_status()

    # Managing observations remains discoverable; scheduling must check this one's sources.
    assert 'lumen_observation_control' in {item['name'] for item in tools.catalogue(task)}
    with pytest.raises(HTTPException) as error:
        invoke_project_tool(task, 'lumen_observation_control',
                     arguments('schedule', routine['revision'], id=routine['id']), uuid4())
    assert error.value.status_code == 403
    assert routine_state(user, routine['id']) == before


@pytest.mark.parametrize('action', ['schedule', 'pause'])
@pytest.mark.parametrize('target', ['other_project', 'personal'])
def test_project_chat_cannot_control_another_scope(isolated_database, action, target):
    client, user, project, note = project_chat_setup()
    own = project_watch(client, project['id'], note)
    other = create_project(client, 'Other project of the same owner')
    outside = project_watch(client, other['id'], note)
    personal = personal_watch(client, note)
    # Refresh the collection revision before binding the conversation.
    project = client.get('/api/project-collections/' + project['id']).json()['project']
    response = start_project_chat(client, project)
    response.raise_for_status()
    task = running(user, response.json()['task']['id'])
    names = {item['name'] for item in tools.catalogue(task)}
    assert 'lumen_project_watch_control' in names
    assert 'lumen_observation_control' not in names
    before = routine_state(user, own['id'], outside['id'], personal['id'])

    if target == 'other_project':
        name = 'lumen_project_watch_control'
        payload = arguments(action, outside['revision'], project_id=other['id'])
    else:
        name = 'lumen_observation_control'
        payload = arguments(action, personal['revision'], id=personal['id'])
    with pytest.raises(HTTPException) as error:
        invoke_project_tool(task, name, payload, uuid4())
    assert error.value.status_code in (403, 409, 503)
    assert routine_state(user, own['id'], outside['id'], personal['id']) == before


@pytest.mark.parametrize('target', ['own_project', 'personal'])
def test_background_observation_cannot_control_observations(
    isolated_database, monkeypatch, tmp_path, target,
):
    client, user, project_id, _, note, routine = prepared_watch(monkeypatch, tmp_path)
    personal = personal_watch(client, note)
    task = running(user, due(routine)[0]['id'])
    # This worker has a real preparation grant, not merely all tools disabled.
    assert task['tools_enabled'] is True
    names = {item['name'] for item in tools.catalogue(task)}
    assert 'lumen_notes_create' in names
    assert not {'lumen_observation_control', 'lumen_project_watch_control'} & names
    before = routine_state(user, routine['id'], personal['id'])

    if target == 'own_project':
        name = 'lumen_project_watch_control'
        payload = arguments('schedule', routine['revision'], project_id=project_id)
    else:
        name = 'lumen_observation_control'
        payload = arguments('pause', personal['revision'], id=personal['id'])
    with pytest.raises(HTTPException) as error:
        invoke_project_tool(task, name, payload, uuid4())
    assert error.value.status_code == 403
    assert routine_state(user, routine['id'], personal['id']) == before
