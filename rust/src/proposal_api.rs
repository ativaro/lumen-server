//! Human proposal controls share the exact native writer and CAS application path.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    file_upload::Owner,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

async fn proposal(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    let row: SqlJson<Value> = sqlx::query_scalar("SELECT to_jsonb(p) FROM proposals p WHERE id=$1")
        .bind(id)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Vorschlag nicht gefunden."))?;
    Ok(row.0)
}
fn identity(value: &Value) -> Result<Uuid, ApiError> {
    value
        .as_str()
        .ok_or_else(invalid)?
        .parse()
        .map_err(|_| invalid())
}
pub(crate) async fn listing(
    State(db): State<Database>,
    Path(task): Path<Uuid>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("tasks"))
        .await?;
    crate::task_api::result(&mut tx, task, db.origin(), crate::task_read::Columns::Full).await?;
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(p)||jsonb_build_object('expired',expires<=clock_timestamp()) FROM proposals p WHERE task_id=$1 ORDER BY created,id")
        .bind(task).fetch_all(tx.connection()).await?;
    let mut result = Vec::new();
    for row in rows {
        sqlx::query("SAVEPOINT proposal_visibility")
            .execute(tx.connection())
            .await?;
        let visible =
            crate::proposal_decision::authorize(&db, &mut tx, task, &row.0, false, false).await;
        match visible {
            Ok(_) => {
                result.push(crate::file_read::public(row.0));
            }
            Err(error) if error.0 == StatusCode::FORBIDDEN => {
                sqlx::query("ROLLBACK TO SAVEPOINT proposal_visibility")
                    .execute(tx.connection())
                    .await?;
            }
            Err(error) => return Err(error),
        }
        sqlx::query("RELEASE SAVEPOINT proposal_visibility")
            .execute(tx.connection())
            .await?;
    }
    tx.commit().await?;
    Ok(Json(json!(result)))
}
pub(crate) async fn create(
    State(db): State<Database>,
    Path(task): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        128 * 1024,
        Some(Scope::Area("tasks")),
        "tasks",
    )
    .await?;
    let body: crate::memory_proposals::Proposal =
        serde_json::from_value(value).map_err(|_| invalid())?;
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("tasks"))
        .await?;
    let result = create_in(&db, &mut tx, task, body).await?;
    tx.commit().await?;
    Ok(Json(result))
}
/// Shared by the HTTP route and paired MCP; the caller commits.
pub(crate) async fn create_in(
    db: &Database,
    tx: &mut crate::access::RequestTransaction,
    task: Uuid,
    body: crate::memory_proposals::Proposal,
) -> Result<Value, ApiError> {
    let kind: Option<String> = if let Some(id) = body.document_id {
        sqlx::query_scalar("SELECT kind FROM documents WHERE id=$1 AND NOT deleted")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?
    } else {
        Some("memory".into())
    };
    let visible = json!({"before":{"kind":kind.ok_or(ApiError(StatusCode::NOT_FOUND,"Freigegebener Eintrag nicht gefunden."))?,"review":{"targets":body.related_notes}}});
    crate::proposal_decision::authorize(db, tx, task, &visible, true, false).await?;
    crate::memory_proposals::create(tx, task, body).await
}
pub(crate) async fn approve(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("tasks"))
        .await?;
    let visible = proposal(&mut tx, id).await?;
    let result = crate::proposal_decision::apply(
        &db,
        &mut tx,
        identity(&visible["task_id"])?,
        id,
        true,
        None,
        true,
    )
    .await?;
    tx.commit().await?;
    Ok(Json(result))
}
pub(crate) async fn revoke(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    let mut tx = db
        .begin(&headers, &Method::DELETE, Scope::Area("tasks"))
        .await?;
    let visible = proposal(&mut tx, id).await?;
    let task = identity(&visible["task_id"])?;
    crate::proposal_decision::authorize(&db, &mut tx, task, &visible, true, false).await?;
    let owner = crate::photo_publish::owner(&visible)?;
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(owner.sql())
        .execute(tx.connection())
        .await?;
    let changed:Option<Uuid>=sqlx::query_scalar("UPDATE proposals SET before=jsonb_set(before,'{decision}',jsonb_build_object('action','revoked','at',now())),state='revoked' WHERE id=$1 AND task_id=$2 AND state='pending' RETURNING id")
        .bind(id).bind(task).fetch_optional(tx.connection()).await?;
    if changed.is_none() {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Vorschlag bereits abgeschlossen oder nicht freigegeben.",
        ));
    }
    crate::drive_edit::event(&mut tx, &owner, "proposal.revoked", json!({"id":id})).await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}
pub(crate) async fn undo(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("tasks"))
        .await?;
    let visible = proposal(&mut tx, id).await?;
    let task = identity(&visible["task_id"])?;
    crate::proposal_decision::authorize(&db, &mut tx, task, &visible, true, true).await?;
    let document = identity(&visible["document_id"])?;
    let row=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM documents WHERE id=$1 AND NOT deleted")
        .bind(document).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::CONFLICT,"Notiz inzwischen geändert."))?;
    let target = Owner::row(&row)?;
    let source = crate::photo_publish::owner(&visible)?;
    for key in std::collections::BTreeSet::from([source.key(), target.key()]) {
        let acquired: bool =
            sqlx::query_scalar("SELECT pg_try_advisory_xact_lock(hashtextextended($1,0))")
                .bind(format!("memory-sync:{key}"))
                .fetch_one(tx.connection())
                .await?;
        if !acquired {
            return Err(ApiError(
                StatusCode::SERVICE_UNAVAILABLE,
                "Der Vorschlag wird gerade bearbeitet. Bitte erneut versuchen.",
            ));
        }
    }
    for owner in [&target, &source] {
        sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
            .bind(owner.sql())
            .execute(tx.connection())
            .await?;
    }
    let saved: SqlJson<Value> = sqlx::query_scalar(
        "SELECT to_jsonb(p) FROM proposals p WHERE id=$1 AND task_id=$2 FOR UPDATE",
    )
    .bind(id)
    .bind(task)
    .fetch_one(tx.connection())
    .await?;
    let saved = saved.0;
    if saved["state"] != "applied"
        || saved["before"]["kind"] != "note"
        || saved["document_id"] != visible["document_id"]
        || saved["data_owner"] != visible["data_owner"]
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Nur übernommene Notizänderungen können hier rückgängig gemacht werden.",
        ));
    }
    let row:SqlJson<Value>=sqlx::query_scalar("UPDATE documents SET title=$1,body=$2,revision=revision+1,updated=now() WHERE id=$3 AND data_owner=$4::text::lumen_data_owner AND kind='note' AND NOT deleted AND revision=$5 RETURNING to_jsonb(documents)")
        .bind(saved["before"]["title"].as_str().ok_or_else(invalid)?).bind(saved["before"]["body"].as_str().ok_or_else(invalid)?).bind(document).bind(target.sql()).bind(saved["document_revision"].as_i64().ok_or_else(invalid)? as i32 + 1).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::CONFLICT,"Notiz inzwischen geändert. Die neuere Fassung bleibt erhalten."))?;
    sqlx::query("UPDATE proposals SET before=jsonb_set(before,'{decision}',jsonb_build_object('action','undone','at',now())),state='undone' WHERE id=$1").bind(id).execute(tx.connection()).await?;
    crate::drive_edit::event(
        &mut tx,
        &target,
        "document.changed",
        json!({"id":document,"kind":"note","revision":row.0["revision"]}),
    )
    .await?;
    tx.commit().await?;
    Ok(Json(crate::file_read::public(row.0)))
}
