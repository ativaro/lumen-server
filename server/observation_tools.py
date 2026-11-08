"""Saved observation permissions around normal application tools."""
from contextlib import nullcontext
import hashlib
import json
from uuid import UUID, uuid5

from fastapi import HTTPException
from .db import connection
from .data_ownership import DataOwner


def permissions(task):
    from .rust_tools import _run
    return _run('routines', dict(operation='permissions', task=str(task['id']),
        generation=task['generation']), mode='routine-jobs')


def permit(task, name, user):
    if not task.get('watch_snapshot'):
        return
    if '_observation_permissions' not in user:
        user['_observation_permissions'] = permissions(task)
    if name not in user['_observation_permissions']['tools']:
        raise HTTPException(403, 'Dieses Thema darf nur die ausdrücklich erlaubten Vorbereitungen anlegen.')


def preparation_revision(db, task):
    row = db.execute('''SELECT payload->>'preparation_revision' AS revision FROM events
        WHERE data_owner=%s AND kind='observation.rescheduled'
        AND payload->>'id'=%s AND payload->>'revision'=%s ORDER BY id DESC LIMIT 1''',
        (DataOwner(UUID(str(task['actor_id']))), str(task['routine_id']), str(task['routine_revision']))).fetchone()
    return int(row['revision']) if row else task['routine_revision']


def operation(task, name, call_id, source=None, *, transaction=None):
    if not task.get('watch_snapshot'):
        return call_id
    fingerprint = hashlib.sha256(json.dumps(task['watch_snapshot'],sort_keys=True).encode()).hexdigest()
    # One preparation per tool/source/version, also when a timed review repeats.
    with (nullcontext(transaction) if transaction is not None else connection(task['actor_id'])) as db:
        revision = preparation_revision(db, task)
    return uuid5(UUID(str(task['routine_id'])), f"{revision}:{name}:{source}:{fingerprint}")


def previous_preparation(db, task):
    return db.execute('''SELECT t.id,t.watch_snapshot FROM tasks t
        WHERE t.routine_id=%s AND t.routine_revision BETWEEN %s AND %s AND t.id<>%s
        AND t.created<=(SELECT created FROM tasks WHERE id=%s)
        AND t.state IN ('completed','failed','interrupted') AND EXISTS(
            SELECT 1 FROM assistant_tool_calls c WHERE c.task_id=t.id AND c.state='completed'
            AND c.name IN ('lumen_notes_create','lumen_inbox_draft'))
        ORDER BY t.created DESC,t.id DESC LIMIT 1''',
        (task['routine_id'], preparation_revision(db, task), task['routine_revision'], task['id'], task['id'])).fetchone()


def results(db, task_id, user=None):
    rows = db.execute("SELECT name,result FROM assistant_tool_calls WHERE task_id=%s AND state='completed' ORDER BY created,id", (task_id,)).fetchall()
    result=[]
    for row in rows:
        if user and user.get('device_id') and row['name'] in ('lumen_notes_create','lumen_inbox_draft'):
            from .devices import require
            try:
                require(user, ('notes' if user.get('device_kind')=='mobile' else 'memory') if row['name']=='lumen_notes_create' else 'inbox')
            except HTTPException as error:
                if error.status_code != 403:
                    raise
                continue
        value=row['result']
        if row['name']=='lumen_notes_create' and isinstance(value,dict) and value.get('id'):
            note=db.execute("SELECT id,title FROM documents WHERE id=%s AND NOT deleted AND ai_allowed",(value['id'],)).fetchone()
            if note: result.append(dict(kind='note',id=str(note['id']),title=note['title'],created=value.get('created',False)))
        if row['name']=='lumen_inbox_draft' and isinstance(value,dict) and value.get('id'):
            draft=db.execute("SELECT id,subject FROM mail_drafts WHERE id=%s AND state='pending'",(value['id'],)).fetchone()
            if draft: result.append(dict(kind='inbox_draft',id=str(draft['id']),title=draft['subject'],created=value.get('created',False)))
    return list({(r['kind'],r['id']):r for r in result}.values())
