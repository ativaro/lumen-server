"""Mobile sessions carry explicit device grants; unclassified routes fail closed."""

import secrets
from uuid import UUID, uuid4
from fastapi import HTTPException
from .db import connection
from .identity import digest

AREAS = ('notes', 'memory', 'memory_sync', 'drive', 'drive_sharing', 'photos', 'vault_sync', 'tasks', 'artifacts', 'projects', 'code', 'notifications', 'translate', 'media', 'services', 'inbox', 'household', 'backup', 'device_control')
PHOTO_KINDS = ('photo_process', 'photo_analyze', 'photo_edit', 'photo_ocr')
TOOL_AREAS = {
    **{name:('services',) for name in ('lumen_browser_sessions','lumen_browser_start','lumen_browser_tools','lumen_browser_call','lumen_browser_close')},
    **{name: ('inbox',) for name in (
        'lumen_inbox_accounts', 'lumen_inbox_folders', 'lumen_inbox_organized', 'lumen_inbox_read', 'lumen_inbox_attachment_read',
        'lumen_inbox_search', 'lumen_inbox_thread', 'lumen_inbox_recipients', 'lumen_inbox_labels',
        'lumen_inbox_organize', 'lumen_inbox_rule_prepare', 'lumen_inbox_draft',
        'lumen_inbox_rule_sources','lumen_inbox_tasks','lumen_inbox_rule_templates','lumen_inbox_task_create','lumen_inbox_contacts','lumen_inbox_contact_save','lumen_inbox_contact_archive',
    )},
    "lumen_inbox_calendars": ("inbox",),
    "lumen_inbox_calendar_events": ("inbox",),
    "lumen_inbox_calendar_search": ("inbox",),
    "lumen_inbox_calendar_availability": ("inbox",),
    "lumen_inbox_calendar_propose": ("inbox",),
    "lumen_inbox_calendar_edit": ("inbox",),
    "lumen_app_diagnose": ("tasks",),
    "lumen_devices_list": ("device_control",),
    "lumen_desktop_check": ("device_control",),
    "lumen_desktop_result": ("device_control",),
    "lumen_desktop_diagnose": ("device_control",),
    "lumen_desktop_diagnostic_result": ("device_control",),
    "lumen_desktop_wake": ("device_control",),
    "lumen_media_list": ("media",),
    "lumen_media_script": ("media",),
    "lumen_media_transcribe": ("media", "drive"),
    "lumen_media_result": ("media",),
    "lumen_media_speak": ("media",),
    "lumen_projects_list": ("projects",),
    "lumen_project_read": ("projects",),
    "lumen_project_source_read": ("projects",),
    "lumen_project_source_describe": ("projects",),
    "lumen_project_resources": ("projects",),
    "lumen_project_watch_read": ("projects",),
    "lumen_project_watch_propose": ("projects",),
    "lumen_project_watch_control": ("projects",),
    "lumen_observations_list": ("tasks",),
    "lumen_observation_read": ("tasks",),
    "lumen_observation_propose": ("tasks",),
    "lumen_observation_control": ("tasks",),
    "lumen_notifications_list": ("notifications",),
    "lumen_notification_remind": ("notifications",),
    "lumen_notification_state": ("notifications",),
    "lumen_notification_send": ("notifications",),
    "lumen_web_read": ("tasks",),
    "lumen_web_search": ("tasks",),
    "lumen_wait": ("tasks",),
    "lumen_weather_places": ("tasks",),
    "lumen_weather_forecast": ("tasks",),
    "lumen_tasks_list": ("tasks",),
    "lumen_conversation_read": ("tasks",),
    "lumen_notes_search": ("notes",),
    "lumen_notes_read": ("notes",),
    "lumen_notes_create": ("notes",),
    "lumen_notes_propose_edit": ("notes",),
    "lumen_notes_propose_connections": ("notes",),
    "lumen_memory_list": ("memory",),
    "lumen_memory_read": ("memory",),
    "lumen_memory_propose": ("memory",),
    "lumen_memory_forget": ("memory",),
    "lumen_vault_entries": ("vault_sync",),
    "lumen_vault_request": ("vault_sync",),
    "lumen_vault_http_request": ("vault_sync",),
    "lumen_vault_request_status": ("vault_sync",),
    "lumen_vault_status": ("vault_sync",),
    "lumen_vault_mcp_propose": ("services", "vault_sync"),
    "lumen_vault_mcp_status": ("services", "vault_sync"),
    "lumen_drive_pdf_export": ("drive",),
    "lumen_drive_info": ("drive",),
    "lumen_drive_edit": ("drive",),
    "lumen_drive_copy": ("drive",),
    "lumen_drive_search": ("drive",),
    "lumen_files_search": ("drive",),
    "lumen_files_read": ("drive", "photos", "artifacts"),
    "lumen_files_describe": ("drive", "photos", "artifacts"),
    "lumen_files_versions": ("drive", "photos", "artifacts"),
    "lumen_drive_folders": ("drive",),
    "lumen_drive_create_folder": ("drive", "photos"),
}


AUDIO_KINDS = ('transcription', 'speech', 'radio_script', 'meeting_summary')


def file_area(row):
    return 'photos' if row['photo'] or row['purpose'] == 'photo_locked' else {
        'note_asset': 'notes', 'task_result': 'artifacts', 'context': 'tasks'
    }.get(row['purpose'], 'drive')


def tool_areas(name):
    if name not in TOOL_AREAS:
        raise HTTPException(403, 'Dieses Werkzeug ist für mobile Geräte nicht freigegeben.')
    return TOOL_AREAS[name]


def bind(db, user_id, csrf, identity=None, target_device_id=None, target_revision=None):
    identity = identity or uuid4()
    device_id = target_device_id or identity
    db.execute('SELECT id FROM users WHERE id=%s FOR UPDATE', (user_id,))
    if target_device_id:
        from .device_lifecycle import reconnect_target
        reconnect_target(db, device_id, user_id, 'mobile', target_revision)
    if db.execute("SELECT count(*) n FROM devices WHERE user_id=%s AND NOT revoked AND id!=%s", (user_id,device_id)).fetchone()['n'] >= 20:
        raise HTTPException(409, 'Zuerst eine nicht mehr benötigte Geräteverbindung trennen.')
    if target_device_id:
        db.execute('DELETE FROM sessions WHERE device_id=%s', (device_id,))
        db.execute('DELETE FROM mobile_push_tokens WHERE device_id=%s', (device_id,))
        db.execute('''UPDATE devices SET revoked=false,disconnected_at=NULL,last_seen=NULL,
            permissions_revision=permissions_revision+1 WHERE id=%s''', (device_id,))
    else:
        db.execute("INSERT INTO devices(id,user_id,name,token_hash,capabilities,kind) VALUES(%s,%s,'Lumen Mobile',%s,%s,'mobile')",
                   (identity, user_id, 'mobile-session:' + str(identity), list(AREAS)))
    revoke = secrets.token_urlsafe(32)
    db.execute('UPDATE sessions SET device_id=%s,mobile_id=%s,revoke_hash=%s WHERE user_id=%s AND csrf=%s',
               (device_id, identity, digest(revoke), user_id, csrf))
    return revoke


def area(user, name):
    from .devices import require
    require(user, name)


def lock(db, user, name):
    if user.get('device_kind') == 'desktop':
        from .desktop_app_session import lock as lock_desktop
        return lock_desktop(db, user, name)
    if user.get('device_kind') == 'mobile':
        from psycopg.errors import InsufficientPrivilege
        try:
            db.execute('SELECT lumen_lock_mobile(%s,%s)', (user['device_id'], name))
        except InsufficientPrivilege:
            raise HTTPException(403, 'Die Gerätefreigabe wurde entzogen.') from None


def object_id(request):
    try:
        return UUID(request.path_params['identity'])
    except (ValueError, KeyError):
        raise HTTPException(404, 'Eintrag nicht gefunden.') from None


def authorize(request, user):
    path = getattr(request.scope.get('route'), 'path', '')
    # This router is included under /api; FastAPI retains its local path.
    if path == '/devices/{identity}/data-access':
        path = '/api' + path
    # The upload router is nested under Drive; scope.route keeps its local path.
    if path in ('/uploads/{request_id}', '/uploads/{key}', '/uploads/{key}/finish', '/uploads/{request_id}/review', '/uploads/{request_id}/adopt') and request.url.path.startswith('/api/drive/uploads/'):
        path = '/api/drive' + path
    method = request.method
    if path.startswith('/api/browsers/'):
        area(user,'services')
        area(user,'code' if request.path_params.get('kind')=='code' else 'tasks')
        return
    from .mobile_app_routes import areas
    if required_areas := areas(method, path):
        for name in required_areas:
            area(user, name)
        return
    if (method, path) in {('GET','/api/me'), ('POST','/api/auth/logout'), ('POST','/api/auth/mobile/revocation'), ('PUT','/api/auth/mobile/renewal'), ('GET','/api/mobile/catalog'), ('GET','/api/mobile/events/stream')}:
        return
    if path == '/api/mobile/push' and method in ('GET', 'PUT', 'DELETE'):
        area(user, 'notifications')
        return
    if (method, path) in {('GET','/api/notifications/{identity}/context'), ('POST','/api/notifications/{identity}/reply')}:
        area(user, 'notifications'); area(user, 'tasks'); return
    if path=='/api/notifications/{identity}/run' and method=='GET':
        area(user,'notifications');area(user,'code');return
    if path == '/api/notifications/{identity}/decision' and method in ('GET','POST'):
        area(user, 'notifications'); area(user, 'services'); return
    if method=='GET' and path in ('/api/notifications/feed','/api/notifications/{identity}'):
        area(user,'notifications'); return
    if path in ('/api/notifications/preferences','/api/notifications/delivery') and method in ('GET', 'PUT'):
        area(user, 'notifications')
        return
    required = None
    if path == '/api/documents':
        kind = request.query_params.get('kind', 'note') if method == 'GET' else 'note'
        required = {'note':'notes', 'memory':'memory_sync', 'project':'projects'}.get(kind)
    elif path in ('/api/documents/{identity}', '/api/documents/{identity}/export'):
        with connection(user['id']) as db:
            row = db.execute('SELECT kind FROM documents WHERE id=%s', (object_id(request),)).fetchone()
        if not row:
            raise HTTPException(404, 'Eintrag nicht gefunden.')
        required = {'note':'notes', 'memory':'memory_sync', 'project':'projects'}.get(row['kind'])
    elif path in ('/api/note-collections', '/api/note-drafts/tags', '/api/note-templates', '/api/note-drafts/template', '/api/notes/daily'):
        required = 'notes'
    elif path == '/api/memory/preferences':
        required = 'memory_sync'
    elif (method, path) == ('POST','/api/files'):
        # The parsed destination is checked again by accept_upload, including retries.
        required = 'drive' if 'drive' in user['capabilities'] else 'photos'
    elif method == 'GET' and path in ('/api/drive/inventory', '/api/drive/browse'):
        required = 'drive'
    elif path in ('/api/files/{identity}', '/api/files/{identity}/content', '/api/files/{identity}/favorite',
                  '/api/files/{identity}/access', '/api/files/{identity}/activity',
                  '/api/files/{identity}/versions', '/api/files/{identity}/restore', '/api/files/{identity}/save'):
        with connection(user['id']) as db:
            row = db.execute('SELECT purpose,lumen_photo_contains(data_owner,folder_id) AS photo FROM files WHERE id=%s', (object_id(request),)).fetchone()
        if not row:
            raise HTTPException(404, 'Datei nicht gefunden.')
        required = file_area(row)
    elif path in ('/api/photos','/api/photos/settings','/api/photos/albums','/api/photos/thumbnails','/api/photos/{identity}/{kind}') and method == 'GET':
        required = 'photos'
    elif path in {
        '/api/vault/unlock-requests', '/api/vault/unlock-requests/{identity}/approve',
        '/api/vault/unlock-requests/{identity}/decline',
        '/api/vault/personal/versions', '/api/vault/personal/versions/{identity}',
        '/api/vault/personal/versions/{identity}/content', '/api/vault/shared',
        '/api/vault/shared/{identity}/members', '/api/vault/shared/{identity}/versions',
        '/api/vault/shared/{identity}/versions/{version}', '/api/vault/shared/{identity}/versions/{version}/content',
        '/api/vault/assistant/catalogue', '/api/vault/assistant/requests',
        '/api/vault/assistant/requests/{identity}', '/api/vault/assistant/requests/{identity}/approve',
        '/api/vault/assistant/requests/{identity}/decline',
    } or (method, path) == ('GET','/api/vault/storage'):
        required = 'vault_sync'
    elif (method, path) in {('GET','/api/conversations'),('GET','/api/conversations/{identity}'),('GET','/api/tasks/{identity}/history'),('POST','/api/tasks')}:
        required = 'tasks'
    if (method, path) == ('GET', '/api/media/processing') or path in ('/api/media/library', '/api/media/tasks', '/api/media/transcribe', '/api/media/script', '/api/media/speak', '/api/speech/status', '/api/voice/status', '/api/media/records', '/api/media/records/{identity}', '/api/media/records/{identity}/archive'):
        required = 'media'
        if method != 'GET' or path in ('/api/media/tasks', '/api/media/records', '/api/media/records/{identity}'):
            area(user, 'tasks')
    if path in ('/api/tasks/{identity}', '/api/tasks/{identity}/history', '/api/tasks/{identity}/tools', '/api/tasks/{identity}/proposals'):
        with connection(user['id']) as db:
            job = db.execute('SELECT * FROM tasks WHERE id=%s', (object_id(request),)).fetchone()
        if job and job['kind'] in (*AUDIO_KINDS, *PHOTO_KINDS):
            area(user, 'tasks')
            area(user, 'photos' if job['kind'] in PHOTO_KINDS else 'media')
            with connection(user['id']) as db:
                task_sources(db, {**job, 'actor_id': user['id'], 'tool_device_id': user['device_id']})
    if method == 'GET':
        if path in ('/api/tasks', '/api/tasks/{identity}', '/api/tasks/{identity}/tools', '/api/tasks/{identity}/proposals'):
            required = 'tasks'
        elif path in ('/api/project-collections', '/api/project-collections/{identity}'):
            required = 'projects'
        elif path in ('/api/code-library', '/api/code-library/{identity}', '/api/code-library/{identity}/document', '/api/code-library/{identity}/block-runs', '/api/code-library/{identity}/sources'):
            required = 'code'
        elif path == '/api/notifications':
            required = 'notifications'
    if method == 'POST' and path == '/api/notifications/{identity}':
        required = 'notifications'
    if (method, path) in {('POST','/api/proposals/{identity}/approve'), ('DELETE','/api/proposals/{identity}')} :
        required = 'tasks'  # The proposal handler also checks and locks its concrete target area.
    if method == 'POST' and path == '/api/translate':
        area(user, 'tasks')
        required = 'translate'
    if path=='/api/project-collections/{identity}/conversations/{turn_id}/file-updates':
        area(user,'tasks')
        required='projects'
    if path.startswith('/api/project-collections/{project_id}/tasks'):
        required='projects'
    if not required:
        raise HTTPException(403, 'Dieser Bereich ist für dieses mobile Gerät nicht freigegeben.')
    area(user, required)


def task_scope(task):
    if not task.get('tool_device_id'):
        return None
    with connection() as db:
        row = db.execute('SELECT kind,revoked,permissions_revision,capabilities,EXISTS(SELECT 1 FROM sessions s WHERE s.device_id=devices.id AND s.expires>now()) AS signed_in FROM devices WHERE id=%s AND user_id=%s',
                         (task['tool_device_id'], task['actor_id'])).fetchone()
    if not row or row['kind'] != 'mobile':
        return None
    if row['revoked'] or not row['signed_in'] or 'tasks' not in row['capabilities']:
        raise RuntimeError('Mobile Gerätefreigabe entzogen.')
    version = row['permissions_revision']
    if task.setdefault('_mobile_permissions_revision', version) != version:
        raise RuntimeError('Mobile Gerätefreigaben geändert. Auftrag erneut starten.')
    return set(row['capabilities'])


def task_sources(db, task):
    scopes = task_scope(task)
    if scopes is None:
        return
    kinds = db.execute('SELECT DISTINCT kind FROM documents WHERE id=ANY(%s::uuid[])', (task['context_ids'],)).fetchall()
    required = {'translate'} if task.get('kind') == 'text_transform' else {'media'} if task.get('kind') in AUDIO_KINDS else {'photos'} if task.get('kind') in PHOTO_KINDS else set()
    if task.get('kind') in PHOTO_KINDS:
        if not task.get('media_file'):
            raise HTTPException(403, 'Der Fotoauftrag hat keine freigegebene Quelle.')
        from .photos import original
        owner = task.get('data_owner')
        original(task['media_file'], {'id': task['actor_id']}, owner)
    if task.get('kind') == 'text_transform' and task.get('id'):
        # Only an immutable server-created Code proof replaces the Translate grant.
        # A caller-supplied kind or idempotency prefix is never sufficient.
        bound = db.execute('SELECT lumen_lock_code_plan_task(%s) AS valid', (task['id'],)).fetchone()['valid']
        if bound:
            required = {'code', 'tasks'}
    required |= {{'note':'notes','memory':'memory','project':'projects'}[r['kind']] for r in kinds}
    areas={'note':'notes','file':None,'conversation':'tasks','inbox':'inbox'}
    if any(a['kind'] not in areas for a in task['attachments']):
        raise HTTPException(403,'Unbekannte Kontextart für dieses mobile Gerät.')
    required |= {areas[a['kind']] for a in task['attachments'] if areas[a['kind']] is not None}
    from .context import read
    for ref in task['attachments']:
        if ref['kind'] == 'conversation' and ref['mode'] == 'reference':
            read(db, ref, metadata_only=True, destination=task.get('data_owner'))
    files = [a['id'] for a in task['attachments'] if a['kind'] == 'file']
    if task.get('media_file'):
        files.append(task['media_file'])
    if files:
        rows = db.execute('SELECT id,version,trashed,purpose,lumen_photo_contains(data_owner,folder_id) AS photo FROM files WHERE id=ANY(%s::uuid[])', (files,)).fetchall()
        visible = {str(row['id']): row for row in rows if not row['trashed']}
        if set(map(str,files)) != set(visible):
            raise HTTPException(403, 'Eine Kontextdatei ist nicht mehr freigegeben.')
        for ref in task['attachments']:
            if ref['kind']=='file' and visible[str(ref['id'])]['version']!=ref['revision']:
                raise HTTPException(409, 'Die gewählte Kontextdatei wurde geändert. Bitte erneut auswählen.')
        required |= {file_area(r) for r in visible.values()}
    if not required <= scopes:
        raise HTTPException(403, 'Kontext ist für dieses mobile Gerät nicht freigegeben.')
