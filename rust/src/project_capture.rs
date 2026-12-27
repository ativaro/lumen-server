use crate::{
    access::{Database, Scope},
    api::{ApiError, invalid},
    project_collections,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::StatusCode,
};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use std::collections::HashSet;
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Source {
    id: Uuid,
    kind: String,
    revision: Value,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Capture {
    operation_id: Uuid,
    revision: Value,
    title: String,
    #[serde(default)]
    text: String,
    source_url: String,
    #[serde(default)]
    files: Vec<Source>,
}

pub(crate) async fn capture(
    State(db): State<Database>,
    Path(project): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let method = request.method().clone();
    let (headers, value, slot) = crate::notes::input(
        &db,
        request,
        256 * 1024,
        Some(Scope::Area("projects")),
        "projects",
    )
    .await?;
    let project = Uuid::parse_str(&project).map_err(|_| invalid())?;
    let body: Capture = serde_json::from_value(value).map_err(|_| invalid())?;
    let revision = project_collections::revision(&body.revision)?;
    if body.title.is_empty()
        || body.title.chars().count() > 200
        || body.text.chars().count() > 12000
        || body.title.contains('\0')
        || body.text.contains('\0')
        || body.files.len() > 20
    {
        return Err(invalid());
    }
    let suffix = body
        .source_url
        .strip_prefix("lumen://object/")
        .ok_or_else(invalid)?;
    if suffix.len() != 32
        || !suffix
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
    {
        return Err(invalid());
    }
    let mut ids = HashSet::new();
    let mut files = vec![];
    for source in body.files {
        let revision = project_collections::revision(&source.revision)?;
        if source.kind != "file" || !ids.insert(source.id) || revision > i64::from(i32::MAX) {
            return Err(invalid());
        }
        files.push((source.id, revision));
    }
    let normalized = json!({"operation_id":body.operation_id,"revision":revision,"title":body.title,"text":body.text,"source_url":body.source_url,"files":files.iter().map(|(id,revision)|json!({"id":id,"kind":"file","revision":revision})).collect::<Vec<_>>()});
    let fingerprint = Sha256::digest(crate::file_upload::python_json(&normalized).as_bytes())
        .iter()
        .map(|v| format!("{v:02x}"))
        .collect::<String>();
    crate::telemetry::owned_request(async move {
        let _slot=slot;let mut tx=project_collections::begin(&db,&headers,&method,&uri).await?;
        let current=project_collections::writable(&mut tx,project).await?;
        let previous:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT payload FROM events WHERE project_id=$1 AND kind='project.capture' AND payload->>'operation_id'=$2 ORDER BY id LIMIT 1").bind(project).bind(body.operation_id.to_string()).fetch_optional(tx.connection()).await?;
        if let Some(previous)=previous {
            if previous.0["sha256"]!=fingerprint { return Err(ApiError(StatusCode::CONFLICT,"Diese Übernahme wurde bereits mit anderem Inhalt bestätigt.")); }
            tx.commit().await?;return Ok(json!({"project":current,"operation_id":body.operation_id}));
        }
        if current["revision"].as_i64()!=Some(revision) || current["archived"]==true { return Err(ApiError(StatusCode::CONFLICT,"Das Projekt wurde geändert. Die Übernahme erneut prüfen.")); }
        let original=current["notes"].as_str().ok_or_else(invalid)?;
        let mut notes=original.to_owned();
        if !notes.is_empty() { notes.push_str("\n\n"); }
        notes.push_str(&format!("{}\n\n{}\n\nQuelle: {}",body.title,body.text,body.source_url));
        if notes.chars().count()>12000 { return Err(ApiError(StatusCode::PAYLOAD_TOO_LARGE,"Der Projektinhalt überschreitet 12.000 Zeichen. Einen kleineren Text auswählen.")); }
        for (id,revision) in files {
            crate::project_sources::require(&mut tx,"file",id).await?;
            let visible:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM files WHERE id=$1 AND purpose='user' AND current AND NOT trashed AND version=$2)").bind(id).bind(revision as i32).fetch_one(tx.connection()).await?;
            if !visible { return Err(ApiError(StatusCode::CONFLICT,"Eine bestätigte Drive-Datei wurde geändert oder entzogen.")); }
            if !crate::project_links::anchored(&mut tx,project,id).await? {
                sqlx::query("INSERT INTO project_collection_links(project_id,kind,resource_id) VALUES($1,'file',$2) ON CONFLICT DO NOTHING").bind(project).bind(id).execute(tx.connection()).await?;
            }
            sqlx::query("SELECT lumen_lock_project_source($1,'file',$2,$3)").bind(project).bind(id).bind(revision as i32).execute(tx.connection()).await.map_err(|e|crate::task_read::policy(e,"Die bestätigte Drive-Datei ist nicht mehr freigegeben."))?;
        }
        // Material a program copied, not words she typed: her confirming does not make it hers (354).
        crate::outflow::stamp_foreign(tx.connection(), true).await?;
        let result=crate::project_edit::apply(&mut tx,project,revision,current["title"].as_str().ok_or_else(invalid)?,&notes,false).await?;
        sqlx::query("INSERT INTO events(project_id,kind,payload) VALUES($1,'project.capture',$2)").bind(project).bind(SqlJson(json!({"operation_id":body.operation_id,"sha256":fingerprint}))).execute(tx.connection()).await?;
        tx.commit().await?;Ok(json!({"project":result,"operation_id":body.operation_id}))
    }).await.map(Json)
}
