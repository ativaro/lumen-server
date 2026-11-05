from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from croniter import croniter
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from psycopg.types.json import Jsonb
from .auth import current_user
from .content import access, personal_owner
from .db import connection
from .jobs import check_private_sources
from . import automation_policy as policy
from .automation_policy import budget_status

router = APIRouter(prefix="/api")



class Routine(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=100)
    kind: Literal["summary", "backup_check", "assistant", "household_check"] = "summary"
    prompt: str = Field(default="", max_length=20000)
    trigger: Literal["interval", "schedule", "document.changed", "file.created"] = "interval"
    interval_minutes: int = Field(default=1440, ge=15, le=525600)
    cron: str = Field(default="0 9 * * *", max_length=100)
    timezone: str = Field(default="Europe/Zurich", max_length=80)
    service_ids: list[UUID] = Field(default_factory=list, max_length=5)
    source_ids: list[UUID] = Field(default_factory=list, max_length=20)
    quiet_start: int = Field(default=22, ge=0, le=23)
    quiet_end: int = Field(default=7, ge=0, le=23)

    @model_validator(mode="after")
    def validate_clock(self):
        if self.kind == "household_check" and self.source_ids:
            raise ValueError("Fristenchecks verwenden Haushaltseinträge, keine zusätzlichen Notizen.")
        if self.service_ids and self.kind != "assistant":
            raise ValueError("Dienstquellen benötigen eine KI-Prüfung.")
        try:
            ZoneInfo(self.timezone)
        except ZoneInfoNotFoundError:
            raise ValueError("Zeitzone ungültig.")
        if len(self.cron.split()) != 5 or not croniter.is_valid(self.cron):
            raise ValueError("Zeitplan ungültig.")
        if self.trigger == "schedule":
            iterator = croniter(self.cron, datetime.now(ZoneInfo(self.timezone)))
            # Avoid minute-by-minute model loops. The dispatcher also enforces a global run budget.
            a = iterator.get_next(datetime)
            b = iterator.get_next(datetime)
            if (b - a).total_seconds() < 900:
                raise ValueError("Mindestens 15 Minuten Abstand wählen.")
        return self


@router.get("/routines")
def routines(user=Depends(current_user)):
    with connection(user["id"]) as db:
        rows = db.execute(
            "SELECT *,lumen_data_role(data_owner) IN ('manager','editor') AS can_write,(SELECT e.id FROM code_library e WHERE e.definition->>'routine_id'=routines.id::text AND NOT e.archived ORDER BY e.updated DESC LIMIT 1) AS code_entry_id FROM routines WHERE project_item_id IS NULL AND NOT watch_project ORDER BY created"
        ).fetchall()
        return [public(row) for row in rows]


def public(row):
    return {key: value for key, value in row.items() if key not in ("data_owner", "owner_user_id", "owner_project_id")}


@router.post("/routines")
def create(body: Routine, user=Depends(current_user)):
    storage = personal_owner(user)
    check_private_sources(body.kind, storage, user["id"])
    if body.kind == "household_check":
        from .household import check_device

        check_device(user)
    with connection(user["id"]) as db:
        validate_sources(db, body.source_ids, destination=storage)
        from .service_tasks import references

        service_refs = references(db, body.service_ids, user, storage)
    values = body.model_dump()
    values["source_ids"] = Jsonb([str(x) for x in body.source_ids])
    values["service_refs"] = Jsonb(service_refs)
    values.update(id=uuid4(), user_id=user["id"], data_owner=storage)
    with connection(user["id"]) as db:
        row = db.execute(
            """INSERT INTO routines(id,user_id,data_owner,name,kind,prompt,trigger,interval_minutes,cron,timezone,quiet_start,quiet_end,source_ids,service_refs)
         VALUES (%(id)s,%(user_id)s,%(data_owner)s,%(name)s,%(kind)s,%(prompt)s,%(trigger)s,%(interval_minutes)s,%(cron)s,%(timezone)s,%(quiet_start)s,%(quiet_end)s,%(source_ids)s,%(service_refs)s) RETURNING *""",
            values,
        ).fetchone()
    return public(dict(row, can_write=True))


class Enabled(BaseModel):
    enabled: bool
    revision: int = Field(ge=1)


@router.patch("/routines/{identity}")
def enable(identity: UUID, body: Enabled, user=Depends(current_user)):
    with connection(user["id"]) as db:
        r = db.execute("SELECT * FROM routines WHERE id=%s FOR UPDATE", (identity,)).fetchone()
        if not r:
            raise HTTPException(404, "Routine nicht gefunden.")
        if r["project_item_id"] or r["watch_project"]:
            raise HTTPException(400, "Diese Automation wird in Projekte verwaltet.")
        access(user, r["data_owner"], True)
        if r["revision"] != body.revision:
            raise HTTPException(409, "Routine inzwischen geändert. Bitte neu laden.")
        if body.enabled:
            entries=db.execute("SELECT archived FROM code_library WHERE definition->>'routine_id'=%s ORDER BY id FOR UPDATE",(str(identity),)).fetchall()
            if any(e['archived'] for e in entries):raise HTTPException(409,'Der Code-Eintrag liegt im Papierkorb. Zuerst wiederherstellen.')
            validate_sources(db, r["source_ids"], destination=r["data_owner"])
        if body.enabled and r["kind"] == "household_check":
            from .household import check_device

            check_device(user)
        if body.enabled and r["service_refs"]:
            from .service_tasks import references

            fresh = references(db, [UUID(ref["id"]) for ref in r["service_refs"]], user, r["data_owner"])
            if fresh != r["service_refs"]:
                raise HTTPException(
                    409, "Dienstfreigabe geändert. Bitte die Routine bearbeiten und erneut prüfen."
                )
        next_run = next_time(r, datetime.now(timezone.utc))
        if body.enabled and (r.get('code_plan') or {}).get('clock',{}).get('kind')=='once' and next_run is None:raise HTTPException(422,'Bitte eine zukünftige Startzeit wählen.')
        db.execute(
            "UPDATE routines SET enabled=%s,next_run=%s,project_error='',revision=revision+1,last_event=(SELECT COALESCE(max(id),0) FROM events) WHERE id=%s",
            (body.enabled, next_run, identity),
        )
    return {"ok": True}


@router.delete("/routines/{identity}")
def delete(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        row = db.execute("SELECT * FROM routines WHERE id=%s FOR UPDATE", (identity,)).fetchone()
        if not row:
            raise HTTPException(404, "Routine nicht gefunden.")
        access(user, row["data_owner"], True)
        if row["project_item_id"] or row["watch_project"]:
            raise HTTPException(400, "Diese Automation wird in Projekte verwaltet.")
        db.execute("DELETE FROM routines WHERE id=%s", (identity,))
    return {"ok": True}


class Revision(Routine):
    revision: int = Field(ge=1)


@router.put("/routines/{identity}")
def edit(identity: UUID, body: Revision, user=Depends(current_user)):
    if body.kind == "household_check":
        from .household import check_device

        check_device(user)
    values = body.model_dump()
    values["identity"] = identity
    values["source_ids"] = Jsonb([str(x) for x in body.source_ids])
    with connection(user["id"]) as db:
        old = db.execute("SELECT data_owner,code_plan FROM routines WHERE id=%s FOR UPDATE", (identity,)).fetchone()
        if not old:
            raise HTTPException(404, "Routine nicht gefunden.")
        if old.get('code_plan'):raise HTTPException(409,'Diesen Ablauf unter Code & Automation bearbeiten.')
        storage = old["data_owner"]
        access(user, storage, True)
        check_private_sources(body.kind, storage, user["id"])
        validate_sources(db, body.source_ids, destination=storage)
        from .service_tasks import references

        service_refs = references(db, body.service_ids, user, storage)
        values["data_owner"] = storage
        values["service_refs"] = Jsonb(service_refs)
        row = db.execute(
            """UPDATE routines SET name=%(name)s,kind=%(kind)s,prompt=%(prompt)s,
          trigger=%(trigger)s,interval_minutes=%(interval_minutes)s,cron=%(cron)s,timezone=%(timezone)s,
          quiet_start=%(quiet_start)s,quiet_end=%(quiet_end)s,source_ids=%(source_ids)s,service_refs=%(service_refs)s,revision=revision+1,enabled=false
          WHERE id=%(identity)s AND data_owner=%(data_owner)s AND revision=%(revision)s AND project_item_id IS NULL AND NOT watch_project RETURNING *""",
            values,
        ).fetchone()
        if not row:
            raise HTTPException(409, "Routine inzwischen geändert oder nicht freigegeben.")
    return public(dict(row, can_write=True))


@router.post("/routines/preview")
def preview(body: Routine, user=Depends(current_user)):
    storage = personal_owner(user)
    check_private_sources(body.kind, storage, user["id"])
    if body.kind == "household_check":
        from .household import check_device

        check_device(user)
    with connection(user["id"]) as db:
        validate_sources(db, body.source_ids, destination=storage)
        from .service_tasks import references

        service_refs = references(db, body.service_ids, user, storage)
        budget = budget_status(db, user["id"])
    row = body.model_dump()
    now = datetime.now(timezone.utc)
    dates = []
    for _ in range(3):
        now = next_time(row, now)
        now = quiet_until(row, now) or now
        dates.append(now)
    return {
        "next_runs": dates,
        "kind": body.kind,
        "writes": False,
        "service_refs": service_refs,
        "daily_budget": budget["limit"] if body.kind == "assistant" else None,
        "max_parallel": 1,
        "location": "server",
    }


class AutomaticBudget(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    daily_limit: int = Field(ge=1, le=policy.MAX_MODEL_LIMIT)
    revision: int = Field(ge=0)


@router.get("/automation-budget")
def read_budget(user=Depends(current_user)):
    from .mobile_devices import lock
    with connection(user["id"]) as db:
        lock(db, user, "tasks")
        return budget_status(db, user["id"])


@router.put("/automation-budget")
def set_budget(body: AutomaticBudget, user=Depends(current_user)):
    from .mobile_devices import lock
    with connection(user["id"]) as db:
        lock(db, user, "tasks")
        current = budget_status(db, user["id"], lock=True)
        if body.daily_limit > current["max_limit"]:
            raise HTTPException(422, "Das KI-Budget überschreitet die Grenze dieses Servers.")
        if current["revision"] != body.revision:
            raise HTTPException(409, "Das KI-Budget wurde inzwischen geändert. Bitte neu laden.")
        db.execute("""INSERT INTO automatic_model_preferences(user_id,daily_limit) VALUES(%s,%s)
            ON CONFLICT(user_id) DO UPDATE SET daily_limit=excluded.daily_limit,
            revision=automatic_model_preferences.revision+1""", (user["id"],body.daily_limit))
        if body.daily_limit > current["daily_limit"]:
            db.execute("UPDATE code_block_runs SET value=value-'model_wait_until',revision=revision+1,updated=now() WHERE id IN (SELECT id FROM code_block_runs WHERE owner_id=%s AND value ? 'model_wait_until' FOR UPDATE SKIP LOCKED)", (user["id"],))
            db.execute("""UPDATE routines SET next_run=now() WHERE id IN (SELECT id FROM routines WHERE user_id=%s AND enabled
                AND next_run IN (%s,%s) FOR UPDATE SKIP LOCKED)""", (user["id"], current["resumes_at"], current["priority_resumes_at"]))
        return budget_status(db, user["id"])


def next_time(r, now):
    clock=(r.get('code_plan') or {}).get('clock')
    if clock:
        from .code_clock import starts
        dates=starts(clock,now.timestamp(),count=1,zone=r['timezone'])
        return datetime.fromtimestamp(dates[0],timezone.utc) if dates else None
    if r.get("watch_project"):
        periodic = now + timedelta(minutes=r["interval_minutes"])
        review = r.get('next_review_at')
        return min(periodic, max(now, review)) if review else periodic
    if r["trigger"] == "schedule":
        return croniter(r["cron"], now.astimezone(ZoneInfo(r["timezone"]))).get_next(datetime)
    if r["trigger"] != "interval":
        return now + timedelta(seconds=15)
    return now + timedelta(minutes=r["interval_minutes"])


def quiet_until(r, now):
    local = now.astimezone(ZoneInfo(r["timezone"]))
    start, end = r["quiet_start"], r["quiet_end"]
    quiet = (
        start <= local.hour < end
        if start < end
        else (local.hour >= start or local.hour < end)
        if start > end
        else False
    )
    if quiet:
        wake = local.replace(hour=end, minute=0, second=0, microsecond=0)
        return wake if wake > now else wake + timedelta(days=1)
    return None


def tick(now=None):
    now = now or datetime.now(timezone.utc)
    with connection() as db:
        if not db.execute("SELECT pg_try_advisory_xact_lock(86249003) AS ok").fetchone()["ok"]:
            return
        rows = db.execute(
            """SELECT r.* FROM routines r JOIN users u ON u.id=r.user_id
            WHERE r.enabled AND u.active AND lumen_data_actor_role(r.data_owner,r.user_id) IN ('manager','editor') AND r.next_run<=%s ORDER BY r.next_run FOR UPDATE OF r SKIP LOCKED LIMIT 20""",
            (now,),
        ).fetchall()
        from .project_automation import _CollectionBusy, _ProjectAdvisoryBusy

        for r in rows:
            entries=db.execute("SELECT archived FROM code_library WHERE owner_id=%s AND definition->>'routine_id'=%s ORDER BY id FOR UPDATE",(r['user_id'],str(r['id']))).fetchall()
            if any(e['archived'] for e in entries):
                db.execute('UPDATE routines SET enabled=false,revision=revision+1 WHERE id=%s',(r['id'],));continue
            # A busy collection must restore the due time and newly acquired project lock together.
            try:
                with db.transaction():
                    db.execute("UPDATE routines SET next_run=%s WHERE id=%s", (next_time(r, now), r["id"]))
                    wake = quiet_until(r, now)
                    if wake:
                        db.execute("UPDATE routines SET next_run=%s WHERE id=%s", (wake, r["id"]))
                        continue
                    if db.execute(
                        "SELECT 1 FROM tasks WHERE routine_id=%s AND state IN ('queued','running')", (r["id"],)
                    ).fetchone():
                        continue
                    if r["project_item_id"]:
                        from .project_automation import dispatch

                        budget = budget_status(db, r['user_id'], lock=True)
                        if budget['remaining']:
                            dispatch(db, r, now)
                        else:
                            policy.defer(db, r, budget, now)
                        continue
                    if r["watch_project"]:
                        from .project_watch import dispatch

                        dispatch(db, r, now)
                        continue
                    latest = db.execute(
                        "SELECT COALESCE(max(e.id),0) AS n FROM events e WHERE lumen_data_actor_role(e.data_owner,%s) IS NOT NULL AND e.kind=%s",
                        (r["user_id"], r["trigger"]),
                    ).fetchone()["n"]
                    if r["trigger"] not in ("interval", "schedule") and latest <= r["last_event"]:
                        continue
                    if r["trigger"] in ("document.changed","file.created"):
                        resume = policy.burst_resume(db,r["id"],now)
                        if resume:
                            db.execute("UPDATE routines SET next_run=%s,project_error=%s WHERE id=%s",
                                       (quiet_until(r,resume) or resume,policy.BURST_REASON,r["id"]))
                            continue
                    parent = policy.event_origin(db, latest) if r["trigger"] in ("document.changed","file.created") else []
                    try:
                        origin = policy.next_origin(parent, r["user_id"], r["id"])
                    except policy.FeedbackLoop as error:
                        policy.pause(db,r,str(error))
                        continue
                    if r["kind"] == "assistant":
                        budget = budget_status(db, r["user_id"], lock=True)
                        if not budget["remaining"]:
                            policy.defer(db,r,budget,now)
                            continue
                    db.execute("UPDATE routines SET last_event=%s,project_error=CASE WHEN project_error=%s THEN '' ELSE project_error END WHERE id=%s", (latest,policy.BURST_REASON,r["id"]))
                    task_id = uuid4()
                    # One wall-clock occurrence during a repeated DST hour; overdue runs coalesce.
                    slot = r["next_run"].astimezone(ZoneInfo(r["timezone"])).strftime("%Y-%m-%dT%H:%M")
                    occurrence = (
                        str(r["id"]) + ":" + (str(latest) if r["trigger"] not in ("interval", "schedule") else slot)
                    )
                    inserted = db.execute(
                        """INSERT INTO tasks(id,data_owner,actor_id,title,prompt,kind,idempotency_key,request_hash,routine_id,routine_revision,context_ids,conversation_id,service_refs)
              VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT(actor_id,idempotency_key) DO NOTHING RETURNING id""",
                        (
                            task_id,
                            r["data_owner"],
                            r["user_id"],
                            r["name"],
                            r["prompt"] or r["name"],
                            r["kind"],
                            occurrence,
                            occurrence,
                            r["id"],
                            r["revision"],
                            Jsonb(r["source_ids"]),
                            task_id,
                            Jsonb(r["service_refs"]),
                        ),
                    )
                    if inserted.fetchone():
                        policy.bind_task(db, task_id, origin)
                        if r.get('code_plan'):
                            db.execute("UPDATE code_library SET last_task=%s,last_used=now() WHERE owner_id=%s AND kind='automation' AND NOT archived AND definition->>'routine_id'=%s",(task_id,r['user_id'],str(r['id'])))
                        db.execute("INSERT INTO outbox(task_id) VALUES (%s)", (task_id,))
            except _ProjectAdvisoryBusy:
                db.execute(
                    "UPDATE routines SET next_run=%s WHERE id=%s", (now + timedelta(seconds=15), r["id"])
                )
            except _CollectionBusy:
                continue


def validate_sources(db, identities, *, destination=None):
    from .context import sources
    rows = sources(db, identities, destination=destination)
    if any(row["kind"] != "note" for row in rows):
        raise HTTPException(403, "Diese Quelle ist keine für Lumen freigegebene Notiz.")


@router.get("/routines/{identity}/history")
def history(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        if not db.execute("SELECT 1 FROM routines WHERE id=%s", (identity,)).fetchone():
            raise HTTPException(404, "Routine nicht gefunden.")
        return db.execute(
            "SELECT id,state,error,created,artifact_id FROM tasks WHERE routine_id=%s ORDER BY created DESC LIMIT 30",
            (identity,),
        ).fetchall()


@router.get("/routines/{identity}/findings")
def findings(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        return db.execute(
            """SELECT key,title,detail,due,updated FROM routine_findings WHERE routine_id=%s AND active
            AND NOT EXISTS(SELECT 1 FROM routines WHERE id=routine_id AND watch_project)
            ORDER BY due NULLS LAST,key""",
            (identity,),
        ).fetchall()


class ManualRun(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=1)
    idempotency_key: UUID


@router.post('/routines/{identity}/runs')
def manual_run(identity: UUID, body: ManualRun, user=Depends(current_user)):
    from .code_routine_runs import start
    return start(identity, body, user)
