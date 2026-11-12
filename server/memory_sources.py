"""Revision-bound context receipts without retained copies of source text."""
from fastapi import HTTPException


def validate(db, task_ids, *, destination=None):
    from .context import sources
    from .proposals import accepted_revision
    for task in db.execute('SELECT id,context_sources FROM tasks WHERE id=ANY(%s::uuid[])',
                           (task_ids,)).fetchall():
        refs = {row['id']: row['revision'] for row in task['context_sources']}
        rows = sources(db, list(refs), destination=destination)
        if any(refs[str(row['id'])] != row['revision'] and not accepted_revision(db, task['id'], row, refs[str(row['id'])]) for row in rows):
            raise HTTPException(409, 'Eine Kontextquelle wurde geändert. Bitte eine neue Anfrage stellen.')
