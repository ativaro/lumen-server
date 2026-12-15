"""Established automatic-budget and causal-chain rules as a test oracle for the native clock.

The budget counts text, not starts: the tokens the automatic runs of the last 24 hours used (`engine_trace.spent`).
A run that is not finished yet holds what one run may still use (`RUN`), one that is finished counts what it used, at least `LEAST`."""
import os
from datetime import timedelta
from hashlib import sha256

from psycopg.types.json import Jsonb

# What one run may use at most (`taskexec_engine::LIMITS.tokens`): an unfinished run holds this much until it ends.
RUN = 5_000_000
# What a counted run costs at least: one step with tools carries 20 000 to 50 000 tokens (`taskexec_engine::LIMITS`).
LEAST = 20_000
DEFAULT_LIMIT = 96 * RUN
MAX_LIMIT = 512 * RUN
FINISHED = ('completed', 'failed', 'cancelled', 'interrupted')
LOOP_REASON = 'Automatische Rückkopplung erkannt. Dieser Ablauf wurde pausiert. Prüfe Auslöser und Aktionen, bevor du ihn erneut aktivierst.'
BURST_REASON = 'Mehrere automatische Starts in kurzer Zeit. Weitere Änderungen werden nach einer kurzen Pause geprüft.'
CHAIN_LIMIT_REASON = 'Die Kette automatischer Auslöser ist zu lang. Dieser Ablauf wurde pausiert.'
AUTOMATIC = """(r.routine_id IS NOT NULL AND r.kind='assistant'
             OR r.idempotency_key LIKE 'block:%%' AND EXISTS (
                 SELECT 1 FROM code_block_runs b WHERE b.owner_id=r.actor_id AND NOT b.testing
                 AND b.id=CASE WHEN split_part(r.idempotency_key,':',2) ~
                     '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
                     THEN split_part(r.idempotency_key,':',2)::uuid END
                 AND b.value->'event'->>'background'='true'))"""


def max_limit():
    value = int(os.environ.get('LUMEN_AUTOMATIC_MODEL_TOKENS_MAX', MAX_LIMIT))
    if not 1 <= value <= 10**12:
        raise ValueError('LUMEN_AUTOMATIC_MODEL_TOKENS_MAX ist ungültig.')
    return value


def default_limit():
    value = int(os.environ.get('LUMEN_AUTOMATIC_MODEL_TOKENS', DEFAULT_LIMIT))
    if not 1 <= value <= 10**12:
        raise ValueError('LUMEN_AUTOMATIC_MODEL_TOKENS ist ungültig.')
    return value


def charge(row):
    """What one counted run costs now: (used, held)."""
    spent = row['spent'] + row['learned']
    used = max(spent, LEAST)
    return used, 0 if row['state'] in FINISHED else max(RUN - used, 0)


def budget_status(db, user_id, *, lock=False, only=''):
    """The person's budget as the server counts it; `only` narrows the counted runs (an SQL condition on the root `r`)."""
    if lock:
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ('task-user:' + str(user_id),))
    preference = db.execute('SELECT daily_tokens,revision FROM automatic_model_preferences WHERE user_id=%s',
                            (user_id,)).fetchone()
    maximum = max_limit()
    total = min(preference['daily_tokens'] or default_limit() if preference else default_limit(), maximum)
    # A subtask counts for the run that handed it work (`lumen_root`), by its own tokens.
    rows = db.execute(f"""SELECT t.created,t.state,
        coalesce((t.engine_trace#>>'{{spent,tokens}}')::bigint,0) AS spent,
        coalesce((t.engine_trace#>>'{{learning,spent,tokens}}')::bigint,0) AS learned
        FROM tasks t JOIN tasks r ON r.id=coalesce(t.delegated_by,t.id) WHERE t.actor_id=%s
        AND t.created > now()-interval '24 hours' AND NOT r.manual_run AND {AUTOMATIC} {only}
        ORDER BY t.created DESC""", (user_id,)).fetchall()
    used = held = 0
    resumes = None
    for row in rows:
        cost = charge(row)
        used, held = used + cost[0], held + cost[1]
        if resumes is None and used + held >= total:
            resumes = row['created'] + timedelta(days=1)
    return dict(limit=total, used=used, remaining=max(0, total-used-held), resumes_at=resumes,
                max_limit=maximum, revision=preference['revision'] if preference else 0)


def seed_run(db, template, tokens=None, *, state='completed', hours=1, manual=False, learned=0):
    """A copy of the automatic run `template`, begun `hours` ago, that used `tokens` (none recorded: `None`)."""
    trace = {} if tokens is None else {'spent': {'steps': 1, 'tokens': tokens}}
    if learned:
        trace['learning'] = {'spent': {'steps': 1, 'tokens': learned}}
    return db.execute("""INSERT INTO tasks(id,idempotency_key,request_hash,conversation_id,data_owner,actor_id,
        kind,prompt,title,state,routine_id,created,manual_run,engine_trace)
        SELECT gen_random_uuid(),gen_random_uuid(),request_hash,conversation_id,data_owner,actor_id,
        kind,prompt,title,%s,routine_id,now()-make_interval(hours => %s),%s,%s FROM tasks WHERE id=%s RETURNING id""",
        (state, hours, manual, Jsonb(trace) if trace else None, template)).fetchone()['id']


def spend(db, task, tokens, *, state=None):
    """What a run used so far, as the engine records it at every step."""
    db.execute("UPDATE tasks SET engine_trace=coalesce(engine_trace,'{}'::jsonb)||%s,state=coalesce(%s,state) WHERE id=%s",
               (Jsonb({'spent': {'steps': 1, 'tokens': tokens}}), state, task))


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
