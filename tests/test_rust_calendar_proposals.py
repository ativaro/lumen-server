"""A change in a connected calendar waits in a private, immutable proposal until she allows it."""
from concurrent.futures import ThreadPoolExecutor

from database import connection
from test_calendar import dav_server as dav_server
from test_desktop_inbox import connect
from test_desktop_seat import DECISION, seat
from test_rust_api import auth, rust_server as rust_server
from test_rust_calendar_dav_write import proposal, saving, separate_database as separate_database
from test_rust_calendar_remote import calendar_account as calendar_account


def test_a_proposal_expires_and_two_approvals_write_once(calendar_account, rust_server):
    owner, _, saved, peer = calendar_account
    expired = saving(rust_server, owner, proposal(saved)).json()
    with connection() as db:
        db.execute("UPDATE calendar_proposals SET expires=now()-interval '1 minute' WHERE id=%s", (expired["id"],))
    assert rust_server.post("/api/calendar/proposals/" + expired["id"] + "/approve", headers=auth(owner)).status_code == 409
    assert not peer["writes"]
    active = saving(rust_server, owner, proposal(saved)).json()
    path = "/api/calendar/proposals/" + active["id"] + "/approve"
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(rust_server.post, path, headers=auth(owner)) for _ in range(2)]
        results = [future.result() for future in futures]
    assert sorted(response.status_code for response in results) == [200, 409]
    assert len(peer["writes"]) == 1


def test_a_desktop_session_approves_a_calendar_proposal_only_with_the_persons_key(calendar_account, rust_server):
    """Review 01.12.2026, M1: a calendar change is written in her name; the Inbox window's session, which a program with
    the device token can issue as well, says yes for her only when it was issued with her own key."""
    owner, user, saved, peer = calendar_account
    value = saving(rust_server, owner, proposal(saved)).json()
    device, desktop = connect(owner, user, ["inbox"])
    path = "/api/calendar/proposals/" + value["id"]
    denied = rust_server.post(path + "/approve", headers=auth(desktop))
    assert denied.status_code == 403 and DECISION in denied.json()["detail"], denied.text
    assert "Verbindung wiederherstellen" in denied.json()["detail"]
    assert rust_server.get("/api/calendar/proposals", headers=auth(desktop)).json()[0]["state"] == "pending"
    assert not peer["writes"]
    # The refusal changed nothing: the same proposal is still open for the session that carries her key.
    seat(device["id"])
    approved = rust_server.post(path + "/approve", headers=auth(desktop))
    assert approved.status_code == 200 and approved.json()["state"] == "accepted", approved.text
    assert len(peer["writes"]) == 1
