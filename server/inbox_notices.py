"""Opt-in mail monitoring and reminders use the existing notification delivery."""

from datetime import datetime, timedelta, timezone
from uuid import uuid5, UUID
from zoneinfo import ZoneInfo
import re

from .content import personal_owner
from .db import connection
from .inbox import owned, credentials, target, read_mail, task_lock
from .inbox_messages import remember_result
from .inbox_organization import Preferences
from .notifications import publish
from . import mail_transport


def visible_after(pref, now):
    if not pref.quiet_enabled:
        return now
    local = now.astimezone(ZoneInfo(pref.timezone))
    start, end = (int(v[:2]) * 60 + int(v[3:]) for v in (pref.quiet_start, pref.quiet_end))
    minute = local.hour * 60 + local.minute
    quiet = (
        start <= minute < end if start < end else (minute >= start or minute < end) if start > end else False
    )
    if not quiet:
        return now
    ready = local.replace(hour=end // 60, minute=end % 60, second=0, microsecond=0)
    if ready <= local:
        ready += timedelta(days=1)
    return ready.astimezone(timezone.utc)


def notify(db, user, pref, now, title, body, key, origin, kind="reminder"):
    return publish(
        db,
        user["id"],
        personal_owner(user),
        title,
        body,
        kind=kind,
        key=key,
        origin=origin,
        visible_after=visible_after(pref, now),
    )


def monitor(account_id, user, pref, now):
    if not pref.poll_minutes or not (pref.notify_mail or pref.auto_analyze or pref.notify_followup):
        return
    with connection(user["id"]) as db:
        task_lock(db, user)
        account = owned(db, account_id, user)
        prior = db.execute(
            "SELECT * FROM inbox_account_processing WHERE account_id=%s", (account_id,)
        ).fetchone()
        if (
            prior
            and prior["monitored_at"]
            and prior["monitored_at"] > now - timedelta(minutes=pref.poll_minutes)
        ):
            return
    if not prior or prior["latest_uid"] is None:
        page = read_mail(account_id, user)
        latest = max((m["uid"] for m in page["messages"]), default=0)
        with connection(user["id"]) as db:
            task_lock(db, user)
            db.execute(
                """INSERT INTO inbox_account_processing(account_id,owner_id,validity,latest_uid,monitored_at)
                 VALUES(%s,%s,%s,%s,%s) ON CONFLICT(account_id) DO UPDATE SET validity=excluded.validity,
                 latest_uid=excluded.latest_uid,monitored_at=excluded.monitored_at""",
                (account_id, user["id"], int(page["validity"]), latest, now),
            )
        return
    try:
        page = mail_transport.arrivals(
            target(account["imap_target"], "imap"),
            credentials(account),
            prior["latest_uid"],
            prior["validity"],
        )
    except Exception as error:
        from fastapi import HTTPException

        if isinstance(error, HTTPException) and error.status_code == 409:
            with connection(user["id"]) as db:
                db.execute(
                    "UPDATE inbox_account_processing SET latest_uid=NULL,last_error='Postfach erneuert. Abgleich beginnt ab neuer Post.',monitored_at=%s WHERE account_id=%s",
                    (now, account_id),
                )
            return
        raise
    with connection(user["id"]) as db:
        task_lock(db, user)
        owned(db, account_id, user)
        remember_result(db, account, user, page)
    for item in page["messages"]:
        with connection(user["id"]) as db:
            task_lock(db, user)
            stored = db.execute("SELECT revision,payload FROM inbox_preferences FOR SHARE").fetchone()
            current = Preferences(**stored["payload"], revision=stored["revision"])
            if current.notify_mail:
                notify(
                    db,
                    user,
                    current,
                    now,
                    "Neue Nachricht",
                    item.get("subject", "")[:2000],
                    "inbox:mail:" + str(item["reference_id"]),
                    {"kind": "inbox_message", "id": str(item["reference_id"])},
                    "message",
                )
            ids = re.findall(
                r"<[^\s<>]{1,900}>", item.get("in_reply_to", "") + " " + item.get("references", "")
            )
            if ids:
                replied = db.execute(
                    """UPDATE inbox_message_states SET wait_for_reply=false,followup_at=NULL,
                    revision=revision+1,updated=now() WHERE account_id=%s AND wait_for_reply
                    AND metadata->>'message_id'=ANY(%s::text[]) RETURNING id""",
                    (account_id, ids),
                ).fetchall()
                for row in replied:
                    if current.notify_followup:
                        notify(
                            db,
                            user,
                            current,
                            now,
                            "Eine Antwort ist eingetroffen",
                            "Öffne den Gesprächsverlauf in Inbox.",
                            "inbox:reply:" + str(row["id"]) + ":" + str(item["reference_id"]),
                            {"kind": "inbox_message", "id": str(row["id"])},
                            "message",
                        )
        if current.auto_analyze:
            from .inbox_analysis import create, Analysis

            create(
                UUID(str(item["reference_id"])),
                Analysis(operation_id=uuid5(UUID(str(item["reference_id"])), "auto-steps"), purpose="steps"),
                user,
                automatic=True,
            )
        with connection(user["id"]) as db:
            task_lock(db, user)
            db.execute(
                "UPDATE inbox_account_processing SET latest_uid=%s,validity=%s,monitored_at=%s WHERE account_id=%s",
                (item["uid"], int(page["validity"]), now, account_id),
            )
    with connection(user["id"]) as db:
        db.execute(
            "UPDATE inbox_account_processing SET monitored_at=%s,last_error='' WHERE account_id=%s",
            (now, account_id),
        )


def reminders(user, pref, now):
    from .calendar_shared import guard, occurrences
    from fastapi import HTTPException

    with connection(user["id"]) as db:
        task_lock(db, user)
        current = db.execute("SELECT revision,payload FROM inbox_preferences FOR SHARE").fetchone()
        if not current:
            return
        pref = Preferences(**current["payload"], revision=current["revision"])
        if pref.notify_followup:
            rows = db.execute(
                """SELECT m.id,m.metadata,rem.title,
                'inbox:'||rem.field||':'||m.id::text||':'||to_char(rem.due AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US') AS notice_key
                FROM inbox_message_states m JOIN mail_accounts a ON a.id=m.account_id
                CROSS JOIN LATERAL (VALUES
                  ('snoozed_until',m.snoozed_until,'Zurückgestellte Nachricht'),
                  ('followup_at',m.followup_at,'Zeit zum Nachfassen')) rem(field,due,title)
                WHERE NOT a.revoked AND rem.due<=%s AND NOT EXISTS(
                  SELECT 1 FROM notifications n WHERE n.user_id=lumen_uid() AND n.source_key=
                    'inbox:'||rem.field||':'||m.id::text||':'||to_char(rem.due AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS.US'))
                ORDER BY rem.due LIMIT 200""",
                (now,),
            ).fetchall()
            for row in rows:
                notify(
                    db,
                    user,
                    pref,
                    now,
                    row["title"],
                    row["metadata"].get("subject", "")[:2000],
                    row["notice_key"],
                    {"kind": "inbox_message", "id": str(row["id"])},
                )
        if pref.notify_calendar:
            cursor = None
            while True:
                rows = db.execute(
                    """SELECT * FROM inbox_calendar_events WHERE (payload->>'reminder_minutes')::int>0
                     AND (ends_at>%s OR payload->>'repeat' IN ('weekly','monthly'))
                     AND (%s::uuid IS NULL OR id>%s) ORDER BY id LIMIT 200""",
                    (now, cursor, cursor),
                ).fetchall()
                if not rows:
                    break
                for row in rows:
                    try:
                        guard(db, row["calendar_id"], user)
                    except HTTPException as error:
                        if error.status_code in (403, 404):
                            continue
                        raise
                    first = (now - timedelta(days=1)).date()
                    last = (now + timedelta(days=2)).date()
                    for event in occurrences(row, user, first, last):
                        start = (
                            datetime.fromisoformat(event["start"])
                            if len(event["start"]) > 10
                            else datetime.combine(
                                datetime.fromisoformat(event["start"]).date(),
                                datetime.min.time(),
                                ZoneInfo(event.get("timezone", "UTC")),
                            )
                        )
                        if start <= now or start - timedelta(minutes=event["reminder_minutes"]) > now:
                            continue
                        notify(
                            db,
                            user,
                            pref,
                            now,
                            "Deine Terminerinnerung",
                            event["title"],
                            "inbox:event:"
                            + str(row["id"])
                            + ":"
                            + str(row["revision"])
                            + ":"
                            + event["start"],
                            {
                                "kind": "calendar_event",
                                "id": str(row["calendar_id"]),
                                "item_id": str(row["id"]),
                            },
                        )
                cursor = rows[-1]["id"]


def process(now=None):
    now = now or datetime.now(timezone.utc)
    with connection() as db:
        users = db.execute(
            """SELECT p.owner_id,p.payload,p.revision FROM inbox_preferences p JOIN users u ON u.id=p.owner_id
          WHERE u.active AND (p.processed_at IS NULL OR p.processed_at<%s)
          AND (coalesce((p.payload->>'notify_mail')::boolean,false) OR coalesce((p.payload->>'notify_calendar')::boolean,false)
            OR coalesce((p.payload->>'notify_followup')::boolean,false) OR coalesce((p.payload->>'auto_analyze')::boolean,false))
          ORDER BY p.processed_at NULLS FIRST,p.owner_id LIMIT 20""",
            (now - timedelta(minutes=1),),
        ).fetchall()
    for item in users:
        user = {"id": item["owner_id"]}
        pref = Preferences(**item["payload"], revision=item["revision"])
        try:
            with connection(user["id"]) as db:
                task_lock(db, user)
                accounts = db.execute("SELECT id FROM mail_accounts WHERE NOT revoked ORDER BY id").fetchall()
            for account in accounts:
                try:
                    monitor(account["id"], user, pref, now)
                except Exception:
                    with connection(user["id"]) as db:
                        db.execute(
                            """INSERT INTO inbox_account_processing(account_id,owner_id,last_error)
                              VALUES(%s,%s,'Inbox-Abgleich nicht abgeschlossen. Konto und Lumen-Konfiguration prüfen.')
                              ON CONFLICT(account_id) DO UPDATE SET last_error=excluded.last_error""",
                            (account["id"], user["id"]),
                        )
            reminders(user, pref, now)
            if pref.auto_analyze:
                from .inbox_analysis import guard

                with connection(user["id"]) as db:
                    task_lock(db, user)
                    results = db.execute("""SELECT a.*,t.result FROM inbox_mail_analyses a JOIN tasks t ON t.id=a.task_id
                        WHERE a.automatic AND NOT a.notified AND t.state='completed' ORDER BY a.created LIMIT 50 FOR UPDATE OF a""").fetchall()
                    for row in results:
                        guard(db, row["task_id"], user=user, executing=True)
                        notify(
                            db,
                            user,
                            pref,
                            now,
                            "Lumen hat nächste Schritte vorbereitet",
                            (row["result"] or "")[:2000],
                            "inbox:analysis:" + str(row["id"]),
                            {"kind": "inbox_message", "id": str(row["message_id"])},
                            "suggestion",
                        )
                        db.execute("UPDATE inbox_mail_analyses SET notified=true WHERE id=%s", (row["id"],))
        finally:
            with connection(user["id"]) as db:
                db.execute(
                    "UPDATE inbox_preferences SET processed_at=%s WHERE owner_id=%s", (now, user["id"])
                )
