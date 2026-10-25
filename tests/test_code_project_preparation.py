"""Prepared code is immutable evidence until the owner explicitly applies it."""
from uuid import uuid4

import pytest

from server.db import connection
from server import code_project_storage as snapshots
from test_code_project_runs import case, start, running, native_device, grant_native
from test_code_project_readers import publish, credential


def path(case, run):
    return '/api/code-library/' + case[4]['id'] + '/coding-runs/' + str(run['id'])


def body(case, result):
    return dict(entry_revision=case[4]['revision'], repo_revision=case[5]['revision'],
                sha256=result['manifest']['source_sha256'])


def head(case):
    with connection(case[1]['id']) as db:
        return db.execute('SELECT * FROM code_project_repos WHERE entry_id=%s', (case[4]['id'],)).fetchone()


def test_successful_computation_is_prepared_and_preserves_original_head(case):
    _, run, result, files, _, _ = publish(case)
    assert head(case)['revision'] == 1
    assert snapshots.load(head(case)['snapshot']) == {'main.py': 'value=1\n'}
    assert result['manifest']['publication'] == 'prepared'
    assert result['manifest']['proposed_repo_revision'] == 2
    assert 'result_repo_revision' not in result['manifest']
    response = case[0].get(path(case, run), params={'entry_revision': 1})
    assert response.status_code == 200, response.text
    assert response.json()['publication'] == 'prepared' and response.json()['files'] == files


def test_explicit_apply_is_exact_idempotent_and_the_only_head_publication(case):
    _, run, result, files, _, _ = publish(case)
    original = head(case)
    route = path(case, run) + '/apply'
    data = body(case, result)
    wrong = case[0].post(route, json={**data, 'sha256': '0' * 64})
    assert wrong.status_code == 409 and head(case) == original
    response = case[0].post(route, json=data)
    assert response.status_code == 200, response.text
    assert response.json()['publication'] == 'applied' and response.json()['applied_revision'] == 2
    assert snapshots.load(head(case)['snapshot']) == files
    assert case[0].post(route, json=data).json() == response.json()
    assert head(case)['revision'] == 2
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM events WHERE kind='code.applied'").fetchone()['n'] == 1


def test_prepared_candidates_do_not_overwrite_a_more_recent_explicit_apply(case):
    _, first, result, files, _, _ = publish(case)
    _, second, other, _, _, _ = publish(case)
    assert case[0].post(path(case, first) + '/apply', json=body(case, result)).status_code == 200
    response = case[0].post(path(case, second) + '/apply', json=body(case, other))
    assert response.status_code == 409
    assert head(case)['revision'] == 2 and snapshots.load(head(case)['snapshot']) == files
    with connection(case[1]['id']) as db:
        assert db.execute('SELECT applied_revision FROM code_project_runs WHERE id=%s', (second['id'],)).fetchone()['applied_revision'] is None


def test_foreign_reader_cannot_inspect_or_apply_a_prepared_candidate(case):
    _, run, result, _, _, _ = publish(case)
    assert case[2].get(path(case, run), params={'entry_revision': 1}).status_code == 404
    assert case[2].post(path(case, run) + '/apply', json=body(case, result)).status_code == 404
    assert head(case)['revision'] == 1


def test_original_device_regrant_does_not_revive_apply_even_in_owner_browser(case):
    from server.devices import token_user
    device = native_device(case[0], ['code', 'tasks', 'artifacts'])
    local = case[0], token_user(device['token']), *case[2:]
    _, run, result, _, _, _ = publish(local)
    grant_native(case[0], device['id'], ['code'])
    grant_native(case[0], device['id'], ['code', 'tasks', 'artifacts'])
    response = case[0].post(path(case, run) + '/apply', json=body(case, result))
    assert response.status_code == 403 and head(case)['revision'] == 1


@pytest.mark.parametrize('channel', ['browser', 'code', 'native'])
def test_init_uses_actual_request_and_encrypted_publication_contract(case, channel):
    client, user, _ = credential(case, channel, ['code', 'tasks', 'artifacts'])
    entry = case[0].post('/api/code-library', json={'kind': 'code', 'title': 'Lumen neue Quellen'}).json()
    prefix = '/bridge' if channel == 'native' else '/api'
    url = prefix + '/code-library/' + entry['id'] + '/sources'
    files = {'main.py': 'value=3\n'}
    response = client.post(url, json={'entry_revision': entry['revision'], 'files': files})
    assert response.status_code == 200, response.text
    assert response.json()['files'] == files and response.headers['cache-control'] == 'no-store'
    assert client.post(url, json={'entry_revision': entry['revision'], 'files': files}).status_code == 409
    with connection() as db:
        repo = db.execute('SELECT snapshot FROM code_project_repos WHERE entry_id=%s', (entry['id'],)).fetchone()
        assert db.execute('SELECT header FROM storage_objects WHERE target_id=%s AND key=%s',
                          (repo['snapshot']['storage_target'], repo['snapshot']['object_key'])).fetchone()['header']
        assert not db.execute('SELECT 1 FROM storage_gc WHERE target_id=%s AND key=%s',
                              (repo['snapshot']['storage_target'], repo['snapshot']['object_key'])).fetchone()


def test_unsuccessful_or_tampered_evidence_never_applies(case):
    _, run, result, _, _, _ = publish(case)
    with connection() as db:
        db.execute('UPDATE files SET size=size+1 WHERE id=%s', (result['artifact_id'],))
    response = case[0].post(path(case, run) + '/apply', json=body(case, result))
    assert response.status_code == 409 and head(case)['revision'] == 1


def test_real_isolated_edit_diff_test_prepare_review_apply(case, monkeypatch):
    """Actual host isolator; the model/queue entry is deliberately not yet exposed."""
    import json
    import os
    import tempfile
    from pathlib import Path
    from server.code_project_tools import working
    from server.code_project_exec import execute
    from server import code_project_results as results
    run = start(case); running(run)
    with tempfile.TemporaryDirectory(dir=os.environ['LUMEN_TEST_SOURCE_OBJECTS']) as directory:
        root = Path(directory)
        (root / '.lumen-storage').write_text('synthetic-code-work')
        roots = json.loads(os.environ['LUMEN_STORAGE_ROOTS'])
        roots['synthetic-code-work'] = {'path': str(root), 'marker': 'synthetic-code-work', 'coding': True}
        monkeypatch.setenv('LUMEN_STORAGE_ROOTS', json.dumps(roots))
        monkeypatch.setenv('LUMEN_CODING_WORK_ROOT', 'synthetic-code-work')
        with working(run['task_id'], run['generation'], case[1]['id']) as (before, after, bound):
            after.write('main.py', 'value=2\n', after.read('main.py')['sha256'])
            after.write('tests/test_value.py', 'import unittest\nfrom main import value\nclass Check(unittest.TestCase):\n def test_value(self): self.assertEqual(value,2)\n', None)
            diff = execute(before, after, 'diff', after.check)
            test = execute(before, after, 'test_python', after.check)
            assert diff['exit_code'] == 1 and test['exit_code'] == 0, test['output']
            with connection(case[1]['id']) as db:
                result = results.finalize(db, run['task_id'], run['generation'], after.snapshot(), diff, test)
        assert sorted((root / 'coding-work').iterdir()) == [root / 'coding-work' / '.slot']
    assert head(case)['revision'] == 1
    review = case[0].get(path(case, run), params={'entry_revision': 1})
    assert review.status_code == 200, review.text
    assert review.json()['publication'] == 'prepared' and '+value=2' in review.json()['manifest']['diff']['output']
    response = case[0].post(path(case, run) + '/apply', json=body(case, result))
    assert response.status_code == 200, response.text
    assert head(case)['revision'] == 2 and snapshots.load(head(case)['snapshot'])['main.py'] == 'value=2\n'


@pytest.mark.parametrize('missing', ['code', 'tasks', 'artifacts'])
def test_mobile_source_write_stays_closed_without_each_required_grant(case, missing):
    client, _, _ = credential(case, 'mobile', [area for area in ('code', 'tasks', 'artifacts') if area != missing])
    entry = case[0].post('/api/code-library', json={'kind': 'code', 'title': 'Not initialized', 'definition': {}}).json()
    response = client.post('/api/code-library/' + case[4]['id'] + '/sources',
        json={'entry_revision': 1, 'files': {'main.py': 'must not write'}})
    assert response.status_code == 403 and head(case)['revision'] == 1
    response = client.post('/api/code-library/' + entry['id'] + '/sources',
        json={'entry_revision': entry['revision'], 'files': {'main.py': 'must not initialize'}})
    assert response.status_code == 403
    with connection() as db:
        assert not db.execute('SELECT 1 FROM code_project_repos WHERE entry_id=%s', (entry['id'],)).fetchone()


def test_expired_current_request_rolls_back_apply_after_actual_candidate_read(case, monkeypatch):
    import time
    from server import code_project_results as results
    _, run, result, _, _, _ = publish(case)
    actual = results.read
    def delayed(*args, **kwargs):
        value = actual(*args, **kwargs)
        time.sleep(.6)
        return value
    monkeypatch.setattr(results, 'read', delayed)
    with connection() as db:
        db.execute("UPDATE sessions SET expires=clock_timestamp()+interval '400 milliseconds' WHERE user_id=%s AND csrf=%s",
                   (case[1]['id'], case[0].headers['X-Lumen-CSRF']))
    response = case[0].post(path(case, run) + '/apply', json=body(case, result))
    assert response.status_code == 403 and head(case)['revision'] == 1
    with connection() as db:
        assert db.execute('SELECT applied_revision FROM code_project_runs WHERE id=%s', (run['id'],)).fetchone()['applied_revision'] is None
        assert not db.execute("SELECT 1 FROM events WHERE kind='code.applied'").fetchone()


def test_failed_test_candidate_is_reviewable_but_cannot_be_applied(case):
    from server import code_project_results as results
    _, _, _, files, diff, test = publish(case)
    run = start(case); running(run)
    with connection(case[1]['id']) as db:
        value = results.finalize(db, run['task_id'], run['generation'], files, diff, {**test, 'exit_code': 1})
    response = case[0].get(path(case, run), params={'entry_revision': 1})
    assert response.status_code == 200 and response.json()['publication'] == 'rejected'
    assert case[0].post(path(case, run) + '/apply', json=body(case, value)).status_code == 409
    assert head(case)['revision'] == 1
