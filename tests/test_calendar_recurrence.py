from datetime import date, datetime
from uuid import uuid4

import pytest

from server.calendar_shared import EventBody, occurrences
from test_auth import account


def expand(**changes):
    spec = EventBody.model_validate(
        dict(
            id=uuid4(),
            title="Synthetic series",
            start="2026-03-28T02:30:00+01:00",
            end="2026-03-28T03:00:00+01:00",
            timezone="Europe/Zurich",
            repeat="daily",
            **changes,
        )
    )
    row = dict(
        id=spec.id,
        calendar_id=uuid4(),
        creator_id="owner",
        revision=1,
        created=None,
        updated=None,
        payload=spec.model_dump(mode="json", exclude={"id", "revision"}),
    )
    return occurrences(row, dict(id="owner"), date(2026, 1, 1), date(2027, 1, 1))


def test_daily_count_skips_missing_wall_time_without_spending_an_occurrence():
    values = expand(recurrence=dict(count=3))
    assert [item["start"] for item in values] == [
        "2026-03-28T02:30:00+01:00",
        "2026-03-30T02:30:00+02:00",
        "2026-03-31T02:30:00+02:00",
    ]
    assert [item["series_remaining"] for item in values] == [3, 2, 1]
    assert len({item["occurrence_key"] for item in values}) == 3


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


@pytest.mark.parametrize(
    "repeat,start,end,count,expected",
    [
        ("monthly", "2026-01-31", "2026-02-01", 3, ["2026-01-31", "2026-03-31", "2026-05-31"]),
        ("yearly", "2024-02-29", "2024-03-01", 3, ["2024-02-29", "2028-02-29", "2032-02-29"]),
    ],
)
def test_month_end_and_leap_day_are_not_coerced(repeat, start, end, count, expected):
    spec = EventBody(
        id=uuid4(),
        title="Date-only rule",
        start=start,
        end=end,
        repeat=repeat,
        timezone="Europe/Zurich",
        recurrence=dict(count=count),
    )
    row = dict(
        id=spec.id,
        calendar_id=uuid4(),
        creator_id="owner",
        revision=1,
        created=None,
        updated=None,
        payload=spec.model_dump(mode="json", exclude={"id", "revision"}),
    )
    result = []
    for year in range(2024, 2034):
        result += occurrences(row, dict(id="owner"), date(year, 1, 1), date(year + 1, 1, 1))
    assert [item["start"] for item in result] == expected


def test_fold_is_deterministic_and_elapsed_duration_never_becomes_negative():
    spec = EventBody(
        id=uuid4(),
        title="Autumn",
        start="2026-10-25T02:30:00+02:00",
        end="2026-10-25T02:15:00+01:00",
        repeat="yearly",
        timezone="Europe/Zurich",
        recurrence=dict(count=1),
    )
    row = dict(
        id=spec.id,
        calendar_id=uuid4(),
        creator_id="owner",
        revision=1,
        created=None,
        updated=None,
        payload=spec.model_dump(mode="json", exclude={"id", "revision"}),
    )
    values = occurrences(row, dict(id="owner"), date(2026, 10, 24), date(2026, 10, 27))
    assert len(values) == 1
    assert datetime.fromisoformat(values[0]["end"]) > datetime.fromisoformat(values[0]["start"])
    assert values[0]["end"] == "2026-10-25T02:15:00+01:00"
    spec = EventBody(
        id=uuid4(),
        title="Fractional series",
        start="2026-10-25T09:00:00.123+01:00",
        end="2026-10-25T10:00:00.456+01:00",
        repeat="daily",
        recurrence=dict(count=1),
    )
    row["payload"] = spec.model_dump(mode="json", exclude={"id", "revision"})
    exact = occurrences(row, dict(id="owner"), date(2026, 10, 25), date(2026, 10, 26))[0]
    assert datetime.fromisoformat(exact["start"]).microsecond == 123000
    assert datetime.fromisoformat(exact["end"]).microsecond == 456000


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


def test_expanded_pages_are_bounded_without_losing_whole_series():
    from psycopg.types.json import Jsonb
    from server.db import connection

    owner, user = account()
    calendar = owner.post("/api/calendar/local", json=dict(id=str(uuid4()), title="Bounded pages")).json()
    path = "/api/calendar/local/" + calendar["id"] + "/events"
    payload = EventBody(
        id=uuid4(),
        title="Daily",
        start="2026-10-01T09:00:00Z",
        end="2026-10-01T10:00:00Z",
        repeat="daily",
        recurrence=dict(count=10),
        description="x" * 12000,
    ).model_dump(mode="json", exclude={"id", "revision"})
    with connection(user["id"]) as db:
        db.cursor().executemany(
            "INSERT INTO inbox_calendar_events(id,calendar_id,creator_id,payload,starts_at,ends_at) VALUES(%s,%s,%s,%s,%s,%s)",
            [
                (uuid4(), calendar["id"], user["id"], Jsonb(payload), payload["start"], payload["end"])
                for _ in range(80)
            ],
        )
    after = None
    identities = set()
    pages = 0
    while True:
        response = owner.get(path + "?start=2026-10-01&end=2026-11-01" + ("&after=" + after if after else ""))
        assert response.status_code == 200, response.text
        assert len(response.content) < 4 * 1024 * 1024
        body = response.json()
        pages += 1
        current = {(event["id"], event["occurrence_key"]) for event in body["items"]}
        assert not identities & current
        identities |= current
        if not body["next"]:
            break
        assert body["next"] != after and pages < 10
        after = body["next"]
    assert len(identities) == 800 and pages > 1
