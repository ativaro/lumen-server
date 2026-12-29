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
from test_code_content_api import project_tasks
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


# Hour and weekday in a condition are read on the person's clock. Far from Zurich and from UTC, so no hour is shared.
KOLKATA = "Asia/Kolkata"


def this_hour(zone):
    """True while the clock of `zone` shows this hour or the next."""
    hour = datetime.now(ZoneInfo(zone)).hour
    return {"any": [dict(field="hour", op="equals", value=(hour + n) % 24) for n in (0, 1)]}


def timed(zone, source=None):
    return plan(source or dict(kind="text", text=""), node("condition", this_hour(zone)), node("notify"))


def holds(client, item, **sample):
    """Whether the condition holds, asked both of the event test and of a run."""
    explained = client.post("/api/code-library/" + item["id"] + "/event-test",
                            json=dict(revision=item["revision"], event=sample))
    assert explained.status_code == 200, explained.text
    state = test_saved(client, item)["value"]["steps"][-1]["state"]
    assert state in ("completed", "skipped") and explained.json()["matched"] is (state == "completed")
    return state == "completed"


def someone_in(zone):
    client, user = account()
    client.put("/api/me/timezone", json=dict(timezone=zone)).raise_for_status()
    return client, user


def before_zones(client, flow):
    """An automation as it was saved before entries remembered a zone."""
    item = legacy(client, flow)
    with connection() as db:
        db.execute("UPDATE code_library SET condition_zone=NULL WHERE id=%s", (item["id"],))
    return client.get("/api/code-library/" + item["id"]).json()


def test_a_new_automation_reads_conditions_on_the_persons_clock():
    client, _ = someone_in(KOLKATA)
    flow = timed(KOLKATA)
    item = entry(client, flow)
    assert holds(client, item)
    assert item["condition_zone"] == KOLKATA
    # Its own column only: the version before refuses a key it does not know in the stored flow.
    assert item["definition"] == dict(flow=json.dumps(flow))


def test_an_automation_from_before_keeps_its_clock_until_its_flow_is_saved_again():
    client, _ = someone_in(KOLKATA)
    item = before_zones(client, timed("Europe/Zurich"))
    assert item["condition_zone"] is None and holds(client, item)
    renamed = edit(client, item, title="Still in Zurich", favorite=True)
    put_away = edit(client, renamed, archived=True)
    back = edit(client, put_away, archived=False)
    assert back["condition_zone"] is None and back["definition"] == item["definition"]
    assert holds(client, back)
    changed = edit(client, back, definition=dict(flow=json.dumps(timed(KOLKATA))))
    assert changed["condition_zone"] == KOLKATA and holds(client, changed)


def test_a_clock_and_its_conditions_share_one_zone():
    client, _ = someone_in(KOLKATA)
    item = entry(client, timed("Europe/Zurich", clock_source()))
    assert holds(client, item) and item["condition_zone"] == KOLKATA


@pytest.mark.parametrize("before", [True, False])
def test_conditions_of_a_calendar_automation(calendar_account, before):
    client, _, calendar, peer = calendar_account
    client.put("/api/me/timezone", json=dict(timezone=KOLKATA)).raise_for_status()
    tomorrow = datetime.now(timezone.utc) + timedelta(days=1)
    peer["data"]["ics"] = peer["data"]["ics"].replace("RECURRENCE-ID:20261006T100000Z\r\n", "").replace(
        "20261006", tomorrow.strftime("%Y%m%d"))
    client.post("/api/calendar/accounts/" + calendar["id"] + "/sync").raise_for_status()
    selected = next(c for c in client.get("/api/calendar/overview").json() if c.get("account_id") == calendar["id"])
    response = client.get("/api/code-library/event-sources",
                          params=dict(category="calendar", calendar_id=selected["id"]))
    response.raise_for_status()
    source = response.json()["items"][0]["config"]
    # An event from outside was read in UTC.
    zone = "UTC" if before else KOLKATA
    item = (before_zones if before else entry)(client, timed(zone, source))
    assert holds(client, item, event=source["trigger"]["event"])


def test_the_chosen_contents_count_days_on_the_persons_calendar():
    zurich = datetime.now(ZoneInfo("Europe/Zurich")).date()
    # One of the two is on another date than Zurich at any moment.
    zone = next(z for z in ("Pacific/Kiritimati", "Pacific/Pago_Pago") if datetime.now(ZoneInfo(z)).date() != zurich)
    client, _ = someone_in(zone)
    today = datetime.now(ZoneInfo(zone)).date()
    project, _ = project_tasks(client, [("Today", today), ("In a week", today + timedelta(days=7))])
    blocks = [dict(kind="tasks", project_id=project, scope="due", ids=[])]

    def chosen(item):
        contents = test_saved(client, item)["value"]["contents"]
        return contents["zone"], sorted(x["title"] for x in contents["groups"][0]["items"])

    flow = plan(dict(kind="text", text="", blocks=blocks))
    assert chosen(entry(client, flow)) == (zone, ["In a week", "Today"])
    # An entry from before keeps Zurich, a schedule keeps its own zone.
    assert chosen(before_zones(client, flow))[0] == "Europe/Zurich"
    assert chosen(entry(client, plan(dict(clock_source(), blocks=blocks))))[0] == "Europe/Zurich"
