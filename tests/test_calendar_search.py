from uuid import uuid4
from test_auth import account
from test_calendar_sharing import event_body as base_body


def event_body(**changes):
    return {**base_body(), **changes}


def fixture():
    client, _ = account()
    identity = client.post("/api/calendar/local", json=dict(id=str(uuid4()), title="Planning")).json()["id"]
    base = "/api/calendar/local/" + identity
    event = event_body(
        start="2026-11-02T09:00:00+01:00", end="2026-11-02T10:00:00+01:00", repeat="weekly", location="Remote"
    )
    assert client.post(base + "/events", json=event).status_code == 200
    return client, identity, event


def test_search_expands_series_and_enforces_current_calendar_access():
    client, identity, event = fixture()
    query = dict(
        calendars=[identity], start="2026-11-01", end="2026-11-17", timezone="Europe/Zurich", query="REMOTE"
    )
    result = client.post("/api/calendar/search", json=query)
    assert result.status_code == 200, result.text
    assert len(result.json()["items"]) == 3 and result.json()["total"] == 3
    assert client.post("/api/calendar/search", json={**query, "query": "missing"}).json()["items"] == []
    stranger, _ = account()
    assert stranger.post("/api/calendar/search", json=query).status_code == 404
    assert client.post("/api/calendar/search", json={**query, "calendars": []}).status_code == 422


def test_free_time_merges_actual_overlaps_and_respects_all_day_and_cancellations():
    client, identity, event = fixture()
    base = "/api/calendar/local/" + identity + "/events"
    later = event_body(start="2026-11-02T09:30:00+01:00", end="2026-11-02T11:00:00+01:00")
    assert client.post(base, json=later).status_code == 200
    all_day = event_body(start="2026-11-03", end="2026-11-04")
    assert client.post(base, json=all_day).status_code == 200
    query = dict(
        calendars=[identity],
        start="2026-11-02",
        end="2026-11-04",
        timezone="Europe/Zurich",
        duration=60,
        start_time="09:00",
        end_time="17:00",
        weekdays=[0, 1, 2, 3, 4],
    )
    response = client.post("/api/calendar/availability", json=query)
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["complete"] and len(result["free"]) == 1
    assert (
        result["free"][0]["start"] == "2026-11-02T11:00:00+01:00"
        and result["free"][0]["end"] == "2026-11-02T17:00:00+01:00"
    )
    assert client.delete(base + "/" + later["id"] + "?revision=1").status_code == 200
    assert (
        client.patch(
            base + "/" + event["id"] + "/occurrence",
            json=dict(
                operation_id=str(uuid4()), revision=1, scope="one", occurrence=event["start"], action="cancel"
            ),
        ).status_code
        == 200
    )
    free = client.post("/api/calendar/availability", json=query).json()["free"]
    assert free[0]["start"] == "2026-11-02T09:00:00+01:00"
    assert client.post("/api/calendar/availability", json={**query, "end_time": "08:00"}).status_code == 422
