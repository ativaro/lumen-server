"""Test-only reference of the retired Python mobile stream batch; the native owner serves the route."""
from uuid import UUID
from fastapi import HTTPException
from server.db import connection
from server.mobile_devices import AREAS, AUDIO_KINDS, file_area, task_sources

MAX_CURSOR = 9223372036854775807
REPLAY_LIMIT = 200
KINDS = {
    'document.changed', 'document.deleted', 'collection.renamed',
    'knowledge.permission_changed', 'file.created', 'file.changed', 'file.removed',
    'folder.created', 'folder.changed', 'photos.settings', 'photos.changed', 'project.changed',
    'task.created', 'task.changed', 'task.completed', 'task.rerun',
    'task.artifact_unavailable', 'task.handoff',
}


def resource(db, row, user):
    """Use current object rows, never an event's claimed kind, destination or title."""
    kind, payload = row['kind'], row['payload']
    if kind not in KINDS or not isinstance(payload, dict):
        return None
    try:
        identity = UUID(str(row['project_id'] or payload.get('id', '')))
    except ValueError:
        identity = None
    area = None
    if kind == 'project.changed' and row['project_id']:
        if db.execute('SELECT id FROM project_collections WHERE id=%s', (identity,)).fetchone():
            area = 'projects'
    elif kind.startswith('document.') and identity:
        found = db.execute('SELECT kind FROM documents WHERE id=%s', (identity,)).fetchone()
        if found:
            area = {'note': 'notes', 'memory': 'memory_sync', 'project': 'projects'}[found['kind']]
    elif kind.startswith('file.') and identity:
        found = db.execute('SELECT purpose,lumen_photo_contains(data_owner,folder_id) AS photo FROM files WHERE id=%s', (identity,)).fetchone()
        if found:
            area = file_area(found)
    elif kind == 'photos.changed' and identity and 'photos' in user['capabilities']:
        if db.execute("SELECT 1 FROM files WHERE id=%s AND purpose='user' AND current AND NOT trashed AND lumen_photo_contains(data_owner,folder_id)", (identity,)).fetchone():
            area = 'photos'
    elif kind.startswith('folder.') and identity:
        found = db.execute('SELECT lumen_photo_contains(data_owner,id) AS photo FROM file_folders WHERE id=%s', (identity,)).fetchone()
        if found:
            area = 'photos' if found['photo'] else 'drive'
    elif kind.startswith('task.') and identity and 'tasks' in user['capabilities']:
        found = db.execute('SELECT kind,context_ids,attachments,media_file FROM tasks WHERE id=%s', (identity,)).fetchone()
        if found:
            documents = set(found['context_ids']) | {UUID(str(a['id'])) for a in found['attachments'] if a['kind'] == 'note'}
            files = {UUID(str(a['id'])) for a in found['attachments'] if a['kind'] == 'file'}
            turns = [a for a in found['attachments'] if a['kind'] == 'conversation' and a['mode']=='reference']
            try:
                from server.context import read
                for ref in turns:read(db,ref,metadata_only=True)
            except HTTPException:
                return None
            if found.get('media_file'):
                files.add(found['media_file'])
            if documents and len(db.execute('SELECT id FROM documents WHERE id=ANY(%s::uuid[]) AND NOT deleted', (list(documents),)).fetchall()) != len(documents):
                return None
            if files and len(db.execute('SELECT id FROM files WHERE id=ANY(%s::uuid[]) AND NOT trashed', (list(files),)).fetchall()) != len(files):
                return None
            try:
                task_sources(db, {**found, 'actor_id': user['id'], 'tool_device_id': user['device_id']})
            except HTTPException:
                return None
            area = 'media' if found['kind'] in AUDIO_KINDS else 'tasks'
    elif kind in ('collection.renamed', 'knowledge.permission_changed'):
        area = 'notes'
    elif kind == 'photos.settings':
        area = 'photos'
    if area not in user['capabilities']:
        return None
    result = dict(id=row['id'], kind=kind, area=area)
    if identity:
        result['resource_id'] = str(identity)
    return result


def batch(user, after, revision=None, *, session_hash, scope=None):
    """One short transaction per foreground second; no connection held while idle."""
    # shortcut: per-client outbox checks; share wakeups if foreground concurrency grows.
    with connection() as db:
        current = db.execute(
            '''SELECT d.permissions_revision,d.capabilities FROM sessions s
            JOIN users u ON u.id=s.user_id JOIN devices d ON d.id=s.device_id
            WHERE s.token_hash=%s AND s.user_id=%s AND d.id=%s AND s.expires>now()
            AND u.active AND NOT d.revoked AND d.kind='mobile' FOR SHARE OF s,u,d''',
            (session_hash, user['id'], user['device_id']),
        ).fetchone()
        if not current:
            raise HTTPException(401, 'Bitte anmelden.')
        version = current['permissions_revision']
        if revision is not None and revision != version:
            return dict(revision=version, cursor=after, areas=[], scope=None, frames=[dict(event='permissions', data=dict(reason='changed'))])
        user = {**user, 'capabilities': current['capabilities']}
        areas = [name for name in AREAS if name in user['capabilities']]
        db.execute('SET LOCAL ROLE lumen_app')
        db.execute("SELECT set_config('lumen.user_id',%s,true)", (str(user['id']),))
        # Writers allocate durable IDs under these same locks. Wait for existing
        # writers before advancing, including separately authorized projects.
        keys = [str(r['data_owner']) for r in db.execute('SELECT lumen_data_destinations() AS data_owner ORDER BY data_owner').fetchall()]
        keys += ['project:' + str(r['id']) for r in db.execute('SELECT id FROM project_collections ORDER BY id').fetchall()]
        for key in keys:
            db.execute('SELECT pg_advisory_xact_lock_shared(hashtextextended(%s,0))', (key,))
        bounds = db.execute('SELECT coalesce(max(id),0) AS latest FROM events').fetchone()
        latest = bounds['latest']
        result = dict(revision=version, cursor=after, areas=areas, scope=tuple(keys), frames=[])
        reason = ('initial' if revision is None and after == 0 else 'future' if after > latest
                  else 'scope' if scope is not None and scope != tuple(keys) else None)
        rows = [] if reason else db.execute(
            "SELECT id,left(kind,64) AS kind,jsonb_build_object('id',left(payload->>'id',37)) AS payload,project_id FROM events WHERE id>%s AND id<=%s ORDER BY id LIMIT %s",
            (after, latest, REPLAY_LIMIT + 1),
        ).fetchall()
        if len(rows) > REPLAY_LIMIT:
            reason = 'gap'
        if reason:
            result.update(cursor=latest, frames=[dict(event='reset', data=dict(id=latest, reason=reason, areas=areas))])
            return result
        # A chat can produce many token events. Send only its latest invalidation.
        candidates = {}
        for row in rows:
            if isinstance(row['payload'], dict):
                candidates[(row['kind'].split('.')[0], str(row['project_id'] or row['payload'].get('id', '')))] = row
        invalidations = {}
        for row in candidates.values():
            item = resource(db, row, user)
            if item:
                invalidations[(item['area'], item.get('resource_id'))] = item
        result['frames'] = [dict(event='invalidate', data=item) for item in sorted(invalidations.values(), key=lambda item: item['id'])]
        if rows:
            result['cursor'] = rows[-1]['id']
            if not result['frames'] or result['frames'][-1]['data']['id'] != result['cursor']:
                result['frames'].append(dict(event='cursor', data=dict(id=result['cursor'])))
        return result
