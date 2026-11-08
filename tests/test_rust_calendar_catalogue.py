"""The calendar catalogue keeps rights and stable content invalidation tags."""
from uuid import uuid4

import pytest

from test_auth import account
from test_calendar import dav_server as dav_server
from test_calendar_sharing import event_body
from test_rust_api import auth, rust_server as rust_server
from test_rust_calendar_remote import calendar_account as calendar_account


@pytest.fixture(autouse=True)
def separate_database(isolated_database):
    pass


def without_stamps(rows):
    return [{key: value for key, value in row.items() if key != "stamp"} for row in rows]


def test_native_catalogue_is_private_stable_and_invalidates_changed_events(rust_server):
    owner, _ = account()
    stranger, _ = account()
    created = owner.post("/api/calendar/local", json={"id": str(uuid4()), "title": "Private calendar"}).json()
    path = "/api/calendar/overview"
    first = rust_server.get(path, headers=auth(owner))
    assert first.status_code == 200, first.text
    assert without_stamps(first.json()) == without_stamps(owner.get(path).json())
    assert first.json()[0]["stamp"]
    assert rust_server.get(path, headers=auth(owner)).json() == first.json()
    assert rust_server.get(path, headers=auth(stranger)).json() == []
    event = event_body()
    route = "/api/calendar/local/" + created["id"] + "/events"
    owner.post(route, json=event).raise_for_status()
    second = rust_server.get(path, headers=auth(owner)).json()
    assert second[0]["stamp"] != first.json()[0]["stamp"]
    assert without_stamps(second) == without_stamps(first.json())
    owner.delete(route + "/" + event["id"], params={"revision": 1}).raise_for_status()
    third = rust_server.get(path, headers=auth(owner)).json()
    assert third[0]["stamp"] != second[0]["stamp"]
    owner.put("/api/calendar/local/" + created["id"], json={"revision": 1, "title": "Archived", "archived": True}).raise_for_status()
    assert rust_server.get(path, headers=auth(owner)).json() == []
    assert len(rust_server.get(path, headers=auth(owner), params={"include_archived": True}).json()) == 1


def test_native_catalogue_keeps_provider_ids_and_access(calendar_account, rust_server):
    owner, _, saved, _ = calendar_account
    owner.post("/api/calendar/accounts/" + saved["id"] + "/sync").raise_for_status()
    path = "/api/calendar/overview"
    native = rust_server.get(path, headers=auth(owner))
    assert native.status_code == 200, native.text
    assert without_stamps(native.json()) == without_stamps(owner.get(path).json())
    assert native.json()[0]["source"] == "caldav"
    assert native.json()[0]["account_id"] == saved["id"]
    assert native.json()[0]["stamp"]
    owner.delete("/api/calendar/accounts/" + saved["id"]).raise_for_status()
    assert rust_server.get(path, headers=auth(owner)).json() == []
