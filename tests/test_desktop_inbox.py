"""Paired Inbox uses the same private mail, calendar and task records as the browser."""

from test_inbox_tasks import inbox_target as inbox_target
from uuid import uuid4

from fastapi.testclient import TestClient
from server import calendar_dav, inbox, mail_transport, storage
from server.app import app
from server.db import connection
from test_auth import account
from test_desktop_app_scopes import app_ticket
from test_desktop_app_session import web, EXCHANGE
from test_inbox import SECRET, setup


def connect(owner, user, capabilities=None):
    result = owner.post(
        "/api/devices", json={"name": "Synthetic Inbox desktop", "capabilities": capabilities or ["inbox"]}
    )
    assert result.status_code == 200, result.text
    device = result.json()
    native = TestClient(app, headers={"Authorization": "Bearer " + device["token"]})
    client = web()
    response = client.post(EXCHANGE, json=app_ticket(native, user, device, "inbox"))
    assert response.status_code == 200, response.text
    assert response.json()["app"] == "inbox" and response.json()["access"] == "read_write"
    client.headers["X-Lumen-CSRF"] = response.json()["csrf"]
    return device, client


def test_mail_account_read_and_exact_approval_without_admin_or_other_users(
    monkeypatch, tmp_path, isolated_database
):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    device, client = connect(owner, user)
    foreign, _ = account()
    assert client.get("/api/me").json()["user"]["admin"] is False
    assert client.get("/api/inbox/accounts").json()[0]["id"] == cfg["id"]
    assert client.get("/api/inbox/targets").status_code == 200
    assert foreign.get("/api/inbox/accounts").json() == []
    assert (
        client.post(
            "/api/inbox/targets", json={"host": "mail.example.test", "port": 993, "protocol": "imap"}
        ).status_code
        == 403
    )
    assert client.get("/api/documents").status_code == 403
    monkeypatch.setattr(
        mail_transport, "inbox", lambda *args: {"messages": [], "validity": "7", "before": None}
    )
    response = client.get("/api/inbox/accounts/" + cfg["id"] + "/messages")
    assert response.status_code == 200 and SECRET not in response.text
    sent = []
    monkeypatch.setattr(mail_transport, "send", lambda *args: sent.append(args))
    body = dict(
        id=str(uuid4()),
        account_id=cfg["id"],
        recipients=["reader@example.test"],
        subject="Exact subject",
        body="Exact message",
    )
    saved = client.post("/api/inbox/drafts", json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["state"] == "pending" and not sent
    assert client.post("/api/inbox/drafts", json={**body, "body": "Changed"}).status_code == 409
    path = "/api/inbox/drafts/" + body["id"] + "/approve"
    assert client.post(path, headers={"X-Lumen-CSRF": ""}).status_code == 403 and not sent
    assert foreign.post(path, json={"revision": 1}).status_code == 404 and not sent
    assert client.post(path, json={"revision": 1}).json()["state"] == "queued" and not sent
    from server.inbox_processing import process

    with connection(user["id"]) as db:
        db.execute("UPDATE mail_drafts SET scheduled_at=now()-interval '1 second' WHERE id=%s", (body["id"],))
    process()
    assert len(sent) == 1
    assert sent[0][2]["body"] == body["body"]
    assert client.post(path, json={"revision": 1}).status_code == 409 and len(sent) == 1
    assert client.delete("/api/inbox/accounts/" + cfg["id"]).status_code == 200
    assert owner.get("/api/inbox/accounts").json() == []


def test_tasks_create_read_trash_restore_and_revoked_object_publication(inbox_target, monkeypatch):
    owner, user = account()
    device, client = connect(owner, user)
    body = dict(operation_id=str(uuid4()), title='Synthetic task', body='Exact\n\nprivate body')
    response = client.post('/api/inbox/tasks', json=body)
    assert response.status_code == 200, response.text
    task = response.json()
    path = '/api/inbox/tasks/' + task['id']
    assert owner.get(path + '/content').json()['body'] == body['body']
    assert client.patch(path, json={'revision': 1, 'done': False, 'trashed': True}).json()['trashed']
    assert client.get('/api/inbox/tasks').json()['items'] == []
    assert client.patch(path, json={'revision': 2, 'done': False, 'trashed': False}).json()['revision'] == 3
    foreign, _ = account()
    assert foreign.get(path + '/content').status_code == 404
    original = storage.Objects.put
    def revoke_after_put(self, *args, **kwargs):
        original(self, *args, **kwargs)
        with connection() as db:
            db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s', (device['id'],))
    monkeypatch.setattr(storage.Objects, 'put', revoke_after_put)
    late = {**body, 'operation_id': str(uuid4())}
    assert client.post('/api/inbox/tasks', json=late).status_code == 403
    with connection(user['id']) as db:
        row = db.execute('SELECT state FROM inbox_tasks WHERE operation_id=%s', (late['operation_id'],)).fetchone()
        assert row['state'] == 'pending'


def test_revision_change_during_remote_mail_read_discards_the_result(monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    device, client = connect(owner, user)
    def stale(*args):
        with connection() as db:
            db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s', (device['id'],))
        return {'messages': [{'subject': 'Must never be returned'}], 'validity': '7', 'before': None}
    monkeypatch.setattr(mail_transport, 'inbox', stale)
    response = client.get('/api/inbox/accounts/' + cfg['id'] + '/messages')
    assert response.status_code == 403 and 'Must never be returned' not in response.text


def test_revision_change_after_request_authentication_cannot_add_an_account(monkeypatch, tmp_path):
    owner, user, cfg = setup(monkeypatch, tmp_path)
    device, client = connect(owner, user)
    personal = inbox.personal_owner
    def stale(user):
        result = personal(user)
        with connection() as db:
            db.execute('UPDATE devices SET permissions_revision=permissions_revision+1 WHERE id=%s', (device['id'],))
        return result
    monkeypatch.setattr(inbox, 'personal_owner', stale)
    body = {**cfg, 'id': str(uuid4()), 'title': 'Must not be inserted'}
    assert client.post('/api/inbox/accounts', json=body).status_code == 403
    assert all(row['id'] != body['id'] for row in owner.get('/api/inbox/accounts').json())


def test_calendar_keeps_explicit_immutable_approval_and_owner_isolation(monkeypatch, tmp_path):
    owner, user, _ = setup(monkeypatch, tmp_path)
    device, client = connect(owner, user)
    response = owner.post('/api/inbox/targets', json={'host': uuid4().hex + '.example.test', 'port': 443, 'protocol': 'caldav'})
    assert response.status_code == 200, response.text
    config = dict(id=str(uuid4()), title='Synthetic Calendar', target_id=response.json()['id'], path='/dav', username='fixture', password='synthetic-calendar-password', store_credentials=True)
    response = client.post('/api/calendar/accounts', json=config)
    assert response.status_code == 200, response.text
    monkeypatch.setattr(calendar_dav, 'collections', lambda *args: [{'path': '/cal/', 'name': 'Synthetic'}])
    assert client.get('/api/calendar/accounts/' + config['id'] + '/calendars').status_code == 200
    monkeypatch.setattr(calendar_dav, 'prepare', lambda *args: {'before': None, 'after': {'title': 'Exact appointment'}, 'path': '/cal/event.ics', 'ics': 'Synthetic ICS', 'etag': ''})
    writes = []
    monkeypatch.setattr(calendar_dav, 'request', lambda *args: (writes.append(args) or (201, {}, b'')))
    body = dict(id=str(uuid4()), account_id=config['id'], calendar='/cal/', title='Exact appointment', start='2026-10-22T10:00:00+02:00', end='2026-10-22T11:00:00+02:00')
    proposed = client.post('/api/calendar/proposals', json=body)
    assert proposed.status_code == 200, proposed.text
    assert proposed.json()['state'] == 'pending' and not writes
    assert client.post('/api/calendar/proposals', json={**body, 'title': 'Different'}).status_code == 409
    foreign, _ = account()
    assert foreign.get('/api/calendar/accounts').json() == []
    path = '/api/calendar/proposals/' + body['id'] + '/approve'
    assert foreign.post(path).status_code == 409 and not writes
    assert client.post(path).json()['state'] == 'accepted' and len(writes) == 1
    assert writes[0][2] == 'PUT' and writes[0][-1]['If-None-Match'] == '*'
    assert client.post(path).status_code == 409 and len(writes) == 1
    assert client.delete('/api/calendar/accounts/' + config['id']).status_code == 200


def test_all_private_inbox_sections_and_shared_calendar_use_exact_app_routes(monkeypatch, tmp_path):
    owner, user, _ = setup(monkeypatch, tmp_path)
    device, client = connect(owner, user)
    contact = dict(id=str(uuid4()), name="Reader", email="reader@example.test")
    response = client.post("/api/inbox/contacts", json=contact)
    assert response.status_code == 200, response.text
    assert client.get("/api/inbox/contacts").json()["items"][0]["id"] == contact["id"]
    pref = client.get("/api/inbox/preferences")
    assert pref.status_code == 200, pref.text
    assert (
        client.put("/api/inbox/preferences", json={**pref.json(), "week_start": "sunday"}).status_code == 200
    )
    cal = client.post("/api/calendar/local", json={"id": str(uuid4()), "title": "Desktop Calendar"})
    assert cal.status_code == 200, cal.text
    path = "/api/calendar/local/" + cal.json()["id"]
    assert client.get(path + "/shares").status_code == 200
    assert client.get(path + "/events?start=2026-10-01&end=2026-11-01").status_code == 200
    assert client.get("/api/inbox/rules").status_code == 403  # Shared rules need the Code grant too.
    assert client.post("/api/documents", json={}).status_code == 403
    assert client.get("/api/files").status_code == 403
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": []})
    assert client.get("/api/inbox/contacts").status_code == 403
    assert client.get(path + "/shares").status_code == 403
