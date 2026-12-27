//! A person confirms Lumen notes or project tasks after reviewing actual Code project content.
use crate::held::Watched as _;
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
    code_preview,
};
use axum::{
    Json,
    body::Bytes,
    extract::{Path, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

const MOBILE: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Dieser Bereich ist für dieses mobile Gerät nicht freigegeben.",
);
const APP: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Dieser Zugriff ist für die Lumen-App-Sitzung nicht freigegeben.",
);
const GRANT: &str = "Bitte die Gerätefreigabe für diese Lumen-App erteilen.";
const ORIGINAL: &str = "Die ursprüngliche Code-Gerätefreigabe ist nicht mehr gültig.";
const FOLDER: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Der Projektordner wurde noch nicht angelegt.",
);
const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Projektdatei wurde geändert. Bitte den aktuellen Inhalt erneut prüfen.",
);
const PROJECT: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Bitte ein Projekt für die Aufgabe auswählen.",
);
const LENGTH: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Titel oder Inhalt überschreiten die unterstützte Länge der Ziel-App. Der vollständige Inhalt bleibt im Code-Projekt.",
);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    operation_id: Uuid,
    kind: String,
    title: String,
    body: String,
    #[serde(default)]
    project_id: Option<Uuid>,
    path: Option<String>,
    sha256: Option<String>,
}

fn input(raw: &[u8], file: bool) -> Result<Input, ApiError> {
    let value: Value = serde_json::from_slice(raw).map_err(|_| invalid())?;
    let fields = value.as_object().ok_or_else(invalid)?;
    // The reviewed-file fields are required for project files and forbidden for app results.
    if ["path", "sha256"]
        .iter()
        .any(|k| fields.contains_key(*k) != file)
    {
        return Err(invalid());
    }
    let body: Input = serde_json::from_value(value).map_err(|_| invalid())?;
    let sha = body.sha256.as_deref().unwrap_or("");
    if !matches!(body.kind.as_str(), "note" | "task")
        || body.title.is_empty()
        || file
            && (body.path.is_none()
                || sha.len() != 64
                || !sha.bytes().all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f')))
    {
        return Err(invalid());
    }
    Ok(body)
}

/// Browser and paired-desktop callers, plus the Code desktop app; mobile apps have no route here.
async fn begin(
    db: &Database,
    uri: &Uri,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    if uri.path().starts_with("/bridge/") {
        return code_preview::device(db, headers).await;
    }
    let tx = db.begin(headers, method, Scope::Profile).await?;
    match &tx.session.device {
        Device::Mobile(_) => Err(MOBILE),
        Device::Desktop { app, .. } if app != "code" => Err(APP),
        _ => Ok(tx),
    }
}

/// The Code desktop app acts as its device with the locked Code/task grant revision.
async fn workflow(
    tx: &mut RequestTransaction,
    expected: Option<i32>,
) -> Result<Option<i32>, ApiError> {
    let Device::Desktop { id, .. } = tx.session.device else {
        return Ok(None);
    };
    sqlx::query_scalar("SELECT lumen_lock_code_workflow_device($1,$2)")
        .bind(id)
        .bind(expected)
        .fetch_one(tx.connection())
        .await
        .map(Some)
        .map_err(|e| crate::task_read::policy(e, ORIGINAL))
}

async fn area(tx: &mut RequestTransaction, name: &str) -> Result<(), ApiError> {
    if let Some(device) = crate::task_read::device(tx) {
        sqlx::query("SELECT lumen_lock_code_area($1,$2)")
            .bind(device)
            .bind(name)
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, GRANT))?;
    }
    Ok(())
}

pub(crate) async fn targets(
    State(db): State<Database>,
    Path(id): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &uri, &headers, &Method::GET).await?;
    let id = crate::code_library::identity(&id)?;
    code_preview::authorize(&mut tx, id, &["code", "app"], true, db.origin()).await?;
    area(&mut tx, "projects").await?;
    let items: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title) FROM project_collections WHERE NOT archived AND lumen_collection_role(id) IN ('manager','editor') ORDER BY lower(title),id")
        .fetch_all(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(
        json!({"items": items.into_iter().map(|v| v.0).collect::<Vec<_>>()}),
    ))
}

pub(crate) async fn result(
    State(db): State<Database>,
    Path(id): Path<String>,
    uri: Uri,
    headers: HeaderMap,
    raw: Bytes,
) -> Result<Json<Value>, ApiError> {
    save(db, id, uri, headers, raw, true).await
}

pub(crate) async fn app_result(
    State(db): State<Database>,
    Path(id): Path<String>,
    uri: Uri,
    headers: HeaderMap,
    raw: Bytes,
) -> Result<Json<Value>, ApiError> {
    save(db, id, uri, headers, raw, false).await
}

async fn save(
    db: Database,
    id: String,
    uri: Uri,
    headers: HeaderMap,
    raw: Bytes,
    file: bool,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &uri, &headers, &Method::POST).await?;
    let id = crate::code_library::identity(&id)?;
    let body = input(&raw, file)?;
    let kinds: &[&str] = if file { &["code"] } else { &["code", "app"] };
    code_preview::authorize(&mut tx, id, kinds, true, db.origin()).await?;
    let revision = workflow(&mut tx, None).await?;
    area(
        &mut tx,
        if body.kind == "note" {
            "notes"
        } else {
            "projects"
        },
    )
    .await?;
    if file {
        reviewed(&mut tx, id, &body).await?;
    }
    let value = store(&mut tx, id, body).await?;
    if revision.is_some() {
        workflow(&mut tx, revision).await?;
    }
    tx.commit().await?;
    Ok(Json(value))
}

/// The runner still serves exactly the reviewed file content at the project's current head.
async fn reviewed(tx: &mut RequestTransaction, id: Uuid, body: &Input) -> Result<(), ApiError> {
    let head: String =
        sqlx::query_scalar("SELECT head FROM code_native_projects WHERE entry_id=$1")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(FOLDER)?;
    let token = code_preview::runtime_token();
    if token.len() < 32 {
        return Err(code_preview::UNCONFIGURED);
    }
    let mut url = reqwest::Url::parse(&code_preview::runtime_url(&code_preview::endpoint(
        tx.session.id,
        id,
        "file",
    )))
    .map_err(|_| code_preview::RUNTIME_DOWN)?;
    url.query_pairs_mut()
        .append_pair("path", body.path.as_deref().unwrap_or(""));
    let response = code_preview::client(None)?
        .get(url)
        .bearer_auth(token)
        .header("x-lumen-code-head", head)
        .watched()
        .send()
        .await
        .map_err(|_| code_preview::RUNTIME_DOWN)?;
    // Only the status and ETag are compared; the body is never read.
    if response.status() != StatusCode::OK
        || response.headers().get("etag").and_then(|v| v.to_str().ok()) != body.sha256.as_deref()
    {
        return Err(CHANGED);
    }
    Ok(())
}

async fn store(tx: &mut RequestTransaction, id: Uuid, body: Input) -> Result<Value, ApiError> {
    // Same operation id as Python's uuid5(entry, str(operation_id)): retries replay one write.
    let operation = Uuid::new_v5(&id, body.operation_id.to_string().as_bytes());
    if body.kind == "note" {
        let write = crate::document_write::Write::parse(
            json!({"operation_id": operation, "kind": "note", "title": body.title, "body": body.body, "ai_allowed": false}),
            true,
        )
        .map_err(|_| LENGTH)?;
        let (row, _) = crate::document_write::create_in(tx, write).await?;
        let mut item = crate::file_read::public(row);
        item["tags"] = json!(crate::note_tags::tags(item["body"].as_str().unwrap_or("")));
        return Ok(json!({"kind": "note", "item": item}));
    }
    let project = body.project_id.ok_or(PROJECT)?;
    let title = crate::project_collections::title(&body.title).map_err(|_| LENGTH)?;
    if body.body.chars().count() > 12000 || body.body.contains('\0') {
        return Err(LENGTH);
    }
    // A Code file's or an app's text, copied into the project: her confirming does not make it hers (354).
    crate::outflow::stamp_foreign(tx.connection(), true).await?;
    let create = crate::project_items::Create {
        id: operation,
        parent_id: project,
        kind: "manual".into(),
        title,
    };
    let item =
        crate::project_items::insert_with_notes(tx, project, &create, Some(&body.body)).await?;
    Ok(json!({"kind": "task", "item": item}))
}

#[cfg(test)]
mod tests {
    #[test]
    fn operation_matches_python_uuid5() {
        // python3 -c "import uuid;print(uuid.uuid5(uuid.UUID(int=1),str(uuid.UUID(int=2))))"
        let entry = uuid::Uuid::from_u128(1);
        let operation = uuid::Uuid::from_u128(2).to_string();
        assert_eq!(
            uuid::Uuid::new_v5(&entry, operation.as_bytes()).to_string(),
            "fc2a5a19-267c-526c-8abb-b488c2fda4a7"
        );
    }
}
