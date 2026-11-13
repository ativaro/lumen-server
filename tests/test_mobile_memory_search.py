"""Mobile memory is a view of the shared retrieval/consent contract."""
import pytest
from test_auth import account
from test_mobile_scopes import paired_mobile

pytestmark = pytest.mark.usefixtures('isolated_database')


def remember(client, *, confirmed=True, kind='fact', title='Anreise', body='Ich fahre zur Nordstation.'):
    response = client.post('/api/documents', json=dict(kind='memory', title=title, body=body,
                                                      confirmed=confirmed, memory_kind=kind))
    assert response.status_code == 200, response.text
    return response.json()


def grants(owner, identity, areas):
    path = '/api/devices/' + identity + '/data-access'
    current = owner.get(path).json()
    assert owner.put(path, json=dict(areas=areas, revision=current['revision'])).status_code == 200


def test_search_reuses_ranking_and_rechecks_revision_and_consent():
    owner, _, mobile, device = paired_mobile()
    visible = remember(owner)
    remember(owner, confirmed=False, title='Nicht freigegeben')
    other, _ = account()
    remember(other, title='Fremd')
    owner.post('/api/documents', json=dict(title='Notes bleiben getrennt', body='Nordstation', ai_allowed=True))
    grants(owner, device, ['memory_sync'])
    response = mobile.get('/api/memory/search', params=dict(q='Nordstation'))
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['mode'] == 'text'
    assert [row['id'] for row in result['items']] == [visible['id']]
    assert result['items'][0]['kind'] == 'memory'
    denied = mobile.post('/api/memory/permissions', json=dict(items=[dict(id=visible['id'], revision=1)], confirmed=False))
    assert denied.status_code == 200, denied.text
    assert mobile.post('/api/memory/permissions', json=dict(items=[dict(id=visible['id'], revision=1)], confirmed=True)).status_code == 409
    assert mobile.get('/api/memory/search', params=dict(q='Nordstation')).json()['items'] == []
    browse = mobile.get('/api/memory/search').json()
    assert any(row['id'] == visible['id'] and not row['confirmed'] for row in browse['items'])
    grants(owner, device, ['notes'])
    assert mobile.get('/api/memory/search').status_code == 403


def test_topics_use_existing_categories_and_text_search():
    owner, _, mobile, device = paired_mobile()
    fact = remember(owner)
    solution = remember(owner, kind='solution', title='Nordstation Lösung', body='Nordstation Reparatur')
    grants(owner, device, ['memory_sync'])
    response = mobile.get('/api/memory/search', params=dict(q='Nordstation', category='solution'))
    assert response.status_code == 200, response.text
    assert response.json()['mode'] == 'text'
    assert [row['id'] for row in response.json()['items']] == [solution['id']]
    assert [row['id'] for row in mobile.get('/api/memory/search', params=dict(category='profile')).json()['items']] == [fact['id']]
    assert mobile.get('/api/memory/search', params=dict(category='invented')).status_code == 422
    settings = owner.get('/api/memory/preferences').json()
    assert owner.put('/api/memory/preferences', json={**settings, 'enabled': False}).status_code == 200
    result = mobile.get('/api/memory/search', params=dict(q='Nordstation')).json()
    assert result['mode'] == 'disabled' and result['items'] == []
