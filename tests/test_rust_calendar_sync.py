"""Private native scheduler refreshes real TLS calendars without a browser."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from rust_tool_fixture import drive_tools as drive_tools
from database import connection
from test_calendar import dav_server as dav_server
from test_rust_api import auth, rust_server as rust_server
from test_rust_calendar_remote import calendar_account as calendar_account, initial_read


@pytest.fixture(autouse=True)
def separate_database(isolated_database):
    pass


def run(operation="process", account=None):
    import native_worker
    return native_worker.calendar_due() if operation == "enqueue" else native_worker.calendar_sync(account)


def opened(calendar_account, request):
    owner, user, account, peer = calendar_account
    native = request.getfixturevalue("rust_server")
    initial_read(native, owner, account["id"])
    assert run("enqueue") is False, "the first list is already current"
    with connection(user["id"]) as db:
        db.execute("UPDATE calendar_accounts SET checked_at=now()-interval '2 days' WHERE id=%s", (account["id"],))
    assert run("enqueue") is True
    assert run(account=account["id"]) is True
    calendar = next(
        row
        for row in native.get("/api/calendar/overview", headers=auth(owner)).json()
        if row.get("account_id") == account["id"]
    )
    path = "/api/calendar/view/" + calendar["id"] + "/events"
    params = {"start": "2026-10-01", "end": "2026-11-01", "timezone": "UTC"}
    loaded = native.get(path, headers=auth(owner), params=params)
    assert loaded.status_code == 200, loaded.text
    assert loaded.json()["items"][0]["title"] == "Expanded occurrence"
    return owner, user, account, peer, native, calendar, path, params


def test_native_calendar_background_refresh_retains_ids_and_real_last_use(
    calendar_account, drive_tools, request
):
    owner, user, account, peer, native, calendar, path, params = opened(calendar_account, request)
    with connection(user["id"]) as db:
        prior = db.execute(
            "UPDATE calendar_external_ranges SET requested_at=now()-interval '1 day',refreshed_at=now()-interval '5 minutes',refresh_after=now()-interval '1 minute' RETURNING requested_at"
        ).fetchone()["requested_at"]
    peer["data"]["ics"] = peer["data"]["ics"].replace("Expanded occurrence", "Refreshed in background")
    assert run(account=account["id"]) is True
    with connection(user["id"]) as db:
        after = db.execute("SELECT requested_at,last_error FROM calendar_external_ranges").fetchone()
        assert after["requested_at"] == prior and after["last_error"] == ""
    refreshed = native.get(path, headers=auth(owner), params=params)
    assert refreshed.status_code == 200 and refreshed.json()["cached"] is True, refreshed.text
    assert refreshed.json()["items"][0]["title"] == "Refreshed in background"
    assert native.get("/api/calendar/overview", headers=auth(owner)).json()[0]["id"] == calendar["id"]
    with connection(user["id"]) as db:
        db.execute(
            "UPDATE calendar_external_ranges SET requested_at=now()-interval '8 days',refresh_after=now()-interval '1 minute'"
        )
    assert run("enqueue") is False
    assert not peer["writes"]


def test_native_calendar_background_failure_waits_and_parallel_runs_do_not_duplicate(
    calendar_account, drive_tools, request
):
    owner, user, account, peer, native, calendar, path, params = opened(calendar_account, request)
    with connection(user["id"]) as db:
        db.execute("UPDATE calendar_external_ranges SET refresh_after=now()-interval '1 minute'")
    peer["data"]["blocked"] = True
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(run, account=account["id"])
        assert peer["data"]["ready"].wait(5)
        assert run(account=account["id"]) is False
        peer["data"]["release"].set()
        assert first.result(10) is True
    peer["data"]["blocked"] = False
    peer["data"]["status"] = 503
    with connection(user["id"]) as db:
        db.execute("UPDATE calendar_external_ranges SET refresh_after=now()-interval '1 minute'")
    assert run(account=account["id"]) is True
    with connection(user["id"]) as db:
        state = db.execute(
            "SELECT last_error,refresh_after>now() delayed FROM calendar_external_ranges"
        ).fetchone()
        assert state["last_error"] and state["delayed"]
    assert run("enqueue") is False
    failed = native.get(path, headers=auth(owner), params=params)
    assert failed.status_code == 502 and "Expanded occurrence" not in failed.text
    assert owner.delete("/api/calendar/accounts/" + account["id"]).status_code == 200
    assert run(account=account["id"]) is False
    assert not peer["writes"]


def test_native_calendar_cache_keeps_only_recent_windows(calendar_account, drive_tools, request):
    from datetime import date, timedelta

    owner, user, account, peer, native, calendar, path, params = opened(calendar_account, request)
    first = date(2026, 11, 1)
    for index in range(14):
        start = first + timedelta(days=index)
        response = native.get(
            path,
            headers=auth(owner),
            params={**params, "start": str(start), "end": str(start + timedelta(days=1))},
        )
        assert response.status_code == 200, response.text
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) n FROM calendar_external_ranges").fetchone()["n"] == 12
    assert not peer["writes"]
