"""Bounded encrypted read cache; original provider data is never rewritten here."""

from datetime import datetime, time, timedelta, timezone
from hashlib import sha256
from zoneinfo import ZoneInfo
import json

from dateutil.tz import datetime_exists
from fastapi import HTTPException
from procrastinate.exceptions import AlreadyEnqueued

from .db import connection
from . import calendar as remote
from .inbox_oauth import encrypt, decrypt


def get_rows(db, selected, start, end, zone, user, *, fresh=False, background=False):
    if not 0 < (end - start).days <= 90:
        raise HTTPException(422, "Externe Kalender in Zeiträumen bis90 Tage lesen.")
    key = (selected["id"], start, end, zone)
    binding = dict(
        collection=str(selected["id"]),
        user=str(user["id"]),
        account=str(selected["account_id"]),
        revision=selected["account_revision"],
        start=start.isoformat(),
        end=end.isoformat(),
        timezone=zone,
    )
    now = datetime.now(timezone.utc)
    previous = db.execute(
        "SELECT * FROM calendar_external_ranges WHERE collection_id=%s AND start_date=%s AND end_date=%s AND timezone=%s",
        key,
    ).fetchone()
    if (
        previous
        and not fresh
        and not previous["last_error"]
        and previous["account_revision"] == selected["account_revision"]
        and previous["refreshed_at"] > now - timedelta(minutes=5)
    ):
        value = decrypt(previous["config_cipher"])
        if value.get("binding") != binding or not isinstance(value.get("rows"), list):
            raise HTTPException(409, "Kalendercache stimmt nicht zur aktuellen Quelle. Erneut abgleichen.")
        db.execute(
            "UPDATE calendar_external_ranges SET requested_at=now() WHERE collection_id=%s AND start_date=%s AND end_date=%s AND timezone=%s AND requested_at<now()-interval '1 minute'",
            key,
        )
        return value["rows"], previous["refreshed_at"], True
    tz = ZoneInfo(zone)
    lower = datetime.combine(start, time(), tz).astimezone(timezone.utc)
    upper = datetime.combine(end, time(), tz).astimezone(timezone.utc)
    fetched = remote.read(selected["account_id"], user, "events", selected["path"], lower, upper)
    rows = []
    for item in fetched:
        row = dict(item)
        if len(row["start"]) == 10:
            include = row["start"] < end.isoformat() and row["end"] > start.isoformat()
        else:
            moments = []
            for name in ("start", "end"):
                value = datetime.fromisoformat(row[name])
                if value.tzinfo is None:
                    value = value.replace(tzinfo=tz)
                    if not datetime_exists(value):
                        raise HTTPException(
                            422, "Eine Ortszeit im Anbieter-Kalender existiert nicht. Im Original prüfen."
                        )
                row[name] = value.isoformat()
                moments.append(value.astimezone(timezone.utc))
            include = moments[0] < upper and moments[1] > lower
        if include:
            rows.append(row)
    raw = json.dumps(dict(binding=binding, rows=rows), sort_keys=True, separators=(",", ":"))
    if len(raw.encode()) > 8 * 1024**2:
        raise HTTPException(413, "Kalenderzeitraum zu groß. Zeitraum verkleinern.")
    digest = sha256(raw.encode()).hexdigest()
    cipher = (
        previous["config_cipher"]
        if previous and previous["sha256"] == digest
        else encrypt(dict(binding=binding, rows=rows))
    )
    if len(cipher) > 12 * 1024**2:
        raise HTTPException(413, "Kalenderzeitraum zu groß. Zeitraum verkleinern.")
    from .calendar_external import collection

    collection(db, selected["id"], user)
    db.execute(
        """INSERT INTO calendar_external_ranges(collection_id,start_date,end_date,timezone,user_id,account_revision,config_cipher,sha256,bytes)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(collection_id,start_date,end_date,timezone) DO UPDATE SET
        account_revision=excluded.account_revision,config_cipher=CASE WHEN calendar_external_ranges.sha256=excluded.sha256 THEN calendar_external_ranges.config_cipher ELSE excluded.config_cipher END,
        sha256=excluded.sha256,bytes=excluded.bytes,refreshed_at=now(),requested_at=CASE WHEN %s THEN calendar_external_ranges.requested_at ELSE now() END,refresh_after=now()+interval '1 minute',last_error='' """,
        (*key, user["id"], selected["account_revision"], cipher, digest, len(cipher), background),
    )
    if not previous or previous["sha256"] != digest or previous["last_error"]:
        db.execute(
            "UPDATE calendar_external_collections SET content_revision=content_revision+1 WHERE id=%s",
            (selected["id"],),
        )
    # Only this user's technical copies; never provider events or user-created records.
    db.execute(
        """DELETE FROM calendar_external_ranges WHERE (collection_id,start_date,end_date,timezone) IN
        (SELECT collection_id,start_date,end_date,timezone FROM
            (SELECT *,row_number() OVER(ORDER BY requested_at DESC,collection_id,start_date) n,
                sum(bytes) OVER(ORDER BY requested_at DESC,collection_id,start_date) total FROM calendar_external_ranges WHERE user_id=%s) r
         WHERE n>12 OR total>33554432)""",
        (user["id"],),
    )
    return rows, now, False


def process():
    from .calendar_external import sync, collection

    with connection() as db:
        if not db.execute("SELECT pg_try_advisory_xact_lock(86341180) ok").fetchone()["ok"]:
            return
        account = db.execute("""SELECT a.id,a.user_id FROM calendar_accounts a JOIN users u ON u.id=a.user_id
            WHERE NOT a.revoked AND u.active AND (a.checked_at IS NULL OR a.checked_at<now()-interval '5 minutes') ORDER BY a.checked_at NULLS FIRST,a.id LIMIT 1""").fetchone()
        if account:
            try:
                sync(account["id"], {"id": account["user_id"]})
            except Exception:
                with connection(account["user_id"]) as own:
                    own.execute(
                        "UPDATE calendar_accounts SET checked_at=now(),connection_error='Kalenderabgleich fehlgeschlagen. Kontoverbindung prüfen.' WHERE id=%s",
                        (account["id"],),
                    )
            return
        row = db.execute("""SELECT r.* FROM calendar_external_ranges r JOIN calendar_external_collections c ON c.id=r.collection_id
            JOIN calendar_accounts a ON a.id=c.account_id JOIN users u ON u.id=r.user_id WHERE u.active AND c.active AND NOT a.revoked
            AND r.refresh_after<=now() AND r.requested_at>now()-interval '7 days' ORDER BY r.refresh_after,r.collection_id LIMIT 1""").fetchone()
        if row:
            user = {"id": row["user_id"]}
            try:
                with connection(user["id"]) as own:
                    selected = collection(own, row["collection_id"], user)
                    get_rows(
                        own,
                        selected,
                        row["start_date"],
                        row["end_date"],
                        row["timezone"],
                        user,
                        fresh=True,
                        background=True,
                    )
            except Exception:
                with connection(user["id"]) as own:
                    own.execute(
                        "UPDATE calendar_external_ranges SET last_error='Kalenderabgleich fehlgeschlagen. Erneut abgleichen.',refresh_after=now()+interval '5 minutes' WHERE collection_id=%s AND start_date=%s AND end_date=%s AND timezone=%s",
                        (row["collection_id"], row["start_date"], row["end_date"], row["timezone"]),
                    )
                    own.execute(
                        "UPDATE calendar_external_collections SET content_revision=content_revision+1 WHERE id=%s",
                        (row["collection_id"],),
                    )


def enqueue(db, app):
    due = db.execute("""SELECT EXISTS(SELECT 1 FROM calendar_accounts a JOIN users u ON u.id=a.user_id WHERE NOT a.revoked AND u.active AND (a.checked_at IS NULL OR a.checked_at<now()-interval '5 minutes'))
        OR EXISTS(SELECT 1 FROM calendar_external_ranges r JOIN calendar_external_collections c ON c.id=r.collection_id JOIN calendar_accounts a ON a.id=c.account_id JOIN users u ON u.id=r.user_id
        WHERE c.active AND NOT a.revoked AND u.active AND r.refresh_after<=now() AND r.requested_at>now()-interval '7 days') due""").fetchone()[
        "due"
    ]
    if (
        not due
        or db.execute(
            "SELECT 1 FROM procrastinate_jobs WHERE task_name='lumen.calendar.sync' AND status IN ('todo','doing')"
        ).fetchone()
    ):
        return
    try:
        with db.transaction():
            app.configure_task(
                "lumen.calendar.sync",
                connection=db,
                queue="calendar-sync",
                queueing_lock="lumen-calendar-sync",
            ).defer()
    except AlreadyEnqueued:
        pass
