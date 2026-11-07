use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    project_collections,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::StatusCode,
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Edit {
    revision: Value,
    title: String,
    #[serde(default)]
    notes: String,
    archived: bool,
}

pub(crate) async fn apply(
    tx: &mut RequestTransaction,
    id: Uuid,
    revision: i64,
    title: &str,
    notes: &str,
    archived: bool,
) -> Result<Value, ApiError> {
    let title = project_collections::title(title)?;
    if notes.chars().count() > 12000 || notes.contains('\0') {
        return Err(invalid());
    }
    project_collections::editing(tx, id, revision).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("project:{id}"))
        .execute(tx.connection())
        .await?;
    let has_items: bool =
        sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM project_items WHERE project_id=$1)")
            .bind(id)
            .fetch_one(tx.connection())
            .await?;
    if has_items {
        let running:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM lumen_project_run_states($1) r JOIN project_items i ON i.id=r.item_id WHERE i.project_id=$1 AND r.state NOT IN ('completed','failed','cancelled','interrupted'))").bind(id).fetch_one(tx.connection()).await?;
        if running {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die Aufgabe läuft noch. Zuerst den Auftrag beenden.",
            ));
        }
        sqlx::query("UPDATE project_items SET title=$2,notes=$3,archived=$4,revision=revision+1,updated=now() WHERE id=$1")
                .bind(id).bind(&title).bind(notes).bind(archived).execute(tx.connection()).await?;
        sqlx::query("UPDATE routines SET enabled=false,revision=revision+1 WHERE enabled AND project_id=$1 AND project_item_id IN(SELECT id FROM project_items WHERE project_id=$1)")
                .bind(id).execute(tx.connection()).await?;
    }
    sqlx::query("UPDATE project_collections SET title=$2,notes=$3,archived=$4,revision=revision+1,updated=now() WHERE id=$1")
            .bind(id).bind(&title).bind(notes).bind(archived).execute(tx.connection()).await?;
    project_collections::changed(tx, id, id).await?;
    let result:SqlJson<Value>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'notes',notes,'archived',archived,'revision',revision,'created',created,'updated',updated,'role',lumen_collection_role(id)) FROM project_collections WHERE id=$1")
            .bind(id).fetch_one(tx.connection()).await?;
    Ok(crate::drive::public_row(result))
}

pub(crate) async fn edit(
    State(db): State<Database>,
    Path(identity): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let method = request.method().clone();
    let scope = (!uri.path().starts_with("/bridge/")).then_some(Scope::Area("projects"));
    let (headers, mut value, slot) =
        crate::notes::input(&db, request, 256 * 1024, scope, "projects").await?;
    value["archived"] = json!(crate::drive_edit::boolean(&value, "archived", Some(false))?);
    let body: Edit = serde_json::from_value(value).map_err(|_| invalid())?;
    let id = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    let revision = project_collections::revision(&body.revision)?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        let mut tx = project_collections::begin(&db, &headers, &method, &uri).await?;
        let result = apply(
            &mut tx,
            id,
            revision,
            &body.title,
            &body.notes,
            body.archived,
        )
        .await?;
        tx.commit().await?;
        Ok(result)
    })
    .await
    .map(Json)
}
