//! Human proposal controls share the exact native writer and CAS application path.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
    file_upload::Owner,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode},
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
/// Browser and Mobile sessions need the tasks area. Of the desktop apps the Code app manages
/// its tools' proposals and the Inbox app reads them, as the former owner allowed; every
/// proposal is then checked against its task as before.
pub(crate) async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = db.begin(headers, method, Scope::Profile).await?;
    match &tx.session.device {
        Device::Desktop { id, app }
            if app == "code" || (app == "inbox" && method == Method::GET) =>
        {
            let (id, app) = (*id, app.clone());
            crate::task_access::app_reader(&mut tx, id, &app, db.origin()).await?;
        }
        Device::Browser => {}
        Device::Mobile(_) if tx.session.capabilities.iter().any(|c| c == "tasks") => {}
        _ => return Err(crate::access::Error::Scope.into()),
    }
    Ok(tx)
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
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    crate::task_api::result(&mut tx, task, db.origin(), crate::task_read::Columns::Full).await?;
    if matches!(&tx.session.device, Device::Desktop { app, .. } if app == "code") {
        crate::task_access::tool_sources(&db, &mut tx, task).await?;
    }
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(p)||jsonb_build_object('expired',expires<=clock_timestamp()) FROM proposals p WHERE task_id=$1 ORDER BY created,id")
        .bind(task).fetch_all(tx.connection()).await?;
    let result = readable(&db, &mut tx, rows, |status| status == StatusCode::FORBIDDEN).await?;
    tx.commit().await?;
    Ok(Json(json!(result)))
}
/// Of these proposals those this session may read at their task, as that task's view shows them. A refusal that
/// `hidden` names leaves its proposal out; any other ends the read.
async fn readable(
    db: &Database,
    tx: &mut RequestTransaction,
    rows: Vec<SqlJson<Value>>,
    hidden: fn(StatusCode) -> bool,
) -> Result<Vec<Value>, ApiError> {
    let mut result = Vec::new();
    for row in rows {
        sqlx::query("SAVEPOINT proposal_visibility")
            .execute(tx.connection())
            .await?;
        let task = identity(&row.0["task_id"])?;
        // one guard per proposal, as the task view asks it; a person has few open ones.
        match crate::proposal_decision::authorize(db, tx, task, &row.0, false, false).await {
            Ok(_) => result.push(crate::file_read::public(row.0)),
            Err(error) if hidden(error.0) => {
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
    Ok(result)
}
/// Every open proposal for the memory, whatever run made it, the one that lapses first first: the list of „Erinnerungen
/// prüfen“. One that cannot be read at its own task is left out and does not take the others with it.
pub(crate) async fn open_memory(
    db: &Database,
    tx: &mut RequestTransaction,
) -> Result<Vec<Value>, ApiError> {
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(p)||jsonb_build_object('expired',false) FROM proposals p WHERE state='pending' AND expires>clock_timestamp() AND coalesce(before->>'kind','memory')='memory' ORDER BY expires,id LIMIT 100")
        .fetch_all(tx.connection()).await?;
    readable(db, tx, rows, |status| status.is_client_error()).await
}
pub(crate) async fn create(
    State(db): State<Database>,
    Path(task): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, _slot) =
        crate::notes::input(&db, request, 128 * 1024, Some(Scope::Profile), "tasks").await?;
    let body: crate::memory_proposals::Proposal =
        serde_json::from_value(value).map_err(|_| invalid())?;
    let mut tx = begin(&db, &headers, &Method::POST).await?;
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
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = crate::task_approvals::receiver(&db, &headers, &Method::POST, false).await?;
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
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = crate::task_approvals::receiver(&db, &headers, &Method::DELETE, false).await?;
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
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = crate::task_approvals::receiver(&db, &headers, &Method::POST, false).await?;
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
