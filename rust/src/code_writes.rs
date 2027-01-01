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
/// The block plan version of a saved flow.
fn version(flow: &str) -> Result<Value, ApiError> {
    let plan: Value = serde_json::from_str(flow).map_err(|_| invalid())?;
    Ok(plan.get("version").cloned().unwrap_or(Value::Null))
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

/// The fields of a definition and how long each may be. What Lumen is to do (an instruction, a draft of one, the rules
/// of a tool, the steps of a flow) has no length of its own.
const LIMITS: [(&str, usize); 14] = [
    ("prompt", usize::MAX),
    ("workflow_id", 80),
    ("routine_id", 80),
    ("source_task", 80),
    ("draft_prompt", usize::MAX),
    ("flow", usize::MAX),
    ("tool_spec", usize::MAX),
    ("editor", 20),
    ("assistant_policy", 20),
    ("code_entry", 36),
    ("code_revision", 10),
    ("code_sha256", 64),
    ("runtime", 6),
    ("foreign_steps", 4000),
];

/// `definition.foreign_steps`: the Lumen steps of a flow whose instruction a run wrote after it had read what others
/// wrote; `code_v3` takes none of it for her words. What is sent can only add to the list: a text stays on it until it
/// reads differently, so a star, a new name, a changed time or an earlier version put back does not make it hers.
/// Says whether such a run writes more of the flow than those instructions (a title of a note, a block): the flow is
/// then never surely hers again (`code_library.surely_hers`).
pub(crate) fn mark_foreign(
    old: &Value,
    definition: &mut Map<String, Value>,
    foreign: bool,
) -> bool {
    let parsed = |flow: Option<&Value>| {
        flow.and_then(Value::as_str)
            .and_then(|flow| serde_json::from_str::<Value>(flow).ok())
    };
    // The flow without the instructions of its Lumen steps, which have their own list.
    let rest = |flow: Option<&Value>| {
        let mut plan = parsed(flow);
        let nodes = plan.as_mut().and_then(|plan| plan["nodes"].as_array_mut());
        for node in nodes.into_iter().flatten() {
            if node["kind"] == "agent" {
                node["config"] = Value::Null;
            }
        }
        plan
    };
    let rewritten = foreign && rest(definition.get("flow")) != rest(old.get("flow"));
    let instructions = |flow: Option<&Value>| -> Vec<String> {
        parsed(flow)
            .as_ref()
            .and_then(|plan| plan["nodes"].as_array())
            .into_iter()
            .flatten()
            .filter(|node| node["kind"] == "agent")
            .filter_map(|node| node["config"].as_str().map(str::to_owned))
            .collect()
    };
    let before = instructions(old.get("flow"));
    let sent = definition.remove("foreign_steps");
    let listed = format!(
        "{} {}",
        old["foreign_steps"].as_str().unwrap_or_default(),
        sent.as_ref().and_then(Value::as_str).unwrap_or_default()
    );
    let kept: Vec<String> = instructions(definition.get("flow"))
        .iter()
        .filter(|text| {
            let hash = crate::code_block_runs::digest(text);
            listed.split(' ').any(|old| old == hash) || foreign && !before.contains(text)
        })
        .map(|text| crate::code_block_runs::digest(text))
        .collect();
    if !kept.is_empty() {
        definition.insert("foreign_steps".into(), json!(kept.join(" ")));
    }
    rewritten
}

fn uuid_text(value: &str) -> bool {
    Uuid::parse_str(value).is_ok()
}

/// Shared definition contract; texts are only shown for template imports.
fn definition(
    kind: &Value,
    title: &Value,
    description: &Value,
    value: &Map<String, Value>,
    english: bool,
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
        let text = text.as_str().ok_or(invalid_field(key))?;
        if chars(text) > limit || text.contains('\0') {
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
        let prompt = crate::code_authoring::instructions(&spec, english).map_err(|e| e.1)?;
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
        let plan = crate::code_plan::parse(flow).map_err(|_| "Ungültiger Ablauf.")?;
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

/// `Entry`: request validation failures keep the generic input text.
fn checked(body: &Map<String, Value>, extra: &[&str], english: bool) -> Result<Entry, ApiError> {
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
        english,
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
    if truthy(d, "flow").is_some() && truthy(d, "routine_id").is_some() {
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
    origin: Option<&str>,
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
        let found: Option<Uuid> = sqlx::query_scalar(
            "SELECT id FROM routines WHERE id=$1 AND user_id=lumen_uid() FOR UPDATE",
        )
        .bind(identity(&routine)?)
        .fetch_optional(tx.connection())
        .await?;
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
            origin.ok_or_else(invalid)?,
            crate::task_read::Columns::Full,
        )
        .await?;
    }
    Ok(())
}

/// Every saved block plan starts its trigger again from off; open runs pause. None of them can go on with the old definition,
/// so one whose step waits for her ends with it, as on Cancel: no card of it stays open.
async fn reset_trigger(
    tx: &mut RequestTransaction,
    id: Uuid,
    revision: i64,
) -> Result<(), ApiError> {
    sqlx::query("INSERT INTO code_block_triggers(entry_id,owner_id,entry_revision) VALUES($1,lumen_uid(),$2) ON CONFLICT(entry_id) DO UPDATE SET entry_revision=excluded.entry_revision,revision=code_block_triggers.revision+1,enabled=false,test_run_id=NULL,device_id=NULL,device_revision=NULL,desktop_bound=false,next_run=NULL,observed='{}',error='',updated=now()")
        .bind(id).bind(i32::try_from(revision).map_err(|_| invalid())?).execute(tx.connection()).await?;
    let waiting: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(r) FROM code_block_runs r WHERE entry_id=$1 AND state IN ('running','paused') AND value->'steps'->cursor->>'task_id' IS NOT NULL AND (value->'steps'->cursor->>'state'='waiting_approval' OR EXISTS(SELECT 1 FROM tasks t WHERE t.conversation_id=(r.value->'steps'->r.cursor->>'task_id')::uuid AND (t.state='waiting_approval' OR EXISTS(SELECT 1 FROM acts a WHERE a.task_id=t.id AND a.state='proposed' AND a.expires>clock_timestamp()) OR EXISTS(SELECT 1 FROM proposals p WHERE p.task_id=t.id AND p.state='pending' AND p.expires>clock_timestamp())))) FOR UPDATE")
        .bind(id)
        .fetch_all(tx.connection())
        .await?;
    for SqlJson(mut run) in waiting {
        let cursor = run["cursor"].as_u64().ok_or_else(invalid)? as usize;
        let node = run["value"]["plan"]["nodes"][cursor].clone();
        crate::code_flow::cancel_child(tx, &run, &node).await?;
        run["state"] = json!("cancelled");
        crate::code_flow::save(tx, run).await?;
    }
    sqlx::query("UPDATE code_block_runs SET state='paused',value=value-'model_wait_until',revision=revision+1,updated=now() WHERE entry_id=$1 AND state IN ('running','waiting_approval')")
        .bind(id).execute(tx.connection()).await?;
    crate::code_block_triggers::close_paused(tx, id).await
}

/// A definition with its flow as the plan it says, not as the text it was written as.
fn readable(mut definition: Value) -> Result<Value, ApiError> {
    if let Some(flow) = definition
        .get("flow")
        .and_then(Value::as_str)
        .filter(|flow| !flow.is_empty())
    {
        definition["flow"] = serde_json::from_str(flow)
            .map_err(|_| conflict("Die gespeicherte Ablaufdefinition ist nicht lesbar."))?;
    }
    Ok(definition)
}

/// A new revision of the same flow: the trigger stays as it is, and tested, waiting and earlier runs stay its own.
async fn carry_over(
    tx: &mut RequestTransaction,
    id: Uuid,
    from: i64,
    to: i64,
) -> Result<(), ApiError> {
    let (from, to) = (
        i32::try_from(from).map_err(|_| invalid())?,
        i32::try_from(to).map_err(|_| invalid())?,
    );
    for sql in [
        "UPDATE code_block_triggers SET entry_revision=$3 WHERE entry_id=$1 AND entry_revision=$2",
        "UPDATE code_block_runs SET entry_revision=$3 WHERE entry_id=$1 AND entry_revision=$2",
    ] {
        sqlx::query(sql)
            .bind(id)
            .bind(from)
            .bind(to)
            .execute(tx.connection())
            .await?;
    }
    Ok(())
}

/// New triggers use the account zone. Edits and retries keep the original clock.
async fn pin_zone(
    tx: &mut RequestTransaction,
    definition: &mut Map<String, Value>,
    previous: Option<&Value>,
) -> Result<(), ApiError> {
    let Some(flow) = truthy(definition, "flow") else {
        return Ok(());
    };
    let mut plan: Value = serde_json::from_str(&flow).map_err(|_| invalid())?;
    if plan["version"] != 3 {
        return Ok(());
    }
    let old_flow = previous
        .and_then(|d| d["flow"].as_str())
        .filter(|s| !s.is_empty());
    let old: Value = old_flow
        .map(serde_json::from_str)
        .transpose()
        .map_err(|_| invalid())?
        .unwrap_or_default();
    if plan == old {
        definition.insert("flow".into(), json!(old_flow));
        return Ok(());
    }
    let prior = if old["version"] == 3 {
        crate::code_plan::config(&old["nodes"][0])?
    } else {
        Value::Null
    };
    let mut source = crate::code_plan::config(&plan["nodes"][0])?;
    let kind = source["trigger"]["kind"].as_str();
    if !matches!(kind, Some("clock" | "calendar")) || source["trigger"].get("timezone").is_some() {
        return Ok(());
    }
    if prior["trigger"]["kind"] != source["trigger"]["kind"] {
        source["trigger"]["timezone"] = json!(crate::code_workflow::zone_name(tx, None).await?);
    } else if let Some(zone) = prior["trigger"].get("timezone") {
        source["trigger"]["timezone"] = zone.clone();
    } else {
        return Ok(());
    }
    plan["nodes"][0]["config"] = json!(source.to_string());
    definition.insert("flow".into(), json!(plan.to_string()));
    Ok(())
}

/// Insert one entry; a named draft ID replays only the identical definition.
pub(crate) async fn insert(
    origin: Option<&str>,
    tx: &mut RequestTransaction,
    body: &Map<String, Value>,
    id: Option<Uuid>,
    allow_app: bool,
    // `code_library.surely_hers`: true only where the maker is known to have read nothing that is not hers.
    surely_hers: bool,
) -> Result<Value, ApiError> {
    let mut body = checked(body, &[], crate::english::chosen(tx).await?)?;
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
            let written = |mut d: Value| {
                if let Some(d) = d.as_object_mut() {
                    d.remove("foreign_steps");
                }
                readable(d)
            };
            let before = written(old.0["definition"].clone())?;
            if before != written(Value::Object(body.definition.clone()))? {
                pin_zone(tx, &mut body.definition, Some(&old.0["definition"])).await?;
            }
            let after = written(Value::Object(body.definition.clone()))?;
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
    pin_zone(tx, &mut body.definition, None).await?;
    bindings(origin, tx, &body, None).await?;
    let blocks = truthy(&body.definition, "flow")
        .as_deref()
        .map(version)
        .transpose()?
        .is_some_and(|v| v == 3);
    let zone = match blocks {
        true => Some(crate::code_workflow::zone_name(tx, None).await?),
        false => None,
    };
    let row: SqlJson<Value> = sqlx::query_scalar("INSERT INTO code_library(id,owner_id,kind,title,description,definition,project_id,surely_hers,condition_zone) VALUES($1,lumen_uid(),$2,$3,$4,$5,$6,$7,$8) RETURNING to_jsonb(code_library)-'owner_id'")
        .bind(id.unwrap_or_else(Uuid::new_v4)).bind(&body.kind).bind(&body.title).bind(&body.description).bind(SqlJson(Value::Object(body.definition))).bind(body.project_id).bind(surely_hers).bind(zone)
        .fetch_one(tx.connection()).await?;
    if blocks {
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
    let row = insert(Some(db.origin()), tx, body, Some(id), app.is_some(), false).await?;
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

/// Whether the run that writes through the code tool has read what others wrote, as its signed ticket says.
fn ticket_foreign(headers: &HeaderMap) -> Result<bool, ApiError> {
    let Some(value) = headers.get("x-lumen-code-tool") else {
        return Ok(false);
    };
    let value = value.to_str().map_err(|_| invalid())?;
    Ok(crate::service_config::ticket(value, 60)?["foreign"] == true)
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
    let limit = crate::task_create::PROMPT_BODY;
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
        Device::Mobile(id) => Some((*id, None)),
        // The chat window of a desktop is no app session of its own: its device row is held since the session was read.
        other => other
            .app_window()
            .map(|(id, app)| (id, Some(app == "inbox"))),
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

pub async fn create(
    State(db): State<Database>,
    Query(params): Query<HashMap<String, String>>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, uri, mut value) = input(&db, request, Route::Create).await?;
    let origin = crate::chat_links::take_origin(&mut value)?;
    if origin.is_some() && value["kind"] != "code" {
        return Err(invalid());
    }
    let operation = params
        .get("operation_id")
        .map(|v| v.parse::<Uuid>().map_err(|_| invalid()))
        .transpose()?;
    let foreign = ticket_foreign(&headers)?;
    if let Some(definition) = value.get_mut("definition").and_then(Value::as_object_mut) {
        mark_foreign(&Value::Null, definition, foreign);
    }
    let body = value.as_object().ok_or_else(invalid)?;
    let mut tx = begin(&db, &headers, &Method::POST, &uri, Route::Create).await?;
    let signed = ticket_entry(&headers)?;
    let id = match (signed, operation) {
        (Some(id), _) => Some(id),
        (None, Some(operation)) => {
            let english = crate::english::chosen(&mut tx).await?;
            bindings(
                Some(db.origin()),
                &mut tx,
                &checked(body, &[], english)?,
                None,
            )
            .await?;
            Some(Uuid::new_v5(
                &tx.session.id,
                format!("code-create:{operation}").as_bytes(),
            ))
        }
        (None, None) => None,
    };
    // A reviewed app version is saved by the Code project's own publish route only.
    let row = insert(Some(db.origin()), &mut tx, body, id, false, !foreign).await?;
    if let Some(message) = origin {
        let id = serde_json::from_value(row["id"].clone()).map_err(|_| invalid())?;
        crate::chat_links::record(&mut tx, message, "code", id).await?;
    }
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
        false,
    )
    .map_err(rejected)?;
    let mut body = Map::new();
    body.insert("kind".into(), json!(item.kind));
    body.insert("title".into(), json!(item.title));
    body.insert("description".into(), json!(item.description));
    body.insert("definition".into(), Value::Object(item.definition));
    Ok(body)
}

pub async fn import(State(db): State<Database>, request: Request) -> Result<Json<Value>, ApiError> {
    let (headers, uri, value) = input(&db, request, Route::Import).await?;
    let body = template(&value)?;
    let mut tx = begin(&db, &headers, &Method::POST, &uri, Route::Import).await?;
    let row = insert(Some(db.origin()), &mut tx, &body, None, false, false).await?;
    current(&db, &mut tx).await?;
    tx.commit().await?;
    Ok(Json(row))
}

pub async fn from_task(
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
    let row = insert(Some(db.origin()), &mut tx, &body, None, false, false).await?;
    current(&db, &mut tx).await?;
    tx.commit().await?;
    Ok(Json(row))
}

/// Whether a task or block run of the entry, or of its routine, is open.
pub(crate) async fn busy(
    tx: &mut RequestTransaction,
    item: &Value,
    proposed: &Map<String, Value>,
) -> Result<bool, ApiError> {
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
    Ok(active)
}

/// Archiving or rebinding waits until no task or block run of the entry is open.
async fn check_archive(
    tx: &mut RequestTransaction,
    item: &Value,
    proposed: &Map<String, Value>,
) -> Result<(), ApiError> {
    if busy(tx, item, proposed).await? {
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

/// What a `PUT` of an entry does, in the caller's transaction; `lumen_trash` archives and takes back this way. `foreign`:
/// a run writes it that has read what others wrote (`mark_foreign`).
pub(crate) async fn edit_in(
    tx: &mut RequestTransaction,
    origin: &str,
    id: Uuid,
    raw: &Map<String, Value>,
    foreign: bool,
) -> Result<(), ApiError> {
    let mut body = checked(
        raw,
        &[
            "revision",
            "favorite",
            "archived",
            "event_settings_version",
            "paused_trigger_revision",
        ],
        crate::english::chosen(tx).await?,
    )?;
    let revision = positive(raw.get("revision"))?;
    let (favorite, archived) = (flag(raw.get("favorite"))?, flag(raw.get("archived"))?);
    let events = match raw.get("event_settings_version") {
        None | Some(Value::Null) => None,
        Some(v) if v.as_i64() == Some(1) => Some(1),
        Some(_) => return Err(invalid()),
    };
    let routines = truthy(&body.definition, "routine_id")
        .into_iter()
        .collect::<Vec<_>>();
    let entries = lock_entries(tx, &[id], &routines).await?;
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
    if !old["purged"].is_null() {
        return Err(conflict("Der Eintrag wurde endgültig gelöscht."));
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
    // Localized instructions belong to the saved rules. A star must not invalidate callers of this tool.
    if body.kind == "tool"
        && old_definition
            .get("tool_spec")
            .and_then(Value::as_str)
            .is_some_and(|spec| !spec.is_empty())
        && old_definition.get("tool_spec") == body.definition.get("tool_spec")
        && let Some(prompt) = old_definition.get("prompt")
    {
        body.definition.insert("prompt".into(), prompt.clone());
    }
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
        check_archive(tx, &old, &body.definition).await?;
    }
    if old_flow.is_some() && new_flow.is_none() {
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
    if new_flow != old_flow {
        pin_zone(tx, &mut body.definition, Some(&old["definition"])).await?;
    }
    bindings(Some(origin), tx, &body, Some(&old)).await?;
    let blocks = new_flow
        .as_deref()
        .map(version)
        .transpose()?
        .is_some_and(|v| v == 3);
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
            sqlx::query("UPDATE routines SET enabled=false,revision=revision+1 WHERE id=$1 AND user_id=lumen_uid() AND enabled")
                .bind(identity(&routine)?).execute(tx.connection()).await?;
        }
    }
    // A saved flow takes the zone of who saves it; a new name, a star or the bin leaves the one it has.
    let zone = match blocks && truthy(&body.definition, "flow") != old_flow {
        true => Some(crate::code_workflow::zone_name(tx, None).await?),
        false => None,
    };
    let rewritten = mark_foreign(&old["definition"], &mut body.definition, foreign);
    // A run and its trigger read the definition and whether the entry is archived, never its name, description, project
    // or star: a save that leaves those two as they are breaks nothing off.
    let same_flow = old["archived"] == archived
        && readable(old["definition"].clone())?
            == readable(Value::Object(body.definition.clone()))?;
    if same_flow
        && old["title"] == body.title.as_str()
        && old["description"] == body.description.as_str()
        && old["project_id"] == json!(body.project_id)
    {
        // A star alone is no new version.
        sqlx::query("UPDATE code_library SET favorite=$1 WHERE id=$2")
            .bind(favorite)
            .bind(id)
            .execute(tx.connection())
            .await?;
        return Ok(());
    }
    let saved: i64 = sqlx::query_scalar("UPDATE code_library SET title=$1,description=$2,definition=$3,project_id=$4,favorite=$5,archived=$6,surely_hers=surely_hers AND NOT $8,condition_zone=coalesce($9,condition_zone),revision=revision+1,updated=now() WHERE id=$7 RETURNING revision::bigint")
        .bind(&body.title).bind(&body.description).bind(SqlJson(Value::Object(body.definition.clone()))).bind(body.project_id).bind(favorite).bind(archived).bind(id).bind(rewritten).bind(zone)
        .fetch_one(tx.connection()).await?;
    if same_flow {
        carry_over(tx, id, revision, saved).await?;
    } else if blocks {
        reset_trigger(tx, id, saved).await?;
    }
    Ok(())
}

pub async fn edit(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, uri, value) = input(&db, request, Route::Edit).await?;
    let id = identity(&id)?;
    let raw = value.as_object().ok_or_else(invalid)?;
    let mut tx = begin(&db, &headers, &Method::PUT, &uri, Route::Edit).await?;
    edit_in(&mut tx, db.origin(), id, raw, ticket_foreign(&headers)?).await?;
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
    fn a_flow_without_block_version_is_not_saved() {
        let flow = json!({"trigger":"interval","minutes":60,"watch":"","cron":"0 9 * * *","timezone":"Europe/Zurich",
            "steps":[{"title":"Lesen","prompt":"Fasse zusammen"}],"condition":"always","outputs":["notify"],
            "source_ids":[],"service_ids":[]});
        let mut value = Map::new();
        value.insert("flow".into(), json!(flow.to_string()));
        assert_eq!(
            definition(
                &json!("automation"),
                &json!("Alt"),
                &json!(""),
                &value,
                false
            )
            .err(),
            Some("Ungültiger Ablauf.")
        );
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
