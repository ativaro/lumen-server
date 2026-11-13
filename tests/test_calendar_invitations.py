from test_rust_api import rust_server as rust_server
from uuid import uuid4
from icalendar import Calendar
from test_auth import account
from test_inbox import setup
from test_inbox_tasks import inbox_target as inbox_target
from test_calendar_sharing import event_body


def calendar(client):
    value = client.post(
        "/api/calendar/local", json=dict(id=str(uuid4()), title="Synthetic invitations")
    ).json()
    return "/api/calendar/local/" + value["id"]


def test_invitation_prepares_private_reviewable_draft_and_preserves_uid(inbox_target, monkeypatch, tmp_path, rust_server):
    client, user, cfg = setup(monkeypatch, tmp_path)
    path = calendar(client)
    event = event_body(attendees=["lea@example.test"])
    saved = client.post(path + "/events", json=event).json()
    request = dict(id=str(uuid4()), account_id=cfg["id"], revision=saved["revision"], method="REQUEST")
    response = client.post(path + "/events/" + event["id"] + "/invitation", json=request)
    assert response.status_code == 200, response.text
    draft = response.json()
    assert draft["state"] == "pending" and draft["recipients"] == ["lea@example.test"]
    assert len(draft["attachments"]) == 1
    url = "/api/inbox/drafts/" + draft["id"] + "/attachments/" + draft["attachments"][0]["id"]
    original = client.get(url).content
    ics = Calendar.from_ical(original)
    uid = str(ics.walk("VEVENT")[0]["UID"])
    assert str(ics["METHOD"]) == "REQUEST"
    assert (
        client.post(path + "/events/" + event["id"] + "/invitation", json=request).json()["revision"]
        == draft["revision"]
    )
    stranger, _ = account()
    assert stranger.get(url).status_code == 404
    changed = client.put(
        path + "/events/" + event["id"], json={**event, "revision": 1, "title": "Changed meeting"}
    )
    assert changed.status_code == 200, changed.text
    assert (
        client.post(
            "/api/inbox/drafts/" + draft["id"] + "/approve", json={"revision": draft["revision"]}
        ).status_code
        == 409
    )
    update = client.post(
        path + "/events/" + event["id"] + "/invitation", json={**request, "id": str(uuid4()), "revision": 2}
    ).json()
    updated = Calendar.from_ical(
        client.get(
            "/api/inbox/drafts/" + update["id"] + "/attachments/" + update["attachments"][0]["id"]
        ).content
    )
    assert str(updated.walk("VEVENT")[0]["UID"]) == uid
    assert int(updated.walk("VEVENT")[0]["SEQUENCE"]) > int(ics.walk("VEVENT")[0]["SEQUENCE"])
    queued=client.post('/api/inbox/drafts/'+update['id']+'/approve',json={'revision':update['revision']})
    assert queued.status_code==200,queued.text
    assert client.put(path+'/events/'+event['id'],json={**event,'revision':2,'title':'Changed after confirmation'}).status_code==200
    from server.db import connection
    import native_worker
    with connection(user['id']) as db:
        db.execute("UPDATE mail_drafts SET scheduled_at=now()-interval '1 minute' WHERE id=%s",(update['id'],))
    native_worker.step('inbox')
    with connection(user['id']) as db:
        held=db.execute('SELECT state,detail FROM mail_drafts WHERE id=%s',(update['id'],)).fetchone()
    assert held['state']=='pending' and 'Einladung' in held['detail']


def test_import_preview_reply_and_update_require_explicit_revision(inbox_target, monkeypatch, tmp_path):
    client, user, cfg = setup(monkeypatch, tmp_path)
    path = calendar(client)
    raw = (
        "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nMETHOD:REQUEST\r\nBEGIN:VEVENT\r\nUID:original@example.test\r\nSEQUENCE:3\r\nDTSTAMP:20261030T080000Z\r\nDTSTART:20261102T100000Z\r\nDTEND:20261102T110000Z\r\nSUMMARY:Original invitation\r\nORGANIZER:mailto:lea@example.test\r\nATTENDEE:mailto:"
        + cfg["address"]
        + "\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    )
    preview = client.post("/api/calendar/invitations/preview", json={"ics": raw})
    assert preview.status_code == 200, preview.text
    assert preview.json()["uid"] == "original@example.test"
    assert client.get(path + "/events?start=2026-11-01&end=2026-11-04").json()["items"] == []
    identity = str(uuid4())
    imported = client.post(path + "/invitations", json=dict(id=identity, ics=raw, revision=0))
    assert imported.status_code == 200, imported.text
    assert (
        client.post(path + "/invitations", json=dict(id=identity, ics=raw, revision=0)).json()["revision"]
        == 1
    )
    reply = client.post(
        path + "/events/" + identity + "/invitation",
        json=dict(id=str(uuid4()), account_id=cfg["id"], revision=1, method="REPLY", status="ACCEPTED"),
    )
    assert reply.status_code == 200, reply.text
    value = reply.json()
    document = Calendar.from_ical(
        client.get(
            "/api/inbox/drafts/" + value["id"] + "/attachments/" + value["attachments"][0]["id"]
        ).content
    )
    part = document.walk("VEVENT")[0]
    assert (
        str(part["UID"]) == "original@example.test" and str(part["ATTENDEE"].params["PARTSTAT"]) == "ACCEPTED"
    )
    assert value["recipients"] == ["lea@example.test"] and value["state"] == "pending"
    newer = raw.replace("SEQUENCE:3", "SEQUENCE:4").replace("Original invitation", "Updated invitation")
    assert (
        client.post(path + "/invitations", json=dict(id=identity, ics=newer, revision=0)).status_code == 409
    )
    assert (
        client.post(path + "/invitations", json=dict(id=identity, ics=newer, revision=1)).json()["title"]
        == "Updated invitation"
    )
    assert client.post(path + "/invitations", json=dict(id=identity, ics=raw, revision=2)).status_code == 409
    assert (
        client.post(
            "/api/calendar/invitations/preview",
            json={"ics": raw.replace("END:VEVENT", "RRULE:FREQ=SECONDLY\r\nEND:VEVENT")},
        ).status_code
        == 422
    )


def test_reply_import_is_explicit_scoped_and_idempotent(inbox_target, monkeypatch, tmp_path):
    client, user, cfg = setup(monkeypatch, tmp_path)
    path = calendar(client)
    event = event_body(attendees=["lea@example.test"], repeat="weekly", timezone="Europe/Zurich")
    assert client.post(path + "/events", json=event).status_code == 200
    prepared = client.post(
        path + "/events/" + event["id"] + "/invitation",
        json=dict(id=str(uuid4()), account_id=cfg["id"], revision=1),
    ).json()
    raw = client.get(
        "/api/inbox/drafts/" + prepared["id"] + "/attachments/" + prepared["attachments"][0]["id"]
    ).content
    document = Calendar.from_ical(raw)
    assert (
        document.walk("VTIMEZONE") and document.walk("VEVENT")[0]["DTSTART"].params["TZID"] == "Europe/Zurich"
    )
    document["METHOD"] = "REPLY"
    document.walk("VEVENT")[0]["ATTENDEE"].params["PARTSTAT"] = "ACCEPTED"
    reply = document.to_ical().decode()
    preview = client.post("/api/calendar/invitations/preview", json={"ics": reply})
    assert preview.status_code == 422  # An entire series rule is not an attendee reply.
    del document.walk("VEVENT")[0]["RRULE"]
    reply = document.to_ical().decode()
    request = dict(id=event["id"], revision=1, ics=reply)
    received = client.post(path + "/invitations", json=request)
    assert received.status_code == 200, received.text
    assert received.json()["responses"] == [dict(email="lea@example.test", status="ACCEPTED")]
    assert client.post(path + "/invitations", json=request).json()["revision"] == 2
    stranger, _ = account()
    assert stranger.post(path + "/invitations", json=request).status_code == 404
