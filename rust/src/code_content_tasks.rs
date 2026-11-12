//! Paired project clients cancel and rerun a project's tasks under the ordinary task rules.
use crate::{
    access::Database,
    api::{ApiError, invalid},
    project_collections, task_read,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, StatusCode, Uri},
    response::Response,
};
use serde_json::Value;
use uuid::Uuid;

/// Project write access, the separate task grant and project membership of the task.
async fn belongs(
    db: &Database,
    headers: &HeaderMap,
    project: &str,
    id: &str,
) -> Result<(), ApiError> {
    let project = project.parse::<Uuid>().map_err(|_| invalid())?;
    let id = id.parse::<Uuid>().map_err(|_| invalid())?;
    let mut tx = db.begin_device(headers, "projects").await?;
    project_collections::writable(&mut tx, project).await?;
    if !tx.session.capabilities.iter().any(|v| v == "tasks") {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Gerätefähigkeit ist nicht freigegeben.",
        ));
    }
    crate::task_api::result(&mut tx, id, db.origin(), task_read::Columns::Full).await?;
    let linked: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM project_runs WHERE project_id=$1 AND task_id=$2 UNION ALL SELECT 1 FROM project_collection_links WHERE project_id=$1 AND kind='task' AND resource_id=$2)")
        .bind(project).bind(id).fetch_one(tx.connection()).await?;
    if !linked {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Auftrag gehört nicht zu diesem Projekt.",
        ));
    }
    tx.commit().await?;
    Ok(())
}

pub(crate) async fn cancel(
    State(db): State<Database>,
    Path((project, id)): Path<(String, String)>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    belongs(&db, &headers, &project, &id).await?;
    crate::task_control::change(State(db), Path(id), uri, headers).await
}

pub(crate) async fn rerun(
    State(db): State<Database>,
    Path((project, id)): Path<(String, String)>,
    request: Request,
) -> Result<Response, ApiError> {
    crate::api::reject_retired_scope(request.uri())?;
    belongs(&db, request.headers(), &project, &id).await?;
    crate::task_rerun::rerun(State(db), Path(id), request).await
}
