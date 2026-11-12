"""Private external calendar catalogue; one overview and occurrence contract."""

from datetime import date, datetime, timedelta
from typing import Annotated
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Depends, HTTPException, Query

from .auth import current_user
from .db import connection
from .calendar_shared import calendars as local_calendars, read_events
from . import calendar as remote



def collection(db, identity, user):
    row = db.execute(
        """SELECT c.*,a.provider,a.connection_error FROM calendar_external_collections c JOIN calendar_accounts a ON a.id=c.account_id
        WHERE c.id=%s AND c.user_id=%s AND c.active AND NOT a.revoked AND c.account_revision=a.revision""",
        (identity, user["id"]),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Externer Kalender nicht verfügbar. Konto und Abgleich prüfen.")
    remote.owned(db, row["account_id"], user)
    if row["connection_error"]:
        raise HTTPException(502,"Kalenderabgleich fehlgeschlagen. Die Kontoverbindung erneut abgleichen.")
    return row


def overview(include_archived: bool = False, user=Depends(current_user)):
    own = [dict(row, source="native") for row in local_calendars(include_archived, user)]
    with connection(user["id"]) as db:
        from .inbox import scoped

        scoped(user, db)
        stamps = {
            row["calendar_id"]: row
            for row in db.execute(
                "SELECT calendar_id,count(*) n,coalesce(sum(revision),0) total,max(updated) latest FROM inbox_calendar_events GROUP BY calendar_id"
            ).fetchall()
        }
        rows = db.execute("""SELECT c.*,a.provider,a.title account_title,a.connection_error FROM calendar_external_collections c JOIN calendar_accounts a ON a.id=c.account_id
            WHERE c.active AND NOT a.revoked AND c.account_revision=a.revision ORDER BY a.created,c.title,c.id""").fetchall()
    own = [dict(row, stamp=str((row["revision"], row["role"], stamps.get(row["id"])))) for row in own]
    return own + [
        dict(
            id=row["id"],
            title=row["title"],
            role="editor" if row["writable"] else "reader",
            revision=row["account_revision"],
            archived=False,
            source=row["provider"] or "caldav",
            owner_name=row["account_title"],
            account_id=row["account_id"],
            rights_known=row["rights_known"],
            stamp=str(
                (
                    row["account_revision"],
                    row["content_revision"],
                    row["writable"],
                    row["rights_known"],
                    row["connection_error"],
                )
            ),
        )
        for row in rows
    ]




def read_view(db, identity, start, end, after, user, window_timezone="UTC", *, fresh=False):
    if not 0 < (end - start).days <= 366:
        raise HTTPException(422, "Einen Zeitraum bis zu einem Jahr wählen.")
    try:
        ZoneInfo(window_timezone)
    except (ValueError, ZoneInfoNotFoundError):
        raise HTTPException(422, "Ungültige Anzeigezeitzone.") from None
    found = db.execute("SELECT id FROM calendar_external_collections WHERE id=%s", (identity,)).fetchone()
    if not found:
        return read_events(db, identity, start, end, after, user, window_timezone)
    selected = collection(db, identity, user)
    if after is not None:
        raise HTTPException(400, "Externe Termine werden als vollständiger begrenzter Zeitraum gelesen.")
    from .calendar_cache import get_rows

    rows, as_of, cached = get_rows(db, selected, start, end, window_timezone, user, fresh=fresh)
    collection(db, identity, user)
    items = []
    refs = []
    for row in rows:
        path = str(row["path"])
        key = str(row.get("occurrence_key", ""))
        item_id = uuid5(identity, path + "|" + key)
        refs.append((item_id, identity, user["id"], path, key, date.fromisoformat(row["start"][:10])))
        items.append(
            dict(
                {key: value for key, value in row.items() if key != "attendees"},
                id=item_id,
                calendar_id=identity,
                revision=1,
                repeat="none",
                timezone=window_timezone,
                reminder_minutes=0,
                attendees=row.get("attendees", []),
                can_invite=False,
                external=dict(
                    account_id=selected["account_id"],
                    collection=selected["path"],
                    path=path,
                    etag=row.get("etag", ""),
                    readonly=bool(
                        not selected["writable"]
                        or row.get("recurring")
                        or row.get("invited")
                        or row.get("truncated")
                    ),
                ),
            )
        )
    if refs:
        with db.cursor() as cursor:
            cursor.executemany(
                """INSERT INTO calendar_external_refs(id,collection_id,user_id,source_path,occurrence,day) VALUES(%s,%s,%s,%s,%s,%s)
                ON CONFLICT(id) DO UPDATE SET day=excluded.day WHERE calendar_external_refs.day IS DISTINCT FROM excluded.day""",
                refs,
            )
    return dict(items=items, next=None, as_of=as_of, cached=cached)




def detail(
    identity: UUID,
    event_id: UUID,
    user=Depends(current_user),
    occurrence: Annotated[str | None, Query(max_length=100)] = None,
):
    with connection(user["id"]) as db:
        selected = db.execute(
            "SELECT * FROM calendar_external_refs WHERE id=%s AND collection_id=%s", (event_id, identity)
        ).fetchone()
        if not selected:
            from .calendar_shared import event_detail

            base = event_detail(identity, event_id, user)
            if occurrence is None:
                return base
            from .calendar_shared import occurrences
            from .calendar_recurrence import occurrence_key

            try:
                target = (
                    datetime.fromisoformat(occurrence)
                    if len(occurrence) > 10
                    else date.fromisoformat(occurrence)
                )
                if isinstance(target, datetime) and target.tzinfo is None:
                    raise ValueError()
                lower = target.date() if isinstance(target, datetime) else target
            except ValueError:
                raise HTTPException(422, "Ungültige Vorkommenskennung.") from None
            row = db.execute(
                "SELECT * FROM inbox_calendar_events WHERE id=%s AND calendar_id=%s", (event_id, identity)
            ).fetchone()
            override = (
                row["payload"]
                .get("_exceptions", {})
                .get(occurrence_key(target), {})
                .get("event", {})
                .get("start")
            )
            if override:
                lower = date.fromisoformat(override[:10])
            try:
                window = (lower - timedelta(days=1), lower + timedelta(days=2))
            except OverflowError:
                raise HTTPException(422, "Kalenderdatum außerhalb des unterstützten Bereichs.") from None
            match = next(
                (
                    item
                    for item in occurrences(row, user, *window, base.get("timezone", "UTC"))
                    if item.get("occurrence_key", item["start"]) == occurrence_key(target)
                ),
                None,
            )
            if match is None:
                raise HTTPException(404, "Dieses Vorkommen ist nicht mehr verfügbar.")
            return match
        collection(db, identity, user)
        try:
            start, end = selected["day"] - timedelta(days=1), selected["day"] + timedelta(days=2)
        except OverflowError:
            raise HTTPException(422, "Kalenderdatum außerhalb des unterstützten Bereichs.") from None
        result = read_view(db, identity, start, end, None, user, fresh=True)
        row = next((item for item in result["items"] if item["id"] == event_id), None)
        if row is None:
            raise HTTPException(
                404, "Termin beim Anbieter verschoben oder entfernt. Übersicht aktualisieren."
            )
        if occurrence is not None and occurrence != row.get("occurrence_key", row["start"]):
            raise HTTPException(404, "Dieses Vorkommen ist nicht mehr verfügbar.")
        return row
