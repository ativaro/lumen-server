"""The clock on a saved automation cannot depend on where its owner opens Lumen today."""
import json
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest
from code_clock import tick
from code_plans import node, plan
from database import connection
from test_auth import account
from test_calendar import dav_server as dav_server
from test_code_runtime_v3 import entry
from test_code_triggers_v3 import clock_source, due, enable, test_saved
from test_rust_calendar_remote import calendar_account as calendar_account
from test_rust_code_triggers import live, trigger as status

pytestmark = pytest.mark.usefixtures("isolated_database")
NY = "America/New_York"


def legacy(client, flow):
    item = entry(client, flow)
    # Restore the exact pre-update representation, even after the writer starts adding a zone.
    with connection() as db:
        db.execute("UPDATE code_library SET definition=jsonb_build_object('flow',%s::text) WHERE id=%s",
                   (json.dumps(flow), item["id"]))
    return client.get("/api/code-library/" + item["id"]).json()


def daily():
    source = clock_source()
    del source["trigger"]["timezone"]
    source["trigger"]["clock"]["kind"] = "daily"
    return plan(source, node("save_note", "Morning"))


def test_two_starts_on_the_original_clock():
    client, user = account()
    client.put("/api/me/timezone", json=dict(timezone=NY)).raise_for_status()
    item = legacy(client, daily())
    test_saved(client, item)
    enable(client, item).raise_for_status()
    first = datetime(2027, 1, 4, 7, tzinfo=timezone.utc)
    due(item, first + timedelta(seconds=1))
    for day in (0, 1):
        start_time = first + timedelta(days=day)
        for second in (0, 1, 2):
            tick(start_time + timedelta(seconds=second))
        assert status(item)["next_run"] == start_time + timedelta(days=1)
    assert [run["state"] for run in live(user, item)] == ["completed", "completed"]


def test_new_schedule_carries_the_persons_zone():
    client, _ = account()
    client.put("/api/me/timezone", json=dict(timezone=NY)).raise_for_status()
    saved = entry(client, daily())
    first = json.loads(saved["definition"]["flow"])["nodes"][0]
    assert json.loads(first["config"])["trigger"]["timezone"] == NY


def test_unchanged_external_event_does_not_fire_on_a_change_of_account_zone(calendar_account):
    client, user, calendar, peer = calendar_account
    tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
    peer["data"]["ics"] = peer["data"]["ics"].replace("RECURRENCE-ID:20261006T100000Z\r\n", "").replace(
        "20261006", tomorrow.strftime("%Y%m%d"))
    client.post("/api/calendar/accounts/" + calendar["id"] + "/sync").raise_for_status()
    selected = next(c for c in client.get("/api/calendar/overview").json() if c.get("account_id") == calendar["id"])
    path = "/api/calendar/view/" + selected["id"] + "/events"
    event = client.get(path, params=dict(start=str(tomorrow.date()), end=str(tomorrow.date()+timedelta(days=1)),
                                         timezone="UTC")).json()["items"][0]
    trigger = dict(kind="calendar", calendar_id=selected["id"], event="changed",
                   sample=dict(uid=event["id"], start=event["start"]))
    item = legacy(client, plan(dict(kind="calendar", text="", trigger=trigger), node("notify")))
    test_saved(client, item)
    enable(client, item).raise_for_status()
    client.put("/api/me/timezone", json=dict(timezone=NY)).raise_for_status()
    now = datetime.now(timezone.utc) + timedelta(minutes=2)
    due(item, now)
    tick(now)
    row = status(item)
    assert row["enabled"] and row["observed"]["known"]
    assert datetime.fromisoformat(row["observed"]["checked_at"]) == now
    assert not live(user, item)


def edit(client, item, **changes):
    from test_code_management import payload
    response = client.put("/api/code-library/" + item["id"], json=payload(item, event_settings_version=1, **changes))
    response.raise_for_status()
    return response.json()


def test_renaming_an_active_legacy_clock_preserves_its_test_and_next_start():
    client, _ = account()
    client.put("/api/me/timezone", json=dict(timezone=NY)).raise_for_status()
    item = legacy(client, daily())
    test_saved(client, item)
    enable(client, item).raise_for_status()
    before = status(item)
    renamed = edit(client, item, title="Still scheduled")
    assert renamed["definition"] == item["definition"]
    after = status(renamed)
    assert after["enabled"] and after["test_run_id"] == before["test_run_id"]
    assert after["next_run"] == before["next_run"]


@pytest.mark.parametrize("rule_zone", [None, "UTC"])
def test_a_floating_calendar_sample_matches_the_saved_test(calendar_account, rule_zone):
    client, _, calendar, peer = calendar_account
    client.put("/api/me/timezone", json=dict(timezone=NY)).raise_for_status()
    tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
    ics = peer["data"]["ics"].replace("RECURRENCE-ID:20261006T100000Z\r\n", "")
    peer["data"]["ics"] = ics.replace("20261006", tomorrow.strftime("%Y%m%d")).replace(
        "T100000Z", "T100000").replace("T110000Z", "T110000")
    client.post("/api/calendar/accounts/" + calendar["id"] + "/sync").raise_for_status()
    selected = next(c for c in client.get("/api/calendar/overview").json() if c.get("account_id") == calendar["id"])
    params = dict(category="calendar", calendar_id=selected["id"])
    if rule_zone:
        params["timezone"] = rule_zone
    response = client.get("/api/code-library/event-sources", params=params)
    response.raise_for_status()
    source = response.json()["items"][0]["config"]
    zone = rule_zone or NY
    assert source["trigger"]["timezone"] == zone
    assert datetime.fromisoformat(source["trigger"]["sample"]["start"]).astimezone(ZoneInfo(zone)).hour == 10
    test_saved(client, entry(client, plan(source, node("notify"))))
