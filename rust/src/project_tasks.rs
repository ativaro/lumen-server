//! User to-dos are project items; Code actions and reminders retain their own grants.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    project_collections,
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

#[derive(serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct Edit {
    revision: Value,
    title: String,
    #[serde(default)]
    notes: String,
    done: bool,
    #[serde(default)]
    due: Value,
    code_entry_id: Option<Uuid>,
    code_revision: Option<Value>,
}

pub(crate) async fn locking(
    tx: &mut RequestTransaction,
    project: Uuid,
    id: Uuid,
) -> Result<(Value, Value), ApiError> {
    let collection = project_collections::writable(tx, project).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("project:{project}"))
        .execute(tx.connection())
        .await?;
    let item:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(p) FROM project_items p WHERE project_id=$1 AND id=$2 AND kind='manual' FOR UPDATE")
        .bind(project).bind(id).fetch_optional(tx.connection()).await?;
    Ok((
        collection,
        item.ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Projektaufgabe nicht gefunden.",
        ))?
        .0,
    ))
}

pub(crate) async fn edit(
    State(db): State<Database>,
    Path((project, id)): Path<(String, String)>,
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
    let id = Uuid::parse_str(&id).map_err(|_| invalid())?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        let mut tx = project_collections::begin(&db, &headers, &method, &uri).await?;
        let row = apply(&mut tx, project, id, value).await?;
        tx.commit().await?;
        Ok(row)
    })
    .await
    .map(Json)
}

pub(crate) async fn apply(
    tx: &mut RequestTransaction,
    project: Uuid,
    id: Uuid,
    mut value: Value,
) -> Result<Value, ApiError> {
    value["done"] = json!(crate::drive_edit::boolean(&value, "done", Some(false))?);
    let mut body: Edit = serde_json::from_value(value).map_err(|_| invalid())?;
    let revision = project_collections::revision(&body.revision)?;
    body.title = project_collections::title(&body.title)?;
    if body.notes.chars().count() > 12000
        || body.notes.contains('\0')
        || body.code_entry_id.is_none() != body.code_revision.is_none()
    {
        return Err(invalid());
    }
    let code_revision = body
        .code_revision
        .as_ref()
        .map(project_collections::revision)
        .transpose()?;
    let due = if body.due.is_null() {
        None
    } else {
        let value = crate::note_capture::local_time(&body.due)?;
        if value.time.total_seconds() != 0 || value.time.microsecond != 0 {
            return Err(invalid());
        }
        Some(value.date.to_string())
    };
    let (collection, item) = locking(tx, project, id).await?;
    if collection["archived"] == true {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Projekt zuerst wiederherstellen.",
        ));
    }
    if item["revision"].as_i64() != Some(revision) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Eintrag wurde inzwischen geändert. Neu laden und Änderungen vergleichen.",
        ));
    }
    if item["archived"] == true {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Aufgabe zuerst wiederherstellen.",
        ));
    }
    if let Some(entry) = body.code_entry_id
        && (item["code_entry_id"] != json!(entry)
            || item["code_revision"].as_i64() != code_revision)
    {
        if !tx.project_code_access().await? {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Diese Gerätefähigkeit ist nicht freigegeben.",
            ));
        }
        let code:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('kind',kind,'revision',revision,'archived',archived) FROM code_library WHERE id=$1").bind(entry).fetch_optional(tx.connection()).await?;
        let code = code
            .ok_or(ApiError(StatusCode::NOT_FOUND, "Eintrag nicht gefunden."))?
            .0;
        if code["archived"] == true
            || !matches!(code["kind"].as_str(), Some("tool" | "automation"))
            || code["revision"].as_i64() != code_revision
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die Code-Aktion wurde geändert. Bitte die Verknüpfung prüfen.",
            ));
        }
    }
    sqlx::query("UPDATE project_items SET title=$2,notes=$3,done=$4,due=$5::text::date,code_entry_id=$6,code_revision=$7,revision=revision+1,updated=now() WHERE id=$1")
            .bind(id).bind(body.title).bind(body.notes).bind(body.done).bind(due).bind(body.code_entry_id).bind(code_revision).execute(tx.connection()).await?;
    project_collections::changed(tx, project, id).await?;
    let row = values(tx, project, Some(id), None)
        .await?
        .pop()
        .ok_or_else(invalid)?;
    Ok(row)
}

#[derive(serde::Deserialize)]
#[serde(deny_unknown_fields)]
struct Create {
    id: Uuid,
    title: String,
    #[serde(default)]
    notes: Option<String>,
    /// "Daraus anlegen" in Chat & Meet: the message whose words the task takes.
    #[serde(default)]
    from_message: Option<Uuid>,
}

pub(crate) async fn create(
    State(db): State<Database>,
    Path(project): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let method = request.method().clone();
    let (headers, value, slot) = crate::notes::input(
        &db,
        request,
        16 * 1024,
        Some(Scope::Area("projects")),
        "projects",
    )
    .await?;
    let project = Uuid::parse_str(&project).map_err(|_| invalid())?;
    let body: Create = serde_json::from_value(value).map_err(|_| invalid())?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        let mut tx = project_collections::begin(&db, &headers, &method, &uri).await?;
        crate::project_items::insert_with_notes(
            &mut tx,
            project,
            &crate::project_items::Create {
                id: body.id,
                parent_id: project,
                kind: "manual".into(),
                title: body.title,
            },
            body.notes.as_deref(),
        )
        .await?;
        if let Some(message) = body.from_message {
            crate::chat_links::record(&mut tx, message, "project_task", body.id).await?;
        }
        let row = values(&mut tx, project, Some(body.id), None)
            .await?
            .pop()
            .ok_or_else(invalid)?;
        tx.commit().await?;
        Ok(row)
    })
    .await
    .map(Json)
}

pub(crate) async fn values(
    tx: &mut RequestTransaction,
    project: Uuid,
    identity: Option<Uuid>,
    archived: Option<bool>,
) -> Result<Vec<Value>, ApiError> {
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'project_id',project_id,'title',title,'notes',notes,'done',done,'due',due,'archived',archived,'revision',revision,'created',created,'updated',updated,'code_entry_id',code_entry_id,'code_revision',code_revision) FROM project_items WHERE project_id=$1 AND kind='manual' AND ($2::uuid IS NULL OR id=$2) AND ($3::boolean IS NULL OR archived=$3) ORDER BY created,id LIMIT 1000")
        .bind(project).bind(identity).bind(archived).fetch_all(tx.connection()).await?;
    if rows.is_empty() {
        return Ok(vec![]);
    }
    let ids: Vec<Uuid> = rows
        .iter()
        .map(|r| {
            r.0["id"]
                .as_str()
                .ok_or_else(invalid)?
                .parse()
                .map_err(|_| invalid())
        })
        .collect::<Result<_, _>>()?;
    let entry_ids: Vec<Uuid> = rows
        .iter()
        .filter_map(|r| r.0["code_entry_id"].as_str())
        .map(|s| s.parse().map_err(|_| invalid()))
        .collect::<Result<_, _>>()?;
    let entries: HashMap<Uuid, SqlJson<Value>> = if !entry_ids.is_empty()
        && tx.project_code_access().await?
    {
        sqlx::query_as("SELECT id,jsonb_build_object('id',id,'title',title,'kind',kind,'revision',revision,'archived',archived) FROM code_library WHERE id=ANY($1)").bind(&entry_ids).fetch_all(tx.connection()).await?.into_iter().collect()
    } else {
        HashMap::new()
    };
    let histories:HashMap<Uuid,SqlJson<Value>>=sqlx::query_as("SELECT item_id,jsonb_build_object('kind',kind,'id',run_id,'entry_id',entry_id) FROM project_task_actions WHERE item_id=ANY($1) AND user_id=lumen_uid()")
        .bind(&ids).fetch_all(tx.connection()).await?.into_iter().collect();
    let reminders:HashMap<Uuid,SqlJson<Value>>=sqlx::query_as("SELECT r.item_id,jsonb_build_object('revision',n.state_revision,'value',CASE WHEN NOT n.resolved AND NOT n.archived THEN jsonb_build_object('due',coalesce(n.snoozed_until,r.due),'phone',r.phone,'revision',n.state_revision) END) FROM project_task_reminders r JOIN notifications n ON n.id=r.notification_id WHERE r.item_id=ANY($1) AND r.user_id=lumen_uid()")
        .bind(&ids).fetch_all(tx.connection()).await?.into_iter().collect();
    let grants = tx.project_resource_grants().await?;
    let origins: HashMap<Uuid, SqlJson<Value>> = if grants
        .as_ref()
        .is_none_or(|v| v.iter().any(|s| s == "tasks"))
    {
        let texts = ids.iter().map(Uuid::to_string).collect::<Vec<_>>();
        sqlx::query_as("SELECT DISTINCT ON(e.payload->>'item_id') (e.payload->>'item_id')::uuid,jsonb_build_object('id',t.id,'available',t.id IS NOT NULL) || jsonb_strip_nulls(jsonb_build_object('finding',e.payload->'finding','proposal_kind',e.payload->'proposal_kind')) FROM events e LEFT JOIN tasks t ON t.id=(e.payload->>'source_task')::uuid AND t.context_revision=(e.payload->>'source_revision')::int AND t.state='completed' AND NOT t.dismissed WHERE e.project_id=$1 AND e.kind='project.suggestion-task' AND e.payload->>'item_id'=ANY($2) ORDER BY e.payload->>'item_id',e.id DESC")
            .bind(project).bind(texts).fetch_all(tx.connection()).await?.into_iter().collect()
    } else {
        HashMap::new()
    };
    Ok(rows
        .into_iter()
        .zip(ids)
        .map(|(row, id)| {
            let mut row = crate::drive::public_row(row);
            row["action"] = Value::Null;
            row["last_action"] = Value::Null;
            row["reminder"] = Value::Null;
            row["reminder_revision"] = json!(0);
            row["origin"] = origins.get(&id).map(|v| v.0.clone()).unwrap_or(Value::Null);
            if let Some(entry) = row["code_entry_id"]
                .as_str()
                .and_then(|s| s.parse::<Uuid>().ok())
            {
                row["action"] = if let Some(value) = entries.get(&entry) {
                    let mut value = value.0.clone();
                    value["available"] = json!(
                        value["archived"] == false && value["revision"] == row["code_revision"]
                    );
                    value
                } else {
                    json!({"available":false})
                };
            }
            if let Some(last) = histories.get(&id)
                && last.0["entry_id"] == row["code_entry_id"]
            {
                row["last_action"] = last.0.clone();
            }
            if let Some(reminder) = reminders.get(&id) {
                row["reminder_revision"] = reminder.0["revision"].clone();
                row["reminder"] = crate::drive::public_row(SqlJson(reminder.0["value"].clone()));
            }
            row
        })
        .collect())
}

pub(crate) async fn list(
    State(db): State<Database>,
    Path(project): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = project_collections::begin(&db, &headers, &Method::GET, &uri).await?;
    let id = Uuid::parse_str(&project).map_err(|_| invalid())?;
    project_collections::current(&mut tx, id).await?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let archived = crate::drive_edit::boolean(&json!(params), "trashed", Some(false))?;
    let rows = values(&mut tx, id, None, Some(archived)).await?;
    tx.commit().await?;
    Ok(Json(json!({"items":rows})))
}

pub(crate) async fn read(
    State(db): State<Database>,
    Path((project, identity)): Path<(String, String)>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = project_collections::begin(&db, &headers, &Method::GET, &uri).await?;
    let project = Uuid::parse_str(&project).map_err(|_| invalid())?;
    let id = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    project_collections::current(&mut tx, project).await?;
    let row = values(&mut tx, project, Some(id), None)
        .await?
        .pop()
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Projektaufgabe nicht gefunden.",
        ))?;
    tx.commit().await?;
    Ok(Json(row))
}

pub(crate) async fn actions(
    State(db): State<Database>,
    Path(project): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let project = project.parse::<Uuid>().map_err(|_| invalid())?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let offset = project_collections::offset(params.get("offset"))?;
    let mut tx = project_collections::begin(&db, &headers, &Method::GET, &uri).await?;
    project_collections::current(&mut tx, project).await?;
    let result = action_values(&mut tx, offset).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn action_values(
    tx: &mut RequestTransaction,
    offset: i64,
) -> Result<Value, ApiError> {
    if !(0..=5000).contains(&offset) {
        return Err(invalid());
    }
    if !tx.project_code_access().await? {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Gerätefähigkeit ist nicht freigegeben.",
        ));
    }
    let mut items:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'kind',kind,'description',description,'revision',revision) FROM code_library WHERE kind IN ('tool','automation') AND NOT archived ORDER BY lower(title),id LIMIT 101 OFFSET $1").bind(offset).fetch_all(tx.connection()).await?;
    let next = (items.len() > 100).then_some(offset + 100);
    items.truncate(100);
    Ok(json!({"items":items.into_iter().map(|v|v.0).collect::<Vec<_>>(),"next":next}))
}
