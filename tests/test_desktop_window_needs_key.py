"""What allows something for her, or lets another person in, needs her own key in every window of her desktop
(`task_approvals::needs_key`). The refusal is the same whether what is named exists or not. Reading, editing, taking
back and leaving need no key."""
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from database import connection
from gateway_app import app
from test_auth import account
from test_desktop_app_scopes import app_ticket
from test_desktop_app_session import EXCHANGE, web

pytestmark = pytest.mark.usefixtures('isolated_database')
RIGHTS = ['chat', 'projects', 'inbox', 'vault_sync', 'memory_sync']


def windows():
    owner, user = account()
    desktop = owner.post('/api/devices', json={'name': 'Lumen test desktop', 'capabilities': ['notes']}).json()
    native = TestClient(app, headers={'Authorization': 'Bearer ' + desktop['token']})
    with connection() as db:
        db.execute('UPDATE devices SET capabilities=%s WHERE id=%s', (RIGHTS, desktop['id']))
    opened = {}
    for name in ('chat', 'projects', 'inbox', 'vault'):
        opened[name] = web()
        session = opened[name].post(EXCHANGE, json=app_ticket(native, user, desktop, name))
        assert session.status_code == 200, session.text
        opened[name].headers['X-Lumen-CSRF'] = session.json()['csrf']
    return owner, opened, desktop['id']


def keyed(device, shown):
    """As `test_desktop_seat.seat`: the windows of this desktop were, or were not, issued with her own key."""
    with connection() as db:
        db.execute('UPDATE desktop_app_logins SET seated=%s WHERE device_id=%s', (shown, device))


def refused(response):
    assert response.status_code == 403 and 'Schlüssel' in response.json()['detail'], (response.status_code, response.text)
    return response.json()


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def test_a_memory_counts_only_with_her_key():
    owner, window, device = windows()
    chat = window['chat']
    waiting = ok(owner.post('/api/documents', json=dict(kind='memory', title='Antworten', body='Kurz', confirmed=False)))
    yes = dict(confirmed=True, items=[dict(id=waiting['id'], revision=waiting['revision'])])
    new = dict(kind='memory', title='Neu', body='Text', confirmed=True)
    assert refused(chat.post('/api/memory/permissions', json=yes)) == refused(chat.post(
        '/api/memory/permissions', json=dict(confirmed=True, items=[dict(id=str(uuid4()), revision=1)])))
    refused(chat.post('/api/documents', json=new))
    with connection() as db:
        assert db.execute("SELECT count(*) AS n FROM documents WHERE kind='memory' AND confirmed").fetchone()['n'] == 0
    # Proposing one, as "Daraus anlegen" does, stays.
    ok(chat.post('/api/documents', json={**new, 'title': 'Wartet', 'confirmed': False}))
    keyed(device, True)
    ok(chat.post('/api/documents', json=new))
    ok(chat.post('/api/memory/permissions', json=yes))
    keyed(device, False)
    with connection() as db:
        revision = db.execute('SELECT revision FROM documents WHERE id=%s', (waiting['id'],)).fetchone()['revision']
    ok(chat.post('/api/memory/permissions', json=dict(confirmed=False, items=[dict(id=waiting['id'], revision=revision)])))


@pytest.mark.usefixtures('isolated_database', 'vault_storage')  # in this order: the fixture writes into the database
def test_sharing_a_project_a_calendar_or_a_vault_needs_her_key():
    owner, window, device = windows()
    _, other = account()
    project = ok(owner.post('/api/project-collections', json=dict(id=str(uuid4()), title='Plan')))
    calendar = ok(owner.post('/api/calendar/local', json=dict(id=str(uuid4()), title='Meins')))
    calendar = calendar.get('calendar', calendar)
    vault = ok(owner.post('/api/vault/shared', json=dict(title='Tresor')))

    def project_member(identity=project['id'], email=other['email']):
        return '/api/project-collections/' + identity + '/members', dict(revision=project['revision'], email=email, role='manager')

    def calendar_share(identity=calendar['id']):
        return f'/api/calendar/local/{identity}/shares', dict(email=other['email'], role='editor', revision=1)

    def vault_member(identity=vault['id']):
        return f'/api/vault/shared/{identity}/members', dict(email=other['email'], role='editor')

    gone = str(uuid4())
    for name in ('chat', 'projects'):
        url, body = project_member()
        first = refused(window[name].put(url, json=body))
        for url, body in (project_member(identity=gone), project_member(email='nobody@example.org')):
            assert refused(window[name].put(url, json=body)) == first
    for name in ('chat', 'inbox'):
        url, body = calendar_share()
        first = refused(window[name].post(url, json=body))
        url, body = calendar_share(gone)
        assert refused(window[name].post(url, json=body)) == first
    for name in ('chat', 'vault'):
        url, body = vault_member()
        first = refused(window[name].post(url, json=body))
        url, body = vault_member(gone)
        assert refused(window[name].post(url, json=body)) == first
    with connection() as db:
        for table in ('project_collection_members', 'inbox_calendar_members'):
            assert db.execute(f'SELECT count(*) AS n FROM {table} WHERE ' + ('user_id' if table.startswith('project') else 'recipient_id') + '=%s',
                              (other['id'],)).fetchone()['n'] == 0, table
        assert db.execute('SELECT count(*) AS n FROM vault_members WHERE user_id=%s', (other['id'],)).fetchone()['n'] == 0
    keyed(device, True)
    url, body = project_member()
    ok(window['projects'].put(url, json=body))
    url, body = calendar_share()
    share = ok(window['inbox'].post(url, json=body))
    url, body = vault_member()
    ok(window['vault'].post(url, json=body))
    keyed(device, False)
    one = f"/api/calendar/local/{calendar['id']}/shares/{share['id']}"
    role = dict(role='reader', revision=share['revision'])
    for name in ('chat', 'inbox'):
        first = refused(window[name].put(one, json=role))
        assert refused(window[name].put(f"/api/calendar/local/{gone}/shares/{gone}", json=role)) == first
    # Taking a share back needs none.
    ok(window['inbox'].delete(one, params=dict(revision=share['revision'])))
    revision = ok(owner.get('/api/project-collections/' + project['id']))['project']['revision']
    ok(window['projects'].delete(f"/api/project-collections/{project['id']}/members/{other['id']}", params=dict(revision=revision)))


def test_letting_people_into_a_chat_or_managing_it_needs_her_key():
    owner, window, device = windows()
    chat = window['chat']
    ben, carl = ({'id': str(account()[1]['id'])} for _ in range(2))
    group = ok(owner.post('/api/chats', json=dict(name='Garten', icon='house', people=[ben['id']])))['id']
    add, admin = f'/api/chats/{group}/members', f"/api/chats/{group}/members/{ben['id']}/admin"
    gone = str(uuid4())
    first = refused(chat.post(add, json=dict(people=[carl['id']])))
    assert refused(chat.post(f'/api/chats/{gone}/members', json=dict(people=[carl['id']]))) == first
    assert refused(chat.post(add, json=dict(people=[gone]))) == first
    assert refused(chat.post(admin)) == first
    assert refused(chat.post(f'/api/chats/{gone}/members/{gone}/admin')) == first
    keyed(device, True)
    ok(chat.post(add, json=dict(people=[carl['id']])))
    ok(chat.post(admin))
    keyed(device, False)
    ok(chat.delete(f"/api/chats/{group}/members/{carl['id']}"))
    ok(chat.post(f'/api/chats/{group}/messages', json=dict(text='Bis morgen', key=str(uuid4()))))
