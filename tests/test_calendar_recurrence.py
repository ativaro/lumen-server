from datetime import date, datetime
from uuid import uuid4

import pytest

from test_auth import account






def test_api_intervals_weekdays_and_inclusive_until():
    owner, _ = account()
    calendar = owner.post("/api/calendar/local", json=dict(id=str(uuid4()), title="Synthetic rules")).json()
    path = "/api/calendar/local/" + calendar["id"] + "/events"
    body = dict(
        id=str(uuid4()),
        title="Every second week",
        start="2026-10-19T09:00:00+02:00",
        end="2026-10-19T10:00:00+02:00",
        repeat="weekly",
        timezone="Europe/Zurich",
        recurrence=dict(interval=2, weekdays=[0, 2], until="2026-11-04"),
    )
    result = owner.post(path, json=body)
    assert result.status_code == 200, result.text
    values = owner.get(path + "?start=2026-10-01&end=2026-12-01").json()["items"]
    assert [item["start"][:10] for item in values] == ["2026-10-19", "2026-10-21", "2026-11-02", "2026-11-04"]
    assert values[-1]["start"].endswith("+01:00")
    for recurrence in (
        dict(count=2, until="2026-11-04"),
        dict(interval=0),
        dict(weekdays=[0, 0]),
        dict(weekdays=[7]),
        dict(count=10001),
        dict(until="2026-10-18"),
    ):
        assert (
            owner.post(path, json={**body, "id": str(uuid4()), "recurrence": recurrence}).status_code == 422
        )
    assert owner.post(path, json={**body, "id": str(uuid4()), "repeat": "daily"}).status_code == 422






def test_explicit_wall_time_resolution_and_display_window_do_not_lose_midnight_events():
    owner, _ = account()
    calendar = owner.post("/api/calendar/local", json=dict(id=str(uuid4()), title="Midnight")).json()
    path = "/api/calendar/local/" + calendar["id"] + "/events"
    body = dict(
        id=str(uuid4()),
        title="After midnight",
        start="2026-10-30T00:10",
        end="2026-10-30T00:30",
        timezone="Europe/Zurich",
        local_time=True,
    )
    response = owner.post(path, json=body)
    assert response.status_code == 200, response.text
    assert response.json()["start"].endswith("+01:00")
    assert "local_time" not in response.json()
    values = owner.get(path + "?start=2026-10-30&end=2026-10-31&timezone=Europe/Zurich").json()["items"]
    assert len(values) == 1 and values[0]["id"] == body["id"]
    assert owner.get(path + "?start=2026-10-30&end=2026-10-31&timezone=Invalid/Zone").status_code == 422
    for extra in (
        dict(start="2026-03-29T02:30", end="2026-03-29T03:30"),
        dict(timezone=[]),
        dict(timezone=None),
    ):
        assert owner.post(path, json={**body, **extra, "id": str(uuid4())}).status_code == 422
    assert owner.post(path, json={**body, "local_time": False, "id": str(uuid4())}).status_code == 422


# Restored after the R26 cleanup: these tests exercise the native owner.

def test_daily_count_skips_missing_wall_time_without_spending_an_occurrence():
    values = expand(recurrence=dict(count=3))
    assert [item["start"] for item in values] == [
        "2026-03-28T02:30:00+01:00",
        "2026-03-30T02:30:00+02:00",
        "2026-03-31T02:30:00+02:00",
    ]
    assert [item["series_remaining"] for item in values] == [3, 2, 1]
    assert len({item["occurrence_key"] for item in values}) == 3
