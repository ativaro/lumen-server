//! Code library writes: create, import, save from a task and edit with routine and trigger owners.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    code_library::{Route, begin, entry, identity, lock_entries},
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Map, Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

fn rejected(detail: &'static str) -> ApiError {
    ApiError(StatusCode::UNPROCESSABLE_ENTITY, detail)
}
fn conflict(detail: &'static str) -> ApiError {
    ApiError(StatusCode::CONFLICT, detail)
}
fn chars(text: &str) -> usize {
    text.chars().count()
}
fn truthy(definition: &Map<String, Value>, key: &str) -> Option<String> {
    definition
        .get(key)
        .and_then(Value::as_str)
        .filter(|v| !v.is_empty())
        .map(str::to_owned)
}
/// `json.loads(flow).get('version')`, the separation between routines and block plans.
fn version(flow: &str) -> Result<Value, ApiError> {
    let plan: Value = serde_json::from_str(flow).map_err(|_| invalid())?;
    Ok(plan.get("version").cloned().unwrap_or(Value::Null))
}
fn blocks(version: &Value) -> bool {
    matches!(version.as_i64(), Some(2 | 3))
}

/// A validated definition, exactly as `code_library_contract.definition` returns it.
#[derive(Clone)]
struct Entry {
    kind: String,
    title: String,
    description: String,
    definition: Map<String, Value>,
    project_id: Option<Uuid>,
}

const LIMITS: [(&str, usize); 13] = [
    ("prompt", 20000),
    ("workflow_id", 80),
    ("routine_id", 80),
    ("source_task", 80),
    ("draft_prompt", 20000),
    ("flow", 30000),
    ("tool_spec", 20000),
    ("editor", 20),
    ("assistant_policy", 20),
    ("code_entry", 36),
    ("code_revision", 10),
    ("code_sha256", 64),
    ("runtime", 6),
];

fn uuid_text(value: &str) -> bool {
    Uuid::parse_str(value).is_ok()
}

/// Shared definition contract; texts are only shown for template imports.
fn definition(
    kind: &Value,
    title: &Value,
    description: &Value,
    value: &Map<String, Value>,
) -> Result<Entry, &'static str> {
    let kind = kind
        .as_str()
        .filter(|k| matches!(*k, "app" | "tool" | "automation" | "code"))
        .ok_or("Unbekannte Eintragsart.")?;
    let title = title
        .as_str()
        .filter(|t| !t.trim().is_empty() && chars(t) <= 160 && !t.contains('\0'))
        .ok_or("Ein Name mit höchstens 160 Zeichen ist erforderlich.")?;
    let description = description
        .as_str()
        .filter(|d| chars(d) <= 2000 && !d.contains('\0'))
        .ok_or("Beschreibung: höchstens 2000 Zeichen.")?;
    let invalid_field = |key: &str| {
        if key == "prompt" {
            "Ungültiges Definitionsfeld: prompt"
        } else {
            "Ungültiges Definitionsfeld."
        }
    };
    let mut value = value.clone();
    for (key, text) in &value {
        let limit = LIMITS
            .iter()
            .find(|(k, _)| k == key)
            .ok_or("Ungültige Werkzeugdefinition.")?
            .1;
        let unbounded = kind == "code" && matches!(key.as_str(), "prompt" | "draft_prompt");
        let text = text.as_str().ok_or(invalid_field(key))?;
        if !unbounded && chars(text) > limit || text.contains('\0') {
            return Err(invalid_field(key));
        }
    }
    let text = |key: &str| value.get(key).and_then(Value::as_str);
    let origin = ["code_entry", "code_revision", "code_sha256"]
        .iter()
        .filter(|k| value.contains_key(**k))
        .count();
    if kind == "app" && (text("runtime") != Some("native") || origin == 0)
        || kind != "app" && value.contains_key("runtime")
    {
        return Err("Eine native App benötigt ihre vollständige Projektquelle.");
    }
    if origin > 0 {
        if kind != "app" || origin != 3 {
            return Err("Eine App-Quellenangabe muss vollständig sein.");
        }
        let revision = text("code_revision").unwrap_or("");
        let sha = text("code_sha256").unwrap_or("");
        if !uuid_text(text("code_entry").unwrap_or(""))
            || !(1..=10).contains(&revision.len())
            || !revision.bytes().all(|c| c.is_ascii_digit())
            || revision.starts_with('0')
            || sha.len() != 64
            || !sha
                .bytes()
                .all(|c| c.is_ascii_digit() || (b'a'..=b'f').contains(&c))
        {
            return Err("Ungültige App-Quellenfassung.");
        }
    }
    if let Some(spec) = truthy(&value, "tool_spec") {
        if kind != "tool" {
            return Err("Werkzeugregeln gehören zu einem Werkzeug.");
        }
        let prompt = crate::code_authoring::instructions(&spec).map_err(|e| e.1)?;
        if chars(&prompt) > 20000 {
            return Err("Werkzeugregeln sind zu lang.");
        }
        value.insert("prompt".into(), json!(prompt));
    }
    let text = |key: &str| value.get(key).and_then(Value::as_str);
    let policy = text("assistant_policy");
    let flow = truthy(&value, "flow");
    if policy.is_some()
        && (kind != "automation"
            || !matches!(policy, Some("read" | "inbox_tasks"))
            || flow.is_none())
    {
        return Err("Ungültige Berechtigung für den Lumen-Schritt.");
    }
    if let Some(flow) = &flow {
        if kind != "automation" {
            return Err("Abläufe gehören zu einer Automation.");
        }
        let plan = parse(flow).map_err(|_| "Ungültiger Ablauf.")?;
        let nodes = plan["nodes"].as_array().cloned().unwrap_or_default();
        let any = |names: &[&str]| {
            nodes
                .iter()
                .any(|n| n["kind"].as_str().is_some_and(|k| names.contains(&k)))
        };
        if policy.is_some_and(|p| !p.is_empty())
            && any(&[
                "save_file",
                "save_note",
                "create_task",
                "project_note",
                "mail_action",
            ])
        {
            return Err(
                "Diese Berechtigung erlaubt nur Lumen-Vorschläge oder persönliche Inbox-Aufgaben; andere Schreibaktionen entfernen.",
            );
        }
        if text("editor") == Some("routine")
            && (plan["version"] != 3 || any(&["choose", "condition", "for_each"]))
        {
            return Err(
                "Eine Routine verwendet feste Schritte. Für Bedingungen und Verzweigungen Automation wählen.",
            );
        }
    }
    if value.contains_key("editor")
        && (text("editor") != Some("routine") || kind != "automation" || flow.is_none())
    {
        return Err("Ungültiger Ablaufeditor.");
    }
    if kind != "automation"
        && (truthy(&value, "workflow_id").is_some() || truthy(&value, "routine_id").is_some())
    {
        return Err("Zeitpläne gehören zu einer Automation.");
    }
    if kind != "code" && truthy(&value, "draft_prompt").is_some() {
        return Err("Coding-Gespräche gehören zu einem Code-Projekt.");
    }
    Ok(Entry {
        kind: kind.into(),
        title: title.trim().into(),
        description: description.trim().into(),
        definition: value,
        project_id: None,
    })
}

/// A saved flow: block plans through the shared native parser, routine plans strictly as before.
fn parse(flow: &str) -> Result<Value, ApiError> {
    let plan: Value = serde_json::from_str(flow).map_err(|_| invalid())?;
    if blocks(&plan["version"]) {
        return crate::code_plan::parse(flow);
    }
    let object = plan.as_object().ok_or_else(invalid)?;
    const KEYS: [&str; 10] = [
        "trigger",
        "minutes",
        "watch",
        "cron",
        "timezone",
        "steps",
        "condition",
        "outputs",
        "source_ids",
        "service_ids",
    ];
    if !KEYS.iter().all(|k| object.contains_key(*k))
        || object
            .keys()
            .any(|k| !KEYS.contains(&k.as_str()) && k != "clock")
    {
        return Err(invalid());
    }
    let integer = |v: &Value| v.as_i64().filter(|_| v.is_i64() || v.is_u64());
    let trigger = plan["trigger"].as_str().unwrap_or("");
    if !matches!(trigger, "interval" | "directory" | "schedule")
        || !integer(&plan["minutes"]).is_some_and(|m| (15..=525600).contains(&m))
    {
        return Err(invalid());
    }
    for (key, limit) in [("watch", 4096), ("cron", 100), ("timezone", 80)] {
        if !plan[key]
            .as_str()
            .is_some_and(|v| chars(v) <= limit && !v.contains('\0'))
        {
            return Err(invalid());
        }
    }
    let watch = plan["watch"].as_str().unwrap_or("");
    if trigger == "directory"
        && (watch.trim().is_empty() || !(watch.starts_with('/') || watch.starts_with('~')))
    {
        return Err(invalid());
    }
    let outputs = plan["outputs"].as_array().ok_or_else(invalid)?;
    let mut seen = std::collections::HashSet::new();
    if !matches!(plan["condition"].as_str(), Some("always" | "changed"))
        || !(1..=3).contains(&outputs.len())
        || outputs.iter().any(|o| {
            !matches!(o.as_str(), Some("notify" | "task_draft" | "note"))
                || !seen.insert(o.as_str())
        })
    {
        return Err(invalid());
    }
    let steps = plan["steps"]
        .as_array()
        .filter(|s| (1..=5).contains(&s.len()))
        .ok_or_else(invalid)?;
    for step in steps {
        let fields = step.as_object().ok_or_else(invalid)?;
        if !fields.contains_key("title")
            || !fields.contains_key("prompt")
            || fields
                .keys()
                .any(|k| !matches!(k.as_str(), "title" | "prompt" | "tool_id" | "tool_revision"))
            || fields.contains_key("tool_id") != fields.contains_key("tool_revision")
        {
            return Err(invalid());
        }
        if fields.contains_key("tool_id")
            && (!step["tool_id"].as_str().is_some_and(uuid_text)
                || !integer(&step["tool_revision"]).is_some_and(|r| r >= 1))
        {
            return Err(invalid());
        }
        for (key, limit) in [("title", 160), ("prompt", 3500)] {
            if !step[key]
                .as_str()
                .is_some_and(|v| !v.trim().is_empty() && chars(v) <= limit && !v.contains('\0'))
            {
                return Err(invalid());
            }
        }
    }
    for (key, limit) in [("source_ids", 20), ("service_ids", 5)] {
        let ids = plan[key]
            .as_array()
            .filter(|v| v.len() <= limit)
            .ok_or_else(invalid)?;
        if ids.iter().any(|v| !v.as_str().is_some_and(uuid_text)) {
            return Err(invalid());
        }
    }
    if let Some(clock) = plan.get("clock")
        && !crate::routine_clock::valid_clock(clock)
    {
        return Err(invalid());
    }
    Ok(plan)
}

/// `Entry`: request validation failures keep the generic input text.
fn checked(body: &Map<String, Value>, extra: &[&str]) -> Result<Entry, ApiError> {
    if body.keys().any(|k| {
        !matches!(
            k.as_str(),
            "kind" | "title" | "description" | "definition" | "project_id"
        ) && !extra.contains(&k.as_str())
    }) {
        return Err(invalid());
    }
    let title = body.get("title").ok_or_else(invalid)?;
    if !title
        .as_str()
        .is_some_and(|t| (1..=160).contains(&chars(t)))
    {
        return Err(invalid());
    }
    let description = body.get("description").cloned().unwrap_or(json!(""));
    let empty = Map::new();
    let value = match body.get("definition") {
        None => &empty,
        Some(v) => v.as_object().filter(|v| v.len() <= 9).ok_or_else(invalid)?,
    };
    let mut item = definition(
        body.get("kind").ok_or_else(invalid)?,
        title,
        &description,
        value,
    )
    .map_err(|_| invalid())?;
    item.project_id = match body.get("project_id") {
        None | Some(Value::Null) => None,
        Some(v) => Some(
            v.as_str()
                .and_then(|v| v.parse().ok())
                .ok_or_else(invalid)?,
        ),
    };
    let d = &item.definition;
    if truthy(d, "workflow_id").is_some() {
        return Err(invalid());
    }
    if let Some(flow) = truthy(d, "flow")
        && blocks(&version(&flow)?)
        && truthy(d, "routine_id").is_some()
    {
        return Err(invalid());
    }
    for key in ["routine_id", "source_task"] {
        if truthy(d, key).is_some_and(|v| !uuid_text(&v)) {
            return Err(invalid());
        }
    }
    Ok(item)
}

/// Bindings are checked only when new or changed.
async fn bindings(
    db: &Database,
    tx: &mut RequestTransaction,
    body: &Entry,
    old: Option<&Value>,
) -> Result<(), ApiError> {
    if let Some(project) = body.project_id
        && old.is_none_or(|o| o["project_id"] != json!(project))
    {
        let visible: bool =
            sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM project_collections WHERE id=$1)")
                .bind(project)
                .fetch_one(tx.connection())
                .await?;
        if !visible {
            return Err(ApiError(
                StatusCode::NOT_FOUND,
                "Projekt nicht gefunden oder nicht mehr freigegeben.",
            ));
        }
    }
    let changed = |key: &str| {
        truthy(&body.definition, key).filter(|v| {
            old.is_none_or(|o| o["definition"].get(key).and_then(Value::as_str) != Some(v))
        })
    };
    if let Some(routine) = changed("routine_id") {
        let found: Option<Uuid> = sqlx::query_scalar("SELECT id FROM routines WHERE id=$1 AND user_id=lumen_uid() AND project_item_id IS NULL AND NOT watch_project FOR UPDATE")
            .bind(identity(&routine)?).fetch_optional(tx.connection()).await?;
        if found.is_none() {
            return Err(ApiError(
                StatusCode::NOT_FOUND,
                "Die eigene Routine ist nicht mehr verfügbar.",
            ));
        }
    }
    if let Some(task) = changed("source_task") {
        crate::task_api::result(
            tx,
            identity(&task)?,
            db.origin(),
            crate::task_read::Columns::Full,
        )
        .await?;
    }
    Ok(())
}

/// The routine of a v1 flow lives on the native routine owner and starts disabled.
async fn configure(
    tx: &mut RequestTransaction,
    body: &Entry,
    routine: Option<&str>,
) -> Result<Uuid, ApiError> {
    let flow = truthy(&body.definition, "flow").ok_or_else(invalid)?;
    let plan = parse(&flow)?;
    let (mut trigger, mut cron) = (plan["trigger"].clone(), plan["cron"].clone());
    if let Some(clock) = plan.get("clock") {
        trigger = json!(
            if matches!(clock["kind"].as_str(), Some("manual" | "interval")) {
                "interval"
            } else {
                "schedule"
            }
        );
        cron = json!("0 9 * * *");
    }
    if plan["trigger"] == "directory" || plan["watch"].as_str().is_some_and(|w| !w.is_empty()) {
        return Err(rejected(
            "Ordnerauslöser werden in Lumen Desktop eingerichtet.",
        ));
    }
    let minutes = plan
        .get("clock")
        .and_then(|c| c.get("minutes"))
        .unwrap_or(&plan["minutes"])
        .clone();
    let name: String = body.title.chars().take(100).collect();
    let prompt = crate::code_library::portable_prompt(&flow)?;
    let refs = crate::routines::code_flow_refs(
        tx,
        json!({"name":name,"kind":"assistant","prompt":prompt,"trigger":trigger,"interval_minutes":minutes,"cron":cron,"timezone":plan["timezone"],"source_ids":plan["source_ids"],"service_ids":plan["service_ids"]}),
    )
    .await?;
    if let Some(routine) = routine {
        let id = identity(routine)?;
        let found: Option<Uuid> = sqlx::query_scalar("SELECT id FROM routines WHERE id=$1 AND user_id=lumen_uid() AND project_item_id IS NULL AND NOT watch_project FOR UPDATE")
            .bind(id).fetch_optional(tx.connection()).await?;
        if found.is_none() {
            return Err(conflict("Die eigene Routine ist nicht mehr verfügbar."));
        }
        sqlx::query("UPDATE routines SET name=$2,prompt=$3,trigger=$4,interval_minutes=$5,cron=$6,timezone=$7,source_ids=$8,service_refs=$9,code_plan=$10,enabled=false,revision=revision+1 WHERE id=$1")
            .bind(id).bind(&name).bind(&prompt).bind(trigger.as_str()).bind(minutes.as_i64().map(|v| v as i32)).bind(cron.as_str()).bind(plan["timezone"].as_str()).bind(SqlJson(&plan["source_ids"])).bind(SqlJson(&refs)).bind(SqlJson(&plan))
            .execute(tx.connection()).await?;
        return Ok(id);
    }
    let id = Uuid::new_v4();
    sqlx::query("INSERT INTO routines(id,user_id,data_owner,name,kind,prompt,trigger,interval_minutes,cron,timezone,source_ids,service_refs,code_plan) VALUES($1,lumen_uid(),$2::text::lumen_data_owner,$3,'assistant',$4,$5,$6,$7,$8,$9,$10,$11)")
        .bind(id).bind(crate::file_upload::Owner(tx.session.id, None).sql()).bind(&name).bind(&prompt).bind(trigger.as_str()).bind(minutes.as_i64().map(|v| v as i32)).bind(cron.as_str()).bind(plan["timezone"].as_str()).bind(SqlJson(&plan["source_ids"])).bind(SqlJson(&refs)).bind(SqlJson(&plan))
        .execute(tx.connection()).await?;
    Ok(id)
}

/// Every saved block plan starts its trigger again from off; open runs pause.
async fn reset_trigger(
    tx: &mut RequestTransaction,
    id: Uuid,
    revision: i64,
) -> Result<(), ApiError> {
    sqlx::query("INSERT INTO code_block_triggers(entry_id,owner_id,entry_revision) VALUES($1,lumen_uid(),$2) ON CONFLICT(entry_id) DO UPDATE SET entry_revision=excluded.entry_revision,revision=code_block_triggers.revision+1,enabled=false,test_run_id=NULL,device_id=NULL,device_revision=NULL,desktop_bound=false,next_run=NULL,observed='{}',error='',updated=now()")
        .bind(id).bind(i32::try_from(revision).map_err(|_| invalid())?).execute(tx.connection()).await?;
    sqlx::query("UPDATE code_block_runs SET state='paused',revision=revision+1,updated=now() WHERE entry_id=$1 AND state IN ('running','waiting_approval')")
        .bind(id).execute(tx.connection()).await?;
    crate::code_block_triggers::close_paused(tx, id).await
}

/// Insert one entry; a named draft ID replays only the identical definition.
pub(crate) async fn insert(
    db: &Database,
    tx: &mut RequestTransaction,
    body: &Map<String, Value>,
    id: Option<Uuid>,
    allow_app: bool,
) -> Result<Value, ApiError> {
    let mut body = checked(body, &[])?;
    if let Some(id) = id {
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(format!("code-draft:{id}"))
            .execute(tx.connection())
            .await?;
        let old: Option<SqlJson<Value>> =
            sqlx::query_scalar("SELECT to_jsonb(e)-'owner_id' FROM code_library e WHERE id=$1")
                .bind(id)
                .fetch_optional(tx.connection())
                .await?;
        if let Some(old) = old {
            let readable = |d: &Value| -> Result<Value, ApiError> {
                let mut d = d.clone();
                if let Some(flow) = d
                    .get("flow")
                    .and_then(Value::as_str)
                    .filter(|f| !f.is_empty())
                {
                    d["flow"] = serde_json::from_str(flow).map_err(|_| {
                        conflict("Die gespeicherte Ablaufdefinition ist nicht lesbar.")
                    })?;
                }
                Ok(d)
            };
            let before = readable(&old.0["definition"])?;
            let after = readable(&Value::Object(body.definition.clone()))?;
            if old.0["kind"] != body.kind.as_str()
                || old.0["title"] != body.title.as_str()
                || old.0["description"] != body.description.as_str()
                || before != after
                || old.0["project_id"] != json!(body.project_id)
            {
                return Err(conflict("Entwurf-ID wurde bereits anders verwendet."));
            }
            return Ok(crate::drive::public_row(old));
        }
    }
    if body.kind == "app" && !allow_app {
        return Err(rejected(
            "Apps werden aus einer geprüften vollständigen Code-Projektfassung gespeichert.",
        ));
    }
    bindings(db, tx, &body, None).await?;
    let flow = truthy(&body.definition, "flow");
    let plan_version = flow.as_deref().map(version).transpose()?;
    if plan_version.as_ref().is_some_and(|v| !blocks(v)) {
        let routine = configure(tx, &body, None).await?;
        body.definition
            .insert("routine_id".into(), json!(routine.to_string()));
    }
    let row: SqlJson<Value> = sqlx::query_scalar("INSERT INTO code_library(id,owner_id,kind,title,description,definition,project_id) VALUES($1,lumen_uid(),$2,$3,$4,$5,$6) RETURNING to_jsonb(code_library)-'owner_id'")
        .bind(id.unwrap_or_else(Uuid::new_v4)).bind(&body.kind).bind(&body.title).bind(&body.description).bind(SqlJson(Value::Object(body.definition))).bind(body.project_id)
        .fetch_one(tx.connection()).await?;
    if plan_version.is_some_and(|v| v == 3) {
        reset_trigger(tx, identity(row.0["id"].as_str().unwrap_or(""))?, 1).await?;
    }
    Ok(crate::drive::public_row(row))
}

/// The runtime rows of a reviewed app version.
pub(crate) struct App<'a> {
    pub source: Uuid,
    pub path: &'a str,
    pub sha256: &'a str,
    pub command: &'a str,
    pub ports: &'a [String],
    pub connect_ports: &'a [u16],
}

/// A finished fork or reviewed app: its entry and its runtime rows are saved in one unit.
pub(crate) async fn saved(
    db: &Database,
    tx: &mut RequestTransaction,
    body: &Map<String, Value>,
    id: Uuid,
    head: &str,
    app: Option<App<'_>>,
) -> Result<Value, ApiError> {
    let row = insert(db, tx, body, Some(id), app.is_some()).await?;
    sqlx::query("INSERT INTO code_native_projects(entry_id,owner_id,head) VALUES($1,lumen_uid(),$2) ON CONFLICT(entry_id) DO NOTHING")
        .bind(id).bind(head).execute(tx.connection()).await?;
    if let Some(app) = app {
        sqlx::query("INSERT INTO code_native_apps(entry_id,owner_id,source_entry_id,source_path,sha256,command,ports,connect_ports) VALUES($1,lumen_uid(),$2,$3,$4,$5,$6,$7) ON CONFLICT(entry_id) DO NOTHING")
            .bind(id).bind(app.source).bind(app.path).bind(app.sha256).bind(app.command)
            .bind(SqlJson(app.ports)).bind(SqlJson(app.connect_ports))
            .execute(tx.connection()).await?;
    }
    Ok(row)
}

/// The signed draft ID an internal Code caller derived exactly as before.
fn ticket_entry(headers: &HeaderMap) -> Result<Option<Uuid>, ApiError> {
    let Some(value) = headers.get("x-lumen-code-tool") else {
        return Ok(None);
    };
    let ticket = crate::service_config::ticket(value.to_str().map_err(|_| invalid())?, 60)?;
    match ticket.get("entry") {
        None | Some(Value::Null) => Ok(None),
        Some(v) => Ok(Some(
            v.as_str()
                .and_then(|v| v.parse().ok())
                .ok_or_else(invalid)?,
        )),
    }
}

async fn input(
    db: &Database,
    request: Request,
    route: Route,
) -> Result<(HeaderMap, Uri, Value), ApiError> {
    let uri = request.uri().clone();
    let limit = 8 * 1024 * 1024;
    let (headers, value, _slot) = if request.headers().contains_key("x-lumen-code-tool") {
        begin(db, request.headers(), request.method(), &uri, route)
            .await?
            .commit()
            .await?;
        crate::notes::body(request, limit).await?
    } else {
        crate::notes::input(db, request, limit, Some(Scope::Profile), "code").await?
    };
    Ok((headers, uri, value))
}

/// The calling app session must still be current when the write is published.
async fn current(db: &Database, tx: &mut RequestTransaction) -> Result<(), ApiError> {
    use crate::access::Device;
    let denied =
        |e| crate::task_read::policy(e, "Die App-Sitzung oder Gerätefreigabe wurde entzogen.");
    let device = match &tx.session.device {
        Device::Desktop { id, app } => Some((*id, Some(app == "inbox"))),
        Device::Mobile(id) => Some((*id, None)),
        _ => None,
    };
    match device {
        Some((id, Some(inbox))) => {
            let csrf = tx.session.csrf.clone();
            sqlx::query("SELECT lumen_lock_desktop_session($1,$2,$3,$4)")
                .bind(id)
                .bind(csrf)
                .bind(db.origin())
                .bind(if inbox { "inbox" } else { "code" })
                .execute(tx.connection())
                .await
                .map_err(denied)?;
        }
        Some((id, None)) => {
            sqlx::query("SELECT lumen_lock_mobile($1,'code')")
                .bind(id)
                .execute(tx.connection())
                .await
                .map_err(|e| crate::task_read::policy(e, "Die Gerätefreigabe wurde entzogen."))?;
        }
        None => {}
    }
    Ok(())
}

pub(crate) async fn create(
    State(db): State<Database>,
    Query(params): Query<HashMap<String, String>>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, uri, value) = input(&db, request, Route::Create).await?;
    let operation = params
        .get("operation_id")
        .map(|v| v.parse::<Uuid>().map_err(|_| invalid()))
        .transpose()?;
    let body = value.as_object().ok_or_else(invalid)?;
    let mut tx = begin(&db, &headers, &Method::POST, &uri, Route::Create).await?;
    let signed = ticket_entry(&headers)?;
    let id = match (signed, operation) {
        (Some(id), _) => Some(id),
        (None, Some(operation)) => {
            bindings(&db, &mut tx, &checked(body, &[])?, None).await?;
            Some(Uuid::new_v5(
                &tx.session.id,
                format!("code-create:{operation}").as_bytes(),
            ))
        }
        (None, None) => None,
    };
    // A reviewed app version is saved by the Code project's own publish route only.
    let row = insert(&db, &mut tx, body, id, false).await?;
    current(&db, &mut tx).await?;
    tx.commit().await?;
    Ok(Json(row))
}

/// Portable templates carry only instructions; their texts name the rejected part.
fn template(value: &Value) -> Result<Map<String, Value>, ApiError> {
    let object = value.as_object().ok_or_else(invalid)?;
    let mut keys = object.keys().map(String::as_str).collect::<Vec<_>>();
    keys.sort_unstable();
    if keys != ["definition", "description", "format", "kind", "title"] {
        return Err(rejected("Ungültige Lumen-Vorlage."));
    }
    let portable = object["definition"].as_object();
    if object["format"] != "lumen-tool/1" || portable.is_none() {
        return Err(rejected("Diese Vorlagenversion wird nicht unterstützt."));
    }
    let portable = portable.ok_or_else(invalid)?;
    if portable.keys().any(|k| k != "prompt") {
        return Err(rejected(
            "Vorlagen dürfen keine persönlichen Quellen oder Freigaben enthalten.",
        ));
    }
    let item = definition(
        &object["kind"],
        &object["title"],
        &object["description"],
        portable,
    )
    .map_err(rejected)?;
    let mut body = Map::new();
    body.insert("kind".into(), json!(item.kind));
    body.insert("title".into(), json!(item.title));
    body.insert("description".into(), json!(item.description));
    body.insert("definition".into(), Value::Object(item.definition));
    Ok(body)
}

pub(crate) async fn import(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, uri, value) = input(&db, request, Route::Import).await?;
    let body = template(&value)?;
    let mut tx = begin(&db, &headers, &Method::POST, &uri, Route::Import).await?;
    let row = insert(&db, &mut tx, &body, None, false).await?;
    current(&db, &mut tx).await?;
    tx.commit().await?;
    Ok(Json(row))
}

pub(crate) async fn from_task(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let headers = request.headers().clone();
    let id = identity(&id)?;
    let mut tx = begin(&db, &headers, &Method::POST, &uri, Route::FromTask).await?;
    let task =
        crate::task_api::result(&mut tx, id, db.origin(), crate::task_read::Columns::Full).await?;
    let title: String = task["title"]
        .as_str()
        .unwrap_or("")
        .chars()
        .take(160)
        .collect();
    let mut body = Map::new();
    body.insert("kind".into(), json!("tool"));
    body.insert("title".into(), json!(title));
    body.insert(
        "definition".into(),
        json!({"prompt":task["prompt"],"source_task":id.to_string()}),
    );
    let row = insert(&db, &mut tx, &body, None, false).await?;
    current(&db, &mut tx).await?;
    tx.commit().await?;
    Ok(Json(row))
}

/// Archiving or rebinding waits until no task or block run of the entry is open.
async fn check_archive(
    tx: &mut RequestTransaction,
    item: &Value,
    proposed: &Map<String, Value>,
) -> Result<(), ApiError> {
    let id = identity(item["id"].as_str().unwrap_or(""))?;
    let mut bound = [
        item["definition"]["routine_id"].as_str().map(str::to_owned),
        truthy(proposed, "routine_id"),
    ]
    .into_iter()
    .flatten()
    .filter(|v| !v.is_empty())
    .collect::<Vec<_>>();
    bound.sort();
    bound.dedup();
    let prefixes = ["code", "code-native", "tool-test", "block-proposal"]
        .map(|p| format!("{p}:{id}:%"))
        .to_vec();
    let last = item["last_task"]
        .as_str()
        .map(|v| v.parse::<Uuid>())
        .transpose()
        .map_err(|_| invalid())?;
    let active: bool = sqlx::query_scalar("WITH RECURSIVE referenced(id) AS (SELECT id FROM tasks WHERE (id=$1 OR (actor_id=lumen_uid() AND (idempotency_key LIKE ANY($2) OR EXISTS(SELECT 1 FROM code_block_runs b WHERE b.entry_id=$3 AND tasks.idempotency_key LIKE 'block:'||b.id||':%'))) OR routine_id::text=ANY($4) OR id::text IN (SELECT s->>'task_id' FROM code_block_runs b,LATERAL jsonb_array_elements(b.value->'steps') s WHERE b.entry_id=$3)) UNION SELECT t.id FROM tasks t JOIN referenced r ON t.rerun_of=r.id) SELECT EXISTS(SELECT 1 FROM tasks t JOIN referenced r ON r.id=t.id WHERE t.state IN ('queued','running','waiting_approval','waiting_device','device_running','pause_requested')) OR EXISTS(SELECT 1 FROM code_block_runs WHERE entry_id=$3 AND state IN ('running','waiting_approval'))")
        .bind(last).bind(&prefixes).bind(id).bind(&bound).fetch_one(tx.connection()).await?;
    if active {
        return Err(conflict(
            "Bitte den laufenden Vorgang zuerst beenden. Der Eintrag bleibt in der Sammlung.",
        ));
    }
    Ok(())
}

/// Old editors may retain advanced plans, never silently reset their source.
fn guard_legacy_edit(before: &str, after: &str, version: Option<i64>) -> Result<(), ApiError> {
    let old: Value = serde_json::from_str(before).map_err(|_| invalid())?;
    let new: Value = serde_json::from_str(after).map_err(|_| invalid())?;
    if old["version"] != 3 {
        return Ok(());
    }
    let source = crate::code_plan::config(&old["nodes"][0])?;
    let trigger = &source["trigger"];
    let extended = matches!(
        trigger["kind"].as_str(),
        Some("message" | "calendar" | "note" | "service")
    ) || trigger.get("event").is_some()
        || trigger.get("recursive").is_some();
    if extended
        && (new["version"] != 3 || crate::code_plan::config(&new["nodes"][0])? != source)
        && version != Some(1)
    {
        return Err(conflict(
            "Dieser Editor unterstützt die gespeicherten Ereigniseinstellungen nicht vollständig. Die Quelle in einem aktuellen Lumen-Editor ändern; die Automation bleibt unverändert.",
        ));
    }
    Ok(())
}

fn positive(value: Option<&Value>) -> Result<i64, ApiError> {
    value
        .and_then(Value::as_i64)
        .filter(|v| *v >= 1)
        .ok_or_else(invalid)
}
fn flag(value: Option<&Value>) -> Result<bool, ApiError> {
    match value {
        None => Ok(false),
        Some(v) => v.as_bool().ok_or_else(invalid),
    }
}

pub(crate) async fn edit(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, uri, value) = input(&db, request, Route::Edit).await?;
    let id = identity(&id)?;
    let raw = value.as_object().ok_or_else(invalid)?;
    let mut body = checked(
        raw,
        &[
            "revision",
            "favorite",
            "archived",
            "adopt",
            "event_settings_version",
            "paused_trigger_revision",
        ],
    )?;
    let revision = positive(raw.get("revision"))?;
    let (favorite, archived) = (flag(raw.get("favorite"))?, flag(raw.get("archived"))?);
    let events = match raw.get("event_settings_version") {
        None | Some(Value::Null) => None,
        Some(v) if v.as_i64() == Some(1) => Some(1),
        Some(_) => return Err(invalid()),
    };
    let mut adopt = Vec::new();
    for item in raw
        .get("adopt")
        .map(|v| v.as_array().filter(|a| a.len() <= 100).ok_or_else(invalid))
        .transpose()?
        .into_iter()
        .flatten()
    {
        let fields = item
            .as_object()
            .filter(|o| o.keys().all(|k| k == "id" || k == "revision"));
        let fields = fields.ok_or_else(invalid)?;
        let target: Uuid = fields
            .get("id")
            .and_then(Value::as_str)
            .and_then(|v| v.parse().ok())
            .ok_or_else(invalid)?;
        adopt.push((target, positive(fields.get("revision"))?));
    }
    let mut tx = begin(&db, &headers, &Method::PUT, &uri, Route::Edit).await?;
    let mut ids = vec![id];
    ids.extend(adopt.iter().map(|a| a.0));
    let routines = truthy(&body.definition, "routine_id")
        .into_iter()
        .collect::<Vec<_>>();
    let entries = lock_entries(&mut tx, &ids, &routines).await?;
    let old = entries
        .into_iter()
        .find(|r| r["id"] == json!(id))
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Sammlungseintrag nicht gefunden.",
        ))?;
    if old["revision"].as_i64() != Some(revision) {
        return Err(conflict("Eintrag inzwischen geändert. Bitte neu laden."));
    }
    if let Some(expected) = raw.get("paused_trigger_revision") {
        // The entry lock also serializes starting a run and toggling its trigger.
        let expected = positive(Some(expected))?;
        let editable: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM code_block_triggers WHERE entry_id=$1 AND entry_revision=$2 AND revision=$3 AND NOT enabled)
             AND NOT EXISTS(SELECT 1 FROM code_block_runs WHERE entry_id=$1 AND state IN ('running','waiting_approval'))",
        )
        .bind(id)
        .bind(revision as i32)
        .bind(i32::try_from(expected).map_err(|_| invalid())?)
        .fetch_one(tx.connection())
        .await?;
        if !editable {
            return Err(conflict(
                "Der Ablaufstatus hat sich geändert. Bitte neu laden.",
            ));
        }
    }
    if old["kind"] != body.kind.as_str() {
        return Err(rejected("Die Eintragsart bleibt erhalten."));
    }
    if old["kind"] == "app" && old["definition"] != Value::Object(body.definition.clone()) {
        return Err(rejected(
            "Die ausführbare App-Fassung wird aus ihrem geprüften Code-Projekt veröffentlicht.",
        ));
    }
    let old_definition = old["definition"].as_object().cloned().unwrap_or_default();
    let (old_flow, new_flow) = (
        truthy(&old_definition, "flow"),
        truthy(&body.definition, "flow"),
    );
    if old["kind"] == "automation"
        && let (Some(before), Some(after)) = (&old_flow, &new_flow)
    {
        guard_legacy_edit(before, after, events)?;
    }
    let old_routine = old_definition
        .get("routine_id")
        .and_then(Value::as_str)
        .map(str::to_owned);
    let new_routine = body
        .definition
        .get("routine_id")
        .and_then(Value::as_str)
        .map(str::to_owned);
    if archived && old["archived"] != true || old_routine != new_routine {
        check_archive(&mut tx, &old, &body.definition).await?;
    }
    if old_flow.is_some() && (new_flow.is_none() || old_routine != new_routine) {
        return Err(rejected(
            "Die verknüpfte Routine eines Ablaufs bleibt erhalten.",
        ));
    }
    if let (Some(before), Some(after)) = (&old_flow, &new_flow)
        && version(before)? != version(after)?
    {
        return Err(conflict(
            "Routinen und manuelle Bausteine bleiben getrennte Abläufe.",
        ));
    }
    bindings(&db, &mut tx, &body, Some(&old)).await?;
    if !adopt.is_empty() {
        if body.kind != "tool" || archived {
            return Err(rejected(
                "Nur verfügbare Werkzeuge können übernommen werden.",
            ));
        }
        let mut unique = adopt.iter().map(|a| a.0).collect::<Vec<_>>();
        unique.sort();
        unique.dedup();
        if unique.len() != adopt.len() {
            return Err(rejected("Routine doppelt ausgewählt."));
        }
        adopt.sort_by_key(|a| a.0.to_string());
        for (target_id, target_revision) in &adopt {
            let target = crate::code_library::locked(&mut tx, *target_id).await?;
            if target["revision"].as_i64() != Some(*target_revision) {
                return Err(conflict("Routine inzwischen geändert. Bitte neu laden."));
            }
            if target["kind"] != "automation" || target["archived"] == true {
                return Err(conflict("Routine nicht verfügbar."));
            }
            let mut plan = parse(target["definition"]["flow"].as_str().unwrap_or(""))?;
            let tool = id.to_string();
            let mut used = false;
            for step in plan["steps"].as_array_mut().into_iter().flatten() {
                if step["tool_id"] == tool.as_str() {
                    used = true;
                    step["title"] = json!(body.title);
                    step["prompt"] = json!(
                        body.definition
                            .get("prompt")
                            .and_then(Value::as_str)
                            .unwrap_or("")
                    );
                    step["tool_revision"] = json!(revision + 1);
                }
            }
            if !used {
                return Err(conflict(
                    "Die Routine verwendet diese Werkzeugfassung nicht.",
                ));
            }
            let flow = crate::file_upload::python_compact(&plan);
            parse(&flow)?;
            let mut value = target["definition"]
                .as_object()
                .cloned()
                .unwrap_or_default();
            value.insert("flow".into(), json!(flow));
            let adopted = Entry {
                kind: "automation".into(),
                title: target["title"].as_str().unwrap_or("").into(),
                description: String::new(),
                definition: value.clone(),
                project_id: None,
            };
            configure(
                &mut tx,
                &adopted,
                value.get("routine_id").and_then(Value::as_str),
            )
            .await?;
            sqlx::query("UPDATE code_library SET definition=$1,revision=revision+1,updated=now() WHERE id=$2")
                .bind(SqlJson(Value::Object(value))).bind(target_id).execute(tx.connection()).await?;
        }
    }
    let new_version = new_flow.as_deref().map(version).transpose()?;
    if new_version.as_ref().is_some_and(|v| !blocks(v))
        && (new_flow != old_flow || old["title"] != body.title.as_str())
    {
        let routine = configure(&mut tx, &body, old_routine.as_deref()).await?;
        body.definition
            .insert("routine_id".into(), json!(routine.to_string()));
    }
    if archived || old["archived"] == true {
        let new_routine = body
            .definition
            .get("routine_id")
            .and_then(Value::as_str)
            .map(str::to_owned);
        for routine in [old_routine, new_routine]
            .into_iter()
            .flatten()
            .filter(|v| !v.is_empty())
        {
            sqlx::query("UPDATE routines SET enabled=false,revision=revision+1 WHERE id=$1 AND user_id=lumen_uid() AND project_item_id IS NULL AND NOT watch_project AND enabled")
                .bind(identity(&routine)?).execute(tx.connection()).await?;
        }
    }
    let saved: i64 = sqlx::query_scalar("UPDATE code_library SET title=$1,description=$2,definition=$3,project_id=$4,favorite=$5,archived=$6,revision=revision+1,updated=now() WHERE id=$7 RETURNING revision::bigint")
        .bind(&body.title).bind(&body.description).bind(SqlJson(Value::Object(body.definition.clone()))).bind(body.project_id).bind(favorite).bind(archived).bind(id)
        .fetch_one(tx.connection()).await?;
    if new_version.is_some_and(|v| v == 3) {
        reset_trigger(&mut tx, id, saved).await?;
    }
    let result = entry(&mut tx, id).await?;
    current(&db, &mut tx).await?;
    tx.commit().await?;
    Ok(Json(result))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn plan(source: Value) -> String {
        json!({"version":3,"nodes":[
            {"id":"a".repeat(32),"kind":"manual","title":"Start","config":source.to_string()},
            {"id":"b".repeat(32),"kind":"notify","title":"Mich informieren","config":"{}"}]})
        .to_string()
    }

    #[test]
    fn legacy_source_guard_covers_all_extended_kinds_and_project_events() {
        let after = plan(json!({"kind":"text","text":"Reset"}));
        for source in [
            json!({"kind":"file","ref":null,"trigger":{"kind":"note","event":"changed"}}),
            json!({"kind":"message","trigger":{"kind":"message"}}),
            json!({"kind":"calendar","trigger":{"kind":"calendar"}}),
            json!({"kind":"text","trigger":{"kind":"service"}}),
            json!({"kind":"project","trigger":{"kind":"project","event":"task_created"}}),
        ] {
            let before = plan(source);
            assert_eq!(
                guard_legacy_edit(&before, &after, None).err().map(|e| e.0),
                Some(StatusCode::CONFLICT)
            );
            assert!(guard_legacy_edit(&before, &after, Some(1)).is_ok());
            assert!(guard_legacy_edit(&before, &before, None).is_ok());
        }
    }

    #[test]
    fn routine_flows_keep_their_strict_fields() {
        let flow = json!({"trigger":"interval","minutes":60,"watch":"","cron":"0 9 * * *","timezone":"Europe/Zurich",
            "steps":[{"title":"Lesen","prompt":"Fasse zusammen"}],"condition":"always","outputs":["notify"],
            "source_ids":[],"service_ids":[]});
        assert!(parse(&flow.to_string()).is_ok());
        for (key, value) in [
            ("minutes", json!(14)),
            ("minutes", json!(true)),
            ("outputs", json!(["notify", "notify"])),
            ("steps", json!([{"title":" ","prompt":"x"}])),
            ("trigger", json!("directory")),
            ("extra", json!(1)),
        ] {
            let mut wrong = flow.clone();
            wrong[key] = value;
            assert!(parse(&wrong.to_string()).is_err(), "{key}");
        }
    }

    #[test]
    fn templates_name_the_rejected_part() {
        let ok = json!({"format":"lumen-tool/1","kind":"tool","title":" Werkzeug ","description":"","definition":{"prompt":"Hallo"}});
        assert_eq!(
            template(&ok).ok().map(|v| v["title"].clone()),
            Some(json!("Werkzeug"))
        );
        let mut private = ok.clone();
        private["definition"]["routine_id"] = json!(Uuid::nil().to_string());
        assert_eq!(
            template(&private).err().map(|e| e.1),
            Some("Vorlagen dürfen keine persönlichen Quellen oder Freigaben enthalten.")
        );
        let mut app = ok.clone();
        app["kind"] = json!("app");
        assert_eq!(
            template(&app).err().map(|e| e.1),
            Some("Eine native App benötigt ihre vollständige Projektquelle.")
        );
    }
}
