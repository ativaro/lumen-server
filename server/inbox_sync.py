"""Bounded, read-only header synchronization in its own existing-worker queue."""

from datetime import datetime, timedelta, timezone
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from psycopg.types.json import Jsonb
from procrastinate.exceptions import AlreadyEnqueued

from .auth import current_user
from .db import connection
from .inbox import owned, task_lock, target, credentials
from .inbox_messages import metadata, remember_result
from . import mail_transport

router = APIRouter(prefix="/api/inbox")


class SyncCapacity(Exception):
    pass


def valid_reference(db, row):
    state = db.execute(
        "SELECT folders,discovered,folders_truncated FROM inbox_sync_state WHERE account_id=%s",
        (row["account_id"],),
    ).fetchone()
    if not state:
        return
    if (
        state["discovered"]
        and not state["folders_truncated"]
        and row["folder"] not in {folder["id"] for folder in state["folders"]}
    ):
        raise HTTPException(404, "Dieser Mailordner ist nicht mehr vorhanden.")
    snapshot = db.execute(
        "SELECT validity,uids,checked_at FROM inbox_sync_folders WHERE account_id=%s AND folder=%s",
        (row["account_id"], row["folder"]),
    ).fetchone()
    if not snapshot or (snapshot["checked_at"] and row["updated"] > snapshot["checked_at"]):
        return
    if snapshot["validity"] is not None or snapshot["checked_at"] is not None:
        if str(snapshot["validity"]) != str(row["validity"]):
            raise HTTPException(
                409, "Der Mailordner wurde erneuert. Bitte die Nachrichtenliste aktualisieren."
            )
        if snapshot["uids"] is not None and str(row["uid"]) not in snapshot["uids"]:
            raise HTTPException(404, "Diese Nachricht ist nicht mehr im Postfach vorhanden.")


def public(state, db):
    folders = state["folders"] if state else []
    done = (
        db.execute(
            "SELECT count(*) n FROM inbox_sync_folders WHERE account_id=%s AND folder=ANY(%s::text[]) AND complete",
            (state["account_id"], [f["id"] for f in folders]),
        ).fetchone()["n"]
        if state
        else 0
    )
    return dict(
        revision=state["revision"] if state else 0,
        folders_total=len(folders),
        folders_done=done,
        complete=bool(
            state
            and state["discovered"]
            and done == len(folders)
            and not state["folders_truncated"]
            and not state["last_error"]
        ),
        limited=state["folders_truncated"] if state else False,
        error=state["last_error"] if state else "",
        updated=state["discovered"] if state else None,
        requested=state["requested"] if state else False,
    )


@router.get("/accounts/{identity}/sync")
def status(
    identity: UUID,
    folder: str = Query("INBOX", max_length=1400),
    visible: str = Query("", max_length=8000),
    user=Depends(current_user),
):
    try:
        ids = [UUID(value) for value in visible.split(",") if value]
    except ValueError:
        raise HTTPException(422, "Ungültiger Nachrichtenverweis.") from None
    if len(ids) > 200:
        raise HTTPException(422, "Maximal 200 sichtbare Nachrichten.")
    with connection(user["id"]) as db:
        owned(db, identity, user)
        state = db.execute("SELECT * FROM inbox_sync_state WHERE account_id=%s", (identity,)).fetchone()
        value = public(state, db)
        value.update(messages=[], gone=[], validity=None, stale=False)
        snapshot = db.execute(
            "SELECT validity,uids,checked_at FROM inbox_sync_folders WHERE account_id=%s AND folder=%s",
            (identity, folder),
        ).fetchone()
        if snapshot and snapshot["uids"] is not None:
            value["validity"] = str(snapshot["validity"])
            latest = db.execute(
                "SELECT validity,updated FROM inbox_message_states WHERE account_id=%s AND folder=%s ORDER BY updated DESC LIMIT 1",
                (identity, folder),
            ).fetchone()
            if (
                latest
                and latest["validity"] != snapshot["validity"]
                and latest["updated"] > snapshot["checked_at"]
            ):
                value["stale"] = True
                return value
            rows = db.execute(
                "SELECT * FROM inbox_message_states WHERE account_id=%s AND folder=%s AND validity=%s AND (%s::jsonb ? uid::text OR updated>%s) ORDER BY uid DESC LIMIT 30",
                (identity, folder, snapshot["validity"], Jsonb(snapshot["uids"]), snapshot["checked_at"]),
            ).fetchall()
            value["messages"] = [metadata(row) for row in rows]
            if ids:
                shown = db.execute(
                    "SELECT id,uid,validity,folder,updated FROM inbox_message_states WHERE account_id=%s AND id=ANY(%s)",
                    (identity, ids),
                ).fetchall()
                value["gone"] = [
                    row["id"]
                    for row in shown
                    if row["folder"] != folder
                    or (
                        (str(row["uid"]) not in snapshot["uids"] or row["validity"] != snapshot["validity"])
                        and row["updated"] <= snapshot["checked_at"]
                    )
                ]
        return value


@router.post("/accounts/{identity}/sync")
def request(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        task_lock(db, user)
        owned(db, identity, user)
        state = db.execute(
            """INSERT INTO inbox_sync_state(account_id,user_id,requested) VALUES(%s,%s,true)
         ON CONFLICT(account_id) DO UPDATE SET requested=true,discovered=NULL,next_due=now(),last_error='',revision=inbox_sync_state.revision+1 RETURNING *""",
            (identity, user["id"]),
        ).fetchone()
        return public(state, db)


def tick(identity, user):
    now = datetime.now(timezone.utc)
    with connection() as admission:
        if not admission.execute(
            "SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) ok", ("inbox-sync:" + str(identity),)
        ).fetchone()["ok"]:
            return
        with connection(user["id"]) as db:
            account = owned(db, identity, user)
            state = db.execute("SELECT * FROM inbox_sync_state WHERE account_id=%s", (identity,)).fetchone()
            if not state:
                return
            settings = db.execute("SELECT payload FROM inbox_preferences").fetchone()
            minutes = settings["payload"].get("poll_minutes", 5) if settings else 5
            if not minutes and not state["requested"]:
                return
            pending = db.execute(
                """SELECT folder,before_uid,lowest_missing,validity FROM inbox_sync_folders
             WHERE account_id=%s AND folder=ANY(%s::text[]) AND NOT complete""",
                (identity, [f["id"] for f in state["folders"]]),
            ).fetchall()
        selected = None
        try:
            discovering = not state["discovered"] or state["discovered"] < now - timedelta(
                minutes=max(1, minutes)
            )
            if discovering:
                result = mail_transport.inbox(
                    target(account["imap_target"], "imap"), credentials(account), listing=True
                )
                folders = result["folders"]
            else:
                folders = state["folders"]
                if not pending:
                    return
                candidates = {row["folder"]: row for row in pending}
                indexes = [i for i, f in enumerate(folders) if f["id"] in candidates]
                index = next((i for i in indexes if i >= state["cursor"]), indexes[0])
                selected = folders[index]["id"]
                previous = candidates[selected]
                before = previous["before_uid"]
                result = mail_transport.inbox(
                    target(account["imap_target"], "imap"),
                    credentials(account),
                    folder=selected,
                    before=before,
                    validity=previous["validity"] if before else None,
                    inventory=before is None,
                    batch_size=200,
                )
                if before is None and len(result["inventory_uids"]) > 100000:
                    # shortcut: bounded inventory; use ESEARCH windows for folders beyond this budget.
                    raise SyncCapacity("Der Ordner übersteigt die Abgleichgrenze von 100000 Nachrichten.")
            with connection(user["id"]) as db:
                current = owned(db, identity, user)
                target(current["imap_target"], "imap")
                if current["revision"] != account["revision"]:
                    return
                latest = db.execute(
                    "SELECT revision FROM inbox_sync_state WHERE account_id=%s FOR UPDATE", (identity,)
                ).fetchone()
                if latest["revision"] != state["revision"]:
                    return
                if discovering:
                    if not result.get("truncated"):
                        db.execute(
                            "DELETE FROM inbox_sync_folders WHERE account_id=%s AND NOT(folder=ANY(%s::text[]))",
                            (identity, [f["id"] for f in folders]),
                        )
                    for folder in folders:
                        db.execute(
                            """INSERT INTO inbox_sync_folders(account_id,user_id,folder) VALUES(%s,%s,%s)
                         ON CONFLICT(account_id,folder) DO UPDATE SET before_uid=NULL,complete=false,lowest_missing=NULL""",
                            (identity, user["id"], folder["id"]),
                        )
                    db.execute(
                        "UPDATE inbox_sync_state SET folders=%s,discovered=%s,cursor=0,folders_truncated=%s WHERE account_id=%s",
                        (Jsonb(folders), now, result.get("truncated", False), identity),
                    )
                else:
                    remember_result(db, current, user, result)
                    if before is None:
                        uids = {uid: True for uid in result["inventory_uids"]}
                        db.execute(
                            "UPDATE inbox_sync_folders SET uids=%s,validity=%s,checked_at=%s WHERE account_id=%s AND folder=%s",
                            (Jsonb(uids), int(result["validity"]), now, identity, selected),
                        )
                        missing = db.execute(
                            """SELECT min(k.uid::bigint) lo,max(k.uid::bigint) hi FROM inbox_sync_folders f
                         CROSS JOIN LATERAL jsonb_object_keys(f.uids) k(uid) LEFT JOIN inbox_message_states m
                         ON m.account_id=f.account_id AND m.folder=f.folder AND m.validity=f.validity AND m.uid=k.uid::bigint
                         WHERE f.account_id=%s AND f.folder=%s AND m.id IS NULL""",
                            (identity, selected),
                        ).fetchone()
                        next_before = missing["hi"] + 1 if missing["hi"] is not None else None
                        lowest = missing["lo"]
                    else:
                        lowest = previous["lowest_missing"]
                        fetched = [m["uid"] for m in result["messages"]]
                        next_before = result.get("before")
                        if not fetched or (lowest is not None and min(fetched) <= lowest):
                            next_before = None
                    db.execute(
                        "UPDATE inbox_sync_folders SET before_uid=%s,lowest_missing=%s,complete=%s WHERE account_id=%s AND folder=%s",
                        (next_before, lowest, next_before is None, identity, selected),
                    )
                    db.execute(
                        "UPDATE inbox_sync_state SET cursor=%s WHERE account_id=%s",
                        ((index + 1) % max(1, len(folders)), identity),
                    )
                unfinished = db.execute(
                    "SELECT 1 FROM inbox_sync_folders WHERE account_id=%s AND folder=ANY(%s::text[]) AND NOT complete LIMIT 1",
                    (identity, [f["id"] for f in folders]),
                ).fetchone()
                due = now + timedelta(seconds=1) if unfinished else now + timedelta(minutes=max(1, minutes))
                db.execute(
                    "UPDATE inbox_sync_state SET next_due=%s,requested=%s,last_error=%s,revision=revision+1 WHERE account_id=%s",
                    (due, state["requested"] and bool(unfinished), "", identity),
                )
        except Exception as error:
            detail = (
                str(error)
                if isinstance(error, SyncCapacity)
                else "Postfachabgleich vorübergehend nicht möglich. Verbindung prüfen."
            )
            with connection(user["id"]) as db:
                owned(db, identity, user)
                latest = db.execute(
                    "SELECT revision FROM inbox_sync_state WHERE account_id=%s FOR UPDATE", (identity,)
                ).fetchone()
                if latest["revision"] != state["revision"]:
                    return
                if isinstance(error, HTTPException) and error.status_code == 409 and selected is not None:
                    db.execute(
                        "UPDATE inbox_sync_folders SET validity=NULL,uids=NULL,checked_at=%s,before_uid=NULL,complete=false WHERE account_id=%s AND folder=%s",
                        (now, identity, selected),
                    )
                db.execute(
                    "UPDATE inbox_sync_state SET last_error=%s,next_due=%s,revision=revision+1 WHERE account_id=%s",
                    (detail, now + timedelta(minutes=1), identity),
                )


def process():
    with connection() as db:
        row = db.execute("""SELECT s.account_id,s.user_id FROM inbox_sync_state s JOIN mail_accounts a ON a.id=s.account_id
         JOIN users u ON u.id=s.user_id LEFT JOIN inbox_preferences p ON p.owner_id=s.user_id
         WHERE NOT a.revoked AND u.active AND s.next_due<=now()
         AND (s.requested OR coalesce((p.payload->>'poll_minutes')::int,5)>0) ORDER BY s.next_due,s.account_id LIMIT 1""").fetchone()
    if row:
        tick(row["account_id"], {"id": row["user_id"]})


def enqueue(db, app):
    db.execute("""INSERT INTO inbox_sync_state(account_id,user_id) SELECT a.id,a.user_id FROM mail_accounts a
     JOIN users u ON u.id=a.user_id LEFT JOIN inbox_preferences p ON p.owner_id=a.user_id
     WHERE NOT a.revoked AND u.active AND coalesce((p.payload->>'poll_minutes')::int,5)>0
     AND NOT EXISTS(SELECT 1 FROM inbox_sync_state s WHERE s.account_id=a.id) ORDER BY a.id LIMIT 100 ON CONFLICT DO NOTHING""")
    due = db.execute("""SELECT 1 FROM inbox_sync_state s JOIN mail_accounts a ON a.id=s.account_id JOIN users u ON u.id=s.user_id
     LEFT JOIN inbox_preferences p ON p.owner_id=s.user_id WHERE s.next_due<=now() AND NOT a.revoked AND u.active
     AND (s.requested OR coalesce((p.payload->>'poll_minutes')::int,5)>0) LIMIT 1""").fetchone()
    if (
        not due
        or db.execute(
            "SELECT 1 FROM procrastinate_jobs WHERE task_name='lumen.inbox.sync' AND status IN ('todo','doing')"
        ).fetchone()
    ):
        return
    try:
        with db.transaction():
            app.configure_task(
                "lumen.inbox.sync", connection=db, queue="inbox-sync", queueing_lock="lumen-inbox-sync"
            ).defer()
    except AlreadyEnqueued:
        pass
