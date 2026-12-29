from uuid import UUID, uuid4
import pytest
from fastapi import HTTPException
from file_fixtures import personal_owner
from native_worker import running_task
from rust_tool_fixture import drive_tools as drive_tools, running, invoke
from paired_mcp import token_user
from test_calendar import dav_server as dav_server
from test_rust_calendar_remote import calendar_account as calendar_account

from test_calendar_search import fixture
import tool_dispatch as tools
import paired_mcp as mcp
from database import connection


@pytest.fixture(autouse=True)
def native_calendar_environment(isolated_database, drive_tools):
    pass


def device_user(client):
    device = client.post("/api/devices", json={"name":"Calendar interop", "capabilities":["inbox"]}).json()
    return token_user(device["token"])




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


def unwatched(client):
    user = client.get("/api/me").json()["user"]
    return running_task({**user, "data_owner": personal_owner(dict(id=UUID(user["id"])))}, watched=False)


def allow(client, task):
    step = [row for row in client.get("/api/acts").json() if row["task_id"] == str(task["id"])][0]
    return client.post(f"/api/acts/{step['id']}/decision", json=dict(allow=True)).json()


def test_native_card_preserves_rule_and_reminder():
    client, identity, event = fixture()
    task = unwatched(client)
    held = tools.invoke(task, "lumen_inbox_calendar_propose", dict(
        calendar_id=identity, title="Review this series", start="2026-11-01T09:00:00+01:00",
        end="2026-11-01T10:00:00+01:00", timezone="Europe/Zurich", repeat="daily", recurrence=dict(interval=2, count=3),
        reminder_minutes=37))
    assert held["done"] is False
    assert allow(client, task)["state"] == "done"
    rows = client.get(f"/api/calendar/local/{identity}/events", params=dict(start="2026-11-01", end="2026-11-10")).json()["items"]
    added = [row for row in rows if row["title"] == "Review this series"]
    assert len(added) == 3 and added[0]["reminder_minutes"] == 37


def test_native_edit_card_rechecks_revision_on_her_yes():
    client, identity, event = fixture()
    event = {**event, "repeat": "none"}
    url = "/api/calendar/local/" + identity + "/events/" + event["id"]
    assert client.put(url, json=event).status_code == 200
    change = dict(calendar_id=identity, change=dict(event=dict(id=event["id"], revision=2, title="Proposed edit")))
    task = unwatched(client)
    assert tools.invoke(task, "lumen_inbox_calendar_edit", change)["done"] is False
    assert client.put(url, json={**event, "revision": 2, "title": "Newer server value"}).status_code == 200
    assert allow(client, task)["state"] == "failed"
    assert client.get(url).json()["title"] == "Newer server value"
    with pytest.raises(HTTPException) as failure:  # the revision it names is gone
        tools.invoke(unwatched(client), "lumen_inbox_calendar_edit", change)
    assert failure.value.status_code == 409
    fresh = unwatched(client)
    change["change"]["event"]["revision"] = 3
    assert tools.invoke(fresh, "lumen_inbox_calendar_edit", change)["done"] is False
    assert allow(client, fresh)["state"] == "done"
    assert client.get(url).json()["title"] == "Proposed edit"


def test_regular_tool_dispatch_preserves_validated_calendar_parameters():
    client, identity, event = fixture()
    user = dict(id=UUID(client.get("/api/me").json()["user"]["id"]))
    task = running(client, {**user, "data_owner":personal_owner(user)})
    filters = dict(calendars=[identity], start="2026-11-02", end="2026-11-03", timezone="Europe/Zurich")
    result = invoke(task, "lumen_inbox_calendar_search", dict(filters={**filters, "query": "Remote"}))
    assert result["total"] == 1
    free = invoke(task, "lumen_inbox_calendar_availability", dict(filters=filters))
    assert free["free"][0]["start"] == "2026-11-02T10:00:00+01:00"
    # A run that read nothing of others changes at once; this one has read her calendar and would wait.
    done = invoke(
        running(client, {**user, "data_owner": personal_owner(user)}),
        "lumen_inbox_calendar_edit",
        dict(calendar_id=identity, change=dict(
            whole_series=True, event={**event, "revision": 1, "title": "Reviewed complete series"})),
    )
    assert done["revision"] == 2, done
    assert client.get(f"/api/calendar/local/{identity}/events/{event['id']}").json()["title"] == "Reviewed complete series"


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
    peer['data']['put_status'] = 204
    result = invoke(running(client, user), 'lumen_calendar_propose', dict(account_id=saved['id'], calendar='/cal/', title='A' * 300, start='2026-11-02T10:00:00+01:00', end='2026-11-02T11:00:00+01:00', path=path, etag='"observed"'))
    assert result['state'] == 'accepted', result
    assert peer['data']['write_conditions'] == [{'match': '"observed"', 'create': None}]
    assert len(peer['writes']) == 1 and b'UID:edit@example.test' in peer['writes'][0][1]
