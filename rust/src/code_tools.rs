//! Code tools of the assistant and of paired MCP callers. Automations go through the native
//! Code routes as the caller's own signed request, so every check, text and receipt of the
//! Code owner applies unchanged. Local admission checks also run before asking.
use crate::{
    access::{Database, Device, ToolCall},
    api::{ApiError, invalid},
};
use axum::{
    body::Body,
    http::{Method, Request, StatusCode},
};
use serde::Deserialize;
use serde_json::{Value, json};
use tower_service::Service;
use uuid::Uuid;

const DOWN: &str = "Die native Code-Verwaltung ist vorübergehend nicht erreichbar.";
const FAILED: &str = "Die native Code-Verwaltung ist fehlgeschlagen.";

/// The caller of the signed Code route: its account, device and delegated Code grant.
struct Caller {
    actor: Uuid,
    device: Option<Uuid>,
    revision: Option<i32>,
    /// Whether the run that writes a flow has read what others wrote (`code_writes::mark_foreign`).
    foreign: bool,
}

impl Caller {
    /// A tool delegated from a bound Code task carries its locked grant revision.
    async fn of(call: &mut ToolCall) -> Result<Self, ApiError> {
        let actor = call.request.session.id;
        let device = match call.request.session.device {
            Device::Paired(device) | Device::Mobile(device) => Some(device),
            _ => None,
        };
        let mut revision = None;
        if let (Some(task), Some(device)) = (call.task_id(), device) {
            let bound: bool = sqlx::query_scalar("SELECT lumen_lock_code_tool_task($1)")
                .bind(task)
                .fetch_one(call.request.connection())
                .await
                .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
            if bound {
                revision = Some(
                    sqlx::query_scalar("SELECT lumen_lock_code_workflow_device($1,NULL)")
                        .bind(device)
                        .fetch_one(call.request.connection())
                        .await
                        .map_err(|e| {
                            crate::task_read::policy(
                                e,
                                "Die ursprüngliche Code-Gerätefreigabe ist nicht mehr gültig.",
                            )
                        })?,
                );
            }
        }
        let foreign =
            call.name == "lumen_code_prepare" && crate::routines::writes_foreign(call).await?;
        Ok(Self {
            actor,
            device,
            revision,
            foreign,
        })
    }

    async fn route(
        &self,
        db: &Database,
        method: Method,
        path: &str,
        query: &str,
        body: Option<Value>,
        entry: Option<Uuid>,
    ) -> Result<Value, ApiError> {
        let ticket =
            crate::service_config::encrypt(&json!({"purpose":"code-tool","actor":self.actor,
            "device":self.device,"method":method.as_str(),"path":path,"entry":entry,
            "revision":self.revision,"runtime":null,"foreign":self.foreign}))?;
        let uri = if query.is_empty() {
            path.to_owned()
        } else {
            format!("{path}?{query}")
        };
        let mut request = Request::builder()
            .method(method)
            .uri(uri)
            .header("x-lumen-code-tool", ticket);
        let body = match body {
            Some(body) => {
                request = request.header("content-type", "application/json");
                Body::from(body.to_string())
            }
            None => Body::empty(),
        };
        let request = request.body(body).map_err(|_| invalid())?;
        let unavailable = || ApiError(StatusCode::SERVICE_UNAVAILABLE, DOWN);
        let response = crate::api::router(db.clone())
            .call(request)
            .await
            .map_err(|_| unavailable())?;
        let status = response.status();
        // Our own route's answer: it may hold a whole order with what was made of it.
        let bytes = axum::body::to_bytes(response.into_body(), usize::MAX)
            .await
            .map_err(|_| unavailable())?;
        let value: Value = serde_json::from_slice(&bytes).map_err(|_| unavailable())?;
        if status != StatusCode::OK {
            let status = if status.is_client_error() || status.is_server_error() {
                status
            } else {
                StatusCode::SERVICE_UNAVAILABLE
            };
            let detail = value["detail"]
                .as_str()
                .filter(|d| d.chars().count() <= 500);
            return Err(crate::api::carried(status, detail.unwrap_or(""), FAILED));
        }
        Ok(value)
    }

    async fn entry(&self, db: &Database, id: Uuid) -> Result<Value, ApiError> {
        let item = self
            .route(
                db,
                Method::GET,
                &format!("/api/code-library/{id}"),
                "",
                None,
                None,
            )
            .await?;
        available(item)
    }

    async fn typed(&self, db: &Database, id: Uuid) -> Result<Value, ApiError> {
        let item = self.entry(db, id).await?;
        typed(item)
    }
}

fn available(item: Value) -> Result<Value, ApiError> {
    if item["archived"] == true || item["kind"] != "automation" {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Bitte eine verfügbare Automation auswählen.",
        ));
    }
    Ok(item)
}

fn typed(item: Value) -> Result<Value, ApiError> {
    if version(&item) != Some(3) {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Diesen bestehenden Ablauf im Lumen-Editor verwenden. Neue Werkzeuge unterstützen Version drei.",
        ));
    }
    Ok(item)
}

fn version(item: &Value) -> Option<i64> {
    serde_json::from_str::<Value>(item["definition"]["flow"].as_str()?).ok()?["version"].as_i64()
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Args {
    #[serde(default)]
    query: String,
    #[serde(default)]
    offset: i64,
    entry_id: Option<Uuid>,
    run_id: Option<Uuid>,
    revision: Option<i64>,
    trigger_revision: Option<i64>,
    title: Option<String>,
    plan: Option<String>,
    testing: Option<bool>,
    enabled: Option<bool>,
    action: Option<String>,
}

struct Change {
    caller: Caller,
    method: Method,
    path: String,
    body: Value,
}

async fn prepare(
    db: &Database,
    call: &mut ToolCall,
    operation: Option<Uuid>,
) -> Result<Change, ApiError> {
    use crate::code_block_runs as runs;
    call.workflow(db).await?;
    // The signed route takes her phone for a paired program (`code_library::tool`): what the app asks of the phone is asked here.
    if matches!(call.request.session.device, Device::Mobile(_)) {
        crate::code_library::authority(&mut call.request).await?;
    }
    let args: Args = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let caller = Caller::of(call).await?;
    let entry = || args.entry_id.ok_or_else(invalid);
    let revision = || args.revision.filter(|r| *r >= 1).ok_or_else(invalid);
    let tx = &mut call.request;
    let (method, path, body) = match call.name.as_str() {
        "lumen_code_start" => {
            let id = entry()?;
            let receipt = operation.ok_or_else(invalid)?;
            let item = typed(available(crate::code_library::entry(tx, id).await?)?)?;
            let body = json!({"revision":revision()?,"testing":args.testing.unwrap_or(true),
                "idempotency_key":format!("tool:{receipt}")});
            let start = serde_json::from_value(body.clone()).map_err(|_| invalid())?;
            runs::maintained()?;
            if runs::replay(tx, id, &start).await?.is_none() {
                runs::admitted(&item, &start)?;
                crate::code_flow::room(tx).await?;
            }
            (
                Method::POST,
                format!("/api/code-library/{id}/block-runs"),
                body,
            )
        }
        "lumen_code_control" => {
            let (Some(id), Some(run), Some(at), Some(action @ ("pause" | "resume" | "cancel"))) = (
                args.entry_id,
                args.run_id,
                args.revision,
                args.action.as_deref(),
            ) else {
                return Err(ApiError(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    "Ein Lauf einer Automation braucht entry_id, run_id, revision und als action pause, resume oder cancel. Ein Auftrag braucht task und cancel, ein früherer Schritt step und undo.",
                ));
            };
            revision()?;
            let item = typed(available(crate::code_library::entry(tx, id).await?)?)?;
            if action == "resume" {
                runs::maintained()?;
            }
            let selected = runs::selected_run(tx, id, run).await?;
            runs::check_transition(tx, &item, &selected, at, action).await?;
            (
                Method::POST,
                format!("/api/code-library/{id}/block-runs/{run}"),
                json!({"revision":at,"action":action}),
            )
        }
        "lumen_code_activation" => {
            let id = entry()?;
            let revision = revision()?;
            let trigger = args
                .trigger_revision
                .filter(|r| *r >= 1)
                .ok_or_else(invalid)?;
            let enabled = args.enabled.ok_or_else(invalid)?;
            if enabled {
                runs::maintained()?;
            }
            crate::code_block_triggers::selection(tx, id, revision, trigger, enabled).await?;
            (
                Method::PATCH,
                format!("/api/code-library/{id}/block-trigger"),
                json!({"revision":revision,"trigger_revision":trigger,"enabled":enabled}),
            )
        }
        _ => return Err(invalid()),
    };
    Ok(Change {
        caller,
        method,
        path,
        body,
    })
}

// Only the owner may release the transaction and enter the signed router.
// The route proves authority and checks current revisions again.
pub(crate) async fn change(
    db: &Database,
    call: ToolCall,
    operation: Option<Uuid>,
) -> Result<Value, ApiError> {
    crate::acts::staged(
        db,
        call,
        operation,
        |db, call| Box::pin(prepare(db, call, operation)),
        |call, change| async move {
            call.release().await?;
            change
                .caller
                .route(db, change.method, &change.path, "", Some(change.body), None)
                .await
        },
    )
    .await
}

pub(crate) async fn execute(
    db: &Database,
    mut call: ToolCall,
    operation: Option<Uuid>,
) -> Result<Value, ApiError> {
    call.workflow(db).await?;
    let args: Args = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let caller = Caller::of(&mut call).await?;
    let name = call.name.clone();
    // The Code owner proves the caller again in its own transaction; none stays open here.
    if name == "lumen_code_list" {
        if args.query.chars().count() > 200 || !(0..=5000).contains(&args.offset) {
            return Err(invalid());
        }
        let catalog = crate::code_library::capabilities_text(&mut call.request).await?;
        call.release().await?;
        let query = form_urlencoded::Serializer::new(String::new())
            .append_pair("query", &args.query)
            .append_pair("kind", "automation")
            .append_pair("offset", &args.offset.to_string())
            .finish();
        let mut listing = caller
            .route(db, Method::GET, "/api/code-library", &query, None, None)
            .await?;
        listing["capabilities"] = serde_json::from_str(&catalog).map_err(|_| invalid())?;
        return Ok(listing);
    }
    call.release().await?;
    let entry = || args.entry_id.ok_or_else(invalid);
    let revision = || args.revision.filter(|r| *r >= 1).ok_or_else(invalid);
    match name.as_str() {
        "lumen_code_read" => {
            let id = entry()?;
            let mut item = caller.entry(db, id).await?;
            let base = format!("/api/code-library/{id}");
            let history = caller
                .route(
                    db,
                    Method::GET,
                    &format!("{base}/block-runs"),
                    "",
                    None,
                    None,
                )
                .await?;
            let runs: Vec<Value> = history
                .as_array()
                .map(|runs| runs.iter().map(run).collect())
                .unwrap_or_default();
            if version(&item) == Some(3) {
                item["trigger"] = caller
                    .route(
                        db,
                        Method::GET,
                        &format!("{base}/block-trigger"),
                        "",
                        None,
                        None,
                    )
                    .await?;
            }
            item["url"] = json!(format!("/?app=code&entry={id}"));
            item["runs"] = json!(runs);
            Ok(item)
        }
        "lumen_code_prepare" => {
            let title = args.title.clone().ok_or_else(invalid)?;
            let plan = args.plan.clone().ok_or_else(invalid)?;
            let receipt = operation.ok_or_else(invalid)?;
            if crate::code_plan::parse(&plan)
                .ok()
                .map(|p| p["version"] == 3)
                != Some(true)
            {
                return Err(ApiError(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    "Bitte einen gültigen neuen Bausteinplan verwenden.",
                ));
            }
            let Some(id) = args.entry_id else {
                let draft = Uuid::new_v5(&caller.actor, format!("code-draft:{receipt}").as_bytes());
                let body = json!({"kind":"automation","title":title,"definition":{"flow":plan}});
                return caller
                    .route(
                        db,
                        Method::POST,
                        "/api/code-library",
                        "",
                        Some(body),
                        Some(draft),
                    )
                    .await;
            };
            let old = caller.typed(db, id).await?;
            let mut definition = old["definition"].clone();
            definition["flow"] = json!(plan);
            let body = json!({"kind":old["kind"],"description":old["description"],"definition":definition,
                "project_id":old["project_id"],"favorite":old["favorite"],"archived":old["archived"],
                "title":title,"revision":args.revision,"event_settings_version":1});
            let mut result = caller
                .route(
                    db,
                    Method::PUT,
                    &format!("/api/code-library/{id}"),
                    "",
                    Some(body),
                    None,
                )
                .await?;
            result["previous_revision"] = json!(args.revision);
            Ok(result)
        }
        "lumen_code_preview" => {
            let id = entry()?;
            caller.typed(db, id).await?;
            let body = json!({ "revision": revision()? });
            let path = format!("/api/code-library/{id}/block-preview");
            caller
                .route(db, Method::POST, &path, "", Some(body), None)
                .await
        }
        _ => Err(invalid()),
    }
}

/// One run of the read tool: its position and the bounded errors of failed steps.
fn run(run: &Value) -> Value {
    let errors: Vec<Value> = run["value"]["plan"]["nodes"]
        .as_array()
        .zip(run["value"]["steps"].as_array())
        .map(|(nodes, steps)| {
            nodes
                .iter()
                .zip(steps)
                .filter(|(_, step)| step["state"] == "failed")
                .map(|(node, step)| {
                    let error: String = step["error"]
                        .as_str()
                        .unwrap_or("")
                        .chars()
                        .take(240)
                        .collect();
                    json!({"node_id":node["id"],"error":error})
                })
                .collect()
        })
        .unwrap_or_default();
    json!({"id":run["id"],"revision":run["revision"],"entry_revision":run["entry_revision"],
        "state":run["state"],"cursor":run["cursor"],"testing":run["testing"],"errors":errors})
}

/// The project folder that is the computer of a task, for `own_computer`: set in a Code turn, `None` in
/// every other task. A turn that only plans runs and writes nothing there.
pub(crate) async fn folder(call: &mut ToolCall, task: Uuid) -> Result<Option<Value>, ApiError> {
    let coding: bool =
        sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM code_native_turns WHERE task_id=$1)")
            .bind(task)
            .fetch_one(call.request.connection())
            .await?;
    if !coding {
        return Ok(None);
    }
    let (entry, planning) = turn(call).await?;
    if planning {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Beim Planen führt Lumen im Projektordner nichts aus.",
        ));
    }
    let head = crate::code_preview::head(&mut call.request, entry).await?;
    Ok(Some(json!({"entry":entry,"head":head})))
}

/// The live Code turn a project tool belongs to: its entry and whether it only plans.
async fn turn(call: &mut ToolCall) -> Result<(Uuid, bool), ApiError> {
    const NONE: ApiError = ApiError(StatusCode::FORBIDDEN, "Kein aktiver Code-Auftrag.");
    let task = call.task_id().ok_or(NONE)?;
    let valid: bool = sqlx::query_scalar("SELECT lumen_lock_code_native_turn($1,true)")
        .bind(task)
        .fetch_one(call.request.connection())
        .await
        .map_err(|e| {
            crate::task_read::policy(e, "Die Code-Auftragsfreigabe wurde geändert oder entzogen.")
        })?;
    if !valid {
        return Err(NONE);
    }
    let (entry, mode): (Uuid, String) =
        sqlx::query_as("SELECT entry_id,mode FROM code_native_turns WHERE task_id=$1")
            .bind(task)
            .fetch_optional(call.request.connection())
            .await?
            .ok_or(NONE)?;
    let project: Option<Option<Uuid>> = sqlx::query_scalar(
        "SELECT project_id FROM code_library WHERE id=$1 AND NOT archived AND kind='code' FOR SHARE",
    )
    .bind(entry)
    .fetch_optional(call.request.connection())
    .await?;
    // The visible project association is kept through the actual Code transaction.
    if let Some(project) = project.ok_or(NONE)? {
        crate::project_collections::current(&mut call.request, project).await?;
    }
    Ok((entry, mode == "plan"))
}

/// A relative path inside the project, as the repository itself would accept it.
fn relative(value: &str) -> Result<(), ApiError> {
    if value.is_empty() || value.contains('\0') {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Bitte einen relativen Projektpfad angeben.",
        ));
    }
    let parts: Vec<&str> = value.split('/').collect();
    if value.starts_with('/') || parts.iter().any(|p| matches!(*p, "" | "." | "..")) {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Der Pfad liegt außerhalb des Projekts.",
        ));
    }
    Ok(())
}

/// `lumen_code_ports|git|result`: the project runtime of the task's own Code turn.
pub(crate) async fn project(
    db: &Database,
    mut call: ToolCall,
    operation: Option<Uuid>,
    proof: &[u8],
) -> Result<Value, ApiError> {
    call.workflow(db).await?;
    let (entry, planning) = turn(&mut call).await?;
    let a = call.arguments.clone();
    let text = |key: &str| a[key].as_str().unwrap_or("").to_owned();
    if planning {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Planen liest nur Projektdateien und ausgewählte Lumen-Materialien.",
        ));
    }
    let (method, path, body) = match call.name.as_str() {
        "lumen_code_result" => {
            let (kind, path) = (text("kind"), text("path"));
            if kind != "app" || path != "." {
                relative(&path)?;
            }
            call.finish().await?;
            return Ok(
                json!({"status":"review_required","kind":kind,"title":a["title"],"path":path,
                "result_id":operation.ok_or_else(invalid)?.to_string()}),
            );
        }
        "lumen_code_ports" => (
            Method::POST,
            "ports".to_owned(),
            Some(json!({"names":a.get("names").cloned().unwrap_or(json!([])),
                "connect":a.get("connect").cloned().unwrap_or(json!([]))})),
        ),
        "lumen_code_git" => (Method::POST, "git".to_owned(), Some(a.clone())),
        _ => return Err(invalid()),
    };
    let owner = call.request.session.id;
    let head = crate::code_preview::head(&mut call.request, entry).await?;
    // The runtime works without any task or project lock; the turn is proven again after.
    call.release().await?;
    let result = crate::code_runtime::tool(owner, entry, &head, method, &path, body).await?;
    let (mut again, _) = crate::tool::authorize(db, proof).await?;
    if turn(&mut again).await?.0 != entry {
        return Err(crate::access::Error::Scope.into());
    }
    again.finish().await?;
    Ok(result)
}
