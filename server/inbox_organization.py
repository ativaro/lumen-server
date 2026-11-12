"""Private Inbox contacts, preferences and stable message references."""

from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .auth import current_user
from .db import connection
from .mail_search import MailSearch
from .inbox import task_lock, email_address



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




def contact_record(row):
    return {**{"trashed":False}, **row["payload"], "id":row["id"], "revision":row["revision"]}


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


















def preferences(user=Depends(current_user)):
    with connection(user["id"]) as db:
        task_lock(db, user)
        row = db.execute("SELECT * FROM inbox_preferences WHERE owner_id=%s", (user["id"],)).fetchone()
        return Preferences(**(row["payload"] if row else {}), revision=row["revision"] if row else 0)
