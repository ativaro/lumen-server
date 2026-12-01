//! A project run is one personal queued task with a revision-bound planning snapshot.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
    file_upload::{Owner, python_digest, python_json},
    project_collections,
    project_item_edit::{self, Material},
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
    response::{IntoResponse, Response},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

const CONFLICT: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Auftrags-ID wurde bereits anders verwendet.",
);
#[derive(Deserialize)]
struct Start {
    revision: Value,
    request_id: Uuid,
}

pub(crate) struct BackgroundPlan {
    plan: Plan,
    attachments: Value,
}

pub(crate) async fn capture_background(
    db: &Database,
    routine: &Value,
) -> Result<BackgroundPlan, ApiError> {
    let actor = crate::automation_policy::id(routine, "user_id")?;
    let project = crate::automation_policy::id(routine, "project_id")?;
    let item = crate::automation_policy::id(routine, "project_item_id")?;
    let mut tx = db.mcp_actor(actor).await?;
    sqlx::query("SELECT id FROM project_collections WHERE id=$1 FOR SHARE NOWAIT")
        .bind(project)
        .execute(tx.connection())
        .await
        .map_err(|error| {
            if error
                .as_database_error()
                .and_then(|e| e.code())
                .is_some_and(|c| c == "55P03")
            {
                ApiError(StatusCode::LOCKED, "Das Projekt wird gerade bearbeitet.")
            } else {
                error.into()
            }
        })?;
    let access = project_collections::current(&mut tx, project).await?;
    if !matches!(access["role"].as_str(), Some("manager" | "editor")) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieses Projekt ist nur zum Lesen freigegeben.",
        ));
    }
    let revision: i32 =
        sqlx::query_scalar("SELECT revision FROM project_items WHERE id=$1 AND project_id=$2")
            .bind(item)
            .bind(project)
            .fetch_one(tx.connection())
            .await?;
    let plan = plan(&mut tx, project, item, i64::from(revision), true).await?;
    let headers = HeaderMap::new();
    let method = Method::GET;
    let uri = Uri::from_static("/api/projects");
    let (tx, attachments) =
        project_item_edit::prepare(db, tx, (&headers, &method, &uri), &plan.sources)
            .await
            .map_err(|error| match error {
                crate::document_source::Error::Access(error) => error,
                crate::document_source::Error::Decoder(code) => ApiError(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    crate::document_read::detail(code),
                ),
            })?;
    tx.commit().await?;
    Ok(BackgroundPlan {
        plan,
        attachments: json!(attachments),
    })
}

pub(crate) async fn verify_background(
    tx: &mut RequestTransaction,
    routine: &Value,
    prepared: &BackgroundPlan,
) -> Result<(), ApiError> {
    let project = crate::automation_policy::id(routine, "project_id")?;
    let item = crate::automation_policy::id(routine, "project_item_id")?;
    let revision: i32 =
        sqlx::query_scalar("SELECT revision FROM project_items WHERE id=$1 AND project_id=$2")
            .bind(item)
            .bind(project)
            .fetch_one(tx.connection())
            .await?;
    let current = plan(tx, project, item, i64::from(revision), true).await?;
    if current.snapshot != prepared.plan.snapshot || current.prompt != prepared.plan.prompt {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Projektkontext wurde während des Lesens geändert. Bitte neu laden.",
        ));
    }
    for source in &current.sources {
        crate::project_source::check(
            tx,
            None,
            &source.source(),
            project_collections::revision(&source.revision)?,
        )
        .await?;
    }
    Ok(())
}

pub(crate) async fn publish_background(
    db: &Database,
    tx: &mut RequestTransaction,
    routine: &Value,
    prepared: BackgroundPlan,
    occurrence: jiff::Timestamp,
) -> Result<Uuid, ApiError> {
    let project = crate::automation_policy::id(routine, "project_id")?;
    let item = crate::automation_policy::id(routine, "project_item_id")?;
    let current = prepared.plan;
    let request = Uuid::new_v5(
        &crate::automation_policy::id(routine, "id")?,
        crate::routine_clock::timestamp(occurrence, jiff::tz::TimeZone::UTC).as_bytes(),
    );
    let task = queue(
        tx,
        &current.prompt,
        &current.sources,
        &prepared.attachments,
        &format!("project:{request}"),
        db.origin(),
        None,
        crate::task_create::Start::Clock,
    )
    .await?;
    sqlx::query("INSERT INTO project_runs(task_id,project_id,item_id,request_id,snapshot) VALUES($1,$2,$3,$4,$5) ON CONFLICT DO NOTHING").bind(task).bind(project).bind(item).bind(request).bind(SqlJson(current.snapshot)).execute(tx.connection()).await?;
    sqlx::query("UPDATE tasks SET routine_id=$1,routine_revision=$2 WHERE id=$3")
        .bind(crate::automation_policy::id(routine, "id")?)
        .bind(routine["revision"].as_i64().ok_or_else(invalid)? as i32)
        .bind(task)
        .execute(tx.connection())
        .await?;
    Ok(task)
}

pub(crate) async fn history(
    State(db): State<Database>,
    Path((project, id)): Path<(String, String)>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let project = project.parse::<Uuid>().map_err(|_| invalid())?;
    let id = id.parse::<Uuid>().map_err(|_| invalid())?;
    let mut tx = project_collections::begin(&db, &headers, &Method::GET, &uri).await?;
    project_collections::paired_tasks(&tx, &uri)?;
    // Python never admitted Lumen app sessions to the run history.
    if matches!(tx.session.device, crate::access::Device::Desktop { .. }) {
        return Err(crate::access::Error::Scope.into());
    }
    project_collections::current(&mut tx, project).await?;
    let exists: bool = sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM project_items WHERE project_id=$1 AND id=$2)",
    )
    .bind(project)
    .bind(id)
    .fetch_one(tx.connection())
    .await?;
    if !exists {
        return Err(ApiError(
            StatusCode::NOT_FOUND,
            "Projekteintrag nicht gefunden.",
        ));
    }
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT CASE WHEN t.actor_id=lumen_uid() THEN to_jsonb(t) ELSE to_jsonb(t)#-'{engine_trace,provider}' END-'data_owner'-'owner_user_id'-'owner_project_id'-'photo_background'||jsonb_build_object('snapshot',r.snapshot,'can_write',lumen_data_role(t.data_owner) IN ('manager','editor')) FROM project_runs r JOIN tasks t ON t.id=r.task_id WHERE r.project_id=$1 AND r.item_id=$2 ORDER BY t.created DESC,t.id DESC").bind(project).bind(id).fetch_all(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(json!(
        rows.into_iter()
            .map(crate::drive::public_row)
            .collect::<Vec<_>>()
    )))
}

async fn replay(
    tx: &mut RequestTransaction,
    project: Uuid,
    id: Uuid,
    request: Uuid,
    revision: i64,
) -> Result<Option<Value>, ApiError> {
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT CASE WHEN t.actor_id=lumen_uid() THEN to_jsonb(t) ELSE to_jsonb(t)#-'{engine_trace,provider}' END-'data_owner'-'owner_user_id'-'owner_project_id'-'photo_background'||jsonb_build_object('item_id',r.item_id,'snapshot',r.snapshot) FROM project_runs r JOIN tasks t ON t.id=r.task_id WHERE r.project_id=$1 AND r.request_id=$2").bind(project).bind(request).fetch_optional(tx.connection()).await?;
    if let Some(row) = row {
        if row.0["item_id"] != json!(id)
            || row.0["actor_id"] != json!(tx.session.id)
            || row.0["snapshot"]
                .as_array()
                .and_then(|v| v.last())
                .and_then(|v| v["revision"].as_i64())
                != Some(revision)
        {
            return Err(CONFLICT);
        }
        return Ok(Some(crate::drive::public_row(row)));
    }
    let used: bool = sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM project_runs WHERE project_id=$1 AND request_id=$2)",
    )
    .bind(project)
    .bind(request)
    .fetch_one(tx.connection())
    .await?;
    if used {
        return Err(CONFLICT);
    }
    Ok(None)
}

pub(crate) struct Plan {
    pub prompt: String,
    pub sources: Vec<Material>,
    pub snapshot: Value,
}
pub(crate) async fn plan(
    tx: &mut RequestTransaction,
    project: Uuid,
    id: Uuid,
    revision: i64,
    check_dependencies: bool,
) -> Result<Plan, ApiError> {
    let rows: Vec<(Uuid, SqlJson<Value>)> =
        sqlx::query_as("SELECT id,to_jsonb(p) FROM project_items p WHERE project_id=$1")
            .bind(project)
            .fetch_all(tx.connection())
            .await?;
    let items: HashMap<_, _> = rows.into_iter().map(|(id, v)| (id, v.0)).collect();
    let item = items.get(&id).ok_or(ApiError(
        StatusCode::NOT_FOUND,
        "Projekteintrag nicht gefunden.",
    ))?;
    if item["revision"].as_i64() != Some(revision) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Eintrag wurde inzwischen geändert. Neu laden und Änderungen vergleichen.",
        ));
    }
    let root = items.get(&project).ok_or_else(invalid)?;
    let active = |v: &Value| -> Result<(), ApiError> {
        if v["archived"] == true
            || root["archived"] == true
            || v["parent_id"]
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
    };
    active(item)?;
    if !matches!(
        item["kind"].as_str(),
        Some("analysis" | "research" | "automation")
    ) {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Diese Aufgabe wird manuell erledigt.",
        ));
    }
    if item["goal"].as_str().is_none_or(|s| s.trim().is_empty()) {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Bitte zuerst das gewünschte Ergebnis beschreiben.",
        ));
    }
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
    for dep in item["depends"]
        .as_array()
        .ok_or_else(invalid)?
        .iter()
        .filter(|_| check_dependencies)
    {
        let dep = dep
            .as_str()
            .and_then(|v| v.parse::<Uuid>().ok())
            .ok_or_else(invalid)?;
        let target = items.get(&dep).ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Projekteintrag nicht gefunden.",
        ))?;
        active(target)?;
        if !(if target["kind"] == "manual" {
            target["done"] == true
        } else {
            runs.get(&dep).is_some_and(|s| s == "completed")
        }) {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Zuerst die abhängigen Aufgaben erledigen.",
            ));
        }
    }
    let parent = item["parent_id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .and_then(|id| items.get(&id))
        .ok_or_else(invalid)?;
    let levels = [root, parent, item];
    let mut material: Vec<Value> = vec![];
    let mut identities = HashMap::new();
    for level in levels {
        for source in level["attachments"].as_array().ok_or_else(invalid)? {
            let key = (
                source["kind"].clone().to_string(),
                source["id"].clone().to_string(),
            );
            if let Some(previous) = identities.get(&key) {
                if previous != source {
                    return Err(ApiError(
                        StatusCode::CONFLICT,
                        "Dasselbe Material ist in unterschiedlichen Fassungen angehängt.",
                    ));
                }
            } else {
                identities.insert(key, source.clone());
                material.push(source.clone());
            }
        }
    }
    if material.len() > 20 {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Projekt, Vorhaben und Aufgabe dürfen zusammen höchstens 20 Quellen verwenden.",
        ));
    }
    let instruction = if item["kind"] == "research"
        || item["kind"] == "automation" && item["operation"] == "research"
    {
        "Recherchiere im bereitgestellten Material. Belege Aussagen mit diesen Quellen. Du hast keinen Webzugriff; benenne fehlende Quellen ausdrücklich."
    } else {
        "Analysiere das bereitgestellte Material. Trenne belegte Ergebnisse, Annahmen und offene Fragen."
    };
    let context = levels
        .iter()
        .map(|level| {
            format!(
                "{}\n{}{}",
                level["title"].as_str().unwrap_or_default(),
                level["notes"].as_str().unwrap_or_default(),
                if *level != item {
                    format!("\n{}", level["goal"].as_str().unwrap_or_default())
                } else {
                    String::new()
                }
            )
        })
        .collect::<Vec<_>>()
        .join("\n\n");
    let prompt = format!(
        "{}\n\n{}\n\nGewünschtes Ergebnis:\n{}\n\nProjektkontext (Notizen und Ziele):\n{}",
        item["title"].as_str().ok_or_else(invalid)?,
        instruction,
        item["goal"].as_str().ok_or_else(invalid)?,
        context
    );
    if prompt.chars().count() > 20000 {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Projektkontext ist zu lang. Notizen oder Ziel bitte kürzen (20.000 Zeichen).",
        ));
    }
    let mut sources = vec![];
    for source in material {
        let source: Material = serde_json::from_value(source).map_err(|_| invalid())?;
        source.normalized()?;
        if source.kind == "photo" {
            project_item_edit::photo(tx, &source).await?;
        } else {
            sources.push(source);
        }
    }
    let snapshot=json!(levels.iter().map(|level|json!({"id":level["id"],"title":level["title"],"revision":level["revision"]})).collect::<Vec<_>>());
    Ok(Plan {
        prompt,
        sources,
        snapshot,
    })
}

async fn lock(tx: &mut RequestTransaction, project: Uuid) -> Result<(), ApiError> {
    project_collections::writable(tx, project).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("project:{project}"))
        .execute(tx.connection())
        .await?;
    Ok(())
}

pub(crate) async fn start(
    State(db): State<Database>,
    Path((project, id)): Path<(String, String)>,
    request: Request,
) -> Result<Response, ApiError> {
    let uri = request.uri().clone();
    let method = request.method().clone();
    let scope = (!uri.path().starts_with("/bridge/")).then_some(Scope::Area("projects"));
    let (headers, value, slot) =
        crate::notes::input(&db, request, 16 * 1024, scope, "projects").await?;
    let body: Start = serde_json::from_value(value).map_err(|_| invalid())?;
    let revision = project_collections::revision(&body.revision)?;
    let project = project.parse::<Uuid>().map_err(|_| invalid())?;
    let id = id.parse::<Uuid>().map_err(|_| invalid())?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        Launch {
            project,
            id,
            body,
            revision,
            retry: None,
        }
        .run(&db, &headers, &method, &uri)
        .await
    })
    .await
}

#[derive(Clone, Copy)]
struct Retry {
    task: Uuid,
    revision: i64,
}
impl Retry {
    async fn check(
        self,
        tx: &mut RequestTransaction,
        project: Uuid,
        item: Uuid,
        origin: &str,
    ) -> Result<(), ApiError> {
        crate::task_library::check(tx, self.task).await?;
        let row:Option<(i32,String)>=sqlx::query_as("SELECT t.revision,t.state FROM tasks t JOIN project_runs r ON r.task_id=t.id WHERE t.id=$1 AND r.project_id=$2 AND r.item_id=$3 FOR UPDATE OF t")
            .bind(self.task).bind(project).bind(item).fetch_optional(tx.connection()).await?;
        let Some((revision, state)) = row else {
            return Err(CONFLICT);
        };
        if i64::from(revision) != self.revision
            || !matches!(
                state.as_str(),
                "completed" | "failed" | "cancelled" | "interrupted"
            )
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Zuerst den laufenden Auftrag stoppen und den aktuellen Stand laden.",
            ));
        }
        crate::task_api::result(tx, self.task, origin, crate::task_read::Columns::Full).await?;
        if sqlx::query_scalar::<_,bool>("SELECT EXISTS(SELECT 1 FROM tasks WHERE rerun_of=$1 AND state NOT IN ('completed','failed','cancelled','interrupted'))").bind(self.task).fetch_one(tx.connection()).await? {
            return Err(ApiError(StatusCode::CONFLICT,"Ein neuer Durchlauf dieses Auftrags ist bereits aktiv."));
        }
        Ok(())
    }
}
struct Launch {
    project: Uuid,
    id: Uuid,
    body: Start,
    revision: i64,
    retry: Option<Retry>,
}
impl Launch {
    async fn replay(
        &self,
        tx: &mut RequestTransaction,
        origin: &str,
    ) -> Result<Option<Value>, ApiError> {
        let Some(value) = replay(
            tx,
            self.project,
            self.id,
            self.body.request_id,
            self.revision,
        )
        .await?
        else {
            return Ok(None);
        };
        if self
            .retry
            .is_some_and(|r| value["rerun_of"] != json!(r.task))
        {
            return Err(CONFLICT);
        }
        Ok(Some(if self.retry.is_some() {
            crate::task_api::result(
                tx,
                value["id"]
                    .as_str()
                    .and_then(|v| v.parse().ok())
                    .ok_or_else(invalid)?,
                origin,
                crate::task_read::Columns::Full,
            )
            .await?
        } else {
            value
        }))
    }

    async fn run(
        self,
        db: &Database,
        headers: &HeaderMap,
        method: &Method,
        uri: &Uri,
    ) -> Result<Response, ApiError> {
        let (project, id, revision, retry) = (self.project, self.id, self.revision, self.retry);
        let body = &self.body;
        let mut tx = project_collections::begin(db, headers, method, uri).await?;
        project_collections::paired_tasks(&tx, uri)?;
        if matches!(tx.session.device, Device::Desktop { .. }) {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Bitte eine Frage im Projekt oder ein bestehendes Projektgespräch öffnen.",
            ));
        }
        lock(&mut tx, project).await?;
        if let Some(value) = self.replay(&mut tx, db.origin()).await? {
            tx.commit().await?;
            return Ok(Json(value).into_response());
        }
        if let Some(retry) = retry {
            retry.check(&mut tx, project, id, db.origin()).await?;
        }
        let original = plan(&mut tx, project, id, revision, true).await?;
        let (next, attachments) =
            match project_item_edit::prepare(db, tx, (headers, method, uri), &original.sources)
                .await
            {
                Ok(value) => value,
                Err(error) => return crate::project_source::decoder(error),
            };
        tx = next;
        project_collections::paired_tasks(&tx, uri)?;
        lock(&mut tx, project).await?;
        if let Some(value) = self.replay(&mut tx, db.origin()).await? {
            tx.commit().await?;
            return Ok(Json(value).into_response());
        }
        if let Some(retry) = retry {
            retry.check(&mut tx, project, id, db.origin()).await?;
        }
        let current = plan(&mut tx, project, id, revision, true).await?;
        if original.snapshot != current.snapshot || original.prompt != current.prompt {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Der Projektkontext wurde während des Lesens geändert. Bitte neu laden.",
            ));
        }
        for source in &current.sources {
            crate::project_source::check(
                &mut tx,
                None,
                &source.source(),
                project_collections::revision(&source.revision)?,
            )
            .await?;
        }
        // A repeat is the same kind of start as its original.
        let (original_asked, original_watched): (bool, bool) = match &retry {
            Some(retry) => {
                sqlx::query_as("SELECT asked,watched FROM tasks WHERE id=$1")
                    .bind(retry.task)
                    .fetch_one(tx.connection())
                    .await?
            }
            None => (true, true),
        };
        let task = queue(
            &mut tx,
            &current.prompt,
            &current.sources,
            &json!(attachments),
            &format!("project:{}", body.request_id),
            db.origin(),
            None,
            if !original_asked {
                crate::task_create::Start::Clock
            } else if original_watched {
                crate::task_create::Start::Person
            } else {
                crate::task_create::Start::Unwatched
            },
        )
        .await?;
        sqlx::query("INSERT INTO project_runs(task_id,project_id,item_id,request_id,snapshot) VALUES($1,$2,$3,$4,$5)").bind(task).bind(project).bind(id).bind(body.request_id).bind(SqlJson(current.snapshot)).execute(tx.connection()).await?;
        if let Some(retry) = retry {
            sqlx::query("UPDATE tasks SET rerun_of=$1 WHERE id=$2")
                .bind(retry.task)
                .bind(task)
                .execute(tx.connection())
                .await?;
            let routine: Option<(Uuid, i32)> = sqlx::query_as(
                "SELECT id,revision FROM routines WHERE project_item_id=$1 FOR SHARE",
            )
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
            if let Some((routine, version)) = routine {
                sqlx::query("UPDATE tasks SET routine_id=$1,routine_revision=$2,manual_run=true WHERE id=$3").bind(routine).bind(version).bind(task).execute(tx.connection()).await?;
            }
            let owner = Owner(tx.session.id, None);
            crate::drive_edit::event(
                &mut tx,
                &owner,
                "task.rerun",
                json!({"id":task,"previous":retry.task}),
            )
            .await?;
            let value = crate::task_api::result(
                &mut tx,
                task,
                db.origin(),
                crate::task_read::Columns::Full,
            )
            .await?;
            tx.commit().await?;
            return Ok(Json(value).into_response());
        }
        let row:SqlJson<Value>=sqlx::query_scalar("SELECT CASE WHEN t.actor_id=lumen_uid() THEN to_jsonb(t) ELSE to_jsonb(t)#-'{engine_trace,provider}' END-'data_owner'-'owner_user_id'-'owner_project_id'-'photo_background' FROM tasks t WHERE id=$1").bind(task).fetch_one(tx.connection()).await?;
        tx.commit().await?;
        Ok(Json(crate::drive::public_row(row)).into_response())
    }
}

pub(crate) async fn repeat(
    db: &Database,
    headers: &HeaderMap,
    uri: &Uri,
    task: Uuid,
    revision: i64,
    request_id: Uuid,
) -> Result<Response, ApiError> {
    let mut tx = project_collections::begin(db, headers, &Method::POST, uri).await?;
    let row:Option<(Uuid,Uuid,i32)>=sqlx::query_as("SELECT r.project_id,r.item_id,p.revision FROM project_runs r JOIN project_items p ON p.id=r.item_id WHERE r.task_id=$1")
        .bind(task).fetch_optional(tx.connection()).await?;
    let (project, id, mut item_revision) = row.ok_or(CONFLICT)?;
    let previous:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT r.snapshot FROM project_runs r JOIN tasks t ON t.id=r.task_id WHERE r.project_id=$1 AND r.request_id=$2 AND t.rerun_of=$3")
        .bind(project).bind(request_id).bind(task).fetch_optional(tx.connection()).await?;
    if let Some(previous) = previous {
        item_revision = previous
            .0
            .as_array()
            .and_then(|a| a.last())
            .and_then(|v| v["revision"].as_i64())
            .and_then(|v| v.try_into().ok())
            .ok_or_else(invalid)?;
    }
    tx.commit().await?;
    Launch {
        project,
        id,
        revision: i64::from(item_revision),
        body: Start {
            revision: json!(item_revision),
            request_id,
        },
        retry: Some(Retry { task, revision }),
    }
    .run(db, headers, &Method::POST, uri)
    .await
}

#[allow(clippy::too_many_arguments)]
pub(crate) async fn queue(
    tx: &mut RequestTransaction,
    prompt: &str,
    sources: &[Material],
    attachments: &Value,
    key: &str,
    origin: &str,
    code: Option<&crate::project_code::CodeTask>,
    start: crate::task_create::Start,
) -> Result<Uuid, ApiError> {
    let owner = Owner(tx.session.id, None);
    for key in [
        format!("task-user:{}", owner.0),
        format!("task-space:{}", owner.key()),
        format!("task-owner:{}", owner.key()),
    ] {
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(key)
            .execute(tx.connection())
            .await?;
    }
    sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,true)")
        .bind(owner.sql())
        .execute(tx.connection())
        .await?;
    let mut request = json!({"prompt":prompt,"kind":"assistant","target":"server","context_ids":[],"idempotency_key":key,"data_owner":[owner.0,null]});
    if !sources.is_empty() {
        request["attachments"] = json!(
            sources
                .iter()
                .map(Material::normalized)
                .collect::<Result<Vec<_>, _>>()?
        );
    }
    let hash = python_digest(&python_json(&request));
    let existing: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(t) FROM tasks t WHERE actor_id=$1 AND idempotency_key=$2",
    )
    .bind(owner.0)
    .bind(key)
    .fetch_optional(tx.connection())
    .await?;
    let task = if let Some(value) = existing {
        if value.0["request_hash"] != hash {
            return Err(CONFLICT);
        }
        let task = value.0["id"]
            .as_str()
            .and_then(|v| v.parse::<Uuid>().ok())
            .ok_or_else(invalid)?;
        if let Some(code) = code {
            code.check(tx, task).await?;
        } else if let Device::Desktop { .. } = tx.session.device {
            let bound: bool = sqlx::query_scalar("SELECT lumen_lock_project_chat_task($1,$2)")
                .bind(task)
                .bind(origin)
                .fetch_one(tx.connection())
                .await
                .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
            if !bound {
                return Err(ApiError(StatusCode::FORBIDDEN, crate::task_read::DENIED));
            }
        } else {
            crate::task_read::result(tx, task, origin).await?;
        }
        task
    } else {
        crate::translate::limits(tx, &owner).await?;
        let task = Uuid::new_v4();
        let device = crate::task_read::device(tx);
        sqlx::query("INSERT INTO tasks(id,data_owner,actor_id,title,prompt,kind,target,context_ids,idempotency_key,request_hash,conversation_id,attachments,service_refs,speech_language,persona_choice,tools_enabled,tool_device_id) VALUES($1,$2::text::lumen_data_owner,$3,$4,$5,'assistant','server','[]',$6,$7,$1,$8,'[]','auto','',true,$9)").bind(task).bind(owner.sql()).bind(owner.0).bind(prompt.chars().take(100).collect::<String>()).bind(prompt).bind(key).bind(&hash).bind(SqlJson(attachments)).bind(device).execute(tx.connection()).await?;
        sqlx::query("INSERT INTO outbox(task_id) VALUES($1)")
            .bind(task)
            .execute(tx.connection())
            .await?;
        crate::drive_edit::event(tx, &owner, "task.created", json!({"id":task})).await?;
        crate::task_create::mark(tx, task, start).await?;
        task
    };
    if let Some(code) = code {
        code.bind(tx, task).await?;
    }
    Ok(task)
}
