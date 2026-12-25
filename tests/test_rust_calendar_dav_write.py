"""Conditional CalDAV writes use a real TLS peer, including lost acknowledgements."""

from uuid import uuid4

import pytest
from icalendar import Calendar

from test_calendar import dav_server as dav_server
from test_rust_api import auth, rust_server as rust_server
from test_rust_calendar_remote import calendar_account as calendar_account


@pytest.fixture(autouse=True)
def separate_database(isolated_database):
    pass


def proposal(account, **changes):
    return dict(
        id=str(uuid4()),
        account_id=account["id"],
        calendar="/cal/",
        title="Reviewed appointment",
        start="2026-10-29T09:00:00+01:00",
        end="2026-10-29T10:00:00+01:00",
        description="Description · Grüße",
        location="Room",
        **changes,
    )


def test_native_new_dav_proposal_needs_approval_and_cannot_send_twice(calendar_account, rust_server):
    owner, _, saved, peer = calendar_account
    body = proposal(saved)
    prepared = rust_server.post("/api/calendar/proposals", headers=auth(owner), json=body)
    assert prepared.status_code == 200, prepared.text
    assert prepared.json()["state"] == "pending" and prepared.json()["before"] is None
    assert not peer["writes"]
    assert (
        rust_server.post("/api/calendar/proposals", headers=auth(owner), json=body).json() == prepared.json()
    )
    path = "/api/calendar/proposals/" + prepared.json()["id"] + "/approve"
    approved = rust_server.post(path, headers=auth(owner))
    assert approved.status_code == 200, approved.text
    assert approved.json()["state"] == "accepted"
    assert peer["data"]["write_conditions"] == [{"match": None, "create": "*"}]
    assert len(peer["writes"]) == 1
    event = Calendar.from_ical(peer["writes"][0][1]).walk("VEVENT")[0]
    assert str(event["SUMMARY"]) == body["title"]
    assert rust_server.post(path, headers=auth(owner)).status_code == 409
    assert len(peer["writes"]) == 1


@pytest.mark.parametrize("login", [None, "another-user"])
def test_a_new_password_keeps_an_open_proposal_and_another_login_does_not(calendar_account, rust_server, login):
    owner, _, saved, peer = calendar_account
    prepared = rust_server.post("/api/calendar/proposals", headers=auth(owner), json=proposal(saved))
    prepared.raise_for_status()
    [current] = rust_server.get("/api/calendar/accounts", headers=auth(owner)).json()
    path = "/api/calendar/accounts/" + saved["id"] + "/settings"
    details = rust_server.get(path, headers=auth(owner)).json()
    # The stand-in knows one password; entering it anew is a new sign-in all the same.
    change = {"title": details["title"], "revision": current["revision"], "target_id": details["target_id"],
              "path": details["path"], "username": login or details["username"], "password": peer["cfg"]["password"]}
    rust_server.patch(path, headers=auth(owner), json=change).raise_for_status()
    approved = rust_server.post("/api/calendar/proposals/" + prepared.json()["id"] + "/approve", headers=auth(owner))
    assert approved.status_code == (409 if login else 200), approved.text
    assert len(peer["writes"]) == (0 if login else 1)


@pytest.mark.parametrize(
    "start_line",
    [
        "DTSTART;TZID=Europe/Zurich:20261029T090000",
        "DTSTART:20261029T080000Z",
        "DTSTART:20261029T090000",
    ],
)
def test_native_dav_title_edit_preserves_unknown_properties_and_original_time(
    calendar_account, rust_server, start_line
):
    owner, _, saved, peer = calendar_account
    original = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nX-ROOT-META:Keep me\r\nBEGIN:VEVENT\r\nUID:preserved@example.test\r\nDTSTART;TZID=Europe/Zurich:20261029T090000\r\nDURATION:PT1H\r\nSUMMARY:Before\r\nDESCRIPTION:Description · Grüße\r\nLOCATION:Room\r\nX-UNCHANGED:keep this\r\nX-REPEATED:first\r\nX-REPEATED:second\r\nBEGIN:VALARM\r\nACTION:DISPLAY\r\nTRIGGER:-PT5M\r\nDESCRIPTION:Keep reminder\r\nEND:VALARM\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
    original = original.replace("DTSTART;TZID=Europe/Zurich:20261029T090000", start_line)
    peer["data"]["get_handler"] = lambda path, headers: (200, {"ETag": '"one"'}, original.encode())
    body = proposal(saved, path="/cal/item.ics", etag='"one"')
    prepared = rust_server.post("/api/calendar/proposals", headers=auth(owner), json=body)
    assert prepared.status_code == 200, prepared.text
    assert prepared.json()["before"]["title"] == "Before"
    result = rust_server.post("/api/calendar/proposals/" + body["id"] + "/approve", headers=auth(owner))
    assert result.status_code == 200 and result.json()["state"] == "accepted", result.text
    assert len(peer["writes"]) == 1 and peer["writes"][0][0] == '"one"'
    raw = peer["writes"][0][1].decode()
    for kept in (
        "X-ROOT-META:Keep me",
        "X-UNCHANGED:keep this",
        "X-REPEATED:first",
        "X-REPEATED:second",
        "DURATION:PT1H",
        start_line,
        "TRIGGER:-PT5M",
    ):
        assert kept in raw
    event = Calendar.from_ical(raw).walk("VEVENT")[0]
    assert str(event["UID"]) == "preserved@example.test" and str(event["SUMMARY"]) == body["title"]


def test_native_dav_uncertain_write_is_not_replayed(calendar_account, rust_server):
    owner, _, saved, peer = calendar_account
    body = proposal(saved)
    prepared = rust_server.post("/api/calendar/proposals", headers=auth(owner), json=body)
    assert prepared.status_code == 200, prepared.text
    peer["data"]["drop_put_response"] = True
    path = "/api/calendar/proposals/" + body["id"] + "/approve"
    result = rust_server.post(path, headers=auth(owner))
    assert result.status_code == 200 and result.json()["state"] == "uncertain", result.text
    assert len(peer["writes"]) == 1
    assert rust_server.post(path, headers=auth(owner)).status_code == 409
    assert len(peer["writes"]) == 1


def test_native_dav_conditional_conflict_is_final(calendar_account, rust_server):
    owner, _, saved, peer = calendar_account
    body = proposal(saved)
    prepared = rust_server.post("/api/calendar/proposals", headers=auth(owner), json=body)
    assert prepared.status_code == 200, prepared.text
    peer["data"]["put_status"] = 412
    path = "/api/calendar/proposals/" + body["id"] + "/approve"
    response = rust_server.post(path, headers=auth(owner))
    assert response.status_code == 200 and response.json()["state"] == "conflict", response.text
    assert rust_server.post(path, headers=auth(owner)).status_code == 409
    assert len(peer["writes"]) == 1


def test_native_collection_proposal_checks_current_rights_and_preserves_fields(calendar_account, rust_server):
    from test_calendar_sharing import event_body
    from test_auth import account

    owner, _, saved, peer = calendar_account
    synced = rust_server.post("/api/calendar/accounts/" + saved["id"] + "/sync", headers=auth(owner))
    assert synced.status_code == 200, synced.text
    collection = next(
        v
        for v in rust_server.get("/api/calendar/overview", headers=auth(owner)).json()
        if v.get("account_id") == saved["id"]
    )
    url = "/api/calendar/view/" + collection["id"] + "/proposals"
    body = {**event_body(), "title": "New provider event " + "a" * 220}
    prepared = rust_server.post(url, headers=auth(owner), json=body)
    assert prepared.status_code == 200, prepared.text
    assert prepared.json()["after"]["title"] == body["title"]
    assert not peer["writes"]
    assert rust_server.post(url, headers=auth(owner), json={**body, "repeat": "daily"}).status_code == 422
    foreign, _ = account()
    assert rust_server.post(url, headers=auth(foreign), json=body).status_code == 404
