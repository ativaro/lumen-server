"""Structured RFC5545 recurrence using dateutil; no second RRULE parser."""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Annotated
from copy import deepcopy

from dateutil.rrule import DAILY, WEEKLY, MONTHLY, YEARLY, rrule
from dateutil.tz import datetime_ambiguous, datetime_exists
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator


class Recurrence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    interval: int = Field(default=1, ge=1, le=366)
    weekdays: list[Annotated[int, Field(ge=0, le=6)]] = Field(default_factory=list, max_length=7)
    count: int | None = Field(default=None, ge=1, le=10000)
    until: date | None = None

    @model_validator(mode="after")
    def valid(self):
        if (
            (self.count is not None and self.until is not None)
            or len(set(self.weekdays)) != len(self.weekdays)
            or any(day < 0 or day > 6 for day in self.weekdays)
        ):
            raise ValueError("Wochentage einmal wählen; entweder Anzahl oder Enddatum verwenden.")
        return self


def occurrence_key(value):
    try:
        return (
            value.astimezone(timezone.utc).isoformat() if isinstance(value, datetime) else value.isoformat()
        )
    except OverflowError:
        raise HTTPException(422, "Zeitpunkt außerhalb des unterstützten Kalenderbereichs.") from None


def rule_items(spec, upper):
    all_day = not isinstance(spec.start, datetime)
    zone = timezone.utc if all_day else ZoneInfo(spec.timezone)
    base = datetime.combine(spec.start, time(), zone) if all_day else spec.start.astimezone(zone)
    try:
        until = upper.astimezone(zone)
    except OverflowError:
        raise HTTPException(422, "Zeitpunkt außerhalb des unterstützten Kalenderbereichs.") from None
    if spec.recurrence.until:
        until = min(until, datetime.combine(spec.recurrence.until, time.max, zone))
    rule = rrule(
        {"daily": DAILY, "weekly": WEEKLY, "monthly": MONTHLY, "yearly": YEARLY}[spec.repeat],
        dtstart=base,
        interval=spec.recurrence.interval,
        byweekday=spec.recurrence.weekdays or None,
        until=until,
        wkst=0,
    )
    sequence = 0
    for steps, item in enumerate(rule):
        item = item.replace(microsecond=base.microsecond)
        if steps >= 100000:
            raise HTTPException(422, "Diese Serie ist für den gewählten Zeitraum zu aufwändig.")
        # dateutil accepts imaginary local times; RFC5545 excludes them from COUNT.
        if not all_day and not datetime_exists(item):
            continue
        if datetime_ambiguous(item):
            item = item.replace(fold=base.fold)
        sequence += 1
        if spec.recurrence.count is not None and sequence > spec.recurrence.count:
            break
        yield (item.date() if all_day else item), sequence


def expanded(spec, start, end, window_timezone="UTC"):
    all_day = not isinstance(spec.start, datetime)
    zone = ZoneInfo(spec.timezone)
    window_zone = ZoneInfo(window_timezone)
    lower = datetime.combine(start, time(), window_zone)
    upper = datetime.combine(end, time(), window_zone)
    if all_day:
        lower, upper = (
            datetime.combine(start, time(), timezone.utc),
            datetime.combine(end, time(), timezone.utc),
        )
    base = spec.start.astimezone(zone) if not all_day else spec.start
    finish = spec.end.astimezone(zone) if not all_day else spec.end
    duration = finish - base
    elapsed = not all_day and duration <= timedelta(0)
    if elapsed:
        duration = spec.end - spec.start
    items = [(spec.start, 1)] if spec.repeat == "none" else rule_items(spec, upper)
    for item, sequence in items:
        try:
            if spec.repeat == "none":
                ending = spec.end
            elif elapsed:
                ending = (item.astimezone(timezone.utc) + duration).astimezone(zone)
            else:
                ending = item + duration
            if not all_day and spec.repeat != "none":
                ending = ending.astimezone(timezone.utc).astimezone(zone)
        except OverflowError:
            raise HTTPException(422, "Serienende außerhalb des unterstützten Kalenderbereichs.") from None
        outside = (item >= end or ending <= start) if all_day else (item >= upper or ending <= lower)
        if outside:
            continue
        yield dict(
            start=item.isoformat(),
            end=ending.isoformat(),
            occurrence_key=occurrence_key(item),
            series_sequence=sequence,
            series_remaining=spec.recurrence.count - sequence + 1
            if spec.recurrence.count is not None
            else None,
        )


def remap_exceptions(spec, exceptions):
    if not exceptions:
        return {}
    wanted = {change["sequence"]: change for change in exceptions.values()}
    maximum = max(wanted)
    mapped = {}
    candidates = (
        [(spec.start, 1)]
        if spec.repeat == "none"
        else rule_items(spec, datetime(9998, 12, 31, tzinfo=timezone.utc))
    )
    for value, index in candidates:
        if index in wanted:
            mapped[occurrence_key(value)] = deepcopy(wanted[index])
        if index >= maximum:
            break
    if len(mapped) != len(wanted):
        raise HTTPException(
            409, "Spätere Ausnahmen passen nicht vollständig in die neue Serie. Es wurde nichts geändert."
        )
    return mapped
