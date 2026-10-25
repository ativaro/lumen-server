"""Account task contracts with direct owners and real project collaboration."""
from uuid import uuid4
import pytest
from fastapi import HTTPException
from server import jobs
from server.db import connection
from server.data_ownership import DataOwner
from test_auth import account

pytestmark = pytest.mark.usefixtures("isolated_database")


def submit(client, **fields):
    return client.post('/api/tasks', json={
        'prompt': 'Synthetic account task', 'idempotency_key': str(uuid4()), **fields,
    })


def project_conversation(owner, guest, role='reader'):
    identity = uuid4()
    with connection() as db:
        db.execute("INSERT INTO project_collections(id,title,owner_id) VALUES(%s,'Project conversation',%s)",
                   (identity, owner['id']))
        db.execute('INSERT INTO project_collection_members VALUES(%s,%s,%s)', (identity, guest['id'], role))
    task = jobs.submit(jobs.NewTask(data_owner=DataOwner(owner['id'],identity), prompt='Preserved conversation',
                                   idempotency_key=str(uuid4())), owner)
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Preserved reply' WHERE id=%s", (task['id'],))
    return task


def test_new_task_personal_idempotent_and_not_selectable():
    client, user = account()
    other, outsider = account()
    key = str(uuid4())
    result = submit(client, idempotency_key=key)
    assert result.status_code == 200, result.text
    row = result.json()
    assert row['can_write'] is True
    assert 'workspace_id' not in row and 'workspace_title' not in row
    assert submit(client, idempotency_key=key).json()['id'] == row['id']
    assert submit(client, idempotency_key=key, prompt='Changed').status_code == 409
    assert submit(client, workspace_id=str(outsider['id'])).status_code == 422
    assert other.get('/api/tasks/' + row['id']).status_code == 404
    with connection(user['id']) as db:
        saved = db.execute('SELECT data_owner FROM tasks WHERE id=%s', (row['id'],)).fetchone()
    assert saved['data_owner'] == DataOwner(user['id'])


def test_account_lists_preserve_project_access_and_revocation():
    _, owner = account()
    reader_client, reader = account()
    outsider, _ = account()
    task = project_conversation(owner, reader)
    own = submit(reader_client).json()
    rows = reader_client.get('/api/tasks').json()
    assert {str(task['id']), own['id']} <= {row['id'] for row in rows}
    legacy = next(row for row in rows if row['id'] == str(task['id']))
    assert legacy['can_write'] is False
    assert all('workspace_id' not in row for row in rows)
    assert outsider.get('/api/tasks/' + str(task['id'])).status_code == 404
    assert submit(reader_client, parent_id=str(task['id'])).status_code == 403
    conversations = reader_client.get('/api/conversations').json()['items']
    assert str(task['id']) in {row['id'] for row in conversations}
    assert all('workspace_id' not in row and 'can_write' in row for row in conversations)
    with connection() as db:
        db.execute('DELETE FROM project_collection_members WHERE project_id=%s AND user_id=%s',
                   (task['data_owner'].project_id, reader['id']))
    assert reader_client.get('/api/tasks/' + str(task['id'])).status_code == 404
    assert str(task['id']) not in {row['id'] for row in reader_client.get('/api/tasks').json()}


def test_followup_uses_parent_identity_and_existing_rights():
    _, owner = account()
    editor_client, editor = account()
    outsider, _ = account()
    task = project_conversation(owner, editor, 'editor')
    assert submit(outsider, parent_id=str(task['id'])).status_code == 404
    result = submit(editor_client, parent_id=str(task['id']))
    assert result.status_code == 200, result.text
    row = jobs.get_task(result.json()['id'], editor)
    assert row['data_owner'] == task['data_owner']
    assert row['conversation_id'] == task['conversation_id']
    assert submit(editor_client, parent_id=str(task['id'])).status_code == 409


def test_unavailable_personal_owner_does_not_break_existing_conversation(monkeypatch):
    client, user = account()
    _, person = account()
    task = project_conversation(user, person)
    def unavailable(_user):
        raise HTTPException(409, 'No unique destination')
    monkeypatch.setattr(jobs, 'personal_owner', unavailable)
    assert submit(client).status_code == 409
    assert client.get('/api/tasks/' + str(task['id'])).status_code == 200
    assert submit(client, parent_id=str(task['id'])).status_code == 200


def test_explicit_missing_media_does_not_fall_back():
    client, _ = account()
    result = submit(client, media_file=str(uuid4()), kind='transcription')
    assert result.status_code == 404, result.text


def test_conversation_paging_spans_authorized_sources():
    client, user = account()
    _, guest = account()
    legacy = project_conversation(user, guest)
    for _ in range(7):
        assert submit(client).status_code == 200
    first = client.get('/api/conversations').json()
    second = client.get('/api/conversations', params={'before': first['next']}).json()
    assert len(first['items']) == 5 and len(second['items']) == 3
    assert second['next'] is None
    assert len({row['id'] for row in first['items'] + second['items']}) == 8
    assert str(legacy['id']) in {row['id'] for row in second['items']}


def test_public_request_has_no_workspace_contract():
    assert 'workspace_id' not in jobs.TaskRequest.model_json_schema()['properties']


def test_model_choice_uses_account_provider_catalog(monkeypatch):
    client, user = account()
    def models(user):
        return [{"id": "fixture/model"}]
    monkeypatch.setattr('server.engine.models', models)
    assert submit(client, model='fixture/model').status_code == 200
    assert submit(client, model='fixture/unavailable').status_code == 400


def test_public_routes_are_account_or_resource_scoped():
    from server.app import app
    schema = app.openapi()
    definitions = schema.get('components', {}).get('schemas', {})
    def old_fields(node, seen=()):
        if not isinstance(node, dict):
            return []
        if '$ref' in node:
            name = node['$ref'].split('/')[-1]
            return [] if name in seen else old_fields(definitions.get(name, {}), seen + (name,))
        found = [key for key in node.get('properties', {}) if key in ('workspace', 'workspace_id', 'workspaces')]
        for field in node.get('properties', {}).values():
            found += old_fields(field, seen)
        for key in ('allOf', 'anyOf', 'oneOf'):
            for value in node.get(key, []):
                found += old_fields(value, seen)
        return found
    remnants = []
    for path, methods in schema['paths'].items():
        for method, operation in methods.items():
            fields = [p['name'] for p in operation.get('parameters', []) if 'workspace' in p['name']]
            for content in operation.get('requestBody', {}).get('content', {}).values():
                fields += old_fields(content.get('schema', {}))
            if fields or 'workspace' in path:
                remnants.append((method, path, fields))
    assert not remnants, remnants


def test_native_model_catalogue_uses_account_and_device_grant(monkeypatch):
    from test_project_sync import paired
    owner, user = account()
    device, _ = paired(owner, ['tasks'])
    denied, _ = paired(owner, [])
    seen = []
    def catalogue(*, user):
        seen.append(str(user['id']))
        return [{'id': 'fixture/native'}]
    monkeypatch.setattr('server.engine.models', catalogue)
    monkeypatch.setattr('server.engine.load_config', lambda identity: {'model': 'fixture/native'})
    response = device.get('/bridge/models')
    assert response.status_code == 200, response.text
    assert response.json() == {'selected': 'fixture/native', 'items': [{'id': 'fixture/native'}]}
    assert seen == [str(user['id'])]
    assert denied.get('/bridge/models').status_code == 403
    assert len(seen) == 1


def test_media_library_filters_shared_result_audience_before_limit():
    from server import media
    owner, user = account()
    _, reader = account()
    target = project_conversation(user, reader)['data_owner']
    shared = uuid4()
    with connection() as db:
        db.execute("""INSERT INTO files(id,family,data_owner,author_id,name,mime,size,sha256)
            SELECT id,id,%s,%s,'Private recording ' || id::text,'audio/wav',0,%s
            FROM (SELECT gen_random_uuid() id FROM generate_series(1,200)) fixture""", (DataOwner(user['id']),user['id'],'0'*64))
        db.execute("""INSERT INTO files(id,family,data_owner,author_id,name,mime,size,sha256,created)
            VALUES(%s,%s,%s,%s,'Shared recording','audio/wav',0,%s,now()-interval '1 day')""", (shared,shared,target,user['id'],'0'*64))
    assert len(owner.get('/api/media/library').json()) == 200
    rows = media.list_library(user, destination=target)
    assert [row['id'] for row in rows] == [shared]
    assert 'workspace_id' not in rows[0]
