"""Explicit household deadline checks for the Python worker; records are served natively."""

from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo
from .db import connection


def check_device(user):
    if "device_id" in user:
        from .devices import require

        require(user, "household")


def deadlines(task, now=None):
    from .findings import Evaluation, Finding

    now = now or datetime.now(timezone.utc)
    with connection(task["actor_id"]) as db:
        routine = db.execute(
            "SELECT timezone FROM routines WHERE id=%s", (task.get("routine_id"),)
        ).fetchone()
        zone = ZoneInfo(routine["timezone"] if routine else "UTC")
        today = now.astimezone(zone).date()
        from .context import audience_storages
        allowed = audience_storages(db, task["data_owner"])
        rows = db.execute(
            """SELECT id,title,due FROM household WHERE NOT archived
            AND data_owner=ANY(%s::lumen_data_owner[]) AND due IS NOT NULL AND due - remind_days <= %s
            ORDER BY due,id LIMIT 500""",
            (allowed, today),
        ).fetchall()
    summary = "\n".join(f"{r['due'].isoformat()} · {r['title']}" for r in rows)
    # Trusted DB records are bounded at 500; the model's ten-finding schema stays unchanged.
    return Evaluation.model_construct(
        summary=(summary[:15900] + ("\n…" if len(summary) > 15900 else "")) or "Keine anstehenden Fristen.",
        findings=[
            Finding(
                key="household:" + str(r["id"]),
                title=r["title"],
                detail=r["due"].isoformat(),
                due=datetime.combine(r["due"], time.min, zone),
            )
            for r in rows
        ],
    )
