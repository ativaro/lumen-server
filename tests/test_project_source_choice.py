"""Sources name the assignment they come from; a folder file can be left out of a project;
"all except" keeps chosen sources out of a conversation and its follow-ups."""
from uuid import uuid4

from database import connection
from test_auth import account
from rust_tool_fixture import invoke_project_read
from test_project_file_links import change_link, detail, file_project as file_project, source_page, upload


def exclude(client, project, folder, file, *, undo=False):
    revision = detail(client, project)['project']['revision']
    return client.request('DELETE' if undo else 'POST',
                          '/api/project-collections/' + project['id'] + '/folder-exclusions',
                          json={'revision': revision, 'folder_id': folder, 'file_id': file})


def sources(client, project):
    return {row['id']: row for row in source_page(client, project)['items']}


def test_folder_file_is_left_out_in_every_version_until_taken_back(file_project):
    owner, user, project = file_project
    folder = owner.post('/api/file-folders', json={'name': 'Sources'}).json()
    inner = owner.post('/api/file-folders', json={'name': 'Inner', 'parent_id': folder['id']}).json()
    kept = upload(owner, user, b'keep', name='Keep.txt', folder=folder['id'])
    gone = upload(owner, user, b'v1', name='Gone.txt', folder=inner['id'])
    direct = upload(owner, user, b'direct', name='Direct.txt')
    change_link(owner, project, folder['id'], kind='folder')
    change_link(owner, project, direct['id'])
    rows = sources(owner, project)
    assert rows[gone['id']]['link'] == {'kind': 'folder', 'resource_id': folder['id']}
    assert rows[direct['id']]['link'] == {'kind': 'file', 'resource_id': direct['id']}

    assert exclude(owner, project, folder['id'], direct['id']).status_code == 404
    response = exclude(owner, project, folder['id'], gone['id'])
    assert response.status_code == 200, response.text
    newer = upload(owner, user, b'v2', gone['id'], name='Gone.txt', folder=inner['id'])
    assert set(sources(owner, project)) == {kept['id'], direct['id']}
    denied = owner.post('/api/project-collections/' + project['id'] + '/source-preview',
                        json={'id': newer['id'], 'kind': 'file', 'revision': 2})
    assert denied.status_code in (403, 404, 409), denied.text
    assert owner.get('/api/files/' + newer['id'] + '/content').content == b'v2'

    # A direct link of the same file is its own assignment and stays a source.
    change_link(owner, project, newer['id'])
    assert sources(owner, project)[newer['id']]['link'] == {'kind': 'file', 'resource_id': newer['id']}
    change_link(owner, project, newer['id'], remove=True)
    assert newer['id'] not in sources(owner, project)

    response = exclude(owner, project, folder['id'], gone['id'], undo=True)
    assert response.status_code == 200, response.text
    assert sources(owner, project)[newer['id']]['link']['kind'] == 'folder'

    # The exceptions belong to the folder link and end with it.
    assert exclude(owner, project, folder['id'], gone['id']).status_code == 200
    change_link(owner, project, folder['id'], kind='folder', remove=True)
    with connection() as db:
        assert db.execute('SELECT count(*) AS n FROM project_folder_exclusions').fetchone()['n'] == 0
    change_link(owner, project, folder['id'], kind='folder')
    assert {kept['id'], newer['id']} <= set(sources(owner, project))


def task_row(identity):
    with connection() as db:
        return db.execute('SELECT * FROM tasks WHERE id=%s', (identity,)).fetchone()


def test_all_except_leaves_sources_out_of_conversation_and_followups(file_project):
    owner, user, project = file_project
    root = '/api/project-collections/' + project['id']
    notes = [owner.post('/api/documents', json=dict(title=f'Note {i:02}', body=f'Value {i}', ai_allowed=True)).json()
             for i in range(21)]
    for note in notes:
        change_link(owner, project, note['id'], kind='note')
    paper = upload(owner, user, b'v1', name='Paper.txt')
    change_link(owner, project, paper['id'])

    def ask(**extra):
        revision = detail(owner, project)['project']['revision']
        return owner.post(root + '/questions', json=dict(request_id=str(uuid4()), revision=revision, question='Was steht drin?',
                                                         project_chat=True, sources=extra.pop('sources', []), **extra))

    chosen = [dict(id=n['id'], kind='note', revision=n['revision']) for n in notes]
    assert ask(selected_sources=True, sources=chosen).status_code == 422
    assert ask(selected_sources=True, sources=chosen[:1], excluded=[dict(kind='note', id=notes[1]['id'])]).status_code == 422
    assert ask(excluded=[dict(kind='folder', id=str(uuid4()))]).status_code == 422

    left = [dict(kind='note', id=notes[3]['id']), dict(kind='file', id=paper['id'])]
    response = ask(excluded=left)
    assert response.status_code == 200, response.text
    first = response.json()['task']
    listing = invoke_project_read(task_row(first['id']), dict(project_id=project['id']), uuid4())
    assert {row['id'] for row in listing['sources']} == {n['id'] for n in notes} - {notes[3]['id']}
    assert all('link' not in row for row in listing['sources'])

    upload(owner, user, b'v2', paper['id'], name='Paper.txt')
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Erledigt' WHERE id=%s", (first['id'],))
    # Left out is not new: neither the source status nor the file offer brings it back, in no version.
    status = owner.get(root + '/conversations/' + first['id'] + '/source-status')
    assert status.status_code == 200, status.text
    assert status.json()['added'] == 0, status.json()
    offers = owner.get(root + '/conversations/' + first['id'] + '/file-updates')
    assert offers.status_code == 200, offers.text
    assert offers.json()['files'] == []
    child = owner.post('/api/tasks', json=dict(prompt='Weiter', parent_id=first['id'], idempotency_key=str(uuid4())))
    assert child.status_code == 200, child.text
    listing = invoke_project_read(task_row(child.json()['id']), dict(project_id=project['id']), uuid4())
    ids = {row['id'] for row in listing['sources'] if row['kind'] != 'conversation'}
    assert ids == {n['id'] for n in notes} - {notes[3]['id']}


def conversations(client, project):
    response = client.get('/api/project-collections/' + project['id'] + '/conversations')
    assert response.status_code == 200, response.text
    return {row['resource_id']: row for row in response.json()['items']}


def test_conversation_removed_as_source_stays_listed_and_is_added_again(file_project):
    owner, user, project = file_project
    root = '/api/project-collections/' + project['id']
    revision = detail(owner, project)['project']['revision']
    response = owner.post(root + '/questions', json=dict(request_id=str(uuid4()), revision=revision, question='Erste Frage',
                                                          project_chat=True, sources=[]))
    assert response.status_code == 200, response.text
    first = response.json()['task']
    conversation = first['conversation_id']
    with connection() as db:
        db.execute("UPDATE tasks SET state='completed',result='Antwort' WHERE id=%s", (first['id'],))
    assert sources(owner, project)[first['id']]['link'] == {'kind': 'conversation', 'resource_id': conversation}
    assert conversations(owner, project)[conversation]['source'] is True

    change_link(owner, project, conversation, kind='conversation', remove=True)
    assert first['id'] not in sources(owner, project)
    listed = conversations(owner, project)[conversation]
    assert listed['source'] is False and listed['available'] and listed['resource']['title']

    # Continuing the conversation does not make it a source again.
    child = owner.post('/api/tasks', json=dict(prompt='Weiter', parent_id=first['id'], idempotency_key=str(uuid4())))
    assert child.status_code == 200, child.text
    assert conversations(owner, project)[conversation]['source'] is False
    assert not [row for row in detail(owner, project)['links'] if row['kind'] == 'conversation']

    change_link(owner, project, conversation, kind='conversation')
    assert conversations(owner, project)[conversation]['source'] is True
    assert sources(owner, project)[first['id']]['link']['resource_id'] == conversation
    stranger, _ = account()
    assert stranger.get(root + '/conversations').status_code == 404
