"""Calendar mutations exercise the real native API, RLS, and existing reader."""
from uuid import uuid4

import pytest

from server.db import connection
from test_auth import account
from test_rust_api import auth, rust_server as rust_server


@pytest.fixture(autouse=True)
def separate_database(isolated_database):
    pass


def test_native_calendar_lifecycle_and_replay(rust_server):
    owner, _ = account()
    stranger, _ = account()
    path = "/api/calendar/local"
    body = {"id": str(uuid4()), "title": "  Familie · Grüße  "}
    created = rust_server.post(path, headers=auth(owner), json=body)
    assert created.status_code == 200, created.text
    value = created.json()
    assert value["title"] == body["title"].strip() and value["role"] == "owner"
    assert rust_server.post(path, headers=auth(owner), json=body).json() == value
    url = path + "/" + value["id"]
    assert rust_server.put(url, headers=auth(stranger), json={"title": "Other", "revision": 1}).status_code == 404
    changed = rust_server.put(url, headers=auth(owner), json={"title": "Neu", "revision": 1})
    assert changed.status_code == 200, changed.text
    assert changed.json()["revision"] == 2
    assert rust_server.put(url, headers=auth(owner), json={"title": "Stale", "revision": 1}).status_code == 409
    archived = rust_server.put(url, headers=auth(owner), json={"title": "Neu", "revision": 2, "archived": True})
    assert archived.status_code == 200, archived.text
    assert rust_server.get(path, headers=auth(owner)).json() == []
    assert rust_server.get(path, headers=auth(owner), params={"include_archived": True}).json() == owner.get(path, params={"include_archived": True}).json()
    assert rust_server.put(url, headers=auth(owner), json={"title": "Neu", "revision": 3}).status_code == 200
    assert len(rust_server.get(path, headers=auth(owner)).json()) == 1


def test_native_calendar_membership_cas_and_revocation(rust_server):
    owner, _ = account()
    reader, recipient = account()
    stranger, admin = account()
    with connection() as db:
        db.execute("UPDATE users SET admin=true WHERE id=%s", (admin["id"],))
    cal = owner.post("/api/calendar/local", json={"id": str(uuid4()), "title": "Team"}).json()
    path = "/api/calendar/local/" + cal["id"]
    body = {"email": recipient["email"], "role": "reader", "revision": 1}
    invite = rust_server.post(path + "/shares", headers=auth(owner), json=body)
    assert invite.status_code == 200, invite.text
    grant = invite.json()
    assert rust_server.post(path + "/shares", headers=auth(owner), json=body).json() == grant
    assert rust_server.get("/api/calendar/local", headers=auth(reader)).json()[0]["role"] == "invited"
    assert rust_server.get(path + "/events", headers=auth(reader), params={"start": "2026-10-01", "end": "2026-11-01"}).status_code == 403
    assert rust_server.get(path + "/shares", headers=auth(reader)).status_code == 403
    assert rust_server.get(path + "/shares", headers=auth(stranger)).status_code == 404
    assert rust_server.post(path + "/membership", headers=auth(stranger), json={"grant_id": grant["id"], "action": "accept"}).status_code == 404
    accepted = rust_server.post(path + "/membership", headers=auth(reader), json={"grant_id": grant["id"], "action": "accept"})
    assert accepted.status_code == 200, accepted.text
    assert accepted.json() == {"ok": True}
    assert rust_server.post(path + "/membership", headers=auth(reader), json={"grant_id": grant["id"], "action": "accept"}).status_code == 409
    shares = rust_server.get(path + "/shares", headers=auth(owner))
    assert shares.status_code == 200, shares.text
    assert shares.json() == owner.get(path + "/shares").json()
    current = shares.json()[0]
    assert current["person"]["id"] == str(recipient["id"])
    url = path + "/shares/" + grant["id"]
    assert rust_server.put(url, headers=auth(owner), json={"role": "editor", "revision": 1}).status_code == 409
    changed = rust_server.put(url, headers=auth(owner), json={"role": "editor", "revision": current["revision"]})
    assert changed.status_code == 200, changed.text
    assert rust_server.delete(url, headers=auth(owner), params={"revision": current["revision"]}).status_code == 409
    assert rust_server.delete(url, headers=auth(owner), params={"revision": changed.json()["revision"]}).json() == {"ok": True}
    assert rust_server.get("/api/calendar/local", headers=auth(reader)).json() == []


def test_native_calendar_write_validation_and_csrf(rust_server):
    owner, _ = account()
    path = "/api/calendar/local"
    for extra in ({"title": " "}, {"title": "a" * 101}, {"title": "x\0"}, {"owner_id": str(uuid4())}):
        body = {"id": str(uuid4()), "title": "Test", **extra}
        assert rust_server.post(path, headers=auth(owner), json=body).status_code == 422
    assert rust_server.post(path, headers={**auth(owner), "X-Lumen-CSRF": ""}, json={"id": str(uuid4()), "title": "Test"}).status_code == 403
    assert rust_server.post(path, headers={"Origin": "http://testserver"}, json={"id": str(uuid4()), "title": "Test"}).status_code == 401


@pytest.mark.parametrize("times", [
    {"start": "2026-10-29T14:00:00Z", "end": "2026-10-29T15:00:00Z"},
    {"start": "2026-10-29T15:00:00+01:00", "end": "2026-10-29T16:00:00+01:00"},
    {"start": "2026-10-29T15:00:00", "end": "2026-10-29T16:00:00", "local_time": True, "timezone": "Europe/Zurich"},
    {"start": "2026-10-29", "end": "2026-10-30"},
    {"start": "2026-10-29T15:00:00.123+01:00", "end": "2026-10-29T16:00:00.456+01:00", "repeat": "weekly", "recurrence": {"count": 3, "weekdays": [0, 3]}, "timezone": "Europe/Zurich"},
])
def test_native_event_roundtrip_and_existing_reader(rust_server, times):
    from server.calendar_shared import EventBody
    owner, _ = account()
    cal = owner.post("/api/calendar/local", json={"id": str(uuid4()), "title": "Calendar"}).json()
    path = "/api/calendar/local/" + cal["id"] + "/events"
    body = {"id": str(uuid4()), "title": "  Native appointment  ", "description": "Notes 👋", "attendees": ["guest@example.test"], "reminder_minutes": 15, **times}
    expected = EventBody.model_validate(body).model_dump(mode="json", exclude={"id", "revision"})
    response = rust_server.post(path, headers=auth(owner), json=body)
    assert response.status_code == 200, response.text
    value = response.json()
    assert {key: value[key] for key in expected} == expected
    assert rust_server.post(path, headers=auth(owner), json=body).json() == value
    detail = path + "/" + body["id"]
    assert rust_server.get(detail, headers=auth(owner)).json() == owner.get(detail).json()
    params = {"start": "2026-10-01", "end": "2026-12-01", "timezone": "Europe/Zurich"}
    assert rust_server.get(path, headers=auth(owner), params=params).json() == owner.get(path, params=params).json()
    edited = {**body, "title": "Changed", "revision": 1}
    changed = rust_server.put(detail, headers=auth(owner), json=edited)
    assert changed.status_code == 200, changed.text
    assert changed.json()["revision"] == 2
    assert rust_server.put(detail, headers=auth(owner), json=edited).json() == changed.json()
    assert rust_server.put(detail, headers=auth(owner), json={**edited, "title": "Stale"}).status_code == 409
    removed = rust_server.delete(detail, headers=auth(owner), params={"revision": 2})
    assert removed.status_code == 200, removed.text
    assert removed.json()["trashed"] and removed.json()["revision"] == 3
    assert rust_server.delete(detail, headers=auth(owner), params={"revision": 2}).json() == removed.json()
    assert rust_server.get(detail, headers=auth(owner)).status_code == 404
    assert rust_server.get(path, headers=auth(owner), params=params).json()["items"] == []
    assert rust_server.get(path.rsplit("/", 1)[0] + "/trash", headers=auth(owner)).json() == owner.get(path.rsplit("/", 1)[0] + "/trash").json()
    restored = rust_server.post(detail + "/restore", headers=auth(owner), json={"revision": 3})
    assert restored.status_code == 200, restored.text
    assert restored.json()["revision"] == 4 and "trashed" not in restored.json()
    assert rust_server.post(detail + "/restore", headers=auth(owner), json={"revision": 3}).json() == restored.json()


def test_native_event_validation_matches_existing_model(rust_server):
    from test_calendar_sharing import event_body
    owner, _ = account()
    cal = owner.post("/api/calendar/local", json={"id": str(uuid4()), "title": "Validation"}).json()
    path = "/api/calendar/local/" + cal["id"] + "/events"
    for invalid in (
        {"title": " "}, {"start": "2026-10-29T17:00:00+01:00"},
        {"start": "2026-10-29T15:00:00"}, {"timezone": "not/a-zone"},
        {"local_time": True, "timezone": "Europe/Zurich", "start": "2026-03-29T02:10:00", "end": "2026-03-29T03:00:00"},
        {"repeat": "weekly", "recurrence": {"count": 2, "until": "2027-01-01"}},
        {"repeat": "monthly", "recurrence": {"weekdays": [1]}},
        {"recurrence": {"interval": 2}}, {"_exceptions": {}},
    ):
        body = {**event_body(), **invalid}
        assert owner.post(path, json=body).status_code == 422
        response = rust_server.post(path, headers=auth(owner), json=body)
        assert response.status_code == 422, (invalid, response.text)


def test_native_edit_remaps_exceptions_or_leaves_series_unchanged(rust_server):
    from test_calendar_series import series, change
    owner, _, path, body = series()
    moved = owner.patch(path + "/" + body["id"] + "/occurrence", json=change(body, {
        "title": "Exception retained", "start": "2026-10-10T15:00:00+02:00", "end": "2026-10-10T16:00:00+02:00"}))
    assert moved.status_code == 200, moved.text
    original = owner.get(path + "/" + body["id"]).json()
    edited = {**body, "revision": original["revision"], "start": "2026-10-30T09:00:00+01:00", "end": "2026-10-30T10:00:00+01:00"}
    response = rust_server.put(path + "/" + body["id"], headers=auth(owner), json=edited)
    assert response.status_code == 200, response.text
    assert rust_server.put(path + "/" + body["id"], headers=auth(owner), json=edited).json() == response.json()
    params = {"start": "2026-10-01", "end": "2026-12-01"}
    assert rust_server.get(path, headers=auth(owner), params=params).json() == owner.get(path, params=params).json()
    assert any(event["title"] == "Exception retained" for event in owner.get(path, params=params).json()["items"])
    before = owner.get(path + "/" + body["id"]).json()
    rejected = rust_server.put(path + "/" + body["id"], headers=auth(owner), json={**edited, "revision": before["revision"], "repeat": "none", "recurrence": {}})
    assert rejected.status_code == 409, rejected.text
    assert owner.get(path + "/" + body["id"]).json() == before


def test_native_event_editor_reader_and_revocation(rust_server):
    from test_calendar_sharing import event_body
    owner, _ = account()
    reader, recipient = account()
    stranger, _ = account()
    cal = owner.post("/api/calendar/local", json={"id": str(uuid4()), "title": "Shared"}).json()
    base = "/api/calendar/local/" + cal["id"]
    grant = owner.post(base + "/shares", json={"email": recipient["email"], "role": "reader", "revision": 1}).json()
    reader.post(base + "/membership", json={"grant_id": grant["id"], "action": "accept"}).raise_for_status()
    body = event_body()
    assert rust_server.post(base + "/events", headers=auth(reader), json=body).status_code == 403
    assert rust_server.post(base + "/events", headers=auth(stranger), json=body).status_code == 404
    revision = owner.get(base + "/shares").json()[0]["revision"]
    updated = owner.put(base + "/shares/" + grant["id"], json={"revision": revision, "role": "editor"}).json()
    saved = rust_server.post(base + "/events", headers=auth(reader), json=body)
    assert saved.status_code == 200, saved.text
    owner.delete(base + "/shares/" + grant["id"], params={"revision": updated["revision"]}).raise_for_status()
    assert rust_server.put(base + "/events/" + body["id"], headers=auth(reader), json={**body, "title": "Forbidden"}).status_code == 404
    assert owner.get(base + "/events/" + body["id"]).json()["title"] == body["title"]
