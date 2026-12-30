from uuid import uuid4
import pytest
from rust_tool_fixture import drive_tools as drive_tools

from test_auth import account


def series():
    client, user = account()
    cal = client.post("/api/calendar/local", json=dict(id=str(uuid4()), title="Synthetic series")).json()
    path = "/api/calendar/local/" + cal["id"] + "/events"
    body = dict(
        id=str(uuid4()),
        title="Weekly",
        start="2026-10-20T09:00:00+02:00",
        end="2026-10-20T10:00:00+02:00",
        repeat="weekly",
        timezone="Europe/Zurich",
        recurrence=dict(count=4),
        description="Shared description",
    )
    assert client.post(path, json=body).status_code == 200
    return client, user, path, body


def occurrences(client, path):
    response = client.get(path + "?start=2026-10-01&end=2026-12-01")
    assert response.status_code == 200, response.text
    return response.json()["items"]


def change(body, event, **extra):
    return dict(
        operation_id=str(uuid4()),
        revision=1,
        occurrence="2026-10-27T08:00:00Z",
        scope="one",
        action="save",
        event={**body, "repeat": "none", "recurrence": {}, **event},
        **extra,
    )


def test_single_exception_has_stable_identity_moves_across_windows_and_can_be_undone():
    client, user, path, body = series()
    url = path + "/" + body["id"]
    request = change(
        body,
        dict(
            title="One occurrence moved", start="2026-10-10T15:00:00+02:00", end="2026-10-10T16:00:00+02:00"
        ),
    )
    response = client.patch(url + "/occurrence", json=request)
    assert response.status_code == 200, response.text
    assert response.json()["event"]["revision"] == 2
    assert client.patch(url + "/occurrence", json=request).json()["event"]["revision"] == 2
    values = occurrences(client, path)
    assert len(values) == 4 and sum(e["title"] == "One occurrence moved" for e in values) == 1
    moved = next(e for e in values if e["title"] == "One occurrence moved")
    assert moved["occurrence_key"] == "2026-10-27T08:00:00+00:00"
    assert moved["id"] == body["id"] and moved["is_exception"]
    assert not any(name.startswith("_") for name in moved)
    assert len(client.get(path + "?start=2026-10-10&end=2026-10-11").json()["items"]) == 1
    assert (
        client.patch(
            url + "/occurrence", json={**request, "event": {**request["event"], "title": "Other"}}
        ).status_code
        == 409
    )
    undo = dict(operation_id=request["operation_id"], revision=2)
    result = client.post(url + "/undo", json=undo)
    assert result.status_code == 200, result.text
    assert result.json()["event"]["revision"] == 3
    assert client.post(url + "/undo", json=undo).json()["event"]["revision"] == 3
    assert [e["start"][:10] for e in occurrences(client, path)] == [
        "2026-10-20",
        "2026-10-27",
        "2026-11-03",
        "2026-11-10",
    ]


def test_cancel_and_reset_do_not_change_series_count():
    client, user, path, body = series()
    url = path + "/" + body["id"] + "/occurrence"
    cancel = change(body, {})
    cancel.update(action="cancel", event=None)
    assert client.patch(url, json=cancel).status_code == 200
    values = occurrences(client, path)
    assert len(values) == 3 and values[-1]["series_sequence"] == 4
    reset = {**cancel, "operation_id": str(uuid4()), "revision": 2, "action": "reset"}
    assert client.patch(url, json=reset).status_code == 200
    assert len(occurrences(client, path)) == 4
    invalid = {**reset, "operation_id": str(uuid4()), "revision": 3, "occurrence": "2026-10-28T08:00:00Z"}
    assert client.patch(url, json=invalid).status_code == 404


def test_following_split_preserves_future_exception_and_undo_is_atomic():
    client, user, path, body = series()
    url = path + "/" + body["id"]
    exception = change(
        body, dict(title="Special", start="2026-11-11T12:00:00+01:00", end="2026-11-11T13:00:00+01:00")
    )
    exception.update(occurrence="2026-11-03T08:00:00Z")
    assert client.patch(url + "/occurrence", json=exception).status_code == 200
    following = {
        **body,
        "id": str(uuid4()),
        "start": "2026-10-27T11:00:00+01:00",
        "end": "2026-10-27T12:00:00+01:00",
        "title": "Following",
        "recurrence": dict(count=3),
    }
    split = dict(
        operation_id=str(uuid4()),
        revision=2,
        occurrence="2026-10-27T08:00:00Z",
        scope="following",
        action="save",
        event=following,
    )
    response = client.patch(url + "/occurrence", json=split)
    assert response.status_code == 200, response.text
    assert response.json()["following"]["id"] == following["id"]
    values = occurrences(client, path)
    assert len(values) == 4 and sum(e["title"] == "Special" for e in values) == 1
    assert next(e for e in values if e["title"] == "Special")["occurrence_key"] == "2026-11-03T10:00:00+00:00"
    undo = dict(operation_id=split["operation_id"], revision=3)
    assert client.post(url + "/undo", json=undo).status_code == 200
    assert client.get(path + "/" + following["id"]).status_code == 404
    assert len(occurrences(client, path)) == 4


def test_revoked_or_stale_clients_cannot_undo_another_change():
    client, user, path, body = series()
    foreign, _ = account()
    url = path + "/" + body["id"]
    request = change(
        body, dict(title="Changed", start="2026-10-27T11:00:00+01:00", end="2026-10-27T12:00:00+01:00")
    )
    assert foreign.patch(url + "/occurrence", json=request).status_code == 404
    assert client.patch(url + "/occurrence", json=request).status_code == 200
    undo = dict(operation_id=request["operation_id"], revision=2)
    assert foreign.post(url + "/undo", json=undo).status_code == 404
    assert client.put(url, json={**body, "revision": 2, "title": "Newer edit"}).status_code == 200
    assert client.post(url + "/undo", json=undo).status_code == 409


def test_cancel_following_keeps_recoverable_records_and_first_split_keeps_original():
    from database import connection

    client, user, path, body = series()
    url = path + "/" + body["id"]
    cancel = dict(
        operation_id=str(uuid4()),
        revision=1,
        occurrence="2026-10-20T07:00:00Z",
        scope="following",
        action="cancel",
    )
    response = client.patch(url + "/occurrence", json=cancel)
    assert response.status_code == 200, response.text
    assert response.json()["event"]["series_closed"]
    trashed = response.json()["following"]
    assert trashed["trashed"] and trashed["recurrence"]["count"] == 4
    assert occurrences(client, path) == []
    with connection(user["id"]) as db:
        assert (
            len(
                db.execute(
                    "SELECT id FROM inbox_calendar_events WHERE calendar_id=%s",
                    (response.json()["event"]["calendar_id"],),
                ).fetchall()
            )
            == 2
        )
    assert (
        client.post(url + "/undo", json=dict(operation_id=cancel["operation_id"], revision=2)).status_code
        == 200
    )
    assert len(occurrences(client, path)) == 4
    assert client.get(path + "/" + trashed["id"]).status_code == 404


def test_undo_cannot_discard_changes_to_a_following_series():
    client, user, path, body = series()
    url = path + "/" + body["id"]
    following = {
        **body,
        "id": str(uuid4()),
        "start": "2026-10-27T09:00:00+01:00",
        "end": "2026-10-27T10:00:00+01:00",
        "recurrence": dict(count=3),
    }
    split = dict(
        operation_id=str(uuid4()),
        revision=1,
        occurrence="2026-10-27T08:00:00Z",
        scope="following",
        event=following,
    )
    assert client.patch(url + "/occurrence", json=split).status_code == 200
    assert (
        client.put(
            path + "/" + following["id"], json={**following, "revision": 1, "title": "Changed after split"}
        ).status_code
        == 200
    )
    assert (
        client.post(url + "/undo", json=dict(operation_id=split["operation_id"], revision=2)).status_code
        == 409
    )
    values = occurrences(client, path)
    assert len(values) == 4 and sum(e["title"] == "Changed after split" for e in values) == 3


@pytest.mark.usefixtures("drive_tools")
def test_calendar_read_tools_keep_the_direct_call_contract():
    import paired_mcp as mcp
    from paired_mcp import token_user
    from rust_tool_fixture import running, invoke

    client, user, path, body = series()
    calendar = path.split("/")[4]
    arguments = dict(calendar_id=calendar, start="2026-10-01", end="2026-12-01")
    assert len(invoke(running(client, user), "lumen_inbox_calendar_events", arguments)["items"]) == 4
    device = client.post("/api/devices",json={"name":"Series interop","capabilities":["inbox"]}).json()
    context = mcp.caller.set(token_user(device["token"]))
    try:
        assert len(mcp.lumen_inbox_calendar_events(**arguments)["items"]) == 4
    finally:
        mcp.caller.reset(context)


def test_shared_reader_editor_revocation_and_native_csrf():
    from test_desktop_inbox import connect

    owner, user, path, body = series()
    reader, person = account()
    calendar = path.rsplit("/events", 1)[0]
    invitation = owner.post(
        calendar + "/shares", json=dict(email=person["email"], role="reader", revision=1)
    ).json()
    assert (
        reader.post(
            calendar + "/membership", json=dict(grant_id=invitation["id"], action="accept")
        ).status_code
        == 200
    )
    request = change(
        body,
        dict(title="Shared exception", start="2026-10-27T11:00:00+01:00", end="2026-10-27T12:00:00+01:00"),
    )
    url = path + "/" + body["id"]
    assert reader.patch(url + "/occurrence", json=request).status_code == 403
    grant = owner.get(calendar + "/shares").json()[0]
    edited = owner.put(
        calendar + "/shares/" + grant["id"], json=dict(revision=grant["revision"], role="editor")
    ).json()
    _, native = connect(reader, person)
    assert native.patch(url + "/occurrence", json=request, headers={"X-Lumen-CSRF": ""}).status_code == 403
    assert native.patch(url + "/occurrence", json=request).status_code == 200
    assert all(not any(key.startswith("_") for key in event) for event in occurrences(reader, path))
    assert (
        owner.post(url + "/undo", json=dict(operation_id=request["operation_id"], revision=2)).status_code
        == 403
    )
    assert (
        owner.delete(calendar + "/shares/" + grant["id"] + "?revision=" + str(edited["revision"])).status_code
        == 200
    )
    assert (
        native.post(url + "/undo", json=dict(operation_id=request["operation_id"], revision=2)).status_code
        == 404
    )


def test_shorter_following_rule_cannot_discard_an_existing_future_exception():
    client, user, path, body = series()
    url = path + "/" + body["id"]
    exception = change(
        body, dict(title="Last special", start="2026-11-12T15:00:00+01:00", end="2026-11-12T16:00:00+01:00")
    )
    exception["occurrence"] = "2026-11-10T08:00:00Z"
    assert client.patch(url + "/occurrence", json=exception).status_code == 200
    following = {
        **body,
        "id": str(uuid4()),
        "start": "2026-10-27T09:00:00+01:00",
        "end": "2026-10-27T10:00:00+01:00",
        "recurrence": dict(count=1),
    }
    request = dict(
        operation_id=str(uuid4()),
        revision=2,
        scope="following",
        occurrence="2026-10-27T08:00:00Z",
        event=following,
    )
    assert client.patch(url + "/occurrence", json=request).status_code == 409
    assert client.get(url).json()["revision"] == 2
    assert client.get(path + "/" + following["id"]).status_code == 404
    assert len(occurrences(client, path)) == 4
    assert any(event["title"] == "Last special" for event in occurrences(client, path))


def test_all_rule_changes_keep_exception_contents_at_the_same_series_position():
    client, user, path, body = series()
    url = path + "/" + body["id"]
    exception = change(
        body,
        dict(title="Third stays special", start="2026-11-12T15:00:00+01:00", end="2026-11-12T16:00:00+01:00"),
    )
    exception["occurrence"] = "2026-11-03T08:00:00Z"
    assert client.patch(url + "/occurrence", json=exception).status_code == 200
    changed = {
        **body,
        "revision": 2,
        "start": "2026-10-21T09:00:00+02:00",
        "end": "2026-10-21T10:00:00+02:00",
    }
    assert client.put(url, json=changed).status_code == 200
    values = occurrences(client, path)
    special = next(event for event in values if event["title"] == "Third stays special")
    assert len(values) == 4 and special["start"] == "2026-11-12T15:00:00+01:00"
    assert special["occurrence_key"] == "2026-11-04T08:00:00+00:00"
    assert client.put(url, json={**changed, "revision": 3, "recurrence": dict(count=2)}).status_code == 409
    assert client.get(url).json()["revision"] == 3


def test_unrepresentable_calendar_times_fail_without_modifying_data():
    client, user, path, body = series()
    assert (
        client.post(
            path,
            json={
                **body,
                "id": str(uuid4()),
                "start": "9999-12-31T23:30:00-12:00",
                "end": "9999-12-31T23:45:00-12:00",
            },
        ).status_code
        == 422
    )
    request = change(body, {})
    request["occurrence"] = "9999-12-31T23:59:59Z"
    assert client.patch(path + "/" + body["id"] + "/occurrence", json=request).status_code == 422
    assert client.get(path + "/" + body["id"]).json()["revision"] == 1


def test_rename_from_a_moved_occurrence_keeps_the_weekly_clock():
    client, _, path, body = series()
    url = path + "/" + body["id"] + "/occurrence"
    moved = dict(start="2026-10-28T10:00:00+01:00", end="2026-10-28T11:00:00+01:00")
    assert client.patch(url, json=change(body, moved)).status_code == 200
    edit = change(body, dict(**moved, id=str(uuid4()), repeat="weekly", recurrence=dict(count=3),
                             title="New", reminder_minutes=12)) | dict(revision=2, scope="following")
    assert client.patch(url, json=edit).status_code == 200
    dates = sorted(occurrences(client, path), key=lambda e: e["start"])
    assert [e["start"][:16] for e in dates] == [
        "2026-10-20T09:00", "2026-10-28T10:00", "2026-11-03T09:00", "2026-11-10T09:00"
    ]
    assert dates[0]["title"] == body["title"]
    assert all(e["title"] == "New" and e["reminder_minutes"] == 12 for e in dates[1:])


def test_a_new_length_or_rhythm_from_a_moved_occurrence_holds_for_what_follows():
    moved = dict(start="2026-10-28T10:00:00+01:00", end="2026-10-28T11:00:00+01:00")
    for edit, later in [
        (dict(end="2026-10-28T13:00:00+01:00"), ["10-28T10:00-13:00", "11-03T09:00-12:00", "11-10T09:00-12:00"]),
        (dict(repeat="daily"), ["10-28T10:00-11:00", "10-29T10:00-11:00", "10-30T10:00-11:00"]),
        (dict(repeat="monthly"), ["10-28T10:00-11:00", "11-28T10:00-11:00"]),
    ]:
        client, _, path, body = series()
        url = path + "/" + body["id"] + "/occurrence"
        assert client.patch(url, json=change(body, moved)).status_code == 200
        new = dict(moved, id=str(uuid4()), repeat="weekly", recurrence=dict(count=3)) | edit
        assert client.patch(url, json=change(body, new) | dict(revision=2, scope="following")).status_code == 200
        dates = sorted(occurrences(client, path), key=lambda e: e["start"])
        assert [e["start"][5:16] + "-" + e["end"][11:16] for e in dates[1:]] == later, edit


def test_longer_days_from_a_moved_occurrence_keep_the_weekday():
    client, _, path, body = series()
    body = body | dict(id=str(uuid4()), title="Days", start="2026-10-20", end="2026-10-21")
    assert client.post(path, json=body).status_code == 200
    url = path + "/" + body["id"] + "/occurrence"
    moved = dict(start="2026-10-28", end="2026-10-29")
    request = change(body, moved) | dict(occurrence="2026-10-27")
    assert client.patch(url, json=request).status_code == 200
    new = dict(moved, id=str(uuid4()), repeat="weekly", recurrence=dict(count=3), end="2026-10-30")
    request = change(body, new) | dict(revision=2, scope="following", occurrence="2026-10-27")
    assert client.patch(url, json=request).status_code == 200
    dates = sorted((e for e in occurrences(client, path) if e["title"] == "Days"), key=lambda e: e["start"])
    assert [(e["start"], e["end"]) for e in dates[1:]] == [
        ("2026-10-28", "2026-10-30"), ("2026-11-03", "2026-11-05"), ("2026-11-10", "2026-11-12")
    ]
