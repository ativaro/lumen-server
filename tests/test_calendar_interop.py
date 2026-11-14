from uuid import uuid4
import pytest
from rust_tool_fixture import drive_tools as drive_tools, running, invoke
from paired_mcp import token_user
from test_calendar import dav_server as dav_server
from test_rust_calendar_remote import calendar_account as calendar_account

from test_calendar_search import fixture
from server import assistant_tools as tools
import paired_mcp as mcp
from database import connection
from server.inbox_chat import Scope, source


@pytest.fixture(autouse=True)
def native_calendar_environment(isolated_database, drive_tools):
    pass


def device_user(client):
    device = client.post("/api/devices", json={"name":"Calendar interop", "capabilities":["inbox"]}).json()
    return token_user(device["token"])


def test_unified_calendar_tools_search_availability_and_scope():
    client, identity, event = fixture()
    user = client.get("/api/me").json()["user"]
    # Normal task/device gates remain on the common tool dispatcher.
    names = ("lumen_inbox_calendar_search", "lumen_inbox_calendar_availability")
    for name in names:
        assert tools.TOOLS[name]["private"]
    token = mcp.caller.set(device_user(client))
    try:
        calendars = mcp.lumen_inbox_calendars()
        assert any(str(c["id"]) == identity for c in calendars)
        read = mcp.lumen_inbox_calendar_events(identity, "2026-11-01", "2026-11-10", timezone="Europe/Zurich")
        assert len(read["items"]) == 2
        found = mcp.lumen_inbox_calendar_search(
            dict(calendars=[identity], start="2026-11-01", end="2026-11-10", query="Remote")
        )
        assert len(found["items"]) == 2
        free = mcp.lumen_inbox_calendar_availability(
            dict(calendars=[identity], start="2026-11-02", end="2026-11-03")
        )
        assert free["complete"] and free["free"][0]["start"].endswith("09:00:00+00:00")
    finally:
        mcp.caller.reset(token)
    selected = Scope(
        area="calendar", calendar=identity, resource=event["id"], occurrence="2026-11-09T09:00:00+01:00"
    )
    with connection(user["id"]) as db:
        title, value = source(db, selected, user)
    assert value["occurrence_key"] == "2026-11-09T08:00:00+00:00"
    assert value["start"] == "2026-11-09T08:00:00+00:00"
    assert "occurrence" not in Scope(area="calendar").model_dump()
    result = client.get(
        "/api/calendar/view/" + identity + "/events/" + event["id"],
        params=dict(occurrence="2026-11-10T09:00:00+01:00"),
    )
    assert result.status_code == 404


def test_calendar_chat_links_to_exact_source_and_never_grants_project_access(isolated_database):
    client, identity, event = fixture()
    user = client.get("/api/me").json()["user"]
    scope = dict(
        area="calendar", calendar=identity, resource=event["id"], occurrence="2026-11-09T09:00:00+01:00"
    )
    task = client.post(
        "/api/inbox/chat", json=dict(**scope, operation_id=str(uuid4()), prompt="Explain this appointment")
    ).json()
    with connection(user["id"]) as db:
        db.execute("UPDATE tasks SET state='completed',result='An appointment' WHERE id=%s", (task["id"],))
    saved = client.post(
        "/api/inbox/chat/" + task["id"] + "/save",
        json=dict(operation_id=str(uuid4()), target="note", title="Appointment note", body="An appointment"),
    )
    assert saved.status_code == 200, saved.text
    note = client.get("/api/documents/" + saved.json()["id"]).json()
    assert (
        "calendar=" + identity in note["body"]
        and "event=" + event["id"] in note["body"]
        and "occurrence=" in note["body"]
    )


def test_connected_calendars_are_available_through_same_tools(calendar_account):
    client, user, saved, peer = calendar_account
    peer['data']['ics'] = peer['data']['ics'].replace('20261006', '20261102')
    client.post('/api/calendar/accounts/' + saved['id'] + '/sync').raise_for_status()
    calendar = client.get('/api/calendar/overview').json()[0]['id']
    token = mcp.caller.set(device_user(client))
    try:
        assert any(str(row['id']) == calendar for row in mcp.lumen_inbox_calendars())
        page = mcp.lumen_inbox_calendar_events(calendar, '2026-11-01', '2026-11-03', timezone='Europe/Zurich')
        assert page['items'][0]['title'] == 'Expanded occurrence'
        value = mcp.lumen_inbox_read('calendar', str(page['items'][0]['id']), calendar)
        assert 'Expanded occurrence' in str(value)
    finally:
        mcp.caller.reset(token)


def test_native_proposal_preserves_rule_reminder_and_requires_human_review():
    client, identity, event = fixture()
    token = mcp.caller.set(device_user(client))
    try:
        proposal = mcp.lumen_inbox_calendar_propose(
            str(uuid4()),
            identity,
            "Review this series",
            "2026-11-01T09:00:00+01:00",
            "2026-11-01T10:00:00+01:00",
            timezone="Europe/Zurich",
            repeat="daily",
            recurrence=dict(interval=2, count=3),
            reminder_minutes=37,
        )
        assert (
            proposal["state"] == "pending"
            and proposal["after"]["recurrence"]["count"] == 3
            and proposal["after"]["reminder_minutes"] == 37
        )
    finally:
        mcp.caller.reset(token)
    assert client.post("/api/calendar/proposals/" + proposal["id"] + "/approve", json={}).status_code == 200


def test_native_edit_proposal_rechecks_revision_before_approval():
    client, identity, event = fixture()
    event = {**event, "repeat": "none"}
    assert (
        client.put("/api/calendar/local/" + identity + "/events/" + event["id"], json=event).status_code
        == 200
    )
    change = dict(request_id=str(uuid4()), event={**event, "revision": 2, "title": "Proposed edit"})
    url = "/api/calendar/local/" + identity + "/events/" + event["id"] + "/proposals"
    proposal = client.post(url, json=change)
    assert proposal.status_code == 200, proposal.text
    assert proposal.json()["before"]["title"] == event["title"]
    assert client.post(url, json=change).json()["id"] == proposal.json()["id"]
    assert (
        client.put(
            "/api/calendar/local/" + identity + "/events/" + event["id"],
            json={**event, "revision": 2, "title": "Newer server value"},
        ).status_code
        == 200
    )
    assert (
        client.post("/api/calendar/proposals/" + proposal.json()["id"] + "/approve", json={}).status_code
        == 409
    )
    assert client.post(url, json={**change, "request_id": str(uuid4())}).status_code == 409
    fresh = {**change, "request_id": str(uuid4()), "event": {**change["event"], "revision": 3}}
    accepted = client.post(url, json=fresh).json()
    assert client.post("/api/calendar/proposals/" + accepted["id"] + "/approve", json={}).status_code == 200
    assert (
        client.get("/api/calendar/view/" + identity + "/events/" + event["id"]).json()["title"]
        == "Proposed edit"
    )


def test_regular_tool_dispatch_preserves_validated_calendar_parameters():
    from server.content import personal_owner
    from uuid import UUID

    client, identity, event = fixture()
    user = dict(id=UUID(client.get("/api/me").json()["user"]["id"]))
    task = running(client, {**user, "data_owner":personal_owner(user)})
    filters = dict(calendars=[identity], start="2026-11-02", end="2026-11-03", timezone="Europe/Zurich")
    result = invoke(task, "lumen_inbox_calendar_search", dict(filters={**filters, "query": "Remote"}))
    assert result["total"] == 1
    free = invoke(task, "lumen_inbox_calendar_availability", dict(filters=filters))
    assert free["free"][0]["start"] == "2026-11-02T10:00:00+01:00"
    proposal = invoke(
        task,
        "lumen_inbox_calendar_edit",
        dict(
            calendar_id=identity,
            change=dict(
                request_id=str(uuid4()),
                whole_series=True,
                event={**event, "revision": 1, "title": "Reviewed complete series"},
            ),
        ),
    )
    assert proposal["state"] == "pending" and proposal["before"]["title"] == event["title"]


def test_whole_series_chat_does_not_reuse_a_single_occurrence_conversation(isolated_database):
    client, identity, event = fixture()
    scope = dict(area="calendar", calendar=identity, resource=event["id"])
    first = client.post(
        "/api/inbox/chat",
        json={
            **scope,
            "occurrence": "2026-11-09T08:00:00+00:00",
            "operation_id": str(uuid4()),
            "prompt": "First occurrence",
        },
    ).json()
    query = "/api/inbox/chat?area=calendar&calendar=" + identity + "&resource=" + event["id"]
    assert client.get(query).json() is None
    assert client.get(query + "&occurrence=2026-11-09T08%3A00%3A00%2B00%3A00").json()["id"] == first["id"]
    whole = client.post(
        "/api/inbox/chat", json={**scope, "operation_id": str(uuid4()), "prompt": "Whole series"}
    ).json()
    assert client.get(query).json()["id"] == whole["id"]
    assert client.get(query + "&occurrence=2026-11-09T08%3A00%3A00%2B00%3A00").json()["id"] == first["id"]


def test_regular_connected_edit_keeps_observed_path_and_etag(calendar_account):
    client, user, saved, peer = calendar_account
    original = 'BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:edit@example.test\r\nDTSTART:20261102T090000Z\r\nDTEND:20261102T100000Z\r\nSUMMARY:Old\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n'
    peer['data']['get_handler'] = lambda path, headers: (200, {'ETag':'"observed"'}, original.encode())
    path = '/cal/' + 'a' * 240 + '.ics'
    result = invoke(running(client, user), 'lumen_calendar_propose', dict(account_id=saved['id'], calendar='/cal/', title='A' * 300, start='2026-11-02T10:00:00+01:00', end='2026-11-02T11:00:00+01:00', path=path, etag='"observed"'))
    assert result['state'] == 'pending' and result['before']['title'] == 'Old'
    with connection(user['id']) as db:
        payload = db.execute('SELECT payload FROM calendar_proposals WHERE id=%s', (result['id'],)).fetchone()['payload']
    assert payload['path'] == path and payload['etag'] == '"observed"'
    assert not peer['writes']
