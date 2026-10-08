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


def validate(db, workspace, task_ids):
    from .context import sources
    for task in db.execute('SELECT context_sources FROM tasks WHERE id=ANY(%s::uuid[]) AND workspace_id=%s',
                           (task_ids, workspace)).fetchall():
        refs = {row['id']: row['revision'] for row in task['context_sources']}
        rows = sources(db, list(refs), workspace)
        if any(refs[str(row['id'])] != row['revision'] for row in rows):
            raise HTTPException(409, 'Eine Kontextquelle wurde geändert. Bitte eine neue Anfrage stellen.')


@router.get('/tasks/{identity}/sources')
def listing(identity: UUID, user=Depends(current_user)):
    from .jobs import get_task
    from .memory_preferences import load
    task = get_task(identity, user)
    refs = {row['id']: {row['revision']} for row in task['context_sources']}
    with connection(user['id']) as db:
        for call in db.execute('SELECT source_revisions FROM assistant_tool_calls WHERE task_id=%s', (identity,)).fetchall():
            for key, revision in call['source_revisions'].items():
                refs.setdefault(key, set()).add(revision)
        rows = db.execute("SELECT id,title,kind,revision,memory_meta FROM documents WHERE workspace_id=%s "
                          "AND id=ANY(%s::uuid[]) AND NOT deleted AND ((kind='memory' AND confirmed) OR (kind='note' AND ai_allowed))",
                          (task['workspace_id'], list(refs))).fetchall()
        settings = load(db)
    items = [dict(id=str(row['id']), title=row['title'], kind=row['kind'], revision=row['revision'],
                  state='current' if refs[str(row['id'])] == {row['revision']} else 'changed')
             for row in rows if row['kind'] != 'memory' or
             (settings['enabled'] and (settings['solutions'] or row['memory_meta'].get('kind') != 'solution'))]
    return dict(items=items, unavailable=len(refs)-len(items))
