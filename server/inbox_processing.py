"""Bounded Inbox work independent of a browser; no automatic SMTP replay."""


from fastapi import HTTPException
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
