"""The installed native mobile stream preserves opaque, current-scope invalidations."""

import json
from uuid import uuid4

import pytest

from database import DataOwner
from database import connection
from test_auth import account
from test_mobile_audio import scopes
from test_mobile_events import event
from test_mobile_scopes import paired_mobile
from test_rust_api import auth, rust_server as rust_server
from test_rust_events import read_frame


def decode(raw):
    fields = dict(line.split(": ", 1) for line in raw.splitlines() if ": " in line)
    return {"event": fields["event"], "data": json.loads(fields["data"])}


# Grant order of the mobile catalogue; a fully granted test device sees all of them.
AREAS = ["notes", "memory", "memory_sync", "drive", "drive_sharing", "photos", "vault_sync", "tasks", "artifacts",
         "projects", "code", "notifications", "translate", "media", "services", "inbox", "household", "backup",
         "device_control", "chat"]


def invalidate(identity, kind, area, resource):
    return dict(event="invalidate", data=dict(id=identity, kind=kind, area=area, resource_id=str(resource)))


def cursor(identity):
    return dict(event="cursor", data=dict(id=identity))


def test_desktop_uses_same_filter_with_app_bound_endpoint_and_revocation(rust_server):
    from test_desktop_app_session import connect
    owner, user, device, _, desktop, _, _ = connect()
    start = event(user, 'irrelevant', {})
    note = owner.post('/api/documents', json={'title':'Never expose', 'body':'Private desktop note'}).json()
    changed = event(user, 'document.changed', {'id':note['id'], 'body':'Never send'})
    assert rust_server.get('/api/mobile/events/stream', headers=auth(desktop)).status_code == 403
    assert rust_server.get('/api/desktop/events/stream', headers=auth(owner)).status_code == 403
    with rust_server.stream('GET', '/api/desktop/events/stream', headers=auth(desktop), params={'after':start}) as response:
        assert response.status_code == 200
        lines=response.iter_lines()
        assert decode(read_frame(lines))['data']['areas'] == ['notes']
        frame=decode(read_frame(lines))
        assert frame == invalidate(changed, 'document.changed', 'notes', note['id'])
        assert 'Private desktop note' not in json.dumps(frame)
        scopes(owner, device["id"], [])
        assert decode(read_frame(lines))['event'] in ('permissions','revoked')


def test_count_endpoint_preserves_time_and_state_changes(rust_server):
    from datetime import datetime, timedelta, timezone
    owner, user = account()
    due = datetime.now(timezone.utc)+timedelta(minutes=1)
    notice=owner.post('/api/notifications/reminders',json={'title':'Synthetic deadline','due':due.isoformat(),'idempotency_key':str(uuid4())}).json()
    result=owner.get('/api/notifications/count').json()
    assert result['unread']==0 and datetime.fromisoformat(result['next_change'])==due
    with connection() as db:
        db.execute("UPDATE notifications SET snoozed_until=now()-interval '1 second' WHERE id=%s",(notice['id'],))
    assert owner.get('/api/notifications/count').json()['unread']==1
    fresh=owner.get('/api/notifications/'+str(notice['id'])).json()
    changed=owner.post('/api/notifications/'+str(notice['id']),json={'revision':fresh['state_revision'],'read':True})
    assert changed.status_code==200
    assert owner.get('/api/notifications/count').json()['unread']==0
    with connection() as db:
        assert db.execute("SELECT count(*) n FROM events WHERE kind='notification.changed' AND payload->>'id'=%s",(str(notice['id']),)).fetchone()['n']==1


def test_notification_stream_delivers_owned_numeric_ids_and_filters_foreign_or_ungranted(rust_server):
    from datetime import datetime, timedelta, timezone
    owner, user, mobile, device = paired_mobile()
    foreign, _ = account()
    def remind(client):
        result = client.post('/api/notifications/reminders', json={
            'title': 'Synthetic private reminder', 'due': (datetime.now(timezone.utc)+timedelta(minutes=1)).isoformat(),
            'idempotency_key': str(uuid4())})
        assert result.status_code == 200
        return result.json()
    other = remind(foreign)
    start = event(user, 'irrelevant', {})
    with rust_server.stream('GET', '/api/mobile/events/stream', headers=auth(mobile), params={'after': start}) as response:
        assert response.status_code == 200
        lines = response.iter_lines()
        assert decode(read_frame(lines))['event'] == 'ready'
        notice = remind(owner)
        created = decode(read_frame(lines))
        assert created['event'] == 'invalidate' and created['data']['area'] == 'notifications'
        assert created['data']['kind'] == 'notification.created'
        assert 'Synthetic private reminder' not in json.dumps(created)
        fresh = owner.get('/api/notifications/'+str(notice['id'])).json()
        assert owner.post('/api/notifications/'+str(notice['id']),json={'revision':fresh['state_revision'],'read':True}).status_code == 200
        changed = decode(read_frame(lines))
        assert changed['event'] == 'invalidate' and changed['data']['kind'] == 'notification.changed'
        last = event(user, 'notification.changed', {'id': other['id']})
        assert decode(read_frame(lines)) == cursor(last)
    scopes(owner, device, ['notes'])
    start = event(user, 'irrelevant', {})
    last = event(user, 'notification.changed', {'id': notice['id']})
    native_frames(rust_server, mobile, start, ['notes'], [cursor(last)])


def native_frames(rust_server, mobile, after, areas, expected):
    """Expected frames were taken from the retired Python stream for the same scenario."""
    with rust_server.stream(
        "GET", "/api/mobile/events/stream", headers=auth(mobile), params={"after": after}
    ) as response:
        assert response.status_code == 200, response.read()
        lines = response.iter_lines()
        ready = decode(read_frame(lines))
        assert ready == dict(event="ready", data=dict(cursor=after, areas=areas))
        actual = [decode(read_frame(lines)) for _ in expected]
    assert actual == expected
    return actual


def test_mobile_events_current_objects_never_emit_payloads(rust_server):
    owner, user, mobile, device = paired_mobile()
    other, foreign = account()
    note = owner.post("/api/documents", json=dict(title="Secret title", body="Private body")).json()
    stranger = other.post("/api/documents", json=dict(title="Foreign")).json()
    start = event(user, "irrelevant", {})
    changed = event(user, "document.changed", dict(id=note["id"], body="Never send"))
    event(foreign, "document.changed", dict(id=stranger["id"]))
    last = event(user, "document.changed", dict(id=stranger["id"]))
    result = native_frames(rust_server, mobile, start, AREAS,
                           [invalidate(changed, "document.changed", "notes", note["id"]), cursor(last)])
    assert not any(s in json.dumps(result) for s in ["Secret title", "Private body", "Never send", "Foreign"])
    scopes(owner, device, ["tasks"])
    native_frames(rust_server, mobile, start, ["tasks"], [cursor(last)])


def test_mobile_events_a_change_of_shared_photos_names_no_picture(rust_server):
    # What `lumen_photo_refresh` writes for a person whom a folder is shared with.
    owner, user, mobile, device = paired_mobile()
    start = event(user, "irrelevant", {})
    changed = event(user, "photos.changed", {})
    native_frames(rust_server, mobile, start, AREAS, [
        dict(event="invalidate", data=dict(id=changed, kind="photos.changed", area="photos"))])


def test_mobile_events_file_areas_and_current_task_sources(rust_server):
    from file_fixtures import immutable_file

    owner, user, mobile, device = paired_mobile()
    ids = {}
    for purpose in ["user", "note_asset", "context", "task_result", "photo_locked"]:
        item = immutable_file(uuid4(), DataOwner(user["id"]), user, purpose + ".txt", b"synthetic")
        ids[purpose] = str(item["id"])
        with connection() as db:
            db.execute("UPDATE files SET purpose=%s WHERE id=%s", (purpose, item["id"]))
    job = owner.post(
        "/api/media/script", json=dict(mode="radio", text="Text", idempotency_key=str(uuid4()))
    ).json()
    with connection() as db:
        # An audio job (here a script of an earlier version): its events belong to the media area.
        db.execute("UPDATE tasks SET kind='radio_script',tools_enabled=false,media_file=%s WHERE id=%s", (ids["user"], job["id"]))
    for grants in [["tasks", "media", "photos"], ["notes", "tasks"], ["tasks", "media", "drive"]]:
        scopes(owner, device, grants)
        start = event(user, "irrelevant", {})
        created = {purpose: event(user, "file.created", dict(id=identity)) for purpose, identity in ids.items()}
        last = event(user, "task.changed", dict(id=job["id"]))

        def file(purpose, area):
            return invalidate(created[purpose], "file.created", area, ids[purpose])
        if "photos" in grants:
            areas, expected = ["photos", "tasks", "media"], [file("context", "tasks"), file("photo_locked", "photos"), cursor(last)]
        elif "notes" in grants:
            areas, expected = ["notes", "tasks"], [file("note_asset", "notes"), file("context", "tasks"), cursor(last)]
        else:
            # The task's media file is a current Drive file, so the task itself is visible as media.
            areas, expected = ["drive", "tasks", "media"], [file("user", "drive"), file("context", "tasks"),
                                                            invalidate(last, "task.changed", "media", job["id"])]
        native_frames(rust_server, mobile, start, areas, expected)


def test_mobile_events_gap_future_and_initial_reset(rust_server):
    _, user, mobile, _ = paired_mobile()
    start = event(user, "irrelevant", {})
    with connection(user["id"]) as db:
        from file_fixtures import event as publish

        for _ in range(202):
            publish(db, DataOwner(user["id"]), "ignored", {"large": "Never send"})
        latest = db.execute("SELECT max(id) AS id FROM events").fetchone()["id"]
    for after, reason in [(0, "initial"), (start, "gap"), (start + 10000, "future")]:
        native_frames(rust_server, mobile, after, AREAS,
                      [dict(event="reset", data=dict(id=latest, reason=reason, areas=AREAS))])


def test_mobile_events_scope_change_and_live_revocation(rust_server):
    owner, user, mobile, device = paired_mobile()
    other, foreign = account()
    start = event(user, "irrelevant", {})
    with rust_server.stream("GET", "/api/mobile/events/stream", headers=auth(mobile)) as response:
        assert response.status_code == 200, response.read()
        lines = response.iter_lines()
        assert decode(read_frame(lines))["event"] == "ready"
        assert decode(read_frame(lines))["event"] == "reset"
        project = other.post("/api/project-collections", json=dict(id=str(uuid4()), title="Shared")).json()
        with connection() as db:
            db.execute(
                "INSERT INTO project_collection_members VALUES(%s,%s,'reader')", (project["id"], user["id"])
            )
        reset = decode(read_frame(lines))
        assert reset["event"] == "reset" and reset["data"]["reason"] == "scope"
        scopes(owner, device, ["notes"])
        assert decode(read_frame(lines)) == dict(event="permissions", data=dict(reason="changed"))
        assert list(lines) == []
    with rust_server.stream(
        "GET", "/api/mobile/events/stream", headers=auth(mobile), params={"after": start}
    ) as response:
        lines = response.iter_lines()
        assert decode(read_frame(lines))["event"] == "ready"
        owner.delete("/api/auth/mobile/sessions/" + device)
        # An initial replay may have already reached the socket before revocation.
        for _ in range(10):
            frame = decode(read_frame(lines))
            if frame["event"] == "revoked":
                break
        else:
            pytest.fail("revoked frame missing")
        assert list(lines) == []


def test_mobile_stream_keeps_a_late_commit_and_its_place(rust_server):
    """Like the browser stream: a lower id that commits after a higher one still arrives, and the SSE ID stays high."""
    from psycopg.types.json import Jsonb

    _, user, mobile, _ = paired_mobile()
    start = event(user, "irrelevant", {})

    def insert(db):
        return db.execute("INSERT INTO events(data_owner,kind,payload) VALUES(%s,'ignored',%s) RETURNING id",
                          (DataOwner(user["id"]), Jsonb({}))).fetchone()["id"]

    with rust_server.stream("GET", "/api/mobile/events/stream", headers=auth(mobile), params={"after": start}) as response:
        lines = response.iter_lines()
        assert decode(read_frame(lines))["event"] == "ready"
        with connection(user["id"]) as slow:
            early = insert(slow)
            with connection(user["id"]) as quick:
                late = insert(quick)
            assert decode(read_frame(lines)) == cursor(late)
        raw = read_frame(lines)
        assert decode(raw) == cursor(early) and f"id: {late}" in raw


def test_mobile_stream_keeps_an_event_below_others_it_has_already_examined(rust_server):
    import time
    from psycopg.types.json import Jsonb

    _, user, mobile, _ = paired_mobile()
    _, other = account()
    start = event(user, "irrelevant", {})

    def insert(db, who):
        return db.execute("INSERT INTO events(data_owner,kind,payload) VALUES(%s,'ignored',%s) RETURNING id",
                          (DataOwner(who["id"]), Jsonb({}))).fetchone()["id"]

    with rust_server.stream("GET", "/api/mobile/events/stream", headers=auth(mobile), params={"after": start}) as response:
        lines = response.iter_lines()
        assert decode(read_frame(lines))["event"] == "ready"
        with connection(user["id"]) as slow:
            early = insert(slow, user)
            with connection(other["id"]) as db:
                insert(db, other)
            time.sleep(0.5)  # the stream has looked at it by now
        assert decode(read_frame(lines)) == cursor(early)
        with connection(other["id"]) as db:
            insert(db, other)
        with connection(user["id"]) as db:
            own = insert(db, user)
        assert decode(read_frame(lines)) == cursor(own)


def test_mobile_stream_brings_an_upload_shared_after_it_was_examined(rust_server):
    import time

    _, person, mobile, _ = paired_mobile()
    owner, _ = account()
    start = event(person, "irrelevant", {})
    with rust_server.stream("GET", "/api/mobile/events/stream", headers=auth(mobile), params={"after": start}) as response:
        lines = response.iter_lines()
        assert decode(read_frame(lines))["event"] == "ready"
        time.sleep(0.5)  # a new server's listener is up, and its first wake behind the stream
        file = owner.post("/api/files", files={"file": ("Beleg.txt", b"content")}).json()
        time.sleep(0.5)  # the stream has looked and found nothing of this person's
        owner.post("/api/drive/shares/file/" + file["id"],
                   json={"email": person["email"], "revision": file["revision"]}).raise_for_status()
        # Without the wake only a sign of life follows, which is no frame to decode.
        raw = read_frame(lines)
        assert "event: " in raw, "the earlier upload never came"
        frame = decode(raw)
        assert frame["event"] == "invalidate" and frame["data"]["kind"] == "file.created"
        assert frame["data"]["area"] == "drive" and frame["data"]["resource_id"] == file["id"]


@pytest.mark.parametrize("cursor", ["-1", "bad", str(2**63), "9" * 300])
def test_mobile_events_invalid_headers_and_browser_denied(rust_server, cursor):
    owner, _, mobile, _ = paired_mobile()
    assert rust_server.get("/api/mobile/events/stream", headers=auth(owner)).status_code == 403
    assert (
        rust_server.get(
            "/api/mobile/events/stream", headers={**auth(mobile), "Last-Event-ID": cursor}
        ).status_code
        == 400
    )
