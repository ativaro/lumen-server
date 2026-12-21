//! Project membership never grants access to the resources linked by a project.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

const CONFLICT: ApiError = ApiError(StatusCode::CONFLICT, "Projektkennung bereits verwendet.");

pub(crate) async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    uri: &Uri,
) -> Result<RequestTransaction, ApiError> {
    if uri.path().starts_with("/bridge/") {
        Ok(db.begin_device(headers, "projects").await?)
    } else {
        let mut tx = db.begin(headers, method, Scope::Profile).await?;
        if matches!(&tx.session.device, Device::Desktop { app, .. } if app == "photos") {
            let parts: Vec<_> = uri.path().split('/').filter(|v| !v.is_empty()).collect();
            let selector = method == Method::GET && uri.path() == "/api/project-collections";
            let attach = method == Method::POST
                && parts.len() == 4
                && parts[0] == "api"
                && parts[1] == "project-collections"
                && parts[3] == "links";
            if !(selector || attach)
                || tx
                    .project_resource_grants()
                    .await?
                    .is_none_or(|caps| !caps.iter().any(|c| c == "projects"))
            {
                return Err(crate::access::Error::Scope.into());
            }
        } else if tx.session.device != Device::Browser
            && !tx.session.capabilities.iter().any(|c| c == "projects")
        {
            return Err(crate::access::Error::Scope.into());
        }
        Ok(tx)
    }
}

pub(crate) async fn current(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    if !tx.lock_project(id).await? {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Projekt nicht gefunden oder nicht mehr freigegeben.",
        ));
    }
    let result: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'notes',notes,'archived',archived,'revision',revision,'created',created,'updated',updated,'role',lumen_collection_role(id)) FROM project_collections WHERE id=$1")
        .bind(id).fetch_optional(tx.connection()).await?;
    let result = result.ok_or(ApiError(
        StatusCode::NOT_FOUND,
        "Projekt nicht gefunden oder nicht mehr freigegeben.",
    ))?;
    Ok(crate::drive::public_row(result))
}

pub(crate) fn paired_tasks(tx: &RequestTransaction, uri: &Uri) -> Result<(), ApiError> {
    if uri.path().starts_with("/bridge/") && !tx.session.capabilities.iter().any(|v| v == "tasks") {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Gerätefähigkeit ist nicht freigegeben.",
        ));
    }
    Ok(())
}

pub(crate) async fn writable(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'notes',notes,'archived',archived,'revision',revision,'created',created,'updated',updated,'role',lumen_collection_role(id)) FROM project_collections WHERE id=$1 FOR UPDATE")
        .bind(id).fetch_optional(tx.connection()).await?;
    let row = row
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Projekt nicht gefunden oder nicht mehr freigegeben.",
        ))?
        .0;
    if !matches!(row["role"].as_str(), Some("manager" | "editor")) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieses Projekt ist nur zum Lesen freigegeben.",
        ));
    }
    Ok(crate::file_read::public(row))
}

/// Writers acquire the exclusive project lock directly, avoiding shared-lock upgrade deadlocks.
pub(crate) async fn editable_or_current(
    tx: &mut RequestTransaction,
    id: Uuid,
) -> Result<Value, ApiError> {
    let editable:bool=sqlx::query_scalar("SELECT coalesce((SELECT NOT archived AND lumen_collection_role(id) IN ('manager','editor') FROM project_collections WHERE id=$1),false)").bind(id).fetch_one(tx.connection()).await?;
    if editable {
        writable(tx, id).await
    } else {
        current(tx, id).await
    }
}

pub(crate) async fn editing(
    tx: &mut RequestTransaction,
    id: Uuid,
    revision: i64,
) -> Result<Value, ApiError> {
    let row = writable(tx, id).await?;
    if row["revision"].as_i64() != Some(revision) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Projekt inzwischen geändert. Bitte neu laden.",
        ));
    }
    Ok(row)
}

pub(crate) async fn changed(
    tx: &mut RequestTransaction,
    project: Uuid,
    id: Uuid,
) -> Result<(), ApiError> {
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("project:{project}"))
        .execute(tx.connection())
        .await?;
    let payload = tx.event_payload(json!({"id":id}));
    sqlx::query("INSERT INTO events(project_id,kind,payload) VALUES($1,'project.changed',$2)")
        .bind(project)
        .bind(SqlJson(payload))
        .execute(tx.connection())
        .await?;
    Ok(())
}

pub(crate) fn title(raw: &str) -> Result<String, ApiError> {
    let value = raw.trim_matches(lumen_memory::unicode::whitespace);
    if value.is_empty() || raw.chars().count() > 160 || raw.contains('\0') {
        return Err(invalid());
    }
    Ok(value.to_owned())
}

pub(crate) fn revision(value: &Value) -> Result<i64, ApiError> {
    item_revision(value).and_then(|v| (v >= 1).then_some(v).ok_or_else(invalid))
}

pub(crate) fn item_revision(value: &Value) -> Result<i64, ApiError> {
    match value {
        Value::Bool(v) => Some(i64::from(*v)),
        Value::Number(v) => v.as_i64().or_else(|| {
            v.as_f64()
                .filter(|v| v.fract() == 0.0 && *v >= 0.0 && *v < (i64::MAX as f64))
                .map(|v| v as i64)
        }),
        Value::String(v) => v
            .trim_matches(lumen_memory::unicode::whitespace)
            .parse()
            .ok(),
        _ => None,
    }
    .filter(|v| *v >= 0)
    .ok_or_else(invalid)
}

pub(crate) async fn read(
    State(db): State<Database>,
    Path(identity): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET, &uri).await?;
    let id = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let after = offset(params.get("offset"))?;
    let result = details(&mut tx, id, after).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn details(
    tx: &mut RequestTransaction,
    id: Uuid,
    after: i64,
) -> Result<Value, ApiError> {
    if !(0..=5000).contains(&after) {
        return Err(invalid());
    }
    let project = current(tx, id).await?;
    let mut rows: Vec<(String,Uuid,SqlJson<Value>)> = sqlx::query_as("SELECT kind,resource_id,jsonb_build_object('kind',kind,'resource_id',resource_id,'created',created) FROM project_collection_links WHERE project_id=$1 ORDER BY created,kind,resource_id LIMIT 51 OFFSET $2")
        .bind(id).bind(after).fetch_all(tx.connection()).await?;
    let next = (rows.len() > 50).then_some(after + 50);
    rows.truncate(50);
    let references = rows
        .iter()
        .map(|(kind, id, _)| (kind.clone(), *id))
        .collect::<Vec<_>>();
    let mut resources = crate::project_sources::resolve(tx, &references).await?;
    let links = rows
        .into_iter()
        .map(|(kind, id, mut row)| {
            let mut resource = resources.remove(&(kind.clone(), id));
            if kind == "url"
                && let Some(link) = resource.as_mut()
            {
                // Whether the public reader of a project conversation can open this address.
                link["readable"] = json!(
                    link["url"]
                        .as_str()
                        .is_some_and(|url| crate::mail_html::image_url(url).is_some())
                );
            }
            row.0["available"] = json!(resource.is_some());
            row.0["resource"] = resource.unwrap_or(Value::Null);
            crate::drive::public_row(row)
        })
        .collect::<Vec<_>>();
    Ok(json!({"project":project,"links":links,"next_offset":next}))
}

/// The conversations of a project, newest first: those linked to it (its sources) and the asker's own
/// conversations held in it. A conversation removed as a source stays listed with `source: false`.
pub(crate) async fn conversations(
    State(db): State<Database>,
    Path(identity): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET, &uri).await?;
    let id = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let after = offset(params.get("offset"))?;
    current(&mut tx, id).await?;
    let mut rows:Vec<(Uuid,bool)>=sqlx::query_as("WITH c AS(SELECT resource_id AS id,true AS source,created FROM project_collection_links WHERE project_id=$1 AND kind='conversation' UNION ALL SELECT t.conversation_id,false,t.created FROM project_chat_contexts p JOIN tasks t ON t.id=p.task_id WHERE p.project_id=$1 AND t.kind='assistant' AND NOT t.dismissed AND t.conversation_id IS NOT NULL) SELECT id,bool_or(source) FROM c GROUP BY id ORDER BY max(created) DESC,id LIMIT 51 OFFSET $2")
        .bind(id).bind(after).fetch_all(tx.connection()).await?;
    let next = (rows.len() > 50).then_some(after + 50);
    rows.truncate(50);
    let references = rows
        .iter()
        .map(|(id, _)| ("conversation".to_owned(), *id))
        .collect::<Vec<_>>();
    let mut resources = crate::project_sources::resolve(&mut tx, &references).await?;
    let items = rows
        .into_iter()
        .filter_map(|(id, source)| {
            let resource = resources.remove(&("conversation".to_owned(), id));
            (source || resource.is_some()).then(|| json!({"kind":"conversation","resource_id":id,"source":source,"available":resource.is_some(),"resource":resource}))
        })
        .collect::<Vec<_>>();
    tx.commit().await?;
    Ok(Json(json!({"items":items,"next_offset":next})))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Create {
    id: Uuid,
    title: String,
    #[serde(default)]
    notes: String,
}

pub(crate) async fn create(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    create_request(db, request, None).await
}

pub(crate) async fn create_paired(
    State(db): State<Database>,
    Path(identity): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    create_request(db, request, Some(identity)).await
}

async fn create_request(
    db: Database,
    request: Request,
    identity: Option<String>,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let scope = (!uri.path().starts_with("/bridge/")).then_some(Scope::Area("projects"));
    let (headers, mut value, _slot) =
        crate::notes::input(&db, request, 256 * 1024, scope, "projects").await?;
    if let Some(identity) = identity {
        value =
            json!({"id":Uuid::parse_str(&identity).map_err(|_|invalid())?,"title":value["title"]});
    }
    let mut body: Create = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.notes.chars().count() > 12000 || body.notes.contains('\0') {
        return Err(invalid());
    }
    body.title = title(&body.title)?;
    crate::telemetry::owned_request(async move {
        let _slot = _slot;
        let mut tx = begin(&db, &headers, &Method::POST, &uri).await?;
        let result = insert(&mut tx, body.id, &body.title, &body.notes).await?;
        tx.commit().await?;
        Ok(result)
    })
    .await
    .map(Json)
}

pub(crate) fn offset(value: Option<&String>) -> Result<i64, ApiError> {
    let offset = integer(value.map(String::as_str).unwrap_or("0"))?;
    (0..=5000)
        .contains(&offset)
        .then_some(offset)
        .ok_or_else(invalid)
}

pub(crate) fn integer(value: &str) -> Result<i64, ApiError> {
    let value = value.trim_matches(lumen_memory::unicode::whitespace);
    let integer = if let Some((integer, fraction)) = value.split_once('.') {
        if fraction.is_empty() || !fraction.bytes().all(|v| v == b'0') {
            return Err(invalid());
        }
        integer
    } else {
        value
    };
    let digits = integer
        .strip_prefix(['+', '-'])
        .unwrap_or(integer)
        .as_bytes();
    if digits.is_empty()
        || digits.iter().enumerate().any(|(i, v)| {
            !v.is_ascii_digit()
                && !(*v == b'_'
                    && i > 0
                    && i + 1 < digits.len()
                    && digits[i - 1].is_ascii_digit()
                    && digits[i + 1].is_ascii_digit())
        })
    {
        return Err(invalid());
    }
    integer
        .replace('_', "")
        .parse::<i64>()
        .map_err(|_| invalid())
}

pub(crate) async fn list(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET, &uri).await?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let after = offset(params.get("offset"))?;
    let legacy = uri.path() == "/bridge/projects";
    let query = params.get("query").map(String::as_str).unwrap_or("");
    if !legacy && query.chars().count() > 200 {
        return Err(invalid());
    }
    let result = list_values(&mut tx, query, after, legacy).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn insert(
    tx: &mut RequestTransaction,
    id: Uuid,
    title: &str,
    notes: &str,
) -> Result<Value, ApiError> {
    let title = self::title(title)?;
    if notes.chars().count() > 12000 || notes.contains('\0') {
        return Err(invalid());
    }
    // A stable ID makes retries safe, including two first requests racing each other.
    sqlx::query("INSERT INTO project_collections(id,owner_id,title,notes) VALUES($1,$2,$3,$4) ON CONFLICT DO NOTHING")
        .bind(id).bind(tx.session.id).bind(&title).bind(notes).execute(tx.connection()).await?;
    let result: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'notes',notes,'archived',archived,'revision',revision,'created',created,'updated',updated,'role',lumen_collection_role(id)) FROM project_collections WHERE id=$1 AND owner_id=lumen_uid() AND title=$2 AND notes=$3")
        .bind(id).bind(title).bind(notes).fetch_optional(tx.connection()).await?;
    let result = crate::drive::public_row(result.ok_or(CONFLICT)?);
    crate::chat_links::noted(tx, id, "", notes).await?;
    Ok(result)
}

pub(crate) async fn list_values(
    tx: &mut RequestTransaction,
    query: &str,
    after: i64,
    legacy: bool,
) -> Result<Value, ApiError> {
    if query.chars().count() > 200 || !(0..=5000).contains(&after) {
        return Err(invalid());
    }
    let limit = if legacy { 100 } else { 50 };
    let rows: Vec<SqlJson<Value>> = if legacy {
        sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'owned',owner_id=lumen_uid(),'role',lumen_collection_role(id)) FROM project_collections ORDER BY created,id LIMIT 101 OFFSET $1").bind(after).fetch_all(tx.connection()).await?
    } else {
        sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'archived',archived,'revision',revision,'created',created,'updated',updated,'role',lumen_collection_role(id)) FROM project_collections WHERE strpos(lower(title||' '||notes),lower($1))>0 ORDER BY updated DESC,id LIMIT 51 OFFSET $2").bind(query).bind(after).fetch_all(tx.connection()).await?
    };
    let next = (rows.len() > limit).then_some(after + limit as i64);
    let result = json!({"items":rows.into_iter().take(limit).map(crate::drive::public_row).collect::<Vec<_>>(),"next_offset":next});
    Ok(result)
}
