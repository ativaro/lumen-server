"""Bounded Inbox work independent of a browser; no automatic SMTP replay."""


from fastapi import HTTPException
from procrastinate.exceptions import AlreadyEnqueued
from .db import connection
from .inbox_drafts import dispatch


def process():
    # Queue job serialization plus per-account transaction locks prevent overlapping effects.
    with connection() as db:
        if not db.execute("SELECT pg_try_advisory_xact_lock(86341179) ok").fetchone()["ok"]:
            return
        scheduled = db.execute("""SELECT d.id,d.user_id,d.revision FROM mail_drafts d JOIN users u ON u.id=d.user_id
                                  WHERE d.state IN ('scheduled','queued') AND d.scheduled_at<=now() AND u.active
                                  ORDER BY d.scheduled_at LIMIT 20""").fetchall()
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


def enqueue(db, app):
    if not db.execute("SELECT to_regclass('procrastinate_jobs') found").fetchone()["found"]:
        return
    due = db.execute("""SELECT EXISTS(SELECT 1 FROM mail_drafts WHERE state IN ('scheduled','queued') AND scheduled_at<=now())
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
