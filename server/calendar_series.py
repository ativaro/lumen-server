"""Revisioned occurrence changes and atomic undo on the shared calendar contract."""

from copy import deepcopy
from datetime import date, datetime, timedelta
from hashlib import sha256
from typing import Literal
from uuid import UUID
from uuid import uuid4
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from psycopg.types.json import Jsonb

from .auth import current_user
from .calendar_recurrence import occurrence_key, rule_items, expanded, remap_exceptions
from .calendar_shared import EventBody, event_record, event_values, guard, timestamp
from .db import connection

router = APIRouter(prefix="/api/calendar/local")


class SeriesEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID
    revision: int = Field(ge=1)
    scope: Literal["one", "following"]
    occurrence: datetime | date
    action: Literal["save", "cancel", "reset", "restore"] = "save"
    event: EventBody | None = None

    @field_validator("occurrence", mode="before")
    @classmethod
    def calendar_date(cls, value):
        return EventBody.calendar_date(value)

    @model_validator(mode="after")
    def valid(self):
        if isinstance(self.occurrence, datetime) and self.occurrence.tzinfo is None:
            raise ValueError("Der ursprüngliche Termin braucht eine Zeitzone.")
        if (self.action == "save") != (self.event is not None) or (
            self.scope == "following" and self.action in ('reset','restore')
        ):
            raise ValueError("Termin und Änderungsumfang passen nicht zusammen.")
        if self.scope == "one" and self.event and self.event.repeat != "none":
            raise ValueError("Ein einzelnes Vorkommen erhält keine eigene Wiederholung.")
        return self


class SeriesUndo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    operation_id: UUID
    revision: int = Field(ge=1)


def locked(db, identity, event_id, user, allow_trashed=False):
    guard(db, identity, user, write=True)
    row = db.execute(
        "SELECT * FROM inbox_calendar_events WHERE id=%s AND calendar_id=%s FOR UPDATE", (event_id, identity)
    ).fetchone()
    if not row or (row["payload"].get("_trashed") and not allow_trashed):
        raise HTTPException(404, "Termin nicht gefunden.")
    return row


def write(db, row, payload):
    spec = EventBody.model_validate(dict(event_values(payload), id=row["id"], revision=row["revision"]))
    return db.execute(
        """UPDATE inbox_calendar_events SET payload=%s,starts_at=%s,ends_at=%s,revision=revision+1,updated=now()
                      WHERE id=%s AND calendar_id=%s AND revision=%s RETURNING *""",
        (
            Jsonb(payload),
            timestamp(spec.start),
            timestamp(spec.end),
            row["id"],
            row["calendar_id"],
            row["revision"],
        ),
    ).fetchone()


def result(db, row, user, following_id=None):
    following = (
        db.execute(
            "SELECT * FROM inbox_calendar_events WHERE id=%s AND calendar_id=%s",
            (following_id, row["calendar_id"]),
        ).fetchone()
        if following_id
        else None
    )
    return dict(event=event_record(row, user), following=event_record(following, user) if following else None)


@router.patch("/{identity}/events/{event_id}/occurrence")
def edit_occurrence(identity: UUID, event_id: UUID, body: SeriesEdit, user=Depends(current_user)):
    digest = sha256(body.model_dump_json().encode()).hexdigest()
    with connection(user["id"]) as db:
        row = locked(db, identity, event_id, user)
        last = row["payload"].get("_change", {})
        if last.get("operation_id") == str(body.operation_id):
            if (
                last.get("request_hash") == digest
                and last.get("actor_id") == str(user["id"])
                and last["revision"] == row["revision"]
            ):
                return result(db, row, user, last.get("following_id"))
            raise HTTPException(409, "Dieser Änderungsauftrag wurde bereits anders verwendet.")
        if row["revision"] != body.revision:
            raise HTTPException(409, "Die Serie wurde inzwischen geändert.")
        spec = EventBody.model_validate(
            dict(event_values(row["payload"]), id=row["id"], revision=row["revision"])
        )
        if (
            spec.repeat == "none"
            or row["payload"].get("_closed")
            or type(spec.start) is not type(body.occurrence)
        ):
            raise HTTPException(404, "Dieses Serienvorkommen ist nicht verfügbar.")
        key = occurrence_key(body.occurrence)
        try:
            upper = timestamp(body.occurrence) + timedelta(seconds=1)
        except OverflowError:
            raise HTTPException(422, "Zeitpunkt außerhalb des unterstützten Kalenderbereichs.") from None
        sequence = next(
            (index for value, index in rule_items(spec, upper) if occurrence_key(value) == key),
            None,
        )
        if sequence is None:
            raise HTTPException(404, "Dieses Serienvorkommen ist nicht verfügbar.")
        previous = {
            key: value for key, value in deepcopy(row["payload"]).items() if key not in ("_change", "_undo")
        }
        payload = deepcopy(previous)
        exceptions = payload.setdefault("_exceptions", {})
        values = body.event.model_dump(mode="json", exclude={"id", "revision"}) if body.event else None
        if body.event:
            if body.scope == "one" and body.event.id != event_id:
                raise HTTPException(422, "Die Ausnahme gehört zur ursprünglichen Termin-ID.")
            if row["creator_id"] != user["id"]:
                if body.event.source_id:
                    raise HTTPException(403, "Die private Originalquelle bleibt beim Ersteller.")
                values["source_id"] = row["payload"].get("source_id") if body.scope == "one" else None
            elif body.event.source_id:
                from .inbox_messages import reference

                reference(db, body.event.source_id, user)
        following = None
        if body.scope == "one":
            if body.action == "reset":
                exceptions.pop(key, None)
            elif body.action=='restore':
                if not exceptions.get(key,{}).get('cancelled'):
                    raise HTTPException(409,'Dieses Vorkommen liegt nicht mehr im Papierkorb.')
                if exceptions[key].get('event'):
                    exceptions[key].pop('cancelled')
                else:
                    exceptions.pop(key)
            else:
                if body.action == "cancel":
                    exceptions[key] = {**exceptions.get(key, {}), "sequence": sequence, "cancelled": True}
                else:
                    exceptions[key] = dict(sequence=sequence, event=values)
            if len(exceptions) > 200:
                raise HTTPException(422, "Höchstens 200 einzelne Ausnahmen pro Serie.")
        else:
            future = {key: change for key, change in exceptions.items() if change["sequence"] >= sequence}
            payload["_exceptions"] = {
                key: change for key, change in exceptions.items() if change["sequence"] < sequence
            }
            if sequence == 1:
                payload["_closed"] = True
            else:
                payload["recurrence"] = {
                    **spec.recurrence.model_dump(mode="json"),
                    "count": sequence - 1,
                    "until": None,
                }
            new = body.event
            if body.action == "cancel":
                first = (
                    body.occurrence.astimezone(ZoneInfo(spec.timezone)).date()
                    if isinstance(body.occurrence, datetime)
                    else body.occurrence
                )
                try:
                    last = first + timedelta(days=1)
                except OverflowError:
                    raise HTTPException(
                        422, "Zeitpunkt außerhalb des unterstützten Kalenderbereichs."
                    ) from None
                instance = next(
                    value
                    for value in expanded(spec, first, last, spec.timezone)
                    if value["occurrence_key"] == key
                )
                rule = spec.recurrence.model_dump(mode="json")
                if rule["count"] is not None:
                    rule["count"] -= sequence - 1
                new = EventBody.model_validate(
                    {
                        **spec.model_dump(mode="json"),
                        "id": uuid4(),
                        "start": instance["start"],
                        "end": instance["end"],
                        "recurrence": rule,
                    }
                )
            if new:
                if new.id == event_id:
                    raise HTTPException(422, "Die Folgeserie benötigt eine eigene Termin-ID.")
                relative = {
                    key: {**change, "sequence": change["sequence"] - sequence + 1}
                    for key, change in future.items()
                }
                mapped = remap_exceptions(new, relative)
                if row["creator_id"] != user["id"]:
                    for change in mapped.values():
                        if "event" in change:
                            change["event"]["source_id"] = None
                values = new.model_dump(mode="json", exclude={"id", "revision"})
                if row["creator_id"] != user["id"]:
                    values["source_id"] = None
                values.update(_exceptions=mapped, _series_parent=str(event_id))
                if body.action == "cancel":
                    values["_trashed"] = True
                following = db.execute(
                    """INSERT INTO inbox_calendar_events(id,calendar_id,creator_id,payload,starts_at,ends_at)
                                      VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING *""",
                    (new.id, identity, user["id"], Jsonb(values), timestamp(new.start), timestamp(new.end)),
                ).fetchone()
                if not following:
                    raise HTTPException(409, "Die Kennung der Folgeserie wird bereits verwendet.")
        payload["_change"] = dict(
            operation_id=str(body.operation_id),
            actor_id=str(user["id"]),
            request_hash=digest,
            revision=row["revision"] + 1,
            before=previous,
            following_id=str(following["id"]) if following else None,
            following_revision=following["revision"] if following else None,
        )
        return result(db, write(db, row, payload), user, following["id"] if following else None)


@router.post("/{identity}/events/{event_id}/undo")
def undo_occurrence(identity: UUID, event_id: UUID, body: SeriesUndo, user=Depends(current_user)):
    with connection(user["id"]) as db:
        row = locked(db, identity, event_id, user)
        receipt = row["payload"].get("_undo", {})
        if (
            receipt.get("operation_id") == str(body.operation_id)
            and receipt.get("actor_id") == str(user["id"])
            and row["revision"] == receipt.get("revision") == body.revision + 1
        ):
            return result(db, row, user)
        change = row["payload"].get("_change", {})
        if (
            change.get("operation_id") != str(body.operation_id)
            or row["revision"] != body.revision
            or change.get("revision") != body.revision
        ):
            raise HTTPException(
                409, "Diese Änderung kann nach einer weiteren Bearbeitung nicht zurückgenommen werden."
            )
        if change["actor_id"] != str(user["id"]):
            raise HTTPException(403, "Nur eigene letzte Änderungen zurücknehmen.")
        if change.get("following_id"):
            following = locked(db, identity, UUID(change["following_id"]), user, allow_trashed=True)
            if following["revision"] != change["following_revision"]:
                raise HTTPException(
                    409, "Die Folgeserie wurde inzwischen bearbeitet. Es wurde nichts geändert."
                )
            if not following["payload"].get("_trashed"):
                write(db, following, {**following["payload"], "_trashed": True})
        payload = deepcopy(change["before"])
        payload["_undo"] = dict(
            operation_id=str(body.operation_id), actor_id=str(user["id"]), revision=body.revision + 1
        )
        return result(db, write(db, row, payload), user)
