"""Reviewed native-app routes; new server endpoints are never granted implicitly."""

ROUTES: dict[tuple[str, str], tuple[str, ...]] = {}


def permit(area, methods, *paths, extra=()):
    for method in methods.split():
        for path in paths:
            ROUTES[method, path] = (area, *extra)


permit('projects', 'POST', '/api/project-collections',
       '/api/project-collections/{identity}/links', '/api/project-collections/{identity}/web-links')
permit('projects', 'PUT', '/api/project-collections/{identity}', '/api/project-collections/{identity}/members')
permit('projects', 'DELETE', '/api/project-collections/{identity}/links', '/api/project-collections/{identity}/members/{member}')
permit('projects', 'GET', '/api/project-collections/resources/search', '/api/project-collections/resources/project-task/{identity}',
       '/api/project-collections/{identity}/members', '/api/project-collections/{identity}/question-sources',
       '/api/projects/{project_id}', '/api/projects/{project_id}/items/{identity}/runs')
permit('projects', 'POST', '/api/project-collections/{identity}/questions', extra=('tasks',))
permit('projects', 'POST', '/api/projects/{project_id}/items')
permit('projects', 'PUT', '/api/projects/{project_id}/items/{identity}')
permit('projects', 'PATCH', '/api/projects/{project_id}/items/{identity}/archive')
permit('projects', 'POST', '/api/projects/{project_id}/items/{identity}/runs', extra=('tasks',))
permit('notes', 'GET', '/api/notes/trash', '/api/notes/{identity}/versions', '/api/notes/{identity}/versions/{revision}')
permit('notes', 'POST', '/api/notes/{identity}/restore')
permit('memory_sync', 'GET', '/api/memory/search', '/api/memory/search-status',
       '/api/memory/review', '/api/memory/learning-status')
permit('memory_sync', 'POST', '/api/memory/permissions')
permit('drive', 'GET', '/api/drive/documents/status', '/api/drive/documents/search', '/api/drive/documents/{identity}/content', '/api/files', '/api/file-folders', '/api/file-destinations', '/api/files-storage',
       '/api/drive/shares/{kind}/{identity}', '/api/drive/uploads/{key}')
permit('drive', 'POST', '/api/file-folders',
       '/api/drive/uploads/{request_id}', '/api/drive/uploads/{key}/finish',
       '/api/drive/uploads/{request_id}/review', '/api/drive/uploads/{request_id}/adopt')
permit('drive', 'POST', '/api/drive/shares/{kind}/{identity}', extra=('drive_sharing',))
permit('drive', 'PATCH', '/api/file-folders/{identity}')
permit('drive', 'PUT', '/api/drive/uploads/{key}')
permit('drive', 'DELETE', '/api/drive/uploads/{key}')
permit('drive', 'DELETE', '/api/drive/shares/{kind}/{identity}/{share}', extra=('drive_sharing',))
permit('code', 'POST', '/api/code-library', '/api/code-library/{identity}/runs',
       '/api/code-library/{identity}/block-preview', '/api/code-library/{identity}/block-runs',
       '/api/code-library/{identity}/block-runs/{run_id}', '/api/code-library/{identity}/sources',
       '/api/code-library/{identity}/source-drafts', '/api/code-library/{identity}/coding-runs',
       '/api/code-library/{identity}/coding-runs/{run_id}/apply',
       '/api/code-library/{identity}/tool-test', extra=('tasks',))
permit('code', 'PUT', '/api/code-library/{identity}')
permit('code', 'GET', '/api/code-library/content/catalog')
permit('code', 'GET', '/api/code-library/app-drafts/{operation_id}')
permit('code', 'POST', '/api/code-library/content/preview', extra=('tasks',))
permit('code', 'GET', '/api/code-library/{identity}/block-runs', '/api/code-library/{identity}/sources',
       '/api/code-library/{identity}/coding-runs', '/api/code-library/{identity}/coding-runs/{run_id}',
       '/api/code-library/{identity}/block-trigger', '/api/code-library/{identity}/tool-usages')
permit('code', 'PATCH', '/api/code-library/{identity}/block-trigger')
permit('code', 'GET', '/api/code-library/event-catalog', '/api/code-library/event-sources')
permit('code', 'POST', '/api/code-library/{identity}/event-test', extra=('tasks',))
permit('code', 'GET', '/api/code-library/capabilities')
permit('code', 'GET', '/api/code-library/{identity}/code-document', '/api/code-library/{identity}/published-app')
permit('code', 'GET', '/api/code-library/{identity}/app-tests')
permit('code', 'PUT', '/api/code-library/{identity}/app-tests', extra=('tasks',))
permit('code', 'POST', '/api/code-library/{identity}/publish-app', '/api/code-library/{identity}/source-drafts',
       '/api/code-library/{identity}/app-source', extra=('tasks',))
permit('code', 'POST', '/api/code-library/{identity}/app-note', extra=('tasks', 'notes'))
permit('code', 'POST', '/api/code-library/{identity}/app-reminder', extra=('tasks', 'projects', 'notifications'))
permit('code', 'GET', '/api/code-library/creation-plan/{identity}', extra=('tasks',))
permit('code', 'POST', '/api/code-library/creation-plan', '/api/code-library/block-proposal', extra=('tasks',))
permit('code', 'GET', '/api/code-library/block-proposal/{task_id}', extra=('tasks',))
permit('code', 'POST', '/api/code-library/service-inputs/{identity}', extra=('tasks', 'services'))
permit('code', 'DELETE', '/api/code-library/service-inputs/{identity}/events', extra=('tasks', 'services'))
permit('code', 'GET POST', '/api/routines')
permit('code', 'PUT PATCH DELETE', '/api/routines/{identity}')
permit('code', 'POST', '/api/routines/preview', extra=('tasks',))
permit('code', 'POST', '/api/routines/{identity}/runs', extra=('tasks',))
permit('code', 'GET', '/api/routines/{identity}/history', '/api/routines/{identity}/findings')
permit('tasks', 'GET', '/api/context/sources')
permit('tasks', 'POST', '/api/context/preview', '/api/context/capability')
permit('tasks', 'POST', '/api/tasks/{identity}/cancel', '/api/tasks/{identity}/rerun')
permit('photos', 'GET', '/api/photos/collections', '/api/photos/albums/{identity}', '/api/photos/places',
       '/api/photos/{identity}', '/api/photos/editing', '/api/photos/{identity}/variants',
       '/api/photos/text-recognition', '/api/photos/{identity}/text', '/api/photos/duplicates',
       '/api/photos/series', '/api/photos/comparisons', '/api/photos/{identity}/similar',
       '/api/photos/discover', '/api/photos/discover/people', '/api/photos/discover/photo/{identity}',
       '/api/photos/locked', '/api/photos/locked/assets', '/api/photos/locked/assets/{identity}/header',
       '/api/photos/locked/assets/{identity}/content', '/api/photos/imports', '/api/photos/imports/{identity}',
       '/api/photos/{identity}/labels')
permit('photos', 'POST', '/api/photos/albums', '/api/photos/organize', '/api/photos/comparisons',
       '/api/photos/locked', '/api/photos/locked/assets/{identity}/move-in', '/api/photos/locked/assets/{identity}/move-out',
       '/api/photos/imports', '/api/photos/imports/{identity}/start', '/api/photos/discover/people/{identity}/merge')
permit('photos', 'POST', '/api/photos/{identity}/text', '/api/photos/{identity}/variants',
       '/api/photos/{identity}/prepare', '/api/photos/{identity}/process', '/api/photos/discover/analyze/{identity}', extra=('tasks',))
permit('photos', 'POST', '/api/photos/text/{task_id}/note', extra=('notes', 'tasks'))
permit('photos', 'PATCH', '/api/photos/albums/{identity}', '/api/photos/locked',
       '/api/photos/locked/assets/{identity}', '/api/photos/discover/people/{identity}', '/api/photos/discover/faces/{identity}')
permit('photos', 'PUT', '/api/photos/albums/{identity}/items', '/api/photos/locked/assets/{identity}',
       '/api/photos/discover/photo/{identity}/categories', '/api/photos/discover/faces/{identity}/visibility',
       '/api/photos/{identity}/labels')
permit('photos', 'DELETE', '/api/photos/albums/{identity}')
permit('inbox', 'GET', '/api/inbox/targets', '/api/inbox/accounts', '/api/inbox/drafts',
       '/api/inbox/tasks', '/api/inbox/tasks/{identity}', '/api/inbox/tasks/{identity}/content',
       '/api/inbox/accounts/{identity}/messages', '/api/inbox/accounts/{identity}/folders',
       '/api/inbox/accounts/{identity}/messages/{uid}', '/api/inbox/accounts/{identity}/messages/{uid}/attachments/{part}',
       '/api/calendar/accounts', '/api/calendar/accounts/{identity}/calendars',
       '/api/calendar/accounts/{identity}/events', '/api/calendar/proposals')
permit('inbox', 'POST', '/api/inbox/drafts', '/api/inbox/drafts/{identity}/approve', '/api/inbox/drafts/{identity}/decline',
       '/api/calendar/proposals', '/api/calendar/proposals/{identity}/approve', '/api/calendar/proposals/{identity}/decline')
permit('inbox', 'PATCH', '/api/inbox/tasks/{identity}')
permit('household', 'GET', '/api/household')
permit('household', 'PUT', '/api/household/{identity}')
permit('backup', 'GET', '/api/backups/catalogue', '/api/backups/overview', '/api/backups/devices', '/api/backups/{device}/usage',
       '/api/backups/{device}/retention-preview', '/api/backups/recovery')
permit('backup', 'POST', '/api/backups/{device}/snapshots/{snapshot}/mark', '/api/backups/{source}/recovery')
permit('backup', 'DELETE', '/api/backups/recovery/{identity}')
permit('device_control', 'GET', '/api/devices', '/api/managed-devices', '/api/devices/{identity}/disconnection',
       '/api/devices/{identity}/data-access', '/api/devices/{device}/managers', '/api/device-management/{identity}')
permit('device_control', 'POST', '/api/device-management', '/api/devices/{identity}/backup-disposition')
permit('device_control', 'DELETE', '/api/devices/{identity}')
permit('device_control', 'PUT', '/api/devices/{identity}/data-access', '/api/devices/{identity}/permissions')
permit('device_control', 'GET', '/api/desktop-actions', '/api/desktop-actions/{identity}',
       '/api/device-diagnostics/{identity}', '/api/device-pairings/{identity}', '/api/device-schedules')
permit('device_control', 'POST', '/api/device-diagnostics', '/api/device-pairings',
       '/api/devices/{identity}/wake', '/api/desktop-actions/{identity}/dismiss')
permit('device_control', 'PUT DELETE', '/api/devices/{identity}/wake')
permit('device_control', 'PUT DELETE', '/api/device-schedules/{identity}')
permit('device_control', 'DELETE', '/api/device-pairings/{identity}', '/api/auth/mobile/sessions/{identity}')


def areas(method, path):
    return ROUTES.get((method, path))

permit('code', 'GET', '/api/code-library/{identity}/versions', '/api/code-library/{identity}/versions/{version}')
permit('code', 'POST', '/api/code-library/app-drafts', '/api/code-library/{identity}/app-commit')
permit('code', 'GET PUT DELETE', '/api/code-library/{identity}/app-draft')
permit('code', 'POST', '/api/code-library/{identity}/app-change', extra=('tasks',))

permit('drive', 'PUT', '/api/drive/documents/settings')
permit('drive', 'POST', '/api/drive/documents/retry')

permit('drive', 'POST', '/api/files/{identity}/copy')

permit('drive', 'POST', '/api/drive/documents/export')
