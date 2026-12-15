//! Existing memory consent and review rows, with atomic revision checks.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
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
use std::collections::{BTreeMap, HashSet};
use uuid::Uuid;

pub(crate) async fn load(tx: &mut RequestTransaction) -> Result<Value, ApiError> {
    let actor = tx.session.id;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('enabled',enabled,'learn',learn,'solutions',solutions,'automatic',false,'revision',revision) FROM memory_preferences WHERE user_id=$1")
        .bind(actor).fetch_optional(tx.connection()).await?;
    if let Some(row) = row {
        return Ok(row.0);
    }
    let enabled: bool = sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM documents WHERE kind='memory' AND confirmed AND NOT deleted)",
    )
    .fetch_one(tx.connection())
    .await?;
    Ok(json!({"enabled":enabled,"learn":false,"solutions":true,"automatic":false,"revision":0}))
}

pub(crate) async fn read(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("memory_sync"))
        .await?;
    let value = load(&mut tx).await?;
    tx.commit().await?;
    Ok(Json(value))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Preferences {
    enabled: bool,
    learn: bool,
    solutions: bool,
    // Older apps still send this switch. Validate the type but never change the stored value.
    #[serde(default, rename = "automatic")]
    _legacy_automatic: bool,
    revision: i64,
}

pub(crate) async fn update(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        8192,
        Some(Scope::Area("memory_sync")),
        "memory_sync",
    )
    .await?;
    let body: Preferences = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 0 {
        return Err(invalid());
    }
    let mut tx = db
        .begin(&headers, &Method::PUT, Scope::Area("memory_sync"))
        .await?;
    let actor = tx.session.id;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("memory-preferences:{actor}"))
        .execute(tx.connection())
        .await?;
    if load(&mut tx).await?["revision"] != body.revision {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Gedächtniseinstellungen wurden geändert. Neu laden.",
        ));
    }
    sqlx::query("INSERT INTO memory_preferences(user_id,enabled,learn,solutions) VALUES($1,$2,$3,$4) ON CONFLICT(user_id) DO UPDATE SET enabled=excluded.enabled,learn=excluded.learn,solutions=excluded.solutions,revision=memory_preferences.revision+1")
        .bind(actor).bind(body.enabled).bind(body.learn).bind(body.solutions).execute(tx.connection()).await?;
    let value = load(&mut tx).await?;
    tx.commit().await?;
    Ok(Json(value))
}

pub(crate) async fn learning_status(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("memory_sync"))
        .await?;
    let actor = tx.session.id;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('task_id',t.id,'state',coalesce(nullif(t.memory_learning,''),CASE WHEN t.state IN ('queued','completed') THEN 'queued' ELSE 'skipped' END),'updated',t.updated,'saved',(SELECT count(*) FROM proposals WHERE task_id=t.id AND memory_meta->>'automatic'='true' AND state='applied'),'pending',(SELECT count(*) FROM proposals WHERE task_id=t.id AND memory_meta->>'automatic'='true' AND state='pending' AND expires>now())) FROM tasks t WHERE t.actor_id=$1 AND (t.memory_learning!='' OR t.kind='memory_learning') ORDER BY t.updated DESC LIMIT 1")
        .bind(actor).fetch_optional(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(row.map_or_else(
        || json!({"state":"idle","saved":0,"pending":0}),
        crate::drive::public_row,
    )))
}

#[derive(Deserialize)]
struct Review {
    include_items: Option<bool>,
}

pub(crate) async fn review(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let Query(query) = Query::<Review>::try_from_uri(&uri).map_err(|_| invalid())?;
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("memory_sync"))
        .await?;
    let (available,pending): (i64,i64) = sqlx::query_as("SELECT count(*) FILTER (WHERE confirmed),count(*) FILTER (WHERE NOT confirmed AND lumen_data_role(data_owner) IN ('manager','editor')) FROM documents WHERE kind='memory' AND NOT deleted")
        .fetch_one(tx.connection()).await?;
    let rows: Vec<SqlJson<Value>> = if query.include_items.unwrap_or(true) {
        sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'body',body,'revision',revision,'memory_meta',memory_meta) FROM documents WHERE lumen_data_role(data_owner) IN ('manager','editor') AND kind='memory' AND NOT deleted AND NOT confirmed ORDER BY updated DESC,id LIMIT 100")
            .fetch_all(tx.connection()).await?
    } else {
        Vec::new()
    };
    let enabled = load(&mut tx).await?["enabled"].clone();
    let proposals = crate::proposal_api::open_memory(&db, &mut tx).await?;
    tx.commit().await?;
    let waiting = proposals.len();
    // The short form the page polls counts them without their texts.
    let proposals = if query.include_items.unwrap_or(true) {
        proposals
    } else {
        Vec::new()
    };
    Ok(Json(
        json!({"available":available,"pending":pending,"items":rows.into_iter().map(|r|r.0).collect::<Vec<_>>(),"enabled":enabled,"waiting":waiting,"proposals":proposals}),
    ))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Revision {
    id: Uuid,
    revision: i64,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Permissions {
    items: Vec<Revision>,
    confirmed: bool,
}

pub(crate) async fn permissions(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        16384,
        Some(Scope::Area("memory_sync")),
        "memory_sync",
    )
    .await?;
    let body: Permissions = serde_json::from_value(value).map_err(|_| invalid())?;
    let ids: HashSet<_> = body.items.iter().map(|item| item.id).collect();
    if body.items.is_empty()
        || body.items.len() > 100
        || ids.len() != body.items.len()
        || body.items.iter().any(|item| item.revision < 1)
    {
        return Err(invalid());
    }
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("memory_sync"))
        .await?;
    let ids: Vec<_> = ids.into_iter().collect();
    let rows = sqlx::query("SELECT id,(data_owner).user_id AS owner,(data_owner).project_id AS project FROM documents WHERE id=ANY($1) AND kind='memory' AND NOT deleted AND lumen_data_role(data_owner) IN ('manager','editor')")
        .bind(&ids).fetch_all(tx.connection()).await?;
    if rows.len() != body.items.len() {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Erinnerungen geändert oder nicht zum Bearbeiten freigegeben; nichts übernommen.",
        ));
    }
    use sqlx::Row;
    let mut destinations = std::collections::HashMap::new();
    let mut owners = BTreeMap::new();
    for row in rows {
        let owner = Owner::row(&row)?;
        destinations.insert(row.try_get::<Uuid, _>("id")?, owner.key());
        owners.insert(owner.key(), owner);
    }
    for key in owners.keys() {
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(format!("memory-sync:{key}"))
            .execute(tx.connection())
            .await?;
    }
    for owner in owners.values() {
        sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
            .bind(owner.sql())
            .execute(tx.connection())
            .await
            .map_err(|e| {
                crate::task_read::policy(
                    e,
                    "Diese Erinnerungen sind nicht mehr zum Bearbeiten freigegeben.",
                )
            })?;
    }
    let mut events = Vec::new();
    for item in &body.items {
        let owner = &owners[&destinations[&item.id]];
        let revision: Option<i64> = sqlx::query_scalar("UPDATE documents SET confirmed=$1,revision=revision+1,updated=now() WHERE id=$2 AND data_owner=$3::text::lumen_data_owner AND kind='memory' AND NOT deleted AND revision=$4 RETURNING revision::bigint")
            .bind(body.confirmed).bind(item.id).bind(owner.sql()).bind(item.revision).fetch_optional(tx.connection()).await?;
        let revision = revision.ok_or(ApiError(
            StatusCode::CONFLICT,
            "Erinnerungen inzwischen geändert. Neu laden und erneut prüfen; nichts übernommen.",
        ))?;
        events.push((item.id, owner.key(), revision));
    }
    for key in owners.keys() {
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(key)
            .execute(tx.connection())
            .await?;
    }
    for (id, key, revision) in events {
        crate::drive_edit::event(
            &mut tx,
            &owners[&key],
            "document.changed",
            json!({"id":id,"kind":"memory","revision":revision}),
        )
        .await?;
    }
    let data = std::path::PathBuf::from(
        std::env::var_os("LUMEN_DATA").unwrap_or_else(|| ".runtime/data".into()),
    );
    crate::memory_cache::revoke(&data).await?;
    tx.commit().await?;
    Ok(Json(json!({"changed":body.items.len()})))
}
