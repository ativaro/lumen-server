//! Collection CAS uses the same per-owner locks as the existing paired Notes writer.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid, reject_retired_scope},
    file_upload::Owner,
};
use axum::{
    Json,
    extract::{Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::Row;
use std::collections::{BTreeMap, BTreeSet};

const DENIED: &str = "Dieser Bereich ist nicht freigegeben.";

pub(crate) async fn browser_read(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("notes"))
        .await?;
    let rows: Vec<sqlx::types::Json<Value>> = sqlx::query_scalar(r#"
        WITH c AS (
          SELECT data_owner,name FROM note_collections
          UNION SELECT data_owner,collection FROM documents WHERE kind='note' AND NOT deleted
          UNION SELECT data_owner,collection FROM knowledge_permissions WHERE allowed IS NOT NULL)
        SELECT jsonb_build_object('name',c.name,'count',count(d.id),'can_write',
          count(DISTINCT c.data_owner)=1 AND bool_and(lumen_data_role(c.data_owner) IN ('manager','editor')))
        FROM c LEFT JOIN documents d ON d.data_owner=c.data_owner AND d.collection=c.name
          AND d.kind='note' AND NOT d.deleted
        GROUP BY c.name ORDER BY c.name"#).fetch_all(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(json!(
        rows.into_iter().map(|v| v.0).collect::<Vec<_>>()
    )))
}

pub(crate) fn valid_name(value: &str) -> bool {
    let parts: Vec<_> = value.split('/').collect();
    !value.is_empty()
        && value.chars().count() + 8 <= 512
        && !value.contains('\\')
        && !value.chars().any(|c| c < ' ')
        && parts[0] != "attachments"
        && parts
            .iter()
            .all(|p| !p.is_empty() && !p.starts_with('.') && p.trim() == *p && p.len() <= 200)
}

async fn names(tx: &mut RequestTransaction) -> Result<Vec<String>, ApiError> {
    Ok(
        sqlx::query_scalar("SELECT DISTINCT name FROM note_collections ORDER BY name")
            .fetch_all(tx.connection())
            .await?,
    )
}

pub(crate) async fn read(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let mut tx = db.begin_device(&headers, "notes").await?;
    let result = names(&mut tx).await?;
    tx.commit().await?;
    Ok(Json(json!({"names":result})))
}

#[derive(Deserialize)]
struct Folders {
    before: Vec<String>,
    after: Vec<String>,
}

pub(crate) async fn reconcile(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    // Both 5,000-name lists fit even when every Unicode scalar uses JSON surrogate escapes.
    let (headers, value, _slot) =
        crate::notes::paired_input(&db, request, 64 * 1024 * 1024).await?;
    let folders: Folders = serde_json::from_value(value).map_err(|_| invalid())?;
    if folders.before.len() > 5000
        || folders.after.len() > 5000
        || folders
            .before
            .iter()
            .chain(&folders.after)
            .any(|v| !valid_name(v))
    {
        return Err(invalid());
    }
    let before: Vec<_> = folders
        .before
        .into_iter()
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect();
    let after: Vec<_> = folders
        .after
        .into_iter()
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect();
    let mut tx = db.begin_device(&headers, "notes").await?;
    let targets = sqlx::query("SELECT (d.data_owner).user_id AS owner,(d.data_owner).project_id AS project FROM (SELECT lumen_data_destinations() AS data_owner) d ORDER BY d.data_owner")
        .fetch_all(tx.connection()).await?;
    for target in targets {
        let owner = Owner::row(&target)?;
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(format!("collections:{}", owner.key()))
            .execute(tx.connection())
            .await?;
    }
    let current = names(&mut tx).await?;
    if current == after || current != before {
        let applied = current == after;
        tx.commit().await?;
        return Ok(Json(json!({"applied":applied,"names":current})));
    }
    let removed: Vec<_> = current
        .iter()
        .filter(|v| after.binary_search(*v).is_err())
        .cloned()
        .collect();
    let rows = sqlx::query("SELECT name,(data_owner).user_id AS owner,(data_owner).project_id AS project FROM note_collections WHERE name=ANY($1) ORDER BY name,data_owner")
        .bind(&removed).fetch_all(tx.connection()).await?;
    let mut planned = BTreeMap::new();
    for row in rows {
        let name: String = row.try_get("name")?;
        if planned.insert(name, Owner::row(&row)?).is_some() {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Mehrere bestehende Sammlungen tragen diesen Namen. Bitte einzeln in Lumen Notes prüfen.",
            ));
        }
    }
    if planned.len() != removed.len() {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Mehrere bestehende Sammlungen tragen diesen Namen. Bitte einzeln in Lumen Notes prüfen.",
        ));
    }
    let owners: BTreeMap<_, _> = planned.values().map(|v| (v.key(), v)).collect();
    for owner in owners.values() {
        sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
            .bind(owner.sql())
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, DENIED))?;
    }
    let occupied: bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM documents d JOIN note_collections c ON c.data_owner=d.data_owner WHERE c.name=ANY($1) AND d.kind='note' AND NOT d.deleted AND (d.collection=c.name OR starts_with(d.collection,c.name||'/')))")
        .bind(&removed).fetch_one(tx.connection()).await?;
    if occupied {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Sammlung enthält noch Notizen. Erneut abgleichen.",
        ));
    }
    let old_names: Vec<_> = planned.keys().cloned().collect();
    let old_owners: Vec<_> = planned.values().map(|v| v.sql()).collect();
    sqlx::query("DELETE FROM note_collections c USING unnest($1::text[],$2::text[]) p(name,owner) WHERE c.name=p.name AND c.data_owner=p.owner::lumen_data_owner")
        .bind(old_names).bind(old_owners).execute(tx.connection()).await?;
    let added: Vec<_> = after
        .iter()
        .filter(|v| current.binary_search(*v).is_err())
        .cloned()
        .collect();
    if !added.is_empty() {
        let owner = Owner(tx.session.id, None);
        sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
            .bind(owner.sql())
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, DENIED))?;
        sqlx::query("INSERT INTO note_collections(data_owner,name) SELECT $1::text::lumen_data_owner,name FROM unnest($2::text[]) name ON CONFLICT DO NOTHING")
            .bind(owner.sql()).bind(added).execute(tx.connection()).await?;
    }
    tx.commit().await?;
    Ok(Json(json!({"applied":true,"names":after})))
}
