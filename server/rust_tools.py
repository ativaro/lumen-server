"""Bounded local dispatch; no HTTP endpoint, model-selected executable or identity."""

import json
import hashlib
from contextlib import nullcontext
import math
import os
import re
from pathlib import Path
import subprocess
import sys
import tempfile

from fastapi import HTTPException

from .db import connection

def task_context(task, name, arguments):
    return _run(name, dict(parent=os.getpid(), name=name, task=str(task['id']), generation=task['generation'],
                device=str(task['tool_device_id']) if task.get('tool_device_id') else None,
                arguments=arguments), mode='task-context')


def execute(task, name, arguments, call_id):
    from .desktop_app_tasks import lock
    from .service_tasks import guard

    if task.get('watch_snapshot') and name in ('lumen_notes_create', 'lumen_inbox_draft'):
        if not task.get('_observation_guard'):
            raise HTTPException(409, 'Der aktuelle Beobachtungskontext fehlt.')
        return _run('routines', dict(operation='prepare', task=str(task['id']),
            generation=task['generation'], call=str(call_id), feedback_guard=task['_observation_guard'],
            name=name, arguments=arguments), mode='routine-jobs')
    if task.get("id") and name in ("lumen_wait", "lumen_tasks_list", "lumen_conversation_read"):
        return task_context(task, name, arguments)
    mode = "inbox-draft" if name == "lumen_inbox_draft" else "note-create" if name == "lumen_notes_create" else "document-read" if name in ("lumen_files_read", "lumen_files_describe", "lumen_project_source_read", "lumen_project_source_describe") else "pdf-export" if name == "lumen_drive_pdf_export" else "tool"
    if not task.get("id"):
        from .assistant_tools import TOOLS

        if not task.get("tool_device_id") or TOOLS[name]["writes"]:
            raise HTTPException(403, "Änderungen benötigen einen Serverauftrag.")
        return _run(name, dict(device=str(task["tool_device_id"]), name=name, arguments=arguments), mode=mode)
    with connection(task["actor_id"]) as db:
        if name == "lumen_drive_copy":
            db.execute("SET LOCAL idle_in_transaction_session_timeout='270s'")
        lock(db, task["id"])
        guard(db, task["id"], {"id": task["actor_id"]}, task["generation"], ("running",))
        receipt = db.execute(
            "SELECT name,arguments FROM assistant_tool_calls WHERE id=%s AND task_id=%s "
            "AND actor_id=%s AND state='started' AND data_owner=%s FOR SHARE",
            (call_id, task["id"], task["actor_id"], task["data_owner"]),
        ).fetchone()
        expected = receipt["arguments"] if receipt else None
        if receipt and (mode == "document-read" or name == "lumen_inbox_read"):
            from .assistant_tools import TOOLS
            model = TOOLS[name]["model"]
            expected = model.model_validate(expected).model_dump(mode="json")
            arguments = model.model_validate(arguments).model_dump(mode="json")
        if not receipt or receipt["name"] != name or expected != arguments:
            raise HTTPException(409, "Die Werkzeugquittung passt nicht zum aktiven Auftrag.")
        if name in ("lumen_notes_propose_edit", "lumen_notes_propose_connections"):
            from .assistant_tools import principal
            from .proposals import _task_write, _target_access
            device = _task_write(db, task["id"], principal(task))
            _target_access(db, device, {"kind": "note"})
        invocation = dict(task=str(task["id"]), call=str(call_id), generation=task["generation"])
        if mode == "document-read":
            invocation["attachment"] = next((ref for ref in task.get("attachments", []) if ref["kind"] == "file" and str(ref["id"]) == arguments["id"]), None)
        if mode not in ("document-read", "pdf-export", "text-transform", "note-create", "inbox-draft") and name not in (
                "lumen_inbox_task_create", "lumen_inbox_read", "lumen_inbox_folders", "lumen_inbox_search",
                "lumen_inbox_attachment_read", "lumen_web_search", "lumen_web_read", "lumen_weather_places",
                "lumen_weather_forecast"):
            return _run(name, invocation, mode=mode)
    # Source reads release task locks during I/O so cancellation can commit.
    result = _run(name, invocation, mode=mode)
    with connection(task["actor_id"]) as db:
        lock(db, task["id"])
        guard(db, task["id"], {"id": task["actor_id"]}, task["generation"], ("running",))
    return result


def database_url(value):
    if value.startswith(("postgresql://", "postgres://")):
        return value
    from psycopg.conninfo import conninfo_to_dict
    from urllib.parse import urlencode

    return "postgresql://localhost/?" + urlencode(conninfo_to_dict(value))


def _photo_diagnostics(raw, task):
    phases = {"database.connect", "database.close", "publish.authorize", "publish.outputs", "publish.commit",
              "object.reserve", "object.write", "storage.connect", "storage.authorize", "storage.digest",
              "storage.reserve", "storage.write", "storage.verify"}
    try:
        data = json.loads(raw)
        def number(value):
            return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= 260000
        if (data.get("event") != "photo.publication" or data.get("task_id") != task
            or not number(data.get("elapsed_ms")) or type(data.get("success")) is not bool
            or not isinstance(data.get("phases_ms"), list) or len(data["phases_ms"]) > 64):
            return
        values = [row for row in data["phases_ms"] if isinstance(row, list) and len(row) == 2
                  and row[0] in phases and number(row[1])]
        print(json.dumps(dict(event="photo.publication", entry_point="photo-publish",
            task_id=task, elapsed_ms=data["elapsed_ms"], success=data["success"], phases_ms=values)), file=sys.stderr, flush=True)
    except (ValueError, TypeError, AttributeError):
        return


def code_request(user, method, path, body=None, *, query=None, entry=None, runtime=None):
    """Account-bound Code callers use the native Code route as their own caller.

    `entry` signs a draft ID the caller derived itself; `query` filters a listing; `runtime`
    carries the rows of a finished runtime step that the entry is saved with. A tool
    delegated from a bound Code task carries its locked grant revision to the native owner."""
    from .code_app_access import REVISION
    return _run('code', dict(actor=str(user['id']), device=str(user['device_id']) if user.get('device_id') else None,
                             method=method, path=path, body=body, query=query,
                             entry=str(entry) if entry else None, revision=user.get(REVISION),
                             runtime=runtime), mode='code-tool')


def code_event_check(run):
    """Python worker guards of typed block runs keep the native event-source fence."""
    return _run('code-events', dict(actor=str(run['owner_id']), run=str(run['id'])), mode='code-events')


def _ticket(purpose, **fields):
    from .service_access import service_cipher
    return service_cipher().encrypt(json.dumps(dict(purpose=purpose, **fields)).encode()).decode()


def _native_http(method, path, *, headers, timeout, unavailable, failed, detail_limit=500, **request):
    """The one loopback request to the native API; its German error details pass through unchanged."""
    from .mcp_gateway import base_url
    import httpx
    try:
        with httpx.Client(timeout=timeout, trust_env=False, follow_redirects=False) as client:
            response = client.request(method, base_url()+path, headers=headers, **request)
        value = response.json()
    except (httpx.HTTPError, ValueError):
        raise HTTPException(503, unavailable) from None
    if response.status_code != 200:
        detail = value.get('detail') if isinstance(value, dict) else None
        raise HTTPException(response.status_code if 400 <= response.status_code <= 599 else 503,
                            detail if isinstance(detail, str) and len(detail) <= detail_limit else failed)
    return value


def _code_tool(invocation):
    path = invocation['path']
    if not (path == '/api/code-library' or path.startswith('/api/code-library/')) or '?' in path:
        raise RuntimeError('Invalid native Code route')
    ticket = _ticket('code-tool', actor=invocation['actor'], device=invocation['device'],
                     method=invocation['method'], path=path, entry=invocation.get('entry'),
                     revision=invocation.get('revision'), runtime=invocation.get('runtime'))
    return _native_http(invocation['method'], path, headers={'X-Lumen-Code-Tool': ticket}, timeout=60,
                        json=invocation['body'], params=invocation.get('query'),
                        unavailable='Die native Code-Verwaltung ist vorübergehend nicht erreichbar.',
                        failed='Die native Code-Verwaltung ist fehlgeschlagen.')


def browser_request(actor, kind, identity, method, suffix='', body=None):
    """Model browser tools reach the native browser owner with their task-checked context."""
    return _run('browser', dict(actor=str(actor), kind=kind, identity=str(identity), method=method,
                                suffix=suffix, body=body), mode='browser-tool')


def _browser_tool(invocation):
    body = invocation.pop('body')
    ticket = _ticket('browser-tool', **invocation)
    return _native_http('POST', '/api/internal/browser-tool', headers={'Authorization': 'Bearer '+ticket},
                        timeout=190, content=json.dumps(body).encode() if body is not None else b'',
                        unavailable='Der Browserdienst ist nicht erreichbar. Laufende Aktionen nicht ungeprüft wiederholen.',
                        failed='Browseraktion nicht abgeschlossen.', detail_limit=2000)


DEVICE_ROUTES = re.compile(r'(GET /api/managed-devices|POST /api/device-management|GET /api/device-management/[0-9a-f-]{36}'
                           r'|POST /api/device-diagnostics|GET /api/device-diagnostics/[0-9a-f-]{36}'
                           r'|POST /api/devices/[0-9a-f-]{36}/(wake|launch)|GET /api/desktop-actions/[0-9a-f-]{36})')


def device_request(user, method, path, body=None):
    """Agent tools, the paired MCP mount and the schedule tick reach the native device owner as `user`."""
    return _run('device', dict(actor=str(user['id']), method=method, path=path, body=body), mode='device-tool')


def bridge_sync(bearer, after=None):
    """The paired MCP mount reads `/bridge/sync` natively with the caller's current device key."""
    return _run('bridge-sync', dict(bearer=bearer, after=after), mode='device-tool')


def _device_tool(invocation):
    errors = dict(timeout=40, unavailable='Die native Geräteverwaltung ist vorübergehend nicht erreichbar.',
                  failed='Die native Geräteverwaltung ist fehlgeschlagen.')
    if 'bearer' in invocation:
        params = {'after': invocation['after']} if invocation['after'] is not None else None
        return _native_http('GET', '/bridge/sync', headers={'Authorization': 'Bearer ' + invocation['bearer']},
                            params=params, **errors)
    method, path = invocation['method'], invocation['path']
    if not DEVICE_ROUTES.fullmatch(method + ' ' + path):
        raise RuntimeError('Invalid native device route')
    ticket = _ticket('device-tool', actor=invocation['actor'], method=method, path=path)
    return _native_http(method, path, headers={'X-Lumen-Device-Tool': ticket}, json=invocation['body'], **errors)


def _run(name, invocation, *, mode="tool"):
    if mode == 'code-tool':
        return _code_tool(invocation)
    if mode == 'browser-tool':
        return _browser_tool(invocation)
    if mode == 'device-tool':
        return _device_tool(invocation)
    if mode in ('routine-jobs', 'service-jobs', 'code-events') or mode == 'tool' and name in ('lumen_project_watch_propose','lumen_observation_propose'):
        from .mcp_gateway import base_url
        from .service_access import service_cipher
        import httpx
        path, purpose, timeout = ('routine-job', 'routine-job', 275) if mode == 'routine-jobs' else ('service-job', 'service-job', 40) if mode == 'service-jobs' else ('code-event-check', 'code-event-check', 60) if mode == 'code-events' else ('source-proposal', 'source-proposal', 40)
        payload = None
        if mode == 'service-jobs' and invocation.get('operation') in ('mcp-propose', 'propose'):
            invocation = dict(invocation)
            payload = json.dumps(invocation.pop('request'), ensure_ascii=False).encode()
            if len(payload) > 65536:
                raise HTTPException(413, 'Die Dienstanfrage ist zu groß.')
            invocation['content_sha256'] = hashlib.sha256(payload).hexdigest()
        elif mode == 'routine-jobs' and invocation.get('operation') in ('complete', 'fail', 'prepare'):
            invocation = dict(invocation)
            fields = ('name','arguments') if invocation['operation']=='prepare' else ('result',) if invocation['operation']=='complete' else ('error',)
            payload = json.dumps({field:invocation.pop(field) for field in fields}).encode()
            if len(payload) > 512 * 1024:
                raise HTTPException(422, 'Die Beobachtungsanfrage ist zu groß.')
            invocation['content_sha256'] = hashlib.sha256(payload).hexdigest()
        ticket=service_cipher().encrypt(json.dumps({**invocation, 'purpose': purpose}).encode()).decode()
        try:
            with httpx.Client(timeout=timeout,trust_env=False,follow_redirects=False) as client:
                with client.stream('POST',base_url()+'/api/internal/'+path,headers={'Authorization':'Bearer '+ticket},content=payload) as response:
                    raw=bytearray()
                    for part in response.iter_bytes():
                        if len(raw)+len(part)>1024*1024:
                            raise HTTPException(502,'Die Quellenprüfung hat zu viele Daten geliefert.')
                        raw.extend(part)
                    value=json.loads(raw)
                    if not isinstance(value,dict):
                        raise ValueError('Invalid proposal response')
                    if response.status_code != 200:
                        detail=value.get('detail')
                        if not isinstance(detail,str) or len(detail)>500:
                            raise ValueError('Invalid proposal error')
                        raise HTTPException(response.status_code if 400<=response.status_code<=599 else 503,detail)
                    return value
        except (httpx.HTTPError,ValueError):
            raise HTTPException(503,'Die native Quellenprüfung ist vorübergehend nicht erreichbar.') from None
    binary = Path(os.environ.get("LUMEN_RUST_TOOL_BINARY", "/usr/local/bin/lumen-backend"))
    if not binary.is_absolute():
        raise RuntimeError("The native tool executable must be an absolute operator path")
    env = {
        key: os.environ[key]
        for key in (
            "LUMEN_DATABASE_URL",
            "LUMEN_ORIGIN",
            "LUMEN_DATA",
            "LUMEN_MEMORY_HOME",
            "LUMEN_SECRET_KEY",
            "LUMEN_STORAGE_ROOTS",
            "LUMEN_STORAGE_S3_ORIGINS",
            "LUMEN_COMPOSE_SCRATCH",
            "LUMEN_USER_QUOTA_BYTES",
            "LUMEN_USER_PENDING_TASKS",
            "LUMEN_TASK_SCOPE_PENDING_TASKS",
            "LUMEN_USER_TASKS_PER_HOUR",
            "LUMEN_EXTERNAL_CONTENT_ONLY",
            "LUMEN_SERVICE_KEY_FILE",
            "SSL_CERT_FILE",
            "LUMEN_INBOX_GOOGLE_CLIENT_ID",
            "LUMEN_INBOX_GOOGLE_CLIENT_SECRET",
            "LUMEN_INBOX_MICROSOFT_CLIENT_ID",
            "LUMEN_INBOX_MICROSOFT_CLIENT_SECRET",
            "LUMEN_INBOX_MICROSOFT_TENANT",
            "LUMEN_SERVICE_ORIGINS",
            "LUMEN_AUTOMATIC_MODEL_MAX",
            "LUMEN_AUTOMATIC_MODEL_BUDGET",
            "LUMEN_WHISPER_BIN",
            "LUMEN_TTS_BIN",
            "TMPDIR",
        )
        if key in os.environ
    }
    if mode in ('learning-session', 'observation-result'):
        env = {}
    else:
        env["LUMEN_DATABASE_URL"] = database_url(env["LUMEN_DATABASE_URL"])
        from .desktop_app_session import origin
        env["LUMEN_ORIGIN"] = origin()
    if mode in ("photo-publish", "photo-import", "document-read", "pdf-export", "text-transform", "compose-pdf", "note-create", "inbox-draft"):
        invocation = {**invocation, "parent": os.getpid()}
    if mode in ("document-read", "pdf-export", "compose-pdf") or name == "lumen_inbox_attachment_read":
        env.update(LUMEN_READER_PYTHON=os.getenv("LUMEN_READER_PYTHON", sys.executable if mode in ("pdf-export", "compose-pdf") else str(Path(sys.prefix)/"bin/python")),
                   LUMEN_READER_WORKER=os.getenv("LUMEN_READER_WORKER", str(Path(__file__).with_name("resource_portion_worker.py").resolve())))
    if mode == "photo-import":
        from .photos import binary as photo_binary
        from .photo_analysis import python
        env.update(LUMEN_CODEC_PYTHON=sys.executable, LUMEN_PHOTO_AI_PYTHON=python(),
                   LUMEN_PHOTO_BIN=str(Path(photo_binary()).resolve()))
        if "LUMEN_SOURCE_ROOTS" in os.environ:
            env["LUMEN_SOURCE_ROOTS"] = os.environ["LUMEN_SOURCE_ROOTS"]
    encoded = json.dumps(invocation).encode()
    contact_call = name in {'lumen_inbox_contacts', 'lumen_inbox_contact_save', 'lumen_inbox_contact_archive', 'lumen_inbox_recipients'}
    calendar_call = name in {'lumen_inbox_calendar_search', 'lumen_inbox_calendars', 'lumen_calendar_events', 'lumen_calendars_list', 'lumen_inbox_calendar_events', 'lumen_calendar_accounts', 'lumen_calendar_propose', 'lumen_inbox_calendar_edit', 'lumen_inbox_calendar_availability', 'lumen_inbox_calendar_propose'}
    household_call = name in {'lumen_household_list', 'lumen_household_entries', 'lumen_household_save'}
    vault_call = name in {'lumen_vault_entries', 'lumen_vault_request', 'lumen_vault_http_request', 'lumen_vault_request_status', 'lumen_vault_mcp_propose', 'lumen_vault_status'}  # vault2
    if len(encoded) > (128 * 1024 if household_call or vault_call else 256 * 1024 if contact_call else 65536 if calendar_call else 4 * 1024 * 1024 if mode == 'learning-session' else 8 * 1024 * 1024 if mode == "compose-pdf" else 256 * 1024 if mode == "paired-tasks" else 1024 * 1024 if mode in ("memory-learning", "photo-publish", "document-read", "observation-result") or mode == "tool" and name == "lumen_inbox_draft" else 32 * 1024 if mode == "tool" and name == "lumen_inbox_organize" else 256 * 1024 if mode == "text-transform" else 256 * 1024 if mode == "tool" and name in ("lumen_project_create", "lumen_project_update", "lumen_project_task_update", "lumen_project_watch_propose", "lumen_inbox_rule_prepare", "lumen_media_script", "lumen_media_speak") else 8192):
        raise HTTPException(422, "Ungültige Werkzeugparameter.")
    with tempfile.TemporaryFile() as output, (tempfile.TemporaryFile() if mode == "photo-publish" else nullcontext()) as diagnostics:
        subprocess.run(
            [str(binary), mode],
            input=encoded,
            stdout=output,
            stderr=diagnostics if diagnostics is not None else subprocess.DEVNULL,
            env=env,
            check=True,
            timeout=100 if name == "lumen_inbox_task_create" else 45 if calendar_call or name == "lumen_media_script" else 40 if mode in ("task-context", "paired-tasks") else None if mode == "photo-import" else 420 if mode in ("pdf-export", "compose-pdf") else 275 if mode == "document-read" else 260 if name == "lumen_drive_copy" or mode == "photo-publish" else 20,
        )
        if diagnostics is not None:
            diagnostics.seek(0)
            _photo_diagnostics(diagnostics.read(16385), invocation.get("task"))
        output.seek(0)
        # 1,000 marks, two 4,000-character fields, including JSON control-character escaping.
        limit = 48 * 1024 * 1024 if household_call else 2 * 1024 * 1024 if vault_call else 16 * 1024 * 1024 + 4096 if name == "lumen_inbox_contacts" else 8 * 1024 * 1024 + 4096 if calendar_call else 4 * 1024 * 1024 if mode == 'memory-learning' else 8 * 1024 * 1024 if mode == 'learning-session' else 2 * 1024 * 1024 if mode == "paired-tasks" else 52 * 1024 * 1024 if name == "lumen_reader_marks" else 4 * 1024 * 1024 + 4096 if mode == "compose-pdf" else 2 * 1024 * 1024 if name in ("lumen_notes_propose_edit", "lumen_notes_propose_connections") else 1024 * 1024
        raw = output.read(limit + 1)
    if len(raw) > limit:
        raise RuntimeError("Native tool response exceeds its bound")
    reply = json.loads(raw)
    if (mode == "document-read" and set(reply) == {"status", "detail", "document_error"}
        and reply["status"] == 422 and isinstance(reply["detail"], str)
        and isinstance(reply["document_error"], str) and reply["document_error"] in {"password_required", "no_content", "parse_failed", "resource_limit", "parser_unavailable", "isolation_unavailable"}):
        raise HTTPException(422, reply["detail"], headers={"X-Lumen-Document-Error": reply["document_error"]})
    if set(reply) == {"result"}:
        return reply["result"]
    if (
        set(reply) == {"status", "detail"}
        and isinstance(reply["status"], int)
        and 400 <= reply["status"] <= 599
        and isinstance(reply["detail"], str)
    ):
        raise HTTPException(reply["status"], reply["detail"])
    raise RuntimeError("Invalid native tool response")
