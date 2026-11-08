//! Human-managed collection grants; a model or paired client cannot widen them.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid, reject_retired_scope},
    file_upload::Owner,
};
use axum::{
    Json,
    extract::{Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

#[derive(Deserialize)]
struct Target {
    document_id: Option<Uuid>,
}

async fn target(tx: &mut RequestTransaction, uri: &Uri) -> Result<Owner, ApiError> {
    let Query(query) = Query::<Target>::try_from_uri(uri).map_err(|_| invalid())?;
    if let Some(id) = query.document_id {
        let row = sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM documents WHERE id=$1 AND kind='note' AND NOT deleted")
            .bind(id).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Notiz nicht gefunden oder nicht mehr freigegeben."))?;
        return Owner::row(&row);
    }
    Ok(Owner(tx.session.id, None))
}

pub(crate) async fn listing(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("notes"))
        .await?;
    if matches!(tx.session.device, Device::Mobile(_)) {
        return Err(crate::access::Error::Scope.into());
    }
    let owner = target(&mut tx, &uri).await?;
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('collection',collection,'allowed',allowed,'edit_notes',edit_notes,'revision',revision,'updated',updated) FROM knowledge_permissions WHERE data_owner=$1::text::lumen_data_owner ORDER BY collection")
        .bind(owner.sql()).fetch_all(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(json!(
        rows.into_iter()
            .map(crate::drive::public_row)
            .collect::<Vec<_>>()
    )))
}

#[derive(Deserialize)]
struct Permission {
    collection: String,
    allowed: Option<bool>,
    #[serde(default)]
    edit_notes: bool,
    revision: i64,
}

pub(crate) async fn save(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let (headers, value, _slot) =
        crate::notes::input(&db, request, 8192, Some(Scope::Area("notes")), "notes").await?;
    if value.get("allowed").is_none() {
        return Err(invalid());
    }
    for key in [
        "workspace",
        "workspace_id",
        "data_owner",
        "owner_user_id",
        "owner_project_id",
        "legacy_receipt_owner",
    ] {
        if value.get(key).is_some() {
            return Err(invalid());
        }
    }
    let body: Permission = serde_json::from_value(value).map_err(|_| invalid())?;
    if !crate::note_collections::valid_name(&body.collection)
        || body.revision < 0
        || body.edit_notes && body.allowed != Some(true)
    {
        return Err(invalid());
    }
    let mut tx = db
        .begin(&headers, &Method::PUT, Scope::Area("notes"))
        .await?;
    if tx.session.device != Device::Browser {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Freigaben nur in den persönlichen Einstellungen ändern.",
        ));
    }
    let owner = target(&mut tx, &uri).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("memory-sync:{}", owner.key()))
        .execute(tx.connection())
        .await?;
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(owner.sql())
        .execute(tx.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, "Dieser Bereich ist nicht mehr freigegeben."))?;
    let manager: bool =
        sqlx::query_scalar("SELECT lumen_data_role($1::text::lumen_data_owner)='manager'")
            .bind(owner.sql())
            .fetch_one(tx.connection())
            .await?;
    if !manager {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Nur die Verwaltung dieser Inhalte darf Sammlungen freigeben.",
        ));
    }
    let old:Option<i32>=sqlx::query_scalar("SELECT revision FROM knowledge_permissions WHERE data_owner=$1::text::lumen_data_owner AND collection=$2").bind(owner.sql()).bind(&body.collection).fetch_optional(tx.connection()).await?;
    if i64::from(old.unwrap_or(0)) != body.revision {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Freigabe inzwischen geändert. Bitte neu laden.",
        ));
    }
    let actor = tx.session.id;
    let row:SqlJson<Value>=sqlx::query_scalar("INSERT INTO knowledge_permissions(data_owner,collection,allowed,updated_by,edit_notes) VALUES($1::text::lumen_data_owner,$2,$3,$4,$5) ON CONFLICT(data_owner,collection) DO UPDATE SET allowed=excluded.allowed,edit_notes=excluded.edit_notes,revision=knowledge_permissions.revision+1,updated_by=excluded.updated_by,updated=now() RETURNING jsonb_build_object('collection',collection,'allowed',allowed,'edit_notes',edit_notes,'revision',revision,'updated',updated)")
        .bind(owner.sql()).bind(&body.collection).bind(body.allowed).bind(actor).bind(body.edit_notes).fetch_one(tx.connection()).await?;
    sqlx::query("UPDATE documents SET revision=revision+1,updated=now() WHERE data_owner=$1::text::lumen_data_owner AND kind='note' AND NOT deleted AND ai_override IS NULL AND (collection=$2 OR starts_with(collection,$3))")
        .bind(owner.sql()).bind(&body.collection).bind(format!("{}/",body.collection)).execute(tx.connection()).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(owner.key())
        .execute(tx.connection())
        .await?;
    crate::drive_edit::event(
        &mut tx,
        &owner,
        "knowledge.permission_changed",
        json!({"collection":body.collection,"allowed":body.allowed,"revision":row.0["revision"]}),
    )
    .await?;
    let data = std::path::PathBuf::from(
        std::env::var_os("LUMEN_DATA").unwrap_or_else(|| ".runtime/data".into()),
    );
    crate::memory_cache::revoke(&data).await?;
    tx.commit().await?;
    Ok(Json(crate::drive::public_row(row)))
}
