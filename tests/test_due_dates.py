"""A date tells of itself: once, on its reminder day, without a model and without a set-up Inbox."""
import json
from datetime import datetime, timedelta
from pathlib import Path
from uuid import uuid4
from zoneinfo import ZoneInfo

from database import connection
from native_worker import step
from test_auth import account
from test_inbox_tasks import create, draft, inbox_target as inbox_target


def person(zone, quiet=(0, 0)):
    client, user = account()
    with connection() as db:
        db.execute("INSERT INTO notification_preferences(user_id,delivery) VALUES(%s,%s)", (
            user["id"], '{"timezone":"%s","quiet_from":%d,"quiet_until":%d}' % (zone, *quiet)))
    return client, user, datetime.now(ZoneInfo(zone)).date()


def entry(client, due, lead=30, **changes):
    row = {"id": str(uuid4()), "title": "Mietvertrag kündigen", "due": str(due), "remind_days": lead, **changes}
    saved = client.put("/api/household/" + row["id"], json=row)
    assert saved.status_code == 200, saved.text
    return saved.json()


def told(user):
    step("dates")
    with connection() as db:
        return db.execute("SELECT title,body,kind,origin,visible_after FROM notifications WHERE user_id=%s "
                          "ORDER BY id", (user["id"],)).fetchall()


def german(day):
    return day.strftime("%d.%m.%Y")


def test_an_entry_rings_once_on_its_reminder_day_and_nothing_past(inbox_target):
    client, user, today = person("Europe/Berlin")
    due = today + timedelta(days=30)
    saved = entry(client, due)
    for other in (due - timedelta(days=1), due + timedelta(days=1), today - timedelta(days=400)):
        entry(client, other)                        # its reminder day is past, or still to come
    entry(client, due, archived=True)
    notice, = told(user)
    assert (notice["title"], notice["body"], notice["kind"]) == (
        "Fällig am " + german(due), "Mietvertrag kündigen", "reminder")
    assert notice["origin"] == {"kind": "household", "id": saved["id"]}
    assert len(told(user)) == 1
    with connection() as db:                        # thirty days later: its date is here, told on its reminder day
        db.execute("UPDATE household SET due=%s WHERE id=%s", (today, saved["id"]))
        db.execute("UPDATE notifications SET source_key=replace(source_key,%s,%s) WHERE user_id=%s",
                   (german(due), german(today), user["id"]))
    assert len(told(user)) == 1
    later = client.put("/api/household/" + saved["id"], json={**saved, "due": str(today + timedelta(days=2)), "remind_days": 2})
    assert later.status_code == 200, later.text
    assert [n["title"] for n in told(user)][1:] == ["Fällig am " + german(today + timedelta(days=2))]


def test_an_entry_whose_reminder_day_is_past_rings_on_the_date_itself(inbox_target):
    client, user, today = person("Europe/Berlin")
    entry(client, today, 30)                        # saved today: the day thirty days ago is gone
    old = entry(client, today, 30, title="Altbestand")
    with connection() as db:                        # saved before the update: its reminder day came and went
        db.execute("UPDATE household SET updated=now()-interval '60 days' WHERE id=%s", (old["id"],))
    notices = told(user)
    assert sorted(n["body"] for n in notices) == ["Altbestand", "Mietvertrag kündigen"]
    assert {n["title"] for n in notices} == {"Fällig am " + german(today)}
    assert len(told(user)) == 2


def test_the_day_is_the_persons_own_and_waits_for_the_quiet_time(inbox_target):
    east, far, today = person("Pacific/Kiritimati")
    west, near, _ = person("Pacific/Pago_Pago")     # always a day behind the other
    entry(east, today, 0)
    entry(west, today, 0)
    assert len(told(far)) == 1 and told(near) == []
    hour = datetime.now(ZoneInfo("Europe/Berlin")).hour
    client, user, today = person("Europe/Berlin", (hour, (hour + 2) % 24))
    entry(client, today, 0)
    done = create(client, {**draft(), "due": str(today)})
    # Nothing is made while it is quiet: what she ticks off or moves until the quiet time ends never rings.
    assert told(user) == []
    assert client.patch("/api/inbox/tasks/" + done["id"], json={"revision": 1, "done": True, "trashed": False}).status_code == 200
    with connection() as db:
        db.execute("UPDATE notification_preferences SET delivery=%s WHERE user_id=%s",
                   ('{"timezone":"Europe/Berlin","quiet_from":0,"quiet_until":0}', user["id"]))
    notice, = told(user)
    assert notice["body"] == "Mietvertrag kündigen"


def test_a_personal_task_rings_on_its_day_unless_done_or_thrown_away(inbox_target):
    client, user, today = person("Europe/Berlin")
    task = create(client, {**draft(), "due": str(today), "title": "Steuer abgeben"})
    for change in ({"done": True, "trashed": False}, {"done": False, "trashed": True}):
        other = create(client, {**draft(), "due": str(today)})
        assert client.patch("/api/inbox/tasks/" + other["id"], json={"revision": 1, **change}).status_code == 200
    create(client, {**draft(), "due": str(today + timedelta(days=1))})
    create(client, {**draft(), "due": str(today - timedelta(days=1))})
    notice, = told(user)
    assert (notice["title"], notice["body"]) == ("Fällig am " + german(today), "Steuer abgeben")
    assert notice["origin"] == {"kind": "inbox_task", "id": task["id"]}
    with connection() as db:
        db.execute("UPDATE users SET active=false WHERE id=%s", (user["id"],))
        db.execute("DELETE FROM notifications WHERE user_id=%s", (user["id"],))
    assert told(user) == []


def test_on_the_day_of_a_restore_no_date_rings_again(inbox_target):
    """A backup brings back neither the notice already given nor what was ticked off since."""
    client, user, today = person("Europe/Berlin")
    entry(client, today, 0)

    def restored(days_ago):
        with connection() as db:
            db.execute("INSERT INTO service_health(name,seen) VALUES ('server-restored',now()-make_interval(days=>%s)) "
                       "ON CONFLICT(name) DO UPDATE SET seen=excluded.seen", (days_ago,))

    try:
        restored(0)
        assert told(user) == []
        restored(2)
        notice, = told(user)
        assert notice["body"] == "Mietvertrag kündigen"
    finally:
        with connection() as db:
            db.execute("DELETE FROM service_health WHERE name='server-restored'")


def test_no_text_for_the_model_says_that_a_date_stays_silent():
    root = Path(__file__).resolve().parents[1]
    contract = json.loads((root / "server/tool_contract.json").read_text())
    assert "automatic reminders" not in contract.get("tools", contract)["lumen_household_list"]["description"]
    assert "remind of themselves" in " ".join((root / "server/skills/lumen-acts/SKILL.md").read_text().split())


def test_the_readme_does_not_tie_a_passed_reminder_day_to_the_saving():
    """It holds as well for an entry that was there before the update, and after the server stood."""
    readme = (Path(__file__).resolve().parents[1] / "README.md").read_text()
    assert "ist dieser Tag schon vorbei, meldet sie sich am Datum selbst" in readme
