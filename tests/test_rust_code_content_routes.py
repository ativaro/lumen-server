"""Native owners of the last Python-only account preference and paired project task routes."""
from uuid import uuid4

from server.db import connection
from test_auth import account
from test_projects import collection, create, save
from test_project_sync import paired
from test_rust_api import rust_server as rust_server


def test_paired_project_task_cancel_and_rerun_keep_project_and_task_grants(rust_server):
    owner, user = account()
    project = collection(owner)['id']
    parent = create(owner, project, project, 'Preparation')
    item = create(owner, project, parent['id'], 'Analysis', 'analysis')
    item = save(owner, project, item, goal='Summarize the evidence.').json()
    task = owner.post(f"/api/projects/{project}/items/{item['id']}/runs", json={'revision': item['revision'], 'request_id': str(uuid4())})
    assert task.status_code == 200, task.text
    task = task.json()
    path = f"/bridge/projects/{project}/tasks/{task['id']}"
    limited, _ = paired(owner, ['projects'])
    reader, device = paired(owner, ['projects', 'tasks'])
    denied = rust_server.post(path + '/cancel', headers=dict(limited.headers))
    assert denied.status_code == 403 and denied.json()['detail'] == 'Diese Gerätefähigkeit ist nicht freigegeben.'
    other = collection(owner)['id']
    foreign = rust_server.post(f"/bridge/projects/{other}/tasks/{task['id']}/cancel", headers=dict(reader.headers))
    assert foreign.status_code == 404 and foreign.json()['detail'] == 'Auftrag gehört nicht zu diesem Projekt.'
    missing = rust_server.post(f"/bridge/projects/{project}/tasks/{uuid4()}/cancel", headers=dict(reader.headers))
    assert missing.status_code == 404 and missing.json()['detail'] == 'Auftrag nicht gefunden.'
    cancelled = rust_server.post(path + '/cancel', headers=dict(reader.headers))
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()['id'] == task['id'] and cancelled.json()['state'] == 'cancelled'
    request = str(uuid4())
    body = {'revision': cancelled.json()['revision'], 'request_id': request}
    assert rust_server.post(path + '/rerun', headers=dict(limited.headers), json=body).status_code == 403
    rerun = rust_server.post(path + '/rerun', headers=dict(reader.headers), json=body)
    assert rerun.status_code == 200, rerun.text
    fresh = rerun.json()
    assert fresh['id'] != task['id'] and fresh['rerun_of'] == task['id']
    assert rust_server.post(path + '/rerun', headers=dict(reader.headers), json=body).json()['id'] == fresh['id']
    with connection() as db:
        db.execute('UPDATE devices SET revoked=true WHERE id=%s', (device['id'],))
    assert rust_server.post(path + '/cancel', headers=dict(reader.headers)).status_code == 401


def test_account_preferences_stay_out_of_app_and_mobile_sessions():
    from test_desktop_app_scopes import app_client, grant_all
    from test_mobile_scopes import paired_mobile
    _, user, device, native = grant_all()
    app = app_client(native, user, device, 'notes')
    denied = app.get('/api/sync-preferences')
    assert denied.status_code == 403 and denied.json()['detail'] == 'Dieser Zugriff ist für die Lumen-App-Sitzung nicht freigegeben.'
    _, _, mobile, _ = paired_mobile()
    denied = mobile.get('/api/sync-preferences')
    assert denied.status_code == 403 and denied.json()['detail'] == 'Dieser Bereich ist für dieses mobile Gerät nicht freigegeben.'
