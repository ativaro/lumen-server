"""A person's time zone is her device's until she chooses one (`PUT /api/me/timezone`, `web/tests/account-zone.browser.js`)."""
import re
from datetime import datetime, timedelta
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

import native_worker
from database import connection
from rust_tool_fixture import drive_tools as drive_tools, invoke, running
from test_auth import account
from test_mobile_scopes import paired_mobile
from test_rust_api import auth, rust_server as rust_server  # noqa: F401  (fixture)
from test_taskexec import submit

pytestmark = pytest.mark.usefixtures("isolated_database")
DELIVERY = "/api/notifications/delivery"


def say(server, client, zone):
    return server.put("/api/me/timezone", headers=auth(client), json={"timezone": zone})


def missing(server, client):
    profile = server.get("/api/me", headers=auth(client)).json()
    # Named only while she has none: a page of before, and a mocked one, ask for nothing.
    assert profile.get("time_zone_missing", True) is True, profile
    return "time_zone_missing" in profile


def stored(user):
    with connection(user["id"]) as db:
        row = db.execute("SELECT revision,proactive_push,delivery FROM notification_preferences").fetchone()
    return row and (row["revision"], row["proactive_push"], row["delivery"])


def test_her_device_says_the_zone_once_and_the_runs_and_the_quiet_time_use_it(monkeypatch, rust_server):
    owner, user = account()
    assert missing(rust_server, owner) and stored(user) is None
    answer = say(rust_server, owner, "Europe/Berlin")
    assert answer.status_code == 200, answer.text
    assert stored(user) == (1, False, {"timezone": "Europe/Berlin"})
    assert not missing(rust_server, owner)
    shown = owner.get(DELIVERY).json()
    assert (shown["timezone"], shown["quiet_from"], shown["quiet_until"], shown["revision"]) == ("Europe/Berlin", 22, 8, 1)
    # Another device, elsewhere: the first word holds.
    assert say(rust_server, owner, "America/New_York").status_code == 200
    assert stored(user) == (1, False, {"timezone": "Europe/Berlin"})

    contexts = []

    def respond(task, context, check, *_):
        check()
        contexts.append(context)
        return "Antwort."

    monkeypatch.setattr(native_worker, "respond", respond)
    chat = submit(owner, tools=True)
    assert native_worker.step(f"execute:{chat}:1") == {"ran": "native"}
    offset = datetime.now(ZoneInfo("Europe/Berlin")).strftime("%z")
    line = rf"Now: \w+ \d{{4}}-\d{{2}}-\d{{2}} \d{{2}}:\d{{2}} \{offset[:3]}:{offset[3:]} \(Europe/Berlin\)\."
    assert re.search(line, contexts[-1]), contexts[-1]

    # The quiet time is hers: a reminder of 23:30 her clock goes to the phone at 8 her clock.
    due = (datetime.now(ZoneInfo("Europe/Berlin")) + timedelta(days=3)).replace(hour=23, minute=30, second=0, microsecond=0)
    body = {"title": "Spät", "due": due.isoformat(), "idempotency_key": str(uuid4())}
    owner.post("/api/notifications/reminders", json=body).raise_for_status()
    with connection(user["id"]) as db:
        after = db.execute("SELECT push_after FROM notifications WHERE reminder_key=%s", (body["idempotency_key"],)).fetchone()["push_after"]
    assert after == (due + timedelta(days=1)).replace(hour=8, minute=0)


def test_the_daily_overview_and_a_routine_lumen_prepares_use_her_zone(rust_server, drive_tools):
    owner, user = account()
    say(rust_server, owner, "Asia/Kathmandu").raise_for_status()
    task = running(owner, user)
    assert invoke(task, "lumen_news_since", {})["timezone"] == "Asia/Kathmandu"
    plan = {"name": "Morgens", "prompt": "Sieh nach.", "cron": "0 8 * * *"}
    preview = invoke(task, "lumen_routine_preview", plan)
    assert preview["next_runs"][0].endswith("02:15:00+00:00"), preview
    assert invoke(task, "lumen_routine_prepare", plan)["timezone"] == "Asia/Kathmandu"
    named = invoke(task, "lumen_routine_prepare", dict(plan, name="Dort", timezone="America/New_York"))
    assert named["timezone"] == "America/New_York"


def test_a_routine_saved_without_a_zone_gets_hers_and_keeps_its_own_when_edited(rust_server):
    owner, _ = account()
    say(rust_server, owner, "Asia/Kathmandu").raise_for_status()
    body = {"name": "Morgens", "prompt": "Sieh nach.", "trigger": "schedule", "cron": "0 8 * * *"}
    made = rust_server.post("/api/routines", headers=auth(owner), json=body)
    assert made.status_code == 200, made.text
    assert made.json()["timezone"] == "Asia/Kathmandu"
    path = "/api/routines/" + made.json()["id"]
    there = rust_server.put(path, headers=auth(owner), json=dict(body, timezone="America/New_York", revision=made.json()["revision"]))
    assert there.status_code == 200, there.text
    kept = rust_server.put(path, headers=auth(owner), json=dict(body, name="Neu", revision=there.json()["revision"]))
    assert kept.status_code == 200, kept.text
    assert (kept.json()["name"], kept.json()["timezone"]) == ("Neu", "America/New_York")


def test_a_zone_she_has_saved_stays_also_utc(rust_server):
    owner, user = account()
    value = owner.get(DELIVERY).json()
    owner.put(DELIVERY, json=value).raise_for_status()
    before = stored(user)
    assert before[2]["timezone"] == "UTC" and not missing(rust_server, owner)
    assert say(rust_server, owner, "Europe/Berlin").status_code == 200
    assert stored(user) == before


def test_a_row_without_a_zone_gets_the_one_key_and_nothing_else_changes(rust_server):
    owner, user = account()
    # The switch for proactive notices alone: a row with a revision and no zone.
    owner.put("/api/notifications/preferences", json={"revision": 0, "proactive_push": True}).raise_for_status()
    assert stored(user) == (1, True, {}) and missing(rust_server, owner)
    say(rust_server, owner, "Europe/Berlin").raise_for_status()
    assert stored(user) == (2, True, {"timezone": "Europe/Berlin"})


def test_a_page_that_read_before_the_zone_was_said_is_told_once_and_saves_after_reading_again(rust_server):
    owner, user = account()
    value = owner.get(DELIVERY).json()
    assert (value["revision"], value["timezone"]) == (0, "UTC")
    say(rust_server, owner, "Europe/Berlin").raise_for_status()
    assert owner.put(DELIVERY, json=dict(value, quiet_from=21)).status_code == 409
    fresh = owner.get(DELIVERY).json()
    assert (fresh["revision"], fresh["timezone"]) == (1, "Europe/Berlin")
    saved = owner.put(DELIVERY, json=dict(fresh, quiet_from=21))
    assert saved.status_code == 200 and saved.json()["revision"] == 2, saved.text
    assert stored(user)[2]["timezone"] == "Europe/Berlin" and stored(user)[2]["quiet_from"] == 21

    other, person = account()
    say(rust_server, other, "Europe/Berlin").raise_for_status()
    switch = lambda revision: other.put("/api/notifications/preferences", json={"revision": revision, "proactive_push": True})
    assert switch(0).status_code == 409 and switch(1).status_code == 200
    assert stored(person) == (2, True, {"timezone": "Europe/Berlin"})


def test_only_a_zone_the_server_knows_and_only_from_a_signed_in_page(rust_server):
    owner, user = account()
    for zone in ("Missing/Zone", "Etc/Unknown", "", None, 2, "x" * 101):
        assert say(rust_server, owner, zone).status_code == 422, zone
    body = {"timezone": "Europe/Berlin"}
    assert rust_server.put("/api/me/timezone", headers={**auth(owner), "X-Lumen-CSRF": "wrong"}, json=body).status_code == 403
    assert rust_server.put("/api/me/timezone", json=body).status_code in (401, 403)
    assert stored(user) is None and missing(rust_server, owner)


def test_a_phone_without_the_right_to_notifications_says_it_too(rust_server):
    owner, user, mobile, identity = paired_mobile()
    path = "/api/devices/" + identity + "/data-access"
    current = owner.get(path).json()
    owner.put(path, json={"areas": ["notes"], "revision": current["revision"]}).raise_for_status()
    assert mobile.get(DELIVERY).status_code == 403
    assert missing(rust_server, mobile)
    answer = say(rust_server, mobile, "Europe/Berlin")
    assert answer.status_code == 200, answer.text
    assert stored(user) == (1, False, {"timezone": "Europe/Berlin"})


@pytest.mark.parametrize("path", ["task-templates?identity=task_day", "task-templates?identity=task_due",
                                  "rule-templates?identity=meeting_brief"])
def test_templates_follow_the_account_clock(rust_server, path):
    import json
    owner, _ = account()
    zone = "America/New_York"
    say(rust_server, owner, zone).raise_for_status()
    before = datetime.now(ZoneInfo(zone)).date()
    result = owner.get("/api/inbox/" + path)
    result.raise_for_status()
    trigger = json.loads(result.json()["plan"]["nodes"][0]["config"])["trigger"]
    assert trigger["timezone"] == zone
    if path.startswith("task-"):
        assert trigger["clock"]["time"] == "08:00"
        assert trigger["clock"]["date"] in {str(before), str(datetime.now(ZoneInfo(zone)).date())}


def test_code_catalog_and_profile_use_the_same_zone(rust_server):
    owner, _ = account()
    zone = "America/New_York"
    say(rust_server, owner, zone).raise_for_status()
    assert owner.get("/api/me").json().get("time_zone") == zone
    catalog = owner.get("/api/code-library/capabilities").json()
    template = catalog["triggers"]["clock"]
    assert template["timezone"] == zone
    assert all(item["trigger"] == template for item in catalog["start_config_examples"]["clock"])


def test_clock_preview_defaults_to_the_person_and_keeps_explicit_zones(rust_server):
    owner, _ = account()
    zone = "America/New_York"
    say(rust_server, owner, zone).raise_for_status()
    clock = dict(kind="daily", time="08:00", days=[], minutes=60, month_day=1, date="2027-01-01")
    for explicit in (None, "Asia/Tokyo"):
        body = {"clock": clock}
        if explicit:
            body["timezone"] = explicit
        result = owner.post("/api/code-library/clock-preview", json=body)
        result.raise_for_status()
        dates = result.json()["next_runs"]
        assert dates and all(datetime.fromisoformat(date).astimezone(ZoneInfo(explicit or zone)).strftime("%H:%M") == "08:00"
                             for date in dates)

def test_two_first_visits_share_the_first_zone_and_language_and_fence_an_open_form(rust_server):
    from concurrent.futures import ThreadPoolExecutor
    owner, user, mobile, _ = paired_mobile()
    owner.put("/api/notifications/preferences", json={"revision": 0, "proactive_push": True}).raise_for_status()
    stale = owner.get(DELIVERY).json()
    reports = [dict(timezone="America/New_York", language="en"), dict(timezone="Europe/Berlin", language="de")]
    devices = [owner, mobile]
    for device in devices:
        profile = rust_server.get("/api/me", headers=auth(device)).json()
        assert profile["time_zone_missing"] and profile["language_missing"]
    with ThreadPoolExecutor(2) as pool:
        responses = [pool.submit(rust_server.put, "/api/me/timezone", headers=auth(device), json=report)
                     for device, report in zip(devices, reports)]
    revision, proactive, first = stored(user)
    assert (revision, proactive) == (2, True)
    assert first == {"timezone": first["timezone"]}
    language = next(r["language"] for r in reports if r["timezone"] == first["timezone"])
    for response in responses:
        assert response.result().raise_for_status().json() == {"timezone": first["timezone"]}
    assert owner.put(DELIVERY, json=dict(stale, quiet_from=20)).status_code == 409
    fresh = owner.get(DELIVERY).json()
    assert "language" not in fresh and "language_missing" not in owner.get("/api/me").json()
    owner.put(DELIVERY, json=dict(fresh, quiet_from=20)).raise_for_status()
    # The previous release deserializes this document with deny_unknown_fields, even for chat.
    assert set(stored(user)[2]) == {"modes", "timezone", "quiet_from", "quiet_until", "digest_hour"}
    with connection(user["id"]) as db:
        assert db.execute("SELECT language FROM notification_preferences").fetchone()["language"] == language
