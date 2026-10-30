"""Search and free intervals from the same permission-checked occurrence reader."""

from datetime import date, datetime, time, timedelta, timezone
from typing import Annotated
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import json

from dateutil.tz import datetime_exists
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .auth import current_user
from .db import connection
from .calendar_external import read_view

router = APIRouter(prefix="/api/calendar")


class CalendarRange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    calendars: list[UUID] = Field(min_length=1, max_length=50)
    start: date
    end: date
    timezone: str = Field(default="UTC", max_length=100)

    @model_validator(mode="after")
    def valid(self):
        if len(set(self.calendars)) != len(self.calendars) or not 0 < (self.end - self.start).days <= 366:
            raise ValueError("Kalender einmal und einen Zeitraum bis zu einem Jahr wählen.")
        try:
            ZoneInfo(self.timezone)
        except (ValueError, ZoneInfoNotFoundError):
            raise ValueError("Ungültige Zeitzone.") from None
        return self


class Search(CalendarRange):
    query: str = Field(default="", max_length=200)
    offset: int = Field(default=0, ge=0, le=20000)


class Availability(CalendarRange):
    duration: int = Field(default=30, ge=1, le=1440)
    start_time: time = time(9)
    end_time: time = time(17)
    weekdays: list[Annotated[int, Field(ge=0, le=6)]] = Field(
        default_factory=lambda: [0, 1, 2, 3, 4], min_length=1, max_length=7
    )

    @model_validator(mode="after")
    def window(self):
        if (
            self.start_time.tzinfo
            or self.end_time.tzinfo
            or self.start_time >= self.end_time
            or (self.end - self.start).days > 31
            or len(set(self.weekdays)) != len(self.weekdays)
        ):
            raise ValueError("Tagesbeginn vor Ende, Wochentage einmal und höchstens31 Tage wählen.")
        return self


def interval(event, zone):
    return tuple(
        datetime.combine(date.fromisoformat(event[key]), time(), zone).astimezone(timezone.utc)
        if len(event[key]) == 10
        else datetime.fromisoformat(event[key]).astimezone(timezone.utc)
        for key in ("start", "end")
    )


def collect(db, body, user):
    items = []
    size = 0
    for identity in sorted(body.calendars):
        cursor = None
        while True:
            page = read_view(db, identity, body.start, body.end, cursor, user, body.timezone,fresh=True)
            size += len(json.dumps(page["items"], default=str).encode())
            if size > 8 * 1024**2 or len(items) + len(page["items"]) > 20000:
                raise HTTPException(
                    413,
                    "Zu viele Termine für eine vollständige Prüfung. Zeitraum oder Kalenderauswahl verkleinern.",
                )
            items.extend(page["items"])
            cursor = page["next"]
            if cursor is None:
                break
    zone = ZoneInfo(body.timezone)
    return sorted(
        items,
        key=lambda event: (
            interval(event, zone)[0],
            str(event["calendar_id"]),
            str(event["id"]),
            event.get("occurrence_key", event["start"]),
        ),
    )


@router.post("/search")
def search(body: Search, user=Depends(current_user)):
    with connection(user["id"]) as db:
        rows = collect(db, body, user)
    query = body.query.strip().casefold()
    rows = [
        event
        for event in rows
        if not query
        or query
        in "\n".join(
            str(event.get(key, "")) for key in ("title", "description", "location", "attendees")
        ).casefold()
    ]
    stop = body.offset + 100
    return dict(
        items=rows[body.offset : stop],
        next=stop if len(rows) > stop else None,
        total=len(rows),
        complete=True,
    )


def free_windows(events, body):
    zone = ZoneInfo(body.timezone)
    ranges = sorted(interval(event, zone) for event in events if event.get('busy') is not False)
    merged = []
    for start, end in ranges:
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    free = []
    day = body.start
    duration = timedelta(minutes=body.duration)
    while day < body.end:
        if day.weekday() in body.weekdays:
            start = datetime.combine(day, body.start_time, zone)
            end = datetime.combine(day, body.end_time, zone)
            if not datetime_exists(start) or not datetime_exists(end):
                raise HTTPException(
                    422, "Die gewählte Tageszeit existiert an einem Tag nicht. Zeitfenster anpassen."
                )
            cursor = start.astimezone(timezone.utc)
            end = end.astimezone(timezone.utc)
            for first, last in merged:
                if last <= cursor or first >= end:
                    continue
                if first - cursor >= duration:
                    free.append(
                        dict(
                            start=cursor.astimezone(zone).isoformat(),
                            end=min(first, end).astimezone(zone).isoformat(),
                        )
                    )
                cursor = max(cursor, last)
                if cursor >= end:
                    break
            if end - cursor >= duration:
                free.append(
                    dict(start=cursor.astimezone(zone).isoformat(), end=end.astimezone(zone).isoformat())
                )
        day += timedelta(days=1)
    return free


@router.post("/availability")
def availability(body: Availability, user=Depends(current_user)):
    with connection(user["id"]) as db:
        rows = collect(db, body, user)
    return dict(
        free=free_windows(rows, body), checked=body.calendars, complete=True, as_of=datetime.now(timezone.utc)
    )
