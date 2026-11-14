"""Paired Inbox uses the same private mail, calendar and task records as the browser."""

from test_inbox_tasks import inbox_target as inbox_target
from uuid import uuid4

from fastapi.testclient import TestClient
from server import mail_transport
from gateway_app import app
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
    body = dict(
        id=str(uuid4()),
        account_id=cfg["id"],
        recipients=["reader@example.test"],
        subject="Exact subject",
        body="Exact message",
    )
    saved = client.post("/api/inbox/drafts", json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["state"] == "pending"
    assert client.post("/api/inbox/drafts", json={**body, "body": "Changed"}).status_code == 409
    path = "/api/inbox/drafts/" + body["id"] + "/approve"
    assert client.post(path, json={"revision": 1}, headers={"X-Lumen-CSRF": ""}).status_code == 403
    assert foreign.post(path, json={"revision": 1}).status_code == 404
    assert client.post(path, json={"revision": 1}).json()["state"] == "queued"
    assert client.post(path, json={"revision": 1}).status_code == 409
    assert client.delete("/api/inbox/accounts/" + cfg["id"]).status_code == 200
    assert owner.get("/api/inbox/accounts").json() == []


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
    assert client.post("/api/documents", json={"title": "Denied", "body": ""}).status_code == 403  # native owner validates first
    assert client.get("/api/files").status_code == 403
    owner.put("/api/devices/" + device["id"] + "/permissions", json={"capabilities": []})
    assert client.get("/api/inbox/contacts").status_code == 403
    assert client.get(path + "/shares").status_code == 403
