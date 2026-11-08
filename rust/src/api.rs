use axum::{
    Json, Router,
    extract::{MatchedPath, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
    middleware::{self, Next},
    response::{IntoResponse, Response},
    routing::get,
};
use serde_json::{Value, json};
use sqlx::Row;

use crate::access::{Database, Device, Error, Scope};

pub struct ApiError(pub StatusCode, pub &'static str);

impl From<Error> for ApiError {
    fn from(value: Error) -> Self {
        let (status, detail) = value.response();
        Self(status, detail)
    }
}
impl From<sqlx::Error> for ApiError {
    fn from(error: sqlx::Error) -> Self {
        crate::telemetry::database_failure(&error);
        Error::Database.into()
    }
}
impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        let busy = self.1 == crate::task_read::BUSY;
        let mut response = (
            self.0,
            [("cache-control", "no-store")],
            Json(json!({"detail":self.1})),
        )
            .into_response();
        if busy {
            response
                .headers_mut()
                .insert("retry-after", "1".parse().expect("constant header"));
        }
        response
    }
}
pub(crate) fn invalid() -> ApiError {
    ApiError(
        StatusCode::UNPROCESSABLE_ENTITY,
        "Bitte prüfe deine Eingaben.",
    )
}

impl IntoResponse for Error {
    fn into_response(self) -> Response {
        ApiError::from(self).into_response()
    }
}

pub fn router(database: Database) -> Router {
    Router::new()
        .route("/readyz", get(ready))
        .route(
            "/api/services/mcp/oauth/callback",
            get(crate::mcp_oauth::callback).head(not_allowed),
        )
        .route(
            "/api/services/mcp/{id}/oauth",
            get(crate::mcp_oauth::status)
                .post(crate::mcp_oauth::start)
                .head(not_allowed),
        )
        .route(
            "/api/services/mcp",
            get(crate::mcp_connections::list).head(not_allowed),
        )
        .route(
            "/api/internal/remote-mcp/{id}",
            get(crate::mcp_tasks::remote_proxy)
                .post(crate::mcp_tasks::remote_proxy)
                .delete(crate::mcp_tasks::remote_proxy)
                .head(crate::mcp_tasks::remote_proxy)
                .layer(axum::extract::DefaultBodyLimit::disable()),
        )
        .route(
            "/api/internal/vault-mcp/{id}",
            get(crate::mcp_tasks::vault_proxy)
                .post(crate::mcp_tasks::vault_proxy)
                .delete(crate::mcp_tasks::vault_proxy)
                .head(crate::mcp_tasks::vault_proxy)
                .layer(axum::extract::DefaultBodyLimit::disable()),
        )
        .route(
            "/api/internal/project-watch-mcp",
            axum::routing::post(crate::mcp_watch::internal),
        )
        .route(
            "/api/projects/{project}/watch/mcp/{id}/tools",
            get(crate::mcp_watch::tools).head(not_allowed),
        )
        .route(
            "/api/vault/assistant/catalogue",
            get(crate::vault_catalogue::list)
                .put(crate::vault_catalogue::publish)
                .delete(crate::vault_catalogue::remove)
                .head(not_allowed)
                .layer(axum::extract::DefaultBodyLimit::max(5 * 1024 * 1024)),
        )
        .route(
            "/api/services/mcp/requests/{id}/approve",
            axum::routing::post(crate::mcp_vault::approve),
        )
        .route(
            "/api/services/mcp/{id}/grant",
            axum::routing::delete(crate::mcp_vault::revoke),
        )
        .route(
            "/api/services/mcp/{id}/renew",
            axum::routing::post(crate::mcp_vault::renew),
        )
        .route(
            "/api/vault/assistant/requests",
            get(crate::mcp_vault::requests).head(not_allowed),
        )
        .route(
            "/api/vault/assistant/requests/{id}",
            get(crate::mcp_vault::status).head(not_allowed),
        )
        .route(
            "/api/inbox/accounts/{identity}/messages",
            get(crate::mail_messages::headers).head(not_allowed),
        )
        .route(
            "/api/inbox/accounts/{identity}/messages/{uid}",
            get(crate::mail_messages::body).head(not_allowed),
        )
        .route(
            "/api/inbox/accounts/{identity}/folders",
            get(crate::mail_folders::folders).head(not_allowed),
        )
        .route(
            "/api/inbox/tasks",
            get(crate::inbox_metadata::tasks).head(not_allowed),
        )
        .route(
            "/api/inbox/accounts",
            get(crate::inbox_metadata::accounts).head(not_allowed),
        )
        .route(
            "/api/calendar/local",
            get(crate::calendar_read::list).head(not_allowed),
        )
        .route(
            "/api/calendar/local/{identity}/events",
            get(crate::calendar_read::events).head(not_allowed),
        )
        .route(
            "/api/project-collections",
            get(crate::project_collections::list)
                .post(crate::project_collections::create)
                .head(not_allowed),
        )
        .route(
            "/bridge/project-collections",
            get(crate::project_collections::list)
                .post(crate::project_collections::create)
                .head(not_allowed),
        )
        .route(
            "/api/project-collections/resources/search",
            get(crate::project_sources::search).head(not_allowed),
        )
        .route(
            "/bridge/project-collections/resources/search",
            get(crate::project_sources::search).head(not_allowed),
        )
        .route(
            "/api/project-collections/{identity}/tasks",
            get(crate::project_tasks::list)
                .post(crate::project_tasks::create)
                .head(not_allowed),
        )
        .route(
            "/api/project-collections/{identity}/tasks/{item}",
            get(crate::project_tasks::read)
                .put(crate::project_tasks::edit)
                .head(not_allowed),
        )
        .route(
            "/api/project-collections/{project}/questions",
            axum::routing::post(crate::project_question::ask),
        )
        .route(
            "/bridge/project-collections/{project}/questions",
            axum::routing::post(crate::project_question::ask),
        )
        .route(
            "/api/project-collections/{project}/tasks/actions",
            get(crate::project_tasks::actions).head(not_allowed),
        )
        .route(
            "/api/projects/{project}/watch",
            get(crate::project_watch::configuration)
                .put(crate::project_watch::configure)
                .head(not_allowed),
        )
        .route(
            "/api/projects/{project}/watch/proposals/{id}",
            get(crate::project_watch::read_proposal).head(not_allowed),
        )
        .route(
            "/api/projects/{project}/suggestions",
            get(crate::project_findings::list).head(not_allowed),
        )
        .route(
            "/api/projects/{project}/suggestions/{id}",
            axum::routing::post(crate::project_findings::act),
        )
        .route(
            "/api/projects/{project}/suggestions/{id}/task",
            axum::routing::post(crate::project_findings::act),
        )
        .route(
            "/api/observations",
            get(crate::project_watch::observations).head(not_allowed),
        )
        .route(
            "/api/observations/{id}",
            get(crate::project_watch::observation)
                .put(crate::project_watch::configure_personal)
                .head(not_allowed),
        )
        .route(
            "/api/observations/proposals/{id}",
            get(crate::project_watch::personal_proposal).head(not_allowed),
        )
        .route(
            "/api/project-collections/{project}/conversations/{turn}/file-updates",
            get(crate::project_file_updates::read)
                .post(crate::project_file_updates::choose)
                .head(not_allowed),
        )
        .route(
            "/api/project-collections/{identity}/tasks/{item}/reminder",
            axum::routing::put(crate::project_reminders::set),
        )
        .route(
            "/api/projects/{project}/items/{item}/runs",
            get(crate::project_runs::history)
                .post(crate::project_runs::start)
                .head(not_allowed),
        )
        .route(
            "/bridge/projects/{project}/items/{item}/runs",
            get(crate::project_runs::history)
                .post(crate::project_runs::start)
                .head(not_allowed),
        )
        .route(
            "/bridge/projects/{project}/items",
            axum::routing::post(crate::project_items::create),
        )
        .route(
            "/bridge/projects/{project}/items/{item}",
            axum::routing::post(crate::project_item_edit::edit),
        )
        .route(
            "/bridge/projects/{project}/items/{item}/archive",
            axum::routing::post(crate::project_items::archive),
        )
        .route(
            "/bridge/projects/{project}/items/{item}/automation",
            axum::routing::post(crate::project_schedule::configure),
        )
        .route(
            "/bridge/projects/{project}/activity",
            get(crate::project_view::overview).head(not_allowed),
        )
        .route(
            "/bridge/project-collections/{project}/question-sources",
            get(crate::project_questions::sources).head(not_allowed),
        )
        .route(
            "/api/projects/{project}/items/{item}/automation",
            axum::routing::put(crate::project_schedule::configure),
        )
        .route(
            "/api/source-options",
            get(crate::mounted_sources::options).head(not_allowed),
        )
        .route(
            "/api/projects/{project}/watch/source-options",
            get(crate::project_watch_sources::options).head(not_allowed),
        )
        .route(
            "/api/internal/project-watch-mail",
            axum::routing::post(crate::mail_watch::internal),
        )
        .route(
            "/api/sources",
            get(crate::mounted_sources::list)
                .post(crate::mounted_sources::attach)
                .head(not_allowed),
        )
        .route(
            "/api/sources/{id}",
            axum::routing::delete(crate::mounted_sources::detach),
        )
        .route(
            "/api/sources/{id}/browse",
            get(crate::mounted_sources::browse).head(not_allowed),
        )
        .route(
            "/api/sources/{id}/content",
            get(crate::mounted_sources::content).head(not_allowed),
        )
        .route(
            "/api/projects/{project}/items/{item}",
            axum::routing::put(crate::project_item_edit::edit),
        )
        .route(
            "/api/projects/{project}/items",
            axum::routing::post(crate::project_items::create),
        )
        .route(
            "/api/project-collections/{identity}/tasks/{item}/archive",
            axum::routing::patch(crate::project_items::archive),
        )
        .route(
            "/api/projects/{project}/items/{item}/archive",
            axum::routing::patch(crate::project_items::archive),
        )
        .route(
            "/bridge/projects/{identity}/links",
            axum::routing::post(crate::project_links::replace),
        )
        .route(
            "/api/project-collections/{identity}/web-links",
            axum::routing::post(crate::project_links::web_link),
        )
        .route(
            "/api/project-collections/{identity}/capture",
            axum::routing::post(crate::project_capture::capture),
        )
        .route(
            "/api/project-collections/{identity}/source-preview",
            axum::routing::post(crate::project_source::preview),
        )
        .route(
            "/api/project-collections/{identity}/question-sources",
            get(crate::project_questions::sources).head(not_allowed),
        )
        .route(
            "/api/project-collections/resources/project-task/{identity}",
            get(crate::project_items::planned).head(not_allowed),
        )
        .route(
            "/api/project-collections/{identity}",
            get(crate::project_collections::read)
                .put(crate::project_edit::edit)
                .head(not_allowed),
        )
        .route(
            "/bridge/project-collections/{identity}",
            get(crate::project_collections::read)
                .put(crate::project_edit::edit)
                .head(not_allowed),
        )
        .route(
            "/api/project-collections/{identity}/members",
            get(crate::project_members::read)
                .put(crate::project_members::edit)
                .head(not_allowed),
        )
        .route(
            "/api/project-collections/{identity}/members/{member}",
            axum::routing::delete(crate::project_members::remove),
        )
        .route(
            "/api/project-collections/{identity}/links",
            axum::routing::post(crate::project_links::change).delete(crate::project_links::change),
        )
        .route(
            "/bridge/project-collections/{identity}/links",
            axum::routing::post(crate::project_links::change).delete(crate::project_links::change),
        )
        .route(
            "/bridge/projects/{identity}",
            get(crate::project_view::overview)
                .post(crate::project_collections::create_paired)
                .head(not_allowed),
        )
        .route(
            "/api/projects/{project}",
            get(crate::project_view::overview).head(not_allowed),
        )
        .route(
            "/bridge/projects",
            get(crate::project_collections::list).head(not_allowed),
        )
        .route(
            "/api/documents",
            get(crate::documents::list)
                .post(crate::document_write::create)
                .head(not_allowed),
        )
        .route(
            "/api/documents/{identity}/connections",
            get(crate::documents::connections).head(not_allowed),
        )
        .route(
            "/api/documents/{identity}",
            get(crate::documents::read)
                .patch(crate::document_write::edit)
                .delete(crate::document_write::delete)
                .head(not_allowed),
        )
        .route(
            "/api/documents/{identity}/export",
            get(crate::documents::read).head(not_allowed),
        )
        .route(
            "/api/notes/trash",
            get(crate::notes::trash).head(not_allowed),
        )
        .route(
            "/api/notes/{identity}/restore",
            axum::routing::post(crate::notes::restore),
        )
        .route(
            "/api/note-drafts/template",
            axum::routing::post(crate::note_capture::draft),
        )
        .route(
            "/api/notes/daily",
            axum::routing::post(crate::note_capture::daily),
        )
        .route(
            "/api/note-drafts/tags",
            axum::routing::post(crate::note_tags::draft),
        )
        .route(
            "/api/note-collections",
            get(crate::note_collections::browser_read)
                .post(crate::note_collections::edit)
                .patch(crate::note_collections::edit)
                .delete(crate::note_collections::edit)
                .head(not_allowed),
        )
        .route(
            "/api/note-templates",
            get(crate::note_capture::templates).head(not_allowed),
        )
        .route(
            "/api/notes/{identity}/versions",
            get(crate::notes::history).head(not_allowed),
        )
        .route(
            "/api/notes/{identity}/versions/{revision}",
            get(crate::notes::history).head(not_allowed),
        )
        .route(
            "/bridge/notes/assets/{checksum}",
            get(crate::file_content::note_asset)
                .post(crate::note_assets::upload)
                .head(not_allowed),
        )
        .route(
            "/bridge/notes",
            get(crate::notes::listing).head(not_allowed),
        )
        .route(
            "/bridge/notes/{identity}",
            get(crate::notes::read)
                .post(crate::notes::change)
                .head(not_allowed),
        )
        .route(
            "/bridge/note-collections",
            get(crate::note_collections::read)
                .post(crate::note_collections::reconcile)
                .head(not_allowed),
        )
        .route(
            "/api/photos",
            get(crate::photo_catalog::library).head(not_allowed),
        )
        .route(
            "/api/photos/{identity}/{kind}",
            get(crate::file_content::photo).head(not_allowed),
        )
        .route(
            "/api/photos/{identity}/similar",
            get(crate::photo_groups::similar).head(not_allowed),
        )
        .route(
            "/api/photos/thumbnails",
            get(crate::photo_batches::batch).head(not_allowed),
        )
        .route(
            "/api/photos/settings",
            get(crate::photo_library::settings)
                .put(crate::photo_library::save)
                .head(not_allowed),
        )
        .route(
            "/api/photos/formats",
            get(crate::photo_library::formats).head(not_allowed),
        )
        .route(
            "/api/photos/albums",
            get(crate::photo_albums::albums)
                .post(crate::photo_albums::edit)
                .head(not_allowed),
        )
        .route(
            "/api/photos/albums/{identity}",
            get(crate::photo_albums::albums)
                .patch(crate::photo_albums::edit)
                .delete(crate::photo_albums::edit)
                .head(not_allowed),
        )
        .route(
            "/api/photos/collections",
            get(crate::photo_albums::collections).head(not_allowed),
        )
        .route(
            "/api/photos/albums/{identity}/items",
            axum::routing::put(crate::photo_albums::edit),
        )
        .route(
            "/api/photos/{identity}/labels",
            get(crate::photo_labels::labels)
                .put(crate::photo_labels::labels)
                .head(not_allowed),
        )
        .route(
            "/api/photos/{identity}",
            get(crate::photo_catalog::detail).head(not_allowed),
        )
        .route(
            "/api/photos/duplicates",
            get(crate::photo_groups::groups).head(not_allowed),
        )
        .route(
            "/api/photos/series",
            get(crate::photo_groups::groups).head(not_allowed),
        )
        .route(
            "/api/photos/timeline",
            get(crate::photo_timeline::timeline).head(not_allowed),
        )
        .route(
            "/api/photos/places",
            get(crate::photo_places::places).head(not_allowed),
        )
        .route(
            "/api/photos/comparisons",
            get(crate::photo_timeline::comparisons)
                .head(not_allowed)
                .post(crate::photo_submit::compare),
        )
        .route(
            "/api/photos/organize",
            axum::routing::post(crate::photo_organize::organize),
        )
        .route(
            "/api/photos/discover",
            get(crate::photo_discover::overview).head(not_allowed),
        )
        .route(
            "/api/photos/editing",
            get(crate::photo_catalog::editing).head(not_allowed),
        )
        .route(
            "/api/photos/discover/analyze/{identity}",
            axum::routing::post(crate::photo_submit::create),
        )
        .route(
            "/api/photos/locked/assets/{identity}/move-in",
            axum::routing::post(crate::photo_locked::move_asset),
        )
        .route(
            "/api/photos/locked/assets/{identity}/move-out",
            axum::routing::post(crate::photo_locked::move_asset),
        )
        .route("/api/me", get(me).head(not_allowed))
        .route(
            "/api/photos/{identity}/prepare",
            axum::routing::post(crate::photo_submit::create),
        )
        .route(
            "/api/photos/{identity}/process",
            axum::routing::post(crate::photo_submit::create),
        )
        .route(
            "/api/photos/text/{task_id}/note",
            axum::routing::post(crate::photo_note::save),
        )
        .route(
            "/api/photos/text-recognition",
            get(crate::photo_history::text_capabilities).head(not_allowed),
        )
        .route(
            "/api/photos/{identity}/text",
            get(crate::photo_history::latest_text)
                .post(crate::photo_submit::create)
                .head(not_allowed),
        )
        .route(
            "/api/photos/locked/assets/{identity}/header",
            get(crate::file_content::locked_photo).head(not_allowed),
        )
        .route(
            "/api/photos/locked/assets/{identity}/content",
            get(crate::file_content::locked_photo).head(not_allowed),
        )
        .route(
            "/api/photos/locked",
            get(crate::photo_locked::read)
                .post(crate::photo_locked::edit)
                .patch(crate::photo_locked::edit)
                .head(not_allowed),
        )
        .route(
            "/api/photos/locked/deposit",
            axum::routing::put(crate::photo_locked::edit),
        )
        .route(
            "/api/photos/locked/assets",
            get(crate::photo_locked::read).head(not_allowed),
        )
        .route(
            "/api/photos/locked/assets/{identity}",
            axum::routing::patch(crate::photo_locked::edit).put(crate::photo_locked_upload::upload),
        )
        .route(
            "/api/photos/imports",
            get(crate::photo_history::imports)
                .head(not_allowed)
                .post(crate::photo_import::scan),
        )
        .route(
            "/api/photos/imports/{identity}/start",
            axum::routing::post(crate::photo_submit::import_start),
        )
        .route(
            "/api/photos/imports/{identity}",
            get(crate::photo_history::imports).head(not_allowed),
        )
        .route(
            "/api/photos/{identity}/variants",
            get(crate::photo_history::variants)
                .post(crate::photo_submit::create)
                .head(not_allowed),
        )
        .route(
            "/api/photos/discover/people",
            get(crate::photo_discover::read).head(not_allowed),
        )
        .route(
            "/api/photos/discover/photo/{identity}",
            get(crate::photo_discover::read).head(not_allowed),
        )
        .route(
            "/api/photos/discover/people/{identity}",
            axum::routing::patch(crate::photo_discover::edit),
        )
        .route(
            "/api/photos/discover/people/{identity}/merge",
            axum::routing::post(crate::photo_discover::edit),
        )
        .route(
            "/api/photos/discover/faces/{identity}",
            axum::routing::patch(crate::photo_discover::edit),
        )
        .route(
            "/api/photos/discover/faces/{identity}/visibility",
            axum::routing::put(crate::photo_discover::edit),
        )
        .route(
            "/api/photos/discover/photo/{identity}/categories",
            axum::routing::put(crate::photo_discover::edit),
        )
        .route(
            "/bridge/drive/documents/read",
            axum::routing::post(crate::document_read::read)
                .layer(axum::extract::DefaultBodyLimit::disable()),
        )
        .route(
            "/api/translate",
            axum::routing::post(crate::translate::create),
        )
        .route(
            "/api/translate/pdf",
            get(crate::compose_pdf::history)
                .post(crate::compose_pdf::create)
                .head(not_allowed),
        )
        .route(
            "/api/translate/pdf/{identity}",
            get(crate::compose_pdf::details).head(not_allowed),
        )
        .route(
            "/api/translate/pdf/{identity}/cancel",
            axum::routing::post(crate::compose_pdf::cancel),
        )
        .route(
            "/api/translate/pdf/{identity}/{part}",
            get(crate::file_content::compose_pdf).head(not_allowed),
        )
        .route(
            "/api/drive/documents/export",
            axum::routing::post(crate::document_export::create)
                .layer(axum::extract::DefaultBodyLimit::disable()),
        )
        .route(
            "/api/drive/documents/status",
            axum::routing::get(crate::document_index::status),
        )
        .route(
            "/api/drive/documents/settings",
            axum::routing::put(crate::document_index::settings),
        )
        .route(
            "/api/drive/documents/retry",
            axum::routing::post(crate::document_index::retry),
        )
        .route(
            "/api/drive/documents/search",
            axum::routing::get(crate::document_index::search),
        )
        .route(
            "/api/drive/documents/{identity}/content",
            axum::routing::get(crate::document_index::content),
        )
        .route(
            "/api/files/{identity}/marks",
            axum::routing::get(crate::reader_marks::read).post(crate::reader_marks::edit),
        )
        .route(
            "/api/files/{identity}/marks/{mark}",
            axum::routing::delete(crate::reader_marks::delete),
        )
        .route(
            "/bridge/drive/migrations/preview",
            axum::routing::post(crate::drive_binding::preview),
        )
        .route(
            "/bridge/drive/migrations/uploads/{identity}/resume",
            axum::routing::post(crate::drive_binding::resume),
        )
        .route(
            "/bridge/drive/migrations/{identity}",
            get(crate::drive_binding::status)
                .head(not_allowed)
                .post(crate::drive_binding::apply)
                .delete(crate::drive_binding::cancel),
        )
        .route(
            "/api/files/{identity}/save",
            axum::routing::post(crate::file_save::save),
        )
        .route(
            "/api/files/{identity}/copy",
            axum::routing::post(crate::file_copy::copy),
        )
        .route(
            "/api/files/{identity}/restore",
            axum::routing::post(crate::file_copy::restore),
        )
        .route(
            "/bridge/drive/changes",
            get(crate::drive::changes).head(not_allowed),
        )
        .route(
            "/api/drive/shares/{kind}/{identity}",
            get(crate::drive_share::handle)
                .head(not_allowed)
                .post(crate::drive_share::handle),
        )
        .route(
            "/api/drive/shares/{kind}/{identity}/{share}",
            axum::routing::delete(crate::drive_share::handle),
        )
        .route(
            "/api/files/{identity}/content",
            get(crate::file_content::download).head(not_allowed),
        )
        .route(
            "/bridge/drive/files/{identity}/content",
            get(crate::file_content::download).head(not_allowed),
        )
        .route(
            "/api/files/{identity}",
            get(crate::file_read::read)
                .head(not_allowed)
                .patch(crate::drive_edit::handle),
        )
        .route(
            "/api/files/{identity}/access",
            get(crate::file_read::read).head(not_allowed),
        )
        .route(
            "/api/files/{identity}/activity",
            get(crate::file_read::read).head(not_allowed),
        )
        .route(
            "/api/files/{identity}/versions",
            get(crate::file_read::read).head(not_allowed),
        )
        .route(
            "/api/files",
            get(crate::drive_listing::files)
                .head(not_allowed)
                .post(crate::file_upload::upload)
                .layer(axum::extract::DefaultBodyLimit::disable()),
        )
        .route(
            "/api/file-folders",
            get(crate::drive_listing::folders)
                .head(not_allowed)
                .post(crate::drive_edit::handle),
        )
        .route(
            "/api/file-folders/{identity}",
            axum::routing::patch(crate::drive_edit::handle),
        )
        .route(
            "/api/files/{identity}/favorite",
            axum::routing::put(crate::drive_edit::handle),
        )
        .route(
            "/bridge/drive/folders",
            axum::routing::post(crate::drive_edit::handle),
        )
        .route(
            "/bridge/drive/folders/{identity}",
            axum::routing::post(crate::drive_edit::handle),
        )
        .route(
            "/bridge/drive/files/{identity}",
            axum::routing::post(crate::drive_edit::handle),
        )
        .route(
            "/bridge/drive/upload",
            axum::routing::post(crate::file_upload::upload)
                .layer(axum::extract::DefaultBodyLimit::disable()),
        )
        .route(
            "/api/drive/uploads/{identity}",
            axum::routing::delete(crate::drive_upload::cancel)
                .post(crate::drive_upload::begin)
                .get(crate::drive_upload::status)
                .head(not_allowed)
                .put(crate::drive_upload::append)
                .layer(axum::extract::DefaultBodyLimit::disable()),
        )
        .route(
            "/bridge/drive/uploads/{identity}",
            axum::routing::delete(crate::drive_upload::cancel)
                .post(crate::drive_upload::begin)
                .get(crate::drive_upload::status)
                .head(not_allowed)
                .put(crate::drive_upload::append)
                .layer(axum::extract::DefaultBodyLimit::disable()),
        )
        .route(
            "/api/drive/uploads/{identity}/review",
            axum::routing::post(crate::drive_upload::mobile::handle),
        )
        .route(
            "/api/drive/uploads/{identity}/adopt",
            axum::routing::post(crate::drive_upload::mobile::handle),
        )
        .route(
            "/api/drive/uploads/{identity}/finish",
            axum::routing::post(crate::drive_upload::finish),
        )
        .route(
            "/bridge/drive/uploads/{identity}/finish",
            axum::routing::post(crate::drive_upload::finish),
        )
        .route(
            "/api/file-destinations",
            get(crate::drive_listing::destinations).head(not_allowed),
        )
        .route(
            "/api/files-storage",
            get(crate::drive_listing::storage).head(not_allowed),
        )
        .route(
            "/api/drive/browse",
            get(crate::drive::browse).head(not_allowed),
        )
        .route(
            "/api/drive/inventory",
            get(crate::drive::web_inventory).head(not_allowed),
        )
        .route(
            "/bridge/drive/inventory",
            get(crate::drive::bridge_inventory).head(not_allowed),
        )
        .route(
            "/bridge/drive/search",
            get(crate::drive::search).head(not_allowed),
        )
        .layer(middleware::from_fn(boundaries))
        .with_state(database)
}

async fn boundaries(request: Request, next: Next) -> Response {
    let started = std::time::Instant::now();
    let id = uuid::Uuid::new_v4().simple().to_string();
    let route = request
        .extensions()
        .get::<MatchedPath>()
        .map(|p| p.as_str().to_owned())
        .unwrap_or_else(|| "unmatched".to_owned());
    let method = match request.method().as_str() {
        "GET" => "GET",
        "HEAD" => "HEAD",
        "POST" => "POST",
        "PUT" => "PUT",
        "PATCH" => "PATCH",
        "DELETE" => "DELETE",
        _ => "OTHER",
    };
    let (mut response, pool_ms) = crate::telemetry::POOL_MS
        .scope(std::cell::Cell::new(0.0), async {
            let response = next.run(request).await;
            (
                response,
                crate::telemetry::POOL_MS.with(std::cell::Cell::get),
            )
        })
        .await;
    let duration_ms = started.elapsed().as_secs_f64() * 1000.0;
    let status = response.status().as_u16();
    let headers = response.headers_mut();
    headers.insert(
        "x-request-id",
        id.parse().expect("generated request ID is ASCII"),
    );
    headers.insert(
        "server-timing",
        format!("app;dur={duration_ms:.3},db_pool;dur={pool_ms:.3}")
            .parse()
            .expect("numeric timing header"),
    );
    headers
        .entry("x-frame-options")
        .or_insert(axum::http::HeaderValue::from_static("DENY"));
    headers.insert(
        "x-content-type-options",
        axum::http::HeaderValue::from_static("nosniff"),
    );
    headers.insert(
        "referrer-policy",
        axum::http::HeaderValue::from_static("no-referrer"),
    );
    headers
        .entry("cache-control")
        .or_insert(axum::http::HeaderValue::from_static("no-store"));
    if route != "/readyz" {
        eprintln!(
            "{}",
            json!({"event":"request.completed","request_id":id,"route":route,"method":method,"status":status,"duration_ms":duration_ms,"db_pool_ms":pool_ms})
        );
    }
    response
}

async fn not_allowed() -> impl IntoResponse {
    (
        StatusCode::METHOD_NOT_ALLOWED,
        [("allow", "GET")],
        Json(json!({"detail":"Method Not Allowed"})),
    )
}

async fn ready(State(database): State<Database>) -> Result<StatusCode, Error> {
    database.ready().await?;
    Ok(StatusCode::NO_CONTENT)
}

pub(crate) fn reject_retired_scope(uri: &Uri) -> Result<(), ApiError> {
    let params =
        axum::extract::Query::<Vec<(String, String)>>::try_from_uri(uri).map_err(|_| invalid())?;
    if params
        .iter()
        .any(|(key, _)| matches!(key.as_str(), "workspace" | "workspace_id"))
    {
        return Err(ApiError(
            StatusCode::GONE,
            "Dieser alte Bereichsfilter wird nicht mehr unterstützt. Lumen aktualisieren.",
        ));
    }
    Ok(())
}

async fn me(State(database): State<Database>, uri: Uri, headers: HeaderMap) -> Response {
    if let Err(error) = reject_retired_scope(&uri) {
        return error.into_response();
    }
    match profile(&database, &headers).await {
        Ok(value) => ([("cache-control", "no-store")], Json(value)).into_response(),
        Err(error) => error.into_response(),
    }
}

async fn profile(database: &Database, headers: &HeaderMap) -> Result<Value, Error> {
    let mut request = database
        .begin(headers, &Method::GET, Scope::Profile)
        .await?;
    let id = request.session.id;
    let admin = request.session.admin;
    let row = sqlx::query("SELECT lumen_data_role(ROW($1,NULL)::lumen_data_owner) IN ('manager','editor') AS can_create, $2 AND EXISTS(SELECT 1 FROM installation_setup WHERE user_id=$1 AND NOT completed) AS pending")
        .bind(id).bind(admin).fetch_one(request.connection()).await?;
    let session = &request.session;
    let mut user = json!({"id":session.id.to_string(), "name":session.name, "email":session.email, "admin":session.admin, "csrf":session.csrf});
    match &session.device {
        Device::Paired(_) | Device::Worker => return Err(Error::Scope),
        Device::Browser => {}
        Device::Mobile(id) => {
            user["device_id"] = json!(id.to_string());
            user["device_kind"] = json!("mobile");
            user["capabilities"] = json!(session.capabilities);
        }
        Device::Desktop { id, app } => {
            user["device_id"] = json!(id.to_string());
            user["device_kind"] = json!("desktop");
            user["desktop_app"] = json!(app);
            user["capabilities"] = json!(session.capabilities);
        }
    }
    let value = json!({"user":user,"can_create":row.try_get::<Option<bool>,_>("can_create")?.unwrap_or(false),"installation_pending":row.try_get::<bool,_>("pending")?});
    request.commit().await?;
    Ok(value)
}
