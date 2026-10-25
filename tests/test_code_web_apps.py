from uuid import uuid4
from datetime import datetime, timedelta, timezone
from fastapi import HTTPException
from server.db import connection
from server import code_project_runs as runs, code_project_results as results
from test_code_project_runs import case as _case, start, running

case = _case


def web_case(case):
    a, user, b, foreign, _, _ = case
    item = a.post('/api/code-library', json=dict(kind='code', title='Lumen Web fixture', definition={})).json()
    with connection(user['id']) as db:
        head = runs.initialize(db, item['id'], user, {'index.html': '<h1>Private fixture</h1>'}, entry_revision=item['revision'])
    url = f"/api/code-library/{item['id']}/code-document?entry_revision={item['revision']}&repo_revision={head['revision']}&sha256={head['snapshot']['sha256']}&channel={uuid4().hex}"
    return item, head, url


def test_preview_pins_owner_revision_digest_and_sandbox(case):
    a, _, b, _, _, _ = case
    item, head, url = web_case(case)
    response = a.get(url)
    assert response.status_code == 200, response.text
    assert 'Private fixture' in response.text
    assert "sandbox allow-scripts allow-forms" in response.headers['content-security-policy']
    assert "connect-src 'none'" in response.headers['content-security-policy']
    assert response.headers['cache-control'] == 'no-store'
    assert b.get(url).status_code == 404
    assert a.get(url.replace(head['snapshot']['sha256'], '0' * 64)).status_code == 409
    assert a.get(url.replace('repo_revision=1', 'repo_revision=2')).status_code == 409
    assert a.get(url + '&unknown=1').status_code == 422
    assert a.get(url.replace('channel=', 'channel=invalid')).status_code == 422
    with connection() as db:
        db.execute('UPDATE code_library SET archived=true WHERE id=%s', (item['id'],))
    assert a.get(url).status_code == 409


def test_candidate_preview_never_publishes_project_files(case):
    a, user, _, _, item, head = case
    run = start(case)
    running(run)
    with connection(user['id']) as db:
        value = results.finalize_text(db, run['task_id'], run['generation'], {'index.html': '<h1>Candidate only</h1>'}, reason='not_requested')
    sha = value['manifest']['source_sha256']
    url = f"/api/code-library/{item['id']}/code-document?entry_revision={item['revision']}&repo_revision={head['revision']}&sha256={sha}&run_id={run['id']}&channel={uuid4().hex}"
    response = a.get(url)
    assert response.status_code == 200, response.text
    assert 'Candidate only' in response.text
    assert case[2].get(url).status_code == 404
    assert a.get(url.replace(str(run['id']), str(uuid4()))).status_code == 404
    assert a.get(url.replace(sha, '0'*64)).status_code == 409
    assert a.get(url.replace('repo_revision=1', 'repo_revision=2')).status_code == 409
    with connection(user['id']) as db:
        assert db.execute('SELECT revision FROM code_project_repos WHERE entry_id=%s', (item['id'],)).fetchone()['revision'] == 1


def test_private_publication_is_pinned_idempotent_and_versioned(case):
    a, user, b, _, _, _ = case
    item, head, _ = web_case(case)
    base = '/api/code-library/' + item['id']
    body = dict(entry_revision=1, repo_revision=1, sha256=head['snapshot']['sha256'], app_revision=0)
    assert b.post(base+'/publish-app', json=body).status_code == 404
    assert a.post(base+'/publish-app', json={**body, 'sha256': '0'*64}).status_code == 409
    response = a.post(base+'/publish-app', json=body)
    assert response.status_code == 200, response.text
    app = response.json()
    assert app['kind'] == 'app' and app['definition']['html'] == '<h1>Private fixture</h1>'
    assert a.post(base+'/publish-app', json=body).json()['id'] == app['id']
    assert b.get('/api/code-library/'+app['id']).status_code == 404
    with connection(user['id']) as db:
        from server.code_project_storage import store
        with store(db, item['id'], {'index.html': '<h1>Second version</h1>'}) as snapshot:
            from psycopg.types.json import Jsonb
            db.execute('UPDATE code_project_repos SET snapshot=%s,revision=2 WHERE entry_id=%s', (Jsonb(snapshot), item['id']))
            body.update(repo_revision=2, sha256=snapshot['sha256'])
    assert a.post(base+'/publish-app', json=body).status_code == 409
    response = a.post(base+'/publish-app', json={**body, 'app_revision': app['revision']})
    assert response.status_code == 200, response.text
    assert response.json()['revision'] == 2
    prior = a.get('/api/code-library/'+app['id']+'/app-versions/1')
    assert prior.status_code == 200 and prior.json()['html'] == '<h1>Private fixture</h1>'
    assert a.get(base+'/published-app?entry_revision=1').json()['revision'] == 2


def test_desktop_app_can_preview_publish_and_use_only_granted_lumen_actions(case, monkeypatch):
    from test_code_project_readers import credential
    a = case[0]
    item, head, url = web_case(case)
    limited, _, _ = credential(case, 'code', ['code', 'tasks', 'artifacts'])
    assert limited.get(url).status_code == 200
    body = dict(entry_revision=1, repo_revision=1, sha256=head['snapshot']['sha256'], app_revision=0)
    response = limited.post('/api/code-library/'+item['id']+'/publish-app', json=body)
    assert response.status_code == 200, response.text
    app = response.json()
    base = '/api/code-library/'+app['id']
    assert limited.get('/api/code-library/'+item['id']+'/published-app?entry_revision=1').status_code == 200
    assert limited.get(base+'/document?revision=1&channel='+uuid4().hex).status_code == 200
    assert limited.get(base+'/document?revision=2').status_code == 409
    example = dict(id=uuid4().hex, name='Visible result', expect='Private fixture', fields=[])
    stored = limited.put(base+'/app-tests', json={'revision': 0, 'cases': [example]})
    assert stored.status_code == 200, stored.text
    assert limited.get(base+'/app-tests').json()['revision'] == 1
    assert limited.put(base+'/app-tests', json={'revision': 0, 'cases': [example]}).status_code == 409
    note = dict(app_revision=1, operation_id=str(uuid4()), title='Reviewed app result', body='Explicitly reviewed text')
    assert limited.post(base+'/app-note', json=note).status_code == 403
    full, _, _ = credential(case, 'code', ['code', 'tasks', 'artifacts', 'memory', 'notes', 'projects', 'notifications'])
    assert full.post('/api/documents', json={'title': 'Wrong app scope'}).status_code == 403
    source = a.post('/api/documents', json={'title': 'Selected app source', 'body': 'Own source text', 'ai_allowed': True}).json()
    assert limited.post(base+'/app-source', json={'id': source['id'], 'kind': 'note', 'revision': source['revision']}).status_code == 403
    copied = full.post(base+'/app-source', json={'id': source['id'], 'kind': 'note', 'revision': source['revision']})
    assert copied.status_code == 200 and copied.json()['text'] == 'Own source text'
    saved = full.post(base+'/app-note', json=note)
    assert saved.status_code == 200, saved.text
    assert saved.json()['ai_allowed'] is False
    assert full.post(base+'/app-note', json=note).json()['id'] == saved.json()['id']
    assert full.post(base+'/app-note', json={**note, 'body': 'Changed content'}).status_code == 409
    assert full.post(base+'/app-note', json={**note, 'app_revision': 2}).status_code == 409
    project = a.post('/api/project-collections', json={'id': str(uuid4()), 'title': 'Synthetic reminder target'}).json()
    reminder = dict(app_revision=1, operation_id=str(uuid4()), project_id=project['id'],
                    title='Review the app result', due=(datetime.now(timezone.utc)+timedelta(hours=1)).isoformat())
    assert limited.post(base+'/app-reminder', json=reminder).status_code == 403
    result = full.post(base+'/app-reminder', json=reminder)
    assert result.status_code == 200, result.text
    assert result.json()['reminder'] is not None
    assert full.post(base+'/app-reminder', json=reminder).json()['id'] == result.json()['id']
    assert full.post(base+'/app-reminder', json={**reminder, 'due': '2000-01-01T00:00:00Z'}).status_code == 422
    from server import project_tasks
    def fail_reminder(*args, **kwargs):
        raise HTTPException(409, 'Synthetic reminder failure')
    with connection() as db:
        before = db.execute('SELECT count(*) n FROM project_items WHERE project_id=%s', (project['id'],)).fetchone()['n']
    monkeypatch.setattr(project_tasks, 'set_reminder', fail_reminder)
    failed = full.post(base+'/app-reminder', json={**reminder, 'operation_id': str(uuid4())})
    assert failed.status_code == 409
    with connection() as db:
        assert db.execute('SELECT count(*) n FROM project_items WHERE project_id=%s', (project['id'],)).fetchone()['n'] == before
