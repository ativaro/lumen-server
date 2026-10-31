"""Read-only, explicitly selected external sources for the project watcher."""

import hashlib
import json
from datetime import date
from typing import Annotated, Literal
from uuid import UUID, NAMESPACE_URL, uuid5

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator
from .project_watch_mcp import MCPSource


class MailFolder(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: Literal['inbox']
    account_id: UUID
    folder: str = Field(min_length=1, max_length=1400)

    @field_validator('folder')
    @classmethod
    def valid_folder(cls, value):
        from .mail_transport import folder_name
        folder_name(value)
        return value


class CalendarWindow(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: Literal['calendar']
    calendar_id: UUID
    start: date
    end: date

    @model_validator(mode='after')
    def valid_window(self):
        if not 0 < (self.end - self.start).days <= 90:
            raise ValueError('Bitte einen Kalenderzeitraum von 1–90 Tagen wählen.')
        return self


class InboxTask(BaseModel):
    model_config = ConfigDict(extra='forbid')
    kind: Literal['inbox_task']
    task_id: UUID


Selection = Annotated[MailFolder | CalendarWindow | InboxTask | MCPSource, Field(discriminator='kind')]
selection_type = TypeAdapter(Selection)


def identity(selection):
    return str(uuid5(NAMESPACE_URL, 'lumen:project-watch:' + json.dumps(
        selection.model_dump(mode='json'), sort_keys=True, separators=(',', ':'))))


def local_ids(values):
    return [str(value) for value in values if isinstance(value, (UUID, str))]


def selections(values):
    result = [selection_type.validate_python(value) for value in values if isinstance(value, dict)]
    calendars = [value.calendar_id for value in result if isinstance(value, CalendarWindow)]
    if len(calendars) != len(set(calendars)):
        raise RuntimeError('Bitte je Kalender einen zusammenhängenden Beobachtungszeitraum wählen.')
    return result


def authorize(db, user, selection, expected=None):
    if isinstance(selection, CalendarWindow):
        from .calendar_shared import guard
        return guard(db, selection.calendar_id, user)['revision']
    from .inbox import owned, target
    account = owned(db, selection.account_id, user)
    target(account['imap_target'], 'imap')
    revision = account.get('revision', 1)
    if expected and revision != expected['account_revision']:
        raise RuntimeError('Die beobachtete Kontoanbindung wurde geändert.')
    return revision


def message_source(selection, value):
    if value.get('truncated'):
        raise RuntimeError('Die Nachricht überschreitet das Lesebudget der Beobachtung.')
    body = json.dumps({key: value.get(key, '') for key in ('subject', 'sender', 'sent', 'body')},
                      ensure_ascii=False, sort_keys=True)
    digest = hashlib.sha256(body.encode()).hexdigest()
    record = dict(id=str(value['reference_id']), uid=value['uid'], validity=str(value['validity']),
                  sha256=digest, revision=int(digest[:12], 16) + 1)
    source = dict(id=record['id'], kind='inbox', anchor_id=identity(selection),
                  title=value.get('subject', ''), revision=record['revision'], body=body)
    return record, source


def calendar_entry(item):
    entry = {key: item.get(key) for key in ('id', 'title', 'start', 'end', 'description', 'location')}
    # Participation changes matter; display order and transport sequence numbers do not.
    entry['attendees'] = sorted(item.get('attendees') or [])
    entry['responses'] = sorted(item.get('responses') or [], key=lambda row: (row['email'], row['status']))
    invitation = item.get('invitation') or {}
    entry['invitation'] = {key: invitation[key] for key in ('uid', 'organizer', 'method') if key in invitation}
    return entry


def capture(db, user, selection, *, project_id=None, expected=None, previous=None, refresh=True, content=True):
    if isinstance(selection, InboxTask):
        from .inbox import task_lock, task_record
        task_lock(db, user)
        row = task_record(db, selection.task_id)
        if row['trashed'] or row['state'] != 'ready':
            raise HTTPException(409, 'Die beobachtete Aufgabe ist nicht mehr verfügbar.')
        snapshot = dict(id=identity(selection), task_id=str(row['id']), revision=row['revision'], sha256=row['body_sha256'])
        if expected is not None and not refresh and snapshot != expected:
            raise RuntimeError('Die beobachtete Aufgabe wurde geändert.')
        if not content:
            return snapshot, []
        from . import storage
        with storage.storage_errors(), storage.Objects(storage.target(row['body_target'])).open(row['body_key']) as stream:
            raw = stream.read(row['body_size'] + 1)
        if len(raw) != row['body_size'] or hashlib.sha256(raw).hexdigest() != row['body_sha256']:
            raise HTTPException(503, 'Der Aufgabeninhalt konnte nicht geprüft werden.')
        body = json.dumps(dict(title=row['title'],body=raw.decode(),done=row['done'],due=row['due']),default=str,ensure_ascii=False)
        return snapshot, [dict(id=str(row['id']),kind='inbox_task',anchor_id=identity(selection),title=row['title'],revision=row['revision'],body=body)]
    if isinstance(selection, MCPSource):
        from .project_watch_mcp import authorize as authority, read
        row, _ = authority(db, user, project_id, selection.connection_id, (expected or {}).get('connection_revision'))
        check_only = expected is not None and not refresh and not content
        value = read(user, project_id, selection, row['revision'], check_only=check_only)
        if check_only:
            return expected, []
        digest = hashlib.sha256(value['text'].encode()).hexdigest()
        snapshot = dict(id=identity(selection), connection_revision=value['revision'], sha256=digest)
        if expected is not None and not refresh and snapshot != expected:
            raise RuntimeError('Die beobachtete Dienstquelle wurde inzwischen geändert.')
        source = dict(id=identity(selection), kind='mcp', anchor_id=identity(selection),
                      connection_id=str(selection.connection_id), title=value['title'],
                      revision=int(digest[:12],16)+1, body=value['text'])
        return snapshot, [source] if content else []
    revision = authorize(db, user, selection, expected)
    if expected is not None and not refresh and not content:
        return expected, []
    if isinstance(selection, CalendarWindow):
        from .calendar_shared import read_events
        page = read_events(db, selection.calendar_id, selection.start, selection.end, None, user)
        if page['next'] is not None:
            raise RuntimeError('Der Kalenderzeitraum enthält zu viele Termine. Bitte die Auswahl verkleinern.')
        entries = sorted((calendar_entry(item) for item in page['items']),
                         key=lambda item: (str(item['id']), str(item['start'])))
        body = json.dumps(entries, default=str, ensure_ascii=False, sort_keys=True)
        digest = hashlib.sha256(body.encode()).hexdigest()
        snapshot = dict(id=identity(selection), sha256=digest,
                        entries=sorted({str(item['id']) for item in entries}))
        if expected is not None and not refresh and snapshot != expected:
            raise RuntimeError('Der beobachtete Kalender wurde inzwischen geändert.')
        absent = sorted(set((previous or {}).get('entries', [])) - set(snapshot['entries']))
        source = dict(id=str(selection.calendar_id), kind='calendar', anchor_id=identity(selection),
                      title='Kalender: ' + str(selection.start) + ' – ' + str(selection.end),
                      revision=int(digest[:12], 16) + 1,
                      body=body + ('\nNicht mehr im gewählten Zeitraum vorhanden: ' + ', '.join(absent) if absent else ''))
        return snapshot, [source] if content else []
    from .inbox import read_mail
    if refresh:
        page = read_mail(selection.account_id, user, folder=selection.folder)
        chosen = page['messages'][:5]
    elif expected is not None:
        chosen = expected['entries']
    else:
        raise RuntimeError('Der beobachtete Nachrichtenstand fehlt.')
    records, sources = [], []
    for item in chosen:
        value = read_mail(selection.account_id, user, uid=item['uid'], validity=item['validity'], folder=selection.folder)
        if value['uid'] != item['uid'] or str(value['validity']) != str(item['validity']) or value['folder'] != selection.folder:
            raise HTTPException(409, 'Die beobachtete Nachrichtenquelle wurde geändert.')
        record, source = message_source(selection, value)
        records.append(record)
        if content:
            sources.append(source)
    snapshot = dict(id=identity(selection), account_revision=revision, entries=records)
    if expected is not None and not refresh and snapshot != expected:
        raise RuntimeError('Die beobachteten Nachrichten wurden inzwischen geändert.')
    return snapshot, sources
