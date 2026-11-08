"""Established search/availability cases run against native calendar requests."""
import pytest
from uuid import uuid4

import test_calendar_search as cases
from test_auth import account
from test_rust_api import auth
from test_rust_api import rust_server as rust_server
from test_rust_calendar_series import native_calendar as native_calendar
from test_rust_calendar_series import separate_database as separate_database


@pytest.mark.parametrize("scenario", [name for name in vars(cases) if name.startswith("test_")])
def test_existing_calendar_search_contract(scenario, native_calendar):
    getattr(cases, scenario)()


def test_calendar_search_requires_write_request_protection(rust_server):
    owner, identity, _ = cases.fixture()
    query = dict(calendars=[identity], start="2026-11-01", end="2026-11-17", timezone="Europe/Zurich")
    for route in ("/api/calendar/search", "/api/calendar/availability"):
        response = rust_server.post(route, headers={**auth(owner), "X-Lumen-CSRF": "wrong"}, json=query)
        assert response.status_code == 403, response.text
        response = rust_server.post(route, headers={**auth(owner), "Origin": "https://outside.invalid"}, json=query)
        assert response.status_code == 403, response.text
        assert rust_server.post(route + "?workspace=retired", headers=auth(owner), json=query).status_code == 410
        foreign, _ = account()
        assert rust_server.post(route, headers=auth(foreign), json=query).status_code == 404


def test_search_pages_unicode_and_timezone_gaps(rust_server):
    owner, identity, _ = cases.fixture()
    path = "/api/calendar/local/" + identity + "/events"
    ids = set()
    for index in range(101):
        body = cases.event_body(id=str(uuid4()), title="Straße " + str(index), start="2026-11-02T12:00:00+01:00", end="2026-11-02T13:00:00+01:00")
        response = rust_server.post(path, headers=auth(owner), json=body)
        assert response.status_code == 200, response.text
        ids.add(response.json()["id"])
    query = dict(calendars=[identity], start="2026-11-01", end="2026-11-17", timezone="Europe/Zurich", query="STRASSE")
    first = rust_server.post("/api/calendar/search", headers=auth(owner), json=query)
    assert first.status_code == 200, first.text
    first = first.json()
    assert len(first["items"]) == 100 and first["next"] == 100 and first["total"] == 101
    second = rust_server.post("/api/calendar/search", headers=auth(owner), json={**query, "offset": 100}).json()
    assert len(second["items"]) == 1 and second["next"] is None and second["total"] == 101
    assert {item["id"] for item in first["items"] + second["items"]} == ids
    assert owner.post("/api/calendar/search", json=query).json() == first
    for changed in ({"offset": 20001}, {"calendars": [identity, identity]}, {"timezone": "Invalid/Zone"}):
        assert rust_server.post("/api/calendar/search", headers=auth(owner), json={**query, **changed}).status_code == 422
    gap = dict(calendars=[identity], start="2026-03-29", end="2026-03-30", timezone="Europe/Zurich", start_time="02:30", end_time="04:00", weekdays=[6])
    assert rust_server.post("/api/calendar/availability", headers=auth(owner), json=gap).status_code == 422
    assert owner.post("/api/calendar/availability", json=gap).status_code == 422
