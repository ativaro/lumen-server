"""Explicit iTIP import and reviewable mail drafts; no automatic invitation sends."""

from datetime import date, datetime, timedelta, timezone
from io import BytesIO
from typing import Literal
from uuid import UUID, uuid4, uuid5
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException
from icalendar import Calendar, Event, vCalAddress
from pydantic import BaseModel, ConfigDict, Field
from psycopg.types.json import Jsonb

from .auth import current_user
from .db import connection
from .inbox import email_address, owned
from .calendar_shared import EventBody, guard, event_record, save_event

router = APIRouter(prefix="/api/calendar")


class Document(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ics: str = Field(min_length=1, max_length=262144)


class Import(Document):
    id: UUID
    revision: int = Field(default=0, ge=0)


class Invitation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    account_id: UUID
    revision: int = Field(ge=1)
    method: Literal["REQUEST", "REPLY", "CANCEL"] = "REQUEST"
    status: Literal["ACCEPTED", "TENTATIVE", "DECLINED"] = "ACCEPTED"


def address(value):
    text = str(value or "")
    if text.lower().startswith("mailto:"):
        text = text[7:]
    return email_address(text)


def parse(raw):
    try:
        doc = Calendar.from_ical(raw)
        entries = doc.walk("VEVENT")
        if len(entries) != 1 or len(doc.walk()) > 12:
            raise ValueError("Import one event at a time")
        event = entries[0]
        method = str(doc.get("METHOD", "PUBLISH")).upper()
        if method == "REPLY":
            uid = str(event.get("UID", ""))
            people = event.get("ATTENDEE", [])
            people = people if isinstance(people, list) else [people]
            if (
                not uid
                or len(uid) > 1000
                or any(ord(c) < 32 for c in uid)
                or len(people) != 1
                or any(key in event for key in ("RECURRENCE-ID", "RRULE"))
            ):
                raise ValueError("An explicit single attendee response is required")
            status = str(people[0].params.get("PARTSTAT", ""))
            if status not in ("ACCEPTED", "DECLINED", "TENTATIVE"):
                raise ValueError("Unsupported response")
            return None, dict(
                uid=uid,
                organizer=address(event["ORGANIZER"]),
                sequence=int(event.get("SEQUENCE", 0)),
                method=method,
                ics=raw,
                response=dict(email=address(people[0]), status=status),
            )
        if any(key in event for key in ("RECURRENCE-ID", "EXRULE", "RDATE", "EXDATE")):
            raise ValueError("Complex recurrence must retain its original calendar")
        start = event.decoded("DTSTART")
        end = (
            event.decoded("DTEND")
            if "DTEND" in event
            else start + event.decoded("DURATION")
            if "DURATION" in event
            else start + timedelta(days=1)
            if type(start) is date
            else None
        )
        if end is None:
            raise ValueError("An end time is required")
        rule = event.get("RRULE", {})
        if set(rule) - {"FREQ", "INTERVAL", "BYDAY", "COUNT", "UNTIL"}:
            raise ValueError("Unsupported recurrence rule")
        frequency = str(rule.get("FREQ", ["none"])[0]).lower()
        weekdays = [str(value) for value in rule.get("BYDAY", [])]
        days = ["MO", "TU", "WE", "TH", "FR", "SA", "SU"]
        until = rule.get("UNTIL", [None])[0]
        zone = str(getattr(start.tzinfo, "key", "") or "UTC") if isinstance(start, datetime) else "UTC"
        if until is not None and isinstance(until, datetime):
            # The local model has date-inclusive UNTIL; only lossless end-of-day imports fit.
            local = until.astimezone(ZoneInfo(zone))
            if local.time().replace(tzinfo=None) < datetime.max.time().replace(microsecond=0):
                raise ValueError("UNTIL would lose its time component")
            until = local.date()
        body = EventBody(
            id=uuid4(),
            title=str(event.get("SUMMARY", "Termin")),
            start=start,
            end=end,
            description=str(event.get("DESCRIPTION", "")),
            location=str(event.get("LOCATION", "")),
            repeat=frequency,
            timezone=zone,
            attendees=[
                address(value)
                for value in (
                    event.get("ATTENDEE", [])
                    if isinstance(event.get("ATTENDEE", []), list)
                    else [event["ATTENDEE"]]
                )
            ],
            recurrence=dict(
                interval=int(rule.get("INTERVAL", [1])[0]),
                weekdays=[days.index(value) for value in weekdays],
                count=rule.get("COUNT", [None])[0],
                until=until,
            ),
        )
        uid = str(event.get("UID", ""))
        method = str(doc.get("METHOD", "PUBLISH")).upper()
        sequence = int(event.get("SEQUENCE", 0))
        if (
            not uid
            or len(uid) > 1000
            or any(ord(c) < 32 for c in uid)
            or sequence < 0
            or method not in ("REQUEST", "PUBLISH", "CANCEL")
        ):
            raise ValueError("Invalid scheduling document")
        organizer = address(event["ORGANIZER"]) if "ORGANIZER" in event else None
        if method in ("REQUEST", "CANCEL") and not organizer:
            raise ValueError("An organizer is required")
        return body, dict(uid=uid, organizer=organizer, sequence=sequence, method=method, ics=raw)
    except (ValueError, TypeError, KeyError, OverflowError, AttributeError):
        raise HTTPException(
            422,
            "Diese ICS-Datei kann nicht verlustfrei übernommen werden. Einzelnen Termin mit unterstützter Wiederholung wählen; das Original bleibt erhalten.",
        ) from None


@router.post("/invitations/preview")
def preview(body: Document, user=Depends(current_user)):
    event, meta = parse(body.ics)
    return dict(
        event=event.model_dump(mode="json") if event else None,
        **{key: value for key, value in meta.items() if key != "ics"},
    )


@router.post("/local/{identity}/invitations")
def import_event(identity: UUID, body: Import, user=Depends(current_user)):
    event, meta = parse(body.ics)
    if event:
        event.id, event.revision = body.id, max(1, body.revision)
    with connection(user["id"]) as db:
        guard(db, identity, user, write=True)
        old = db.execute(
            "SELECT * FROM inbox_calendar_events WHERE calendar_id=%s AND id=%s FOR UPDATE",
            (identity, body.id),
        ).fetchone()
        if meta["method"] == "REPLY":
            if not old or old["creator_id"] != user["id"] or old["payload"].get("_trashed"):
                raise HTTPException(404, "Den ursprünglichen eigenen Termin zum Zuordnen öffnen.")
            payload = old["payload"]
            original = payload.get("_invitation", {})
            person = meta["response"]["email"].lower()
            responses = payload.get("_responses", {})
            if responses.get(person, {}).get("ics") == body.ics:
                return event_record(old, user)
            if (
                old["revision"] != body.revision
                or meta["uid"] != (original.get("uid") or str(body.id) + "@lumen.invalid")
                or meta["organizer"] != (original.get("organizer") or payload.get("_organizer"))
                or meta["sequence"] != payload.get("_sequence", original.get("sequence", 0))
                or person not in {value.lower() for value in payload.get("attendees", [])}
            ):
                raise HTTPException(409, "Antwort passt nicht zu Teilnehmenden, UID oder Einladungsstand.")
            payload["_responses"] = {**responses, person: meta}
            row = db.execute(
                "UPDATE inbox_calendar_events SET payload=%s,revision=revision+1,updated=now() WHERE id=%s RETURNING *",
                (Jsonb(payload), body.id),
            ).fetchone()
            return event_record(row, user)
        if old and old["payload"].get("_invitation", {}).get("ics") == body.ics:
            return event_record(old, user)
        if old:
            original = old["payload"].get("_invitation", {})
            if (
                old["creator_id"] != user["id"]
                or old["revision"] != body.revision
                or original.get("uid") != meta["uid"]
                or original.get("organizer") != meta["organizer"]
                or meta["sequence"] <= original.get("sequence", -1)
            ):
                raise HTTPException(
                    409,
                    "UID, Absender oder Terminstand passen nicht zur Einladung. Es wurde nichts geändert.",
                )
            if old["payload"].get("_exceptions"):
                raise HTTPException(
                    409, "Eigene Serienausnahmen zuerst prüfen; keine automatische Übernahme."
                )
        elif body.revision or meta["method"] == "CANCEL":
            raise HTTPException(409, "Die ursprüngliche Einladung fehlt.")
        if (
            not old
            and db.execute(
                "SELECT 1 FROM inbox_calendar_events WHERE calendar_id=%s AND payload->'_invitation'->>'uid'=%s",
                (identity, meta["uid"]),
            ).fetchone()
        ):
            raise HTTPException(
                409, "Diese Einladung ist bereits vorhanden. Den bestehenden Termin zum Aktualisieren wählen."
            )
        save_event(db, identity, event, user, bool(old))
        payload = db.execute("SELECT payload FROM inbox_calendar_events WHERE id=%s", (body.id,)).fetchone()[
            "payload"
        ]
        payload["_invitation"] = meta
        if meta["method"] == "CANCEL":
            payload["_trashed"] = True
        row = db.execute(
            "UPDATE inbox_calendar_events SET payload=%s WHERE id=%s RETURNING *", (Jsonb(payload), body.id)
        ).fetchone()
        return event_record(row, user)


def component(payload, uid, sequence, stamp, organizer, attendees, *, status=None):
    spec = EventBody.model_validate(
        dict({key: value for key, value in payload.items() if not key.startswith("_")}, id=uuid4())
    )
    start, end = spec.start, spec.end
    if isinstance(start, datetime):
        zone = ZoneInfo(spec.timezone) if spec.repeat != "none" else timezone.utc
        start, end = start.astimezone(zone), end.astimezone(zone)
    if start.year < 1900 or end.year >= 2100 or spec.recurrence.until and spec.recurrence.until.year >= 2100:
        raise HTTPException(422, "Einladungen unterstützen den Zeitraum 1900–2099.")
    item = Event()
    for key, value in [
        ("uid", uid),
        ("sequence", sequence),
        ("dtstamp", stamp),
        ("dtstart", start),
        ("dtend", end),
        ("summary", spec.title),
        ("description", spec.description),
        ("location", spec.location),
    ]:
        item.add(key, value)
    item.add("organizer", vCalAddress("mailto:" + organizer))
    for email in attendees:
        person = vCalAddress("mailto:" + email)
        person.params["PARTSTAT"] = status or "NEEDS-ACTION"
        if not status:
            person.params["RSVP"] = "TRUE"
        item.add("attendee", person)
    if spec.repeat != "none":
        rule = dict(freq=spec.repeat.upper(), interval=spec.recurrence.interval)
        if spec.recurrence.count:
            rule["count"] = spec.recurrence.count
        if spec.recurrence.until:
            rule["until"] = (
                datetime.combine(
                    spec.recurrence.until, datetime.max.time().replace(microsecond=0), ZoneInfo(spec.timezone)
                ).astimezone(timezone.utc)
                if isinstance(spec.start, datetime)
                else spec.recurrence.until
            )
        if spec.recurrence.weekdays:
            rule["byday"] = [
                ["MO", "TU", "WE", "TH", "FR", "SA", "SU"][day] for day in spec.recurrence.weekdays
            ]
        item.add("rrule", rule)
    return item


def check_draft(db, row, user):
    ref = row["details"].get("calendar")
    if not ref:
        return
    guard(db, UUID(ref["calendar"]), user, write=True)
    event = db.execute(
        "SELECT * FROM inbox_calendar_events WHERE id=%s AND calendar_id=%s",
        (UUID(ref["event"]), UUID(ref["calendar"])),
    ).fetchone()
    if (
        not event
        or event["creator_id"] != user["id"]
        or event["revision"] != ref["revision"]
        or (event["payload"].get("_trashed") and ref["method"] != "CANCEL")
    ):
        raise HTTPException(409, "Termin oder Kalenderfreigabe geändert. Einladung bitte neu vorbereiten.")
    if ref["attachment"] not in {item["id"] for item in row["details"].get("attachments", [])}:
        raise HTTPException(409, "Der Kalenderanhang fehlt. Einladung bitte neu vorbereiten.")


@router.post("/local/{identity}/events/{event_id}/invitation")
def draft_invitation(identity: UUID, event_id: UUID, body: Invitation, user=Depends(current_user)):
    from .inbox_drafts import Draft, save, public
    from .inbox_attachments import save_upload, check_upload

    binding = dict(
        calendar=str(identity),
        event=str(event_id),
        revision=body.revision,
        method=body.method,
        status=body.status,
        attachment=str(uuid5(body.id, "calendar.ics")),
    )
    with connection(user["id"]) as db:
        guard(db, identity, user, write=True)
        row = db.execute(
            "SELECT * FROM inbox_calendar_events WHERE id=%s AND calendar_id=%s FOR UPDATE",
            (event_id, identity),
        ).fetchone()
        account = owned(db, body.account_id, user)
        if not row or row["creator_id"] != user["id"]:
            raise HTTPException(403, "Einladungen aus deinen eigenen Terminen vorbereiten.")
        if (
            row["revision"] != body.revision
            or row["payload"].get("_closed")
            or row["payload"].get("_trashed")
            and body.method != "CANCEL"
        ):
            raise HTTPException(409, "Termin geändert. Bitte neu laden.")
        meta = row["payload"].get("_invitation", {})
        organizer = meta.get("organizer") or row["payload"].get("_organizer") or account["address"]
        if body.method == "REPLY":
            if not meta.get("organizer") or account["address"].lower() not in {
                email.lower() for email in row["payload"].get("attendees", [])
            }:
                raise HTTPException(
                    422, "Eine Antwort benötigt eine ursprüngliche Einladung an dieses Mailkonto."
                )
            recipients, attendees = [organizer], [account["address"]]
        else:
            if organizer.lower() != account["address"].lower():
                raise HTTPException(422, "Die Einladung muss vom ursprünglichen Organisator gesendet werden.")
            recipients = attendees = row["payload"].get("attendees", [])
            if not recipients:
                raise HTTPException(422, "Zuerst Teilnehmende ergänzen und den Termin speichern.")
        if not row["payload"].get("_organizer") and not meta:
            db.execute(
                "UPDATE inbox_calendar_events SET payload=payload||%s WHERE id=%s",
                (Jsonb({"_organizer": organizer}), event_id),
            )
        if body.method != "REPLY":
            db.execute(
                "UPDATE inbox_calendar_events SET payload=payload||%s WHERE id=%s",
                (Jsonb({"_sequence": max(meta.get("sequence", 0), row["revision"] - 1)}), event_id),
            )
        old = db.execute("SELECT * FROM mail_drafts WHERE id=%s", (body.id,)).fetchone()
        if old and (old["details"].get("calendar") != binding or old["account_id"] != body.account_id):
            raise HTTPException(409, "Diese Entwurfskennung gehört zu einer anderen Einladung.")
        if old and any(item["id"] == binding["attachment"] for item in old["details"].get("attachments", [])):
            return public(old)
        document = Calendar()
        document.add("version", "2.0")
        document.add("prodid", "-//Lumen//Calendar//DE")
        document.add("method", body.method)
        item = component(
            row["payload"],
            meta.get("uid") or str(event_id) + "@lumen.invalid",
            max(meta.get("sequence", 0), row["revision"] - 1),
            row["updated"],
            organizer,
            attendees,
            status=body.status if body.method == "REPLY" else None,
        )
        if body.method == "CANCEL":
            item.add("status", "CANCELLED")
        # Exceptions stay in the same UID family; no lossy export of the base rule alone.
        for key, change in row["payload"].get("_exceptions", {}).items():
            if change.get("cancelled"):
                item.add("exdate", date.fromisoformat(key) if len(key) == 10 else datetime.fromisoformat(key))
            else:
                exception = component(
                    change["event"],
                    str(item["UID"]),
                    int(item["SEQUENCE"]),
                    row["updated"],
                    organizer,
                    attendees,
                    status=body.status if body.method == "REPLY" else None,
                )
                exception.add(
                    "recurrence-id",
                    date.fromisoformat(key) if len(key) == 10 else datetime.fromisoformat(key),
                )
                document.add_component(exception)
        document.add_component(item)
        document.add_missing_timezones(first_date=date(1900, 1, 1), last_date=date(2100, 1, 1))
        raw = document.to_ical()
    if old:
        draft = public(old)
    else:
        draft = save(
            Draft(
                id=body.id,
                account_id=body.account_id,
                recipients=recipients,
                subject=(
                    (
                        "Antwort: "
                        if body.method == "REPLY"
                        else "Absage: "
                        if body.method == "CANCEL"
                        else "Einladung: "
                    )
                    + row["payload"]["title"]
                )[:200],
                body=row["payload"]["title"]
                + "\n"
                + str(row["payload"]["start"])
                + " – "
                + str(row["payload"]["end"])
                + "\n"
                + row["payload"].get("location", "")
                + "\n\n"
                + row["payload"].get("description", ""),
            ),
            user,
            calendar=binding,
        )
    check_upload(body.id, UUID(binding["attachment"]), "einladung.ics", draft["revision"], len(raw), user)
    draft = save_upload(
        body.id, UUID(binding["attachment"]), "einladung.ics", BytesIO(raw), draft["revision"], user
    )
    with connection(user["id"]) as db:
        stored = db.execute("SELECT * FROM mail_drafts WHERE id=%s", (body.id,)).fetchone()
        check_draft(db, stored, user)
    return draft
