"""The chat window of her desktop holds what its device holds, and passes where her phone passes, never further.

Every `/api` route is called with an empty request as her phone and as a chat window of her desktop, both holding the
same rights (the window with her own key, so that what asks for the key does not count here). A new difference fails:
the window is refused only at the routes named in `STRICTER`, and `OTHER` names what else differs, each with its reason.
An empty request cannot show what a list holds, so the lists that can hold photos are compared by their content, and
what the phone is refused with a request that says something is sent as one.
"""
import re
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from database import connection
from gateway_app import app
from photo_fixtures import private_owner, system_data as system_data
from test_auth import account
from test_desktop_app_scopes import app_client
from test_desktop_seat import seat
from test_mobile_login import phone, start
from test_photo_locked import config
from test_photos import upload

pytestmark = pytest.mark.usefixtures('isolated_database')
RUST = Path(__file__).resolve().parents[1] / 'rust/src'
AREAS = re.findall(r'"(\w+)"', (RUST / 'access.rs').read_text().split('const AREAS: &[&str] = &[')[1].split('];')[0])
# These end the session that calls them, or wait for something that never comes.
LEFT_OUT = re.compile(r'^/api/auth/(logout|mobile/revoke|mobile/revocation)$|stream$|/next$')
# The window is refused where the phone is not. That is never more than the phone may do.
STRICTER = {
    'Die Aufträge und Gespräche liest im Desktop nur ein App-Fenster, das sie zeigt; das Chatfenster nicht.': '''
GET /api/conversations
GET /api/conversations/{id}
GET /api/tasks
GET /api/tasks/{id}
GET /api/tasks/{id}/events
GET /api/tasks/{id}/handoffs
GET /api/tasks/{id}/history
GET /api/tasks/{id}/sources
GET /api/tasks/{id}/speech
GET /api/tasks/{id}/tools''',
    'Dieses Gespräch gehört dem Posteingang.': '''
GET /api/inbox/chat
GET /api/inbox/chat/tools''',
    'Einen Plan für ihre Systeme entscheidet sie im Browser oder am Handy, nicht in einem Fenster des Rechners.': '''
POST /api/infrastructure/proposals/{id}/decline''',
    'Geräte, ihre Kopplung und was auf ihnen läuft verwaltet man im Browser und am Handy.': '''
GET /api/desktop-actions
GET /api/desktop-actions/{identity}
POST /api/desktop-actions/{identity}/dismiss
POST /api/device-diagnostics
GET /api/device-diagnostics/{identity}
POST /api/device-management
GET /api/device-management/{identity}
POST /api/device-pairings
GET /api/device-pairings/{identity}
DELETE /api/device-pairings/{identity}
GET /api/device-schedules
PUT /api/device-schedules/{identity}
DELETE /api/device-schedules/{identity}
GET /api/devices
DELETE /api/devices/{identity}
POST /api/devices/{identity}/backup-disposition
GET /api/devices/{identity}/data-access
PUT /api/devices/{identity}/data-access
GET /api/devices/{identity}/disconnection
GET /api/devices/{identity}/managers
PUT /api/devices/{identity}/permissions
POST /api/devices/{identity}/wake
PUT /api/devices/{identity}/wake
DELETE /api/devices/{identity}/wake
GET /api/managed-devices''',
    'Die Code-Laufzeit gehört dem Code-Fenster und dem Handy.': '''
GET /api/code-library/event-catalog
POST /api/code-library/{id}/runtime/apply
POST /api/code-library/{id}/runtime/cancel-git
POST /api/code-library/{id}/runtime/create
GET /api/code-library/{id}/runtime/execution
POST /api/code-library/{id}/runtime/execution
POST /api/code-library/{id}/runtime/execution/check
POST /api/code-library/{id}/runtime/fork
POST /api/code-library/{id}/runtime/git
GET /api/code-library/{id}/runtime/info
POST /api/code-library/{id}/runtime/launch
POST /api/code-library/{id}/runtime/merge-fork
POST /api/code-library/{id}/runtime/mode
GET /api/code-library/{id}/runtime/models
POST /api/code-library/{id}/runtime/open
GET /api/code-library/{id}/runtime/parallel
POST /api/code-library/{id}/runtime/preview
GET /api/code-library/{id}/runtime/turns
POST /api/code-library/{id}/runtime/turns
POST /api/code-library/{id}/runtime/turns/stop
GET /api/code-library/{id}/runtime/{*path}
POST /api/code-library/{id}/runtime/{*path}
PUT /api/code-library/{id}/runtime/{*path}
PATCH /api/code-library/{id}/runtime/{*path}
DELETE /api/code-library/{id}/runtime/{*path}''',
    'Die eigene Anmeldung, die Mitteilungen und der Katalog des Handys.': '''
PUT /api/auth/mobile/renewal
DELETE /api/auth/mobile/sessions/{identity}
GET /api/mobile/catalog
GET /api/mobile/push
DELETE /api/mobile/push''',
    'Aufnahmen gehören dem Audio-Fenster und dem Handy.': '''
GET /api/media/library
GET /api/media/processing
GET /api/media/records
POST /api/media/records
GET /api/media/records/{identity}
PUT /api/media/records/{identity}
PATCH /api/media/records/{identity}/archive
GET /api/media/records/{identity}/links
POST /api/media/records/{identity}/note
GET /api/media/tasks''',
    'Anfragen zum Entsperren beantwortet das Tresor-Fenster oder das Handy.': '''
GET /api/vault/unlock-requests
POST /api/vault/unlock-requests/{id}/approve
POST /api/vault/unlock-requests/{id}/decline''',
    'Dokumente, Persönlichkeit und Kontextquellen gehören dem Notizfenster, dem Browser und dem Handy.': '''
GET /api/context/sources
GET /api/documents
GET /api/documents/{identity}
DELETE /api/documents/{identity}
GET /api/documents/{identity}/export
GET /api/persona''',
    'Eine Datei öffnen, ändern und ablegen kann im Desktop nicht das Chatfenster.': '''
GET /api/file-destinations
GET /api/file-folders
POST /api/file-folders
PATCH /api/file-folders/{identity}
POST /api/files
GET /api/files/{identity}
PATCH /api/files/{identity}
GET /api/files/{identity}/access
GET /api/files/{identity}/activity
GET /api/files/{identity}/content
POST /api/files/{identity}/copy
PUT /api/files/{identity}/favorite
GET /api/files/{identity}/marks
POST /api/files/{identity}/marks
DELETE /api/files/{identity}/marks/{mark}
POST /api/files/{identity}/save
GET /api/files/{identity}/versions''',
    'Fotos bearbeiten gehört dem Fotos-Fenster und dem Handy.': '''
POST /api/photos/comparisons
POST /api/photos/discover/analyze/{identity}
POST /api/photos/text/{task_id}/note
POST /api/photos/{identity}/prepare
POST /api/photos/{identity}/process
POST /api/photos/{identity}/text
POST /api/photos/{identity}/variants''',
}
# What else differs, as (phone, window).
OTHER = {
    # Both may save: the window is called first and writes the first revision, so the phone's empty request is stale.
    'PUT /api/inbox/preferences': (409, 200),
}


def routes():
    text = (RUST / 'api.rs').read_text()
    literal = re.findall(r'\.route\(\s*"([^"]+)"', text)
    assert len(literal) == text.count('.route('), 'a route whose path is not written out is not seen here'
    assert re.findall(r'\.merge\(([\w:]+)\(\)\)', text) == ['crate::code_runtime::router'], 'a router this test does not read'
    runtime = (RUST / 'code_runtime.rs').read_text().split('pub(crate) fn router()')[1]
    tails = re.findall(r'&path\(\s*"([^"]+)"\s*\)', runtime)
    found = {path for path in literal if path.startswith('/api/')} | {'/api/code-library/{id}/runtime/' + tail for tail in tails}
    return sorted(path for path in found if not LEFT_OUT.search(path))


def devices(rights):
    """One person, her phone and a chat window of her desktop, both holding `rights`; the window without her key."""
    owner, user = account()
    ticket, body = start(owner)
    mobile = phone()
    assert mobile.post('/api/auth/mobile/claim', json=body).status_code == 200
    assert owner.post('/api/auth/mobile/' + ticket['id'] + '/approve', json={}).status_code == 200
    signed = mobile.post('/api/auth/mobile/exchange', json=body)
    assert signed.status_code == 200, signed.text
    mobile.headers['X-Lumen-CSRF'] = signed.json()['csrf']
    desktop = owner.post('/api/devices', json={'name': 'Lumen test desktop', 'capabilities': ['notes']}).json()
    native = TestClient(app, headers={'Authorization': 'Bearer ' + desktop['token']})
    with connection() as db:
        db.execute('UPDATE devices SET capabilities=%s WHERE id=ANY(%s)', (list(rights), [ticket['id'], desktop['id']]))
    window = app_client(native, user, desktop, 'chat')
    return owner, user, mobile, window, desktop


def differences(mobile, window):
    found = {}
    for path in routes():
        url = re.sub(r'\{\*\w+\}', 'x', re.sub(r'\{\w+\}', str(uuid4()), path))
        for method in ('GET', 'POST', 'PUT', 'PATCH', 'DELETE'):
            body = {} if method in ('GET', 'DELETE') else {'json': {}}
            first = window.request(method, url, **body).status_code
            if first == 405:
                continue
            second = mobile.request(method, url, **body).status_code
            if first != second:
                found[f'{method} {path}'] = (second, first)
    assert window.get('/api/me').status_code == 200 and mobile.get('/api/me').status_code == 200, 'a call ended a session'
    return found


@pytest.mark.parametrize('rights', [AREAS, ['chat'], [area for area in AREAS if area != 'photos']], ids=['all', 'chat', 'no-photos'])
def test_every_api_route_answers_the_chat_window_like_the_phone(rights):
    _, _, mobile, window, desktop = devices(rights)
    seat(desktop['id'])
    stricter = {call for calls in STRICTER.values() for call in calls.strip().split('\n')}
    found = {call: pair for call, pair in differences(mobile, window).items()
             if not (call in stricter and pair[1] in (401, 403)) and OTHER.get(call) != pair}
    assert found == {}, '\n'.join(f'{call}: phone {a}, window {b}' for call, (a, b) in sorted(found.items()))


def test_a_chat_window_reaches_the_locked_folder_no_more_than_the_phone(monkeypatch, tmp_path):
    """With the device token alone, as every program on the computer holds it: it must not set up her locked folder."""
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, user, mobile, window, _ = devices(AREAS)
    photo = upload(owner, private_owner(user))
    for client in (mobile, window):
        assert client.post('/api/photos/locked', json=config()).status_code == 403
        assert client.put('/api/photos/locked/assets/' + photo['id'], content=b'x').status_code == 403
        assert client.put('/api/photos/settings', json={'library_id': None, 'enabled': False, 'folder_id': None, 'revision': 1}).status_code == 403
    assert owner.get('/api/photos/locked').json() is None


def test_a_device_without_photos_lists_none_of_them_in_a_chat_window(monkeypatch, tmp_path):
    monkeypatch.setenv('LUMEN_DATA', str(tmp_path))
    owner, user, mobile, window, _ = devices([area for area in AREAS if area != 'photos'])
    photo = upload(owner, private_owner(user), 'Lake.png')
    with connection() as db:
        folder = str(db.execute('SELECT folder_id FROM files WHERE id=%s', (photo['id'],)).fetchone()['folder_id'])
    project = owner.post('/api/project-collections', json={'id': str(uuid4()), 'title': 'Trip'}).json()
    for kind, resource in (('file', photo['id']), ('folder', folder)):
        linked = owner.post(f"/api/project-collections/{project['id']}/links", json={'kind': kind, 'resource_id': resource, 'revision': project['revision']})
        assert linked.status_code == 200, linked.text
        project['revision'] = linked.json()['revision']
    lists = [('/api/files', {}), ('/api/drive/browse', {}), ('/api/drive/browse', {'query': 'Lake'}),
             ('/api/drive/browse', {'query': 'Phot'}), ('/api/drive/browse', {'folder': folder}), ('/api/drive/inventory', {}),
             ('/api/project-collections/resources/search', {'kind': 'file'}),
             ('/api/project-collections/resources/search', {'kind': 'folder'}),
             ('/api/project-collections/' + project['id'], {})]
    leaks = []
    for url, params in lists:
        # She herself sees the folder or the file in each of these lists, so none of them is compared empty.
        hers = owner.get(url, params=params).text
        assert '"Lake.png"' in hers or '"Photos"' in hers, (url, params, hers[:300])
        of_phone, of_window = mobile.get(url, params=params), window.get(url, params=params)
        if ('"Lake.png"' in of_window.text or '"Photos"' in of_window.text
                or of_window.status_code != of_phone.status_code or of_window.json() != of_phone.json()):
            leaks.append(f'{url} {params}: phone {of_phone.status_code} {of_phone.text[:120]}, window {of_window.status_code} {of_window.text[:120]}')
    assert not leaks, '\n'.join(leaks)
