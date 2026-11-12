"""Shared Code entry reads for Python callers; the native owner writes and lists entries."""
from typing import Literal
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator
from .auth import current_user
from .db import connection
from .mobile_devices import lock

router = APIRouter(prefix='/api/code-library')


ROUTINE = """e.kind='automation' AND (coalesce(e.definition->>'editor','')='routine' OR
 (coalesce(nullif(e.definition->>'flow','')::jsonb->>'version','') NOT IN ('2','3') AND
 (nullif(e.definition->>'flow','') IS NOT NULL OR nullif(e.definition->>'routine_id','') IS NOT NULL)))"""

SELECT = f'''SELECT e.*,CASE WHEN {ROUTINE} THEN 'routine' ELSE NULL END AS editor,
 t.state AS task_state,r.enabled AS routine_enabled,
 coalesce((nullif(e.definition->>'flow','')::jsonb)->>'version','') IN ('2','3') AS manual_blocks,
 (SELECT b.state FROM code_block_runs b WHERE b.entry_id=e.id ORDER BY b.created DESC LIMIT 1) AS block_state,
 CASE WHEN (nullif(e.definition->>'flow','')::jsonb)->>'version'='3' THEN
   CASE WHEN ((e.definition->>'flow')::jsonb->'nodes'->0->>'config')::jsonb ? 'trigger'
   THEN bt.enabled ELSE NULL END ELSE NULL END AS block_trigger_enabled,
 (coalesce(e.definition->>'runtime'='native',false) OR
  (e.kind='code' AND EXISTS(SELECT 1 FROM code_native_projects np WHERE np.entry_id=e.id)) OR
  (length(coalesce(e.definition->>'prompt',''))+length(coalesce(e.definition->>'flow','')))>0) AS has_content
 FROM code_library e LEFT JOIN tasks t ON t.id=e.last_task
 LEFT JOIN routines r ON r.id::text=e.definition->>'routine_id' AND r.user_id=e.owner_id
 LEFT JOIN code_block_triggers bt ON bt.entry_id=e.id'''


def public(row):
    return {key: value for key, value in row.items() if key != 'owner_id'}


def lock_routines(db, identities):
    # The scheduler takes Routine then Entry; every Code writer uses that order.
    if identities:db.execute('SELECT id FROM routines WHERE id::text=ANY(%s) AND user_id=lumen_uid() AND project_item_id IS NULL AND NOT watch_project ORDER BY id FOR UPDATE',(sorted(identities),)).fetchall()


def locked_entries(db, identities, bound,skip_locked=False):
    rows=db.execute('SELECT * FROM code_library WHERE id=ANY(%s) ORDER BY id FOR UPDATE'+(' SKIP LOCKED' if skip_locked else ''),(list(identities),)).fetchall()
    if any(r['definition'].get('routine_id') and r['definition']['routine_id'] not in bound for r in rows):
        raise HTTPException(409,'Routine inzwischen geändert. Bitte neu laden.')
    return rows


def lock_entries(db, identities, routine_ids=()):
    snapshots=db.execute('SELECT * FROM code_library WHERE id=ANY(%s) ORDER BY id',(list(identities),)).fetchall()
    bound=set(routine_ids)|{r['definition']['routine_id'] for r in snapshots if r['definition'].get('routine_id')}
    lock_routines(db,bound)
    return locked_entries(db,identities,bound)


def record(db, identity, lock=False, routine_ids=()):
    if lock:
        rows=lock_entries(db,[identity],routine_ids);row=rows[0] if rows else None
    else:
        row = db.execute(SELECT + ' WHERE e.id=%s', (identity,)).fetchone()
    if not row: raise HTTPException(404, 'Sammlungseintrag nicht gefunden.')
    return row


TASK_LINEAGE='''WITH RECURSIVE lineage AS (SELECT id,rerun_of,routine_id,idempotency_key,actor_id FROM tasks WHERE id=%s
    UNION SELECT t.id,t.rerun_of,t.routine_id,t.idempotency_key,t.actor_id FROM tasks t JOIN lineage l ON t.id=l.rerun_of)'''


def task_entries(db, identity):
    return db.execute(TASK_LINEAGE+"""
        SELECT e.id,e.definition
        FROM code_library e WHERE EXISTS (SELECT 1 FROM lineage l WHERE
          l.id=e.last_task OR l.routine_id::text=e.definition->>'routine_id' OR
          (l.actor_id=e.owner_id AND l.idempotency_key LIKE ANY(ARRAY['code:'||e.id||':%%','code-native:'||e.id||':%%','tool-test:'||e.id||':%%','block-proposal:'||e.id||':%%'])) OR
          (l.actor_id=e.owner_id AND EXISTS(SELECT 1 FROM code_block_runs b WHERE b.entry_id=e.id AND l.idempotency_key LIKE 'block:'||b.id||':%%')) OR
          l.id::text IN (SELECT s->>'task_id' FROM code_block_runs b,LATERAL jsonb_array_elements(b.value->'steps') s WHERE b.entry_id=e.id))""",(identity,)).fetchall()


def check_task_entry(db, identity):
    rows=task_entries(db,identity)
    bound={r['definition']['routine_id'] for r in rows if r['definition'].get('routine_id')}
    bound.update(r['routine_id'] for r in db.execute(TASK_LINEAGE+' SELECT DISTINCT routine_id::text FROM lineage WHERE routine_id IS NOT NULL',(identity,)).fetchall())
    lock_routines(db,bound)
    # A standalone routine may have gained its first Code binding while we waited.
    rows=task_entries(db,identity)
    if any(r['archived'] for r in locked_entries(db,[r['id'] for r in rows],bound)):
        raise HTTPException(409,'Der Code-Eintrag liegt im Papierkorb. Zuerst wiederherstellen.')


@router.get('/content/catalog')
def content_catalog(kind: Literal['projects','tasks','inbox_tasks','conversations','sources'], project_id: UUID | None = None,
                    offset: int = Query(0,ge=0,le=5000), user=Depends(current_user)):
    from .code_app_access import request
    from .code_content import catalog
    with connection(user['id']) as db, request(db,user) as principal:
        lock(db,principal,'code')
        return catalog(db,principal,kind,project_id,offset)


class ContentPreview(BaseModel):
    model_config=ConfigDict(extra='forbid')
    blocks: list[dict] = Field(min_length=1,max_length=6)
    entry_id: UUID | None = None
    revision: int | None = Field(default=None,ge=1)
    timezone: str = Field(default='Europe/Zurich',min_length=1,max_length=80)

    @model_validator(mode='after')
    def checked(self):
        from .code_content import validate
        from zoneinfo import ZoneInfo,ZoneInfoNotFoundError
        validate(self.blocks)
        try:ZoneInfo(self.timezone)
        except (ZoneInfoNotFoundError,ValueError):raise ValueError('Ungültige Zeitzone.') from None
        return self


@router.post('/content/preview')
def content_preview(body: ContentPreview,user=Depends(current_user)):
    from .code_app_access import request
    from .code_content import baseline,resolve
    with connection(user['id']) as db, request(db,user) as principal:
        lock(db,principal,'code');since=None
        if body.entry_id:
            row=record(db,body.entry_id)
            if row['revision']!=body.revision:raise HTTPException(409,'Ablauf inzwischen geändert. Bitte neu laden.')
            since=baseline(db,row['id'],row['revision'])
        value=resolve(db,body.blocks,principal,since=since,metadata_only=True,zone=body.timezone)
        return dict(groups=value['groups'],projects=value['projects'],since=value['since'],until=value['until'],writes=False)
