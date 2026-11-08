"""Individual calendar occurrences retain the same source, cache and permissions."""
import pytest

from test_auth import account
from test_calendar import dav_server as dav_server
from test_rust_api import auth, rust_server as rust_server
from test_rust_calendar_remote import calendar_account as calendar_account
from test_calendar_series import series, change


@pytest.fixture(autouse=True)
def separate_database(isolated_database):
    pass


def test_native_local_occurrence_detail_and_moved_exception(rust_server):
    owner, _, path, body = series()
    calendar = path.split("/")[-2]
    url = "/api/calendar/view/" + calendar + "/events/" + body["id"]
    for query in ({}, {"occurrence": "2026-10-27T08:00:00Z"}):
        expected = owner.get(url, params=query)
        actual = rust_server.get(url, headers=auth(owner), params=query)
        assert actual.status_code == expected.status_code == 200, actual.text
        assert actual.json() == expected.json()
    moved = change(body, {"title": "Moved", "start": "2026-10-10T15:00:00+02:00", "end": "2026-10-10T16:00:00+02:00"})
    owner.patch(path + "/" + body["id"] + "/occurrence", json=moved).raise_for_status()
    query = {"occurrence": "2026-10-27T08:00:00Z"}
    actual = rust_server.get(url, headers=auth(owner), params=query)
    assert actual.status_code == 200, actual.text
    assert actual.json() == owner.get(url, params=query).json()
    foreign, _ = account()
    assert rust_server.get(url, headers=auth(foreign)).status_code == 404
    for key in ("not-a-date", "2026-10-27T08:00:00", "0001-01-01", "9999-12-31"):
        assert rust_server.get(url, headers=auth(owner), params={"occurrence": key}).status_code == 422


def test_native_external_detail_uses_current_provider_occurrence(calendar_account, rust_server):
    owner, _, saved, _ = calendar_account
    rust_server.post("/api/calendar/accounts/" + saved["id"] + "/sync", headers=auth(owner)).raise_for_status()
    row = rust_server.get("/api/calendar/overview", headers=auth(owner)).json()[0]
    path = "/api/calendar/view/" + row["id"] + "/events"
    listing = rust_server.get(path, headers=auth(owner), params={"start": "2026-10-01", "end": "2026-11-01"})
    assert listing.status_code == 200, listing.text
    event = listing.json()["items"][0]
    url = path + "/" + event["id"]
    query = {"occurrence": event.get("occurrence_key", event["start"])}
    actual = rust_server.get(url, headers=auth(owner), params=query)
    assert actual.status_code == 200, actual.text
    assert actual.json() == owner.get(url, params=query).json()
    assert rust_server.get(url, headers=auth(owner), params={"occurrence": "2000-01-01"}).status_code == 404
    rust_server.delete("/api/calendar/accounts/" + saved["id"], headers=auth(owner)).raise_for_status()
    assert rust_server.get(url, headers=auth(owner)).status_code == 404
