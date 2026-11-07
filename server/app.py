import os
import asyncio
import logging
import json
import re
from uuid import uuid4
from contextlib import asynccontextmanager, nullcontext
from fastapi import FastAPI, Request, HTTPException, WebSocket
from fastapi.responses import JSONResponse
from fastapi.exceptions import RequestValidationError
from .knowledge_permissions import router as knowledge_permissions_router, bridge as knowledge_context_router
from .skill_catalog import router as skill_catalog_router
from .engine_extensions import router as engine_extensions_router
from .db import migrate
from .note_collections_sync import router as note_collections_router
from .storage import router as storage_router, prepare_clients as prepare_storage_clients
from .storage_assistant import router as storage_assistant_router
from .vault_storage import router as vault_storage_router
from .code_targets_api import router as code_targets_router
from .browsers import router as browsers_router
from .auth import router as auth_router
from .mobile_login import router as mobile_login_router
from .mobile_renewal import router as mobile_renewal_router
from .mobile_push import router as mobile_push_router, use_request_hints
from .desktop_app_session import router as desktop_app_session_router, bridge as desktop_app_session_bridge
from .content import router as content_router
from .photo_library import router as photo_library_router
from .photos import router as photos_router
from .photo_timeline import router as photo_timeline_router
from .photo_organize import router as photo_organize_router
from .photo_labels import router as photo_labels_router
from .photo_import import router as photo_import_router
from .photo_similarity import router as photo_similarity_router
from .photo_ocr import router as photo_ocr_router
from .photo_edits import router as photo_edits_router
from .photo_discover import router as photo_discover_router
from .photo_locked import router as photo_locked_router
from .document_export import router as document_export_router
from .document_index import router as document_index_router
from .files import router as files_router
from .drive_folders import router as drive_folders_router
from .drive_sharing import router as drive_sharing_router
from .drive_sync import router as drive_sync_router, web_router as drive_web_router
from .jobs import router as jobs_router
from .task_control import router as task_control_router
from .engine import router as engine_router
from .vision import router as vision_router
from .devices import router as devices_router, bridge
from .note_sync import router as note_sync_router
from .native_conversations import router as native_conversations_router
from .vault_shared import router as vault_shared_router
from .vault_sync import router as vault_sync_router, browser as vault_browser_router
from .vault_catalogue import router as vault_catalogue_router
from .vault_remote_unlock import router as vault_remote_unlock_router
from .routines import router as routines_router
from .code_library import router as code_library_router
from .code_authoring import router as code_authoring_router
from .code_runtime_api import router as code_runtime_router, bridge as code_runtime_bridge
from .code_preview_api import router as code_preview_router
from .code_browser_preview import router as code_browser_preview_router
from .code_native_results import router as code_native_results_router, bridge as code_native_results_bridge
from .code_native_apps import router as code_native_apps_router, bridge as code_native_apps_bridge
from .code_block_runs import router as code_block_runs_router
from .code_block_triggers import router as code_block_triggers_router
from .code_event_api import router as code_event_router
from .code_service_events import router as code_service_events_router
from .code_schedule import router as code_schedule_router
from .backups import router as backup_router, LOCK_UPLOAD
from .mcp import transport, PairedMCP
from .security import router as security_router
from .pairing import router as pairing_router
from .system import router as system_router
from .backup_recovery import router as recovery_router
from .backup_status import router as backup_status_router
from .backup_catalogue import router as backup_catalogue_router
from .events import router as events_router
from .proposals import router as proposals_router
from .desktop_actions import router as desktop_actions_router
from .device_management import router as management_router, bridge as management_bridge
from .device_schedules import router as device_schedules_router
from .sources import router as sources_router
from .context import router as context_router
from .handoffs import router as handoffs_router
from .project_tasks import router as project_tasks_router
from .projects import router as projects_router
from .project_collections import router as project_collections_router, bridge as project_collections_bridge
from .project_material import router as project_material_router
from .project_watch import router as project_watch_router
from .project_watch_mcp import router as project_watch_mcp_router
from .project_sync import router as project_sync_router
from .translate import router as translate_router
from .compose_pdf_jobs import router as compose_pdf_router
from .reader import router as reader_router
from .service_access import router as services_router
from .remote_mcp import router as remote_mcp_router
from .mcp_oauth import router as mcp_oauth_router
from .vault_mcp import router as vault_mcp_router
from .inbox import router as inbox_router
from .calendar import router as calendar_router
from .speech import router as speech_router
from .media import router as media_router
from .audio_records import router as audio_records_router
from .voice import router as voice_router
from .household import router as household_router
from .persona import router as persona_router
from .sync_preferences import router as sync_preferences_router
from .assistant_tools import router as assistant_tools_router
from .notifications import router as notification_router
from .notification_actions import router as notification_action_router
from .notification_delivery import router as notification_delivery_router
from .memory_retrieval import router as memory_search_router
from .memory_sync import router as memory_sync_router
from .memory_events import router as memory_events_router
from .memory_preferences import router as memory_preferences_router
from .memory_sources import router as memory_sources_router
from .installation import router as installation_router
from .server_updates import router as server_updates_router, maintenance as update_maintenance
from .calendar_accounts import router as calendar_accounts_router
from .calendar_shared import router as shared_calendar_router
from .calendar_series import router as calendar_series_router
from .calendar_invitations import router as calendar_invitations_router
from .calendar_search import router as calendar_search_router
from .calendar_external import router as calendar_external_router
from .inbox_organization import router as inbox_organization_router
from .inbox_messages import router as inbox_messages_router
from .inbox_actions import router as inbox_actions_router
from .inbox_rules import router as inbox_rules_router
from .inbox_accounts import router as inbox_accounts_router
from .inbox_oauth import router as inbox_oauth_router
from .inbox_drafts import router as inbox_drafts_router
from .inbox_analysis import router as inbox_analysis_router
from .inbox_chat import router as inbox_chat_router
from .inbox_handoffs import router as inbox_handoffs_router
from .inbox_incoming import router as inbox_incoming_router
from .inbox_sync import router as inbox_sync_router
from .inbox_provider_contacts import router as inbox_provider_contacts_router
from .inbox_attachments import router as inbox_attachments_router
from .mobile_catalog import router as mobile_catalog_router
from .note_versions import router as note_versions_router


@asynccontextmanager
async def lifespan(app):
    migrate()
    await asyncio.to_thread(prepare_storage_clients)
    from .code_runtime_auth import prepare
    prepare()
    from .drive_uploads import reconcile
    await asyncio.to_thread(reconcile)
    async with use_request_hints(), transport.router.lifespan_context(transport):
        yield


app = FastAPI(title="Lumen Server", version="0.1.0", lifespan=lifespan, docs_url=None, redoc_url=None)


@app.websocket('/{path:path}')
async def preview_socket(socket:WebSocket,path:str):
    from .code_browser_preview import handle_socket
    await handle_socket(socket)


RAW_UPLOAD = re.compile(
    r"/(?:bridge/notes/assets/[^/]+|(?:bridge|api)/drive/uploads/[^/]+"
    r"|bridge/vault/[^/]+|api/vault/personal/versions/[^/]+"
    r"|api/vault/shared/[^/]+/versions/[^/]+|api/photos/locked/assets/[^/]+|api/translate/pdf|api/media/recordings)/?"
)


@app.exception_handler(RequestValidationError)
async def invalid_request(request: Request, error: RequestValidationError):
    # Validation responses must never echo submitted credentials or request bodies.
    return JSONResponse({"detail": "Bitte prüfe deine Eingaben."}, status_code=422)


@app.middleware("http")
async def boundaries(request: Request, call_next):
    if update_maintenance() and request.method not in ("GET", "HEAD", "OPTIONS") and not request.url.path.startswith("/api/server-updates"):
        return JSONResponse({"detail": "Lumen wird aktualisiert. Bitte anschließend erneut versuchen."}, status_code=503, headers={"Retry-After": "30"})
    from .code_browser_preview import matches,handle
    if matches(request):
        return await handle(request)
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.url.path.startswith("/api/"):
        service_event = re.fullmatch(r'/api/code-library/service-events/[0-9a-fA-F-]{36}', request.url.path) and request.method == 'POST' and request.headers.get('Authorization', '').startswith('Bearer ')
        if not service_event and request.headers.get("Origin") != os.environ.get("LUMEN_ORIGIN", "https://localhost:18443"):
            return JSONResponse({"detail": "Ungültiger Ursprung."}, status_code=403)
    request_id = uuid4().hex
    try:
        if request.url.path.startswith(('/api/', '/bridge/')):
            from .sync_migration import reject_scope
            reject_scope(request)
        # one buffered upload across API processes; increase only with measured RAM headroom.
        media = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        code_stream = bool(re.fullmatch(r'/(?:api|bridge)/code-library/[0-9a-fA-F-]{36}/runtime/(?:file|import)', request.url.path))
        # Inbox owns its streaming reservation; middleware must not acquire the same slot twice.
        inbox_stream = bool(re.fullmatch(r'/api/inbox/drafts/[0-9a-fA-F-]{36}/attachments/[0-9a-fA-F-]{36}', request.url.path))
        buffered = not (code_stream or inbox_stream) and request.method in ("POST", "PUT") and (
            media in ("multipart/form-data", "application/octet-stream")
            or request.url.path.startswith("/backup/")
            or RAW_UPLOAD.fullmatch(request.url.path)
        )
        from .storage import upload_slot

        with (
            upload_slot(backup_lock=bool(LOCK_UPLOAD.fullmatch(request.url.path)))
            if buffered
            else nullcontext()
        ):
            async with asyncio.timeout(180 if buffered or inbox_stream else None):
                response = await call_next(request)
    except TimeoutError:
        response = JSONResponse(
            {"detail": "Übertragung hat zu lange gedauert. Bitte erneut versuchen."}, status_code=408
        )
    except HTTPException as error:
        response = JSONResponse({"detail": error.detail}, status_code=error.status_code)
    except Exception as error:
        logging.getLogger("lumen.api").error(
            json.dumps(
                {"event": "request.failed", "request_id": request_id, "error_type": type(error).__name__}
            )
        )
        response = JSONResponse({"detail": "Serverfehler. Referenz: " + request_id}, status_code=500)
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers["X-Request-ID"] = request_id
    response.headers.update(
        {
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "no-referrer",
        }
    )
    response.headers.setdefault("Cache-Control", "no-store")
    return response


from .request_telemetry import RequestTelemetry
app.add_middleware(RequestTelemetry)

app.include_router(skill_catalog_router)
app.include_router(engine_extensions_router)
app.include_router(installation_router)
app.include_router(server_updates_router)
app.include_router(auth_router)
app.include_router(mobile_renewal_router)
app.include_router(mobile_login_router)
app.include_router(mobile_push_router)


app.include_router(content_router)

app.include_router(files_router)
app.include_router(document_index_router)
app.include_router(document_export_router)
app.include_router(jobs_router)
app.include_router(task_control_router)

app.include_router(engine_router)
app.include_router(vision_router)

app.include_router(devices_router)
app.include_router(bridge)
app.include_router(note_sync_router)
app.include_router(desktop_app_session_router)
app.include_router(desktop_app_session_bridge)
app.include_router(memory_sync_router)
app.include_router(memory_events_router)
app.include_router(memory_preferences_router)
app.include_router(native_conversations_router)
app.include_router(vault_sync_router)
app.include_router(vault_browser_router)
app.include_router(vault_catalogue_router)
app.include_router(vault_remote_unlock_router)
app.include_router(vault_shared_router)
app.include_router(routines_router)
app.include_router(code_event_router)
app.include_router(code_authoring_router)
app.include_router(code_library_router)
app.include_router(code_native_results_router)
app.include_router(code_native_results_bridge)
app.include_router(code_native_apps_router)
app.include_router(code_native_apps_bridge)
app.include_router(code_browser_preview_router)
app.include_router(code_targets_router)
app.include_router(code_runtime_router)
app.include_router(code_runtime_bridge)
app.include_router(code_preview_router)
app.include_router(code_schedule_router)
app.include_router(code_block_runs_router)
app.include_router(code_block_triggers_router)
app.include_router(code_service_events_router)
app.include_router(backup_router)
app.mount("/mcp", PairedMCP())

app.include_router(security_router)
app.include_router(pairing_router)


app.include_router(system_router)
app.include_router(recovery_router)
app.include_router(backup_status_router)
app.include_router(backup_catalogue_router)
app.include_router(events_router)


app.include_router(proposals_router)

app.include_router(desktop_actions_router)
app.include_router(management_router)
app.include_router(management_bridge)
app.include_router(device_schedules_router)

app.include_router(sources_router)


app.include_router(context_router)

app.include_router(handoffs_router)
app.include_router(project_collections_router)
app.include_router(project_collections_bridge)
app.include_router(project_material_router)
app.include_router(projects_router)
app.include_router(project_tasks_router)
app.include_router(project_watch_router)
app.include_router(project_watch_mcp_router)
app.include_router(translate_router)
app.include_router(compose_pdf_router)


app.include_router(reader_router)

app.include_router(remote_mcp_router)
app.include_router(mcp_oauth_router)
app.include_router(vault_mcp_router)
app.include_router(services_router)

app.include_router(inbox_router)
app.include_router(calendar_router)

app.include_router(calendar_accounts_router)

app.include_router(shared_calendar_router)
app.include_router(calendar_series_router)
app.include_router(calendar_invitations_router)
app.include_router(calendar_search_router)
app.include_router(calendar_external_router)
app.include_router(inbox_organization_router)
app.include_router(inbox_messages_router)
app.include_router(inbox_actions_router)
app.include_router(inbox_rules_router)
app.include_router(inbox_accounts_router)
app.include_router(inbox_oauth_router)
app.include_router(inbox_drafts_router)

app.include_router(inbox_analysis_router)
app.include_router(inbox_chat_router)

app.include_router(inbox_handoffs_router)

app.include_router(inbox_attachments_router)
app.include_router(inbox_incoming_router)
app.include_router(inbox_sync_router)
app.include_router(inbox_provider_contacts_router)
app.include_router(speech_router)
app.include_router(media_router)
app.include_router(audio_records_router)
app.include_router(household_router)
app.include_router(assistant_tools_router)
app.include_router(browsers_router)
from .desktop_browser import router as desktop_browser_router
app.include_router(desktop_browser_router)

app.include_router(voice_router)
app.include_router(storage_router)
app.include_router(storage_assistant_router)
app.include_router(persona_router)
app.include_router(sync_preferences_router)

app.include_router(vault_storage_router)

app.include_router(note_collections_router)

app.include_router(project_sync_router)

app.include_router(drive_folders_router)
app.include_router(drive_sharing_router)
app.include_router(drive_sync_router)
app.include_router(drive_web_router)
app.include_router(notification_delivery_router)
app.include_router(notification_router)
app.include_router(notification_action_router)
app.include_router(photo_locked_router)
app.include_router(photo_timeline_router)
app.include_router(photo_organize_router)
app.include_router(photo_labels_router)
app.include_router(photo_import_router)
app.include_router(photo_similarity_router)
app.include_router(photo_ocr_router)
app.include_router(photo_edits_router)
app.include_router(photo_discover_router)
app.include_router(photo_library_router)
app.include_router(photos_router)
app.include_router(memory_search_router)
app.include_router(memory_sources_router)

app.include_router(knowledge_permissions_router)
app.include_router(knowledge_context_router)


app.include_router(mobile_catalog_router)

app.include_router(note_versions_router)
