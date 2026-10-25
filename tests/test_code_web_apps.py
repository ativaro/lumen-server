from uuid import uuid4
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
