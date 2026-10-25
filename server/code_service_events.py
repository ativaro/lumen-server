"""Revision-bound incoming events for one explicitly selected own service."""
import secrets
import os
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from psycopg.types.json import Jsonb

from .auth import current_user
from .db import connection
from .identity import digest
from .service_access import owned

router = APIRouter(prefix='/api/code-library')
MAX_CURRENT_EVENTS=5000
MAX_RETAINED_EVENTS=20000


def protected_events(db):
    from .code_block_v3 import config
    import json
    values=[row['definition'] for row in db.execute("SELECT definition FROM code_library WHERE NOT archived AND definition ? 'flow'").fetchall()]
    plans=[json.loads(v['flow']) for v in values]
    plans += [row['value']['plan'] for row in db.execute("SELECT value FROM code_block_runs WHERE state NOT IN ('completed','cancelled')").fetchall()]
    return {UUID(sample) for plan in plans if plan.get('version')==3 for sample in [config(plan['nodes'][0]).get('trigger',{}).get('sample_id')] if sample}


def prune(db,identity,revision):
    return db.execute('DELETE FROM code_service_events WHERE service_id=%s AND input_revision<%s AND NOT id=ANY(%s::uuid[]) RETURNING id',
        (identity,revision,list(protected_events(db)))).fetchall()


def binding(db, service):
    row = db.execute('SELECT * FROM code_service_inputs WHERE service_id=%s FOR SHARE', (service['id'],)).fetchone()
    if not row or row['service_revision'] != service['revision']:
        raise HTTPException(409, 'Den Ereigniseingang dieser Dienstfassung zuerst einrichten.')
    return row


class Setup(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: int = Field(ge=1)


@router.post('/service-inputs/{identity}')
def setup(identity: UUID, body: Setup, user=Depends(current_user)):
    from .code_app_access import request
    with connection(user['id']) as db, request(db, user) as principal:
        service = owned(db, identity, principal)
        if service['revision'] != body.revision:raise HTTPException(409, 'Dienst inzwischen geändert. Neu laden.')
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',('code-service:'+str(identity),))
        if db.execute('SELECT count(*) n FROM code_service_events WHERE service_id=%s',(identity,)).fetchone()['n']>=MAX_RETAINED_EVENTS:
            raise HTTPException(409,'Die Aufbewahrung dieses Dienstes ist voll. Betroffene Automationen pausieren und ältere Meldungen ausdrücklich unter /api/code-library/service-inputs/'+str(identity)+'/events entfernen.')
        token = secrets.token_urlsafe(32)
        current=db.execute('''INSERT INTO code_service_inputs(service_id,owner_id,service_revision,token_hash)
            VALUES(%s,%s,%s,%s) ON CONFLICT(service_id) DO UPDATE SET
            service_revision=excluded.service_revision,token_hash=excluded.token_hash,revision=code_service_inputs.revision+1 RETURNING revision''',
            (identity, user['id'], body.revision, digest(token))).fetchone()
        return dict(path='/api/code-library/service-events/' + str(identity), token=token,
                    authorization='Bearer', service_revision=body.revision,
                    warning='Diesen Schlüssel nur im gewählten Dienst hinterlegen. Er wird nur jetzt angezeigt. Erneutes Einrichten entzieht den bisherigen Schlüssel.')


class Event(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str = Field(min_length=1, max_length=160, pattern=r'^[^\x00-\x1f]*$')
    event: str = Field(default='', max_length=160, pattern=r'^[^\x00-\x1f]*$')
    text: str = Field(max_length=16000, pattern=r'^[^\x00]*$')


class Clear(Setup):
    confirm_discard_history: bool = Field(strict=True)


@router.delete('/service-inputs/{identity}/events')
def clear(identity:UUID,body:Clear,user=Depends(current_user)):
    if body.confirm_discard_history is not True:raise HTTPException(422,'Das endgültige Entfernen älterer Meldungen ausdrücklich bestätigen; auch unverarbeitete Meldungen können betroffen sein.')
    from .code_app_access import request
    with connection(user['id']) as db,request(db,user) as principal:
        service=owned(db,identity,principal)
        if service['revision']!=body.revision:raise HTTPException(409,'Dienst inzwischen geändert. Neu laden.')
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',('code-service:'+str(identity),))
        active=db.execute("""SELECT 1 FROM code_block_triggers t JOIN code_library e ON e.id=t.entry_id
            WHERE t.enabled AND e.definition->>'flow' IS NOT NULL
            AND (e.definition->>'flow')::jsonb->'nodes'->0->>'config' IS NOT NULL
            AND ((e.definition->>'flow')::jsonb->'nodes'->0->>'config')::jsonb->'trigger'->>'service_id'=%s""",(str(identity),)).fetchone()
        if active:raise HTTPException(409,'Die betroffenen Automationen zuerst pausieren. Danach alte Meldungen ausdrücklich entfernen.')
        current=binding(db,service)
        rows=prune(db,identity,current['revision'])
        return dict(removed=len(rows),retained_samples=len(protected_events(db)),history='Aktuelle Ereigniskennungen bleiben zur Deduplizierung erhalten. Für einen neuen Eingang den Schlüssel ausdrücklich erneut einrichten. Entfernte historische Quellmeldungen sind nicht erneut lesbar.')


@router.post('/service-events/{identity}')
def receive(identity: UUID, body: Event, request: Request):
    if os.getenv('LUMEN_CODE_EVENTS','true')!='true':raise HTTPException(503,'Der Ereigniseingang wird gerade gewartet. Mit derselben Ereigniskennung erneut versuchen.')
    # This single bearer-only route has no cookie authority and accepts no arbitrary URL.
    authorization = request.headers.get('Authorization', '')
    if not authorization.startswith('Bearer ') or not 32 <= len(authorization) <= 200:
        raise HTTPException(401, 'Ungültiger Ereignisschlüssel.')
    with connection() as guard:
        row = guard.execute('''SELECT i.* FROM code_service_inputs i JOIN service_access s ON s.id=i.service_id
            JOIN users u ON u.id=i.owner_id WHERE i.service_id=%s AND NOT s.revoked AND u.active
            AND i.service_revision=s.revision''', (identity,)).fetchone()
    if not row or not secrets.compare_digest(row['token_hash'], digest(authorization[7:])):
        raise HTTPException(401, 'Ungültiger Ereignisschlüssel.')
    with connection(row['owner_id']) as db:
        service = owned(db, identity, {'id': row['owner_id']})
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('code-service:' + str(identity),))
        current = binding(db, service)
        if not secrets.compare_digest(current['token_hash'], row['token_hash']):
            raise HTTPException(401, 'Ungültiger Ereignisschlüssel.')
        previous = db.execute('SELECT * FROM code_service_events WHERE service_id=%s AND service_revision=%s AND input_revision=%s AND external_id=%s', (identity, service['revision'],current['revision'],body.id)).fetchone()
        payload = dict(text=body.text)
        if previous:
            if previous['event'] != body.event or previous['payload'] != payload:
                raise HTTPException(409, 'Diese Ereigniskennung wurde bereits anders verwendet.')
            return dict(id=previous['id'], accepted=True, duplicate=True)
        counts=db.execute('SELECT count(*) n,count(*) FILTER(WHERE input_revision=%s) current FROM code_service_events WHERE service_id=%s',(current['revision'],identity)).fetchone()
        if counts['n']>=MAX_RETAINED_EVENTS:
            raise HTTPException(429,'Die Aufbewahrung dieses Dienstes ist voll. Automationen pausieren und ältere Meldungen ausdrücklich entfernen.')
        if counts['current'] >= MAX_CURRENT_EVENTS:
            raise HTTPException(429, 'Der Ereigniseingang ist voll. Automationen pausieren, Ereignisse prüfen und den Eingang ausdrücklich mit neuem Schlüssel einrichten.')
        identity_event = uuid4()
        db.execute('''INSERT INTO code_service_events(id,service_id,owner_id,service_revision,input_revision,external_id,event,payload)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s)''', (identity_event, identity, row['owner_id'], service['revision'],current['revision'],body.id, body.event, Jsonb(payload)))
        return dict(id=identity_event, accepted=True, duplicate=False)
