"""Seed Lumen notifications as the backend stores them (one card per source key, push schedule).

Moved from the retired server/notifications.py and notification_delivery.py; tests use it only to
create cards that the native feed, actions and push delivery then read.
"""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from psycopg.types.json import Jsonb

from file_fixtures import event

KINDS = ('message', 'result', 'question', 'decision', 'suggestion', 'problem', 'reminder')


def _plain(value):
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items() if item is not None}
    return value.isoformat() if isinstance(value, datetime) else str(value) if not isinstance(value, (str, int, bool)) else value


def settings(db, user_id):
    row = db.execute('SELECT delivery FROM notification_preferences WHERE user_id=%s FOR SHARE', (user_id,)).fetchone()
    value = {'modes': {}, 'timezone': 'UTC', 'quiet_from': 22, 'quiet_until': 8, 'digest_hour': 9}
    value.update(row['delivery'] if row else {})
    return value


def due(value, kind, now):
    mode = value['modes'].get(kind, 'inbox')
    local = now.astimezone(ZoneInfo(value['timezone']))
    ready = local
    if mode == 'digest':
        ready = local.replace(hour=value['digest_hour'], minute=0, second=0, microsecond=0)
        if ready < local:
            ready += timedelta(days=1)
    start, end = value['quiet_from'], value['quiet_until']
    quiet = start != end and ((start <= ready.hour < end) if start < end else (ready.hour >= start or ready.hour < end))
    if quiet:
        day = ready + timedelta(days=1) if start > end and ready.hour >= start else ready
        ready = day.replace(hour=end, minute=0, second=0, microsecond=0)
    return mode, ready.astimezone(timezone.utc)


def publish(db, user_id, storage, title, body='', *, kind='message', key=None, task_id=None, origin=None,
            attention=False, proactive=False, visible_after=None, delivery=None):
    if kind not in KINDS or not 0 < len(title) <= 300 or len(body) > 2000 or (key is not None and not 0 < len(key) <= 256):
        raise ValueError('Ungültige Lumen-Mitteilung.')
    visible_after = visible_after or datetime.now(timezone.utc)
    row = db.execute('''INSERT INTO notifications(user_id,data_owner,title,body,kind,source_key,task_id,origin,attention,proactive,visible_after)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT(user_id,source_key) WHERE source_key IS NOT NULL DO UPDATE SET
        title=excluded.title,body=excluded.body,kind=excluded.kind,task_id=excluded.task_id,origin=excluded.origin,
        attention=excluded.attention,proactive=excluded.proactive,visible_after=excluded.visible_after,
        updated=clock_timestamp(),read=false,archived=false,resolved=false,snoozed_until=NULL
        WHERE ROW(notifications.title,notifications.body,notifications.kind,notifications.origin,notifications.attention,notifications.task_id,notifications.proactive)
        IS DISTINCT FROM ROW(excluded.title,excluded.body,excluded.kind,excluded.origin,excluded.attention,excluded.task_id,excluded.proactive)
        RETURNING id''', (user_id, storage, title, body, kind, key, task_id, Jsonb(_plain(origin or {})), attention,
                          proactive, visible_after)).fetchone()
    identity = row['id'] if row else db.execute(
        'SELECT id FROM notifications WHERE user_id=%s AND source_key=%s', (user_id, key)).fetchone()['id']
    if row:
        mode, ready = due(delivery or settings(db, user_id), kind, max(datetime.now(timezone.utc), visible_after))
        db.execute('UPDATE notifications SET push_pending=%s,push_after=%s,push_mode=%s WHERE id=%s',
                   (mode != 'inbox', ready, 'digest' if mode == 'digest' else 'immediate', identity))
        event(db, storage, 'notification.created', {'id': identity})
    return identity
