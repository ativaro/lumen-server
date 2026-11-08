from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from croniter import croniter
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator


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


def public(row):
    return {key: value for key, value in row.items() if key not in ("data_owner", "owner_user_id", "owner_project_id")}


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
    from .rust_tools import _run
    arguments = {'operation': 'tick'}
    if now is not None:
        arguments['now'] = now.isoformat()
    return _run('routines', arguments, mode='routine-jobs')['queued']


def validate_sources(db, identities, *, destination=None):
    from .context import sources
    rows = sources(db, identities, destination=destination)
    if any(row["kind"] != "note" for row in rows):
        raise HTTPException(403, "Diese Quelle ist keine für Lumen freigegebene Notiz.")
