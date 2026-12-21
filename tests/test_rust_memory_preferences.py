"""Memory consent stays private and revision bound across the native boundary."""
from concurrent.futures import ThreadPoolExecutor

from test_auth import account
from test_rust_api import auth, rust_server as rust_server


def test_native_preferences_defaults_validation_and_isolation(rust_server):
    owner, _ = account()
    stranger, _ = account()
    url = '/api/memory/preferences'
    initial = owner.get(url).json()
    assert rust_server.get(url, headers=auth(owner)).json() == initial
    changed = rust_server.put(url, headers=auth(owner), json={**initial, 'enabled': True})
    assert changed.status_code == 200, changed.text
    assert changed.json() == {**initial, 'enabled': True, 'revision': 1}
    assert rust_server.get(url, headers=auth(stranger)).json() == initial
    assert rust_server.put(url, headers=auth(owner), json=initial).status_code == 409
    for bad in ({**changed.json(), 'enabled': 1}, {**changed.json(), 'extra': True},
                {**changed.json(), 'revision': -1}):
        assert rust_server.put(url, headers=auth(owner), json=bad).status_code == 422
    headers = auth(owner)
    headers.pop('X-Lumen-CSRF')
    assert rust_server.put(url, headers=headers, json=changed.json()).status_code == 403


def test_native_preferences_concurrent_compare_and_set(rust_server):
    owner, _ = account()
    url = '/api/memory/preferences'
    initial = owner.get(url).json()
    with ThreadPoolExecutor(2) as pool:
        responses = list(pool.map(lambda _: rust_server.put(url, headers=auth(owner), json=initial), range(2)))
    assert sorted(r.status_code for r in responses) == [200, 409]
    assert rust_server.get(url, headers=auth(owner)).json()['revision'] == 1


def test_native_review_and_atomic_memory_consent(rust_server):
    owner, _ = account()
    stranger, _ = account()
    docs = [owner.post('/api/documents', json=dict(kind='memory', title=f'Fact {i}', body='Synthetic')).json()
            for i in range(2)]
    url = '/api/memory/review'
    assert rust_server.get(url, headers=auth(owner)).json() == owner.get(url).json()
    assert rust_server.get(url, params={'include_items': False}, headers=auth(owner)).json()['items'] == []
    refs = [dict(id=d['id'], revision=d['revision']) for d in docs]
    body = dict(items=refs, confirmed=True)
    assert rust_server.post('/api/memory/permissions', headers=auth(stranger), json=body).status_code == 409
    invalid = dict(items=[refs[0], {**refs[1], 'revision': 99}], confirmed=True)
    assert rust_server.post('/api/memory/permissions', headers=auth(owner), json=invalid).status_code == 409
    assert not owner.get('/api/documents/' + docs[0]['id']).json()['confirmed']
    assert rust_server.post('/api/memory/permissions', headers=auth(owner), json=body).json() == {'changed': 2}
    result = rust_server.get(url, headers=auth(owner)).json()
    assert result == dict(available=2, pending=0, items=[], enabled=True, waiting=0, proposals=[])
    assert rust_server.post('/api/memory/permissions', headers=auth(owner),
                            json=dict(items=[refs[0], refs[0]], confirmed=False)).status_code == 422




def test_native_mobile_memory_consent_needs_current_capability(rust_server):
    from test_mobile_scopes import paired_mobile
    from test_mobile_context_picker import grants
    owner, _, mobile, device = paired_mobile()
    for areas, status in [(['tasks'], 403), (['memory_sync'], 200), (['tasks'], 403)]:
        grants(owner, device, areas)
        for route in ('preferences', 'review'):
            response = rust_server.get('/api/memory/' + route, headers=auth(mobile))
            assert response.status_code == status, response.text
