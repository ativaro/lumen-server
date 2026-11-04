"""Private Inbox contacts, preferences and stable message references."""

from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from psycopg.types.json import Jsonb

from .auth import current_user
from .db import connection
from .mail_search import MailSearch
from .inbox import task_lock, email_address, owned

router = APIRouter(prefix="/api/inbox")


class Contact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID
    revision: int = Field(default=0, ge=0)
    name: str = Field(min_length=1, max_length=200)
    email: str = Field(default="", max_length=254)
    organization: str = Field(default="", max_length=300)
    phone: str = Field(default="", max_length=100)
    note: str = Field(default="", max_length=12000)
    favorite: bool = False
    trashed: bool = False

    @field_validator("name", "organization", "phone", "note")
    @classmethod
    def text(cls, value):
        if "\0" in value:
            raise ValueError("Ungültiger Kontaktinhalt.")
        return value.strip()

    @field_validator("email")
    @classmethod
    def address(cls, value):
        value=value.strip()
        if value:email_address(value)
        return value


class MailTemplate(BaseModel):
    model_config=ConfigDict(extra="forbid")
    name: str=Field(min_length=1,max_length=100)
    body: str=Field(min_length=1,max_length=6000)

    @field_validator("name","body")
    @classmethod
    def clean(cls,value):
        if "\0" in value or not value.strip():
            raise ValueError("Ungültige Vorlage.")
        return value


class RecipientGroup(BaseModel):
    model_config=ConfigDict(extra="forbid")
    name: str=Field(min_length=1,max_length=100)
    emails: list[str]=Field(min_length=1,max_length=100)

    @model_validator(mode="after")
    def valid(self):
        if not self.name.strip() or any(ord(c)<32 for c in self.name):
            raise ValueError("Ungültiger Gruppenname.")
        for email in self.emails:
            email_address(email)
        if len(set(email.casefold() for email in self.emails))!=len(self.emails):
            raise ValueError("Eine Adresse ist in der Gruppe doppelt enthalten.")
        return self


class SavedMailSearch(BaseModel):
    model_config=ConfigDict(extra='forbid')
    name: str=Field(min_length=1,max_length=100)
    account_id: UUID
    filters: MailSearch

    @model_validator(mode='after')
    def valid(self):
        if self.filters.cursor or not self.name.strip() or any(ord(c)<32 for c in self.name):
            raise ValueError('Ungültige gespeicherte Suche.')
        return self


class CalendarEventStyle(BaseModel):
    model_config=ConfigDict(extra='forbid')
    color: Literal['mint','blue','amber','violet','rose'] | None = None
    labels: list[str] = Field(default_factory=list,max_length=10)

    @field_validator('labels')
    @classmethod
    def labels_text(cls,values):
        result=[]
        for value in values:
            value=value.strip()
            if not value or len(value)>50 or any(ord(c)<32 for c in value):
                raise ValueError('Labels brauchen 1 bis 50 druckbare Zeichen.')
            if value.casefold() not in {item.casefold() for item in result}:result.append(value)
        return result


class CalendarPreferences(BaseModel):
    model_config = ConfigDict(extra='forbid')
    event_styles: dict[UUID,CalendarEventStyle | None] = Field(default_factory=dict,max_length=2000)
    view: Literal['month','week','day','agenda'] = 'month'
    visible: list[UUID] | None = Field(default=None,max_length=200)
    colors: dict[UUID,Literal['mint','blue','amber','violet','rose'] | None] = Field(default_factory=dict,max_length=200)


class Preferences(BaseModel):
    model_config = ConfigDict(extra="forbid")
    revision: int = Field(default=0, ge=0)
    saved_searches: list[SavedMailSearch]=Field(default_factory=list,max_length=30)
    recipient_groups: list[RecipientGroup]=Field(default_factory=list,max_length=30)
    templates: list[MailTemplate]=Field(default_factory=list,max_length=30)
    notify_mail: bool = Field(default=False,description="Hinweise über neue Mails; steuert weder Empfang noch Abruf.")
    mail_notice_mode: Literal["all", "relevant"] = Field(default="all",description="all meldet jede neue Mail ohne Inhaltsprüfung. relevant lässt die gewählte KI-Anbindung Mailtexte auf persönliche oder wichtige Inhalte prüfen und meldet nur diese mit einer kurzen Zusammenfassung. Newsletter und Werbung bleiben still. Gilt nur bei notify_mail=true und regelmäßigem Abruf.")
    notify_calendar: bool = Field(default=False,description="Terminerinnerungen in Lumen Notification.")
    notify_followup: bool = Field(default=False,description="Hinweise zu Wiedervorlagen und eingetroffenen Antworten.")
    shortcuts: bool = False
    auto_next: bool = False
    auto_analyze: bool = Field(default=False,description="Automatische inhaltliche Prüfung neu eingehender Mails auf nächste Schritte. False bedeutet ausgeschaltet. Voraussetzung ist regelmäßiger Mailabruf.")
    load_images: bool = False
    quiet_start: str = Field(default="22:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    quiet_end: str = Field(default="07:00", pattern=r"^([01]\d|2[0-3]):[0-5]\d$")
    quiet_enabled: bool = Field(default=True,description="Inbox-Hinweise im Ruhefenster zurückhalten; stoppt nicht den Mailabruf.")
    timezone: str = Field(default="UTC", max_length=100,description="Zeitzone für Uhrzeiten im Ruhefenster; verändert keinen relativen Minutenabstand.")
    poll_minutes: Literal[0, 5, 15] = Field(default=5,description="Regelmäßiger Mailabruf: 0 ausgeschaltet/manuell, 5 oder 15 eingeschaltet im jeweiligen Minutenabstand, sobald ein Konto verbunden ist. Relative Intervalle sind unabhängig von der Zeitzone. Kein Nachweis eines erfolgreichen Abrufs.")
    week_start: Literal["monday", "sunday"] = "monday"
    default_account: UUID | None = Field(default=None,description="Vorauswahl für neue ausgehende Mails. Null wählt das erste verbundene Konto; deaktiviert nicht den Empfang.")
    calendar: CalendarPreferences = Field(default_factory=CalendarPreferences)

    @field_validator('saved_searches')
    @classmethod
    def unique_searches(cls,values):
        if len({(value.account_id,value.name.strip().casefold()) for value in values})!=len(values):
            raise ValueError('Eine Suche mit diesem Namen besteht bereits.')
        return values

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("Ungültige Zeitzone.") from None
        return value


def private_lock(db, user):
    task_lock(db, user)
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("inbox-organize:" + str(user["id"]),))


def contact_record(row):
    return {**{"trashed":False}, **row["payload"], "id":row["id"], "revision":row["revision"]}


@router.get("/contacts")
def contacts(search: str = Query(default="", max_length=300), after: UUID | None = None,
             user=Depends(current_user), favorite: bool = False, trash: bool = False):
    with connection(user["id"]) as db:
        task_lock(db,user)
        anchor=None
        if after:
            anchor=db.execute("SELECT lower(payload->>'name') name FROM inbox_contacts WHERE id=%s",(after,)).fetchone()
            if not anchor:raise HTTPException(409,"Kontaktliste geändert. Bitte neu laden.")
        rows=db.execute("""SELECT * FROM inbox_contacts WHERE coalesce((payload->>'trashed')::boolean,false)=%s
          AND (NOT %s OR (payload->>'favorite')::boolean)
          AND (%s::uuid IS NULL OR (lower(payload->>'name'),id)>(%s,%s))
          AND strpos(lower(concat_ws(' ',payload->>'name',payload->>'email',payload->>'organization',payload->>'phone')),lower(%s))>0
          ORDER BY lower(payload->>'name'),id LIMIT 201""",
          (trash,favorite,after,anchor['name'] if anchor else None,after,search)).fetchall()
        return dict(items=[contact_record(r) for r in rows[:200]],next=rows[199]['id'] if len(rows)>200 else None)


@router.get("/contacts/{identity:uuid}")
def contact(identity: UUID,user=Depends(current_user)):
    with connection(user['id']) as db:
        task_lock(db,user)
        row=db.execute('SELECT * FROM inbox_contacts WHERE id=%s',(identity,)).fetchone()
        if not row:raise HTTPException(404,'Kontakt nicht gefunden.')
        return contact_record(row)


@router.get("/recipients")
def recipients(query: str = Query(default="", max_length=200), user=Depends(current_user)):
    from email.utils import getaddresses
    needle = query.strip().casefold()
    pattern = "%" + needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
    from collections import Counter
    with connection(user['id']) as db:
        task_lock(db, user)
        contacts=db.execute("SELECT payload FROM inbox_contacts WHERE NOT coalesce((payload->>'trashed')::boolean,false) AND concat_ws(' ',payload->>'name',payload->>'email') ILIKE %s ORDER BY (payload->>'favorite')::boolean DESC,updated DESC,id LIMIT 30",(pattern,)).fetchall()
        contacts+=db.execute("""SELECT c.payload FROM inbox_provider_contacts c JOIN inbox_contact_sources s
           ON s.account_id=c.account_id AND s.complete_id=c.scan_id JOIN mail_accounts a ON a.id=c.account_id AND NOT a.revoked
           WHERE concat_ws(' ',c.payload->>'name',c.payload->>'email') ILIKE %s ORDER BY c.payload->>'name',c.id LIMIT 30""",(pattern,)).fetchall()
        own={r['address'].casefold() for r in db.execute('SELECT address FROM mail_accounts WHERE NOT revoked').fetchall()}
        recent=db.execute("""SELECT concat_ws(', ',m.metadata->>'sender',m.metadata->>'to',m.metadata->>'cc') addresses
           FROM inbox_message_states m JOIN mail_accounts a ON a.id=m.account_id AND NOT a.revoked
           WHERE concat_ws(' ',m.metadata->>'sender',m.metadata->>'to',m.metadata->>'cc') ILIKE %s
           ORDER BY m.updated DESC,m.id LIMIT 200""",(pattern,)).fetchall()
        sent=db.execute("""SELECT d.recipients,d.details->'cc' cc,d.details->'bcc' bcc FROM mail_drafts d JOIN mail_accounts a ON a.id=d.account_id AND NOT a.revoked
           WHERE d.state='accepted' ORDER BY d.created DESC,d.id LIMIT 100""").fetchall()
        prefs=db.execute('SELECT payload FROM inbox_preferences').fetchone()
    usage=Counter()
    recent_rank={}
    known=[]
    for index,row in enumerate(sent):
        for name,email in getaddresses(row['recipients']+(row['cc'] or [])+(row['bcc'] or [])):
            usage[email.casefold()]+=1
            recent_rank.setdefault(email.casefold(),index)
            known.append((name,email,'mail',False))
    for index,row in enumerate(recent):
        for name,email in getaddresses([row['addresses']]):
            usage[email.casefold()]+=1
            recent_rank.setdefault(email.casefold(),100+index)
            known.append((name,email,'mail',False))
    found={}
    favorite=set()
    for name,email,source,fav in [(r['payload']['name'],r['payload']['email'],'contact',r['payload'].get('favorite',False)) for r in contacts]+known:
        try:
            email_address(email)
        except ValueError:
            continue
        key=email.casefold()
        if key in found or key in own:
            continue
        name=' '.join(name.split())[:200]
        if needle not in (name+' '+email).casefold():
            continue
        found[key]=dict(name=name,email=email,source=source)
        if fav:
            favorite.add(key)
    rows=sorted(found.values(),key=lambda row:(row['email'].casefold() not in favorite,
        not row['email'].casefold().startswith(needle),not row['name'].casefold().startswith(needle),
        -usage[row['email'].casefold()],recent_rank.get(row['email'].casefold(),-1),row['name'].casefold()))
    groups=[dict(name=group['name'],email='',emails=group['emails'],source='group') for group in (prefs['payload'].get('recipient_groups',[]) if prefs else []) if needle in group['name'].casefold()]
    return (sorted(groups,key=lambda group:(not group['name'].casefold().startswith(needle),group['name'].casefold()))+rows)[:10]


@router.post("/contacts")
def create_contact(body: Contact, user=Depends(current_user)):
    payload = body.model_dump(mode="json", exclude={"id", "revision"})
    if not body.name or body.trashed:
        raise HTTPException(422, "Kontaktname erforderlich; neue Kontakte gehören ins Adressbuch.")
    with connection(user["id"]) as db:
        private_lock(db, user)
        old = db.execute("SELECT * FROM inbox_contacts WHERE id=%s", (body.id,)).fetchone()
        if old:
            if {"trashed":False,**old["payload"]} != payload:
                raise HTTPException(409, "Diese Kontaktkennung wurde bereits verwendet.")
            return contact_record(old)
        row = db.execute(
            "INSERT INTO inbox_contacts(id,owner_id,payload) VALUES(%s,%s,%s) ON CONFLICT DO NOTHING RETURNING *",
            (body.id, user["id"], Jsonb(payload)),
        ).fetchone()
        if not row:
            raise HTTPException(409, "Diese Kontaktkennung wurde bereits verwendet.")
        return contact_record(row)


@router.put("/contacts/{identity}")
def edit_contact(identity: UUID, body: Contact, user=Depends(current_user)):
    if identity != body.id or not body.name or body.revision < 1:
        raise HTTPException(422, "Kontakt und Revision prüfen.")
    with connection(user["id"]) as db:
        private_lock(db, user)
        old = db.execute("SELECT * FROM inbox_contacts WHERE id=%s", (identity,)).fetchone()
        if not old:
            raise HTTPException(404, "Kontakt nicht gefunden.")
        if old["payload"].get("trashed") or body.trashed:
            raise HTTPException(409,"Diesen Kontakt zuerst wiederherstellen.")
        row = db.execute(
            "UPDATE inbox_contacts SET payload=%s,revision=revision+1,updated=now() WHERE id=%s AND revision=%s RETURNING *",
            (Jsonb(body.model_dump(mode="json", exclude={"id", "revision"})), identity, body.revision),
        ).fetchone()
        if not row:
            raise HTTPException(409, "Kontakt inzwischen geändert. Bitte neu laden.")
        return contact_record(row)


class ContactRevision(BaseModel):
    model_config=ConfigDict(extra='forbid')
    revision:int=Field(ge=1)


def archive_contact(identity,revision,user,trashed):
    with connection(user['id']) as db:
        private_lock(db,user)
        old=db.execute('SELECT * FROM inbox_contacts WHERE id=%s FOR UPDATE',(identity,)).fetchone()
        if not old:raise HTTPException(404,'Kontakt nicht gefunden.')
        if old['revision']!=revision:raise HTTPException(409,'Kontakt inzwischen geändert. Bitte neu laden.')
        if bool(old['payload'].get('trashed'))==trashed:return contact_record(old)
        row=db.execute("UPDATE inbox_contacts SET payload=jsonb_set(payload,'{trashed}',%s),revision=revision+1,updated=now() WHERE id=%s RETURNING *",(Jsonb(trashed),identity)).fetchone()
        return contact_record(row)


@router.delete("/contacts/{identity}")
def delete_contact(identity:UUID,revision:int=Query(ge=1),user=Depends(current_user)):
    return archive_contact(identity,revision,user,True)


@router.post("/contacts/{identity}/restore")
def restore_contact(identity:UUID,body:ContactRevision,user=Depends(current_user)):
    return archive_contact(identity,body.revision,user,False)


@router.get("/preferences")
def preferences(user=Depends(current_user)):
    with connection(user["id"]) as db:
        task_lock(db, user)
        row = db.execute("SELECT * FROM inbox_preferences WHERE owner_id=%s", (user["id"],)).fetchone()
        return Preferences(**(row["payload"] if row else {}), revision=row["revision"] if row else 0)


@router.put("/preferences")
def save_preferences(body: Preferences, user=Depends(current_user)):
    payload = body.model_dump(mode="json", exclude={"revision"})
    with connection(user["id"]) as db:
        private_lock(db, user)
        if body.default_account:
            owned(db, body.default_account, user)
        for saved in body.saved_searches:
            owned(db,saved.account_id,user)
        old = db.execute("SELECT * FROM inbox_preferences WHERE owner_id=%s", (user["id"],)).fetchone()
        if (old["revision"] if old else 0) != body.revision:
            raise HTTPException(409, "Einstellungen inzwischen geändert. Bitte neu laden.")
        row = db.execute(
            """INSERT INTO inbox_preferences(owner_id,payload) VALUES(%s,%s) ON CONFLICT(owner_id)
               DO UPDATE SET payload=excluded.payload,revision=inbox_preferences.revision+1,updated=now() RETURNING *""",
            (user["id"], Jsonb(payload)),
        ).fetchone()
        return Preferences(**row["payload"], revision=row["revision"])


@router.get('/preferences/calendar')
def calendar_preferences(user=Depends(current_user)):
    value=preferences(user)
    return {**value.calendar.model_dump(mode='json'),'week_start':value.week_start,'notify_calendar':value.notify_calendar}


@router.patch('/preferences/calendar')
def patch_calendar_preferences(body:CalendarPreferences,user=Depends(current_user)):
    """Presentation only: exact fields merge without dropping other Inbox settings or granting access."""
    with connection(user['id']) as db:
        private_lock(db,user)
        old=db.execute('SELECT payload FROM inbox_preferences WHERE owner_id=%s',(user['id'],)).fetchone()
        payload=dict(old['payload']) if old else {}
        current=CalendarPreferences.model_validate(payload.get('calendar',{})).model_dump(mode='json')
        changes=body.model_dump(mode='json',exclude_unset=True)
        for key,value in changes.items():
            if key in ('colors','event_styles'):
                current[key].update(value)
                current[key]={identity:item for identity,item in current[key].items() if item is not None}
            else:
                current[key]=value
        if len(current['event_styles'])>2000:
            raise HTTPException(422,'Höchstens 2000 persönliche Termindarstellungen speichern.')
        if len(current['colors'])>200:
            raise HTTPException(422,'Höchstens 200 Kalenderfarben speichern.')
        payload['calendar']=current
        db.execute('''INSERT INTO inbox_preferences(owner_id,payload) VALUES(%s,%s)
          ON CONFLICT(owner_id) DO UPDATE SET payload=excluded.payload,revision=inbox_preferences.revision+1,updated=now()''',
          (user['id'],Jsonb(payload)))
        return CalendarPreferences.model_validate(current)
