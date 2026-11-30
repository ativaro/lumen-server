use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
    project_collections,
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use jiff::Timestamp;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

#[derive(Default, Deserialize, Serialize)]
#[serde(default, deny_unknown_fields)]
struct Preparation {
    note_collection: Option<String>,
    mail_drafts: bool,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct WatchConfig {
    revision: Value,
    project_revision: Value,
    enabled: bool,
    #[serde(default)]
    source_ids: Vec<Value>,
    prompt: Option<String>,
    timezone: String,
    interval_minutes: Option<i32>,
    #[serde(default)]
    preparation: Preparation,
}

fn source_definition(value: &Value) -> Result<Value, ApiError> {
    let uuid = |value: &Value| {
        value
            .as_str()
            .and_then(|s| s.parse::<Uuid>().ok())
            .map(|id| json!(id))
            .ok_or_else(invalid)
    };
    if value.is_string() {
        return uuid(value);
    }
    let object = value.as_object().ok_or_else(invalid)?;
    let required = match value["kind"].as_str() {
        Some("inbox") => vec!["kind", "account_id", "folder"],
        Some("calendar") => vec!["kind", "calendar_id", "start", "end"],
        Some("inbox_task") => vec!["kind", "task_id"],
        Some("mcp") => vec!["kind", "connection_id", "tool", "arguments"],
        _ => return Err(invalid()),
    };
    if object.keys().any(|k| !required.contains(&k.as_str())) {
        return Err(invalid());
    }
    let mut result = value.clone();
    match value["kind"].as_str() {
        Some("inbox") => {
            use base64::Engine;
            result["account_id"] = uuid(&value["account_id"])?;
            let folder = value["folder"]
                .as_str()
                .filter(|s| (1..=1400).contains(&s.chars().count()))
                .ok_or_else(invalid)?;
            let raw = if folder == "INBOX" {
                b"INBOX".to_vec()
            } else {
                let folder = folder.replace('-', "+").replace('_', "/");
                let padded = format!("{folder}{}", "=".repeat((4 - folder.len() % 4) % 4));
                base64::engine::general_purpose::GeneralPurpose::new(
                    &base64::alphabet::STANDARD,
                    base64::engine::general_purpose::GeneralPurposeConfig::new()
                        .with_decode_allow_trailing_bits(true),
                )
                .decode(padded)
                .map_err(|_| ApiError(StatusCode::BAD_REQUEST, "Ungültige Ordnerkennung."))?
            };
            if raw.is_empty() || raw.len() > 1024 || raw.iter().any(|c| *c < 32 || *c == 127) {
                return Err(ApiError(
                    StatusCode::BAD_REQUEST,
                    "Ungültige Ordnerkennung.",
                ));
            }
        }
        Some("calendar") => {
            result["calendar_id"] = uuid(&value["calendar_id"])?;
            let mut dates = vec![];
            for key in ["start", "end"] {
                let text = value[key]
                    .as_str()
                    .filter(|s| s.len() == 10)
                    .ok_or_else(invalid)?;
                let date = text.parse::<jiff::civil::Date>().map_err(|_| invalid())?;
                result[key] = json!(date.to_string());
                dates.push(
                    format!("{date}T00:00:00Z")
                        .parse::<Timestamp>()
                        .map_err(|_| invalid())?,
                );
            }
            if !(86400..=90 * 86400).contains(&(dates[1].as_second() - dates[0].as_second())) {
                return Err(invalid());
            }
        }
        Some("inbox_task") => result["task_id"] = uuid(&value["task_id"])?,
        Some("mcp") => {
            result["connection_id"] = uuid(&value["connection_id"])?;
            if value["tool"]
                .as_str()
                .is_none_or(|s| s.is_empty() || s.chars().count() > 200)
            {
                return Err(invalid());
            }
            let arguments = value.get("arguments").cloned().unwrap_or_else(|| json!({}));
            if !arguments.is_object() {
                return Err(invalid());
            }
            let size = crate::file_upload::python_json(&arguments)
                .chars()
                .map(|c| if c.is_ascii() { 1 } else { c.len_utf16() * 6 })
                .sum::<usize>();
            if size > 8000 {
                return Err(invalid());
            }
            result["arguments"] = arguments;
        }
        _ => return Err(invalid()),
    }
    Ok(result)
}

struct Selection {
    ids: Vec<Value>,
    snapshot: Value,
    sources: Vec<Value>,
    context: Value,
    external_sources: Vec<Value>,
}

pub(crate) async fn capture_background(
    db: &Database,
    routine: &Value,
) -> Result<(Value, Vec<Value>), ApiError> {
    let selected = capture_selection(db, routine).await?;
    Ok((selected.snapshot, selected.sources))
}

async fn capture_selection(db: &Database, routine: &Value) -> Result<Selection, ApiError> {
    let actor = crate::automation_policy::id(routine, "user_id")?;
    let project = routine["project_id"]
        .as_str()
        .map(|s| s.parse::<Uuid>().map_err(|_| invalid()))
        .transpose()?;
    let mut tx = db.mcp_actor(actor).await?;
    let revision = if let Some(project) = project {
        let row = project_collections::current(&mut tx, project).await?;
        if !matches!(row["role"].as_str(), Some("manager" | "editor")) {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Mitdenken benötigt weiterhin Bearbeitungsrechte am Projekt.",
            ));
        }
        sqlx::query_scalar::<_, i32>(
            "SELECT revision FROM project_items WHERE id=$1 AND project_id=$1",
        )
        .bind(project)
        .fetch_one(tx.connection())
        .await?
    } else {
        0
    };
    let config = parse_config(
        json!({"revision":routine["revision"],"project_revision":revision,
        "enabled":true,"source_ids":routine["source_ids"],"prompt":routine["prompt"],
        "timezone":routine["timezone"],"interval_minutes":routine["interval_minutes"],"preparation":routine["preparation"]}),
    )?;
    tx.commit().await?;
    let remote = ExternalSnapshots::read(
        db,
        crate::mail_folders::Principal::Observation(actor, project),
        project,
        &config,
    )
    .await?;
    let mut tx = db.mcp_actor(actor).await?;
    let selection = selected_sources(&mut tx, project, &config, false, Some(&remote), None).await?;
    tx.commit().await?;
    Ok(selection)
}

pub(crate) async fn capture_context(
    db: &Database,
    task: &Value,
    routine: &Value,
) -> Result<(Value, Value, Option<Value>, Vec<Value>), ApiError> {
    let selection = capture_selection(db, routine).await?;
    let (snapshot, mut sources, mut context) =
        (selection.snapshot, selection.sources, selection.context);
    sources.extend(selection.external_sources);
    let actor = crate::automation_policy::id(task, "actor_id")?;
    let id = crate::automation_policy::id(task, "id")?;
    let mut tx = db.mcp_actor(actor).await?;
    let revision = task["routine_revision"].as_i64().ok_or_else(invalid)?;
    let boundary: Option<String> = sqlx::query_scalar("SELECT payload->>'preparation_revision' FROM events WHERE data_owner=$1::text::lumen_data_owner AND kind='observation.rescheduled' AND subject=$2 AND payload->>'revision'=$3 ORDER BY id DESC LIMIT 1")
        .bind(crate::file_upload::Owner(actor,None).sql()).bind(routine["id"].as_str().ok_or_else(invalid)?).bind(revision.to_string()).fetch_optional(tx.connection()).await?.flatten();
    let lower = boundary
        .map(|v| v.parse::<i64>().map_err(|_| invalid()))
        .transpose()?
        .unwrap_or(revision);
    let previous: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT watch_snapshot FROM tasks WHERE routine_id=$1 AND state='completed' AND routine_revision BETWEEN $2 AND $3 AND created<(SELECT created FROM tasks WHERE id=$4) ORDER BY created DESC LIMIT 1")
        .bind(crate::automation_policy::id(task,"routine_id")?).bind(lower).bind(revision).bind(id).fetch_optional(tx.connection()).await?;
    if let Some(previous) = &previous {
        for old in previous.0["files"].as_array().into_iter().flatten() {
            if let Some(current) = snapshot["files"]
                .as_array()
                .into_iter()
                .flatten()
                .find(|f| f["anchor_id"] == old["anchor_id"])
                && current["sha256"] != old["sha256"]
            {
                let old_id = crate::automation_policy::id(old, "id")?;
                let current_id = crate::automation_policy::id(current, "id")?;
                let same:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM files old JOIN files current ON old.family=current.family AND old.data_owner=current.data_owner WHERE old.id=$1 AND current.id=$2 AND NOT old.trashed AND old.purpose='user')")
                    .bind(old_id).bind(current_id).fetch_one(tx.connection()).await?;
                if !same {
                    return Err(ApiError(
                        StatusCode::CONFLICT,
                        "Die frühere Dateiquelle ist nicht mehr freigegeben.",
                    ));
                }
                sources.push(json!({"id":old["id"],"anchor_id":old["anchor_id"],"revision":old["version"],"kind":"file","previous":true}));
            }
        }
    }
    let headers = HeaderMap::new();
    let uri = axum::http::Uri::from_static("/api/projects");
    for source in sources.iter_mut().filter(|s| s["kind"] == "file") {
        let input = crate::project_source::Source {
            id: crate::automation_policy::id(source, "id")?,
            kind: "file".into(),
            revision: source["revision"].clone(),
        };
        let (next, content) = crate::project_source::content(
            db,
            tx,
            &crate::project_source::projects(db, &headers, &Method::GET, &uri),
            None,
            &input,
            false,
        )
        .await
        .map_err(|error| match error {
            crate::document_source::Error::Access(error) => error,
            crate::document_source::Error::Decoder(code) => ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                crate::document_read::detail(code),
            ),
        })?;
        tx = next;
        if !content["next_offset"].is_null()
            || content["truncated"] == true
            || content["evidence"]["metadata_only"] == true
            || content["coverage"]["content_read"] == false
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Datei liefert innerhalb des Lesebudgets keinen vollständigen lesbaren Inhalt für die Beobachtung.",
            ));
        }
        source["body"] = content["text"].clone();
        source["title"] = content["title"].clone();
    }
    for source in sources.iter_mut().filter(|s| s["kind"] == "inbox_task") {
        let (current, location) =
            crate::inbox_tasks::body_snapshot(&mut tx, crate::automation_policy::id(source, "id")?)
                .await?;
        if current["revision"] != source["revision"] || current["trashed"] == true {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die beobachtete Aufgabe wurde inzwischen geändert.",
            ));
        }
        tx.commit().await?;
        let body = crate::inbox_tasks::read_body(&current, location).await?;
        source["body"] = json!(crate::file_upload::python_json(
            &json!({"title":current["title"],"body":body,"done":current["done"],"due":current["due"]})
        ));
        tx = db.mcp_actor(actor).await?;
    }
    for source in sources.iter_mut().filter(|s| s["kind"] == "calendar") {
        let prior = previous
            .as_ref()
            .and_then(|p| p.0["external"].as_array())
            .and_then(|entries| entries.iter().find(|e| e["id"] == source["anchor_id"]));
        let current = snapshot["external"]
            .as_array()
            .and_then(|entries| entries.iter().find(|e| e["id"] == source["anchor_id"]))
            .ok_or_else(invalid)?;
        let absent = prior
            .into_iter()
            .flat_map(|p| p["entries"].as_array().into_iter().flatten())
            .filter(|id| {
                current["entries"]
                    .as_array()
                    .is_some_and(|entries| !entries.contains(id))
            })
            .filter_map(Value::as_str)
            .collect::<Vec<_>>();
        if !absent.is_empty() {
            source["body"] = json!(format!(
                "{}\nNicht mehr im gewählten Zeitraum vorhanden: {}",
                source["body"].as_str().ok_or_else(invalid)?,
                absent.join(", ")
            ));
        }
    }
    tx.commit().await?;
    let references = sources
        .iter_mut()
        .filter(|source| source["kind"] == "inbox")
        .map(|source| {
            let proof = source
                .as_object_mut()
                .and_then(|fields| fields.remove("reference_metadata_sha256"));
            json!({"id":source["id"],"kind":"inbox","reference_metadata_sha256":proof})
        })
        .collect::<Vec<_>>();
    context["sources"] = json!(sources);
    if crate::file_upload::python_json(&context).chars().count() > 60000 {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Quellen überschreiten das Lesebudget der Beobachtung.",
        ));
    }
    Ok((snapshot, context, previous.map(|v| v.0), references))
}

struct ExternalSnapshots {
    db: Database,
    values: std::collections::HashMap<String, crate::mcp_watch::Capture>,
    mail: std::collections::HashMap<String, crate::mail_watch::Capture>,
}
static EXTERNAL_READS: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(2);
impl ExternalSnapshots {
    async fn read(
        db: &Database,
        principal: crate::mail_folders::Principal<'_>,
        project: Option<Uuid>,
        config: &WatchConfig,
    ) -> Result<Self, ApiError> {
        // Keep connections available for permission checks while previews hold read locks.
        let _slot = if config.enabled
            && config
                .source_ids
                .iter()
                .any(|v| matches!(v["kind"].as_str(), Some("inbox" | "mcp")))
        {
            Some(EXTERNAL_READS.try_acquire().map_err(|_| {
                ApiError(
                    StatusCode::TOO_MANY_REQUESTS,
                    "Andere Quellen werden gerade geprüft. Bitte kurz erneut versuchen.",
                )
            })?)
        } else {
            None
        };
        let mut values = std::collections::HashMap::new();
        let mut mail = std::collections::HashMap::new();
        if config.enabled {
            if config.source_ids.len() > 20 {
                return Err(invalid());
            }
            for selection in config.source_ids.iter().filter(|v| v["kind"] == "mcp") {
                if values.contains_key(&selection.to_string()) {
                    return Err(invalid());
                }
                let captured = match principal {
                    crate::mail_folders::Principal::Project(headers, _) => {
                        crate::mcp_watch::capture(
                            db,
                            headers,
                            project.ok_or_else(invalid)?,
                            selection,
                        )
                        .await?
                    }
                    crate::mail_folders::Principal::Observation(actor, _) => {
                        crate::mcp_watch::capture_actor(
                            db,
                            actor,
                            project.ok_or_else(invalid)?,
                            selection,
                        )
                        .await?
                    }
                    _ => return Err(invalid()),
                };
                values.insert(selection.to_string(), captured);
            }
        }
        if config.enabled {
            for selection in config.source_ids.iter().filter(|v| v["kind"] == "inbox") {
                if mail.contains_key(&selection.to_string()) {
                    return Err(invalid());
                }
                mail.insert(
                    selection.to_string(),
                    crate::mail_watch::capture(db, principal, selection, None, true, true).await?,
                );
            }
        }
        Ok(Self {
            db: db.clone(),
            values,
            mail,
        })
    }
}

async fn selected_sources(
    tx: &mut RequestTransaction,
    project: Option<Uuid>,
    config: &WatchConfig,
    control_only: bool,
    mcp: Option<&ExternalSnapshots>,
    expected: Option<&Value>,
) -> Result<Selection, ApiError> {
    let missing = || {
        ApiError(
            StatusCode::CONFLICT,
            "Eine beobachtete Quelle ist nicht mehr eindeutig verfügbar oder für Lumen freigegeben.",
        )
    };
    let mut selected = config
        .source_ids
        .iter()
        .filter(|v| v.is_string())
        .map(|v| {
            v.as_str()
                .and_then(|s| s.parse::<Uuid>().ok())
                .ok_or_else(missing)
        })
        .collect::<Result<Vec<_>, _>>()?;
    let unique = selected
        .iter()
        .copied()
        .collect::<std::collections::HashSet<_>>();
    let original = selected.clone();
    let all = config
        .source_ids
        .iter()
        .map(Value::to_string)
        .collect::<std::collections::HashSet<_>>();
    if config.source_ids.is_empty()
        || config.source_ids.len() > 20
        || all.len() != config.source_ids.len()
    {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Bitte 1–20 unterschiedliche Quellen wählen.",
        ));
    }
    let rows: Vec<SqlJson<Value>> = if let Some(project) = project {
        sqlx::query_scalar("SELECT jsonb_build_object('id',id,'parent_id',parent_id,'kind',kind,'title',title,'notes',notes,'goal',goal,'done',done,'due',due,'archived',archived,'depends',depends,'revision',revision) FROM project_items WHERE project_id=$1 ORDER BY id LIMIT 201").bind(project).fetch_all(tx.connection()).await?
    } else {
        vec![]
    };
    if let Some(project) = project {
        let root = rows
            .iter()
            .find(|r| r.0["id"] == json!(project))
            .ok_or(ApiError(
                StatusCode::CONFLICT,
                "Bitte ein aktives Projekt mit gespeichertem Ziel wählen.",
            ))?;
        if root.0["archived"] == true || root.0["goal"].as_str().is_none_or(|s| s.trim().is_empty())
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Bitte ein aktives Projekt mit gespeichertem Ziel wählen.",
            ));
        }
        if rows.len() > 200 {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Mitdenken unterstützt derzeit höchstens 200 Projekteinträge.",
            ));
        }
        if root.0["revision"].as_i64()
            != Some(project_collections::item_revision(
                &config.project_revision,
            )?)
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Das Projektziel wurde geändert. Bitte neu laden.",
            ));
        }
    } else if config.prompt.as_ref().is_none_or(|s| s.trim().is_empty()) {
        return Err(invalid());
    }
    let notes: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'body',CASE WHEN $2 THEN '' ELSE left(body,60001) END,'revision',revision,'kind','note') FROM documents WHERE id=ANY($1) AND kind='note' AND NOT deleted AND ai_allowed ORDER BY id").bind(&selected).bind(expected.is_some()).fetch_all(tx.connection()).await?;
    let files: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',f.id,'anchor_id',a.id,'family',f.family,'title',f.name,'revision',f.version,'sha256',f.sha256,'kind','file') FROM files a JOIN files f ON f.family=a.family AND f.data_owner=a.data_owner WHERE a.id=ANY($1) AND a.purpose='user' AND NOT a.trashed AND f.current AND f.purpose='user' AND NOT f.trashed ORDER BY a.id").bind(&selected).fetch_all(tx.connection()).await?;
    let archived = rows
        .iter()
        .filter(|r| r.0["archived"] == true)
        .filter_map(|r| r.0["id"].as_str())
        .collect::<std::collections::HashSet<_>>();
    let mut sources = notes.into_iter().map(|r| r.0).collect::<Vec<_>>();
    for row in &rows {
        let item = &row.0;
        if item["kind"] == "manual"
            && selected.iter().any(|id| item["id"] == json!(id))
            && !item["id"].as_str().is_some_and(|id| archived.contains(id))
            && !item["parent_id"]
                .as_str()
                .is_some_and(|id| archived.contains(id))
        {
            let text = format!(
                "{{\"title\": {}, \"notes\": {}, \"done\": {}, \"due\": {}}}",
                item["title"], item["notes"], item["done"], item["due"]
            );
            sources.push(json!({"id":item["id"],"title":item["title"],"revision":item["revision"],"kind":"project_task","body":text}));
        }
    }
    for row in &files {
        let mut source = row.0.clone();
        source.as_object_mut().ok_or_else(invalid)?.remove("sha256");
        sources.push(source);
    }
    let matched = sources
        .iter()
        .filter_map(|r| {
            r.get("anchor_id")
                .unwrap_or(&r["id"])
                .as_str()
                .and_then(|s| s.parse::<Uuid>().ok())
        })
        .collect::<std::collections::HashSet<_>>();
    let file_ids = files
        .iter()
        .filter_map(|r| r.0["id"].as_str())
        .collect::<std::collections::HashSet<_>>();
    if sources.len() != selected.len() || matched != unique || file_ids.len() != files.len() {
        return Err(missing());
    }
    let grants = tx.project_resource_grants().await?;
    let personal_desktop = project.is_none() && matches!(tx.session.device, Device::Paired(_));
    let allowed = |area: &str| {
        let area = if personal_desktop && area == "notes" {
            "memory"
        } else {
            area
        };
        grants.as_ref().is_none_or(|g| g.iter().any(|v| v == area))
    };
    for source in &sources {
        let area = match source["kind"].as_str() {
            Some("note") => "notes",
            Some("project_task") => "projects",
            _ => "drive",
        };
        if !allowed(area) {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Diese Gerätefähigkeit ist nicht freigegeben.",
            ));
        }
        if matches!(source["kind"].as_str(), Some("note" | "file")) {
            let id = source["id"]
                .as_str()
                .and_then(|s| s.parse::<Uuid>().ok())
                .ok_or_else(invalid)?;
            let revision = source["revision"].as_i64().ok_or_else(invalid)?;
            if personal_desktop && source["kind"] == "note" {
                tx.lock_project_material("note", id).await?;
                let current:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM documents WHERE id=$1 AND revision=$2 AND kind='note' AND NOT deleted AND ai_allowed)").bind(id).bind(revision as i32).fetch_one(tx.connection()).await?;
                if !current {
                    return Err(missing());
                }
            } else {
                crate::project_source::check(
                    tx,
                    None,
                    &crate::project_source::Source {
                        id,
                        kind: source["kind"].as_str().ok_or_else(invalid)?.into(),
                        revision: json!(revision),
                    },
                    revision,
                )
                .await?;
            }
        }
    }
    if (config.preparation.note_collection.is_some() && !allowed("notes"))
        || (config.preparation.mail_drafts && !allowed("inbox"))
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Die Vorbereitung ist für dieses Gerät nicht freigegeben.",
        ));
    }
    let mut external = vec![];
    let mut external_sources = vec![];
    let mut calendars = std::collections::HashSet::new();
    for selection in config.source_ids.iter().filter(|v| v.is_object()) {
        if !allowed(if selection["kind"] == "mcp" {
            "services"
        } else {
            "inbox"
        }) {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Diese Gerätefähigkeit ist nicht freigegeben.",
            ));
        }
        match selection["kind"].as_str() {
            Some("calendar") => {
                if !calendars.insert(selection["calendar_id"].clone()) {
                    return Err(ApiError(
                        StatusCode::CONFLICT,
                        "Bitte je Kalender einen zusammenhängenden Beobachtungszeitraum wählen.",
                    ));
                }
                if control_only {
                    control_external(tx, project, selection).await?;
                } else {
                    let (snapshot, source) = crate::calendar_read::capture(tx, selection).await?;
                    external.push(snapshot);
                    external_sources.push(source);
                }
            }
            Some("inbox_task") => {
                let id = selection["task_id"]
                    .as_str()
                    .and_then(|s| s.parse::<Uuid>().ok())
                    .ok_or_else(invalid)?;
                sqlx::query("SELECT lumen_lock_inbox_task($1)")
                    .bind(crate::task_read::device(tx))
                    .execute(tx.connection())
                    .await?;
                let row: Option<(String, bool, i32, String, String)> =
                    sqlx::query_as("SELECT state,trashed,revision,body_sha256,title FROM inbox_tasks WHERE id=$1 FOR SHARE")
                        .bind(id)
                        .fetch_optional(tx.connection())
                        .await?;
                let (state, trashed, revision, sha256, title) =
                    row.ok_or(ApiError(StatusCode::NOT_FOUND, "Aufgabe nicht gefunden."))?;
                if state != "ready" || trashed {
                    return Err(ApiError(
                        StatusCode::CONFLICT,
                        "Die beobachtete Aufgabe ist nicht mehr verfügbar.",
                    ));
                }
                let key = Uuid::new_v5(
                    &Uuid::NAMESPACE_URL,
                    format!(
                        "lumen:project-watch:{}",
                        crate::file_upload::python_ascii(&crate::file_upload::python_compact(
                            selection
                        ))
                    )
                    .as_bytes(),
                );
                external.push(json!({"id":key,"task_id":id,"revision":revision,"sha256":sha256}));
                external_sources.push(json!({"id":id,"kind":"inbox_task","anchor_id":key,"title":title,"revision":revision}));
            }
            Some("mcp" | "inbox") if !control_only && expected.is_some() => {
                let identity = Uuid::new_v5(
                    &Uuid::NAMESPACE_URL,
                    format!(
                        "lumen:project-watch:{}",
                        crate::file_upload::python_ascii(&crate::file_upload::python_compact(
                            selection
                        ))
                    )
                    .as_bytes(),
                );
                let saved = expected
                    .and_then(|v| v["external"].as_array())
                    .and_then(|rows| rows.iter().find(|row| row["id"] == json!(identity)))
                    .ok_or_else(missing)?;
                if selection["kind"] == "inbox" {
                    let id = selection["account_id"]
                        .as_str()
                        .and_then(|s| s.parse().ok())
                        .ok_or_else(invalid)?;
                    let (row, _, _) = crate::mail_folders::state(tx, id).await?;
                    if row["revision"] != saved["account_revision"] {
                        return Err(missing());
                    }
                } else {
                    let id = selection["connection_id"]
                        .as_str()
                        .and_then(|s| s.parse().ok())
                        .ok_or_else(invalid)?;
                    let (row, cfg) = mcp_current(tx, project.ok_or_else(invalid)?, id).await?;
                    if row["revision"] != saved["connection_revision"] {
                        return Err(missing());
                    }
                    if cfg["vault_ref"].is_object() {
                        crate::mcp_grants::live(
                            &mcp.ok_or_else(missing)?.db,
                            id,
                            row["revision"].as_i64().ok_or_else(invalid)?,
                        )
                        .await?;
                    }
                }
                external.push(saved.clone());
            }
            Some("mcp") if !control_only => {
                let project = project.ok_or_else(invalid)?;
                let captured = mcp
                    .and_then(|m| m.values.get(&selection.to_string()))
                    .ok_or_else(missing)?;
                let id = selection["connection_id"]
                    .as_str()
                    .and_then(|s| s.parse().ok())
                    .ok_or_else(invalid)?;
                let (row, cfg) = mcp_current(tx, project, id).await?;
                if row["revision"] != captured.value["revision"] {
                    return Err(missing());
                }
                if cfg["vault_ref"].is_object() {
                    let grant = crate::mcp_grants::live(
                        &mcp.ok_or_else(missing)?.db,
                        id,
                        row["revision"].as_i64().ok_or_else(invalid)?,
                    )
                    .await?;
                    if Some(grant.nonce) != captured.nonce {
                        return Err(missing());
                    }
                } else if captured.nonce.is_some() {
                    return Err(missing());
                }
                let body = captured.value["text"].as_str().ok_or_else(invalid)?;
                let digest: String = Sha256::digest(body.as_bytes())
                    .iter()
                    .map(|b| format!("{b:02x}"))
                    .collect();
                let identity = Uuid::new_v5(
                    &Uuid::NAMESPACE_URL,
                    format!(
                        "lumen:project-watch:{}",
                        crate::file_upload::python_ascii(&crate::file_upload::python_compact(
                            selection
                        ))
                    )
                    .as_bytes(),
                );
                external.push(
                    json!({"id":identity,"connection_revision":row["revision"],"sha256":digest}),
                );
                sources.push(json!({"id":identity,"kind":"mcp","anchor_id":identity,"connection_id":id,"title":captured.value["title"],"revision":i64::from_str_radix(&digest[..12],16).map_err(|_|invalid())?+1,"body":body}));
            }
            Some("inbox") if !control_only => {
                let captured = mcp
                    .and_then(|v| v.mail.get(&selection.to_string()))
                    .ok_or_else(missing)?;
                let id = selection["account_id"]
                    .as_str()
                    .and_then(|s| s.parse().ok())
                    .ok_or_else(invalid)?;
                let (row, _, _) = crate::mail_folders::state(tx, id).await?;
                if row["revision"] != captured.snapshot["account_revision"] {
                    return Err(missing());
                }
                external.push(captured.snapshot.clone());
                sources.extend(captured.sources.clone());
            }
            Some("inbox" | "mcp") if control_only => {
                control_external(tx, project, selection).await?;
            }
            _ => return Err(missing()),
        }
    }
    let mut context = json!({"project":rows.iter().filter(|r|!r.0["id"].as_str().is_some_and(|id|archived.contains(id)) && !r.0["parent_id"].as_str().is_some_and(|id|archived.contains(id))).map(|r|r.0.clone()).collect::<Vec<_>>(),"sources":sources});
    for source in context["sources"].as_array_mut().ok_or_else(invalid)? {
        source
            .as_object_mut()
            .ok_or_else(invalid)?
            .remove("reference_metadata_sha256");
    }
    if project.is_none() {
        context["goal"] = json!(config.prompt);
    }
    if crate::file_upload::python_json(&context).chars().count() > 60000 {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Projekt und beobachtete Quellen dürfen zusammen höchstens 60.000 Zeichen enthalten.",
        ));
    }
    for id in &mut selected {
        if let Some(file) = files.iter().find(|r| r.0["anchor_id"] == json!(id)) {
            *id = file.0["family"]
                .as_str()
                .and_then(|s| s.parse().ok())
                .ok_or_else(invalid)?;
        }
    }
    if selected
        .iter()
        .collect::<std::collections::HashSet<_>>()
        .len()
        != selected.len()
    {
        return Err(missing());
    }
    let families = files
        .iter()
        .map(|r| {
            r.0["family"]
                .as_str()
                .and_then(|s| s.parse::<Uuid>().ok())
                .ok_or_else(invalid)
        })
        .collect::<Result<Vec<_>, _>>()?;
    if !families.is_empty() {
        let valid:i64=sqlx::query_scalar("SELECT count(DISTINCT a.id) FROM files a JOIN files f ON f.family=a.family AND f.data_owner=a.data_owner WHERE a.id=ANY($1) AND a.purpose='user' AND NOT a.trashed AND f.current AND f.purpose='user' AND NOT f.trashed").bind(&families).fetch_one(tx.connection()).await?;
        if valid as usize != families.len() {
            return Err(missing());
        }
    }
    let ids = config
        .source_ids
        .iter()
        .map(|value| {
            if let Some(index) = value
                .as_str()
                .and_then(|s| s.parse::<Uuid>().ok())
                .and_then(|id| original.iter().position(|v| *v == id))
            {
                json!(selected[index])
            } else {
                value.clone()
            }
        })
        .collect();
    let mut snapshot = json!({"project":rows.iter().map(|r|json!({"id":r.0["id"],"revision":r.0["revision"]})).collect::<Vec<_>>(),"notes":sources.iter().filter(|v|v["kind"]=="note").map(|v|json!({"id":v["id"],"revision":v["revision"]})).collect::<Vec<_>>()});
    if project.is_none() {
        snapshot["goal"] = json!(config.prompt);
    }
    if !files.is_empty() {
        snapshot["files"]=json!(files.iter().map(|v|json!({"anchor_id":v.0["family"],"id":v.0["id"],"version":v.0["revision"],"sha256":v.0["sha256"]})).collect::<Vec<_>>());
    }
    if !external.is_empty() {
        snapshot["external"] = json!(external);
    }
    Ok(Selection {
        ids,
        snapshot,
        sources,
        context,
        external_sources,
    })
}

fn parse_config(mut value: Value) -> Result<WatchConfig, ApiError> {
    value["enabled"] = json!(crate::drive_edit::boolean(&value, "enabled", None)?);
    if value.get("timezone").is_none() {
        value["timezone"] = json!("Europe/Zurich");
    }
    if let Some(interval) = value.get("interval_minutes").filter(|v| !v.is_null()) {
        value["interval_minutes"] = json!(project_collections::item_revision(interval)?);
    }
    if let Some(preparation) = value.get_mut("preparation") {
        if !preparation.is_object() {
            return Err(invalid());
        }
        preparation["mail_drafts"] = json!(crate::drive_edit::boolean(
            preparation,
            "mail_drafts",
            Some(false)
        )?);
    }
    let mut body: WatchConfig = serde_json::from_value(value).map_err(|_| invalid())?;
    body.source_ids = body
        .source_ids
        .iter()
        .map(source_definition)
        .collect::<Result<Vec<_>, _>>()?;
    body.revision = json!(project_collections::item_revision(&body.revision)?);
    body.project_revision = json!(project_collections::item_revision(&body.project_revision)?);
    if body
        .interval_minutes
        .is_some_and(|v| !(15..=525600).contains(&v))
        || body.source_ids.len() > 20
        || body.timezone.chars().count() > 80
        || jiff::tz::TimeZone::get(&body.timezone).is_err()
        || body
            .prompt
            .as_ref()
            .is_some_and(|s| s.trim().is_empty() || s.chars().count() > 4000)
        || body
            .preparation
            .note_collection
            .as_ref()
            .is_some_and(|s| !s.is_empty() && !crate::note_collections::valid_name(s))
    {
        return Err(invalid());
    }
    Ok(body)
}

/// `lumen_project_watch_propose`. The sources' own servers answer while no lock is held on the
/// task; the call is proven again after, and everything it reads in Lumen is read then.
pub(crate) async fn proposal(
    db: &Database,
    mut call: crate::access::ToolCall,
    proof: &[u8],
    project: Uuid,
    value: Value,
) -> Result<Value, ApiError> {
    crate::project_tool::scope(&mut call, Some(project), true, db.origin()).await?;
    let config = parse_config(value)?;
    if !config.enabled || config.prompt.as_ref().is_none_or(|s| s.trim().is_empty()) {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Bitte ein Ziel für die Beobachtung angeben.",
        ));
    }
    proposable(&mut call, project, &config).await?;
    let principal =
        crate::mail_folders::Principal::Observation(call.request.session.id, Some(project));
    let asked = external(db, principal, Some(project), &config);
    let (mut call, remote) = crate::tool::unlocked(db, call, proof, asked).await?;
    crate::project_tool::scope(&mut call, Some(project), true, db.origin()).await?;
    proposable(&mut call, project, &config).await?;
    let value = previewed(&mut call.request, project, config, &remote).await?;
    call.finish().await?;
    Ok(value)
}

/// The sources a project conversation may propose, and what a preview checks before it asks.
async fn proposable(
    call: &mut crate::access::ToolCall,
    project: Uuid,
    config: &WatchConfig,
) -> Result<(), ApiError> {
    if let Some(task) = call.task_id() {
        let bound: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM project_chat_contexts WHERE task_id=$1)",
        )
        .bind(task)
        .fetch_one(call.request.connection())
        .await?;
        if bound {
            let allowed:Vec<String>=sqlx::query_scalar("SELECT s->>'id' FROM project_chat_contexts p CROSS JOIN LATERAL jsonb_array_elements(p.sources) s WHERE p.task_id=$1 AND s->>'eligible'='true' AND coalesce(s->>'request_only','false')!='true' AND s->>'kind' IN ('note','file') UNION SELECT id::text FROM project_items WHERE project_id=$2 AND kind='manual' AND NOT archived").bind(task).bind(project).fetch_all(call.request.connection()).await?;
            if config
                .source_ids
                .iter()
                .any(|s| s.as_str().is_none_or(|id| !allowed.iter().any(|a| a == id)))
            {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Die vorgeschlagene Quelle liegt außerhalb dieses Projektgesprächs.",
                ));
            }
        }
    }
    previewable(&mut call.request, project, config).await
}

/// The sources' own servers, asked with no transaction of the caller waiting on them.
async fn external(
    db: &Database,
    principal: crate::mail_folders::Principal<'_>,
    project: Option<Uuid>,
    config: &WatchConfig,
) -> Result<ExternalSnapshots, ApiError> {
    tokio::time::timeout(
        std::time::Duration::from_secs(35),
        ExternalSnapshots::read(db, principal, project, config),
    )
    .await
    .map_err(|_| {
        ApiError(
            StatusCode::GATEWAY_TIMEOUT,
            "Die Quellen antworten nicht rechtzeitig.",
        )
    })?
}

async fn preview(
    db: &Database,
    tx: &mut RequestTransaction,
    project: Uuid,
    config: WatchConfig,
    principal: crate::mail_folders::Principal<'_>,
) -> Result<Value, ApiError> {
    // Preview holds read locks; the originating desktop worker already guards this project.
    previewable(tx, project, &config).await?;
    let remote = external(db, principal, Some(project), &config).await?;
    previewed(tx, project, config, &remote).await
}

/// What a preview checks before the sources' servers are asked.
async fn previewable(
    tx: &mut RequestTransaction,
    project: Uuid,
    config: &WatchConfig,
) -> Result<(), ApiError> {
    let row = project_collections::current(tx, project).await?;
    if !matches!(row["role"].as_str(), Some("manager" | "editor")) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieses Projekt ist nur zum Lesen freigegeben.",
        ));
    }
    let revision:Option<i32>=sqlx::query_scalar("SELECT revision FROM routines WHERE project_id=$1 AND user_id=lumen_uid() AND watch_project").bind(project).fetch_optional(tx.connection()).await?;
    if config.revision.as_i64() != Some(i64::from(revision.unwrap_or(0))) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Mitdenken wurde inzwischen geändert. Bitte neu lesen.",
        ));
    }
    selected_sources(tx, Some(project), config, true, None, None).await?;
    Ok(())
}

/// The preview of a configuration with what its sources' servers answered.
async fn previewed(
    tx: &mut RequestTransaction,
    project: Uuid,
    mut config: WatchConfig,
    remote: &ExternalSnapshots,
) -> Result<Value, ApiError> {
    let selected = selected_sources(tx, Some(project), &config, false, Some(remote), None).await?;
    config.source_ids = selected.ids;
    let sources = selected
        .sources
        .iter()
        .map(|s| json!({"id":s["id"],"title":s["title"],"kind":s["kind"],"revision":s["revision"]}))
        .collect::<Vec<_>>();
    Ok(
        json!({"project_id":project,"configuration":config,"snapshot":selected.snapshot,"sources":sources,"active":false}),
    )
}

pub(crate) async fn validate_snapshot(
    db: &Database,
    tx: &mut RequestTransaction,
    project: Option<Uuid>,
    routine: &Value,
    expected: &Value,
) -> Result<(), ApiError> {
    let revision = if let Some(project) = project {
        let row = project_collections::current(tx, project).await?;
        if !matches!(row["role"].as_str(), Some("manager" | "editor")) {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Mitdenken benötigt weiterhin Bearbeitungsrechte am Projekt.",
            ));
        }
        expected["project"]
            .as_array()
            .and_then(|rows| rows.iter().find(|row| row["id"] == json!(project)))
            .ok_or_else(invalid)?["revision"]
            .clone()
    } else {
        json!(0)
    };
    let config = parse_config(json!({
        "revision":0,"project_revision":revision,"enabled":true,
        "source_ids":routine["source_ids"],"prompt":routine["prompt"],
        "timezone":"UTC"
    }))?;
    let remote = ExternalSnapshots {
        db: db.clone(),
        values: Default::default(),
        mail: Default::default(),
    };
    if selected_sources(tx, project, &config, false, Some(&remote), Some(expected))
        .await?
        .snapshot
        != *expected
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Quellen inzwischen geändert. Bitte die nächste Prüfung abwarten.",
        ));
    }
    Ok(())
}

pub(crate) async fn read_proposal(
    State(db): State<Database>,
    Path((project, id)): Path<(Uuid, Uuid)>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = project_collections::begin(&db, &headers, &Method::GET, &uri).await?;
    let row:Option<(Uuid,SqlJson<Value>)>=sqlx::query_as("SELECT task_id,result FROM assistant_tool_calls WHERE id=$1 AND actor_id=lumen_uid() AND name='lumen_project_watch_propose' AND state='completed' AND result->>'project_id'=$2").bind(id).bind(project.to_string()).fetch_optional(tx.connection()).await?;
    let (task, saved) = row.ok_or(ApiError(StatusCode::NOT_FOUND, "Vorschlag nicht gefunden."))?;
    if let Device::Desktop { id, app } = &tx.session.device {
        if app != "projects" {
            return Err(ApiError(StatusCode::FORBIDDEN, crate::task_read::DENIED));
        }
        let id = *id;
        sqlx::query("SELECT lumen_lock_project_chat_device($1,NULL)")
            .bind(id)
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
        let allowed:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks t JOIN project_chat_contexts p ON p.task_id=t.id WHERE t.id=$1 AND t.actor_id=lumen_uid() AND p.project_id=$2)").bind(task).bind(project).fetch_one(tx.connection()).await?;
        if !allowed {
            return Err(ApiError(
                StatusCode::NOT_FOUND,
                "Dieses Gespräch gehört nicht zum Projekt.",
            ));
        }
        sqlx::query("SELECT lumen_lock_project_chat_task($1,$2)")
            .bind(task)
            .bind(db.origin())
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    } else {
        crate::task_read::text(&mut tx, task, db.origin()).await?;
    }
    let result = preview(
        &db,
        &mut tx,
        project,
        parse_config(saved.0["configuration"].clone())?,
        crate::mail_folders::Principal::Project(&headers, project),
    )
    .await?;
    if result["snapshot"] != saved.0["snapshot"] {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die vorgeschlagenen Quellen haben sich geändert. Bitte neu planen.",
        ));
    }
    tx.commit().await?;
    Ok(Json(result))
}

async fn mcp_current(
    tx: &mut RequestTransaction,
    project: Uuid,
    id: Uuid,
) -> Result<(Value, Value), ApiError> {
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(s)||jsonb_build_object('data_owner',lumen_data_key(s.data_owner)) FROM service_access s WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked FOR SHARE").bind(id).fetch_optional(tx.connection()).await?;
    let row = row
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Die MCP-Verbindung ist nicht verfügbar.",
        ))?
        .0;
    if row["data_owner"] != json!(crate::file_upload::Owner(tx.session.id, None).key()) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Die MCP-Verbindung ist nicht persönlich zugeordnet.",
        ));
    }
    let cfg = crate::service_config::config(&row)?;
    if cfg["kind"] != "remote_mcp" || cfg["enabled"] != true || cfg["allow_tools"] != true {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Diese Remote-MCP-Verbindung ist nicht mehr freigegeben.",
        ));
    }
    if cfg["project_ids"]
        .as_array()
        .is_none_or(|ids| !ids.contains(&json!(project)))
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diesen Dienst zuerst ausdrücklich für das Projekt freigeben.",
        ));
    }
    let origin = row["origin"].as_str().ok_or_else(invalid)?;
    let configured = std::env::var("LUMEN_SERVICE_ORIGINS")
        .unwrap_or_default()
        .split(',')
        .any(|v| v == origin);
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let listed: Option<String> = sqlx::query_scalar(
        "SELECT origin FROM service_origins WHERE origin=$1 AND purpose='service' FOR SHARE",
    )
    .bind(origin)
    .fetch_optional(tx.connection())
    .await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    if !configured && listed.is_none() {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieses Dienstziel ist nicht mehr freigegeben.",
        ));
    }
    crate::service_config::endpoint(
        if cfg["vault_ref"].is_object() {
            origin
        } else {
            cfg["url"].as_str().ok_or_else(invalid)?
        },
        origin,
        cfg["allow_plaintext"] == true,
    )
    .await?;
    Ok((row, cfg))
}

async fn control_external(
    tx: &mut RequestTransaction,
    project: Option<Uuid>,
    selection: &Value,
) -> Result<(), ApiError> {
    let id = selection[match selection["kind"].as_str() {
        Some("calendar") => "calendar_id",
        Some("inbox") => "account_id",
        _ => "connection_id",
    }]
    .as_str()
    .and_then(|s| s.parse::<Uuid>().ok())
    .ok_or_else(invalid)?;
    match selection["kind"].as_str() {
        Some("calendar") => {
            crate::calendar_read::guard(tx, id).await?;
        }
        Some("inbox") => {
            sqlx::query("SELECT lumen_lock_inbox_task($1)")
                .bind(crate::task_read::device(tx))
                .execute(tx.connection())
                .await
                .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
            let target:Option<Uuid>=sqlx::query_scalar("SELECT imap_target FROM mail_accounts WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked FOR SHARE").bind(id).fetch_optional(tx.connection()).await?;
            let target =
                target.ok_or(ApiError(StatusCode::NOT_FOUND, "Mailkonto nicht gefunden."))?;
            sqlx::query("RESET ROLE").execute(tx.connection()).await?;
            let available:Option<Uuid>=sqlx::query_scalar("SELECT id FROM mail_targets WHERE id=$1 AND protocol='imap' AND NOT revoked FOR SHARE").bind(target).fetch_optional(tx.connection()).await?;
            sqlx::query("SET LOCAL ROLE lumen_app")
                .execute(tx.connection())
                .await?;
            if available.is_none() {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Dieses Mailziel ist nicht freigegeben.",
                ));
            }
        }
        Some("mcp") => {
            mcp_current(tx, project.ok_or_else(invalid)?, id).await?;
        }
        _ => return Err(invalid()),
    }
    Ok(())
}

async fn control_sources(
    tx: &mut RequestTransaction,
    project: Option<Uuid>,
    row: &Value,
) -> Result<(), ApiError> {
    let root = if let Some(project) = project {
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(format!("project:{project}"))
            .execute(tx.connection())
            .await?;
        let root: i32 =
            sqlx::query_scalar("SELECT revision FROM project_items WHERE id=$1 AND project_id=$1")
                .bind(project)
                .fetch_optional(tx.connection())
                .await?
                .ok_or_else(invalid)?;
        root
    } else {
        0
    };
    let mut config = row.clone();
    config
        .as_object_mut()
        .ok_or_else(invalid)?
        .retain(|key, _| {
            [
                "revision",
                "enabled",
                "source_ids",
                "prompt",
                "timezone",
                "interval_minutes",
                "preparation",
            ]
            .contains(&key.as_str())
        });
    config["project_revision"] = json!(root);
    selected_sources(tx, project, &parse_config(config)?, true, None, None).await?;
    Ok(())
}

pub(crate) async fn control_receipt(
    tx: &mut RequestTransaction,
    receipt: &Value,
) -> Result<(), ApiError> {
    if receipt["state"] != "completed"
        || !matches!(
            receipt["name"].as_str(),
            Some("lumen_observation_control" | "lumen_project_watch_control")
        )
    {
        return Ok(());
    }
    let args = &receipt["arguments"];
    let parse = |value: &Value| {
        value
            .as_str()
            .map(|s| s.parse::<Uuid>().map_err(|_| invalid()))
            .transpose()
    };
    let project = parse(&args["project_id"])?;
    let identity = parse(&args["id"])?;
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(r) FROM routines r WHERE user_id=lumen_uid() AND watch_project AND (($1::uuid IS NULL AND id=$2 AND project_id IS NULL) OR project_id=$1) FOR SHARE").bind(project).bind(identity).fetch_optional(tx.connection()).await?;
    let row = row
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Beobachtung nicht gefunden.",
        ))?
        .0;
    if let Some(project) = project {
        project_collections::writable(tx, project).await?;
    }
    if args["action"] == "schedule" {
        control_sources(tx, project, &row).await?;
    }
    Ok(())
}

pub(crate) async fn control(
    call: &mut crate::access::ToolCall,
    project: Option<Uuid>,
    identity: Option<Uuid>,
    revision: i64,
    action: &str,
    review: Option<&str>,
) -> Result<Value, ApiError> {
    if (action == "schedule") != review.is_some()
        || !matches!(action, "schedule" | "pause")
        || call.task_id().is_none()
        || project.is_some() == identity.is_some()
    {
        return Err(invalid());
    }
    let review = review
        .map(|s| s.parse::<Timestamp>().map_err(|_| invalid()))
        .transpose()?;
    if let Some(review) = review {
        let now = Timestamp::now();
        if review
            < now
                .checked_add(jiff::SignedDuration::from_secs(60))
                .map_err(|_| invalid())?
            || review
                > now
                    .checked_add(jiff::SignedDuration::from_secs(366 * 86400))
                    .map_err(|_| invalid())?
        {
            return Err(invalid());
        }
    }
    let tx = &mut call.request;
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(r) FROM routines r WHERE user_id=lumen_uid() AND watch_project AND (($1::uuid IS NULL AND id=$2 AND project_id IS NULL) OR project_id=$1) FOR UPDATE").bind(project).bind(identity).fetch_optional(tx.connection()).await?;
    let row = row
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Beobachtung nicht gefunden.",
        ))?
        .0;
    if let Some(project) = project {
        let collection = project_collections::current(tx, project).await?;
        if !matches!(collection["role"].as_str(), Some("manager" | "editor")) {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieses Projekt ist nur zum Lesen freigegeben.",
            ));
        }
    }
    if row["revision"].as_i64() != Some(revision) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Beobachtung wurde inzwischen geändert. Bitte neu lesen.",
        ));
    }
    let id = row["id"]
        .as_str()
        .and_then(|s| s.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    if review.is_some() {
        if row["enabled"] != true {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Die Beobachtung ist pausiert. Eine Wiedervorlage aktiviert sie nicht.",
            ));
        }
        control_sources(tx, project, &row).await?;
    }
    let saved:SqlJson<Value>=sqlx::query_scalar("UPDATE routines SET enabled=$2,next_review_at=$3::text::timestamptz,next_run=CASE WHEN $3::text IS NULL THEN next_run ELSE least(next_run,$3::text::timestamptz) END,revision=revision+1 WHERE id=$1 RETURNING to_jsonb(routines)").bind(id).bind(review.is_some()).bind(review.map(utc)).fetch_one(tx.connection()).await?;
    if review.is_some() {
        let owner = crate::file_upload::Owner(tx.session.id, None);
        let base:Option<String>=sqlx::query_scalar("SELECT payload->>'preparation_revision' FROM events WHERE data_owner=$1::text::lumen_data_owner AND kind='observation.rescheduled' AND subject=$2 AND payload->>'revision'=$3 ORDER BY id DESC LIMIT 1").bind(owner.sql()).bind(id.to_string()).bind(revision.to_string()).fetch_optional(tx.connection()).await?;
        let base = base
            .map(|v| v.parse::<i64>().map_err(|_| invalid()))
            .transpose()?
            .unwrap_or(revision);
        crate::drive_edit::event(
            tx,
            &owner,
            "observation.rescheduled",
            json!({"id":id,"revision":saved.0["revision"],"preparation_revision":base}),
        )
        .await?;
    }
    let budget = budget(tx).await?;
    let effective = if let Some(review) = review {
        let when = point(&budget["resumes_at"])?.map_or(review, |resume| review.max(resume));
        let prefs = crate::notification_delivery::settings(tx).await?;
        let (start, end, zone) = prefs.quiet();
        let ready = crate::notification_delivery::quiet(zone, start, end, when)?;
        json!(if ready == when {
            utc(when)
        } else {
            timestamp(ready, jiff::tz::TimeZone::get(zone).map_err(|_| invalid())?)
        })
    } else {
        Value::Null
    };
    Ok(
        json!({"budget":budget,"id":id,"revision":saved.0["revision"],"state":if review.is_some(){"active"}else{"paused"},"next_review_at":review.map(utc),"timezone":saved.0["timezone"],"effective_review_at":effective,"receipt":true,"url":project.map_or_else(||format!("/?app=home&observation={id}"),|project|format!("/?app=projects&project={project}"))}),
    )
}

pub(crate) async fn configure(
    State(db): State<Database>,
    Path(project): Path<Uuid>,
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
    let body = parse_config(value)?;
    let revision = project_collections::item_revision(&body.revision)?;
    crate::telemetry::owned_request(async move {
        let _slot=slot;
        let mcp=tokio::time::timeout(std::time::Duration::from_secs(35),ExternalSnapshots::read(&db,crate::mail_folders::Principal::Project(&headers,project),Some(project),&body)).await.map_err(|_|ApiError(StatusCode::GATEWAY_TIMEOUT,"Die Quellen antworten nicht rechtzeitig."))??;
        let mut tx=project_collections::begin(&db,&headers,&method,&uri).await?;
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))").bind(format!("watch:{}:{project}",tx.session.id)).execute(tx.connection()).await?;
        let row:Option<(Uuid,i32)>=sqlx::query_as("SELECT id,revision FROM routines WHERE project_id=$1 AND user_id=lumen_uid() AND watch_project FOR UPDATE").bind(project).fetch_optional(tx.connection()).await?;
        project_collections::writable(&mut tx,project).await?;
        if i64::from(row.map(|(_,r)|r).unwrap_or(0))!=revision {return Err(ApiError(StatusCode::CONFLICT,"Mitdenken wurde inzwischen geändert. Bitte neu lesen."));}
        let selected=if body.enabled {json!(selected_sources(&mut tx,Some(project),&body,false,Some(&mcp),None).await?.ids)} else {json!(body.source_ids)};
        let id=if let Some((id,_))=row {id}else{
            let id=Uuid::new_v4();
            sqlx::query("INSERT INTO routines(id,user_id,data_owner,project_id,name,kind,prompt,trigger,interval_minutes,cron,timezone,watch_project) VALUES($1,$2,$3::text::lumen_data_owner,$4,'Lumen Mitdenken','assistant','Prüfe die Auswirkungen auf das Projektziel.','document.changed',15,'0 9 * * *',$5,true)").bind(id).bind(tx.session.id).bind(crate::file_upload::Owner(tx.session.id,None).sql()).bind(project).bind(&body.timezone).execute(tx.connection()).await?;
            id
        };
        let preparation=json!({"note_collection":body.preparation.note_collection,"mail_drafts":body.preparation.mail_drafts});
        let row:SqlJson<Value>=sqlx::query_scalar("UPDATE routines SET enabled=$1,source_ids=$2,timezone=$3,interval_minutes=coalesce($4,interval_minutes),prompt=coalesce($5,prompt),preparation=$6,revision=revision+1,next_run=now(),next_review_at=NULL,last_event=0,project_error='' WHERE id=$7 RETURNING to_jsonb(routines)-'data_owner'-'owner_user_id'-'owner_project_id'")
            .bind(body.enabled).bind(SqlJson(selected)).bind(body.timezone).bind(body.interval_minutes).bind(body.prompt.map(|s|s.trim().to_owned())).bind(SqlJson(preparation)).bind(id).fetch_one(tx.connection()).await?;
        let prefs=crate::notification_delivery::settings(&mut tx).await?;
        let result=public(row.0,budget(&mut tx).await?,&prefs)?;tx.commit().await?;Ok(Json(result))
    }).await
}

fn point(value: &Value) -> Result<Option<Timestamp>, ApiError> {
    value
        .as_str()
        .map(|v| v.parse().map_err(|_| invalid()))
        .transpose()
}
pub(crate) fn timestamp(time: Timestamp, zone: jiff::tz::TimeZone) -> String {
    let value = time.to_zoned_datetime(zone);
    let civil = value.datetime().to_string();
    let civil = if let Some((whole, fraction)) = civil.split_once('.') {
        format!("{whole}.{:0<6}", &fraction[..fraction.len().min(6)])
    } else {
        civil
    };
    let offset = value.offset().seconds();
    let seconds = offset.unsigned_abs();
    let mut result = format!(
        "{civil}{}{:02}:{:02}",
        if offset < 0 { '-' } else { '+' },
        seconds / 3600,
        seconds / 60 % 60
    );
    if !seconds.is_multiple_of(60) {
        result.push_str(&format!(":{:02}", seconds % 60));
    }
    result
}
fn utc(time: Timestamp) -> String {
    timestamp(time, jiff::tz::TimeZone::UTC)
}
pub(crate) async fn budget(tx: &mut RequestTransaction) -> Result<Value, ApiError> {
    let max = crate::photo_submit::limit("LUMEN_AUTOMATIC_MODEL_MAX", 512)?;
    let default = crate::photo_submit::limit("LUMEN_AUTOMATIC_MODEL_BUDGET", 96)?;
    if !(1..=4096).contains(&max) || !(1..=4096).contains(&default) {
        return Err(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Das automatische Auftragsbudget ist ungültig konfiguriert.",
        ));
    }
    let user = tx.session.id;
    let preference: Option<(i32, i32)> = sqlx::query_as(
        "SELECT daily_limit,revision FROM automatic_model_preferences WHERE user_id=$1",
    )
    .bind(user)
    .fetch_optional(tx.connection())
    .await?;
    let (limit, revision) = preference
        .map(|(l, r)| (i64::from(l), r))
        .unwrap_or((default, 0));
    let total = limit.min(max);
    let reserve = 8.min(total / 8);
    let regular = total - reserve;
    let rows:Vec<String>=sqlx::query_scalar("SELECT to_jsonb(t.created)#>>'{}' FROM tasks t WHERE t.actor_id=$1 AND t.created>now()-interval '24 hours' AND NOT t.manual_run AND (t.routine_id IS NOT NULL AND t.kind='assistant' OR t.idempotency_key LIKE 'infrastructure-schedule:%' OR t.idempotency_key LIKE 'infrastructure-metric:%' OR t.idempotency_key LIKE 'block:%' AND EXISTS(SELECT 1 FROM code_block_runs b WHERE b.owner_id=t.actor_id AND NOT b.testing AND b.id=CASE WHEN split_part(t.idempotency_key,':',2) ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN split_part(t.idempotency_key,':',2)::uuid END AND b.value->'event'->>'background'='true')) ORDER BY t.created DESC LIMIT $2").bind(user).bind(total).fetch_all(tx.connection()).await?;
    let resume = |count: i64| -> Result<Option<String>, ApiError> {
        rows.get((count - 1) as usize)
            .map(|v| {
                let created = v.parse::<Timestamp>().map_err(|_| invalid())?;
                Ok(utc(created
                    .checked_add(jiff::SignedDuration::from_secs(86400))
                    .map_err(|_| invalid())?))
            })
            .transpose()
    };
    Ok(
        json!({"limit":regular,"remaining":(regular-rows.len() as i64).max(0),"resumes_at":resume(regular)?,"daily_limit":total,"max_limit":max,"reserve":reserve,"priority_remaining":(total-rows.len() as i64).max(0),"priority_resumes_at":resume(total)?,"revision":revision}),
    )
}

/// The stored observation for the page, with its next review after budget and the person's one
/// quiet time (`prefs`, Lumen Notification).
fn public(
    mut row: Value,
    mut budget: Value,
    prefs: &crate::notification_delivery::Delivery,
) -> Result<Value, ApiError> {
    if point(&row["next_review_at"])?.is_some_and(|v| v <= Timestamp::now()) {
        budget["limit"] = budget["daily_limit"].clone();
        budget["remaining"] = budget["priority_remaining"].clone();
        budget["resumes_at"] = budget["priority_resumes_at"].clone();
    }
    let mut effective = Value::Null;
    if row["enabled"] == true
        && let Some(mut review) = point(&row["next_review_at"])?
    {
        if let Some(resume) = point(&budget["priority_resumes_at"])? {
            review = review.max(resume);
        }
        let (start, end, zone) = prefs.quiet();
        let ready = crate::notification_delivery::quiet(zone, start, end, review)?;
        effective = if ready == review {
            json!(utc(ready))
        } else {
            json!(timestamp(
                ready,
                jiff::tz::TimeZone::get(zone).map_err(|_| invalid())?
            ))
        };
    }
    row["budget"] = budget;
    row["effective_review_at"] = effective;
    Ok(crate::drive::public_row(SqlJson(row)))
}

pub(crate) async fn configuration(
    State(db): State<Database>,
    Path(project): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let project = project.parse::<Uuid>().map_err(|_| invalid())?;
    let mut tx = project_collections::begin(&db, &headers, &Method::GET, &uri).await?;
    project_collections::current(&mut tx, project).await?;
    let result = configuration_value(&mut tx, project).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn configuration_value(
    tx: &mut RequestTransaction,
    project: Uuid,
) -> Result<Value, ApiError> {
    let row:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT to_jsonb(r)-'data_owner'-'owner_user_id'-'owner_project_id' FROM routines r WHERE project_id=$1 AND watch_project AND user_id=lumen_uid()").bind(project).fetch_optional(tx.connection()).await?;
    let mut latest = Value::Null;
    let routine = if let Some(row) = row {
        let id = row.0["id"]
            .as_str()
            .and_then(|v| v.parse::<Uuid>().ok())
            .ok_or_else(invalid)?;
        let value:Option<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'state',state,'error',error,'created',created) FROM tasks WHERE routine_id=$1 ORDER BY created DESC LIMIT 1").bind(id).fetch_optional(tx.connection()).await?;
        latest = value.map(crate::drive::public_row).unwrap_or(Value::Null);
        public(
            row.0,
            budget(tx).await?,
            &crate::notification_delivery::settings(tx).await?,
        )?
    } else {
        Value::Null
    };
    let root: Option<(String, i32)> =
        sqlx::query_as("SELECT goal,revision FROM project_items WHERE id=$1 AND project_id=$1")
            .bind(project)
            .fetch_optional(tx.connection())
            .await?;
    let (goal, revision) = root.unwrap_or((String::new(), 0));
    Ok(json!({"routine":routine,"latest":latest,"goal":goal,"project_revision":revision}))
}

fn personal_config(mut value: Value) -> Result<(String, WatchConfig), ApiError> {
    let object = value.as_object_mut().ok_or_else(invalid)?;
    if object.contains_key("project_revision") {
        return Err(invalid());
    }
    let title = object
        .remove("title")
        .and_then(|v| v.as_str().map(str::to_owned))
        .ok_or_else(invalid)?;
    if title.trim().is_empty() || title.chars().count() > 100 || title.contains('\0') {
        return Err(invalid());
    }
    object.insert("project_revision".into(), json!(0));
    let config = parse_config(value)?;
    if config.prompt.is_none() || config.source_ids.iter().any(|s| s["kind"] == "mcp") {
        return Err(invalid());
    }
    Ok((title, config))
}

async fn personal_preview(
    db: &Database,
    tx: &mut RequestTransaction,
    id: Uuid,
    title: String,
    config: WatchConfig,
    principal: crate::mail_folders::Principal<'_>,
) -> Result<Value, ApiError> {
    personal_previewable(tx, id, &config).await?;
    let remote = external(db, principal, None, &config).await?;
    personal_previewed(tx, id, title, config, &remote).await
}

/// What the preview of a personal topic checks before the sources' servers are asked.
async fn personal_previewable(
    tx: &mut RequestTransaction,
    id: Uuid,
    config: &WatchConfig,
) -> Result<(), ApiError> {
    if !config.enabled {
        return Err(invalid());
    }
    let revision:Option<i32>=sqlx::query_scalar("SELECT revision FROM routines WHERE id=$1 AND user_id=lumen_uid() AND watch_project AND project_id IS NULL").bind(id).fetch_optional(tx.connection()).await?;
    if config.revision.as_i64() != Some(i64::from(revision.unwrap_or(0))) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Das Thema wurde inzwischen geändert.",
        ));
    }
    selected_sources(tx, None, config, true, None, None).await?;
    Ok(())
}

/// The preview of a personal topic with what its sources' servers answered.
async fn personal_previewed(
    tx: &mut RequestTransaction,
    id: Uuid,
    title: String,
    mut config: WatchConfig,
    remote: &ExternalSnapshots,
) -> Result<Value, ApiError> {
    let selected = selected_sources(tx, None, &config, false, Some(remote), None).await?;
    config.source_ids = selected.ids;
    let mut value = serde_json::to_value(config).map_err(|_| invalid())?;
    let fields = value.as_object_mut().ok_or_else(invalid)?;
    fields.remove("project_revision");
    fields.insert("title".into(), json!(title));
    let sources = selected
        .sources
        .into_iter()
        .filter(|s| matches!(s["kind"].as_str(), Some("note" | "file")))
        .map(|s| json!({"id":s["id"],"title":s["title"],"kind":s["kind"],"revision":s["revision"]}))
        .collect::<Vec<_>>();
    Ok(
        json!({"id":id,"configuration":value,"snapshot":selected.snapshot,"active":false,"sources":sources}),
    )
}

/// `lumen_observation_propose`. As for a project: the sources' own servers answer while no lock
/// is held on the task, and the call is proven again before the proposal is read in Lumen.
pub(crate) async fn propose_personal(
    db: &Database,
    mut call: crate::access::ToolCall,
    proof: &[u8],
    id: Uuid,
    value: Value,
) -> Result<Value, ApiError> {
    let (title, config) = personal_config(value)?;
    personal_previewable(&mut call.request, id, &config).await?;
    let principal = crate::mail_folders::Principal::Observation(call.request.session.id, None);
    let asked = external(db, principal, None, &config);
    let (mut call, remote) = crate::tool::unlocked(db, call, proof, asked).await?;
    crate::project_tool::scope(&mut call, None, false, db.origin()).await?;
    personal_previewable(&mut call.request, id, &config).await?;
    let value = personal_previewed(&mut call.request, id, title, config, &remote).await?;
    call.finish().await?;
    Ok(value)
}

pub(crate) async fn personal_proposal(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = personal_session(&db, &headers, &Method::GET).await?;
    let row:Option<(Uuid,SqlJson<Value>)>=sqlx::query_as("SELECT task_id,result FROM assistant_tool_calls WHERE id=$1 AND actor_id=lumen_uid() AND name='lumen_observation_propose' AND state='completed'").bind(id).fetch_optional(tx.connection()).await?;
    let (task, saved) = row.ok_or(ApiError(StatusCode::NOT_FOUND, "Vorschlag nicht gefunden."))?;
    crate::task_read::text(&mut tx, task, db.origin()).await?;
    let id = saved.0["id"]
        .as_str()
        .and_then(|s| s.parse().ok())
        .ok_or_else(invalid)?;
    let (title, config) = personal_config(saved.0["configuration"].clone())?;
    let value = personal_preview(
        &db,
        &mut tx,
        id,
        title,
        config,
        crate::mail_folders::Principal::Personal(&headers),
    )
    .await?;
    if value["snapshot"] != saved.0["snapshot"] {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Quellen wurden inzwischen geändert. Bitte neu planen.",
        ));
    }
    tx.commit().await?;
    Ok(Json(value))
}

pub(crate) async fn configure_personal(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, value, slot) =
        crate::notes::input(&db, request, 64 * 1024, Some(Scope::Area("tasks")), "tasks").await?;
    let (title, config) = personal_config(value)?;
    crate::telemetry::owned_request(async move {
        let _slot=slot;
        let remote=tokio::time::timeout(std::time::Duration::from_secs(35),ExternalSnapshots::read(&db,crate::mail_folders::Principal::Personal(&headers),None,&config)).await.map_err(|_|ApiError(StatusCode::GATEWAY_TIMEOUT,"Die Quellen antworten nicht rechtzeitig."))??;
        let mut tx=personal_session(&db,&headers,&method).await?;
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))").bind(format!("observation:{id}")).execute(tx.connection()).await?;
        let revision:Option<i32>=sqlx::query_scalar("SELECT revision FROM routines WHERE id=$1 AND user_id=lumen_uid() AND watch_project AND project_id IS NULL FOR UPDATE").bind(id).fetch_optional(tx.connection()).await?;
        if config.revision.as_i64()!=Some(i64::from(revision.unwrap_or(0))) {return Err(ApiError(StatusCode::CONFLICT,"Das Thema wurde inzwischen geändert. Bitte neu laden."))}
        let sources=if config.enabled {selected_sources(&mut tx,None,&config,false,Some(&remote),None).await?.ids} else {config.source_ids};
        if revision.is_none() {
            let saved:Option<Uuid>=sqlx::query_scalar("INSERT INTO routines(id,user_id,data_owner,name,kind,prompt,trigger,interval_minutes,cron,timezone,watch_project) VALUES($1,$2,$3::text::lumen_data_owner,$4,'assistant',$5,'document.changed',15,'0 9 * * *',$6,true) ON CONFLICT(id) DO NOTHING RETURNING id")
                .bind(id).bind(tx.session.id).bind(crate::file_upload::Owner(tx.session.id,None).sql()).bind(title.trim()).bind(config.prompt.as_deref().ok_or_else(invalid)?.trim()).bind(&config.timezone).fetch_optional(tx.connection()).await?;
            saved.ok_or(ApiError(StatusCode::NOT_FOUND,"Thema nicht verfügbar."))?;
        }
        let row:SqlJson<Value>=sqlx::query_scalar("UPDATE routines SET name=$2,prompt=$3,enabled=$4,source_ids=$5,timezone=$6,interval_minutes=coalesce($7,interval_minutes),revision=revision+1,preparation=$8,next_run=now(),next_review_at=NULL,last_event=0,project_error='' WHERE id=$1 RETURNING to_jsonb(routines)-'data_owner'-'owner_user_id'-'owner_project_id'")
            .bind(id).bind(title.trim()).bind(config.prompt.as_deref().ok_or_else(invalid)?.trim()).bind(config.enabled).bind(SqlJson(sources)).bind(config.timezone).bind(config.interval_minutes).bind(SqlJson(json!({"note_collection":config.preparation.note_collection,"mail_drafts":config.preparation.mail_drafts}))).fetch_one(tx.connection()).await?;
        let prefs=crate::notification_delivery::settings(&mut tx).await?;
        let value=public(row.0,budget(&mut tx).await?,&prefs)?;tx.commit().await?;Ok(Json(value))
    }).await
}

pub(crate) async fn personal_session(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    let tx = db.begin(headers, method, Scope::Area("tasks")).await?;
    if matches!(tx.session.device, Device::Desktop { .. }) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieses Thema ist für die App nicht freigegeben.",
        ));
    }
    Ok(tx)
}

pub(crate) async fn observations(
    State(db): State<Database>,
    headers: HeaderMap,
    Query(parameters): Query<std::collections::HashMap<String, String>>,
) -> Result<Json<Value>, ApiError> {
    let offset = project_collections::offset(parameters.get("offset"))?;
    let mut tx = personal_session(&db, &headers, &Method::GET).await?;
    let result = observations_values(&mut tx, offset).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn observations_values(
    tx: &mut RequestTransaction,
    offset: i64,
) -> Result<Value, ApiError> {
    if !(0..=5000).contains(&offset) {
        return Err(invalid());
    }
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'name',name,'prompt',prompt,'enabled',enabled,'revision',revision,'source_ids',source_ids,'timezone',timezone,'interval_minutes',interval_minutes,'project_error',project_error,'project_id',project_id,'preparation',preparation,'next_review_at',next_review_at,'next_run',next_run) FROM routines WHERE user_id=lumen_uid() AND watch_project ORDER BY created DESC,id DESC LIMIT 51 OFFSET $1").bind(offset).fetch_all(tx.connection()).await?;
    let budget = budget(tx).await?;
    let prefs = crate::notification_delivery::settings(tx).await?;
    let next = (rows.len() > 50).then_some(offset + 50);
    let items = rows
        .into_iter()
        .take(50)
        .map(|r| public(r.0, budget.clone(), &prefs))
        .collect::<Result<Vec<_>, _>>()?;
    Ok(json!({"items":items,"budget":budget,"next_offset":next}))
}

pub(crate) async fn observation(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = personal_session(&db, &headers, &Method::GET).await?;
    let result = observation_value(&mut tx, id).await?;
    tx.commit().await?;
    Ok(Json(result))
}

pub(crate) async fn observation_value(
    tx: &mut RequestTransaction,
    id: Uuid,
) -> Result<Value, ApiError> {
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(r)-'data_owner'-'owner_user_id'-'owner_project_id' FROM routines r WHERE id=$1 AND user_id=lumen_uid() AND watch_project AND project_id IS NULL").bind(id).fetch_optional(tx.connection()).await?;
    let row = row
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Thema nicht gefunden."))?
        .0;
    let selected = row["source_ids"].as_array().ok_or_else(invalid)?;
    let ids = selected
        .iter()
        .filter_map(|v| v.as_str())
        .map(|v| v.parse::<Uuid>().map_err(|_| invalid()))
        .collect::<Result<Vec<_>, _>>()?;
    if matches!(tx.session.device, Device::Mobile(_) | Device::Paired(_)) {
        let kinds: Vec<(Uuid,String)> = sqlx::query_as("SELECT id,'notes'::text FROM documents WHERE id=ANY($1) UNION ALL SELECT id,'projects'::text FROM project_items WHERE id=ANY($1) AND kind='manual' UNION ALL SELECT a.id,'drive'::text FROM files a JOIN files f ON a.family=f.family AND a.data_owner=f.data_owner WHERE a.id=ANY($1) AND f.current AND NOT a.trashed AND NOT f.trashed AND f.purpose='user'").bind(&ids).fetch_all(tx.connection()).await?;
        let local = ids.iter().flat_map(|id| {
            let mut areas = kinds
                .iter()
                .filter(|(key, _)| key == id)
                .map(|(_, area)| {
                    if area == "notes" && matches!(tx.session.device, Device::Paired(_)) {
                        "memory"
                    } else {
                        area.as_str()
                    }
                })
                .collect::<Vec<_>>();
            if areas.is_empty() {
                areas.push("drive");
            }
            areas
        });
        let external = selected.iter().filter(|v| v.is_object()).map(|v| {
            if v["kind"] == "mcp" {
                "services"
            } else {
                "inbox"
            }
        });
        if local
            .chain(external)
            .any(|area| !tx.session.capabilities.iter().any(|c| c == area))
        {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Eine Quellfähigkeit ist für dieses Gerät nicht freigegeben.",
            ));
        }
    }
    let sources: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'kind','note','revision',revision) FROM documents WHERE id=ANY($1) AND NOT deleted AND ai_allowed UNION ALL SELECT jsonb_build_object('id',a.id,'title',f.name,'kind','file','revision',f.version) FROM files a JOIN files f ON a.family=f.family AND a.data_owner=f.data_owner WHERE a.id=ANY($1) AND f.current AND NOT a.trashed AND NOT f.trashed AND f.purpose='user'").bind(&ids).fetch_all(tx.connection()).await?;
    let prefs = crate::notification_delivery::settings(tx).await?;
    let mut result = public(row, budget(tx).await?, &prefs)?;
    result["sources"] = json!(sources.into_iter().map(|v| v.0).collect::<Vec<_>>());
    Ok(result)
}

#[cfg(test)]
mod tests {
    #[test]
    fn times_keep_python_microseconds_and_complete_offset() {
        let value = "2026-11-08T07:00:00.1234Z".parse().unwrap();
        assert_eq!(super::utc(value), "2026-11-08T07:00:00.123400+00:00");
        assert_eq!(
            super::timestamp(value, jiff::tz::TimeZone::get("Europe/Zurich").unwrap()),
            "2026-11-08T08:00:00.123400+01:00"
        );
    }
}
