//! Project planning edits keep the bounded dependency graph and source revisions atomic.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    project_collections, project_source,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::StatusCode,
    response::{IntoResponse, Response},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::{HashMap, HashSet};
use uuid::Uuid;

#[derive(Deserialize, PartialEq)]
pub(crate) struct Material {
    pub id: Uuid,
    pub kind: String,
    pub revision: Value,
    #[serde(default = "reference")]
    pub mode: String,
}
fn reference() -> String {
    "reference".into()
}
impl Material {
    pub(crate) fn source(&self) -> project_source::Source {
        project_source::Source {
            id: self.id,
            kind: self.kind.clone(),
            revision: self.revision.clone(),
        }
    }
    pub(crate) fn normalized(&self) -> Result<Value, ApiError> {
        let revision = project_collections::revision(&self.revision)?;
        if revision > i64::from(i32::MAX)
            || !matches!(
                self.kind.as_str(),
                "note" | "file" | "conversation" | "photo"
            )
            || !matches!(self.mode.as_str(), "reference" | "copy")
            || (self.kind == "photo" && self.mode != "reference")
        {
            return Err(invalid());
        }
        Ok(json!({"id":self.id,"kind":self.kind,"revision":revision,"mode":self.mode}))
    }
}
#[derive(Deserialize)]
struct Edit {
    revision: Value,
    title: String,
    #[serde(default)]
    notes: String,
    #[serde(default)]
    goal: String,
    #[serde(default)]
    attachments: Vec<Material>,
    #[serde(default)]
    depends: Vec<Uuid>,
    done: bool,
    #[serde(default)]
    due: Value,
    #[serde(default = "analysis")]
    operation: String,
    #[serde(default = "interval")]
    interval_minutes: i64,
}
fn analysis() -> String {
    "analysis".into()
}
fn interval() -> i64 {
    1440
}

fn active(item: &Value, items: &HashMap<Uuid, Value>, project: Uuid) -> Result<(), ApiError> {
    if item["archived"] == true
        || items.get(&project).is_some_and(|v| v["archived"] == true)
        || item["parent_id"]
            .as_str()
            .and_then(|v| v.parse::<Uuid>().ok())
            .and_then(|id| items.get(&id))
            .is_some_and(|v| v["archived"] == true)
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Eintrag oder Vorhaben ist archiviert.",
        ));
    }
    Ok(())
}
async fn planning(
    tx: &mut RequestTransaction,
    project: Uuid,
    id: Uuid,
    body: &Edit,
) -> Result<Value, ApiError> {
    project_collections::writable(tx, project).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("project:{project}"))
        .execute(tx.connection())
        .await?;
    let rows: Vec<(Uuid, SqlJson<Value>)> =
        sqlx::query_as("SELECT id,to_jsonb(p) FROM project_items p WHERE project_id=$1")
            .bind(project)
            .fetch_all(tx.connection())
            .await?;
    let mut items: HashMap<_, _> = rows.into_iter().map(|(id, v)| (id, v.0)).collect();
    if id == project && !items.contains_key(&project) {
        let root:SqlJson<Value>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'project_id',id,'kind','project','revision',0,'title',title,'notes',notes,'goal','','attachments','[]'::jsonb,'depends','[]'::jsonb,'done',false,'archived',archived,'parent_id',NULL) FROM project_collections WHERE id=$1").bind(project).fetch_one(tx.connection()).await?;
        items.insert(project, root.0);
    }
    let item = items.get(&id).ok_or(ApiError(
        StatusCode::NOT_FOUND,
        "Projekteintrag nicht gefunden.",
    ))?;
    if item["revision"].as_i64() != Some(project_collections::item_revision(&body.revision)?) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Eintrag wurde inzwischen geändert. Neu laden und Änderungen vergleichen.",
        ));
    }
    active(item, &items, project)?;
    let runs: HashMap<Uuid, String> =
        sqlx::query_as("SELECT item_id,state FROM lumen_project_run_states($1)")
            .bind(project)
            .fetch_all(tx.connection())
            .await?
            .into_iter()
            .collect();
    if runs.get(&id).is_some_and(|s| {
        !matches!(
            s.as_str(),
            "completed" | "failed" | "cancelled" | "interrupted"
        )
    }) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Aufgabe läuft noch. Zuerst den Auftrag beenden.",
        ));
    }
    if matches!(item["kind"].as_str(), Some("project" | "initiative"))
        && (!body.depends.is_empty() || body.done || !body.due.is_null())
    {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Nur Aufgaben haben Abhängigkeiten und einen Erledigt-Status.",
        ));
    }
    if body.done && item["kind"] != "manual" {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Nur manuelle Aufgaben werden von Hand erledigt.",
        ));
    }
    for dep in &body.depends {
        let target = items.get(dep).ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Projekteintrag nicht gefunden.",
        ))?;
        active(target, &items, project)?;
        if matches!(target["kind"].as_str(), Some("project" | "initiative")) {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Abhängigkeiten müssen Aufgaben sein.",
            ));
        }
        if body.done
            && !(if target["kind"] == "manual" {
                target["done"] == true
            } else {
                runs.get(dep).is_some_and(|s| s == "completed")
            })
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Zuerst die abhängigen Aufgaben erledigen.",
            ));
        }
    }
    let mut pending = body.depends.clone();
    let mut seen = HashSet::new();
    while let Some(dep) = pending.pop() {
        if dep == id {
            return Err(ApiError(
                StatusCode::BAD_REQUEST,
                "Abhängigkeiten dürfen keinen Kreis bilden.",
            ));
        }
        if seen.insert(dep) {
            let target = items.get(&dep).ok_or(ApiError(
                StatusCode::NOT_FOUND,
                "Projekteintrag nicht gefunden.",
            ))?;
            for value in target["depends"].as_array().ok_or_else(invalid)? {
                pending.push(
                    value
                        .as_str()
                        .and_then(|v| v.parse().ok())
                        .ok_or_else(invalid)?,
                );
            }
        }
    }
    Ok(item.clone())
}
pub(crate) async fn photo(
    tx: &mut RequestTransaction,
    material: &Material,
) -> Result<Value, ApiError> {
    let grants = tx.project_resource_grants().await?;
    if grants.is_some_and(|v| !v.iter().any(|s| s == "photos")) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Gerätefähigkeit ist nicht freigegeben.",
        ));
    }
    tx.lock_project_material("file", material.id).await?;
    let row:Option<(String,i32)>=sqlx::query_as("SELECT name,version FROM files WHERE id=$1 AND purpose='user' AND current AND NOT trashed AND mime IN ('image/jpeg','image/png')").bind(material.id).fetch_optional(tx.connection()).await?;
    let (name, revision) = row.ok_or(ApiError(
        StatusCode::NOT_FOUND,
        "Das angeheftete Foto ist nicht mehr verfügbar. Bitte das Projektmaterial prüfen.",
    ))?;
    if i64::from(revision) != project_collections::revision(&material.revision)? {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die angeheftete Fotoversion stimmt nicht überein. Bitte das Projektmaterial prüfen.",
        ));
    }
    let mut result = material.normalized()?;
    result["title"] = json!(name);
    Ok(result)
}

pub(crate) async fn edit(
    State(db): State<Database>,
    Path((project, id)): Path<(String, String)>,
    request: Request,
) -> Result<Response, ApiError> {
    let uri = request.uri().clone();
    let method = request.method().clone();
    let paired = uri.path().starts_with("/bridge/");
    let (headers, mut value, slot) = crate::notes::input(
        &db,
        request,
        512 * 1024,
        (!paired).then_some(Scope::Area("projects")),
        "projects",
    )
    .await?;
    let due_set = value.get("due").is_some();
    value["done"] = json!(crate::drive_edit::boolean(&value, "done", Some(false))?);
    let mut body: Edit = serde_json::from_value(value).map_err(|_| invalid())?;
    body.title = project_collections::title(&body.title)?;
    if body.notes.chars().count() > 12000
        || body.goal.chars().count() > 8000
        || body.notes.contains('\0')
        || body.goal.contains('\0')
        || body.attachments.len() > 20
        || body.depends.len() > 50
        || !(60..=525600).contains(&body.interval_minutes)
        || !matches!(body.operation.as_str(), "analysis" | "research")
    {
        return Err(invalid());
    }
    let refs = body
        .attachments
        .iter()
        .map(Material::normalized)
        .collect::<Result<Vec<_>, _>>()?;
    let mut unique = HashSet::new();
    body.depends.retain(|id| unique.insert(*id));
    let due = if body.due.is_null() {
        None
    } else {
        let d = crate::note_capture::local_time(&body.due)?;
        if d.time.total_seconds() != 0 || d.time.microsecond != 0 {
            return Err(invalid());
        }
        Some(d.date.to_string())
    };
    let project = project.parse::<Uuid>().map_err(|_| invalid())?;
    let id = id.parse::<Uuid>().map_err(|_| invalid())?;
    let revision = project_collections::item_revision(&body.revision)?;
    crate::telemetry::owned_request(async move {
        let _slot=slot;
        let mut tx=project_collections::begin(&db,&headers,&method,&uri).await?;
        if paired && let Some(row)=crate::project_items::paired_item(&mut tx,project,id).await?
            && row["revision"].as_i64().is_some_and(|v|v>revision) {
            let expected=json!({"title":body.title,"notes":body.notes,"goal":body.goal,"done":body.done,"due":due,"operation":body.operation,"interval_minutes":body.interval_minutes,"depends":body.depends,"attachments":refs});
            let mut current=row.clone();
            current["attachments"]=json!(row["attachments"].as_array().ok_or_else(invalid)?.iter().map(|v|json!({"id":v["id"],"kind":v["kind"],"revision":v["revision"],"mode":v["mode"]})).collect::<Vec<_>>());
            if expected.as_object().ok_or_else(invalid)?.iter().all(|(key,value)|&current[key]==value) {
                tx.commit().await?;
                return Ok(Json(row).into_response());
            }
        }
        let original=planning(&mut tx,project,id,&body).await?;
        let old=original["attachments"].as_array().ok_or_else(invalid)?.iter().map(|v|json!({"id":v["id"],"kind":v["kind"],"revision":v["revision"],"mode":v["mode"]})).collect::<Vec<_>>();
        let changed=refs!=old;
        let mut attachments=original["attachments"].clone();
        if changed {
            let values=match prepare(&db,tx,(&headers,&method,&uri),&body.attachments).await {
                Ok((next,mut values))=>{tx=next;for value in &mut values {value.as_object_mut().ok_or_else(invalid)?.remove("text");} values},
                Err(error)=>return project_source::decoder(error),
            };
            attachments=json!(values);
            // Decoding releases its transaction; lock the same revision again before publishing any edit.
            planning(&mut tx,project,id,&body).await?;
            for material in &body.attachments {
                if material.kind=="photo" { photo(&mut tx,material).await?; }
                else { project_source::check(&mut tx,None,&material.source(),project_collections::revision(&material.revision)?).await?; }
            }
        }
        if original["kind"]=="project" {
            crate::project_items::root(&mut tx,project).await?;
            sqlx::query("UPDATE project_collections SET title=$2,notes=$3,revision=revision+1,updated=now() WHERE id=$1").bind(project).bind(&body.title).bind(&body.notes).execute(tx.connection()).await?;
        }
        let row:SqlJson<Value>=sqlx::query_scalar("UPDATE project_items SET title=$2,notes=$3,goal=$4,attachments=$5,depends=$6,done=$7,due=CASE WHEN $8 THEN $9::text::date ELSE due END,operation=$10,interval_minutes=$11,revision=revision+1,updated=now() WHERE id=$1 RETURNING to_jsonb(project_items)")
            .bind(id).bind(body.title).bind(body.notes).bind(body.goal).bind(SqlJson(attachments)).bind(body.depends).bind(body.done).bind(due_set).bind(due).bind(body.operation).bind(body.interval_minutes as i32).fetch_one(tx.connection()).await?;
        sqlx::query("UPDATE routines SET enabled=false,revision=revision+1 WHERE enabled AND project_id=$1 AND project_item_id IN(SELECT id FROM project_items WHERE project_id=$1 AND (id=$2 OR parent_id=$2 OR $2=$1))").bind(project).bind(id).execute(tx.connection()).await?;
        project_collections::changed(&mut tx,project,id).await?;
        let result=crate::project_items::public(&mut tx,row).await?;tx.commit().await?;Ok(Json(result).into_response())
    }).await
}

pub(crate) async fn prepare(
    db: &Database,
    mut tx: RequestTransaction,
    access: (
        &axum::http::HeaderMap,
        &axum::http::Method,
        &axum::http::Uri,
    ),
    materials: &[Material],
) -> Result<(RequestTransaction, Vec<Value>), crate::document_source::Error> {
    let deadline = std::time::Instant::now() + std::time::Duration::from_secs(14);
    let mut values = vec![];
    let mut total = 0usize;
    for material in materials {
        if std::time::Instant::now() > deadline {
            return Err(ApiError(
                StatusCode::GATEWAY_TIMEOUT,
                "Das Lesen dieser Auswahl dauert zu lange. Bitte weniger Quellen auswählen.",
            )
            .into());
        }
        let value = if material.kind == "photo" {
            photo(&mut tx, material).await?
        } else {
            let (next, content) = project_source::content(
                db,
                tx,
                &project_source::projects(db, access.0, access.1, access.2),
                None,
                &material.source(),
                material.mode == "reference",
            )
            .await?;
            tx = next;
            if material.mode == "copy" && content["truncated"] == true {
                return Err(ApiError(StatusCode::UNPROCESSABLE_ENTITY,"Diese Quelle wird abschnittsweise gelesen. Bitte als Verweis hinzufügen, damit weitere Abschnitte erreichbar bleiben.").into());
            }
            total += content["text"]
                .as_str()
                .ok_or_else(invalid)?
                .chars()
                .count();
            if total > 60000 {
                return Err(ApiError(
                    StatusCode::PAYLOAD_TOO_LARGE,
                    "Die gewählten Inhalte überschreiten 60.000 Zeichen.",
                )
                .into());
            }
            let mut value = material.normalized()?;
            value["title"] = content["title"].clone();
            if let Some(evidence) = content.get("evidence") {
                value["evidence"] = evidence.clone();
            }
            if material.mode == "copy" {
                value["text"] = content["text"].clone();
            }
            value
        };
        values.push(value);
    }
    Ok((tx, values))
}
