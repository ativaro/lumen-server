//! Explicit mail copies use the existing Notes, project and read-only conversation writers.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    mail_folders::Principal,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

async fn grant(tx: &mut RequestTransaction, area: &str) -> Result<(), ApiError> {
    crate::inbox_metadata::lock(tx).await?;
    if tx
        .project_resource_grants()
        .await?
        .is_some_and(|v| !v.iter().any(|s| s == area))
    {
        return Err(crate::access::Error::Scope.into());
    }
    Ok(())
}
pub(crate) async fn destinations(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("inbox"))
        .await?;
    crate::inbox_metadata::lock(&mut tx).await?;
    let areas = tx.project_resource_grants().await?;
    let allowed = |area| areas.as_ref().is_none_or(|v| v.iter().any(|a| a == area));
    let value =
        json!({"notes":allowed("notes"),"projects":allowed("projects"),"tasks":allowed("tasks")});
    tx.commit().await?;
    Ok(Json(value))
}
pub(crate) async fn projects(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("inbox"))
        .await?;
    grant(&mut tx, "projects").await?;
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'revision',revision,'role',lumen_collection_role(id)) FROM project_collections WHERE NOT archived AND lumen_collection_role(id) IN ('manager','editor') ORDER BY lower(title),id").fetch_all(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(json!(
        rows.into_iter()
            .map(crate::drive::public_row)
            .collect::<Vec<_>>()
    )))
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Handoff {
    #[serde(skip_serializing)]
    operation_id: Uuid,
    target: String,
    project_id: Option<Uuid>,
    project_revision: Option<i64>,
    analysis_id: Option<Uuid>,
}

async fn previous(
    tx: &mut RequestTransaction,
    source: Uuid,
    body: &Handoff,
    fingerprint: &str,
) -> Result<Option<Value>, ApiError> {
    let row: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(r) FROM inbox_handoff_receipts r WHERE operation_id=$1",
    )
    .bind(body.operation_id)
    .fetch_optional(tx.connection())
    .await?;
    if let Some(row) = row {
        if row.0["message_id"] != source.to_string() || row.0["fingerprint"] != fingerprint {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Übergabekennung wurde bereits anders verwendet.",
            ));
        }
        Ok(Some(row.0["result"].clone()))
    } else {
        Ok(None)
    }
}
async fn analysis(tx: &mut RequestTransaction, id: Uuid, source: Uuid) -> Result<String, ApiError> {
    let task:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(t) FROM inbox_mail_analyses a JOIN tasks t ON t.id=a.task_id WHERE a.id=$1 AND a.message_id=$2").bind(id).bind(source).fetch_optional(tx.connection()).await?;
    let task = task
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Analyse zu dieser Mail nicht gefunden.",
        ))?
        .0;
    if !crate::task_control::inbox_analysis(tx, &task, false).await? {
        return Err(invalid());
    }
    if task["state"] != "completed" {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Analyse ist noch nicht abgeschlossen.",
        ));
    }
    Ok(task["result"].as_str().unwrap_or("").to_owned())
}
pub(crate) async fn handoff(
    State(db): State<Database>,
    Path(source): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, slot) =
        crate::notes::input(&db, request, 8192, Some(Scope::Area("inbox")), "inbox").await?;
    let body: Handoff = serde_json::from_value(value).map_err(|_| invalid())?;
    if !matches!(
        body.target.as_str(),
        "note" | "project" | "project_task" | "conversation"
    ) || matches!(body.target.as_str(), "project" | "project_task") && body.project_id.is_none()
        || body.target == "project" && body.project_revision.is_none()
        || body.project_revision.is_some_and(|v| v < 1)
        || body.target == "project" && body.analysis_id.is_some()
    {
        return Err(invalid());
    }
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        copy(&db, &headers, source, body).await
    })
    .await
    .map(Json)
}
async fn copy(
    db: &Database,
    headers: &HeaderMap,
    source: Uuid,
    body: Handoff,
) -> Result<Value, ApiError> {
    let fingerprint = Sha256::digest(serde_json::to_vec(&body).map_err(|_| invalid())?)
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect::<String>();
    let area = match body.target.as_str() {
        "note" => "notes",
        "conversation" => "tasks",
        _ => "projects",
    };
    let principal = body.project_id.map_or(Principal::Inbox(headers), |id| {
        Principal::InboxProject(headers, id)
    });
    let mut tx = principal.begin(db).await?;
    grant(&mut tx, area).await?;
    let original = crate::inbox_messages::reference(&mut tx, source, false).await?;
    if let Some(value) = previous(&mut tx, source, &body, &fingerprint).await? {
        tx.commit().await?;
        return Ok(value);
    }
    tx.commit().await?;
    let Json(mail) =
        crate::inbox_messages::read(State(db.clone()), Path(source), headers.clone()).await?;
    let mut tx = principal.begin(db).await?;
    grant(&mut tx, area).await?;
    let current = crate::inbox_messages::reference(&mut tx, source, false).await?;
    if ["account_id", "folder", "validity", "uid"]
        .iter()
        .any(|k| original[*k] != current[*k])
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Mail wurde inzwischen verschoben. Bitte neu laden.",
        ));
    }
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!(
            "inbox-handoff:{}:{}",
            tx.session.id, body.operation_id
        ))
        .execute(tx.connection())
        .await?;
    if let Some(value) = previous(&mut tx, source, &body, &fingerprint).await? {
        tx.commit().await?;
        return Ok(value);
    }
    let text = if let Some(id) = body.analysis_id {
        analysis(&mut tx, id, source).await?
    } else {
        mail["body"].as_str().unwrap_or("").to_owned()
    };
    let origin = db.origin().trim_end_matches('/');
    let source_url = format!("{origin}/?app=inbox&mail={source}");
    let footer = format!(
        "\n\n---\n\nQuelle: [Originalmail in Lumen Inbox öffnen]({source_url})\n{}",
        if mail["truncated"] == true {
            "\nDer übernommene Mailtext ist ein Auszug.\n"
        } else {
            ""
        }
    );
    let title = mail["subject"]
        .as_str()
        .filter(|s| !s.is_empty())
        .unwrap_or("Mail aus Lumen Inbox")
        .chars()
        .take(200)
        .collect::<String>();
    let id = Uuid::new_v5(&source, body.operation_id.to_string().as_bytes());
    let result = match body.target.as_str() {
        "note" => {
            // The note is the mail, copied: the person pressed the button, the words are not hers.
            crate::outflow::stamp_foreign(tx.connection()).await?;
            let write = crate::document_write::Write::parse(
                json!({"operation_id":body.operation_id,"kind":"note","title":title,"body":format!("{text}{footer}"),"ai_allowed":false}),
                true,
            )?;
            let (note, _) = crate::document_write::create_in(&mut tx, write).await?;
            json!({"id":note["id"],"mode":"copy","url":format!("{origin}/?app=note&note={}",note["id"].as_str().ok_or_else(invalid)?)})
        }
        "project" => {
            let project = body.project_id.ok_or_else(invalid)?;
            crate::project_links::save_web_link(
                &mut tx,
                project,
                id,
                body.project_revision.ok_or_else(invalid)?,
                &title,
                &source_url,
            )
            .await?;
            json!({"id":project,"mode":"link","url":format!("{origin}/?app=projects&project={project}")})
        }
        "project_task" => {
            let project = body.project_id.ok_or_else(invalid)?;
            crate::project_items::insert_with_notes(
                &mut tx,
                project,
                &crate::project_items::Create {
                    id,
                    parent_id: project,
                    kind: "manual".into(),
                    title: title.chars().take(160).collect(),
                },
                Some(&format!(
                    "{}{footer}",
                    text.chars().take(11000).collect::<String>()
                )),
            )
            .await?;
            json!({"id":id,"mode":"copy","url":format!("{origin}/?app=projects&project={project}&project_task={id}")})
        }
        "conversation" => {
            let prompt = format!(
                "{}\n<mail>\n{}\n</mail>\n{footer}",
                crate::outflow::HANDED_MAIL,
                text.chars().take(14000).collect::<String>()
            );
            let task = crate::task_create::inbox_discussion(
                &mut tx,
                source,
                body.operation_id,
                prompt,
                &title,
                db.origin(),
            )
            .await?;
            json!({"id":task,"mode":"copy","url":format!("{origin}/?app=conversations&task={task}")})
        }
        _ => return Err(invalid()),
    };
    sqlx::query("INSERT INTO inbox_handoff_receipts(owner_id,operation_id,message_id,fingerprint,result) VALUES(lumen_uid(),$1,$2,$3,$4)").bind(body.operation_id).bind(source).bind(fingerprint).bind(SqlJson(&result)).execute(tx.connection()).await?;
    tx.commit().await?;
    Ok(result)
}
