//! Explicit Code actions keep the to-do, Code revision and private run separate.
use crate::{
    access::{Database, Device, RequestTransaction},
    api::{ApiError, invalid},
    project_collections,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

fn changed() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Die Code-Aktion wurde geändert. Bitte die Verknüpfung prüfen.",
    )
}
#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) struct CodeTask {
    pub entry: Uuid,
    pub revision: i32,
    pub device: Option<(Uuid, i32)>,
    /// Library runs record a changed source as a failed step; linked actions reject the request.
    pub library: bool,
}
impl CodeTask {
    pub(crate) async fn check(
        &self,
        tx: &mut RequestTransaction,
        task: Uuid,
    ) -> Result<bool, ApiError> {
        sqlx::query_scalar("SELECT lumen_lock_code_tool_task($1)")
            .bind(task)
            .fetch_one(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))
    }
    pub(crate) async fn bind(
        &self,
        tx: &mut RequestTransaction,
        task: Uuid,
    ) -> Result<(), ApiError> {
        if let Some((device, revision)) = self.device {
            sqlx::query("SELECT lumen_bind_code_tool_task($1,$2,$3,$4,$5)")
                .bind(task)
                .bind(device)
                .bind(revision)
                .bind(self.entry)
                .bind(self.revision)
                .execute(tx.connection())
                .await
                .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
        } else {
            self.check(tx, task).await?;
        }
        Ok(())
    }
}
#[derive(Clone, Copy)]
pub(crate) struct ActionSource {
    /// The linked project and to-do; `None` for a run started from the Code library.
    pub project: Option<(Uuid, Uuid)>,
    pub proof: CodeTask,
    pub run: Uuid,
    pub revision: i64,
}
impl ActionSource {
    pub(crate) async fn check(&self, tx: &mut RequestTransaction) -> Result<(), ApiError> {
        let row: SqlJson<Value> = if let Some((project, item)) = self.project {
            let (project, todo, _, current) = entry(tx, project, item, false).await?;
            if current != self.proof
                || project["archived"] == true
                || project["role"] == "reader"
                || todo["archived"] == true
            {
                return Err(changed());
            }
            sqlx::query_scalar("SELECT to_jsonb(r) FROM code_block_runs r JOIN project_task_actions a ON a.run_id=r.id AND a.entry_id=r.entry_id WHERE r.id=$1 AND r.entry_id=$2 AND r.revision=$3 AND r.state='running' AND a.item_id=$4 AND a.user_id=lumen_uid() FOR SHARE OF r").bind(self.run).bind(self.proof.entry).bind(self.revision).bind(item).fetch_optional(tx.connection()).await?.ok_or_else(changed)?
        } else {
            crate::code_library::authority(tx).await?;
            let current: Option<(i32, bool)> =
                sqlx::query_as("SELECT revision,archived FROM code_library WHERE id=$1 FOR SHARE")
                    .bind(self.proof.entry)
                    .fetch_optional(tx.connection())
                    .await?;
            if current != Some((self.proof.revision, false)) {
                return Err(crate::code_content::changed());
            }
            sqlx::query_scalar("SELECT to_jsonb(r) FROM code_block_runs r WHERE r.id=$1 AND r.entry_id=$2 AND r.revision=$3 AND r.state='running' AND r.owner_id=lumen_uid() AND NOT r.testing FOR SHARE")
                .bind(self.run).bind(self.proof.entry).bind(self.revision)
                .fetch_optional(tx.connection()).await?.ok_or_else(crate::code_content::changed)?
        };
        if row.0["value"]["event"]["background"] == true {
            tx.originate(&row.0["value"]["event"]["automation_origin"])?;
        }
        crate::code_flow::original(tx, &row.0).await?;
        crate::code_v3::guard(tx, &row.0, &self.proof).await?;
        crate::code_content::Principal {
            device: crate::task_read::device(tx),
            bound: self.proof.device.is_some(),
        }
        .area(tx, "inbox")
        .await
    }
}

async fn entry(
    tx: &mut RequestTransaction,
    project: Uuid,
    id: Uuid,
    write: bool,
) -> Result<(Value, Value, Value, CodeTask), ApiError> {
    if !tx.project_code_access().await? {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Gerätefähigkeit ist nicht freigegeben.",
        ));
    }
    let sql =
        "SELECT to_jsonb(i) FROM project_items i WHERE project_id=$1 AND id=$2 AND kind='manual'";
    let row: SqlJson<Value> = sqlx::query_scalar(sql)
        .bind(project)
        .bind(id)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Projektaufgabe nicht gefunden.",
        ))?;
    let code = row.0["code_entry_id"]
        .as_str()
        .ok_or(ApiError(
            StatusCode::CONFLICT,
            "Bitte zuerst eine Code-Aktion verknüpfen.",
        ))?
        .parse::<Uuid>()
        .map_err(|_| invalid())?;
    let item: SqlJson<Value> = sqlx::query_scalar(if write {
        "SELECT to_jsonb(c) FROM code_library c WHERE id=$1 FOR UPDATE"
    } else {
        "SELECT to_jsonb(c) FROM code_library c WHERE id=$1 FOR SHARE"
    })
    .bind(code)
    .fetch_optional(tx.connection())
    .await?
    .ok_or(ApiError(StatusCode::NOT_FOUND, "Eintrag nicht gefunden."))?;
    let item = item.0;
    if item["archived"] == true
        || !matches!(item["kind"].as_str(), Some("tool" | "automation"))
        || item["revision"] != row.0["code_revision"]
    {
        return Err(changed());
    }
    let collection = if write {
        // Lock all action destinations in order before any source or run row.
        let mut projects = std::collections::BTreeSet::from([project]);
        if let Some(raw) = item["definition"]["flow"].as_str()
            && let Ok(plan) = serde_json::from_str::<Value>(raw)
            && let Some(nodes) = plan["nodes"].as_array()
        {
            for node in nodes {
                if let Ok(config) = crate::code_plan::config(node)
                    && (matches!(node["kind"].as_str(), Some("create_task" | "project_note"))
                        || node["kind"] == "mail_action" && config["action"] == "project"
                        || node["kind"] == "manual" && config["kind"] == "project")
                    && let Some(id) = config["project_id"]
                        .as_str()
                        .and_then(|v| v.parse::<Uuid>().ok())
                {
                    projects.insert(id);
                }
            }
        }
        let mut current = None;
        for id in projects {
            let row = project_collections::editable_or_current(tx, id).await?;
            if id == project {
                current = Some(row);
            }
        }
        current.ok_or_else(invalid)?
    } else {
        project_collections::current(tx, project).await?
    };
    if write && (collection["archived"] == true || collection["role"] == "reader") {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieses Projekt darf keine Aktion starten.",
        ));
    }
    let current: SqlJson<Value> = sqlx::query_scalar(if write {
        "SELECT to_jsonb(i) FROM project_items i WHERE project_id=$1 AND id=$2 AND kind='manual' FOR UPDATE"
    }else{
        "SELECT to_jsonb(i) FROM project_items i WHERE project_id=$1 AND id=$2 AND kind='manual' FOR SHARE"
    })
    .bind(project)
    .bind(id)
    .fetch_optional(tx.connection())
    .await?
    .ok_or_else(changed)?;
    if current.0["code_entry_id"] != row.0["code_entry_id"]
        || current.0["code_revision"] != row.0["code_revision"]
    {
        return Err(changed());
    }
    let device = if let Device::Desktop { id, .. } | Device::Mobile(id) = tx.session.device {
        let revision: i32 = sqlx::query_scalar("SELECT lumen_lock_code_workflow_device($1,NULL)")
            .bind(id)
            .fetch_one(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
        Some((id, revision))
    } else {
        None
    };
    let proof = CodeTask {
        entry: code,
        revision: item["revision"].as_i64().ok_or_else(invalid)? as i32,
        device,
        library: false,
    };
    Ok((collection, current.0, item, proof))
}
pub(crate) async fn preview(
    State(db): State<Database>,
    Path((project, id)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = project_collections::begin(&db, &headers, &Method::GET, &uri).await?;
    let (_, todo, code, proof) = entry(&mut tx, project, id, false).await?;
    if code["definition"]["flow"]
        .as_str()
        .is_some_and(|s| !s.is_empty())
    {
        let preview = crate::code_flow::preview(&mut tx, &code, &proof).await?;
        let typed =
            serde_json::from_str::<Value>(code["definition"]["flow"].as_str().ok_or_else(invalid)?)
                .map_err(|_| invalid())?["version"]
                == 3;
        let input = if typed {
            String::new()
        } else {
            format!(
                "{}\n\n{}",
                todo["title"].as_str().ok_or_else(invalid)?,
                todo["notes"].as_str().ok_or_else(invalid)?
            )
        };
        let value = json!({"title":code["title"],"kind":code["kind"],"labels":preview["labels"],"input":input});
        tx.commit().await?;
        return Ok(Json(value));
    }
    let label = code["definition"]["prompt"]
        .as_str()
        .filter(|s| !s.is_empty())
        .or_else(|| code["description"].as_str().filter(|s| !s.is_empty()))
        .or_else(|| code["title"].as_str())
        .ok_or_else(invalid)?;
    let result = json!({"title":code["title"],"kind":code["kind"],"labels":[label],"input":format!("{}\n\n{}",todo["title"].as_str().ok_or_else(invalid)?,todo["notes"].as_str().ok_or_else(invalid)?)});
    tx.commit().await?;
    Ok(Json(result))
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Start {
    revision: i64,
    request_id: Uuid,
}
async fn remember(
    tx: &mut RequestTransaction,
    project: Uuid,
    id: Uuid,
    entry: Uuid,
    kind: &str,
    run: Uuid,
) -> Result<(), ApiError> {
    sqlx::query("INSERT INTO project_task_actions(item_id,project_id,user_id,entry_id,kind,run_id) VALUES($1,$2,$3,$4,$5,$6) ON CONFLICT(item_id,user_id) DO UPDATE SET entry_id=excluded.entry_id,kind=excluded.kind,run_id=excluded.run_id").bind(id).bind(project).bind(tx.session.id).bind(entry).bind(kind).bind(run).execute(tx.connection()).await?;
    Ok(())
}
pub(crate) async fn start(
    State(db): State<Database>,
    Path((project, id)): Path<(Uuid, Uuid)>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let method = request.method().clone();
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        16000,
        Some(crate::access::Scope::Area("projects")),
        "projects",
    )
    .await?;
    let body: Start = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 1 || body.revision > i64::from(i32::MAX) {
        return Err(invalid());
    }
    let mut tx = project_collections::begin(&db, &headers, &method, &uri).await?;
    let (mut project_row, mut todo, mut code, mut proof) =
        entry(&mut tx, project, id, true).await?;
    if todo["revision"] != body.revision || todo["archived"] == true {
        return Err(changed());
    }
    let mut remote = None;
    if code["kind"] == "automation"
        && code["definition"]["flow"]
            .as_str()
            .is_some_and(|v| !v.is_empty())
    {
        let plan =
            crate::code_plan::parse(code["definition"]["flow"].as_str().ok_or_else(invalid)?)?;
        let source = if plan["version"] == 3 {
            crate::code_plan::config(&plan["nodes"][0])?
        } else {
            Value::Null
        };
        let existing: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM code_block_runs WHERE entry_id=$1 AND idempotency_key=$2)",
        )
        .bind(proof.entry)
        .bind(format!("pt:{id}:{}", body.request_id))
        .fetch_one(tx.connection())
        .await?;
        if !existing
            && matches!(
                source["trigger"]["kind"].as_str(),
                Some("message" | "calendar" | "service")
            )
        {
            let original = (proof.entry, proof.revision, proof.device);
            tx.commit().await?;
            let mut read = project_collections::begin(&db, &headers, &method, &uri).await?;
            let principal = crate::code_content::Principal {
                device: crate::task_read::device(&read),
                bound: proof.device.is_some(),
            };
            let binding =
                crate::code_workflow::event_binding(&mut read, &source, principal).await?;
            read.commit().await?;
            let mut read = project_collections::begin(&db, &headers, &method, &uri).await?;
            let mut value = crate::code_workflow::event_snapshot(
                &db,
                &mut read,
                &source,
                &Value::Null,
                principal,
            )
            .await?;
            value["binding"] = binding;
            read.commit().await?;
            remote = Some(value);
            tx = project_collections::begin(&db, &headers, &method, &uri).await?;
            (project_row, todo, code, proof) = entry(&mut tx, project, id, true).await?;
            if original != (proof.entry, proof.revision, proof.device)
                || todo["revision"] != body.revision
                || todo["archived"] == true
            {
                return Err(changed());
            }
        }
    }
    let result = publish(
        &db,
        &mut tx,
        &body,
        (project_row, todo, code, proof),
        remote.as_ref(),
    )
    .await?;
    tx.commit().await?;
    Ok(Json(result))
}
async fn publish(
    db: &Database,
    tx: &mut RequestTransaction,
    body: &Start,
    loaded: (Value, Value, Value, CodeTask),
    remote: Option<&Value>,
) -> Result<Value, ApiError> {
    let (project_row, todo, code, proof) = loaded;
    let project = project_row["id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    let id = todo["id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    if code["kind"] == "automation"
        && code["definition"]["flow"]
            .as_str()
            .is_some_and(|s| !s.is_empty())
    {
        let input = format!(
            "Projekt: {} ({project})\nAufgabe: {}\n\n{}",
            project_row["title"].as_str().ok_or_else(invalid)?,
            todo["title"].as_str().ok_or_else(invalid)?,
            todo["notes"].as_str().ok_or_else(invalid)?
        );
        let key = format!("pt:{id}:{}", body.request_id);
        let typed =
            serde_json::from_str::<Value>(code["definition"]["flow"].as_str().ok_or_else(invalid)?)
                .map_err(|_| invalid())?["version"]
                == 3;
        let run = crate::code_flow::start(
            db,
            tx,
            &code,
            &proof,
            if typed { "" } else { &input },
            (&key, false),
            (remote, None),
        )
        .await?;
        remember(
            tx,
            project,
            id,
            proof.entry,
            "flow",
            run["id"]
                .as_str()
                .and_then(|v| v.parse().ok())
                .ok_or_else(invalid)?,
        )
        .await?;
        return Ok(json!({"kind":"flow","run":run}));
    }
    if code["kind"] != "tool" {
        return Err(invalid());
    }
    let goal = code["definition"]["prompt"]
        .as_str()
        .filter(|s| !s.trim().is_empty())
        .ok_or_else(invalid)?;
    let prompt = format!(
        "{goal}\n\nEingabe für diesen Durchlauf:\nProjekt: {} ({project})\nAufgabe: {}\n\n{}",
        project_row["title"].as_str().ok_or_else(invalid)?,
        todo["title"].as_str().ok_or_else(invalid)?,
        todo["notes"].as_str().ok_or_else(invalid)?
    );
    if prompt.chars().count() > 20000 || prompt.contains('\0') {
        return Err(invalid());
    }
    let key = format!(
        "code:{}:{}",
        proof.entry,
        Uuid::new_v5(&id, body.request_id.to_string().as_bytes())
    );
    let task = crate::task_create::queue(
        tx,
        &prompt,
        todo["title"].as_str(),
        &[],
        &json!([]),
        &key,
        db.origin(),
        Some(&proof),
        crate::task_create::Start::Person,
    )
    .await?;
    // The server put the text together from the tool and the to-do: none of it counts as her words.
    crate::outflow::stated(tx, task, json!({"words":""})).await?;
    sqlx::query("UPDATE code_library SET last_used=now(),last_task=$1 WHERE id=$2")
        .bind(task)
        .bind(proof.entry)
        .execute(tx.connection())
        .await?;
    remember(tx, project, id, proof.entry, "task", task).await?;
    let run: SqlJson<Value> =
        sqlx::query_scalar("SELECT to_jsonb(t)-'photo_background' FROM tasks t WHERE id=$1")
            .bind(task)
            .fetch_one(tx.connection())
            .await?;
    let result = json!({"kind":"task","run":crate::file_read::public(run.0)});
    Ok(result)
}
pub(crate) async fn result(
    State(db): State<Database>,
    Path((project, id)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = project_collections::begin(&db, &headers, &Method::GET, &uri).await?;
    let result = result_value(&db, &mut tx, project, id).await?;
    tx.commit().await?;
    Ok(Json(result))
}
pub(crate) async fn result_value(
    db: &Database,
    tx: &mut RequestTransaction,
    project: Uuid,
    id: Uuid,
) -> Result<Value, ApiError> {
    let (_, _, _, proof) = entry(tx, project, id, false).await?;
    let saved:Option<(Uuid,String)>=sqlx::query_as("SELECT run_id,kind FROM project_task_actions WHERE item_id=$1 AND user_id=lumen_uid() AND entry_id=$2").bind(id).bind(proof.entry).fetch_optional(tx.connection()).await?;
    let (task, kind) = saved.ok_or(ApiError(
        StatusCode::NOT_FOUND,
        "Kein eigener Durchlauf zugeordnet.",
    ))?;
    if kind == "flow" {
        let run: SqlJson<Value> = sqlx::query_scalar(
            "SELECT to_jsonb(r) FROM code_block_runs r WHERE id=$1 AND entry_id=$2",
        )
        .bind(task)
        .bind(proof.entry)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Durchlauf nicht gefunden."))?;
        let run = crate::code_flow::public(db, tx, run.0).await?;
        return Ok(json!({"kind":"flow","run":run}));
    }
    proof.check(tx, task).await?;
    let bound = if matches!(tx.session.device, Device::Desktop { .. }) {
        false
    } else {
        crate::task_read::text(tx, task, db.origin()).await?
    };
    let run = crate::task_read::public_row(tx, task, bound).await?;
    Ok(json!({"kind":"task","run":run}))
}

pub(crate) async fn start_value(
    db: &Database,
    tx: &mut RequestTransaction,
    project: Uuid,
    id: Uuid,
    revision: i64,
    operation: Uuid,
) -> Result<Value, ApiError> {
    if !(1..=i64::from(i32::MAX)).contains(&revision) {
        return Err(invalid());
    }
    if !tx.project_code_access().await? {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Gerätefähigkeit ist nicht freigegeben.",
        ));
    }
    project_collections::current(tx, project).await?;
    let code:SqlJson<Value>=sqlx::query_scalar("SELECT to_jsonb(c) FROM code_library c JOIN project_items i ON i.code_entry_id=c.id AND i.code_revision=c.revision WHERE i.project_id=$1 AND i.id=$2 AND i.kind='manual' AND NOT i.archived AND NOT c.archived").bind(project).bind(id).fetch_optional(tx.connection()).await?.ok_or_else(changed)?;
    let old: bool = sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM code_block_runs WHERE entry_id=$1 AND idempotency_key=$2)",
    )
    .bind(
        code.0["id"]
            .as_str()
            .and_then(|v| v.parse::<Uuid>().ok())
            .ok_or_else(invalid)?,
    )
    .bind(format!("pt:{id}:{operation}"))
    .fetch_one(tx.connection())
    .await?;
    let mut remote = None;
    if !old
        && code.0["kind"] == "automation"
        && code.0["definition"]["flow"]
            .as_str()
            .is_some_and(|v| !v.is_empty())
    {
        let plan =
            crate::code_plan::parse(code.0["definition"]["flow"].as_str().ok_or_else(invalid)?)?;
        if plan["version"] == 3 {
            let source = crate::code_plan::config(&plan["nodes"][0])?;
            if matches!(
                source["trigger"]["kind"].as_str(),
                Some("message" | "calendar" | "service")
            ) {
                let principal = crate::code_content::Principal {
                    device: crate::task_read::device(tx),
                    bound: matches!(
                        tx.session.device,
                        Device::Desktop { .. } | Device::Mobile(_)
                    ),
                };
                let binding = crate::code_workflow::event_binding(tx, &source, principal).await?;
                let mut value =
                    crate::code_workflow::event_snapshot(db, tx, &source, &Value::Null, principal)
                        .await?;
                value["binding"] = binding;
                remote = Some(value);
            }
        }
    }
    let loaded = entry(tx, project, id, true).await?;
    if loaded.1["revision"] != revision
        || loaded.1["archived"] == true
        || loaded.2["id"] != code.0["id"]
        || loaded.2["revision"] != code.0["revision"]
    {
        return Err(changed());
    }
    publish(
        db,
        tx,
        &Start {
            revision,
            request_id: operation,
        },
        loaded,
        remote.as_ref(),
    )
    .await
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Advance {
    revision: i64,
    action: String,
}
pub(crate) async fn advance(
    State(db): State<Database>,
    Path((project, id)): Path<(Uuid, Uuid)>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let method = request.method().clone();
    let (headers, value, _slot) = crate::notes::input(
        &db,
        request,
        16000,
        Some(crate::access::Scope::Area("projects")),
        "projects",
    )
    .await?;
    let body: Advance = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 1
        || !matches!(
            body.action.as_str(),
            "next" | "pause" | "resume" | "approve" | "cancel"
        )
    {
        return Err(invalid());
    }
    crate::telemetry::owned_request(async move {
        let _slot = _slot;
        let mut tx = project_collections::begin(&db, &headers, &method, &uri).await?;
        let (collection, todo, _, mut proof) =
            entry(&mut tx, project, id, body.action != "cancel").await?;
        if body.action != "cancel"
            && (collection["archived"] == true
                || collection["role"] == "reader"
                || todo["archived"] == true)
        {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Diese Projektaufgabe darf keinen Ablauf fortsetzen.",
            ));
        }
        let mut run = flow(&mut tx, id, proof.entry).await?;
        if body.action != "cancel" {
            crate::code_flow::original(&mut tx, &run).await?;
        }
        // Recover the confirmed provider result before validating a message moved by this step.
        if body.action == "next" && run["state"] == "running" {
            let node = run["value"]["plan"]["nodes"]
                [run["cursor"].as_u64().ok_or_else(invalid)? as usize]
                .clone();
            if let Some(request) = crate::code_mail::request(&mut tx, &run, &node).await?
                && let Some(receipt) = crate::mail_actions::cached(&mut tx, &request).await?
                && receipt["state"] == "accepted"
            {
                crate::code_mail::reconcile(&mut run, &node, &receipt)?;
            }
        }
        if !run["value"]["remote_proof"].is_null() && body.action != "cancel" {
            let before = (
                run["id"].clone(),
                run["revision"].clone(),
                proof.entry,
                proof.revision,
                proof.device,
            );
            let source = crate::code_plan::config(&run["value"]["plan"]["nodes"][0])?;
            let remote_proof = run["value"]["remote_proof"].clone();
            tx.commit().await?;
            let mut read = project_collections::begin(&db, &headers, &method, &uri).await?;
            let principal = crate::code_content::Principal {
                device: crate::task_read::device(&read),
                bound: proof.device.is_some(),
            };
            let current = crate::code_workflow::event_snapshot(
                &db,
                &mut read,
                &source,
                &remote_proof,
                principal,
            )
            .await?;
            read.commit().await?;
            if current["proof"] != remote_proof {
                return Err(changed());
            }
            tx = project_collections::begin(&db, &headers, &method, &uri).await?;
            let (_, _, _, current) = entry(&mut tx, project, id, body.action != "cancel").await?;
            proof = current;
            run = flow(&mut tx, id, proof.entry).await?;
            if before
                != (
                    run["id"].clone(),
                    run["revision"].clone(),
                    proof.entry,
                    proof.revision,
                    proof.device,
                )
            {
                return Err(changed());
            }
        }
        let mut prepared = None;
        if body.action == "next" && run["state"] == "running" {
            let node = run["value"]["plan"]["nodes"]
                [run["cursor"].as_u64().ok_or_else(invalid)? as usize]
                .clone();
            if let Some(request) = crate::code_mail::request(&mut tx, &run, &node).await? {
                if run["revision"] != body.revision {
                    return Err(changed());
                }
                crate::code_v3::guard(&mut tx, &run, &proof).await?;
                let run_id = run["id"]
                    .as_str()
                    .and_then(|v| v.parse::<Uuid>().ok())
                    .ok_or_else(invalid)?;
                let source = ActionSource {
                    project: Some((project, id)),
                    proof,
                    run: run_id,
                    revision: body.revision,
                };
                tx.commit().await?;
                let result = crate::mail_actions::perform(
                    &db,
                    crate::mail_folders::Principal::Code(&headers, source),
                    request,
                )
                .await;
                tx = project_collections::begin(&db, &headers, &method, &uri).await?;
                let (_, _, _, current) = entry(&mut tx, project, id, true).await?;
                proof = current;
                run = flow(&mut tx, id, proof.entry).await?;
                if result.as_ref().is_ok_and(|v| v["state"] == "sending") {
                    let public = crate::code_flow::public(&db, &mut tx, run).await?;
                    tx.commit().await?;
                    return Ok(Json(json!({"kind":"flow","run":public})));
                }
                prepared = Some((run_id, result.map(|receipt| json!({"mail_action":receipt}))));
            }
        }

        if body.action == "next" && run["state"] == "running" {
            let node = run["value"]["plan"]["nodes"]
                [run["cursor"].as_u64().ok_or_else(invalid)? as usize]
                .clone();
            if node["kind"] == "mail_action"
                && crate::code_plan::config(&node)?["action"] == "attachments"
            {
                if run["revision"] != body.revision {
                    return Err(changed());
                }
                crate::code_v3::guard(&mut tx, &run, &proof).await?;
                let run_id = run["id"]
                    .as_str()
                    .and_then(|v| v.parse::<Uuid>().ok())
                    .ok_or_else(invalid)?;
                let source = ActionSource {
                    project: Some((project, id)),
                    proof,
                    run: run_id,
                    revision: body.revision,
                };
                let message = run["value"]["remote_proof"]["message_id"]
                    .as_str()
                    .and_then(|v| v.parse::<Uuid>().ok())
                    .ok_or_else(invalid)?;
                let token = crate::code_flow::token(&run, &node)?;
                tx.commit().await?;
                let result = crate::mail_copy::all(
                    &db,
                    crate::mail_folders::Principal::Code(&headers, source),
                    message,
                    token,
                )
                .await;
                tx = project_collections::begin(&db, &headers, &method, &uri).await?;
                let (_, _, _, current) = entry(&mut tx, project, id, true).await?;
                proof = current;
                run = flow(&mut tx, id, proof.entry).await?;
                prepared = Some((run_id, result));
            }
        }
        let reference = if body.action == "next" && run["state"] == "running" {
            let node = &run["value"]["plan"]["nodes"]
                [run["cursor"].as_u64().ok_or_else(invalid)? as usize];
            if node["kind"] == "read_file" {
                Some(crate::code_plan::config(node)?)
            } else if node["kind"] == "manual" && run["value"]["plan"]["version"] == 3 {
                let source = crate::code_plan::config(node)?;
                if source.get("blocks").is_some() {
                    Some(json!({"blocks":source}))
                } else {
                    (source["kind"] == "file").then(|| source["ref"].clone())
                }
            } else {
                None
            }
        } else {
            None
        };
        if let Some(reference) = reference {
            if run["revision"] != body.revision {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Durchlauf inzwischen geändert. Bitte neu laden.",
                ));
            }
            if run["value"]["plan"]["version"] == 3 {
                crate::code_v3::guard(&mut tx, &run, &proof).await?;
            } else {
                crate::code_plan::labels(&mut tx, &run["value"]["plan"], &proof).await?;
            }
            let read = if let Some(source) = reference.get("blocks") {
                crate::code_context::read(
                    &db,
                    tx,
                    &crate::project_source::projects(&db, &headers, &method, &uri),
                    &run["value"]["contents"],
                    source,
                )
                .await
                .map(|(tx, value)| (tx, json!({"contents":value})))
            } else {
                let source = crate::project_source::Source {
                    id: reference["id"]
                        .as_str()
                        .and_then(|v| v.parse().ok())
                        .ok_or_else(invalid)?,
                    kind: reference["kind"].as_str().ok_or_else(invalid)?.into(),
                    revision: reference["revision"].clone(),
                };
                crate::project_source::content(
                    &db,
                    tx,
                    &crate::project_source::projects(&db, &headers, &method, &uri),
                    None,
                    &source,
                    false,
                )
                .await
            };
            let value = match read {
                Ok((done, value)) => {
                    done.commit().await?;
                    Ok(value)
                }
                Err(crate::document_source::Error::Access(error)) => Err(error),
                Err(crate::document_source::Error::Decoder(code)) => Err(ApiError(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    crate::document_read::detail(code),
                )),
            };
            prepared = Some((
                run["id"]
                    .as_str()
                    .and_then(|v| v.parse().ok())
                    .ok_or_else(invalid)?,
                value,
            ));
            tx = project_collections::begin(&db, &headers, &method, &uri).await?;
            let (_, _, _, current) = entry(&mut tx, project, id, true).await?;
            proof = current;
            run = flow(&mut tx, id, proof.entry).await?;
        }
        let run = crate::code_flow::advance(
            &db,
            &mut tx,
            run,
            &proof,
            body.revision,
            &body.action,
            prepared,
        )
        .await?;
        tx.commit().await?;
        Ok(Json(json!({"kind":"flow","run":run})))
    })
    .await
}

async fn flow(tx: &mut RequestTransaction, item: Uuid, entry: Uuid) -> Result<Value, ApiError> {
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(r) FROM code_block_runs r JOIN project_task_actions a ON a.run_id=r.id AND a.entry_id=r.entry_id WHERE a.item_id=$1 AND a.user_id=lumen_uid() AND a.entry_id=$2 AND a.kind='flow' FOR UPDATE OF r").bind(item).bind(entry).fetch_optional(tx.connection()).await?;
    Ok(row
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Kein eigener Ablauf zugeordnet.",
        ))?
        .0)
}
