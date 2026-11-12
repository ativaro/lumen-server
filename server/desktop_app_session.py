"""Four paired app sessions; each route and publication uses its own device area."""

import os
from uuid import UUID

from fastapi import HTTPException
from .db import connection
from .identity import digest

APP_AREAS = {'notes': 'notes', 'projects': 'projects', 'code': 'code', 'compose': 'translate', 'audio': 'media',
             'vault': 'vault_sync', 'inbox': 'inbox'}


def origin():
    return os.environ.get('LUMEN_ORIGIN', 'https://localhost:18443')


def authorize(request, user):
    with connection() as db:
        row = db.execute(
            """SELECT a.app FROM desktop_app_logins a JOIN devices d ON d.id=a.device_id
            JOIN sessions s ON s.token_hash=a.session_hash JOIN users u ON u.id=a.user_id
            WHERE a.session_hash=%s AND a.user_id=%s AND a.device_id=%s AND a.consumed
            AND a.origin=%s AND a.permissions_revision=d.permissions_revision
            AND d.user_id=a.user_id AND d.kind='desktop' AND NOT d.revoked AND u.active
            AND CASE a.app WHEN 'compose' THEN 'translate' WHEN 'audio' THEN 'media' WHEN 'vault' THEN 'vault_sync' ELSE a.app END=ANY(d.capabilities)
            AND s.user_id=a.user_id AND s.device_id=d.id AND s.expires>now()""",
            (digest(request.cookies.get("lumen_session", "")), user["id"], user["device_id"], origin()),
        ).fetchone()
    if not row:
        raise HTTPException(403, "Die App-Sitzung ist nicht mehr freigegeben.")
    app = row["app"]
    user["desktop_app"] = app
    user["capabilities"] = [APP_AREAS[app]]
    path = getattr(request.scope.get("route"), "path", "")
    if path.startswith('/uploads/') and request.url.path.startswith('/api/drive/uploads/'):
        path = '/api/drive' + path
    if (request.method, path) == ("POST", "/api/auth/logout"):
        return
    if (request.method, path) == ("GET", "/api/me"):
        return
    if app=='code' and path.startswith('/api/browsers/') and request.path_params.get('kind')=='code':
        from .devices import require
        require(user,'services')
        return
    if app == "inbox":
        from .inbox_rules import CODE_ROUTES,code_actor
        if path in CODE_ROUTES.get(request.method,set()):
            with connection(user['id']) as db:
                code_actor(db,user)
            user['inbox_code']=True
            return
        from .inbox_incoming import reader_access

        if reader_access(request, user, path):
            return
    if app in ("vault", "inbox"):
        from .inbox_routes import ROUTES as inbox_routes

        routes = {
            "vault": {
                "GET": {
                    "/api/vault/unlock-requests/{identity}",
                    "/api/vault/storage",
                    "/api/vault/personal/versions",
                    "/api/vault/personal/versions/{identity}/content",
                    "/api/vault/shared",
                    "/api/vault/shared/{identity}/members",
                    "/api/vault/shared/{identity}/versions",
                    "/api/vault/shared/{identity}/versions/{version}/content",
                    "/api/vault/assistant/catalogue",
                    "/api/vault/assistant/requests",
                    "/api/vault/assistant/requests/{identity}",
                },
                "POST": {
                    "/api/vault/unlock-requests",
                    "/api/vault/unlock-requests/{identity}/consume",
                    "/api/vault/unlock-requests/{identity}/cancel",
                    "/api/vault/unlock-requests/{identity}/decline",
                    "/api/vault/personal/versions/{identity}",
                    "/api/vault/shared",
                    "/api/vault/shared/{identity}/members",
                    "/api/vault/shared/{identity}/versions/{version}",
                    "/api/vault/assistant/requests/{identity}/approve",
                    "/api/vault/assistant/requests/{identity}/decline",
                },
                "PUT": {"/api/vault/assistant/catalogue"},
                "DELETE": {
                    "/api/vault/personal/versions/{identity}",
                    "/api/vault/shared/{identity}/versions/{version}",
                    "/api/vault/assistant/catalogue",
                },
            },
            "inbox": inbox_routes,
        }
        if path in routes[app].get(request.method, set()):
            return
        raise HTTPException(403, "Dieser Zugriff ist für die Lumen-App-Sitzung nicht freigegeben.")
    if app == "audio" and (request.method, path) in {
        ("GET", "/api/media/processing"),
        ("GET", "/api/media/library"),
        ("GET", "/api/media/tasks"),
        ("POST", "/api/media/transcribe"),
        ("POST", "/api/media/script"),
        ("POST", "/api/media/speak"),
        ("GET", "/api/media/sources/{identity}"),
        ("GET", "/api/media/records"),
        ("POST", "/api/media/records"),
        ("GET", "/api/media/records/{identity}"),
        ("PUT", "/api/media/records/{identity}"),
        ("PATCH", "/api/media/records/{identity}/archive"),
        ("POST", "/api/media/recordings"),
        ("GET", "/api/media/recordings/{identity}"),
        ("GET", "/api/media/recordings/{identity}/content"),
        ("GET", "/api/speech/status"),
        ("GET", "/api/voice/status"),
        ("GET", "/api/context/sources"),
        ("POST", "/api/context/preview"),
        ("POST", "/api/context/capability"),
        ("GET", "/api/tasks/{identity}"),
        ("GET", "/api/tasks/{identity}/events"),
        ("GET", "/api/tasks/{identity}/tools"),
        ("GET", "/api/tasks/{identity}/sources"),
        ("GET", "/api/tasks/{identity}/history"),
        ("POST", "/api/tasks/{identity}/cancel"),
    }:
        return  # Every media producer/result reader retains its actual actor transaction.
    if app == "compose" and (request.method, path) in {
        ("POST", "/api/translate"),
        ("GET", "/api/tasks/{identity}"),
        ("POST", "/api/translate/pdf"),
        ("GET", "/api/translate/pdf"),
        ("GET", "/api/translate/pdf/{identity}"),
        ("GET", "/api/translate/pdf/{identity}/{part}"),
        ("POST", "/api/translate/pdf/{identity}/cancel"),
    }:
        return  # The producer and result reader retain their actor transaction.
    if app == "code" and path in {
        "/api/code-library/{identity}/runtime/create",
        "/api/code-library/{identity}/runtime/open",
        "/api/code-library/{identity}/runtime/info",
        "/api/code-library/{identity}/runtime/git",
        "/api/code-library/{identity}/runtime/execution",
        "/api/code-library/{identity}/runtime/execution/check",
        "/api/code-library/{identity}/runtime/models",
        "/api/code-library/{identity}/runtime/parallel",
        "/api/code-library/{identity}/runtime/fork",
        "/api/code-library/{identity}/runtime/merge-fork",
        "/api/code-library/{identity}/runtime/turns/stop",
        "/api/code-library/{identity}/runtime/mode",
        "/api/code-library/{identity}/runtime/targets",
        "/api/code-library/{identity}/runtime/result",
        "/api/code-library/{identity}/runtime/app-result",
        "/api/code-library/{identity}/runtime/app-snapshot",
        "/api/code-library/{identity}/runtime/publish",
        "/api/code-library/{identity}/runtime/launch",
        "/api/code-library/{identity}/runtime/turns",
        "/api/code-library/{identity}/runtime/apply",
        "/api/code-library/{identity}/runtime/{path:path}",
    }:
        return  # The canonical project handlers recheck the actual actor and device.
    if app == "code" and (request.method, path) in {
        ("POST", "/api/drive/uploads/{request_id}"),
        ("PUT", "/api/drive/uploads/{key}"),
        ("GET", "/api/drive/uploads/{key}"),
        ("POST", "/api/drive/uploads/{key}/finish"),
        ("POST", "/api/code-library"),
        ("POST", "/api/code-library/import"),
        ("PUT", "/api/code-library/{identity}"),
        ("POST", "/api/code-library/content/preview"),
        ("POST", "/api/code-library/{identity}/block-runs"),
        ("POST", "/api/code-library/{identity}/block-runs/{run_id}"),
        ("PATCH", "/api/code-library/{identity}/block-trigger"),
        ("POST", "/api/context/capability"),
        ("POST", "/api/context/preview"),
        ("POST", "/api/code-library/block-proposal"),
        ("POST", "/api/code-library/{identity}/block-proposal"),
        ("POST", "/api/code-library/{identity}/block-preview"),
        ("POST", "/api/tasks/{identity}/cancel"),
        ("POST", "/api/tasks/{identity}/proposals"),
        ("POST", "/api/proposals/{identity}/approve"),
        ("POST", "/api/proposals/{identity}/undo"),
        ("DELETE", "/api/proposals/{identity}"),
    }:
        return  # Catalogue writers retain their current app publication lock.
    if app == "projects" and path.startswith("/api/project-collections/{project_id}/tasks"):
        return  # Project-task handlers lock this app, project and optional Code capabilities.
    if app == "projects" and (request.method, path) in {
        ("GET", "/api/project-collections/{identity}/conversations/{turn_id}/file-updates"),
        ("POST", "/api/project-collections/{identity}/conversations/{turn_id}/file-updates"),
        ("POST", "/api/project-collections/{identity}/questions"),
        ("POST", "/api/project-collections/{identity}/capture"),
        ("POST", "/api/tasks"),
        ("POST", "/api/tasks/{identity}/cancel"),
        ("POST", "/api/project-collections/{project_id}/source-preview"),
        ("POST", "/api/project-collections"),
        ("PUT", "/api/project-collections/{identity}"),
        ("POST", "/api/project-collections/{identity}/links"),
        ("DELETE", "/api/project-collections/{identity}/links"),
        ("POST", "/api/project-collections/{identity}/web-links"),
        ("PUT", "/api/project-collections/{identity}/members"),
        ("DELETE", "/api/project-collections/{identity}/members/{member}"),
        ("POST", "/api/projects/{project_id}/items"),
        ("PUT", "/api/projects/{project_id}/items/{identity}"),
        ("PATCH", "/api/projects/{project_id}/items/{identity}/archive"),
        ("GET", "/api/projects/{project_id}/watch"),
        ("GET", "/api/projects/{project_id}/watch/source-options"),
        ("GET", "/api/projects/{project_id}/watch/mcp/{identity}/tools"),
        ("GET", "/api/projects/{project_id}/watch/proposals/{identity}"),
        ("GET", "/api/projects/{project_id}/suggestions"),
        ("PUT", "/api/projects/{project_id}/watch"),
        ("POST", "/api/projects/{project_id}/suggestions/{identity}"),
        ("POST", "/api/projects/{project_id}/suggestions/{identity}/task"),
    }:
        return  # Each writer/reader holds its actual transaction and source rights.
    if app != "notes":
        reads = {
            "projects": {
                "/api/project-collections",
                "/api/project-collections/{identity}",
                "/api/project-collections/{identity}/members",
                "/api/projects/{project_id}",
                "/api/project-collections/resources/search",
                "/api/project-collections/resources/project-task/{identity}",
                "/api/project-collections/{identity}/question-sources",
                "/api/conversations/{identity}",
                "/api/tasks/{identity}",
                "/api/tasks/{identity}/tools",
                "/api/tasks/{identity}/events",
                "/api/tasks/{identity}/history",
            },
            "code": {
                "/api/code-library/content/catalog",
                "/api/context/sources",
                "/api/code-library/{identity}/block-trigger",
                "/api/tasks/{identity}",
                "/api/tasks/{identity}/tools",
                "/api/tasks/{identity}/events",
                "/api/tasks/{identity}/sources",
                "/api/tasks/{identity}/history",
                "/api/tasks/{identity}/proposals",
                "/api/code-library/block-proposal/{task_id}",
                "/api/code-library/{identity}/block-proposal/{task_id}",
                "/api/code-library/{identity}/block-runs",
            },
            "compose": set(),
            "audio": set(),
        }
        if request.method == "GET" and path in reads[app]:
            return
        raise HTTPException(403, "Dieser Zugriff ist für die Lumen-App-Sitzung nicht freigegeben.")
    if path == "/api/documents" and request.method == "POST":
        return  # The document's actual area is checked and locked by the writer.
    if path == "/api/note-collections" and request.method in ("POST", "PATCH", "DELETE"):
        return
    if request.method == "POST" and path in (
        "/api/note-drafts/tags",
        "/api/note-drafts/template",
        "/api/notes/daily",
    ):
        return
    if request.method == "GET":
        if path in ("/api/note-collections", "/api/note-templates", "/api/knowledge-permissions", "/api/notes/trash"):
            return
        if path == "/api/documents" and request.query_params.get("kind", "note") == "note":
            return
    if (request.method == "GET" and path in ("/api/notes/{identity}/versions", "/api/notes/{identity}/versions/{revision}")) or (
        request.method == "POST" and path == "/api/notes/{identity}/restore"
    ):
        try:
            identity = UUID(request.path_params["identity"])
        except (ValueError, KeyError):
            raise HTTPException(404, "Notiz nicht gefunden.") from None
        with connection(user["id"]) as db:
            note = db.execute("SELECT 1 FROM documents WHERE id=%s AND kind='note'", (identity,)).fetchone()
        if note:
            return
        raise HTTPException(404, "Notiz nicht gefunden.")
    if (path == "/api/documents/{identity}" and request.method in ("GET", "PATCH", "DELETE")) or (
        path in ("/api/documents/{identity}/export", "/api/documents/{identity}/connections")
        and request.method == "GET"
    ):
        try:
            identity = UUID(request.path_params["identity"])
        except (ValueError, KeyError):
            raise HTTPException(404, "Notiz nicht gefunden.") from None
        with connection(user["id"]) as db:
            note = db.execute(
                "SELECT 1 FROM documents WHERE id=%s AND kind='note' AND NOT deleted", (identity,)
            ).fetchone()
        if note:
            return
        raise HTTPException(404, "Notiz nicht gefunden.")
    raise HTTPException(403, "Dieser Zugriff ist für die Lumen-App-Sitzung nicht freigegeben.")


def lock(db, user, area):
    if area=='code' and user.get('inbox_code') and user.get('desktop_app')=='inbox':
        from .inbox_rules import code_actor
        code_actor(db,user)
        return
    from psycopg.errors import InsufficientPrivilege
    try:
        if 'desktop_app' in user or 'csrf' in user:
            if APP_AREAS.get(user.get('desktop_app')) != area or not user.get('csrf'):
                raise HTTPException(403, 'Die App-Sitzung ist für diesen Bereich nicht freigegeben.')
            db.execute('SELECT lumen_lock_desktop_session(%s,%s,%s,%s)',
                       (user['device_id'], user['csrf'], origin(), area))
        else:
            # Native tool principals have device grants, never a borrowed web session.
            db.execute('SELECT lumen_lock_desktop_device(%s,%s)', (user['device_id'], area))
    except InsufficientPrivilege:
        raise HTTPException(403, 'Die App-Sitzung oder Gerätefreigabe wurde entzogen.') from None
