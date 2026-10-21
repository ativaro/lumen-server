"""User-owned Audio drafts; large content stays in the existing app_data store."""
import hashlib
import json
from typing import Literal
from uuid import UUID, uuid4, uuid5

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from .auth import current_user
from .context import ContextRef, source_metadata
from .db import connection
from . import audio_app_access

router = APIRouter(prefix='/api/media/records')
MAX_PAYLOAD = 128 * 1024


class Content(BaseModel):
    model_config = ConfigDict(extra='forbid')
    title: str = Field(min_length=1, max_length=200)
    mode: Literal['meeting', 'radio']
    text: str = Field(default='', max_length=18000)
    attachments: list[ContextRef] = Field(default_factory=list, max_length=20)
    recording: UUID | None = None

    @field_validator('title')
    @classmethod
    def title_text(cls, value):
        if not value.strip():
            raise ValueError('Empty title')
        return value.strip()


class Create(Content):
    id: UUID = Field(default_factory=uuid4)


class Edit(Content):
    revision: int = Field(ge=1)


class Archive(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=1)
    archived: bool


def authorize(db, user):
    from .desktop_app_tasks import check_reader
    if user.get('desktop_app') == 'audio':
        audio_app_access.reader(db, user)
    elif user.get('device_kind') == 'desktop':
        audio_app_access.device(db, user)
    else:
        if user.get('device_kind') == 'mobile':
            from .mobile_devices import lock
            lock(db, user, 'media')
        check_reader(db, user)


def row(db, identity, *, write=False):
    value = db.execute('SELECT * FROM audio_records WHERE id=%s' + (' FOR UPDATE' if write else ' FOR SHARE'),
                       (identity,)).fetchone()
    if not value:
        raise HTTPException(404, 'Der Audio-Inhalt wurde nicht gefunden.')
    return value


def metadata(value):
    return {key: value[key] for key in ('id', 'title', 'mode', 'revision', 'archived', 'created', 'updated')}


def load(db, value, user):
    from .storage import Objects, target, dedicated
    expected = uuid5(value['id'], 'audio-record:' + str(value['payload_revision']))
    payload = db.execute('SELECT * FROM files WHERE id=%s AND NOT trashed FOR SHARE', (value['payload_id'],)).fetchone()
    if (not payload or payload['id'] != expected or payload['author_id'] != user['id']
            or payload['purpose'] != 'context' or payload['mime'] != 'application/json'
            or not 0 < payload['size'] <= MAX_PAYLOAD):
        raise HTTPException(409, 'Der gespeicherte Audio-Inhalt ist nicht vollständig.')
    with Objects(dedicated(target(payload['storage_target']))).open(payload['storage_key'] or str(payload['id'])) as source:
        raw = source.read(MAX_PAYLOAD + 1)
    if len(raw) != payload['size'] or hashlib.sha256(raw).hexdigest() != payload['sha256']:
        raise HTTPException(409, 'Die gespeicherte Audio-Fassung wurde verändert.')
    try:
        content = json.loads(raw)
        if (content['id'] != str(value['id']) or content['revision'] != value['payload_revision']
                or content['title'] != value['title'] or content['mode'] != value['mode']):
            raise ValueError('Changed payload')
    except (ValueError, KeyError, TypeError):
        raise HTTPException(409, 'Die gespeicherte Audio-Fassung wurde verändert.') from None
    authorize(db, user)
    return dict(metadata(value), text=content['text'], attachments=content['attachments'], recording=content['recording'])


def save(db, identity, revision, body, user):
    refs = [ref.model_dump(mode='json') for ref in body.attachments]
    if user.get('device_kind') == 'desktop':
        audio_app_access.source_access(db, user, [], refs, body.recording)
    elif user.get('device_kind') == 'mobile':
        from .mobile_devices import task_sources
        task_sources(db, dict(actor_id=user['id'], tool_device_id=user['device_id'],
                              kind='radio_script', context_ids=[], attachments=refs, media_file=body.recording))
    for ref in refs:
        ref['title'] = source_metadata(db, ref)['title']
    if body.recording:
        from .media import recording_record
        recording_record(db, body.recording, user)
    content = dict(id=str(identity), revision=revision, title=body.title, mode=body.mode,
                   text=body.text, attachments=refs, recording=str(body.recording) if body.recording else None)
    raw = json.dumps(content, ensure_ascii=False, sort_keys=True).encode()
    if len(raw) > MAX_PAYLOAD:
        raise HTTPException(413, 'Dieser Audio-Inhalt ist zu groß.')
    from .content import personal_storage
    from .files import immutable_file
    saved = immutable_file(uuid5(identity, 'audio-record:' + str(revision)), personal_storage(user), user,
                           'Lumen Audio-' + str(identity) + '-' + str(revision) + '.json', raw,
                           'application/json', purpose='context', transaction=db, require_dedicated=True)
    authorize(db, user)
    return saved['id']


@router.get('')
def listing(archived: bool = False, offset: int = Query(0, ge=0, le=5000), user=Depends(current_user)):
    with connection(user['id']) as db:
        authorize(db, user)
        values = db.execute('SELECT * FROM audio_records WHERE archived=%s ORDER BY updated DESC,id LIMIT 100 OFFSET %s',
                            (archived, offset)).fetchall()
        result = [metadata(value) for value in values]
        authorize(db, user)
        return result


@router.get('/{identity}')
def detail(identity: UUID, user=Depends(current_user)):
    with connection(user['id']) as db:
        authorize(db, user)
        return load(db, row(db, identity), user)


@router.post('')
def create(body: Create, user=Depends(current_user)):
    from .content import personal_storage, event
    fingerprint = hashlib.sha256(body.model_dump_json().encode()).hexdigest()
    with connection(user['id']) as db:
        authorize(db, user)
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('audio-records:' + str(user['id']),))
        previous = db.execute('SELECT * FROM audio_records WHERE id=%s FOR SHARE', (body.id,)).fetchone()
        if previous:
            if previous['creation_hash'] != fingerprint:
                raise HTTPException(409, 'Diese Audio-Kennung wurde bereits anders verwendet.')
            return load(db, previous, user)
        if db.execute('SELECT count(*) n FROM audio_records').fetchone()['n'] >= 1000:
            raise HTTPException(413, 'Die Audio-Sammlung hat ihr Eintragslimit erreicht.')
        saved = save(db, body.id, 1, body, user)
        value = db.execute('''INSERT INTO audio_records(id,user_id,title,mode,payload_revision,payload_id,creation_hash)
            VALUES(%s,%s,%s,%s,1,%s,%s) ON CONFLICT(id) DO NOTHING RETURNING *''',
                           (body.id, user['id'], body.title, body.mode, saved, fingerprint)).fetchone()
        if not value:
            raise HTTPException(409, 'Diese Audio-Kennung ist nicht verfügbar.')
        event(db, personal_storage(user), 'media.changed', {'id': str(body.id), 'revision': 1})
        return load(db, value, user)


@router.put('/{identity}')
def edit(identity: UUID, body: Edit, user=Depends(current_user)):
    from .content import personal_storage, event
    with connection(user['id']) as db:
        authorize(db, user)
        old = row(db, identity, write=True)
        if old['revision'] != body.revision or old['archived']:
            raise HTTPException(409, 'Der Audio-Inhalt wurde geändert oder liegt im Papierkorb.')
        saved = save(db, identity, body.revision + 1, body, user)
        value = db.execute('''UPDATE audio_records SET title=%s,mode=%s,revision=revision+1,payload_revision=revision+1,
            payload_id=%s,updated=now() WHERE id=%s RETURNING *''', (body.title, body.mode, saved, identity)).fetchone()
        event(db, personal_storage(user), 'media.changed', {'id': str(identity), 'revision': value['revision']})
        return load(db, value, user)


@router.patch('/{identity}/archive')
def archive(identity: UUID, body: Archive, user=Depends(current_user)):
    from .content import personal_storage, event
    with connection(user['id']) as db:
        authorize(db, user)
        old = row(db, identity, write=True)
        if old['revision'] != body.revision:
            raise HTTPException(409, 'Der Audio-Inhalt wurde inzwischen geändert.')
        value = db.execute('UPDATE audio_records SET archived=%s,revision=revision+1,updated=now() WHERE id=%s RETURNING *',
                           (body.archived, identity)).fetchone()
        event(db, personal_storage(user), 'media.changed', {'id': str(identity), 'revision': value['revision']})
        authorize(db, user)
        return metadata(value)
