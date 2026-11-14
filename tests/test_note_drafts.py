import pytest








def test_draft_api_requires_auth_csrf_and_mobile_notes_grant(isolated_database):
    from fastapi.testclient import TestClient
    from gateway_app import app
    from database import connection
    from test_mobile_scopes import paired_mobile
    owner, user, mobile, identity = paired_mobile()
    payload = {'body': 'Original', 'action': 'add', 'tag': 'Plan'}
    route = '/api/note-drafts/tags'
    anonymous = TestClient(app, headers={'Origin': 'http://testserver'})
    assert anonymous.post(route, json=payload).status_code in (401, 403)
    csrf = owner.headers.pop('X-Lumen-CSRF')
    assert owner.post(route, json=payload).status_code == 403
    owner.headers['X-Lumen-CSRF'] = csrf
    access = '/api/devices/' + identity + '/data-access'
    owner.put(access, json={'areas': ['notes'], 'revision': owner.get(access).json()['revision']}).raise_for_status()
    result = mobile.post(route, json=payload)
    assert result.status_code == 200, result.text
    assert result.json()['tags'] == ['plan']
    assert result.json()['body'].endswith('Original')
    assert mobile.post(route, json={**payload, 'tag': 'bad//tag'}).status_code == 422
    assert owner.post(route, json={**payload, 'body': 'x' * 200001}).status_code == 422
    with connection(user['id']) as db:
        assert db.execute('SELECT count(*) n FROM documents').fetchone()['n'] == 0
    owner.put(access, json={'areas': ['drive'], 'revision': owner.get(access).json()['revision']}).raise_for_status()
    assert mobile.post(route, json=payload).status_code == 403
