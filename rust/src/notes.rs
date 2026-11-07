//! Paired Notes share the existing versioned document rows and RLS grants.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid, reject_retired_scope},
    file_read,
    file_upload::Owner,
};
use axum::{
    Json,
    body::{Body, Bytes},
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
    response::Response,
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::{
    collections::{BTreeSet, HashMap},
    path::{Component, Path as FilePath, PathBuf},
    time::Duration,
};
use uuid::Uuid;

static BODIES: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(2);
static PAGES: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(1);

pub(crate) async fn work_slot() -> Result<tokio::sync::SemaphorePermit<'static>, ApiError> {
    tokio::time::timeout(Duration::from_secs(2), BODIES.acquire())
        .await
        .map_err(|_| ApiError(StatusCode::SERVICE_UNAVAILABLE, crate::task_read::BUSY))?
        .map_err(|_| ApiError(StatusCode::SERVICE_UNAVAILABLE, crate::task_read::BUSY))
}

pub(crate) async fn history(
    State(db): State<Database>,
    Path(path): Path<HashMap<String, String>>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("notes"))
        .await?;
    let identity = path
        .get("identity")
        .and_then(|v| Uuid::parse_str(v).ok())
        .ok_or_else(invalid)?;
    let revision = path
        .get("revision")
        .map(|v| v.parse::<i64>())
        .transpose()
        .map_err(|_| invalid())?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let offset = if revision.is_none() {
        params
            .get("offset")
            .map(|v| v.parse::<i64>())
            .transpose()
            .map_err(|_| invalid())?
            .unwrap_or(0)
    } else {
        0
    };
    if !(0..=5000).contains(&offset) {
        return Err(invalid());
    }
    let visible: bool =
        sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM documents WHERE id=$1 AND kind='note')")
            .bind(identity)
            .fetch_one(tx.connection())
            .await?;
    if !visible {
        return Err(ApiError(StatusCode::NOT_FOUND, "Notiz nicht gefunden."));
    }
    let result = if let Some(revision) = revision {
        let row: SqlJson<Value> = sqlx::query_scalar("SELECT jsonb_build_object('document_id',document_id,'revision',revision,'title',title,'body',body,'updated',updated) FROM note_versions WHERE document_id=$1 AND revision=$2")
            .bind(identity).bind(revision).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Version nicht gefunden."))?;
        crate::drive::public_row(row)
    } else {
        let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('document_id',document_id,'revision',revision,'title',title,'updated',updated) FROM note_versions WHERE document_id=$1 ORDER BY revision DESC LIMIT 100 OFFSET $2")
            .bind(identity).bind(offset).fetch_all(tx.connection()).await?;
        json!(
            rows.into_iter()
                .map(crate::drive::public_row)
                .collect::<Vec<_>>()
        )
    };
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn trash(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    reject_retired_scope(&uri)?;
    db.begin(&headers, &Method::GET, Scope::Area("notes"))
        .await?
        .commit()
        .await?;
    let slot = tokio::time::timeout(Duration::from_secs(2), PAGES.acquire())
        .await
        .map_err(|_| ApiError(StatusCode::SERVICE_UNAVAILABLE, crate::task_read::BUSY))?
        .map_err(|_| ApiError(StatusCode::SERVICE_UNAVAILABLE, crate::task_read::BUSY))?;
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("notes"))
        .await?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let offset = params
        .get("offset")
        .map(|v| v.parse::<i64>())
        .transpose()
        .map_err(|_| invalid())?
        .unwrap_or(0);
    if !(0..=5000).contains(&offset) {
        return Err(invalid());
    }
    let rows:Vec<(Uuid,SqlJson<Value>)>=sqlx::query_as(r#"
        SELECT d.id,to_jsonb(d)||jsonb_build_object('can_write',lumen_data_role(d.data_owner) IN ('manager','editor'),
          'title',coalesce(nullif(d.title,''),v.title,'Gelöschte Notiz'),'body',coalesce(nullif(d.body,''),v.body,''),
          'restorable',v.title IS NOT NULL)
        FROM documents d LEFT JOIN LATERAL(SELECT title,body FROM note_versions WHERE document_id=d.id ORDER BY revision DESC LIMIT 1) v ON true
        WHERE d.kind='note' AND d.deleted ORDER BY d.updated DESC,d.id LIMIT 100 OFFSET $1
    "#).bind(offset).fetch_all(tx.connection()).await?;
    tx.commit().await?;
    let ids: Vec<_> = rows.iter().map(|(id, _)| *id).collect();
    let result = tokio::task::spawn_blocking(move || {
        let result = rows
            .into_iter()
            .map(|(_, row)| {
                let mut row = crate::file_read::public(row.0);
                row["tags"] = json!(crate::note_tags::tags(row["body"].as_str().unwrap_or("")));
                row
            })
            .collect::<Vec<_>>();
        let encoded = serde_json::to_vec(&result).map_err(|_| {
            ApiError(
                StatusCode::INTERNAL_SERVER_ERROR,
                "Notizen konnten nicht verarbeitet werden.",
            )
        })?;
        Ok::<_, ApiError>((encoded, slot))
    })
    .await
    .map_err(|_| {
        ApiError(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Notizen konnten nicht verarbeitet werden.",
        )
    })??;
    page_visible(&db, &headers, &ids).await?;
    let (encoded, slot) = result;
    let length = encoded.len();
    let (send, receive) = tokio::sync::mpsc::channel::<Result<Bytes, std::io::Error>>(2);
    tokio::spawn(async move {
        let _slot = slot;
        let transfer = async {
            for chunk in encoded.chunks(64 * 1024) {
                if send.is_closed() {
                    return;
                }
                if page_visible(&db, &headers, &ids).await.is_err() {
                    let _ = send.try_send(Err(std::io::Error::new(
                        std::io::ErrorKind::PermissionDenied,
                        "Notizfreigabe nicht mehr gültig.",
                    )));
                    return;
                }
                if send.send(Ok(Bytes::copy_from_slice(chunk))).await.is_err() {
                    return;
                }
            }
        };
        if tokio::time::timeout(Duration::from_secs(30), transfer)
            .await
            .is_err()
        {
            let _ = send.try_send(Err(std::io::Error::new(
                std::io::ErrorKind::TimedOut,
                "Notizübertragung abgelaufen.",
            )));
        }
    });
    Ok(Response::builder()
        .header("content-type", "application/json")
        .header("cache-control", "no-store")
        .header("content-length", length)
        .body(Body::from_stream(
            tokio_stream::wrappers::ReceiverStream::new(receive),
        ))
        .expect("constant response headers"))
}

async fn page_visible(db: &Database, headers: &HeaderMap, ids: &[Uuid]) -> Result<(), ApiError> {
    let mut tx = db
        .begin(headers, &Method::GET, Scope::Area("notes"))
        .await?;
    let count: i64 =
        sqlx::query_scalar("SELECT count(*) FROM documents WHERE kind='note' AND id=ANY($1)")
            .bind(ids)
            .fetch_one(tx.connection())
            .await?;
    if count != ids.len() as i64 {
        return Err(crate::access::Error::Scope.into());
    }
    tx.commit().await?;
    Ok(())
}

#[derive(Deserialize)]
struct Restore {
    revision: i64,
    version: Option<i64>,
}
pub(crate) async fn restore(
    State(db): State<Database>,
    Path(identity): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let id = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    let (headers, value, slot) = browser_input(&db, request).await?;
    let body: Restore = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 1 || body.version.is_some_and(|v| v < 1) {
        return Err(invalid());
    }
    let mut tx = db
        .begin(&headers, &Method::POST, Scope::Area("notes"))
        .await?;
    let owner=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM documents WHERE id=$1 AND kind='note'")
        .bind(id).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Notiz nicht gefunden."))?;
    let owner = Owner::row(&owner)?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("memory-sync:{}", owner.key()))
        .execute(tx.connection())
        .await?;
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(owner.sql())
        .execute(tx.connection())
        .await
        .map_err(policy)?;
    let current:SqlJson<Value>=sqlx::query_scalar("SELECT to_jsonb(d) FROM documents d WHERE id=$1 AND kind='note' AND data_owner=$2::text::lumen_data_owner FOR UPDATE OF d")
        .bind(id).bind(owner.sql()).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Notiz nicht gefunden."))?;
    if current.0["revision"] != body.revision {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Notiz wurde inzwischen geändert. Bitte neu laden.",
        ));
    }
    if body.version.is_none() && current.0["deleted"] != true {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Diese Notiz ist nicht im Papierkorb.",
        ));
    }
    let selected:SqlJson<Value>=sqlx::query_scalar("SELECT jsonb_build_object('title',title,'body',body,'assets',note_assets) FROM note_versions WHERE document_id=$1 AND ($2::bigint IS NULL OR revision=$2) ORDER BY revision DESC LIMIT 1")
        .bind(id).bind(body.version).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Für diese Notiz ist keine wiederherstellbare Version vorhanden."))?;
    if let Some(path) = current.0["note_path"].as_str() {
        let collision:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM documents WHERE id!=$1 AND data_owner=$2::text::lumen_data_owner AND note_path=$3 AND kind='note' AND NOT deleted)").bind(id).bind(owner.sql()).bind(path).fetch_one(tx.connection()).await?;
        if collision {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "In der bisherigen Sammlung liegt bereits eine andere Notiz an dieser Stelle. Bitte diese zuerst verschieben.",
            ));
        }
    }
    let row:SqlJson<Value>=sqlx::query_scalar("UPDATE documents SET title=$1,body=$2,note_assets=$3,deleted=false,revision=revision+1,updated=now() WHERE id=$4 RETURNING to_jsonb(documents)")
        .bind(selected.0["title"].as_str().unwrap_or("")).bind(selected.0["body"].as_str().unwrap_or("")).bind(SqlJson(&selected.0["assets"])).bind(id).fetch_one(tx.connection()).await.map_err(policy)?;
    document_event(&mut tx, &owner, "document.changed", &row.0).await?;
    tx.commit().await?;
    let result = tokio::task::spawn_blocking(move || {
        let _slot = slot;
        let mut row = crate::file_read::public(row.0);
        row["can_write"] = json!(true);
        row["tags"] = json!(crate::note_tags::tags(row["body"].as_str().unwrap_or("")));
        row
    })
    .await
    .map_err(|_| {
        ApiError(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Notiz konnte nicht verarbeitet werden.",
        )
    })?;
    db.begin(&headers, &Method::POST, Scope::Area("notes"))
        .await?
        .commit()
        .await?;
    Ok(Json(result))
}

pub(crate) async fn paired_input(
    db: &Database,
    request: Request,
    limit: usize,
) -> Result<(HeaderMap, Value, tokio::sync::SemaphorePermit<'static>), ApiError> {
    input(db, request, limit, true).await
}

pub(crate) async fn browser_input(
    db: &Database,
    request: Request,
) -> Result<(HeaderMap, Value, tokio::sync::SemaphorePermit<'static>), ApiError> {
    input(db, request, 4 * 1024 * 1024, false).await
}

async fn input(
    db: &Database,
    request: Request,
    limit: usize,
    paired: bool,
) -> Result<(HeaderMap, Value, tokio::sync::SemaphorePermit<'static>), ApiError> {
    reject_retired_scope(request.uri())?;
    let headers = request.headers().clone();
    if paired {
        db.begin_device(&headers, "notes").await?.commit().await?;
    } else {
        db.begin(&headers, request.method(), Scope::Area("notes"))
            .await?
            .commit()
            .await?;
    }
    let slot = work_slot().await?;
    let bytes = tokio::time::timeout(
        Duration::from_secs(60),
        axum::body::to_bytes(request.into_body(), limit),
    )
    .await
    .map_err(|_| invalid())?
    .map_err(|_| invalid())?;
    let value: Value = serde_json::from_slice(&bytes).map_err(|_| invalid())?;
    let object = value.as_object().ok_or_else(invalid)?;
    if [
        "workspace",
        "workspace_id",
        "data_owner",
        "owner_user_id",
        "owner_project_id",
        "legacy_receipt_owner",
    ]
    .iter()
    .any(|k| object.contains_key(*k))
    {
        return Err(invalid());
    }
    Ok((headers, value, slot))
}

pub(crate) fn valid_path(value: &str) -> bool {
    !value.is_empty()
        && value.chars().count() <= 512
        && !value.starts_with('/')
        && value.to_ascii_lowercase().ends_with(".md")
        && !value.contains('\\')
        && !value.chars().any(|c| c < ' ')
        && value.split('/').next() != Some("attachments")
        && value
            .split('/')
            .all(|p| !p.is_empty() && !p.starts_with('.') && p.len() <= 200)
}

#[derive(Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
struct Asset {
    path: String,
    sha256: String,
}
impl Asset {
    fn valid(&self) -> bool {
        let path = FilePath::new(&self.path);
        let parts: Vec<_> = path.components().collect();
        let normalized: PathBuf = parts.iter().collect();
        self.sha256.len() == 64
            && !self.path.contains('\0')
            && self
                .sha256
                .bytes()
                .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
            && !path.is_absolute()
            && parts.len() == 2
            && parts[0].as_os_str() == "attachments"
            && parts
                .iter()
                .all(|v| matches!(v,Component::Normal(p) if !p.to_string_lossy().starts_with('.')))
            && normalized.to_string_lossy().chars().count() <= 512
            && path.file_stem().is_some_and(|v| v == self.sha256.as_str())
    }
}

#[derive(Deserialize)]
struct Change {
    revision: i64,
    title: String,
    body: String,
    #[serde(default)]
    deleted: bool,
    assets: Option<Vec<Asset>>,
    path: Option<String>,
}

fn policy(error: sqlx::Error) -> ApiError {
    if error.as_database_error().and_then(|e| e.code()).as_deref() == Some("23505") {
        ApiError(
            StatusCode::CONFLICT,
            "Unter diesem Pfad besteht bereits eine Notiz.",
        )
    } else {
        crate::task_read::policy(error, "Dieser Bereich ist nicht freigegeben.")
    }
}

pub(crate) async fn change(
    State(db): State<Database>,
    Path(identity): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let id = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    let (headers, value, _slot) = paired_input(&db, request, 4 * 1024 * 1024).await?;
    let assets_provided = value.get("assets").is_some();
    if assets_provided && value["assets"].is_null() {
        return Err(invalid());
    }
    let body: Change = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 0
        || body.title.is_empty()
        || body.title.contains('\0')
        || body.body.contains('\0')
        || body.title.chars().count() > 200
        || body.body.chars().count() > 200000
        || body.path.as_ref().is_some_and(|p| !valid_path(p))
        || body
            .assets
            .as_ref()
            .is_some_and(|a| a.len() > 16 || a.iter().any(|v| !v.valid()))
    {
        return Err(invalid());
    }
    let mut tx = db.begin_device(&headers, "notes").await?;
    let owner=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM documents WHERE id=$1 AND kind='note'")
        .bind(id).fetch_optional(tx.connection()).await?;
    let owner = owner
        .as_ref()
        .map(Owner::row)
        .transpose()?
        .unwrap_or(Owner(tx.session.id, None));
    for key in [
        format!("memory-sync:{}", owner.key()),
        format!("note-sync:{}", owner.key()),
    ] {
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(key)
            .execute(tx.connection())
            .await?;
    }
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(owner.sql())
        .execute(tx.connection())
        .await
        .map_err(policy)?;
    let checksums: Vec<_> = body
        .assets
        .as_ref()
        .into_iter()
        .flatten()
        .map(|v| v.sha256.clone())
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect();
    if !checksums.is_empty() {
        let present:i64=sqlx::query_scalar("SELECT count(DISTINCT sha256) FROM files WHERE purpose='note_asset' AND data_owner=$1::text::lumen_data_owner AND sha256=ANY($2)")
            .bind(owner.sql()).bind(&checksums).fetch_one(tx.connection()).await?;
        if present != checksums.len() as i64 {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Notizanhang zuerst vollständig übertragen.",
            ));
        }
    }
    let old=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT to_jsonb(d) FROM documents d WHERE id=$1 AND data_owner=$2::text::lumen_data_owner AND kind='note' FOR UPDATE OF d")
        .bind(id).bind(owner.sql()).fetch_optional(tx.connection()).await?;
    let title = if body.deleted { "" } else { &body.title };
    let text = if body.deleted { "" } else { &body.body };
    let row = if let Some(old) = old {
        let assets = if assets_provided {
            json!(body.assets)
        } else {
            old.0["note_assets"].clone()
        };
        let path = body
            .path
            .as_ref()
            .map_or_else(|| old.0["note_path"].clone(), |v| json!(v));
        if old.0["title"] == title
            && old.0["body"] == text
            && old.0["deleted"] == body.deleted
            && old.0["note_path"] == path
            && old.0["note_assets"] == assets
        {
            tx.commit().await?;
            return Ok(Json(
                json!({"applied":true,"note":file_read::public(old.0)}),
            ));
        }
        if old.0["revision"] != body.revision {
            tx.commit().await?;
            return Ok(Json(
                json!({"applied":false,"note":file_read::public(old.0)}),
            ));
        }
        sqlx::query_scalar::<_,SqlJson<Value>>("UPDATE documents SET title=$1,body=$2,deleted=$3,note_path=$4,note_assets=$5,revision=revision+1,updated=now() WHERE id=$6 RETURNING to_jsonb(documents)")
            .bind(title).bind(text).bind(body.deleted).bind(path.as_str()).bind(SqlJson(assets)).bind(id).fetch_one(tx.connection()).await.map_err(policy)?.0
    } else {
        if body.revision != 0 || body.deleted {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Notiz fehlt. Abgleich erneut laden.",
            ));
        }
        let count:i64=sqlx::query_scalar("SELECT count(*) FROM documents WHERE data_owner=$1::text::lumen_data_owner AND kind='note'").bind(owner.sql()).fetch_one(tx.connection()).await?;
        if count >= 5000 {
            return Err(ApiError(
                StatusCode::PAYLOAD_TOO_LARGE,
                "Maximal 5000 synchronisierte Notizen an diesem Speicherziel.",
            ));
        }
        let actor = tx.session.id;
        sqlx::query_scalar::<_,SqlJson<Value>>("INSERT INTO documents(id,data_owner,author_id,kind,title,body,note_path,note_assets) VALUES($1,$2::text::lumen_data_owner,$3,'note',$4,$5,$6,$7) ON CONFLICT(id) DO NOTHING RETURNING to_jsonb(documents)")
            .bind(id).bind(owner.sql()).bind(actor).bind(title).bind(text).bind(body.path).bind(SqlJson(json!(body.assets.unwrap_or_default())))
            .fetch_optional(tx.connection()).await.map_err(policy)?.ok_or(ApiError(StatusCode::CONFLICT,"Notizkennung ist nicht verfügbar."))?.0
    };
    document_event(
        &mut tx,
        &owner,
        if body.deleted {
            "document.deleted"
        } else {
            "document.changed"
        },
        &row,
    )
    .await?;
    tx.commit().await?;
    Ok(Json(json!({"applied":true,"note":file_read::public(row)})))
}

pub(crate) async fn document_event(
    tx: &mut RequestTransaction,
    owner: &Owner,
    kind: &str,
    row: &Value,
) -> Result<(), ApiError> {
    // Search snapshots and event cursors hold this same owner fence until their work commits.
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(owner.key())
        .execute(tx.connection())
        .await?;
    crate::drive_edit::event(
        tx,
        owner,
        kind,
        json!({"id":row["id"],"kind":row["kind"],"revision":row["revision"]}),
    )
    .await?;
    if row["kind"] == "note" || row["kind"] == "memory" {
        let data =
            PathBuf::from(std::env::var_os("LUMEN_DATA").unwrap_or_else(|| ".runtime/data".into()));
        crate::memory_cache::revoke(&data).await?;
    }
    Ok(())
}

#[derive(Deserialize)]
struct Cursor {
    after: Option<Uuid>,
}

pub(crate) async fn listing(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let Query(query) = Query::<Cursor>::try_from_uri(&uri).map_err(|_| invalid())?;
    let mut tx = db.begin_device(&headers, "notes").await?;
    let mut rows=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT to_jsonb(p) FROM (SELECT id,title,revision,deleted,note_path,lumen_data_role(data_owner) IN ('manager','editor') AS can_write FROM documents WHERE kind='note' AND ($1::uuid IS NULL OR id>$1) ORDER BY id LIMIT 101) p")
        .bind(query.after).fetch_all(tx.connection()).await?;
    let next = if rows.len() > 100 {
        rows[99].0["id"].clone()
    } else {
        Value::Null
    };
    rows.truncate(100);
    tx.commit().await?;
    Ok(Json(
        json!({"items":rows.into_iter().map(|v| v.0).collect::<Vec<_>>(),"next":next}),
    ))
}

pub(crate) async fn read(
    State(db): State<Database>,
    Path(identity): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    reject_retired_scope(&uri)?;
    let id = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    let mut tx = db.begin_device(&headers, "notes").await?;
    let row=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT to_jsonb(d)||jsonb_build_object('can_write',lumen_data_role(data_owner) IN ('manager','editor')) FROM documents d WHERE id=$1 AND kind='note'")
        .bind(id).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Notiz nicht gefunden oder nicht mehr freigegeben."))?;
    tx.commit().await?;
    Ok(Json(file_read::public(row.0)))
}
