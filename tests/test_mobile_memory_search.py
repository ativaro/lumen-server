"""Mobile memory is a view of the shared retrieval/consent contract."""
import pytest
from server.db import connection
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


def test_semantic_search_reuses_ranking_and_rechecks_revision_and_consent(monkeypatch):
    from server import memory_retrieval
    owner, _, mobile, device = paired_mobile()
    visible = remember(owner)
    remember(owner, confirmed=False, title='Nicht freigegeben')
    other, _ = account()
    remember(other, title='Fremd')
    owner.post('/api/documents', json=dict(title='Notes bleiben getrennt', body='Nordstation', ai_allowed=True))
    grants(owner, device, ['memory_sync'])

    def semantic(entries, query, **kwargs):
        assert query == 'the northern railway stop'
        assert [entry.id for entry in entries] == [visible['id']]
        return dict(mode='hybrid', reason='', scores={(visible['id'], '1'): .95}, excerpts={})
    monkeypatch.setattr(memory_retrieval, 'retrieve', semantic)
    response = mobile.get('/api/memory/search', params=dict(q='the northern railway stop'))
    assert response.status_code == 200, response.text
    result = response.json()
    assert result['mode'] == 'hybrid'
    assert [row['id'] for row in result['items']] == [visible['id']]
    assert result['items'][0]['kind'] == 'memory'
    denied = mobile.post('/api/memory/permissions', json=dict(items=[dict(id=visible['id'], revision=1)], confirmed=False))
    assert denied.status_code == 200, denied.text
    assert mobile.post('/api/memory/permissions', json=dict(items=[dict(id=visible['id'], revision=1)], confirmed=True)).status_code == 409
    monkeypatch.setattr(memory_retrieval, 'retrieve', lambda entries, query, **kw: dict(mode='text', reason='no_sources', scores={}, excerpts={}))
    assert mobile.get('/api/memory/search', params=dict(q='the northern railway stop')).json()['items'] == []
    browse = mobile.get('/api/memory/search').json()
    assert any(row['id'] == visible['id'] and not row['confirmed'] for row in browse['items'])
    grants(owner, device, ['notes'])
    assert mobile.get('/api/memory/search').status_code == 403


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


def test_changed_source_is_not_returned_after_model_response(monkeypatch):
    from server import memory_retrieval
    owner, _, mobile, device = paired_mobile()
    item = remember(owner)
    grants(owner, device, ['memory_sync'])
    def changed(entries, query, **kwargs):
        with connection() as db:
            db.execute('UPDATE documents SET revision=revision+1,body=%s WHERE id=%s', ('Changed after ranking', item['id']))
        return dict(mode='hybrid', scores={(item['id'], '1'): .95}, excerpts={})
    monkeypatch.setattr(memory_retrieval, 'retrieve', changed)
    response = mobile.get('/api/memory/search', params=dict(q='Nordstation'))
    assert response.status_code == 200, response.text
    assert response.json()['items'] == []
