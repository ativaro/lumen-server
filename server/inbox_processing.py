"""Bounded Inbox work independent of a browser; no automatic SMTP replay."""

from uuid import UUID, uuid5
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from fastapi import HTTPException
from procrastinate.exceptions import AlreadyEnqueued
from .db import connection
from .inbox import credentials, owned, read_mail, target, task_lock
from .inbox_actions import MailAction, Selection, perform
from .inbox_drafts import dispatch
from .inbox_messages import remember_result
from .inbox_rules import matches
from . import mail_transport


def account_tick(account_id, user):
    with connection(user["id"]) as db:
        task_lock(db, user)
        if not db.execute(
            "SELECT pg_try_advisory_xact_lock(hashtextextended(%s,0)) ok", ("inbox-poll:" + str(account_id),)
        ).fetchone()["ok"]:
            return
        account = owned(db, account_id, user)
        rules = db.execute(
            "SELECT * FROM inbox_rules WHERE account_id=%s AND enabled ORDER BY position,created,id",
            (account_id,),
        ).fetchall()
        if not rules:
            return
        before = min(r["baseline_uid"] or 0 for r in rules)
        versions = {r["baseline_validity"] for r in rules}
        if len(versions) != 1 or None in versions:
            raise HTTPException(409, "Regeln bitte erneut aktivieren.")
        page = mail_transport.arrivals(
            target(account["imap_target"], "imap"), credentials(account), before, versions.pop()
        )
        remember_result(db, account, user, page)
    for message in page["messages"]:
        original_uid = message["uid"]
        moved = False
        for snapshot in rules:
            if original_uid <= snapshot["baseline_uid"]:
                continue
            with connection(user["id"]) as guard:
                task_lock(guard, user)
                # A rule edit/revoke waits until this exact configuration's effect is finished.
                rule = guard.execute(
                    "SELECT * FROM inbox_rules WHERE id=%s FOR UPDATE", (snapshot["id"],)
                ).fetchone()
                if not rule or not rule["enabled"] or rule["revision"] != snapshot["revision"]:
                    continue
                if not moved:
                    action_id = uuid5(rule["id"], str(rule["revision"]) + ":" + str(message["reference_id"]))
                    with connection(user["id"]) as db:
                        prior = db.execute(
                            "SELECT * FROM inbox_mail_operations WHERE id=%s", (action_id,)
                        ).fetchone()
                    if prior:
                        if prior["state"] != "accepted":
                            raise HTTPException(
                                409, "Regelaktion unklar. Postfach prüfen und Regel erneut aktivieren."
                            )
                        moved = rule["payload"]["action"] == "move"
                    else:
                        candidate = message
                        if rule["payload"]["field"] == "attachment":
                            candidate = read_mail(
                                account_id, user, uid=message["uid"], validity=message["validity"]
                            )
                        if matches(rule["payload"], candidate):
                            action = rule["payload"]["action"]
                            if action=='label':
                                current=guard.execute('SELECT metadata FROM inbox_message_states WHERE id=%s FOR UPDATE',(message['reference_id'],)).fetchone()
                                names=current['metadata'].get('labels',[])
                                value=rule['payload']['label']
                                if value.casefold() not in {label.casefold() for label in names}:
                                    if len(names)>=20:
                                        raise HTTPException(422,'Nachricht hat bereits 20 Labels. Regel prüfen.')
                                    from psycopg.types.json import Jsonb
                                    guard.execute("UPDATE inbox_message_states SET metadata=metadata||%s,revision=revision+1,updated=now() WHERE id=%s",(Jsonb(dict(labels=names+[value])),message['reference_id']))
                            elif action == "snooze":
                                settings = guard.execute("SELECT payload FROM inbox_preferences").fetchone()
                                zone = ZoneInfo(
                                    settings["payload"].get("timezone", "UTC") if settings else "UTC"
                                )
                                tomorrow = (datetime.now(zone) + timedelta(days=1)).replace(
                                    hour=9, minute=0, second=0, microsecond=0
                                )
                                guard.execute(
                                    """UPDATE inbox_message_states SET snoozed_until=%s,
                                                 revision=revision+1,updated=now() WHERE id=%s""",
                                    (tomorrow, message["reference_id"]),
                                )
                            else:
                                with connection(user["id"]) as db:
                                    current = db.execute(
                                        "SELECT revision FROM inbox_message_states WHERE id=%s",
                                        (message["reference_id"],),
                                    ).fetchone()
                                result = perform(
                                    MailAction(
                                        operation_id=action_id,
                                        messages=[
                                            Selection(
                                                id=UUID(str(message["reference_id"])),
                                                revision=current["revision"],
                                            )
                                        ],
                                        action="star" if action == "important" else "move",
                                        destination=rule["payload"].get("destination"),
                                    ),
                                    user,
                                )
                                if result["state"] != "accepted":
                                    raise HTTPException(
                                        409,
                                        "Regelaktion unklar. Postfach prüfen und Regel erneut aktivieren.",
                                    )
                                moved = action == "move"
                guard.execute(
                    "UPDATE inbox_rules SET baseline_uid=%s,last_error='',checked_at=now() WHERE id=%s",
                    (original_uid, rule["id"]),
                )
    with connection(user["id"]) as db:
        task_lock(db, user)
        for rule in rules:
            db.execute(
                """UPDATE inbox_rules SET baseline_uid=greatest(baseline_uid,%s),checked_at=now(),last_error=''
                          WHERE id=%s AND enabled AND revision=%s""",
                (page["through"], rule["id"], rule["revision"]),
            )


def process():
    # Queue job serialization plus per-account transaction locks prevent overlapping effects.
    with connection() as db:
        if not db.execute("SELECT pg_try_advisory_xact_lock(86341179) ok").fetchone()["ok"]:
            return
        scheduled = db.execute("""SELECT d.id,d.user_id,d.revision FROM mail_drafts d JOIN users u ON u.id=d.user_id
                                  WHERE d.state IN ('scheduled','queued') AND d.scheduled_at<=now() AND u.active
                                  ORDER BY d.scheduled_at LIMIT 20""").fetchall()
        accounts = db.execute("""SELECT a.id,a.user_id FROM mail_accounts a JOIN users u ON u.id=a.user_id
            LEFT JOIN inbox_account_processing p ON p.account_id=a.id
            WHERE NOT a.revoked AND u.active AND EXISTS(SELECT 1 FROM inbox_rules r WHERE r.account_id=a.id AND r.enabled)
              AND (p.polled_at IS NULL OR p.polled_at<now()-interval '1 minute')
            ORDER BY p.polled_at NULLS FIRST,a.id LIMIT 5""").fetchall()
        from .inbox_notices import process as process_notices

        process_notices()
        for item in scheduled:
            try:
                result = dispatch(item["id"], {"id": item["user_id"]}, item["revision"])
                if result["state"] in ("pending", "uncertain"):
                    from .notifications import publish
                    from .content import personal_owner

                    actor = {"id": item["user_id"]}
                    with connection(item["user_id"]) as notice:
                        publish(
                            notice,
                            item["user_id"],
                            personal_owner(actor),
                            "Mailversand bitte prüfen",
                            result["detail"] + " Öffne Inbox → Versandverlauf oder Entwürfe.",
                            kind="problem",
                            key="inbox-send:" + str(item["id"]) + ":" + str(item["revision"]),
                        )
            except HTTPException:
                pass
        for account in accounts:
            user = {"id": account["user_id"]}
            try:
                account_tick(account["id"], user)
                error = ""
            except Exception as failure:
                error = (
                    failure.detail
                    if isinstance(failure, HTTPException) and failure.status_code == 409
                    else "Postfach nicht erreichbar. Kontoverbindung prüfen."
                )
                with connection(user["id"]) as actor:
                    actor.execute(
                        "UPDATE inbox_rules SET enabled=false,last_error=%s,checked_at=now() WHERE account_id=%s AND enabled",
                        (error, account["id"]),
                    )
            with connection(user["id"]) as actor:
                actor.execute(
                    """INSERT INTO inbox_account_processing(account_id,owner_id,polled_at,last_error)
                    VALUES(%s,%s,now(),%s) ON CONFLICT(account_id) DO UPDATE SET polled_at=now(),
                    last_error=excluded.last_error,updated=now()""",
                    (account["id"], user["id"], error),
                )


def enqueue(db, app):
    if not db.execute("SELECT to_regclass('procrastinate_jobs') found").fetchone()["found"]:
        return
    due = db.execute("""SELECT EXISTS(SELECT 1 FROM mail_drafts WHERE state IN ('scheduled','queued') AND scheduled_at<=now())
        OR EXISTS(SELECT 1 FROM inbox_rules r JOIN mail_accounts a ON a.id=r.account_id
          LEFT JOIN inbox_account_processing p ON p.account_id=a.id WHERE r.enabled AND NOT a.revoked
          AND (p.polled_at IS NULL OR p.polled_at<now()-interval '1 minute'))
        OR EXISTS(SELECT 1 FROM inbox_preferences WHERE (processed_at IS NULL OR processed_at<now()-interval '1 minute')
          AND (coalesce((payload->>'notify_mail')::boolean,false) OR coalesce((payload->>'notify_calendar')::boolean,false)
          OR coalesce((payload->>'notify_followup')::boolean,false) OR coalesce((payload->>'auto_analyze')::boolean,false))) AS due""").fetchone()[
        "due"
    ]
    if not due:
        return
    if db.execute("""SELECT 1 FROM procrastinate_jobs WHERE task_name='lumen.inbox.process'
                     AND status IN ('todo','doing')""").fetchone():
        return
    try:
        with db.transaction():
            app.configure_task(
                "lumen.inbox.process", connection=db, queue="inbox", queueing_lock="lumen-inbox-process"
            ).defer()
    except AlreadyEnqueued:
        pass
