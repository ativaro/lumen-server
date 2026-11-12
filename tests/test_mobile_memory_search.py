"""Mobile memory is a view of the shared retrieval/consent contract."""
import pytest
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


def test_topics_use_existing_categories_and_search_reports_unavailable_model(monkeypatch):
    from server import memory_retrieval
    owner, _, mobile, device = paired_mobile()
    fact = remember(owner)
    solution = remember(owner, kind='solution', title='Nordstation Lösung', body='Nordstation Reparatur')
    grants(owner, device, ['memory_sync'])
    monkeypatch.setattr(memory_retrieval, 'retrieve', lambda *a, **kw: dict(mode='text', reason='not_installed', scores={}))
    response = mobile.get('/api/memory/search', params=dict(q='Nordstation', category='solution'))
    assert response.status_code == 200, response.text
    assert response.json()['mode'] == 'not_installed'
    assert [row['id'] for row in response.json()['items']] == [solution['id']]
    assert [row['id'] for row in mobile.get('/api/memory/search', params=dict(category='profile')).json()['items']] == [fact['id']]
    assert mobile.get('/api/memory/search', params=dict(category='invented')).status_code == 422
    settings = owner.get('/api/memory/preferences').json()
    assert owner.put('/api/memory/preferences', json={**settings, 'enabled': False}).status_code == 200
    result = mobile.get('/api/memory/search', params=dict(q='Nordstation')).json()
    assert result['mode'] == 'disabled' and result['items'] == []
