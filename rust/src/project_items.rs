use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    project_collections,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::Value;
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

pub(crate) async fn planned(
    State(db): State<Database>,
    Path(identity): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    crate::api::reject_retired_scope(&uri)?;
    let mut tx = project_collections::begin(&db, &headers, &Method::GET, &uri).await?;
    let id = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(p) FROM project_items p WHERE id=$1 AND kind!='project'",
    )
    .bind(id)
    .fetch_optional(tx.connection())
    .await?;
    let row = row.ok_or(ApiError(StatusCode::NOT_FOUND, "Aufgabe nicht verfügbar."))?;
    let project = Uuid::parse_str(row.0["project_id"].as_str().ok_or_else(invalid)?)
        .map_err(|_| invalid())?;
    let project = project_collections::current(&mut tx, project).await?;
    let item = public(&mut tx, row).await?;
    tx.commit().await?;
    Ok(Json(serde_json::json!({"item":item,"project":project})))
}

#[derive(Deserialize)]
struct Archive {
    revision: Value,
    archived: bool,
}

pub(crate) async fn paired_item(
    tx: &mut RequestTransaction,
    project: Uuid,
    id: Uuid,
) -> Result<Option<Value>, ApiError> {
    let collection = project_collections::writable(tx, project).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("project:{project}"))
        .execute(tx.connection())
        .await?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(p)||jsonb_build_object('state',CASE WHEN done THEN 'completed' ELSE coalesce((SELECT state FROM lumen_project_run_states($1) r WHERE r.item_id=p.id),'open') END) FROM project_items p WHERE project_id=$1 AND id=$2")
        .bind(project).bind(id).fetch_optional(tx.connection()).await?;
    if let Some(mut row) = row {
        if matches!(
            row.0["kind"].as_str(),
            Some("automation" | "analysis" | "research")
        ) {
            let automation: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('project_item_id',project_item_id,'enabled',enabled,'next_run',next_run,'revision',revision,'user_id',user_id,'project_error',project_error) FROM routines WHERE project_item_id=$1")
                .bind(id).fetch_optional(tx.connection()).await?;
            row.0["automation"] = automation
                .map(crate::drive::public_row)
                .unwrap_or(Value::Null);
        }
        return public(tx, row).await.map(Some);
    }
    Ok((id==project).then(||serde_json::json!({"id":id,"project_id":id,"parent_id":null,"kind":"project","title":collection["title"],"notes":collection["notes"],"goal":"","attachments":[],"depends":[],"done":false,"archived":collection["archived"],"revision":0})))
}

pub(crate) async fn archive(
    State(db): State<Database>,
    Path((project, id)): Path<(String, String)>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let method = request.method().clone();
    let manual = uri.path().starts_with("/api/project-collections/");
    let paired = uri.path().starts_with("/bridge/");
    let (headers, mut value, slot) = crate::notes::input(
        &db,
        request,
        16 * 1024,
        (!paired).then_some(Scope::Area("projects")),
        "projects",
    )
    .await?;
    value["archived"] = serde_json::json!(crate::drive_edit::boolean(&value, "archived", None)?);
    let body: Archive = serde_json::from_value(value).map_err(|_| invalid())?;
    let revision = project_collections::item_revision(&body.revision)?;
    let project = Uuid::parse_str(&project).map_err(|_| invalid())?;
    let id = Uuid::parse_str(&id).map_err(|_| invalid())?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        let mut tx = project_collections::begin(&db, &headers, &method, &uri).await?;
        if paired
            && let Some(row) = paired_item(&mut tx, project, id).await?
            && row["archived"] == body.archived
        {
            tx.commit().await?;
            return Ok(row);
        }
        let result = archive_item(&mut tx, project, id, revision, body.archived, manual).await?;
        tx.commit().await?;
        Ok(result)
    })
    .await
    .map(Json)
}

pub(crate) async fn archive_item(
    tx: &mut RequestTransaction,
    project: Uuid,
    id: Uuid,
    revision: i64,
    archived: bool,
    manual: bool,
) -> Result<Value, ApiError> {
    project_collections::writable(tx, project).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("project:{project}"))
        .execute(tx.connection())
        .await?;
    if id == project {
        root(tx, project).await?;
    }
    let row: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(p) FROM project_items p WHERE project_id=$1 AND id=$2 FOR UPDATE",
    )
    .bind(project)
    .bind(id)
    .fetch_optional(tx.connection())
    .await?;
    let row = row
        .filter(|r| !manual || r.0["kind"] == "manual")
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Projekteintrag nicht gefunden.",
        ))?
        .0;
    if row["revision"].as_i64() != Some(revision) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Eintrag wurde inzwischen geändert. Neu laden und Änderungen vergleichen.",
        ));
    }
    if !archived && let Some(parent) = row["parent_id"].as_str() {
        let parent = Uuid::parse_str(parent).map_err(|_| invalid())?;
        let archived: bool =
            sqlx::query_scalar("SELECT archived FROM project_items WHERE project_id=$1 AND id=$2")
                .bind(project)
                .bind(parent)
                .fetch_one(tx.connection())
                .await?;
        if archived {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Zuerst das Vorhaben wiederherstellen.",
            ));
        }
    }
    let running:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM lumen_project_run_states($1) r JOIN project_items i ON i.id=r.item_id WHERE i.project_id=$1 AND ($2=$1 OR i.id=$2 OR i.parent_id=$2) AND r.state NOT IN ('completed','failed','cancelled','interrupted'))").bind(project).bind(id).fetch_one(tx.connection()).await?;
    if running {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Aufgabe läuft noch. Zuerst den Auftrag beenden.",
        ));
    }
    let row:SqlJson<Value>=sqlx::query_scalar("UPDATE project_items SET archived=$2,revision=revision+1,updated=now() WHERE id=$1 RETURNING to_jsonb(project_items)").bind(id).bind(archived).fetch_one(tx.connection()).await?;
    if id == project {
        sqlx::query("UPDATE project_collections SET archived=$2,revision=revision+1,updated=now() WHERE id=$1").bind(project).bind(archived).execute(tx.connection()).await?;
    }
    sqlx::query("UPDATE routines SET enabled=false,revision=revision+1 WHERE enabled AND project_id=$1 AND project_item_id IN(SELECT id FROM project_items WHERE project_id=$1 AND (id=$2 OR parent_id=$2 OR $2=$1))").bind(project).bind(id).execute(tx.connection()).await?;
    project_collections::changed(tx, project, id).await?;
    let result = if manual {
        crate::project_tasks::values(tx, project, Some(id), None)
            .await?
            .pop()
            .ok_or_else(invalid)?
    } else {
        public(tx, row).await?
    };
    Ok(result)
}

#[derive(Deserialize)]
pub(crate) struct Create {
    pub id: Uuid,
    pub parent_id: Uuid,
    pub kind: String,
    pub title: String,
}

pub(crate) async fn root(tx: &mut RequestTransaction, project: Uuid) -> Result<(), ApiError> {
    sqlx::query("INSERT INTO project_items(id,project_id,kind,title,notes,archived,revision) SELECT id,id,'project',title,notes,archived,0 FROM project_collections WHERE id=$1 ON CONFLICT DO NOTHING").bind(project).execute(tx.connection()).await?;
    Ok(())
}

pub(crate) async fn insert(
    tx: &mut RequestTransaction,
    project: Uuid,
    body: &Create,
) -> Result<Value, ApiError> {
    insert_with_notes(tx, project, body, None).await
}

pub(crate) async fn insert_with_notes(
    tx: &mut RequestTransaction,
    project: Uuid,
    body: &Create,
    notes: Option<&str>,
) -> Result<Value, ApiError> {
    if notes.is_some_and(|s| s.chars().count() > 12000 || s.contains('\0')) {
        return Err(invalid());
    }
    if !matches!(
        body.kind.as_str(),
        "initiative" | "manual" | "research" | "analysis" | "automation"
    ) {
        return Err(invalid());
    }
    let title = project_collections::title(&body.title)?;
    project_collections::writable(tx, project).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("project:{project}"))
        .execute(tx.connection())
        .await?;
    root(tx, project).await?;
    let existing: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(p) FROM project_items p WHERE project_id=$1 AND id=$2")
            .bind(project)
            .bind(body.id)
            .fetch_optional(tx.connection())
            .await?;
    if let Some(row) = existing {
        if row.0["parent_id"].as_str() != Some(&body.parent_id.to_string())
            || row.0["kind"] != body.kind
            || row.0["title"] != title
            || notes.is_some_and(|s| row.0["notes"] != s)
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Eintrags-ID ist bereits vergeben.",
            ));
        }
        return public(tx, row).await;
    }
    let count: i64 = sqlx::query_scalar("SELECT count(*) FROM project_items WHERE project_id=$1")
        .bind(project)
        .fetch_one(tx.connection())
        .await?;
    if count >= 1000 {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Dieses Projekt hat das Limit von 1000 Einträgen erreicht.",
        ));
    }
    let parent:Option<(String,bool)>=sqlx::query_as("SELECT p.kind,p.archived OR r.archived OR coalesce(a.archived,false) FROM project_items p JOIN project_items r ON r.id=p.project_id LEFT JOIN project_items a ON a.id=p.parent_id AND a.project_id=p.project_id WHERE p.project_id=$1 AND p.id=$2")
        .bind(project).bind(body.parent_id).fetch_optional(tx.connection()).await?;
    let (kind, archived) = parent.ok_or(ApiError(
        StatusCode::NOT_FOUND,
        "Projekteintrag nicht gefunden.",
    ))?;
    if archived {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Eintrag oder Vorhaben ist archiviert.",
        ));
    }
    let valid = match body.kind.as_str() {
        "initiative" => kind == "project",
        "manual" => matches!(kind.as_str(), "project" | "initiative"),
        _ => kind == "initiative",
    };
    if !valid {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Aufgaben gehören in ein Vorhaben; Vorhaben gehören in ein Projekt.",
        ));
    }
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("INSERT INTO project_items(id,project_id,parent_id,kind,title,notes) VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT DO NOTHING RETURNING to_jsonb(project_items)")
        .bind(body.id).bind(project).bind(body.parent_id).bind(&body.kind).bind(title).bind(notes.unwrap_or("")).fetch_optional(tx.connection()).await?;
    let row = row.ok_or(ApiError(
        StatusCode::CONFLICT,
        "Diese Eintrags-ID ist bereits vergeben.",
    ))?;
    if body.kind != "initiative" {
        sqlx::query("INSERT INTO project_collection_links(project_id,kind,resource_id) VALUES($1,'project_task',$2)").bind(project).bind(body.id).execute(tx.connection()).await?;
        sqlx::query("UPDATE project_collections SET revision=revision+1,updated=now() WHERE id=$1")
            .bind(project)
            .execute(tx.connection())
            .await?;
    }
    project_collections::changed(tx, project, body.id).await?;
    public(tx, row).await
}

pub(crate) async fn public(
    tx: &mut RequestTransaction,
    row: SqlJson<Value>,
) -> Result<Value, ApiError> {
    public_many(tx, vec![row]).await?.pop().ok_or_else(invalid)
}

pub(crate) async fn public_many(
    tx: &mut RequestTransaction,
    mut rows: Vec<SqlJson<Value>>,
) -> Result<Vec<Value>, ApiError> {
    let refs = rows
        .iter()
        .flat_map(|r| r.0["attachments"].as_array().into_iter().flatten().cloned())
        .collect::<Vec<_>>();
    if !refs.is_empty() {
        let regular = refs
            .iter()
            .filter_map(|r| {
                let kind = r["kind"].as_str()?;
                if !matches!(kind, "note" | "file") {
                    return None;
                }
                Some((kind.to_owned(), r["id"].as_str()?.parse::<Uuid>().ok()?))
            })
            .collect::<Vec<_>>();
        let sources = if regular.is_empty() {
            HashMap::new()
        } else {
            crate::project_sources::resolve(tx, &regular).await?
        };
        let grants = tx.project_resource_grants().await?;
        let allowed = |area: &str| grants.as_ref().is_none_or(|v| v.iter().any(|s| s == area));
        let ids = |kind: &str| {
            refs.iter()
                .filter(|r| r["kind"] == kind)
                .filter_map(|r| r["id"].as_str()?.parse::<Uuid>().ok())
                .collect::<Vec<_>>()
        };
        let conversation_ids = ids("conversation");
        let conversations: HashMap<Uuid, (String, i32)> = if !conversation_ids.is_empty()
            && allowed("tasks")
        {
            sqlx::query_as::<_,(Uuid,String,i32)>("SELECT id,title,context_revision FROM tasks WHERE id=ANY($1) AND kind='assistant' AND state='completed' AND NOT dismissed")
                .bind(conversation_ids).fetch_all(tx.connection()).await?.into_iter().map(|(id,title,revision)|(id,(title,revision))).collect()
        } else {
            HashMap::new()
        };
        let photo_ids = ids("photo");
        let photos: HashMap<Uuid, String> = if !photo_ids.is_empty() && allowed("photos") {
            sqlx::query_as("SELECT id,name FROM files WHERE id=ANY($1) AND purpose='user' AND current AND NOT trashed").bind(photo_ids).fetch_all(tx.connection()).await?.into_iter().collect()
        } else {
            HashMap::new()
        };
        for row in &mut rows {
            let current = row.0["attachments"].as_array().cloned().unwrap_or_default();
            row.0["attachments"] = Value::Array(
                current
                    .into_iter()
                    .map(|mut r| {
                        let id = r["id"].as_str().and_then(|s| s.parse::<Uuid>().ok());
                        let kind = r["kind"].as_str().unwrap_or_default();
                        let title = id.and_then(|id| match kind {
                            "photo" => photos.get(&id).cloned(),
                            "conversation" => conversations
                                .get(&id)
                                .filter(|(_, revision)| {
                                    Some(i64::from(*revision)) == r["revision"].as_i64()
                                })
                                .map(|(title, _)| title.clone()),
                            _ => sources
                                .get(&(kind.to_owned(), id))
                                .filter(|v| kind != "file" || v["id"] == r["id"])
                                .and_then(|v| v["title"].as_str())
                                .map(str::to_owned),
                        });
                        r["available"] = title.is_some().into();
                        r["title"] = title
                            .unwrap_or_else(|| "Inhalt nicht mehr verfügbar".into())
                            .into();
                        r
                    })
                    .collect(),
            );
        }
    }
    Ok(rows
        .into_iter()
        .map(|mut row| {
            if let Some(fields) = row.0.as_object_mut() {
                for key in ["code_entry_id", "code_revision", "last_action"] {
                    fields.remove(key);
                }
            }
            crate::drive::public_row(row)
        })
        .collect())
}

pub(crate) async fn create(
    State(db): State<Database>,
    Path(project): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let method = request.method().clone();
    let scope = (!uri.path().starts_with("/bridge/")).then_some(Scope::Area("projects"));
    let (headers, value, slot) =
        crate::notes::input(&db, request, 16 * 1024, scope, "projects").await?;
    let project = Uuid::parse_str(&project).map_err(|_| invalid())?;
    let body: Create = serde_json::from_value(value).map_err(|_| invalid())?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        let mut tx = project_collections::begin(&db, &headers, &method, &uri).await?;
        let row = insert(&mut tx, project, &body).await?;
        tx.commit().await?;
        Ok(row)
    })
    .await
    .map(Json)
}
