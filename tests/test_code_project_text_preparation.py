"""Text-only work is a real candidate, never a claim of an executed test."""
import pytest
from fastapi import HTTPException
from server import code_project_results as results
from server.db import connection
from test_code_project_runs import case, start, running
from test_code_project_preparation import path, body, head


def prepare(case):
    run = start(case); running(run)
    files = {'main.py': 'value=2\n', 'new.txt': 'Neue echte Datei\n'}
    with connection(case[1]['id']) as db:
        value = results.finalize_text(db, run['task_id'], run['generation'], files, reason='isolation_unavailable')
    return run, value, files


def test_real_text_diff_and_unexecuted_status_are_reviewed_then_explicitly_applied(case):
    run, value, files = prepare(case)
    review = case[0].get(path(case, run), params={'entry_revision': 1})
    assert review.status_code == 200, review.text
    report = review.json()['manifest']
    assert report['test']['operation'] == 'not_run' and report['test']['reason'] == 'isolation_unavailable'
    assert report['profile'] == 'text-v1' and report['publication'] == 'prepared_unverified'
    assert '-value=1' in report['diff']['output'] and '+value=2' in report['diff']['output']
    assert '+Neue echte Datei' in report['diff']['output'] and head(case)['revision'] == 1
    route = path(case, run) + '/apply'
    response = case[0].post(route, json=body(case, value))
    assert response.status_code == 409 and head(case)['revision'] == 1
    response = case[0].post(route, json={**body(case, value), 'confirm_unverified': True})
    assert response.status_code == 200, response.text
    from server.code_project_storage import load
    assert load(head(case)['snapshot']) == files


def test_text_diff_cannot_be_supplied_or_tampered_by_the_model(case):
    run = start(case); running(run)
    files = {'main.py': 'value=2\n'}
    diff, test = results.text_receipts(run, files, reason='isolation_unavailable')
    with pytest.raises(HTTPException) as error:
        with connection(case[1]['id']) as db:
            results.finalize(db, run['task_id'], run['generation'], files, {**diff, 'output': 'invented passed tests'}, test)
    assert error.value.status_code == 409 and head(case)['revision'] == 1
    with connection() as db:
        assert db.execute('SELECT result_snapshot FROM code_project_runs WHERE id=%s', (run['id'],)).fetchone()['result_snapshot'] is None


def test_unknown_unexecuted_reason_cannot_become_an_execution_receipt(case):
    run = start(case); running(run)
    with pytest.raises(HTTPException) as error:
        with connection(case[1]['id']) as db:
            results.finalize_text(db, run['task_id'], run['generation'], {'main.py': 'value=2\n'}, reason='Tests bestanden')
    assert error.value.status_code == 422 and head(case)['revision'] == 1
