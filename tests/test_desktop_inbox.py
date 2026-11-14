"""Paired Inbox uses the same private mail, calendar and task records as the browser."""

from test_inbox_tasks import inbox_target as inbox_target
from uuid import uuid4

from fastapi.testclient import TestClient
from gateway_app import app
from database import connection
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
