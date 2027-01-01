//! Paired Notes share the existing versioned document rows and RLS grants.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    file_read,
    file_upload::Owner,
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
    response::Response,
};
use futures_util::StreamExt;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::{
    collections::{BTreeSet, HashMap},
    path::{Component, Path as FilePath, PathBuf},
    time::Duration,
};
use uuid::Uuid;

/// Eight request bodies are held in memory at a time; the others wait in the order they came. Notes save themselves
/// (measured: two places capped saving at about 500 a second, and two clients that send slowly held both of them, so
/// that nobody could save or search). Eight such senders still do.
static BODIES: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(8);

/// The wait outlasts a whole server writing at the same moment (70 people into one chat are done within a few seconds)
/// and stays below the web client's 30 s and the database's 15 s for an idle transaction.
pub async fn work_slot() -> Result<tokio::sync::SemaphorePermit<'static>, ApiError> {
    let busy = || {
        ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Der Dienst ist vorübergehend nicht verfügbar.",
        )
    };
    tokio::time::timeout(Duration::from_secs(10), BODIES.acquire())
        .await
        .map_err(|_| busy())?
        .map_err(|_| busy())
}

/// Every version of notes, and whether "Earlier versions" lists it: of each writer the newest of each five minutes (a
/// note that saves itself makes one in every typing pause), and what stood before much was taken out.
macro_rules! versions_listed {
    ($of:literal) => {
        concat!("(SELECT document_id,revision,title,updated,writer,by_lumen,
            row_number() OVER (PARTITION BY document_id,writer,by_lumen,floor(extract(epoch FROM updated)/300) ORDER BY revision DESC)=1
            OR coalesce(lead(octet_length(body)) OVER (PARTITION BY document_id ORDER BY revision)<octet_length(body)-200,false) AS listed,
            coalesce(lag(octet_length(body)) OVER (PARTITION BY document_id ORDER BY revision)>octet_length(body)+200,false) AS emptied
            FROM note_versions WHERE ", $of, ") v")
    };
}

/// The earlier versions of a note as the app lists them, newest first: which revision, and when. No word of theirs.
pub(crate) async fn earlier(
    tx: &mut RequestTransaction,
    id: Uuid,
    offset: i64,
) -> Result<Vec<SqlJson<Value>>, sqlx::Error> {
    sqlx::query_scalar(concat!("SELECT jsonb_build_object('revision',v.revision,'updated',v.updated) FROM ", versions_listed!("document_id=$1"), " WHERE listed AND v.revision<(SELECT revision FROM documents WHERE id=$1) ORDER BY v.revision DESC LIMIT 100 OFFSET $2"))
        .bind(id)
        .bind(offset)
        .fetch_all(tx.connection())
        .await
}

/// What lies between the listed versions goes after 30 days: until then something written offline may build on it
/// (`document_write::version`). Nothing goes from before versions knew their writer, and nothing much was taken out in:
/// the version before it is listed because of it.
pub(crate) async fn thin_versions(db: &Database) -> Result<u64, ApiError> {
    let mut tx = db.worker_transaction().await?;
    // a server that was off for more than a week keeps what became 30 days old meanwhile.
    let gone = sqlx::query(concat!(
        "DELETE FROM note_versions n USING ",
        versions_listed!(
            "document_id IN (SELECT document_id FROM note_versions WHERE writer IS NOT NULL AND updated BETWEEN now()-interval '37 days' AND now()-interval '30 days')"
        ),
        " WHERE n.document_id=v.document_id AND n.revision=v.revision AND NOT v.listed AND NOT v.emptied AND v.writer IS NOT NULL AND v.updated<now()-interval '30 days'"
    ))
    .execute(&mut *tx)
    .await?
    .rows_affected();
    tx.commit().await?;
    Ok(gone)
}

pub async fn history(
    State(db): State<Database>,
    Path(path): Path<HashMap<String, String>>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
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
        let rows: Vec<(Option<Uuid>, bool, SqlJson<Value>)> = sqlx::query_as(concat!("SELECT writer,by_lumen,jsonb_build_object('document_id',document_id,'revision',revision,'title',title,'updated',updated) FROM ", versions_listed!("document_id=$1"), " WHERE listed ORDER BY revision DESC LIMIT 100 OFFSET $2"))
            .bind(identity).bind(offset).fetch_all(tx.connection()).await?;
        let known = crate::chat::names(&mut tx).await?;
        let me = tx.session.id;
        json!(
            rows.into_iter()
                .map(|(writer, lumen, row)| {
                    let mut row = crate::drive::public_row(row);
                    // Who it was, where that is somebody else or Lumen for them; a version from before this was kept
                    // says nothing.
                    if lumen {
                        row["lumen"] = json!(true);
                    }
                    if let Some(name) = writer
                        .filter(|who| lumen || *who != me)
                        .and_then(|who| known.get(&who))
                    {
                        row["writer"] = json!(name);
                    }
                    row
                })
                .collect::<Vec<_>>()
        )
    };
    tx.commit().await?;
    Ok(Json(result))
}

pub async fn trash(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    db.begin(&headers, &Method::GET, Scope::Area("notes"))
        .await?
        .commit()
        .await?;
    let slot = crate::document_page::slot().await?;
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
    let writable = params
        .get("writable")
        .map(|value| value.parse::<bool>().map_err(|_| invalid()))
        .transpose()?
        .unwrap_or(false);
    let rows:Vec<(Uuid,SqlJson<Value>)>=sqlx::query_as(r#"
        SELECT d.id,to_jsonb(d)||jsonb_build_object('can_write',lumen_data_role(d.data_owner) IN ('manager','editor'),
          'title',coalesce(nullif(d.title,''),v.title,'Gelöschte Notiz'),'body',coalesce(nullif(d.body,''),v.body,''),
          'restorable',v.title IS NOT NULL)
        FROM documents d LEFT JOIN LATERAL(SELECT title,body FROM note_versions WHERE document_id=d.id ORDER BY revision DESC LIMIT 1) v ON true
        WHERE d.kind='note' AND d.deleted AND d.purged IS NULL AND (NOT $2 OR lumen_data_role(d.data_owner) IN ('manager','editor'))
        ORDER BY d.updated DESC,d.id LIMIT 100 OFFSET $1
    "#).bind(offset).bind(writable).fetch_all(tx.connection()).await?;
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
    let (encoded, slot) = result;
    crate::document_page::response(db, headers, ids, "notes", "note", encoded, slot).await
}

pub(crate) const PURGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Diese Notiz wurde endgültig gelöscht.",
);

#[derive(Deserialize)]
struct Restore {
    revision: i64,
    version: Option<i64>,
}
pub async fn restore(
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
    let row = restore_in(&mut tx, id, body.revision, body.version).await?;
    tx.commit().await?;
    let result = tokio::task::spawn_blocking(move || {
        let _slot = slot;
        let mut row = crate::file_read::public(row.0);
        row["can_write"] = json!(true);
        row["tags"] = json!(crate::note_tags::tags(row["body"].as_str().unwrap_or("")));
        row["checklist"] = crate::note_checklist::summary(row["body"].as_str().unwrap_or(""));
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

/// A note out of the bin, or back to an earlier version, at the revision the caller saw.
pub(crate) async fn restore_in(
    tx: &mut RequestTransaction,
    id: Uuid,
    revision: i64,
    version: Option<i64>,
) -> Result<SqlJson<Value>, ApiError> {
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
    if !current.0["purged"].is_null() {
        return Err(PURGED);
    }
    if current.0["revision"] != revision {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Notiz wurde inzwischen geändert. Bitte neu laden.",
        ));
    }
    if version.is_none() && current.0["deleted"] != true {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Diese Notiz ist nicht im Papierkorb.",
        ));
    }
    let selected:SqlJson<Value>=sqlx::query_scalar("SELECT jsonb_build_object('title',title,'body',body,'assets',note_assets) FROM note_versions WHERE document_id=$1 AND ($2::bigint IS NULL OR revision=$2) ORDER BY revision DESC LIMIT 1")
        .bind(id).bind(version).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Für diese Notiz ist keine wiederherstellbare Version vorhanden."))?;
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
    document_event(tx, &owner, "document.changed", &row.0, false).await?;
    Ok(row)
}

pub async fn paired_input(
    db: &Database,
    request: Request,
    limit: usize,
) -> Result<(HeaderMap, Value, tokio::sync::SemaphorePermit<'static>), ApiError> {
    input(db, request, limit, None, "notes").await
}

pub async fn browser_input(
    db: &Database,
    request: Request,
) -> Result<(HeaderMap, Value, tokio::sync::SemaphorePermit<'static>), ApiError> {
    input(
        db,
        request,
        4 * 1024 * 1024,
        Some(Scope::Area("notes")),
        "notes",
    )
    .await
}

pub(crate) async fn document_input(
    db: &Database,
    request: Request,
) -> Result<(HeaderMap, Value, tokio::sync::SemaphorePermit<'static>), ApiError> {
    input(db, request, 4 * 1024 * 1024, Some(Scope::Profile), "notes").await
}

pub async fn input(
    db: &Database,
    request: Request,
    limit: usize,
    scope: Option<Scope<'static>>,
    capability: &str,
) -> Result<(HeaderMap, Value, tokio::sync::SemaphorePermit<'static>), ApiError> {
    let headers = request.headers().clone();
    if let Some(scope) = scope {
        db.begin(&headers, request.method(), scope)
            .await?
            .commit()
            .await?;
    } else {
        db.begin_device(&headers, capability)
            .await?
            .commit()
            .await?;
    }
    body(request, limit).await
}

/// `input` for a bridge route that takes the person's own key of the desktop as well as the device token
/// (`Database::begin_seat`): the credential is checked before the body is read.
pub(crate) async fn seat_input(
    db: &Database,
    request: Request,
    limit: usize,
    capability: &str,
) -> Result<(HeaderMap, Value, tokio::sync::SemaphorePermit<'static>), ApiError> {
    db.begin_seat(request.headers(), capability)
        .await?
        .commit()
        .await?;
    body(request, limit).await
}

/// A bounded JSON object body of an already authenticated request, with one of the places for bodies.
pub async fn body(
    request: Request,
    limit: usize,
) -> Result<(HeaderMap, Value, tokio::sync::SemaphorePermit<'static>), ApiError> {
    let slot = work_slot().await?;
    let (headers, value) = object(request, limit).await?;
    Ok((headers, value, slot))
}

/// A bounded JSON object body of an already authenticated request.
pub(crate) async fn object(request: Request, limit: usize) -> Result<(HeaderMap, Value), ApiError> {
    let headers = request.headers().clone();
    let bytes = tokio::time::timeout(Duration::from_secs(60), bytes(request.into_body(), limit))
        .await
        .map_err(|_| invalid())??;
    let value: Value = serde_json::from_slice(&bytes).map_err(|_| invalid())?;
    let object = value.as_object().ok_or_else(invalid)?;
    if ["data_owner", "owner_user_id", "owner_project_id"]
        .iter()
        .any(|k| object.contains_key(*k))
    {
        return Err(invalid());
    }
    Ok((headers, value))
}

/// A request body of at most `limit` bytes. One with an order that weighs more is read to its end before it is
/// refused: answered while it is still being sent, the connection can be reset before the sentence arrives.
pub(crate) async fn bytes(body: axum::body::Body, limit: usize) -> Result<Vec<u8>, ApiError> {
    let order = limit == crate::task_create::PROMPT_BODY;
    let mut parts = body.into_data_stream();
    let (mut bytes, mut size) = (Vec::new(), 0usize);
    while let Some(part) = parts.next().await {
        let part = part.map_err(|_| invalid())?;
        size = size.saturating_add(part.len());
        if size <= limit {
            bytes.extend_from_slice(&part);
        } else if order {
            bytes = Vec::new();
        } else {
            return Err(invalid());
        }
    }
    if size > limit {
        return Err(crate::task_create::TOO_HEAVY);
    }
    Ok(bytes)
}

pub fn valid_path(value: &str) -> bool {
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

pub async fn change(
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
    let readable = old.as_ref().is_some_and(|old| old.0["ai_allowed"] == true);
    // An older copy of a note that is deleted for good brings nothing back; that it was deleted too is said again.
    if let Some(old) = &old
        && !old.0["purged"].is_null()
    {
        if !body.deleted {
            return Err(PURGED);
        }
        tx.commit().await?;
        return Ok(Json(
            json!({"applied":true,"note":file_read::public(old.0.clone())}),
        ));
    }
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
        let count:i64=sqlx::query_scalar("SELECT count(*) FROM documents WHERE data_owner=$1::text::lumen_data_owner AND kind='note' AND purged IS NULL").bind(owner.sql()).fetch_one(tx.connection()).await?;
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
        body.deleted || readable && row["ai_allowed"] != true,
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
    lost: bool,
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
    // `lost`: someone who could search this document may no longer. Only that one leaves the search indexes.
    if lost && (row["kind"] == "note" || row["kind"] == "memory") {
        let data =
            PathBuf::from(std::env::var_os("LUMEN_DATA").unwrap_or_else(|| ".runtime/data".into()));
        let id = row["id"].as_str().and_then(|id| Uuid::parse_str(id).ok());
        crate::memory_cache::forget(&data, id.ok_or_else(invalid)?).await?;
    }
    Ok(())
}

#[derive(Deserialize)]
struct Cursor {
    after: Option<Uuid>,
}

pub async fn listing(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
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

pub async fn read(
    State(db): State<Database>,
    Path(identity): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let id = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    let mut tx = db.begin_device(&headers, "notes").await?;
    let row=sqlx::query_scalar::<_,SqlJson<Value>>("SELECT to_jsonb(d)||jsonb_build_object('can_write',lumen_data_role(data_owner) IN ('manager','editor')) FROM documents d WHERE id=$1 AND kind='note'")
        .bind(id).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Notiz nicht gefunden oder nicht mehr freigegeben."))?;
    tx.commit().await?;
    Ok(Json(file_read::public(row.0)))
}
