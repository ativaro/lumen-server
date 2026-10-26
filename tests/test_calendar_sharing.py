from uuid import UUID, uuid4

from server.db import connection
from test_auth import account


def event_body(**changes):
    return dict(
        id=str(uuid4()),
        title="Teamtermin",
        start="2026-10-29T15:00:00+01:00",
        end="2026-10-29T15:30:00+01:00",
        description="Gemeinsam vorbereiten",
        location="Video",
        **changes,
    )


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
    assert (
        owner.get(url + "/events?start=2026-10-01&end=2026-11-01").json()["items"][0]["title"]
        == body["title"]
    )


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
    assert (
        reader.post(url + "/membership", json=dict(grant_id=grant["id"], action="accept")).status_code == 200
    )
    assert reader.get(url + "/events?start=2026-10-01&end=2026-11-01").status_code == 200
    assert reader.post(url + "/events", json=event_body()).status_code == 403
    assert (
        reader.post(url + "/shares", json=dict(email=admin["email"], role="editor", revision=1)).status_code
        == 403
    )
    assert stranger.get(url + "/events?start=2026-10-01&end=2026-11-01").status_code == 404
    assert (
        owner.put(
            url + "/shares/" + grant["id"], json=dict(role="editor", revision=grant["revision"])
        ).status_code
        == 409
    )
    current = owner.get(url + "/shares").json()[0]
    changed = owner.put(
        url + "/shares/" + grant["id"], json=dict(role="editor", revision=current["revision"])
    )
    assert changed.status_code == 200, changed.text
    editable = changed.json()
    updated = reader.put(
        url + "/events/" + body["id"], json={**body, "title": "Gemeinsam bearbeitet", "revision": 1}
    )
    assert updated.status_code == 200, updated.text
    assert (
        reader.put(
            url + "/events/" + body["id"], json={**body, "title": "Veraltet", "revision": 1}
        ).status_code
        == 409
    )
    assert (
        owner.delete(url + "/shares/" + grant["id"] + "?revision=" + str(grant["revision"])).status_code
        == 409
    )
    assert (
        owner.delete(url + "/shares/" + grant["id"] + "?revision=" + str(editable["revision"])).status_code
        == 200
    )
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


def test_recurring_calendar_wall_time_multi_day_and_restore():
    owner, _ = account()
    cal = owner.post("/api/calendar/local", json=dict(id=str(uuid4()), title="Weekly")).json()
    path = "/api/calendar/local/" + cal["id"]
    payload = event_body()
    payload.update(
        start="2026-10-20T09:00:00+02:00",
        end="2026-10-20T10:00:00+02:00",
        repeat="weekly",
        timezone="Europe/Zurich",
        reminder_minutes=15,
    )
    assert owner.post(path + "/events", json=payload).status_code == 200
    response = owner.get(path + "/events?start=2026-10-26&end=2026-11-03")
    assert response.status_code == 200, response.text
    events = response.json()["items"]
    assert len(events) == 1 and events[0]["start"] == "2026-10-27T09:00:00+01:00"
    assert events[0]["series_start"] == payload["start"]
    hidden = owner.put(path, json=dict(revision=1, title="Weekly", archived=True))
    assert hidden.status_code == 200
    assert owner.get("/api/calendar/local").json() == []
    assert owner.get("/api/calendar/local?include_archived=true").json()[0]["archived"]
    restored = owner.put(path, json=dict(revision=2, title="Weekly", archived=False))
    assert restored.status_code == 200, restored.text
    assert owner.get(path + "/events?start=2026-10-26&end=2026-11-03").json()["items"]


def test_native_calendar_proposal_requires_exact_personal_confirmation_and_current_role(isolated_database):
    from server.calendar_shared import propose_event, EventBody

    owner, user = account()
    calendar = owner.post("/api/calendar/local", json=dict(id=str(uuid4()), title="Proposal calendar")).json()
    proposal = propose_event(
        UUID(calendar["id"]),
        EventBody(id=uuid4(), title="Reviewed", start="2026-10-28", end="2026-10-29"),
        user,
    )
    assert proposal["state"] == "pending" and proposal["account_id"] is None
    path = "/api/calendar/local/" + calendar["id"] + "/events?start=2026-10-01&end=2026-11-01"
    assert owner.get(path).json()["items"] == []
    response = owner.post("/api/calendar/proposals/" + str(proposal["id"]) + "/approve", json={})
    assert response.status_code == 200, response.text
    assert owner.get(path).json()["items"][0]["title"] == "Reviewed"
    assert (
        owner.post("/api/calendar/proposals/" + str(proposal["id"]) + "/approve", json={}).status_code == 409
    )


def test_native_proposal_cannot_publish_after_share_revocation(isolated_database):
    from server.calendar_shared import propose_event, EventBody

    owner, _ = account()
    editor, user = account()
    calendar = owner.post("/api/calendar/local", json=dict(id=str(uuid4()), title="Shared proposal")).json()
    path = "/api/calendar/local/" + calendar["id"]
    share = owner.post(path + "/shares", json=dict(email=user["email"], role="editor", revision=1)).json()
    assert (
        editor.post(path + "/membership", json=dict(grant_id=share["id"], action="accept")).status_code == 200
    )
    proposal = propose_event(
        UUID(calendar["id"]),
        EventBody(id=uuid4(), title="Not published", start="2026-10-29", end="2026-10-30"),
        user,
    )
    current=owner.get(path+"/shares").json()[0]
    assert owner.delete(path + "/shares/" + share["id"] + "?revision="+str(current["revision"])).status_code == 200
    assert editor.post(
        "/api/calendar/proposals/" + str(proposal["id"]) + "/approve", json={}
    ).status_code in (403, 404)
    assert owner.get(path + "/events?start=2026-10-01&end=2026-11-01").json()["items"] == []
