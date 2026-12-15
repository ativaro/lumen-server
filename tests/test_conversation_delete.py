"""Deleting an owned conversation hides every turn, without deleting saved material."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi import HTTPException

from database import connection
from rust_tool_fixture import invoke, running
from test_auth import account
from test_conversation_continuity import turn


def remove(client, conversation):
    return client.delete('/api/conversations/' + str(conversation))


def test_delete_whole_conversation_and_keep_other_people_and_sources(isolated_database):
    owner, user = account()
    other, _ = account()
    root = turn(owner, 'Deletemarker conversation', result='Deletemarker answer')
    child = turn(owner, 'Deletemarker follow-up', parent=root['id'])
    foreign = turn(other, 'Deletemarker foreign')
    kept = turn(owner, 'Keep this conversation')
    from test_project_collections import create
    project = create(owner)
    project_path = '/api/project-collections/' + project['id']
    assert owner.post(project_path + '/links', json=dict(kind='conversation', resource_id=str(root['id']),
                     revision=project['revision'])).status_code == 200
    assert str(root['id']) in owner.get(project_path + '/conversations').text
    with connection() as db:
        db.execute("INSERT INTO notifications(user_id,data_owner,task_id,title,body) VALUES(%s,%s,%s,'Deletemarker notice','Deletemarker answer')",
                   (user['id'], user['data_owner'], root['id']))
    path = '/api/conversations/' + str(root['id'])
    assert str(root['id']) in owner.get('/api/context/sources?kind=conversation&query=Deletemarker').text
    # An analysis in the family is a real task hit in both new searches before deletion.
    with connection() as db:
        db.execute("UPDATE tasks SET kind='analysis' WHERE id=%s", (child['id'],))
    searcher = running(owner, user)
    def search_hits():
        result = owner.get('/api/search', params=dict(app='task', q='Deletemarker'))
        assert result.status_code == 200, result.text
        tool = invoke(searcher, 'lumen_notes_search', dict(query='Deletemarker'))
        return ([r['id'] for r in result.json()['groups'][0]['hits']], [r['id'] for r in tool])
    assert all(str(child['id']) in hits for hits in search_hits())
    assert other.delete(path).status_code == 404
    assert remove(owner, child['id']).status_code == 404
    assert remove(owner, root['id']).status_code == 200
    assert remove(owner, root['id']).status_code == 200  # retry after a lost response
    assert search_hits() == ([], [])
    assert owner.get(path).status_code == 404
    assert str(root['id']) not in owner.get(project_path).text
    assert owner.get(project_path + '/conversations').json()['items'] == []
    assert owner.get('/api/context/sources?kind=conversation&query=Deletemarker').json()['items'] == []
    reference = dict(kind='conversation', id=str(root['id']), revision=root['context_revision'], mode='reference')
    assert owner.post('/api/context/preview', json=reference).status_code == 404
    for endpoint in ['/api/tasks', '/api/tasks?include_dismissed=true', '/api/conversations', '/api/notifications']:
        response = owner.get(endpoint)
        assert response.status_code == 200, response.text
        assert 'Deletemarker' not in response.text
    for job in (root, child):
        for suffix in ['', '/history', '/events', '/tools']:
            assert owner.get('/api/tasks/' + str(job['id']) + suffix).status_code == 404
        assert owner.post('/api/tasks', json=dict(prompt='Revive', parent_id=str(job['id']),
                          idempotency_key=str(uuid4()))).status_code == 404
    assert other.get('/api/conversations/' + str(foreign['id'])).status_code == 200
    assert owner.get('/api/conversations/' + str(kept['id'])).status_code == 200
    task = running(owner, user)
    assert 'Deletemarker' not in str(invoke(task, 'lumen_tasks_list', {}))
    assert invoke(task, 'lumen_conversation_read', dict(view='search', query='Deletemarker'))['items'] == []
    with pytest.raises(HTTPException) as error:
        invoke(task, 'lumen_conversation_read', dict(view='turns', conversation=str(root['id'])))
    assert error.value.status_code == 404


def test_saved_memory_and_file_survive_deletion(isolated_database):
    from file_fixtures import result_artifact
    from test_drive_sharing import create
    from test_memory_guides import held

    owner, user = account()
    root = turn(owner, 'Original conversation', result='Saved answer')
    memory = held(owner, title='Remembered preference', body='Keep this memory', kind='fact')
    file = create(user, 'Saved answer.txt')
    with connection() as db:
        artifact = result_artifact(db, root, 'Saved result body')
        db.execute('UPDATE tasks SET artifact_id=%s WHERE id=%s', (artifact, root['id']))
    before = owner.get('/api/files/' + str(artifact) + '/content')
    assert before.status_code == 200, before.text
    assert remove(owner, root['id']).status_code == 200
    assert owner.get('/api/documents/' + memory['id']).json()['body'] == 'Keep this memory'
    assert owner.get('/api/files/' + str(file['id']) + '/content').content == b'Shared content'
    after = owner.get('/api/files/' + str(artifact) + '/content')
    assert after.status_code == 200 and after.content == before.content


def test_shared_conversations_and_ordinary_dismissal_are_unchanged(isolated_database):
    from test_account_tasks import project_conversation

    owner, user = account()
    reader, person = account()
    shared = project_conversation(user, person)
    assert remove(owner, shared['id']).status_code == 404
    assert remove(reader, shared['id']).status_code == 404
    for client in (owner, reader):
        rows = client.get('/api/conversations').json()['items']
        assert not next(row for row in rows if row['id'] == str(shared['id']))['can_delete']
        assert client.get('/api/conversations/' + str(shared['id'])).status_code == 200
    root = turn(owner, 'Ordinary dismissal stays readable')
    assert owner.post('/api/tasks/' + str(root['id']) + '/dismiss').status_code == 200
    assert owner.get('/api/tasks/' + str(root['id'])).status_code == 200
    assert str(root['id']) in owner.get('/api/tasks?include_dismissed=true').text


@pytest.mark.parametrize('state', ['queued', 'running', 'waiting_approval', 'paused', 'waiting_device'])
def test_active_turn_prevents_partial_deletion(isolated_database, state):
    owner, _ = account()
    root = turn(owner, 'Keep while active')
    child = turn(owner, 'Active follow-up', parent=root['id'])
    with connection() as db:
        db.execute('UPDATE tasks SET state=%s WHERE id=%s', (state, child['id']))
    response = remove(owner, root['id'])
    assert response.status_code == 409, response.text
    assert 'stoppen' in response.text
    with connection() as db:
        assert not any(row['dismissed'] for row in db.execute(
            'SELECT dismissed FROM tasks WHERE conversation_id=%s', (root['id'],)))
    assert owner.get('/api/conversations/' + str(root['id'])).status_code == 200


def test_delete_and_continue_serialize(isolated_database):
    owner, _ = account()
    root = turn(owner, 'Concurrent delete')
    with ThreadPoolExecutor(max_workers=2) as pool:
        deleted = pool.submit(remove, owner, root['id'])
        continued = pool.submit(owner.post, '/api/tasks', json=dict(
            prompt='Continue', parent_id=str(root['id']), idempotency_key=str(uuid4())))
    statuses = (deleted.result().status_code, continued.result().status_code)
    assert statuses in [(200, 404), (409, 200)], statuses


def test_subtasks_belong_to_the_deleted_conversation(isolated_database):
    from native_worker import running_task

    owner, user = account()
    root = turn(owner, 'Conversation with a part')
    part = running_task(user, delegated_by=root['id'], delegated_generation=1)
    assert remove(owner, part['id']).status_code == 404
    assert remove(owner, root['id']).status_code == 409
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed' WHERE id=%s", (part['id'],))
    assert remove(owner, root['id']).status_code == 200
    for job in (root, part):
        assert owner.get('/api/tasks/' + str(job['id'])).status_code == 404
    assert owner.get('/api/tasks?include_dismissed=true').json() == []


def test_delete_requires_session_and_csrf(isolated_database):
    owner, _ = account()
    root = turn(owner, 'CSRF protected')
    response = owner.delete('/api/conversations/' + str(root['id']), headers={'X-Lumen-CSRF': 'wrong'})
    assert response.status_code == 403
    assert owner.get('/api/conversations/' + str(root['id'])).status_code == 200
