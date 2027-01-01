//! Human document reads authorize the stored kind before fetching any content.
use crate::{
    access::{Database, Device, Scope},
    api::{ApiError, invalid},
    file_read,
};
use axum::{
    Json,
    extract::{Path, Query, State},
    http::{HeaderMap, Method, StatusCode, Uri},
    response::{IntoResponse, Response},
};
use serde_json::{Value, json};
use sqlx::{Row, types::Json as SqlJson};
use uuid::Uuid;

pub(crate) fn area(kind: &str) -> Result<&'static str, ApiError> {
    match kind {
        "note" => Ok("notes"),
        "memory" => Ok("memory_sync"),
        "project" => Ok("projects"),
        _ => Err(invalid()),
    }
}

pub(crate) async fn context(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    identity: &str,
) -> Result<(Uuid, &'static str), ApiError> {
    // Profile authenticates this metadata lookup; the stored kind then decides actual app access.
    let mut tx = db.begin(headers, method, Scope::Profile).await?;
    let notes_only = match &tx.session.device {
        Device::Desktop { app, .. } if app == "notes" => true,
        Device::Desktop { .. } => return Err(crate::access::Error::Scope.into()),
        _ => false,
    };
    let id = Uuid::parse_str(identity).map_err(|_| {
        if matches!(
            tx.session.device,
            Device::Mobile(_) | Device::Desktop { .. }
        ) {
            ApiError(StatusCode::NOT_FOUND, "Eintrag nicht gefunden.")
        } else {
            invalid()
        }
    })?;
    let kind: Option<String> = sqlx::query_scalar(
        "SELECT kind FROM documents WHERE id=$1 AND NOT deleted AND (NOT $2 OR kind='note')",
    )
    .bind(id)
    .bind(notes_only)
    .fetch_optional(tx.connection())
    .await?;
    let kind = kind.ok_or(ApiError(StatusCode::NOT_FOUND, "Eintrag nicht gefunden."))?;
    let area = area(&kind)?;
    if tx.session.device != Device::Browser && !tx.session.capabilities.iter().any(|v| v == area) {
        return Err(crate::access::Error::Scope.into());
    }
    tx.commit().await?;
    Ok((id, area))
}

pub async fn list(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    let tx = db.begin(&headers, &Method::GET, Scope::Profile).await?;
    if matches!(&tx.session.device, Device::Desktop { app, .. } if app != "notes") {
        return Err(crate::access::Error::Scope.into());
    }
    let Query(params) = Query::<std::collections::HashMap<String, String>>::try_from_uri(&uri)
        .map_err(|_| invalid())?;
    let kind = match params.get("kind").map(String::as_str).unwrap_or("note") {
        "note" => "note",
        "memory" => "memory",
        "project" => "project",
        _ => return Err(invalid()),
    };
    let area = area(kind)?;
    if tx.session.device != Device::Browser
        && !tx.session.capabilities.iter().any(|value| value == area)
    {
        return Err(crate::access::Error::Scope.into());
    }
    tx.commit().await?;
    let q = params.get("q").map(String::as_str).unwrap_or("");
    // Notes asks with `tasks=app` for the list without what the Infrastructure app keeps as
    // tasks; a search still finds them, and every other reader gets everything.
    let hide = kind == "note" && q.is_empty() && params.get("tasks").is_some_and(|v| v == "app");
    let collection = params.get("collection").cloned();
    let category = params.get("memory_category").cloned();
    let offset = params
        .get("offset")
        .map(|v| v.parse::<i64>())
        .transpose()
        .map_err(|_| invalid())?
        .unwrap_or(0);
    if q.chars().count() > 200
        || collection.as_ref().is_some_and(|v| v.chars().count() > 512)
        || category.as_ref().is_some_and(|v| {
            !matches!(
                v.as_str(),
                "fact" | "preference" | "decision" | "solution" | "profile" | "correction"
            )
        })
        || !(0..=5000).contains(&offset)
    {
        return Err(invalid());
    }
    let ai_only = crate::drive_edit::boolean(&json!(params), "ai_only", Some(false))?;
    let (q, selected) = if kind == "note" {
        crate::note_tags::search_terms(q)
            .map_err(|message| ApiError(StatusCode::UNPROCESSABLE_ENTITY, message))?
    } else {
        (q.to_owned(), Vec::new())
    };
    let query = format!("%{q}%");
    let tagged = !selected.is_empty();
    let category = if tagged { None } else { category };
    let mut slot = crate::document_page::slot().await?;
    let mut result = Vec::new();
    let mut after = None::<(String, Uuid)>;
    let mut scanned = 0usize;
    let mut skipped = 0i64;
    let mut hidden = Vec::<Uuid>::new();
    if hide {
        let mut tx = db.begin(&headers, &Method::GET, Scope::Area(area)).await?;
        hidden = crate::infrastructure_guides::task_notes(&mut tx).await?;
        tx.commit().await?;
    }
    loop {
        let mut tx = db.begin(&headers, &Method::GET, Scope::Area(area)).await?;
        let rows: Vec<(Uuid,String,SqlJson<Value>)> = sqlx::query_as(r#"
          SELECT d.id,d.updated::text,to_jsonb(d)||jsonb_build_object('can_write',lumen_data_role(data_owner) IN ('manager','editor'))
          FROM documents d WHERE kind=$1 AND NOT deleted
          AND data_owner=ANY(ARRAY(SELECT lumen_data_destinations()))
          AND (title ILIKE $2 OR body ILIKE $2) AND ($3::text IS NULL OR collection=$3)
          AND (NOT $4 OR ai_allowed)
          AND ($5::text IS NULL OR (kind='memory' AND (coalesce(memory_meta->>'kind','fact')=$5
             OR ($5='profile' AND coalesce(memory_meta->>'kind','fact') IN ('fact','preference','decision') AND coalesce(memory_meta->>'scope','global')='global')
             OR ($5='correction' AND memory_meta->>'correction'='true'))))
          AND ($6::text IS NULL OR updated < $6::text::timestamptz OR (updated=$6::text::timestamptz AND id>$7))
          AND d.id<>ALL($10)
          ORDER BY updated DESC,id LIMIT $8 OFFSET $9
        "#).bind(kind).bind(&query).bind(&collection).bind(ai_only).bind(&category)
          .bind(after.as_ref().map(|v|v.0.as_str())).bind(after.as_ref().map(|v|v.1))
          .bind(if tagged {25i64} else {100}).bind(if tagged {0} else {offset}).bind(&hidden)
          .fetch_all(tx.connection()).await?;
        tx.commit().await?;
        let last = rows.last().map(|(id, updated, _)| (updated.clone(), *id));
        let short = rows.len() < 25;
        let selected = selected.clone();
        (result,slot,scanned,skipped)=tokio::task::spawn_blocking(move || {
            for (_,_,row) in rows {
                if tagged {
                    scanned+=row.0["body"].as_str().unwrap_or("").len();
                    if scanned>64*1024*1024 { return Err(ApiError(StatusCode::UNPROCESSABLE_ENTITY,"Die Tag-Suche ist zu groß. Bitte mit Text oder einer Sammlung eingrenzen.")); }
                }
                let mut row=file_read::public(row.0);
                if kind=="note" {
                    let values=crate::note_tags::tags(row["body"].as_str().unwrap_or(""));
                    if tagged && !crate::note_tags::matches_tags(&values,&selected) {continue;}
                    row["tags"]=json!(values);
                    row["checklist"]=crate::note_checklist::summary(row["body"].as_str().unwrap_or(""));
                }
                if tagged && skipped<offset {skipped+=1; continue;}
                result.push(row);
                if result.len()==100 {break;}
            }
            Ok((result,slot,scanned,skipped))
        }).await.map_err(|_|ApiError(StatusCode::INTERNAL_SERVER_ERROR,"Einträge konnten nicht verarbeitet werden."))??;
        if !tagged || result.len() == 100 || short {
            break;
        }
        after = last;
    }
    let ids = result
        .iter()
        .filter_map(|v| v["id"].as_str().and_then(|v| Uuid::parse_str(v).ok()))
        .collect();
    let (encoded, slot) = tokio::task::spawn_blocking(move || {
        serde_json::to_vec(&result).map(|encoded| (encoded, slot))
    })
    .await
    .map_err(|_| {
        ApiError(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Einträge konnten nicht verarbeitet werden.",
        )
    })?
    .map_err(|_| {
        ApiError(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Einträge konnten nicht verarbeitet werden.",
        )
    })?;
    crate::document_page::response(db, headers, ids, area, kind, encoded, slot).await
}

pub async fn read(
    State(db): State<Database>,
    Path(identity): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    let (id, area) = context(&db, &headers, &Method::GET, &identity).await?;
    let slot = crate::notes::work_slot().await?;
    let mut tx = db.begin(&headers, &Method::GET, Scope::Area(area)).await?;
    let row:SqlJson<Value>=sqlx::query_scalar("SELECT to_jsonb(d)||jsonb_build_object('can_write',lumen_data_role(data_owner) IN ('manager','editor')) FROM documents d WHERE id=$1 AND NOT deleted AND kind=$2")
        .bind(id).bind(match area {"notes"=>"note","memory_sync"=>"memory",_=>"project"}).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Eintrag nicht gefunden."))?;
    tx.commit().await?;
    let export = uri.path().ends_with("/export");
    let response = tokio::task::spawn_blocking(move || {
        let _slot = slot;
        let mut row = file_read::public(row.0);
        if export {
            let label = if row["kind"] == "memory" {
                "Gedaechtnis-Eintrag-"
            } else {
                "Notiz-"
            };
            let name = format!("attachment; filename=\"Lumen-{label}{id}.md\"");
            Response::builder()
                .header("content-type", "text/markdown; charset=utf-8")
                .header("content-disposition", name)
                .header("content-security-policy", "default-src 'none'; sandbox")
                .body(axum::body::Body::from(format!(
                    "# {}\n\n{}\n",
                    row["title"].as_str().unwrap_or(""),
                    row["body"].as_str().unwrap_or("")
                )))
                .expect("validated UUID and constant headers")
        } else {
            if row["kind"] == "note" {
                row["tags"] = json!(crate::note_tags::tags(row["body"].as_str().unwrap_or("")));
                row["checklist"] =
                    crate::note_checklist::summary(row["body"].as_str().unwrap_or(""));
            }
            Json(row).into_response()
        }
    })
    .await
    .map_err(|_| {
        ApiError(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Eintrag konnte nicht verarbeitet werden.",
        )
    })?;
    let mut tx = db.begin(&headers, &Method::GET, Scope::Area(area)).await?;
    let visible: bool =
        sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM documents WHERE id=$1 AND NOT deleted)")
            .bind(id)
            .fetch_one(tx.connection())
            .await?;
    if !visible {
        return Err(ApiError(StatusCode::NOT_FOUND, "Eintrag nicht gefunden."));
    }
    tx.commit().await?;
    Ok(response)
}

enum Reference {
    Id(Uuid),
    Path(String),
}

fn reference(raw: &str, base: Option<&str>) -> Option<Reference> {
    let mut url = raw
        .trim_start_matches(|c: char| c <= ' ')
        .replace(['\t', '\r', '\n'], "");
    if let Some(colon) = url.find(':')
        && colon > 0
        && url.as_bytes()[0].is_ascii_alphabetic()
        && url[..colon]
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'+' | b'-' | b'.'))
    {
        return None;
    }
    if url.starts_with("//") {
        let end = url[2..]
            .find(['/', '?', '#'])
            .map(|v| v + 2)
            .unwrap_or(url.len());
        if end > 2 {
            return None;
        }
        url = url[2..].to_owned();
    }
    let url = url.split('#').next().unwrap_or("");
    let (path, query) = url.split_once('?').unwrap_or((url, ""));
    if let Some((_, value)) = form_urlencoded::parse(query.as_bytes())
        .find(|(key, value)| key == "document" && !value.is_empty())
        && let Ok(id) = Uuid::parse_str(&value)
    {
        return Some(Reference::Id(id));
    }
    let base = base?;
    if path.is_empty() || path.starts_with('/') {
        return None;
    }
    let path = percent_encoding::percent_decode_str(path).decode_utf8_lossy();
    if path.starts_with('/') || path.contains(['\0', '\\']) {
        return None;
    }
    let dir = base.rsplit_once('/').map(|(dir, _)| dir).unwrap_or("");
    let joined = format!("{dir}/{path}");
    let mut parts = Vec::new();
    for part in joined.split('/') {
        match part {
            "" | "." => {}
            ".." if parts.last().is_some_and(|v| *v != "..") => {
                parts.pop();
            }
            _ => parts.push(part),
        }
    }
    let path = parts.join("/");
    (!path.starts_with("../") && path.ends_with(".md")).then_some(Reference::Path(path))
}

fn references(body: &str, base: Option<&str>) -> (Vec<Uuid>, Vec<String>) {
    let mut ids = Vec::new();
    let mut paths = Vec::new();
    let mut offset = 0;
    let mut count = 0;
    let bytes = body.as_bytes();
    while count < 100 {
        let Some(start) = body[offset..].find('[').map(|v| offset + v) else {
            break;
        };
        if start > 0 && bytes[start - 1] == b'!' {
            offset = start + 1;
            continue;
        }
        let Some(end) = body[start + 1..].find([']', '\n']).map(|v| start + 1 + v) else {
            break;
        };
        if bytes[end] != b']' || bytes.get(end + 1) != Some(&b'(') {
            offset = end + 1;
            continue;
        }
        let Some(close) = body[end + 2..].find([')', '\n']).map(|v| end + 2 + v) else {
            break;
        };
        offset = close + 1;
        if bytes[close] != b')' || close == end + 2 {
            continue;
        }
        count += 1;
        match reference(&body[end + 2..close], base) {
            Some(Reference::Id(id)) => ids.push(id),
            Some(Reference::Path(path)) => paths.push(path),
            None => {}
        }
    }
    (ids, paths)
}

pub async fn connections(
    State(db): State<Database>,
    Path(identity): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let tx = db
        .begin(&headers, &Method::GET, Scope::Area("notes"))
        .await?;
    if tx.session.device.phone_like() {
        return Err(crate::access::Error::Scope.into());
    }
    tx.commit().await?;
    let (id, area) = context(&db, &headers, &Method::GET, &identity).await?;
    let slot = crate::notes::work_slot().await?;
    let mut tx = db.begin(&headers, &Method::GET, Scope::Area(area)).await?;
    let row=sqlx::query("SELECT (data_owner).user_id AS owner,(data_owner).project_id AS project,body,note_path FROM documents WHERE id=$1 AND NOT deleted").bind(id).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Eintrag nicht gefunden."))?;
    let owner = crate::file_upload::Owner::row(&row)?;
    let body: String = row.try_get("body")?;
    let base: Option<String> = row.try_get("note_path")?;
    tx.commit().await?;
    let (ids, paths) = tokio::task::spawn_blocking(move || {
        let _slot = slot;
        references(&body, base.as_deref())
    })
    .await
    .map_err(|_| {
        ApiError(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Verknüpfungen konnten nicht gelesen werden.",
        )
    })?;
    let mut tx = db.begin(&headers, &Method::GET, Scope::Area(area)).await?;
    let visible:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM documents WHERE id=$1 AND NOT deleted AND data_owner=$2::text::lumen_data_owner)").bind(id).bind(owner.sql()).fetch_one(tx.connection()).await?;
    if !visible {
        return Err(ApiError(StatusCode::NOT_FOUND, "Eintrag nicht gefunden."));
    }
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'revision',revision) FROM documents WHERE data_owner=$1::text::lumen_data_owner AND kind='note' AND NOT deleted AND (id=ANY($2) OR note_path=ANY($3)) ORDER BY title,id LIMIT 100")
        .bind(owner.sql()).bind(ids).bind(paths).fetch_all(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(Value::Array(rows.into_iter().map(|v| v.0).collect())))
}
