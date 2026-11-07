"""Revision-bound context receipts without retained copies of source text."""
from uuid import UUID
from fastapi import APIRouter, Depends, HTTPException
from psycopg.types.json import Jsonb
from .auth import current_user
from .db import connection

router = APIRouter(prefix='/api')


def record(db, task, rows):
    refs = {str(row['id']): row['revision'] for row in rows}
    db.execute('UPDATE tasks SET context_sources=%s WHERE id=%s AND generation=%s AND state=\'running\'',
               (Jsonb([dict(id=identity, revision=revision) for identity, revision in refs.items()]),
                task['id'], task['generation']))


def validate(db, task_ids, *, destination=None):
    from .context import sources
    from .proposals import accepted_revision
    for task in db.execute('SELECT id,context_sources FROM tasks WHERE id=ANY(%s::uuid[])',
                           (task_ids,)).fetchall():
        refs = {row['id']: row['revision'] for row in task['context_sources']}
        rows = sources(db, list(refs), destination=destination)
        if any(refs[str(row['id'])] != row['revision'] and not accepted_revision(db, task['id'], row, refs[str(row['id'])]) for row in rows):
            raise HTTPException(409, 'Eine Kontextquelle wurde geändert. Bitte eine neue Anfrage stellen.')


@router.get('/tasks/{identity}/sources')
def listing(identity: UUID, user=Depends(current_user)):
    from .jobs import get_task
    from .memory_preferences import load
    with connection(user['id']) as db:
        task = get_task(identity, user, transaction=db)
        refs = {row['id']: {row['revision']} for row in task['context_sources']}
        for call in db.execute('SELECT source_revisions FROM assistant_tool_calls WHERE task_id=%s', (identity,)).fetchall():
            for key, revision in call['source_revisions'].items():
                if ":" not in key:
                    refs.setdefault(key, set()).add(revision)
        if refs and user.get('desktop_app') == 'code':
            from .code_app_access import device
            from .desktop_app_session import lock
            lock(db, device(db, user), 'memory')
        rows = db.execute("SELECT id,title,kind,revision,memory_meta FROM documents WHERE "
                          "id=ANY(%s::uuid[]) AND NOT deleted AND ((kind='memory' AND confirmed) OR (kind='note' AND ai_allowed))",
                          (list(refs),)).fetchall()
        settings = load(db)
        get_task(identity, user, transaction=db)
    items = [dict(id=str(row['id']), title=row['title'], kind=row['kind'], revision=row['revision'],
                  state='current' if refs[str(row['id'])] == {row['revision']} else 'changed')
             for row in rows if row['kind'] != 'memory' or
             (settings['enabled'] and (settings['solutions'] or row['memory_meta'].get('kind') != 'solution'))]
    return dict(items=items, unavailable=len(refs)-len(items))
