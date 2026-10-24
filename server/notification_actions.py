"""Explicit replies and owner-reviewed decisions reuse the existing domain operations."""
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from .auth import current_user
from .db import connection
from .devices import require
from .notifications import authorize, owned, context, Origin

router = APIRouter(prefix='/api/notifications')


class Reply(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=1, strict=True)
    text: str = Field(min_length=1, max_length=16000)
    request_id: UUID

    @field_validator('text')
    @classmethod
    def nonempty(cls, value):
        if not value.strip():
            raise ValueError('Bitte eine Antwort eingeben.')
        return value.strip()


def public(row):
    return {key: value for key, value in row.items() if key not in ('data_owner', 'owner_user_id', 'owner_project_id')}


@router.post('/{identity}/reply')
def reply(identity: int, body: Reply, user=Depends(current_user)):
    authorize(user)
    if user.get('device_id'):
        require(user, 'tasks')
    from .jobs import TaskRequest, submit, public_task
    key = f'notification:{identity}:reply:{body.request_id}'
    with connection(user['id']) as db:
        row = owned(db, identity, user, lock=True)
        replay = db.execute('SELECT id FROM tasks WHERE actor_id=%s AND idempotency_key=%s', (user['id'], key)).fetchone()
        if row['kind'] != 'question' or ((row['resolved'] or row['state_revision'] != body.revision) and not replay):
            raise HTTPException(409, 'Diese Rückfrage wurde inzwischen geändert oder beantwortet. Bitte neu laden.')
        draft = context(identity, user)
        prompt = body.text if draft['parent_id'] else draft['prompt'] + '\n\nMeine Antwort:\n' + body.text
        task = submit(TaskRequest(prompt=prompt, parent_id=draft['parent_id'], idempotency_key=key), user, transaction=db)
        updated = db.execute('UPDATE notifications SET resolved=true,read=true WHERE id=%s RETURNING *', (identity,)).fetchone()
    return {'task': public_task(task), 'notification': public(updated)}


class Decision(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=1, strict=True)
    choice: Literal['approve', 'decline', 'acknowledge']


def review(db, identity, user, lock=False):
    authorize(user)
    row = owned(db, identity, user, lock)
    if row['kind'] not in ('decision', 'problem') or not row['origin']:
        raise HTTPException(409, 'Diese Meldung enthält keine Dienstfreigabe.')
    reference = Origin.model_validate(row['origin'])
    if reference.kind != 'service_call':
        raise HTTPException(409, 'Bitte diese Anfrage im zugehörigen Gespräch prüfen.')
    if user.get('device_id'):
        require(user, 'services')
    call = db.execute('SELECT *,expires>now() AS valid FROM service_calls WHERE id=%s AND user_id=%s',
                      (reference.id, user['id'])).fetchone()
    if not call:
        raise HTTPException(404, 'Dienstanfrage nicht mehr vorhanden.')
    if call.get('task_id') and user.get('device_id'):
        require(user, 'tasks')
    from . import service_access
    service = service_access.owned(db, call['service_id'], user)
    cfg = service_access.config(service)
    operation = next((op for op in cfg['operations'] if op['id'] == call['operation']), None)
    current = service['revision'] == call['service_revision'] and operation is not None
    can_approve = call['state'] == 'pending' and call['valid'] and current and service_access.unlocked(service, cfg)
    if can_approve and call.get('task_id'):
        from .service_tasks import guard
        guard(db, call['task_id'], user, call['task_generation'], ('waiting_approval',))
    detail = dict(id=call['id'], title=service['title'], origin=service['origin'], state=call['state'],
                  method=operation['method'] if current else '', path=operation['path'] if current else '',
                  body=service_access.redact(call['body'], cfg) if current else {}, expires=call['expires'],
                  can_approve=bool(can_approve), unlocked=bool(service_access.unlocked(service, cfg)), current=current)
    import json
    detail['body_text']=json.dumps(detail['body'],ensure_ascii=False,indent=2)
    return row, call, detail


@router.get('/{identity}/decision')
def preview(identity: int, user=Depends(current_user)):
    with connection(user['id']) as db:
        row, _, detail = review(db, identity, user)
    return {'revision': row['state_revision'], 'call': detail}


@router.post('/{identity}/decision')
def decide(identity: int, body: Decision, user=Depends(current_user)):
    from . import service_access
    with connection(user['id']) as db:
        row, call, detail = review(db, identity, user)
        if call['state']=='pending':
            if row['state_revision']!=body.revision:
                raise HTTPException(409,'Die Meldung wurde inzwischen geändert. Bitte die Anfrage erneut prüfen.')
            if body.choice=='acknowledge':
                raise HTTPException(409,'Bitte zuerst die konkrete Anfrage bestätigen oder ablehnen.')
            if body.choice=='approve' and not detail['can_approve']:
                raise HTTPException(409,'Die Anfrage ist abgelaufen, geändert oder gesperrt. Bitte den Dienst prüfen.')
    # Domain operations lock and recheck the exact call. No inbox/task lock may span HTTP or resume.
    if call['state']=='pending':
        if body.choice=='approve':service_access.approve(call['id'],user)
        else:service_access.decline(call['id'],user)
    with connection(user['id']) as db:
        current=db.execute('SELECT state FROM service_calls WHERE id=%s AND user_id=%s',(call['id'],user['id'])).fetchone()
        state=current['state']
        finished=state in ('completed','declined')
        from psycopg.types.json import Jsonb
        updated=db.execute("UPDATE notifications SET resolved=%s,read=true,kind=%s WHERE id=%s AND user_id=%s AND origin=%s RETURNING *",
                           (finished,'decision' if finished else 'problem',identity,user['id'],Jsonb(row['origin']))).fetchone()
        if not updated:updated=owned(db,identity,user)
    return {'state': state, 'notification': public(updated)}


@router.get('/{identity}/run')
def run_source(identity:int,user=Depends(current_user)):
    authorize(user)
    if user.get('device_id'):require(user,'code')
    from .code_library import record
    from .code_app_access import request as app_request
    from .code_block_runs import public_run
    with connection(user['id']) as db,app_request(db,user) as user:
        row=owned(db,identity,user)
        if row['origin'].get('kind')!='code_run':raise HTTPException(404,'Kein Durchlauf zugeordnet.')
        run=db.execute("SELECT * FROM code_block_runs WHERE id=%s AND owner_id=%s",(UUID(row['origin']['id']),user['id'])).fetchone()
        if not run:raise HTTPException(404,'Durchlauf nicht mehr vorhanden.')
        record(db,run['entry_id'])
        checked=public_run(db,run,user)
        if checked['value'].get('redacted'):raise HTTPException(403,'Die Quellen dieses Ergebnisses sind nicht mehr freigegeben.')
        return {key:run[key] for key in ('id','entry_id','state','updated')} | {'result':checked['value'].get('text','')}
