"""The installed native mobile stream preserves opaque, current-scope invalidations."""

import json
from uuid import uuid4

import pytest

from server.data_ownership import DataOwner
from server.db import connection
from test_auth import account
from test_mobile_audio import scopes
from test_mobile_events import event, frames
from test_mobile_scopes import paired_mobile
from test_rust_api import auth, rust_server as rust_server
from test_rust_events import read_frame


def decode(raw):
    fields = dict(line.split(": ", 1) for line in raw.splitlines() if ": " in line)
    return {"event": fields["event"], "data": json.loads(fields["data"])}


def native_frames(rust_server, mobile, after):
    expected = frames(mobile, after)["frames"]
    with rust_server.stream(
        "GET", "/api/mobile/events/stream", headers=auth(mobile), params={"after": after}
    ) as response:
        assert response.status_code == 200, response.read()
        lines = response.iter_lines()
        ready = decode(read_frame(lines))
        assert ready == dict(event="ready", data=dict(cursor=after, areas=frames(mobile, after)["areas"]))
        actual = [decode(read_frame(lines)) for _ in expected]
    assert actual == expected
    return actual


def test_mobile_events_current_objects_never_emit_payloads(rust_server):
    owner, user, mobile, device = paired_mobile()
    other, foreign = account()
    note = owner.post("/api/documents", json=dict(title="Secret title", body="Private body")).json()
    stranger = other.post("/api/documents", json=dict(title="Foreign")).json()
    start = event(user, "irrelevant", {})
    event(user, "document.changed", dict(id=note["id"], body="Never send"))
    event(foreign, "document.changed", dict(id=stranger["id"]))
    event(user, "document.changed", dict(id=stranger["id"]))
    result = native_frames(rust_server, mobile, start)
    assert any(r["event"] == "invalidate" for r in result)
    assert not any(s in json.dumps(result) for s in ["Secret title", "Private body", "Never send", "Foreign"])
    scopes(owner, device, ["tasks"])
    native_frames(rust_server, mobile, start)


def test_mobile_events_file_areas_and_current_task_sources(rust_server):
    from server.files import immutable_file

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
        db.execute("UPDATE tasks SET media_file=%s WHERE id=%s", (ids["user"], job["id"]))
    for grants in [["tasks", "media", "photos"], ["notes", "tasks"], ["tasks", "media", "drive"]]:
        scopes(owner, device, grants)
        start = event(user, "irrelevant", {})
        for identity in ids.values():
            event(user, "file.created", dict(id=identity))
        event(user, "task.changed", dict(id=job["id"]))
        native_frames(rust_server, mobile, start)


def test_mobile_events_gap_future_and_initial_reset(rust_server):
    _, user, mobile, _ = paired_mobile()
    start = event(user, "irrelevant", {})
    with connection(user["id"]) as db:
        from server.content import event as publish

        for _ in range(202):
            publish(db, DataOwner(user["id"]), "ignored", {"large": "Never send"})
    for after in [0, start, start + 10000]:
        native_frames(rust_server, mobile, after)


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
