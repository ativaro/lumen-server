from datetime import date
from uuid import uuid4

from server.db import connection
from test_auth import account


def event_body(**changes):
    return dict(id=str(uuid4()), title="Teamtermin", start="2026-10-29T15:00:00+01:00",
                end="2026-10-29T15:30:00+01:00", description="Gemeinsam vorbereiten",
                location="Video", **changes)


def test_local_calendar_is_private_and_rls_protected():
    owner, user = account()
    stranger, other = account()
    payload = dict(id=str(uuid4()), title="Familie")
    created = owner.post("/api/calendar/local", json=payload)
    assert created.status_code == 200, created.text
    assert owner.post("/api/calendar/local", json=payload).json()["id"] == payload["id"]
    assert stranger.get("/api/calendar/local").json() == []
    url = "/api/calendar/local/" + payload["id"]
    assert stranger.get(url + "/events?start=2026-10-01&end=2026-11-01").status_code == 404
    with connection(other["id"]) as db:
        assert db.execute("SELECT * FROM inbox_calendars").fetchall() == []
    body = event_body()
    saved = owner.post(url + "/events", json=body)
    assert saved.status_code == 200, saved.text
    assert saved.json()["revision"] == 1
    assert owner.get(url + "/events?start=2026-10-01&end=2026-11-01").json()["items"][0]["title"] == body["title"]


def test_invitation_roles_conflicts_revocation_and_no_admin_bypass():
    owner, user = account()
    reader, recipient = account()
    stranger, admin = account()
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (admin["id"],))
    cal = owner.post("/api/calendar/local", json=dict(id=str(uuid4()), title="Team")).json()
    url = "/api/calendar/local/" + cal["id"]
    body = event_body()
    assert owner.post(url + "/events", json=body).status_code == 200
    grant = owner.post(url + "/shares", json=dict(email=recipient["email"], role="reader", revision=1))
    assert grant.status_code == 200, grant.text
    grant = grant.json()
    assert reader.get("/api/calendar/local").json()[0]["role"] == "invited"
    assert reader.get(url + "/events?start=2026-10-01&end=2026-11-01").status_code == 403
    assert reader.post(url + "/membership", json=dict(grant_id=grant["id"], action="accept")).status_code == 200
    assert reader.get(url + "/events?start=2026-10-01&end=2026-11-01").status_code == 200
    assert reader.post(url + "/events", json=event_body()).status_code == 403
    assert reader.post(url + "/shares", json=dict(email=admin["email"], role="editor", revision=1)).status_code == 403
    assert stranger.get(url + "/events?start=2026-10-01&end=2026-11-01").status_code == 404
    assert owner.put(url + "/shares/" + grant["id"], json=dict(role="editor", revision=grant["revision"])).status_code == 409
    current = owner.get(url + "/shares").json()[0]
    changed = owner.put(url + "/shares/" + grant["id"], json=dict(role="editor", revision=current["revision"]))
    assert changed.status_code == 200, changed.text
    editable = changed.json()
    updated = reader.put(url + "/events/" + body["id"], json={**body, "title": "Gemeinsam bearbeitet", "revision": 1})
    assert updated.status_code == 200, updated.text
    assert reader.put(url + "/events/" + body["id"], json={**body, "title": "Veraltet", "revision": 1}).status_code == 409
    assert owner.delete(url + "/shares/" + grant["id"] + "?revision=" + str(grant["revision"])).status_code == 409
    assert owner.delete(url + "/shares/" + grant["id"] + "?revision=" + str(editable["revision"])).status_code == 200
    assert reader.get(url + "/events?start=2026-10-01&end=2026-11-01").status_code == 404
    with connection(recipient["id"]) as db:
        assert db.execute("SELECT * FROM inbox_calendar_events").fetchall() == []


def test_calendar_validation_and_event_removal():
    owner, _ = account()
    cal = owner.post("/api/calendar/local", json=dict(id=str(uuid4()), title="Privat")).json()
    url = "/api/calendar/local/" + cal["id"]
    body = event_body()
    assert owner.post(url + "/events", json={**body, "end": body["start"]}).status_code == 422
    assert owner.post(url + "/events", json={**body, "start": "2026-10-29T15:00:00"}).status_code == 422
    assert owner.post(url + "/events", json=body).status_code == 200
    assert owner.delete(url + "/events/" + body["id"] + "?revision=2").status_code == 409
    assert owner.delete(url + "/events/" + body["id"] + "?revision=1").status_code == 200
    assert owner.get(url + "/events?start=2026-10-01&end=2026-11-01").json()["items"] == []
