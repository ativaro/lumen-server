from datetime import date, timedelta
from uuid import uuid4
from server import calendar_dav as dav
from server.db import connection
from test_inbox import setup
from test_auth import account


def source(monkeypatch, tmp_path):
    client, user, _ = setup(monkeypatch, tmp_path)
    target = client.post(
        "/api/inbox/targets", json=dict(host=uuid4().hex + ".test", port=443, protocol="caldav")
    ).json()
    identity = str(uuid4())
    assert (
        client.post(
            "/api/calendar/accounts",
            json=dict(
                id=identity,
                title="Cached source",
                target_id=target["id"],
                path="/dav",
                username="synthetic",
                password="synthetic",
                store_credentials=True,
            ),
        ).status_code
        == 200
    )
    monkeypatch.setattr(
        dav, "collections", lambda *args: [dict(path="/dav", name="Private calendar", writable=True)]
    )
    state = {"title": "Private cached appointment", "calls": 0, "windows": []}

    def events(target, cfg, calendar, start, end):
        state["calls"] += 1
        state["windows"].append((start, end))
        return [
            dict(
                path="/dav/event.ics",
                etag='"one"',
                title=state["title"],
                start="2026-11-02T10:00:00+01:00",
                end="2026-11-02T11:00:00+01:00",
                description="",
                location="",
                recurring=False,
                invited=False,
            )
        ]

    monkeypatch.setattr(dav, "events", events)
    assert client.post("/api/calendar/accounts/" + identity + "/sync", json={}).status_code == 200
    calendar = client.get("/api/calendar/overview").json()[0]["id"]
    return client, user, identity, calendar, state


def test_cache_is_private_encrypted_and_free_time_reads_fresh_sources(
    monkeypatch, tmp_path, isolated_database
):
    client, user, identity, calendar, state = source(monkeypatch, tmp_path)
    path = (
        "/api/calendar/view/" + calendar + "/events?start=2026-11-02&end=2026-11-03&timezone=Europe%2FZurich"
    )
    first = client.get(path)
    assert first.status_code == 200, first.text
    assert client.get(path).json()["items"] == first.json()["items"]
    assert state["calls"] == 1
    assert state["windows"][0][0].isoformat() == "2026-11-01T23:00:00+00:00"
    with connection(user["id"]) as db:
        row = db.execute("SELECT * FROM calendar_external_ranges").fetchone()
        assert "Private cached appointment" not in row["config_cipher"]
    stranger, _ = account()
    assert stranger.get(path).status_code == 404
    query = dict(calendars=[calendar], start="2026-11-02", end="2026-11-03", timezone="Europe/Zurich")
    assert client.post("/api/calendar/availability", json=query).status_code == 200
    assert state["calls"] == 2
    assert client.delete("/api/calendar/accounts/" + identity).status_code == 200
    assert client.get(path).status_code == 404 and state["calls"] == 2


def test_existing_worker_refreshes_requested_ranges_without_a_browser(
    monkeypatch, tmp_path, isolated_database
):
    client, user, identity, calendar, state = source(monkeypatch, tmp_path)
    path = "/api/calendar/view/" + calendar + "/events?start=2026-11-02&end=2026-11-03"
    assert client.get(path).status_code == 200
    state["title"] = "Refreshed in background"
    with connection(user["id"]) as db:
        db.execute("UPDATE calendar_external_ranges SET refresh_after=now()-interval '1 minute'")
    from server.calendar_cache import process

    process()
    result = client.get(path)
    assert result.status_code == 200, result.text
    assert result.json()["items"][0]["title"] == "Refreshed in background" and state["calls"] == 2


def test_uncertain_caldav_rights_allow_a_checked_proposal_without_claiming_ownership(
    monkeypatch, tmp_path, isolated_database
):
    client, user, identity, calendar, state = source(monkeypatch, tmp_path)
    monkeypatch.setattr(
        dav, "collections", lambda *args: [dict(path="/dav", name="Private calendar", writable=None)]
    )
    assert client.post("/api/calendar/accounts/" + identity + "/sync", json={}).status_code == 200
    info = client.get("/api/calendar/overview").json()[0]
    assert info["role"] == "editor" and info["rights_known"] is False
    monkeypatch.setattr(
        dav,
        "prepare",
        lambda *args: dict(
            before=None,
            after=dict(
                title="Checked proposal",
                start="2026-11-02T10:00:00Z",
                end="2026-11-02T11:00:00Z",
                description="",
                location="",
            ),
            path="/dav/new.ics",
            etag="",
            ics="Synthetic",
        ),
    )
    result = client.post(
        "/api/calendar/view/" + calendar + "/proposals",
        json=dict(
            id=str(uuid4()),
            title="Checked proposal",
            start="2026-11-02T10:00:00Z",
            end="2026-11-02T11:00:00Z",
        ),
    )
    assert result.status_code == 200 and result.json()["state"] == "pending", result.text


def test_technical_cache_is_bounded_and_a_failure_cannot_serve_stale_data(
    monkeypatch, tmp_path, isolated_database
):
    client, user, identity, calendar, state = source(monkeypatch, tmp_path)
    start = date(2026, 11, 1)
    for index in range(14):
        day = start + timedelta(days=index)
        assert (
            client.get(
                "/api/calendar/view/" + calendar + "/events",
                params=dict(start=day.isoformat(), end=(day + timedelta(days=1)).isoformat()),
            ).status_code
            == 200
        )
    with connection(user["id"]) as db:
        assert db.execute("SELECT count(*) n FROM calendar_external_ranges").fetchone()["n"] == 12
        db.execute("UPDATE calendar_external_ranges SET refresh_after=now()-interval '1 minute'")

    def unavailable(*args):
        raise RuntimeError("Synthetic unavailable provider")

    monkeypatch.setattr(dav, "events", unavailable)
    from server.calendar_cache import process

    process()
    with connection(user["id"]) as db:
        failed = db.execute("SELECT * FROM calendar_external_ranges WHERE last_error<>''").fetchone()
        assert failed is not None
    result = client.get(
        "/api/calendar/view/" + calendar + "/events",
        params=dict(
            start=failed["start_date"].isoformat(),
            end=failed["end_date"].isoformat(),
            timezone=failed["timezone"],
        ),
    )
    assert result.status_code == 502 and "Private cached" not in result.text


def test_account_discovery_error_invalidates_even_a_recent_range(monkeypatch, tmp_path, isolated_database):
    client, user, identity, calendar, state = source(monkeypatch, tmp_path)
    path = "/api/calendar/view/" + calendar + "/events?start=2026-11-01&end=2026-11-03"
    assert client.get(path).status_code == 200
    with connection(user["id"]) as db:
        db.execute(
            "UPDATE calendar_accounts SET connection_error='Synthetic discovery failure' WHERE id=%s",
            (identity,),
        )
    response = client.get(path)
    assert response.status_code == 502 and "Private cached appointment" not in response.text
