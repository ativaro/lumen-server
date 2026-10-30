"""Calendar reminder timing and fresh source checks shared by Inbox and APNs."""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from psycopg.types.json import Jsonb

from .calendar_shared import occurrences, guard


def timing(event):
    minutes = event.get("reminder_minutes", 0)
    if not minutes:
        return None
    start = (
        datetime.fromisoformat(event["start"])
        if len(event["start"]) > 10
        else datetime.combine(
            date.fromisoformat(event["start"]), time(), ZoneInfo(event.get("timezone", "UTC"))
        )
    )
    start = start.astimezone(timezone.utc)
    return start - timedelta(minutes=minutes), start


def reference(origin):
    from .notifications import Origin

    try:
        value = Origin.model_validate(origin)
        return value if value.kind == "calendar_event" else None
    except (ValueError, TypeError, OverflowError, HTTPException):
        return None


def current(row, origin, user, now, *, push=False):
    ref = reference(origin)
    if (
        not row
        or not ref
        or str(row["calendar_id"]) != str(ref.id)
        or row["payload"].get("_trashed")
        or row["payload"].get("_closed")
    ):
        return False
    try:
        change = row["payload"].get("_exceptions", {}).get(ref.occurrence, {})
        if change.get("cancelled"):
            return False
        expected = change.get("event", row["payload"])
        minutes = expected.get("reminder_minutes", 0)
        if not minutes:
            return False
        if row["revision"] == ref.event_revision:
            return not push or ref.due <= now < ref.starts_at
        anchor = (
            (ref.due + timedelta(minutes=minutes))
            .astimezone(ZoneInfo(expected.get("timezone", "UTC")))
            .date()
        )
        for event in occurrences(
            row, user, anchor - timedelta(days=1), anchor + timedelta(days=2), expected.get("timezone", "UTC")
        ):
            if event["occurrence_key"] != ref.occurrence:
                continue
            alarm = timing(event)
            if alarm and alarm[0] == ref.due:
                return not push or alarm[0] <= now < alarm[1]
        return False
    except (ValueError, TypeError, KeyError, OverflowError, HTTPException):
        return False


def active(db, rows, user, now):
    """One RLS-scoped batch; historical cards remain stored without an active source."""
    calendars = [row for row in rows if row.get("origin", {}).get("kind") == "calendar_event"]
    if not calendars:
        return rows
    prefs = db.execute("SELECT payload FROM inbox_preferences WHERE owner_id=%s", (user["id"],)).fetchone()
    refs = {row["id"]: reference(row["origin"]) for row in calendars}
    ids = list({value.item_id for value in refs.values() if value})
    events = (
        {
            row["id"]: row
            for row in db.execute(
                "SELECT * FROM inbox_calendar_events WHERE id=ANY(%s::uuid[])", (ids,)
            ).fetchall()
        }
        if ids and prefs and prefs["payload"].get("notify_calendar")
        else {}
    )
    return [
        row
        for row in rows
        if row.get("origin", {}).get("kind") != "calendar_event"
        or (refs[row["id"]] and current(events.get(refs[row["id"]].item_id), refs[row["id"]], user, now))
    ]


def decorate(db, rows, user, now):
    valid = {row["id"] for row in active(db, rows, user, now)}
    return [
        dict(
            row,
            source_current=row["id"] in valid,
            resolved=row.get("resolved", False) or row["id"] not in valid,
        )
        if row.get("origin", {}).get("kind") == "calendar_event"
        else row
        for row in rows
    ]


def unread(db, user, now):
    total = 0
    cursor = 0
    while True:
        rows = db.execute(
            """SELECT id,origin FROM notifications WHERE user_id=%s AND id>%s AND origin->>'kind'='calendar_event'
            AND visible_after<=%s AND NOT read AND NOT archived AND NOT resolved AND (snoozed_until IS NULL OR snoozed_until<=%s)
            ORDER BY id LIMIT 500""",
            (user["id"], cursor, now, now),
        ).fetchall()
        total += len(active(db, rows, user, now))
        if len(rows) < 500:
            return total
        cursor = rows[-1]["id"]


def queue(db, user, pref, now):
    from .inbox_notices import visible_after
    from .notifications import publish
    from .notification_delivery import schedule, settings
    from .content import personal_owner, event as changed

    delivery = settings(db, user)
    cursor = None
    while True:
        rows = db.execute(
            """SELECT * FROM inbox_calendar_events WHERE NOT coalesce((payload->>'_trashed')::boolean,false)
            AND NOT coalesce((payload->>'_closed')::boolean,false)
            AND ((payload->>'reminder_minutes')::int>0 OR EXISTS(
                SELECT 1 FROM jsonb_each(coalesce(payload->'_exceptions','{}'::jsonb)) e WHERE (e.value->'event'->>'reminder_minutes')::int>0))
            AND (%s::uuid IS NULL OR id>%s) ORDER BY id LIMIT 200""",
            (cursor, cursor),
        ).fetchall()
        if not rows:
            return
        for row in rows:
            try:
                guard(db, row["calendar_id"], user)
            except HTTPException as error:
                if error.status_code in (403, 404):
                    continue
                raise
            maximum = max(
                [
                    row["payload"].get("reminder_minutes", 0),
                    *[
                        change.get("event", {}).get("reminder_minutes", 0)
                        for change in row["payload"].get("_exceptions", {}).values()
                    ],
                ]
            )
            first = (now - timedelta(days=1)).date()
            last = (now + timedelta(days=2, minutes=maximum)).date()
            for appointment in occurrences(row, user, first, last):
                alarm = timing(appointment)
                if not alarm or alarm[1] <= now or alarm[0] > now + timedelta(days=1):
                    continue
                due = alarm[0]
                key = (
                    "inbox:event:"
                    + str(row["id"])
                    + ":"
                    + appointment["occurrence_key"]
                    + ":"
                    + due.isoformat()
                )
                origin = dict(
                    kind="calendar_event",
                    id=str(row["calendar_id"]),
                    item_id=str(row["id"]),
                    occurrence=appointment["occurrence_key"],
                    due=due.isoformat(),
                    event_revision=row["revision"],
                    starts_at=alarm[1].isoformat(),
                )
                ready = visible_after(pref, max(now, due))
                existing = db.execute(
                    "SELECT * FROM notifications WHERE user_id=%s AND source_key=%s FOR UPDATE",
                    (user["id"], key),
                ).fetchone()
                if existing:
                    from .notifications import Origin

                    origin = Origin.model_validate(origin).model_dump(mode="json", exclude_none=True)
                    visible = ready if existing["visible_after"] > now else existing["visible_after"]
                    updated = db.execute(
                        """UPDATE notifications SET body=%s,origin=%s,visible_after=%s,updated=clock_timestamp()
                        WHERE id=%s AND ROW(body,origin,visible_after) IS DISTINCT FROM ROW(%s,%s,%s) RETURNING id""",
                        (
                            appointment["title"],
                            Jsonb(origin),
                            visible,
                            existing["id"],
                            appointment["title"],
                            Jsonb(origin),
                            visible,
                        ),
                    ).fetchone()
                    if updated:
                        if existing["push_pending"]:
                            schedule(db, user["id"], existing["id"], "reminder", visible, delivery)
                        changed(db, personal_owner(user), "notification.created", {"id": existing["id"]})
                else:
                    publish(
                        db,
                        user["id"],
                        personal_owner(user),
                        "Deine Terminerinnerung",
                        appointment["title"],
                        kind="reminder",
                        key=key,
                        origin=origin,
                        visible_after=ready,
                        delivery=delivery,
                    )
        cursor = rows[-1]["id"]
