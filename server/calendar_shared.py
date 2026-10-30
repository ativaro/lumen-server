"""Lumen calendars: explicit invitations and revocable per-calendar roles."""

from datetime import date, datetime, time, timezone, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from psycopg.types.json import Jsonb

from .auth import current_user
from .calendar_recurrence import Recurrence, expanded, remap_exceptions
from .db import connection
from .inbox import task_lock, email_address

router = APIRouter(prefix="/api/calendar/local")


class CalendarBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    title: str = Field(min_length=1, max_length=100)

    @field_validator("title")
    @classmethod
    def title_text(cls, text):
        if not text.strip() or "\0" in text:
            raise ValueError("Kalendername erforderlich.")
        return text.strip()


class CalendarEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(ge=1)
    title: str = Field(min_length=1, max_length=100)
    archived: bool = False

    @field_validator("title")
    @classmethod
    def title_text(cls, text):
        return CalendarBody.title_text(text)


class EventBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    revision: int = Field(default=1, ge=1)
    title: str = Field(min_length=1, max_length=200)
    start: datetime | date
    end: datetime | date
    description: str = Field(default="", max_length=12000)
    location: str = Field(default="", max_length=500)
    source_id: UUID | None = None
    repeat: Literal["none", "daily", "weekly", "monthly", "yearly"] = "none"
    recurrence: Recurrence = Field(default_factory=Recurrence)
    timezone: str = Field(default="UTC",max_length=100)
    reminder_minutes: int = Field(default=0,ge=0,le=43200)
    attendees: list[str] = Field(default_factory=list, max_length=100)
    local_time: bool = Field(default=False,exclude=True)

    @model_validator(mode='before')
    @classmethod
    def resolve_wall_time(cls,values):
        if isinstance(values,dict) and values.get('local_time') is True:
            from dateutil.tz import datetime_exists
            values=dict(values)
            try:
                if not isinstance(values.get('timezone','UTC'),str):
                    raise ValueError('Ungültige Zeitzone.')
                zone=ZoneInfo(values.get('timezone','UTC'))
            except (ZoneInfoNotFoundError,ValueError):
                raise ValueError('Ungültige Zeitzone.') from None
            for key in ('start','end'):
                value=values.get(key)
                if isinstance(value,str) and len(value)>10:
                    value=datetime.fromisoformat(value)
                if isinstance(value,datetime) and value.tzinfo is None:
                    value=value.replace(tzinfo=zone,fold=0)
                    if not datetime_exists(value):
                        raise ValueError('Diese lokale Uhrzeit existiert wegen der Zeitumstellung nicht.')
                    values[key]=value
        return values

    @field_validator("start", "end", mode="before")
    @classmethod
    def calendar_date(cls, value):
        if isinstance(value, str) and len(value) == 10:
            return date.fromisoformat(value)
        return value

    @model_validator(mode="after")
    def valid(self):
        self.title = self.title.strip()
        if not self.title or "\0" in self.title + self.description + self.location:
            raise ValueError("Ungültiger Termininhalt.")
        if type(self.start) is not type(self.end):
            raise ValueError("Das Ende muss nach dem Beginn liegen.")
        if isinstance(self.start, datetime) and (self.start.tzinfo is None or self.end.tzinfo is None):
            raise ValueError("Zeitzone erforderlich.")
        if self.end <= self.start:
            raise ValueError("Das Ende muss nach dem Beginn liegen.")
        try:
            ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("Ungültige Zeitzone.") from None
        for address in self.attendees:
            email_address(address)
        if self.repeat != "none" and (self.start.year < 1900 or self.end - self.start > timedelta(days=366)):
            raise ValueError("Serientermine beginnen ab 1900 und dauern höchstens ein Jahr.")
        if self.recurrence.weekdays and self.repeat!="weekly":
            raise ValueError("Wochentage gehören zu einer wöchentlichen Wiederholung.")
        if self.repeat=="none" and self.recurrence!=Recurrence():
            raise ValueError("Wiederholungsregeln benötigen eine Wiederholung.")
        try:
            beginning=self.start.astimezone(ZoneInfo(self.timezone)).date() if isinstance(self.start,datetime) else self.start
        except OverflowError:
            raise ValueError('Zeitpunkt außerhalb des unterstützten Kalenderbereichs.') from None
        if self.recurrence.until and self.recurrence.until<beginning:
            raise ValueError("Das Serienende liegt vor dem ersten Termin.")
        return self


class ShareBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    email: str = Field(min_length=3, max_length=254)
    role: Literal["reader", "editor"] = "reader"
    revision: int = Field(ge=1)


class ShareEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["reader", "editor"]
    revision: int = Field(ge=1)


class Membership(BaseModel):
    model_config = ConfigDict(extra="forbid")
    grant_id: UUID
    action: Literal["accept", "decline", "leave"]


def guard(db, identity, user, *, owner=False, write=False, membership=False, allow_archived=False):
    task_lock(db, user)
    if (owner or membership) and user.get("task_id"):
        raise HTTPException(403, "Kalenderfreigaben nur persönlich verwalten.")
    exclusive = owner or membership
    fn = "pg_advisory_xact_lock" if exclusive else "pg_advisory_xact_lock_shared"
    db.execute("SELECT " + fn + "(hashtextextended(%s,0))", ("shared-calendar:" + str(identity),))
    row = db.execute(
        "SELECT *,lumen_calendar_role(id) AS role FROM inbox_calendars WHERE id=%s", (identity,)
    ).fetchone()
    if row and row["owner_id"] == user["id"]:
        row["role"] = "owner"
    if not row or (row["archived"] and not allow_archived):
        raise HTTPException(404, "Kalender nicht verfügbar.")
    if owner and row["role"] != "owner":
        raise HTTPException(403, "Nur der Eigentümer kann diesen Kalender verwalten.")
    if not membership and row["role"] == "invited":
        raise HTTPException(403, "Bitte die Kalendereinladung zuerst annehmen.")
    if write and row["role"] not in ("owner", "editor"):
        raise HTTPException(403, "Dieser Kalender ist nur zum Ansehen freigegeben.")
    return row


def calendar_record(row):
    return {k: row[k] for k in ("id", "owner_id", "title", "revision", "archived", "created", "updated")}


def event_record(row, user):
    payload = event_values(row['payload'])
    payload['can_invite']=row['creator_id']==user['id']
    if row['payload'].get('_responses'):
        payload['responses']=[dict(email=email,status=value['response']['status']) for email,value in row['payload']['_responses'].items()]
    if row['payload'].get('_invitation'):
        payload['invitation']={key:row['payload']['_invitation'].get(key) for key in ('uid','organizer','sequence','method')}
    if row['payload'].get('_series_parent'):
        payload['series_parent']=row['payload']['_series_parent']
    if row['payload'].get('_trashed'):
        payload['trashed']=True
    if row['payload'].get('_closed'):
        payload['series_closed']=True
    if row["creator_id"] != user["id"]:
        payload.pop("source_id", None)
    return dict(payload, **{k: row[k] for k in ("id", "calendar_id", "revision", "created", "updated")})


def event_values(payload):
    return {key:value for key,value in payload.items() if not key.startswith('_')}


def timestamp(value):
    return value if isinstance(value, datetime) else datetime.combine(value, time(), timezone.utc)


@router.get("")
def calendars(include_archived: bool = False, user=Depends(current_user)):
    with connection(user["id"]) as db:
        task_lock(db, user)
        rows = db.execute(
            "SELECT *,lumen_calendar_role(id) AS role FROM inbox_calendars WHERE NOT archived OR (%s AND owner_id=lumen_uid()) ORDER BY created,id",
            (include_archived,),
        ).fetchall()
        invitations = {
            r["calendar_id"]: r
            for r in db.execute(
                "SELECT id,calendar_id,role FROM inbox_calendar_members WHERE recipient_id=%s", (user["id"],)
            ).fetchall()
        }
    with connection() as lookup:
        names = {
            r["id"]: r["name"]
            for r in lookup.execute(
                "SELECT id,name FROM users WHERE id=ANY(%s::uuid[])", (list({r["owner_id"] for r in rows}),)
            ).fetchall()
        }
    return [
        dict(
            calendar_record(r),
            role="owner" if r["owner_id"] == user["id"] else r["role"],
            owner_name=names.get(r["owner_id"], ""),
            grant_id=invitations.get(r["id"], {}).get("id"),
            invited_role=invitations.get(r["id"], {}).get("role"),
        )
        for r in rows
    ]


@router.post("")
def create(body: CalendarBody, user=Depends(current_user)):
    with connection(user["id"]) as db:
        task_lock(db, user)
        old = db.execute("SELECT * FROM inbox_calendars WHERE id=%s", (body.id,)).fetchone()
        if old:
            if old["owner_id"] != user["id"] or old["title"] != body.title or old["archived"]:
                raise HTTPException(409, "Diese Kalenderkennung wird bereits verwendet.")
            return dict(calendar_record(old), role="owner")
        row = db.execute(
            "INSERT INTO inbox_calendars(id,owner_id,title) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING RETURNING *",
            (body.id, user["id"], body.title),
        ).fetchone()
        if not row:
            raise HTTPException(409, "Diese Kalenderkennung wird bereits verwendet.")
        return dict(calendar_record(row), role="owner")


@router.put("/{identity}")
def edit(identity: UUID, body: CalendarEdit, user=Depends(current_user)):
    with connection(user["id"]) as db:
        row = guard(db, identity, user, owner=True, allow_archived=True)
        if row["revision"] != body.revision:
            raise HTTPException(409, "Kalender inzwischen geändert. Bitte neu laden.")
        result = db.execute(
            "UPDATE inbox_calendars SET title=%s,archived=%s,revision=revision+1,updated=now() WHERE id=%s RETURNING *",
            (body.title, body.archived, identity),
        ).fetchone()
        return calendar_record(result)


def occurrences(row, user, start, end, window_timezone="UTC"):
    if row['payload'].get('_closed') or row['payload'].get('_trashed'):
        return []
    event=event_record(row,user)
    spec=EventBody.model_validate(dict(event_values(row['payload']),id=row["id"],revision=row["revision"]))
    exceptions=row['payload'].get('_exceptions',{})
    seen=set()
    result=[]
    series=dict(series_start=event['start'],series_end=event['end']) if spec.repeat!='none' else {}
    def exceptional(key,change):
        if change.get('cancelled'):
            return
        replacement=EventBody.model_validate(dict(change['event'],id=row['id'],revision=row['revision']))
        public=event_record(dict(row,payload=change['event']),user)
        for instance in expanded(replacement,start,end,window_timezone):
            result.append(dict(public,**{**instance,'occurrence_key':key,'series_sequence':change['sequence'],
                'series_remaining':spec.recurrence.count-change['sequence']+1 if spec.recurrence.count else None},
                **series,repeat=spec.repeat,recurrence=spec.recurrence.model_dump(mode='json'),is_exception=True))
    for instance in expanded(spec,start,end,window_timezone):
        key=instance['occurrence_key']
        seen.add(key)
        if key in exceptions:
            exceptional(key,exceptions[key])
        else:
            result.append(dict(event,**instance,**series,is_exception=False))
    for key,change in exceptions.items():
        if key not in seen:
            exceptional(key,change)
    return sorted(result,key=lambda event:event['start'])


@router.post("/{identity}/proposals")
def propose_event(identity: UUID, body: EventBody, user=Depends(current_user)):
    return prepare_event(identity,body,user)


class EventChange(BaseModel):
    model_config=ConfigDict(extra='forbid')
    request_id: UUID
    event: EventBody
    whole_series: bool = False


@router.post('/{identity}/events/{event_id}/proposals')
def propose_change(identity: UUID,event_id: UUID,body: EventChange,user=Depends(current_user)):
    if body.event.id!=event_id:
        raise HTTPException(422,'Die Zielkennung stimmt nicht zum Termin.')
    return prepare_event(identity,body.event,user,target=event_id,operation=body.request_id,whole_series=body.whole_series)


def prepare_event(identity,body,user,*,target=None,operation=None,whole_series=False):
    import hashlib
    from .calendar import public_proposal
    from .content import personal_owner

    digest = hashlib.sha256((str(identity) + (str(target)+str(whole_series) if target else "") + body.model_dump_json()).encode()).hexdigest()
    operation=operation or body.id
    with connection(user["id"]) as db:
        guard(db, identity, user, write=True)
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("calendar:" + str(user["id"]),))
        old = db.execute("SELECT * FROM calendar_proposals WHERE id=%s", (operation,)).fetchone()
        if old:
            if old["request_hash"] != digest:
                raise HTTPException(409, "Diese Vorschlagskennung wurde bereits anders verwendet.")
            return public_proposal(old)
        if (
            db.execute(
                "SELECT count(*) n FROM calendar_proposals WHERE created>now()-interval '1 day'"
            ).fetchone()["n"]
            >= 100
        ):
            raise HTTPException(429, "Maximal 100 Terminvorschläge pro Tag.")
        before=None
        if target:
            current=db.execute("SELECT * FROM inbox_calendar_events WHERE id=%s AND calendar_id=%s FOR UPDATE",(target,identity)).fetchone()
            if not current or current['payload'].get('_trashed'):
                raise HTTPException(404,'Termin nicht gefunden.')
            if current['revision']!=body.revision:
                raise HTTPException(409,'Termin inzwischen geändert. Beide Fassungen bleiben erhalten.')
            if current['payload'].get('_closed') or current['payload'].get('repeat','none')!='none' and not whole_series:
                raise HTTPException(422,'Änderungen einer ganzen Serie ausdrücklich auswählen; einzelne Vorkommen in Inbox bearbeiten.')
            before=jsonable_encoder(event_record(current,user))
        if body.source_id:
            from .inbox_messages import reference
            reference(db, body.source_id, user)
        payload=dict(before=before,after=body.model_dump(mode='json',exclude={'id','revision'}))
        if target:
            payload.update(target_id=str(target),expected_revision=body.revision)
        row = db.execute(
            """INSERT INTO calendar_proposals(id,user_id,data_owner,native_calendar_id,request_hash,payload)
                          VALUES(%s,%s,%s,%s,%s,%s) RETURNING *""",
            (
                operation,
                user["id"],
                personal_owner(user),
                identity,
                digest,
                Jsonb(payload),
            ),
        ).fetchone()
        return public_proposal(row)


@router.get("/{identity}/events")
def events(identity: UUID, start: date, end: date, after: UUID | None = None, user=Depends(current_user), window_timezone: Annotated[str,Query(alias="timezone",max_length=100)]="UTC"):
    with connection(user["id"]) as db:
        return read_events(db, identity, start, end, after, user, window_timezone)


def read_events(db, identity, start, end, after, user, window_timezone="UTC"):
    if not 0 < (end - start).days <= 366:
        raise HTTPException(400, "Bitte einen Zeitraum von höchstens einem Jahr wählen.")
    try:
        zone=ZoneInfo(window_timezone)
    except (ZoneInfoNotFoundError,ValueError):
        raise HTTPException(422,"Ungültige Anzeigezeitzone.") from None
    guard(db, identity, user)
    rows = db.execute(
        """SELECT * FROM inbox_calendar_events WHERE calendar_id=%s AND ((starts_at<%s AND (ends_at>%s OR payload->>'repeat' IN ('daily','weekly','monthly','yearly'))) OR COALESCE(payload->'_exceptions','{}'::jsonb)<>'{}'::jsonb)
           AND NOT coalesce((payload->>'_trashed')::boolean,false) AND NOT coalesce((payload->>'_closed')::boolean,false)
           AND (%s::uuid IS NULL OR id>%s) ORDER BY id LIMIT 201""",
        (identity, datetime.combine(end,time(),zone), datetime.combine(start,time(),zone), after, after),
    ).fetchall()
    import json
    items=[]
    size=0
    last=None
    for row in rows[:200]:
        instances=occurrences(row,user,start,end,window_timezone)
        added=len(json.dumps(instances,default=str).encode())
        if len(items)+len(instances)>1000 or size+added>4*1024*1024:
            if last is None:
                raise HTTPException(413,'Diese Serie enthält zu viel Inhalt. Bitte einen kürzeren Zeitraum wählen.')
            return dict(items=items,next=last)
        items.extend(instances)
        size+=added
        last=row['id']
    return dict(items=items,next=last if len(rows)>200 else None)


def save_event(db, identity, body, user, update):
    guard(db, identity, user, write=True)
    if body.source_id:
        from .inbox_messages import reference

        reference(db, body.source_id, user)
    values = body.model_dump(mode="json", exclude={"id", "revision"})
    if update:
        previous = db.execute(
            "SELECT * FROM inbox_calendar_events WHERE id=%s AND calendar_id=%s FOR UPDATE", (body.id, identity)
        ).fetchone()
        if previous and previous['payload'].get('_trashed'):
            raise HTTPException(404,'Termin nicht gefunden.')
        if previous and previous["creator_id"] != user["id"]:
            if body.source_id is not None:
                raise HTTPException(403, "Die private Originalquelle bleibt beim Ersteller des Termins.")
            values["source_id"] = previous["payload"].get("source_id")
        if previous:
            old=EventBody.model_validate(dict(event_values(previous['payload']),id=body.id,revision=previous['revision'])).model_dump(mode='json',exclude={'id','revision'})
            values.update({key:value for key,value in previous['payload'].items() if key.startswith('_')})
            if previous['payload'].get('_exceptions') and any(values[field]!=old[field] for field in ('start','end','repeat','recurrence','timezone')):
                values['_exceptions']=remap_exceptions(body,previous['payload']['_exceptions'])
        if previous and previous['revision']==body.revision+1 and previous['payload']==values:
            return event_record(previous,user)
        row = db.execute(
            """UPDATE inbox_calendar_events SET payload=%s,starts_at=%s,ends_at=%s,revision=revision+1,updated=now()
               WHERE calendar_id=%s AND id=%s AND revision=%s RETURNING *""",
            (Jsonb(values), timestamp(body.start), timestamp(body.end), identity, body.id, body.revision),
        ).fetchone()
    else:
        row = db.execute(
            """INSERT INTO inbox_calendar_events(id,calendar_id,creator_id,payload,starts_at,ends_at)
               VALUES(%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING *""",
            (body.id, identity, user["id"], Jsonb(values), timestamp(body.start), timestamp(body.end)),
        ).fetchone()
        if not row:
            old = db.execute(
                "SELECT * FROM inbox_calendar_events WHERE id=%s AND calendar_id=%s", (body.id, identity)
            ).fetchone()
            if old and old["creator_id"] == user["id"] and old["payload"] == values:
                return event_record(old, user)
    if not row:
        raise HTTPException(409, "Termin inzwischen geändert. Bitte neu laden.")
    return event_record(row, user)


@router.get("/{identity}/events/{event_id}")
def event_detail(identity: UUID, event_id: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        guard(db, identity, user)
        row = db.execute(
            "SELECT * FROM inbox_calendar_events WHERE id=%s AND calendar_id=%s", (event_id, identity)
        ).fetchone()
        if not row or row['payload'].get('_trashed'):
            raise HTTPException(404, "Termin nicht gefunden.")
        return event_record(row, user)


@router.post("/{identity}/events")
def create_event(identity: UUID, body: EventBody, user=Depends(current_user)):
    with connection(user["id"]) as db:
        return save_event(db, identity, body, user, False)


@router.put("/{identity}/events/{event_id}")
def edit_event(identity: UUID, event_id: UUID, body: EventBody, user=Depends(current_user)):
    if event_id != body.id:
        raise HTTPException(400, "Die Terminkennung stimmt nicht überein.")
    with connection(user["id"]) as db:
        return save_event(db, identity, body, user, True)


@router.delete("/{identity}/events/{event_id}")
def remove_event(identity: UUID, event_id: UUID, revision: int = Query(ge=1), user=Depends(current_user)):
    with connection(user["id"]) as db:
        guard(db, identity, user, write=True)
        row=db.execute('SELECT * FROM inbox_calendar_events WHERE id=%s AND calendar_id=%s FOR UPDATE',(event_id,identity)).fetchone()
        if row and row['payload'].get('_trashed') and row['payload'].get('_trashed_from')==revision and row['revision']==revision+1:
            return event_record(row,user)
        if not row or row['revision']!=revision or row['payload'].get('_trashed'):
            raise HTTPException(409, "Termin inzwischen geändert. Bitte neu laden.")
        row=db.execute('UPDATE inbox_calendar_events SET payload=payload||%s,revision=revision+1,updated=now() WHERE id=%s RETURNING *',(Jsonb({'_trashed':True,'_trashed_from':revision}),event_id)).fetchone()
        return event_record(row,user)


class EventRevision(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:int=Field(ge=1)


@router.get('/{identity}/trash')
def trash(identity:UUID,after:UUID|None=None,user=Depends(current_user)):
    with connection(user['id']) as db:
        guard(db,identity,user,write=True)
        rows=db.execute("""SELECT * FROM inbox_calendar_events WHERE calendar_id=%s AND
            (payload->>'_trashed'='true' OR EXISTS(SELECT 1 FROM jsonb_each(coalesce(payload->'_exceptions','{}'::jsonb)) e WHERE e.value->>'cancelled'='true'))
            AND (%s::uuid IS NULL OR id>%s) ORDER BY id LIMIT 21""",(identity,after,after)).fetchall()
        items=[]
        for row in rows[:20]:
            if row['payload'].get('_trashed'):
                items.append(event_record(row,user))
            else:
                for key,value in row['payload'].get('_exceptions',{}).items():
                    if value.get('cancelled'):
                        event=value.get('event',{})
                        items.append(dict(id=row['id'],calendar_id=identity,revision=row['revision'],occurrence_key=key,title=event.get('title',row['payload']['title']),start=event.get('start',key),end=event.get('end'),repeat='none'))
        return dict(items=items,next=rows[19]['id'] if len(rows)>20 else None)


@router.post('/{identity}/events/{event_id}/restore')
def restore_event(identity:UUID,event_id:UUID,body:EventRevision,user=Depends(current_user)):
    with connection(user['id']) as db:
        guard(db,identity,user,write=True)
        row=db.execute('SELECT * FROM inbox_calendar_events WHERE id=%s AND calendar_id=%s FOR UPDATE',(event_id,identity)).fetchone()
        if row and not row['payload'].get('_trashed') and row['payload'].get('_restored_from')==body.revision and row['revision']==body.revision+1:
            return event_record(row,user)
        if not row or row['revision']!=body.revision or not row['payload'].get('_trashed'):
            raise HTTPException(409,'Papierkorb inzwischen geändert. Bitte neu laden.')
        row=db.execute("UPDATE inbox_calendar_events SET payload=(payload-'_trashed'-'_trashed_from')||%s,revision=revision+1,updated=now() WHERE id=%s RETURNING *",(Jsonb({'_restored_from':body.revision}),event_id)).fetchone()
        return event_record(row,user)


def share_record(row):
    return {k: row[k] for k in ("id", "recipient_id", "role", "state", "revision")}


@router.get("/{identity}/shares")
def shares(identity: UUID, user=Depends(current_user)):
    with connection(user["id"]) as db:
        guard(db, identity, user, owner=True)
        rows = db.execute(
            "SELECT * FROM inbox_calendar_members WHERE calendar_id=%s ORDER BY created,id", (identity,)
        ).fetchall()
    with connection() as lookup:
        people = {
            r["id"]: dict(r)
            for r in lookup.execute(
                "SELECT id,name,email FROM users WHERE id=ANY(%s::uuid[])",
                ([r["recipient_id"] for r in rows],),
            ).fetchall()
        }
    return [dict(share_record(r), person=people.get(r["recipient_id"])) for r in rows]


@router.post("/{identity}/shares")
def invite(identity: UUID, body: ShareBody, user=Depends(current_user)):
    from uuid import uuid4

    email_address(body.email)
    with connection(user["id"]) as db:
        row = guard(db, identity, user, owner=True)
        if row["revision"] != body.revision:
            raise HTTPException(409, "Kalender inzwischen geändert. Bitte neu laden.")
        with connection() as lookup:
            person = lookup.execute(
                "SELECT id FROM users WHERE lower(email)=%s AND active", (body.email.strip().lower(),)
            ).fetchone()
        if not person or person["id"] == user["id"]:
            raise HTTPException(400, "Aktives anderes Lumen-Konto auf diesem Server erforderlich.")
        old = db.execute(
            "SELECT * FROM inbox_calendar_members WHERE calendar_id=%s AND recipient_id=%s",
            (identity, person["id"]),
        ).fetchone()
        if old:
            if old["role"] != body.role:
                raise HTTPException(
                    409, "Diese Person wurde bereits eingeladen. Bearbeite die bestehende Freigabe."
                )
            return share_record(old)
        result = db.execute(
            "INSERT INTO inbox_calendar_members(id,calendar_id,recipient_id,role) VALUES(%s,%s,%s,%s) RETURNING *",
            (uuid4(), identity, person["id"], body.role),
        ).fetchone()
        return share_record(result)


@router.put("/{identity}/shares/{grant_id}")
def edit_share(identity: UUID, grant_id: UUID, body: ShareEdit, user=Depends(current_user)):
    with connection(user["id"]) as db:
        guard(db, identity, user, owner=True)
        row = db.execute(
            """UPDATE inbox_calendar_members SET role=%s,revision=revision+1,updated=now()
               WHERE id=%s AND calendar_id=%s AND revision=%s RETURNING *""",
            (body.role, grant_id, identity, body.revision),
        ).fetchone()
        if not row:
            raise HTTPException(409, "Freigabe inzwischen geändert. Bitte neu laden.")
        return share_record(row)


@router.delete("/{identity}/shares/{grant_id}")
def remove_share(identity: UUID, grant_id: UUID, revision: int = Query(ge=1), user=Depends(current_user)):
    with connection(user["id"]) as db:
        guard(db, identity, user, owner=True)
        if not db.execute(
            "DELETE FROM inbox_calendar_members WHERE calendar_id=%s AND id=%s AND revision=%s RETURNING id",
            (identity, grant_id, revision),
        ).fetchone():
            raise HTTPException(409, "Freigabe inzwischen geändert. Bitte neu laden.")
    return {"ok": True}


@router.post("/{identity}/membership")
def membership(identity: UUID, body: Membership, user=Depends(current_user)):
    with connection(user["id"]) as db:
        guard(db, identity, user, membership=True)
        if body.action == "accept":
            result = db.execute(
                "SELECT lumen_calendar_accept(%s,%s) AS accepted", (identity, body.grant_id)
            ).fetchone()["accepted"]
        else:
            result = bool(
                db.execute(
                    "DELETE FROM inbox_calendar_members WHERE calendar_id=%s AND id=%s AND recipient_id=%s RETURNING id",
                    (identity, body.grant_id, user["id"]),
                ).fetchone()
            )
        if not result:
            raise HTTPException(409, "Diese Einladung ist nicht mehr aktuell.")
    return {"ok": True}
