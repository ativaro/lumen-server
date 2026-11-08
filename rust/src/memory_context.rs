//! Paired recall uses live source revisions and a reproducible, account-bound stamp.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid, reject_retired_scope},
    memory_retrieval::{Kind, Selection, Shape},
};
use axum::{
    Json,
    extract::{Query, Request, State},
    http::{HeaderMap, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

fn digest(value: &Value) -> String {
    Sha256::digest(crate::file_upload::python_json(value).as_bytes())
        .iter()
        .map(|v| format!("{v:02x}"))
        .collect()
}

async fn stamp(tx: &mut RequestTransaction) -> Result<String, ApiError> {
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'revision',revision) FROM documents WHERE kind='memory' AND confirmed AND NOT deleted ORDER BY id LIMIT 5001").fetch_all(tx.connection()).await?;
    if rows.len() > 5000 {
        return Err(ApiError(
            axum::http::StatusCode::PAYLOAD_TOO_LARGE,
            "Gedächtnissuche ist auf 5000 aktive Erinnerungen begrenzt.",
        ));
    }
    let revision = tx.paired_revision().await?;
    let settings = crate::memory_preferences::load(tx).await?;
    Ok(digest(&json!([
        rows.into_iter().map(|r| r.0).collect::<Vec<_>>(),
        settings,
        tx.session.id,
        revision
    ])))
}

#[derive(Default, Deserialize)]
struct QueryText {
    #[serde(default)]
    q: String,
}

pub(crate) async fn memory(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let Query(query) = Query::<QueryText>::try_from_uri(&uri).map_err(|_| invalid())?;
    if query.q.chars().count() > 200 {
        return Err(invalid());
    }
    let mut tx = db.begin_device(&headers, "memory").await?;
    let before = stamp(&mut tx).await?;
    let result = crate::memory_retrieval::query(
        &mut tx,
        Kind::Memory,
        None,
        Selection {
            query: &query.q,
            offset: 0,
            limit: 6,
            category: None,
            shape: Shape::Context,
        },
    )
    .await?;
    if stamp(&mut tx).await? != before {
        return Err(ApiError(
            axum::http::StatusCode::CONFLICT,
            "Gedächtnis inzwischen geändert. Bitte erneut laden.",
        ));
    }
    let settings = crate::memory_preferences::load(&mut tx).await?;
    let items:Vec<_>=result.rows.into_iter().map(|r|json!({"id":r["id"],"title":r["title"],"text":r["excerpt"].as_str().or_else(||r["body"].as_str()).unwrap_or("").chars().take(1800).collect::<String>(),"revision":r["revision"]})).collect();
    tx.commit().await?;
    Ok(Json(
        json!({"stamp":before,"preferences":settings,"items":items}),
    ))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Stamp {
    stamp: String,
}

pub(crate) async fn validate_memory(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(request.uri())?;
    let headers = request.headers().clone();
    let raw = tokio::time::timeout(
        std::time::Duration::from_secs(10),
        axum::body::to_bytes(request.into_body(), 1024),
    )
    .await
    .map_err(|_| invalid())?
    .map_err(|_| invalid())?;
    let body: Stamp = serde_json::from_slice(&raw).map_err(|_| invalid())?;
    if body.stamp.len() != 64
        || !body
            .stamp
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    {
        return Err(invalid());
    }
    let mut tx = db.begin_device(&headers, "memory").await?;
    let valid = stamp(&mut tx).await? == body.stamp;
    tx.commit().await?;
    Ok(Json(json!({"valid":valid})))
}

pub(crate) async fn notes(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let Query(query) = Query::<QueryText>::try_from_uri(&uri).map_err(|_| invalid())?;
    if query.q.is_empty() || query.q.chars().count() > 200 {
        return Err(invalid());
    }
    let mut tx = db.begin_device(&headers, "memory").await?;
    if !tx.session.capabilities.iter().any(|c| c == "notes") {
        return Err(crate::access::Error::DeviceCapability.into());
    }
    let rows = if query
        .q
        .trim_matches(crate::note_unicode::whitespace)
        .is_empty()
    {
        vec![]
    } else {
        crate::memory_retrieval::query(
            &mut tx,
            Kind::Note,
            None,
            Selection {
                query: &query.q,
                offset: 0,
                limit: 4,
                category: None,
                shape: Shape::Context,
            },
        )
        .await?
        .rows
    };
    let ids: Vec<Uuid> = rows
        .iter()
        .map(|r| {
            r["id"]
                .as_str()
                .ok_or_else(invalid)?
                .parse()
                .map_err(|_| invalid())
        })
        .collect::<Result<_, _>>()?;
    let paths: Vec<(Uuid, Option<String>)> =
        sqlx::query_as("SELECT id,note_path FROM documents WHERE id=ANY($1)")
            .bind(&ids)
            .fetch_all(tx.connection())
            .await?;
    let paths: std::collections::HashMap<_, _> = paths.into_iter().collect();
    let items:Vec<_>=rows.into_iter().zip(ids).map(|(r,id)|json!({"id":id,"path":paths.get(&id).cloned().flatten(),"title":r["title"],"text":r["excerpt"].as_str().or_else(||r["body"].as_str()).unwrap_or("").chars().take(1800).collect::<String>(),"revision":r["revision"]})).collect();
    tx.commit().await?;
    Ok(Json(json!(items)))
}

#[derive(Deserialize)]
struct Reference {
    id: Uuid,
    revision: i64,
}
#[derive(Deserialize)]
struct References {
    notes: Vec<Reference>,
}

pub(crate) async fn validate_notes(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, _slot) = crate::notes::input(&db, request, 8192, None, "memory").await?;
    let body: References = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.notes.len() > 4 || body.notes.iter().any(|n| n.revision < 1) {
        return Err(invalid());
    }
    let mut tx = db.begin_device(&headers, "memory").await?;
    if !tx.session.capabilities.iter().any(|c| c == "notes") {
        return Err(crate::access::Error::DeviceCapability.into());
    }
    let ids: Vec<_> = body.notes.iter().map(|n| n.id).collect();
    let mut rows:Vec<(Uuid,i32)>=sqlx::query_as("SELECT id,revision FROM documents WHERE kind='note' AND NOT deleted AND ai_allowed AND id=ANY($1)").bind(&ids).fetch_all(tx.connection()).await?;
    let mut wanted: Vec<_> = body.notes.iter().map(|n| (n.id, n.revision)).collect();
    wanted.sort();
    rows.sort();
    let valid = rows
        .into_iter()
        .map(|(id, r)| (id, i64::from(r)))
        .collect::<Vec<_>>()
        == wanted;
    tx.commit().await?;
    Ok(Json(json!({"valid":valid})))
}
