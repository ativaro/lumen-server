from uuid import uuid4
from server import calendar_dav
from server.db import connection
from test_inbox import setup
from test_auth import account


def test_reconnect_requires_new_secret_and_invalidates_old_pending_destination(monkeypatch, tmp_path):
    owner, user, _ = setup(monkeypatch, tmp_path)
    target = owner.post(
        "/api/inbox/targets", json=dict(host=uuid4().hex + ".test", port=443, protocol="caldav")
    ).json()
    cfg = dict(
        id=str(uuid4()),
        title="CalDAV",
        target_id=target["id"],
        path="/dav",
        username="user",
        password="synthetic-secret",
        store_credentials=True,
    )
    assert owner.post("/api/calendar/accounts", json=cfg).status_code == 200
    url = "/api/calendar/accounts/" + cfg["id"]
    details = owner.get(url + "/settings")
    assert details.status_code == 200 and "synthetic-secret" not in details.text
    body = {k: details.json()[k] for k in ("title", "revision", "target_id", "path", "username")}
    assert owner.patch(url + "/settings", json={**body, "path": "/other"}).status_code == 422
    foreign, _ = account()
    assert foreign.get(url + "/settings").status_code == 404
    monkeypatch.setattr(calendar_dav, "collections", lambda *a: [{"name": "Calendar", "path": "/dav"}])
    checked = owner.post(url + "/check", json={})
    assert checked.status_code == 200 and checked.json()["connected"]
    monkeypatch.setattr(
        calendar_dav,
        "prepare",
        lambda *a: {
            "before": None,
            "after": {"title": "Retained"},
            "path": "/dav/event.ics",
            "ics": "Synthetic",
            "etag": "",
        },
    )
    proposal = owner.post(
        "/api/calendar/proposals",
        json={
            "id": str(uuid4()),
            "account_id": cfg["id"],
            "calendar": "/dav",
            "title": "Retained",
            "start": "2026-11-01T10:00:00+01:00",
            "end": "2026-11-01T11:00:00+01:00",
        },
    )
    assert proposal.status_code == 200, proposal.text
    response = owner.patch(url + "/settings", json={**body, "path": "/other", "password": "another-secret"})
    assert response.status_code == 200 and response.json()["revision"] == 2, response.text
    assert owner.patch(url + "/settings", json=body).status_code == 409
    retained = owner.get("/api/calendar/proposals").json()[0]
    assert retained["after"]["title"] == "Retained" and retained["state"] == "declined"
    assert "erneut" in retained["detail"]
    with connection(user["id"]) as db:
        row = db.execute("SELECT * FROM calendar_accounts WHERE id=%s", (cfg["id"],)).fetchone()
        assert row["path"] == "/other" and row["checked_at"] is None
