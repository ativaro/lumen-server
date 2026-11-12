"""Inbox chat guard and source reader for the Python worker and agent tools; the chat routes are native."""

from typing import Literal
from uuid import UUID

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_serializer
from psycopg.errors import InsufficientPrivilege

from .inbox import task_lock

Area = Literal["mail", "drafts", "calendar", "tasks", "contacts", "rules", "accounts", "preferences"]
LABELS = dict(mail="Post", calendar="Kalender", tasks="Aufgaben", contacts="Kontakte",
              rules="Regeln", accounts="Konten", preferences="Einstellungen", drafts="Nachricht schreiben")


class Scope(BaseModel):
    model_config = ConfigDict(extra="forbid")
    area: Area
    resource: UUID | None = None
    calendar: UUID | None = None
    occurrence: str | None = Field(default=None,max_length=100)

    @model_serializer(mode="wrap")
    def identity(self,handler):
        value=handler(self)
        if self.occurrence is None:
            value.pop('occurrence',None)
        return value


def reader(db, user):
    if user.get("desktop_app") not in (None, "inbox"):
        raise HTTPException(403, "Dieses Gespräch gehört zu Inbox.")
    task_lock(db, user)
    if user.get("device_id"):
        from .devices import require
        require(user, "tasks")


def source(db, scope, user, *, metadata=False):
    from . import inbox, inbox_organization, inbox_rules
    title = LABELS[scope.area]
    value = {"area": scope.area}
    if scope.area == "mail" and scope.resource:
        from .inbox_messages import reference, message
        ref = reference(db, scope.resource, user)
        inbox.owned(db, ref["account_id"], user)
        if not metadata:
            mail = message(scope.resource, user)
            title = mail["subject"] or title
            value = {k: mail.get(k) for k in ("reference_id", "subject", "sender", "to", "sent", "body", "attachments", "truncated")}
    elif scope.area == 'drafts':
        from .inbox_drafts import public
        if not scope.resource:
            raise HTTPException(422, 'Bitte den geöffneten Entwurf auswählen.')
        row = db.execute('SELECT * FROM mail_drafts WHERE id=%s', (scope.resource,)).fetchone()
        if not row:
            raise HTTPException(404, 'Entwurf nicht gefunden.')
        inbox.owned(db, row['account_id'], user)
        title = row['subject'] or title
        if not metadata:
            draft = public(row)
            value = {k: draft.get(k) for k in ('id', 'revision', 'subject', 'body', 'recipients', 'cc', 'source_id')}
            if draft.get('forwarded'):
                value['forwarded']={k:draft['forwarded'].get(k) for k in ('subject','sender','to','sent','body')}
    elif scope.area == "tasks":
        if scope.resource:
            value = inbox.inbox_task(scope.resource, user)
            title = value["title"]
            if not metadata:
                value = dict(value, **inbox.inbox_task_content(scope.resource, user))
        elif not metadata:
            value = inbox.inbox_tasks(False, 0, user)
    elif scope.area == "calendar":
        if scope.resource:
            if not scope.calendar:
                raise HTTPException(422, "Kalender zum Termin auswählen.")
            from .calendar_external import detail
            value = detail(scope.calendar, scope.resource, user,scope.occurrence)
            title = value["title"]
        elif not metadata:
            from .calendar_external import overview
            value = overview(False,user)
    elif scope.area == "rules":
        if scope.resource:
            value = inbox_rules.rule(scope.resource,user)
            title = value['title']
        elif not metadata:
            value = inbox_rules.rules(offset=0,archived=False,user=user)
    elif scope.area == "contacts":
        if scope.resource:
            row = db.execute("SELECT * FROM inbox_contacts WHERE id=%s", (scope.resource,)).fetchone()
            if not row:
                raise HTTPException(404, "Dieser Inbox-Inhalt ist nicht mehr verfügbar.")
            value = inbox_organization.contact_record(row)
            title = value["name"]
        elif not metadata:
            value = inbox_organization.contacts("", None, user)
    elif scope.area == "preferences" and not metadata:
        settings=inbox_organization.preferences(user)
        value={"settings":settings.model_dump(mode="json"),
               "field_help":{name:field.description for name,field in inbox_organization.Preferences.model_fields.items() if field.description}}
    elif scope.area == "accounts" and scope.resource:
        row = inbox.owned(db, scope.resource, user)
        title = row["title"]
        value = {k: row.get(k) for k in ("id", "title", "address", "checked_at")}
    elif not metadata:
        # Account secrets and provider credentials never enter the model context.
        value = [{k: row.get(k) for k in ("id", "title", "address", "last_error")}
                 for row in inbox.accounts(user)]
    return title, value


def scope_of(task):
    refs = task["attachments"]
    if not isinstance(refs, list) or any(not isinstance(ref, dict) or not isinstance(ref.get("kind"), str) for ref in refs):
        raise HTTPException(403, "Der gespeicherte Gesprächskontext ist ungültig.")
    matches = [ref for ref in refs if ref["kind"] == "inbox"]
    if len(matches) > 1:
        raise HTTPException(403, "Der gespeicherte Gesprächskontext ist nicht eindeutig.")
    if matches:
        try:
            Scope.model_validate(matches[0].get("scope"))
        except ValueError:
            raise HTTPException(403, "Der gespeicherte Inbox-Kontext ist ungültig.") from None
        return matches[0]
    return None


def guard(db, identity, *, user=None, executing=True):
    if db.execute("SELECT current_role AS role").fetchone()["role"] != "lumen_app":
        with db.transaction():
            db.execute("SET LOCAL ROLE lumen_app")
            result = guard(db, identity, user=user, executing=executing)
            db.execute("RESET ROLE")
            return result
    task = db.execute("SELECT * FROM tasks WHERE id=%s", (identity,)).fetchone()
    if not task:
        return None
    proof = scope_of(task)
    if not proof and task["conversation_id"] != task["id"]:
        root = db.execute("SELECT * FROM tasks WHERE id=%s", (task["conversation_id"],)).fetchone()
        proof = scope_of(root) if root else None
    if not proof:
        return None
    if user is not None:
        reader(db, user)
    if task["kind"] != "assistant" or task["target"] != "server" or not task["tools_enabled"]:
        raise HTTPException(403, "Ungültiges Inbox-Gespräch.")
    if executing and proof.get("device_id"):
        if str(task["tool_device_id"]) != proof["device_id"]:
            raise HTTPException(403, "Dieses Inbox-Gespräch benötigt die aktuelle Gerätefreigabe.")
        try:
            db.execute("SELECT lumen_inbox_analysis_device(%s,%s)",
                       (proof["device_id"], proof["device_revision"]))
        except InsufficientPrivilege:
            raise HTTPException(403, "Die ursprüngliche Inbox-Gerätefreigabe wurde geändert oder entzogen.") from None
    if executing:
        source(db, Scope(**proof["scope"]), {"id": task["actor_id"]}, metadata=True)
    return task, proof
