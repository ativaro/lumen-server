//! Published labels are revocable metadata; no vault ciphertext is opened here.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    mcp_grants, service_config,
};
use axum::{
    Json,
    body::Body,
    extract::{Query, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashSet;
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Catalogue {
    scope: String,
    version_id: Uuid,
    entries: Vec<Entry>,
    /// Entries the browser's vault records as deleted for good (KDBX `deletedObjects`). Only theirs are words to take
    /// out of requests and receipts: the bin, hiding from Lumen and conflict copies all come back.
    #[serde(default)]
    deleted: Vec<String>,
}
#[derive(Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
struct Entry {
    id: String,
    title: String,
    kind: String,
    #[serde(default)]
    origin: String,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Selection {
    scope: String,
}

async fn current(tx: &mut RequestTransaction, scope: &str) -> Result<Option<Uuid>, ApiError> {
    if scope == "personal" {
        Ok(
            sqlx::query_scalar("SELECT id FROM vault_versions WHERE current FOR SHARE")
                .fetch_optional(tx.connection())
                .await?,
        )
    } else {
        let id = scope
            .strip_prefix("shared/")
            .and_then(|s| s.parse::<Uuid>().ok())
            .filter(|id| scope == format!("shared/{id}"))
            .ok_or_else(invalid)?;
        // vault: no row lock; the UPDATE policy would hide versions from readers (shared row locks).
        Ok(
            sqlx::query_scalar(
                "SELECT id FROM shared_vault_versions WHERE vault_id=$1 AND current",
            )
            .bind(id)
            .fetch_optional(tx.connection())
            .await?,
        )
    }
}

pub(crate) async fn publish(
    State(db): State<Database>,
    headers: HeaderMap,
    body: Body,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::PUT, Scope::Area("vault_sync"))
        .await?;
    let raw = axum::body::to_bytes(body, 5 * 1024 * 1024)
        .await
        .map_err(|_| {
            ApiError(
                StatusCode::PAYLOAD_TOO_LARGE,
                "Das Eintragsverzeichnis ist zu groß.",
            )
        })?;
    let catalogue: Catalogue = serde_json::from_slice(&raw).map_err(|_| invalid())?;
    if catalogue.entries.len() > 10000 {
        return Err(invalid());
    }
    let mut ids = HashSet::new();
    for entry in &catalogue.entries {
        if !(16..=64).contains(&entry.id.len())
            || !entry
                .id
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b"+/=_-".contains(&b))
            || entry.title.chars().count() > 200
            || !["login", "token", "note", "recovery", "other"].contains(&entry.kind.as_str())
            || entry.origin.len() > 300
            || !ids.insert(&entry.id)
        {
            return Err(invalid());
        }
        if !entry.origin.is_empty() {
            service_config::url(&entry.origin, &entry.origin, true)?;
        }
    }
    if current(&mut tx, &catalogue.scope).await? != Some(catalogue.version_id) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Tresor inzwischen geändert. Erst abgleichen.",
        ));
    }
    let entries = serde_json::to_value(&catalogue.entries).map_err(|_| invalid())?;
    let user = tx.session.id;
    let removed: Vec<String> = catalogue
        .deleted
        .iter()
        .filter(|id| !ids.contains(*id))
        .cloned()
        .collect();
    sqlx::query("INSERT INTO vault_catalogues(user_id,scope,version_id,entries) VALUES($1,$2,$3,$4) ON CONFLICT(user_id,scope) DO UPDATE SET version_id=excluded.version_id,entries=excluded.entries,updated=now()")
        .bind(user).bind(&catalogue.scope).bind(catalogue.version_id).bind(SqlJson(&entries)).execute(tx.connection()).await?;
    // Her requests and her runs' receipts say nothing about them any more. A request under way is left.
    sqlx::query("UPDATE vault_use_requests SET title='—',origin='',reason='',state=CASE WHEN state='pending' THEN 'declined' ELSE state END WHERE scope=$1 AND entry_id=ANY($2) AND state<>'executing'")
        .bind(&catalogue.scope)
        .bind(&removed)
        .execute(tx.connection())
        .await?;
    crate::purge::receipts::vault(&mut tx, removed).await?;
    tx.commit().await?;
    if catalogue.scope == "personal" {
        mcp_grants::hub().catalogue(user, Some(catalogue.version_id), &entries);
    }
    Ok(Json(json!({"ok":true})))
}

pub(crate) async fn list(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("vault_sync"))
        .await?;
    let values: Vec<SqlJson<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(c)-'user_id' FROM vault_catalogues c ORDER BY scope")
            .fetch_all(tx.connection())
            .await?;
    let mut result = Vec::new();
    for value in values {
        let mut value = value.0;
        let scope = value["scope"].as_str().ok_or_else(invalid)?;
        let Some(version) = current(&mut tx, scope).await? else {
            continue;
        };
        let stale = value["version_id"] != json!(version);
        if stale {
            value["entries"] = json!([]);
        }
        value["stale"] = json!(stale);
        result.push(value);
    }
    tx.commit().await?;
    Ok(Json(json!(result)))
}

pub(crate) async fn remove(
    State(db): State<Database>,
    Query(selection): Query<Selection>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::DELETE, Scope::Area("vault_sync"))
        .await?;
    let user = tx.session.id;
    sqlx::query("DELETE FROM vault_catalogues WHERE scope=$1")
        .bind(&selection.scope)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    if selection.scope == "personal" {
        mcp_grants::hub().catalogue(user, None, &Value::Null);
    }
    Ok(Json(json!({"ok":true})))
}

// vault: declining a pending intent needs no Vault secret and no network effect.
pub(crate) async fn decline(
    State(db): State<Database>,
    axum::extract::Path(id): axum::extract::Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx =
        crate::vault_sync::browser(&db, &headers, &Method::POST, crate::vault_sync::ALL).await?;
    let id = crate::vault_sync::uuid(&id)?;
    sqlx::query("UPDATE vault_use_requests SET state='declined' WHERE id=$1 AND state='pending'")
        .bind(id)
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}
