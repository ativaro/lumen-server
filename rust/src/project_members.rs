use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    project_collections,
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::collections::HashMap;
use uuid::Uuid;

const OWNER: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Der Projekteigentümer bleibt Verwalter.",
);
const MANAGER: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Nur Projektverwalter dürfen Mitglieder ändern.",
);

async fn summary(
    tx: &mut RequestTransaction,
    id: Uuid,
    revision: &Value,
) -> Result<Value, ApiError> {
    let (owner, items) = tx.project_people(id).await?;
    Ok(json!({"revision":revision,"owner_id":owner,"items":items}))
}

pub(crate) async fn read(
    State(db): State<Database>,
    Path(identity): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = project_collections::begin(&db, &headers, &Method::GET, &uri).await?;
    let id = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    let project = project_collections::current(&mut tx, id).await?;
    let result = summary(&mut tx, id, &project["revision"]).await?;
    tx.commit().await?;
    Ok(Json(result))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Member {
    revision: Value,
    email: String,
    role: String,
}

pub(crate) async fn edit(
    State(db): State<Database>,
    Path(identity): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let method = request.method().clone();
    let (headers, value, slot) = crate::notes::input(
        &db,
        request,
        16 * 1024,
        Some(Scope::Area("projects")),
        "projects",
    )
    .await?;
    let id = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    let mut body: Member = serde_json::from_value(value).map_err(|_| invalid())?;
    let revision = project_collections::revision(&body.revision)?;
    if body.email.contains('\0')
        || !(3..=254).contains(&body.email.chars().count())
        || !matches!(body.role.as_str(), "manager" | "editor" | "reader")
    {
        return Err(invalid());
    }
    body.email = body
        .email
        .trim_matches(lumen_memory::unicode::whitespace)
        .to_lowercase();
    crate::telemetry::owned_request(async move {
        let _slot=slot;
        let mut tx=project_collections::begin(&db,&headers,&method,&uri).await?;
        crate::task_approvals::needs_key(&mut tx).await?;
        let project=project_collections::editing(&mut tx,id,revision).await?;
        if project["role"]!="manager" { return Err(MANAGER); }
        let person=tx.project_invitee(id,&body.email).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Dieses Konto ist nicht verfügbar."))?;
        let owner=tx.project_owner(id).await?;
        if person==owner { return Err(OWNER); }
        sqlx::query("INSERT INTO project_collection_members(project_id,user_id,role) VALUES($1,$2,$3) ON CONFLICT(project_id,user_id) DO UPDATE SET role=excluded.role")
            .bind(id).bind(person).bind(body.role).execute(tx.connection()).await?;
        let next:i32=sqlx::query_scalar("UPDATE project_collections SET revision=revision+1,updated=now() WHERE id=$1 RETURNING revision").bind(id).fetch_one(tx.connection()).await?;
        project_collections::changed(&mut tx,id,id).await?;
        let result=summary(&mut tx,id,&json!(next)).await?;
        tx.commit().await?;
        Ok(result)
    }).await.map(Json)
}

pub(crate) async fn remove(
    State(db): State<Database>,
    Path((identity, member)): Path<(String, String)>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let id = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    let member = Uuid::parse_str(&member).map_err(|_| invalid())?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let revision =
        project_collections::revision(&json!(params.get("revision").ok_or_else(invalid)?))?;
    crate::telemetry::owned_request(async move {
        let mut tx = project_collections::begin(&db, &headers, &Method::DELETE, &uri).await?;
        let project = project_collections::editing(&mut tx, id, revision).await?;
        if project["role"] != "manager" {
            return Err(MANAGER);
        }
        let owner = tx.project_owner(id).await?;
        if member == owner {
            return Err(OWNER);
        }
        sqlx::query("DELETE FROM project_collection_members WHERE project_id=$1 AND user_id=$2")
            .bind(id)
            .bind(member)
            .execute(tx.connection())
            .await?;
        sqlx::query("UPDATE project_collections SET revision=revision+1,updated=now() WHERE id=$1")
            .bind(id)
            .execute(tx.connection())
            .await?;
        project_collections::changed(&mut tx, id, id).await?;
        // Whoever leaves keeps no search index of the project's notes and memories.
        let data = std::path::PathBuf::from(
            std::env::var_os("LUMEN_DATA").unwrap_or_else(|| ".runtime/data".into()),
        );
        crate::memory_cache::revoke(&data).await?;
        tx.commit().await?;
        Ok(json!({"removed":true}))
    })
    .await
    .map(Json)
}
