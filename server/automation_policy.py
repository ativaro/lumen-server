"""Admission and feedback protection for automatic work. No provider-specific rules."""
import os
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import timedelta
from hashlib import sha256


DEFAULT_MODEL_LIMIT = 96
MAX_MODEL_LIMIT = 4096
LOOP_REASON = 'Automatische Rückkopplung erkannt. Dieser Ablauf wurde pausiert. Prüfe Auslöser und Aktionen, bevor du ihn erneut aktivierst.'
CHAIN_LIMIT_REASON = 'Die Kette automatischer Auslöser ist zu lang. Dieser Ablauf wurde pausiert.'
_origin = ContextVar('lumen_automatic_origin', default=())


def max_limit():
    value = int(os.environ.get('LUMEN_AUTOMATIC_MODEL_MAX', 512))
    if not 1 <= value <= MAX_MODEL_LIMIT:
        raise ValueError('LUMEN_AUTOMATIC_MODEL_MAX muss zwischen 1 und 4096 liegen.')
    return value


def default_limit():
    value = int(os.environ.get('LUMEN_AUTOMATIC_MODEL_BUDGET', DEFAULT_MODEL_LIMIT))
    if not 1 <= value <= MAX_MODEL_LIMIT:
        raise ValueError('LUMEN_AUTOMATIC_MODEL_BUDGET muss zwischen 1 und 4096 liegen.')
    return value


def budget_status(db, user_id, *, lock=False):
    if lock:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ('task-user:' + str(user_id),))
    preference = db.execute('SELECT daily_limit,revision FROM automatic_model_preferences WHERE user_id=%s',
                            (user_id,)).fetchone()
    maximum = max_limit()
    total = min(preference['daily_limit'] if preference else default_limit(), maximum)
    reserve = min(8, total // 8)
    regular = total - reserve
    rows = db.execute("""SELECT t.created FROM tasks t WHERE t.actor_id=%s
        AND t.created > now()-interval '24 hours' AND NOT t.manual_run
        AND (t.routine_id IS NOT NULL AND t.kind='assistant'
             OR t.idempotency_key LIKE 'block:%%' AND EXISTS (
                 SELECT 1 FROM code_block_runs b WHERE b.owner_id=t.actor_id AND NOT b.testing
                 AND b.id=CASE WHEN split_part(t.idempotency_key,':',2) ~
                     '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                     THEN split_part(t.idempotency_key,':',2)::uuid END
                 AND b.value->'event'->>'background'='true'))
        ORDER BY t.created DESC LIMIT %s""", (user_id,total)).fetchall()
    def resumes(limit):
        return rows[limit-1]['created'] + timedelta(days=1) if len(rows)>=limit else None
    return dict(limit=regular, remaining=max(0,regular-len(rows)), resumes_at=resumes(regular),
                daily_limit=total, max_limit=maximum, reserve=reserve, priority_remaining=max(0,total-len(rows)),
                priority_resumes_at=resumes(total), revision=preference['revision'] if preference else 0)


def for_review(budget, routine, now):
    due = routine.get('next_review_at')
    if due and due <= now:
        return {**budget,'limit':budget['daily_limit'],'remaining':budget['priority_remaining'],
                'resumes_at':budget['priority_resumes_at']}
    return budget


def defer(db, routine, budget, now):
    from .routines import quiet_until
    resume = budget['resumes_at']
    review = routine.get('next_review_at')
    if review and review > now:
        resume = min(resume, review)
    db.execute('UPDATE routines SET next_run=%s WHERE id=%s', (quiet_until(routine,resume) or resume,routine['id']))


class FeedbackLoop(ValueError):
    pass


def next_origin(parent, user_id, identity):
    # Public events can be visible to project peers; store fingerprints, not private routine IDs.
    token = sha256(f'{user_id}:{identity}'.encode()).hexdigest()[:24]
    if token in parent:
        raise FeedbackLoop(LOOP_REASON)
    if len(parent) >= 32:
        raise FeedbackLoop(CHAIN_LIMIT_REASON)
    return [*parent, token]


@contextmanager
def originating(path):
    token = _origin.set(tuple(path))
    try:
        yield
    finally:
        _origin.reset(token)


def event_payload(payload):
    path = _origin.get()
    if path:
        return {**payload, 'automation_origin':list(path)}
    if 'automation_origin' in payload:
        return {key:value for key,value in payload.items() if key!='automation_origin'}
    return payload


def event_origin(db, event_id):
    if not event_id:
        return []
    event = db.execute("SELECT payload->'automation_origin' AS path FROM events WHERE id=%s", (event_id,)).fetchone()
    return (event['path'] or []) if event else []


def bind_task(db, identity, path):
    from psycopg.types.json import Jsonb
    db.execute("""UPDATE tasks SET engine_trace=coalesce(engine_trace,'{}') || %s WHERE id=%s""",
               (Jsonb({'automation_origin':path}),identity))


def pause(db, routine, reason):
    db.execute("""UPDATE routines SET enabled=false,revision=revision+1,next_review_at=NULL,project_error=%s
        WHERE id=%s AND enabled AND revision=%s""",(reason,routine['id'],routine['revision']))


REVIEW_LOOP_REASON = 'Mehrere kurzfristige Wiedervorlagen ohne Fortschritt. Dieses Thema wurde pausiert. Prüfe den Auftrag und aktiviere es bei Bedarf erneut.'


def record_progress(db, task, evaluation, preparations):
    import json
    from psycopg.types.json import Jsonb
    # Wording can change without changing the action, evidence or saved result.
    state = sorted((f.key, str(f.due), sorted((str(e.id),e.revision) for e in f.evidence)) for f in evaluation.findings)
    effects = sorted(p['id'] for p in preparations if p.get('created'))
    fingerprint = sha256(json.dumps([state,effects]).encode()).hexdigest()
    db.execute("UPDATE tasks SET engine_trace=coalesce(engine_trace,'{}') || %s WHERE id=%s",
               (Jsonb({'watch_progress':fingerprint}),task['id']))


def repeated_review(db, routine, snapshot, now):
    rows = db.execute("""SELECT state,watch_review_at,watch_snapshot,engine_trace->>'watch_progress' AS progress
        FROM tasks WHERE routine_id=%s AND routine_revision=%s AND created>%s
        ORDER BY created DESC,id DESC LIMIT 6""",
        (routine['id'],routine['revision'],now-timedelta(minutes=15))).fetchall()
    signatures = []
    for row in rows:
        if (row['state']!='completed' or not row['watch_review_at'] or row['watch_snapshot']!=snapshot
                or not row['progress']):
            break
        signatures.append(row['progress'])
    return ((len(signatures)>=3 and signatures[:3]==[signatures[0]]*3)
            or (len(signatures)==6 and signatures==signatures[:2]*3))


BURST_REASON = 'Mehrere automatische Starts in kurzer Zeit. Weitere Änderungen werden nach einer kurzen Pause geprüft.'


def burst_resume(db, identity, now, *, code=False):
    # Independent events are not proof of a loop. Delay only this topic, retaining its cursor.
    statement = ("""SELECT created FROM code_block_runs WHERE entry_id=%s AND NOT testing
        AND value->'event'->>'background'='true' AND created>%s ORDER BY created DESC OFFSET 5 LIMIT 1"""
        if code else """SELECT created FROM tasks WHERE routine_id=%s AND NOT manual_run
        AND created>%s ORDER BY created DESC OFFSET 5 LIMIT 1""")
    row = db.execute(statement,(identity,now-timedelta(minutes=5))).fetchone()
    return row['created']+timedelta(minutes=5) if row else None
