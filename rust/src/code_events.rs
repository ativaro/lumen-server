//! Event catalogue, real source pickers and the event test of saved typed automations.
//! Sources are read through the existing Inbox, calendar and trigger readers.
use crate::{
    access::{Database, Device, RequestTransaction},
    api::{ApiError, invalid},
    code_content::Principal,
    code_library::{Route, begin, bound, identity, locked},
    code_plan::config,
    code_workflow::Lookup,
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use futures_util::FutureExt;
use serde::Deserialize;
use serde_json::{Map, Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

const APP_DENIED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Dieser Zugriff ist für die Lumen-App-Sitzung nicht freigegeben.",
);
const AREA_DENIED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Dieser Ereignisbereich ist für das Gerät nicht freigegeben.",
);
const SETUP: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Bitte die Quelle und alle Aktionen einrichten.",
);
fn missing(text: &'static str) -> ApiError {
    ApiError(StatusCode::NOT_FOUND, text)
}
fn unprocessable(text: &'static str) -> ApiError {
    ApiError(StatusCode::UNPROCESSABLE_ENTITY, text)
}

/// Category, title, trigger kinds and the device area that admits it.
const CATEGORIES: [(&str, &str, &[&str], &str); 8] = [
    ("file", "Datei", &["file", "folder"], "drive"),
    ("message", "Nachricht", &["message"], "inbox"),
    ("calendar", "Termin", &["calendar"], "inbox"),
    ("project", "Projekt", &["project"], "projects"),
    ("note", "Notes", &["note"], "notes"),
    ("service", "Dienst", &["service"], "services"),
    ("clock", "Zeitplan", &["clock"], "code"),
    ("manual", "Manuell", &[], "code"),
];
fn area(category: &str) -> Result<&'static str, ApiError> {
    CATEGORIES
        .iter()
        .find(|c| c.0 == category)
        .map(|c| c.3)
        .ok_or_else(invalid)
}
fn uuid(value: &Value) -> Result<Uuid, ApiError> {
    value
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(invalid)
}
/// Python truthiness of an example field.
fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(v) => *v,
        Value::Number(n) => n.as_f64().is_some_and(|v| v != 0.0),
        Value::String(v) => !v.is_empty(),
        Value::Array(v) => !v.is_empty(),
        Value::Object(v) => !v.is_empty(),
    }
}
fn text<'a>(value: &'a Value, key: &str) -> &'a str {
    value[key].as_str().unwrap_or("")
}

/// The Code web client, Mobile (Code and Tasks) and the Inbox app's Code grant reach events.
async fn open(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    uri: &Uri,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = begin(db, headers, method, uri, Route::List).await?;
    match &tx.session.device {
        Device::Browser => {}
        Device::Desktop { app, .. } if app.as_str() == "inbox" => {}
        Device::Mobile(id) => {
            let id = *id;
            if !tx.session.capabilities.iter().any(|v| v == "tasks") {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Diese Gerätefähigkeit ist nicht freigegeben.",
                ));
            }
            sqlx::query("SELECT lumen_lock_mobile($1,'tasks')")
                .bind(id)
                .execute(tx.connection())
                .await
                .map_err(|e| crate::task_read::policy(e, "Die Gerätefreigabe wurde entzogen."))?;
        }
        _ => return Err(APP_DENIED),
    }
    Ok(tx)
}

/// A device capability probe that never aborts the transaction; pickers only classify.
async fn permitted(
    tx: &mut RequestTransaction,
    principal: Principal,
    area: &str,
) -> Result<bool, ApiError> {
    let Some(device) = principal.device else {
        return Ok(true);
    };
    let actor = tx.session.id;
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let allowed: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM devices d JOIN users u ON u.id=d.user_id WHERE d.id=$1 AND d.user_id=$2 AND NOT d.revoked AND u.active AND $3=ANY(d.capabilities) AND (d.kind!='mobile' OR EXISTS(SELECT 1 FROM sessions s WHERE s.device_id=d.id AND s.expires>clock_timestamp())))")
        .bind(device).bind(actor).bind(area).fetch_one(tx.connection()).await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    Ok(allowed)
}
/// Drive and Photos candidates of a bound Code device (otherwise both are readable).
async fn file_areas(
    tx: &mut RequestTransaction,
    principal: Principal,
) -> Result<(bool, bool), ApiError> {
    if !principal.bound {
        return Ok((true, true));
    }
    let artifacts = permitted(tx, principal, "artifacts").await?;
    let drive = artifacts && permitted(tx, principal, "drive").await?;
    let photos = artifacts && permitted(tx, principal, "photos").await?;
    Ok((drive, photos))
}
async fn list(tx: &mut RequestTransaction, sql: &'static str) -> Result<Vec<Value>, ApiError> {
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(sql).fetch_all(tx.connection()).await?;
    Ok(rows.into_iter().map(|r| r.0).collect())
}
async fn selections(
    tx: &mut RequestTransaction,
    category: &str,
    principal: Principal,
) -> Result<Vec<Value>, ApiError> {
    if !permitted(tx, principal, area(category)?).await? {
        return Ok(vec![]);
    }
    match category {
        "file" => {
            let (drive, photos) = file_areas(tx, principal).await?;
            let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',name,'revision',version) FROM files WHERE purpose='user' AND current AND NOT trashed AND CASE WHEN lumen_photo_contains(data_owner,folder_id) THEN $1 ELSE $2 END ORDER BY name,id LIMIT 100")
                .bind(photos).bind(drive).fetch_all(tx.connection()).await?;
            Ok(rows.into_iter().map(|r| r.0).collect())
        }
        "note" => list(tx, "SELECT jsonb_build_object('id',id,'title',title,'revision',revision) FROM documents WHERE kind='note' AND NOT deleted AND ai_allowed ORDER BY title,id LIMIT 100").await,
        "project" => list(tx, "SELECT jsonb_build_object('id',id,'title',title,'revision',revision) FROM project_collections WHERE NOT archived ORDER BY title,id LIMIT 100").await,
        "message" => list(tx, "SELECT jsonb_build_object('id',id,'title',title) FROM mail_accounts WHERE user_id=lumen_uid() AND NOT revoked ORDER BY title,id LIMIT 10").await,
        "calendar" => list(tx, "SELECT jsonb_build_object('id',id,'title',title) FROM calendar_accounts WHERE user_id=lumen_uid() AND NOT revoked ORDER BY title,id LIMIT 10").await,
        "service" => list(tx, "SELECT jsonb_build_object('id',id,'title',title,'revision',revision) FROM service_access WHERE user_id=lumen_uid() AND NOT revoked ORDER BY title,id LIMIT 100").await,
        _ => Ok(vec![]),
    }
}
/// Own and connected calendars a trigger may observe.
async fn calendars(tx: &mut RequestTransaction) -> Result<Vec<Value>, ApiError> {
    Ok(crate::calendar_shared::overview_in(tx, false)
        .await?
        .into_iter()
        .filter(|r| r["archived"] != true && r["role"] != "invited")
        .collect())
}

pub(crate) async fn catalog(
    State(db): State<Database>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let mut tx = open(&db, &headers, &Method::GET, &uri).await?;
    let (principal, _) = bound(&mut tx).await?;
    let mut categories = vec![];
    for (id, title, kinds, area) in CATEGORIES {
        let mut sources = selections(&mut tx, id, principal).await?;
        let allowed = permitted(&mut tx, principal, area).await?;
        if id == "calendar" && allowed {
            sources = calendars(&mut tx).await?;
        }
        if id == "service" {
            for source in &mut sources {
                let service = uuid(&source["id"])?;
                let ready: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM code_service_inputs i JOIN code_service_events e ON e.service_id=i.service_id AND e.service_revision=i.service_revision AND e.input_revision=i.revision WHERE i.service_id=$1 AND i.service_revision=$2)")
                    .bind(service).bind(source["revision"].as_i64().ok_or_else(invalid)? as i32).fetch_one(tx.connection()).await?;
                source["available"] = json!(ready);
                source["requires_setup"] = json!(!ready);
                source["setup"] = json!(format!("/api/code-library/service-inputs/{service}"));
            }
        }
        let available = allowed && (!sources.is_empty() || matches!(id, "clock" | "manual"));
        categories.push(json!({"id":id,"title":title,"trigger_kinds":kinds,"available":available,"requires_setup":!available,"sources":sources,"setup":area}));
    }
    tx.commit().await?;
    Ok(Json(json!({"version":1,"categories":categories})))
}

pub(crate) struct Selection {
    category: String,
    account_id: Option<Uuid>,
    folder_id: Option<Uuid>,
    project_id: Option<Uuid>,
    calendar_id: Option<Uuid>,
    unified: bool,
    mailbox: String,
    calendar: String,
}
fn selection(params: &HashMap<String, String>) -> Result<Selection, ApiError> {
    let id = |key: &str| params.get(key).map(|v| identity(v)).transpose();
    let bounded = |key: &str| {
        let value = params.get(key).cloned().unwrap_or_default();
        (value.chars().count() <= 2000)
            .then_some(value)
            .ok_or_else(invalid)
    };
    let category = params.get("category").cloned().unwrap_or_default();
    if !matches!(
        category.as_str(),
        "file" | "note" | "project" | "message" | "calendar" | "service"
    ) {
        return Err(invalid());
    }
    let unified = match params
        .get("unified")
        .map(|v| v.to_ascii_lowercase())
        .as_deref()
    {
        None => false,
        Some("1" | "true" | "t" | "yes" | "y" | "on") => true,
        Some("0" | "false" | "f" | "no" | "n" | "off") => false,
        Some(_) => return Err(invalid()),
    };
    Ok(Selection {
        category,
        account_id: id("account_id")?,
        folder_id: id("folder_id")?,
        project_id: id("project_id")?,
        calendar_id: id("calendar_id")?,
        unified,
        mailbox: bounded("mailbox")?,
        calendar: bounded("calendar")?,
    })
}
fn calendar_items(rows: &[Value], trigger: &Value) -> Vec<Value> {
    rows.iter()
        .map(|v| {
            let mut trigger = trigger.clone();
            trigger["sample"] = json!({"uid":v["uid"],"start":v["start"]});
            json!({"id":format!("{}:{}",text(v,"uid"),text(v,"start")),"title":v["title"],"config":{"kind":"calendar","text":"","trigger":trigger}})
        })
        .collect()
}

/// What a step of the source picker asks a mailbox or a calendar's server: the calendar or the
/// connection; the mailbox and the calendar's path are the selection's.
#[derive(PartialEq)]
enum Remote {
    Unified(Uuid),
    Folders(Uuid),
    Messages(Uuid),
    Calendars(Uuid),
    Events(Uuid),
}
enum Step {
    Told(Value),
    Asks(Remote),
}

/// One step of the source picker; remote reads use the native Inbox and calendar readers.
async fn picker(
    db: &Database,
    tx: &mut RequestTransaction,
    principal: Principal,
    q: &Selection,
) -> Result<Value, ApiError> {
    match step(tx, principal, q).await? {
        Step::Told(value) => Ok(value),
        Step::Asks(remote) => {
            let actor = tx.session.id;
            let reader = crate::mail_folders::Principal::Actor(actor);
            asked(db, reader, actor, q, &remote).await
        }
    }
}

/// The picker's checks and what it reads in Lumen itself.
async fn step(
    tx: &mut RequestTransaction,
    principal: Principal,
    q: &Selection,
) -> Result<Step, ApiError> {
    let category = q.category.as_str();
    let mut allowed = selections(tx, category, principal).await?;
    if !permitted(tx, principal, area(category)?).await? {
        return Err(AREA_DENIED);
    }
    if category == "calendar" && (q.unified || q.calendar_id.is_some()) {
        let choices = calendars(tx).await?;
        let Some(id) = q.calendar_id else {
            let items = choices
                .iter()
                .map(|r| json!({"id":r["id"],"title":r["title"]}))
                .collect::<Vec<_>>();
            return Ok(Step::Told(json!({"step":"calendar","items":items})));
        };
        if !choices.iter().any(|r| r["id"] == json!(id)) {
            return Err(missing("Kalender nicht verfügbar."));
        }
        return Ok(Step::Asks(Remote::Unified(id)));
    }
    if matches!(category, "file" | "note" | "project") {
        let (mut folders, mut folder) = (vec![], None);
        if category == "file" {
            let (drive, photos) = file_areas(tx, principal).await?;
            let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',name,'revision',revision) FROM file_folders WHERE NOT trashed AND CASE WHEN lumen_photo_contains(data_owner,id) THEN $1 ELSE $2 END ORDER BY name,id LIMIT 100")
                .bind(photos).bind(drive).fetch_all(tx.connection()).await?;
            folders = rows.into_iter().map(|r| r.0).collect();
            if let Some(id) = q.folder_id {
                folder = Some(
                    folders
                        .iter()
                        .find(|f| f["id"] == json!(id))
                        .cloned()
                        .ok_or(missing("Drive-Ordner nicht verfügbar."))?,
                );
                let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',name,'revision',version) FROM files WHERE folder_id=$1 AND purpose='user' AND current AND NOT trashed AND CASE WHEN lumen_photo_contains(data_owner,folder_id) THEN $2 ELSE $3 END ORDER BY name,id LIMIT 100")
                    .bind(id).bind(photos).bind(drive).fetch_all(tx.connection()).await?;
                allowed = rows.into_iter().map(|r| r.0).collect();
            }
        }
        // Notes created in a project: only notes linked to that project are examples.
        let linked = match q.project_id {
            Some(project) if category == "note" && !allowed.is_empty() => {
                crate::project_collections::current(tx, project).await?;
                let ids: Vec<Uuid> = sqlx::query_scalar("SELECT resource_id FROM project_collection_links WHERE project_id=$1 AND kind='note'")
                    .bind(project).fetch_all(tx.connection()).await?;
                Some(ids.into_iter().map(|v| json!(v)).collect::<Vec<_>>())
            }
            _ => None,
        };
        let mut items = vec![];
        for row in allowed {
            let value = if category == "project" {
                json!({"kind":"project","project_id":row["id"],"revision":row["revision"],"trigger":{"kind":"project","event":"any"}})
            } else {
                let note = category == "note";
                let mut trigger = if note {
                    json!({"kind":"note","event":"changed"})
                } else {
                    json!({"kind":"file"})
                };
                if let Some(links) = &linked {
                    if !links.contains(&row["id"]) {
                        continue;
                    }
                    trigger["project_id"] = json!(q.project_id);
                }
                if let Some(folder) = &folder {
                    trigger = json!({"kind":"folder","folder_id":folder["id"],"revision":folder["revision"],"event":"any","recursive":false});
                }
                json!({"kind":"file","ref":{"kind":if note {"note"} else {"file"},"id":row["id"],"revision":row["revision"],"mode":"reference"},"trigger":trigger})
            };
            items.push(json!({"id":row["id"],"title":row["title"],"config":value}));
        }
        return Ok(Step::Told(
            json!({"step":"sample","items":items,"folders":folders}),
        ));
    }
    let Some(account) = q.account_id else {
        return Ok(Step::Told(json!({"step":"connection","items":allowed})));
    };
    let connection = allowed
        .iter()
        .find(|v| v["id"] == json!(account))
        .ok_or(missing("Verbindung nicht verfügbar."))?;
    Ok(match category {
        "message" if q.mailbox.is_empty() => Step::Asks(Remote::Folders(account)),
        "message" => Step::Asks(Remote::Messages(account)),
        "calendar" if q.calendar.is_empty() => Step::Asks(Remote::Calendars(account)),
        "calendar" => Step::Asks(Remote::Events(account)),
        _ => {
            let revision = connection["revision"].as_i64().ok_or_else(invalid)?;
            let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('id',e.id,'event',e.event) FROM code_service_events e JOIN code_service_inputs i ON i.service_id=e.service_id WHERE e.service_id=$1 AND e.service_revision=$2 AND e.input_revision=i.revision AND i.service_revision=e.service_revision ORDER BY e.sequence DESC LIMIT 100")
                .bind(account).bind(revision as i32).fetch_all(tx.connection()).await?;
            let items=rows.into_iter().map(|SqlJson(v)| {
                let event = text(&v, "event");
                json!({"id":v["id"],"title":if event.is_empty() {"Dienstmeldung"} else {event},"config":{"kind":"text","text":"","trigger":{"kind":"service","service_id":account,"revision":revision,"event":v["event"],"sample_id":v["id"]}}})
            }).collect::<Vec<_>>();
            Step::Told(
                json!({"step":if items.is_empty() {"setup"} else {"sample"},"setup":format!("/api/code-library/service-inputs/{account}"),"items":items}),
            )
        }
    })
}

/// What the mailbox or the calendar's server answers to a step; no transaction of the caller
/// waits on it.
async fn asked(
    db: &Database,
    reader: crate::mail_folders::Principal<'_>,
    actor: Uuid,
    q: &Selection,
    remote: &Remote,
) -> Result<Value, ApiError> {
    match *remote {
        Remote::Unified(id) => {
            let reader = crate::mail_folders::Principal::Actor(actor);
            let rows =
                crate::code_workflow::calendar_rows(db, reader, &json!({"calendar_id":id})).await?;
            let trigger = json!({"kind":"calendar","calendar_id":id,"timezone":"UTC","event":"upcoming","minutes":30});
            Ok(json!({"step":"sample","items":calendar_items(&rows,&trigger)}))
        }
        Remote::Folders(account) => {
            let (read, _, value) = crate::mail_folders::request_as(
                db,
                reader,
                account,
                crate::mail_folders::Read::Folders,
            )
            .await?;
            read.commit().await?;
            let items = value["folders"]
                .as_array()
                .ok_or_else(invalid)?
                .iter()
                .map(|v| json!({"id":v["id"],"title":v["name"]}))
                .collect::<Vec<_>>();
            Ok(json!({"step":"mailbox","items":items,"truncated":value["truncated"]}))
        }
        Remote::Messages(account) => {
            let (_, value) = crate::mail_folders::fetch(
                db,
                reader,
                account,
                crate::mail_folders::Read::Headers(crate::mail_transport::HeaderPage {
                    folder: q.mailbox.clone(),
                    before: None,
                    search: String::new(),
                    include_folders: false,
                }),
            )
            .await?;
            let items=value["messages"].as_array().ok_or_else(invalid)?.iter().map(|v| {
                let subject = text(v, "subject");
                json!({"id":v["uid"].to_string(),"title":if subject.is_empty() {"(Ohne Betreff)"} else {subject},"config":{"kind":"message","text":"","trigger":{"kind":"message","account_id":account,"mailbox":q.mailbox,"sender":"","sample":{"uid":v["uid"],"validity":v["validity"]}}}})
            }).collect::<Vec<_>>();
            Ok(json!({"step":"sample","items":items}))
        }
        Remote::Calendars(account) => {
            let value = crate::calendar_remote::read(db, reader, account, None).await?;
            let items = value
                .as_array()
                .ok_or_else(invalid)?
                .iter()
                .map(|v| {
                    let title = [text(v, "title"), text(v, "name"), text(v, "path")]
                        .into_iter()
                        .find(|s| !s.is_empty())
                        .unwrap_or("");
                    json!({"id":v["path"],"title":title})
                })
                .collect::<Vec<_>>();
            Ok(json!({"step":"calendar","items":items}))
        }
        Remote::Events(account) => {
            let today = jiff::Timestamp::now()
                .to_zoned_datetime(jiff::tz::TimeZone::UTC)
                .date();
            let day = |n: i64| {
                today
                    .checked_add(jiff::Span::new().days(n))
                    .map(|d| d.to_string())
                    .map_err(|_| invalid())
            };
            let window = crate::calendar_remote::Window {
                calendar: q.calendar.clone(),
                start: day(-1)?,
                end: day(89)?,
            };
            let value = crate::calendar_remote::read(db, reader, account, Some(window)).await?;
            let trigger = json!({"kind":"calendar","account_id":account,"calendar":q.calendar,"event":"upcoming","minutes":30});
            let rows = value.as_array().ok_or_else(invalid)?;
            Ok(json!({"step":"sample","items":calendar_items(rows,&trigger)}))
        }
    }
}

pub(crate) async fn sources(
    State(db): State<Database>,
    Query(params): Query<HashMap<String, String>>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let selected = selection(&params)?;
    let mut tx = open(&db, &headers, &Method::GET, &uri).await?;
    let (principal, _) = bound(&mut tx).await?;
    let value = picker(&db, &mut tx, principal, &selected).await?;
    tx.commit().await?;
    Ok(Json(value))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ToolInput {
    category: String,
    #[serde(default)]
    account_id: Option<Uuid>,
    #[serde(default)]
    calendar_id: Option<Uuid>,
    #[serde(default)]
    mailbox: String,
    #[serde(default)]
    calendar: String,
}
/// `lumen_inbox_rule_sources`: message or calendar sources of the calling task or device.
pub(crate) async fn tool(
    db: &Database,
    mut call: crate::access::ToolCall,
    proof: &[u8],
) -> Result<Value, ApiError> {
    let input: ToolInput = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    if !matches!(input.category.as_str(), "message" | "calendar")
        || input.mailbox.chars().count() > 200
        || input.calendar.chars().count() > 200
    {
        return Err(invalid());
    }
    let unified = input.category == "calendar";
    let selected = Selection {
        category: input.category,
        account_id: input.account_id,
        folder_id: None,
        project_id: None,
        calendar_id: input.calendar_id,
        unified,
        mailbox: input.mailbox,
        calendar: input.calendar,
    };
    let step = async |call: &mut crate::access::ToolCall| {
        let principal = Principal {
            device: crate::task_read::device(&call.request),
            bound: false,
        };
        step(&mut call.request, principal, &selected).await
    };
    let remote = match step(&mut call).await? {
        Step::Told(value) => {
            call.finish().await?;
            return Ok(value);
        }
        Step::Asks(remote) => remote,
    };
    // The mailbox or the calendar's server answers while no lock is held on the task; after it
    // the call is proven again and must still ask the same.
    let actor = call.request.session.id;
    let reader = crate::mail_folders::Principal::Call(proof);
    let answer = asked(db, reader, actor, &selected, &remote);
    let (mut call, value) = crate::tool::unlocked(db, call, proof, answer).await?;
    if !matches!(step(&mut call).await?, Step::Asks(again) if again == remote) {
        return Err(crate::access::Error::Scope.into());
    }
    call.finish().await?;
    Ok(value)
}

/// The selected event source is complete and currently owned, with the established messages.
async fn checked(
    tx: &mut RequestTransaction,
    source: &Value,
    principal: Principal,
) -> Result<(), ApiError> {
    let chosen = &source["trigger"];
    let blank = |key: &str| chosen[key].as_str().is_none_or(str::is_empty);
    match chosen["kind"].as_str() {
        Some("message") => {
            if blank("account_id") || blank("mailbox") || chosen["sample"].is_null() {
                return Err(unprocessable(
                    "Mailverbindung, Postfach und tatsächliches Beispiel auswählen.",
                ));
            }
            crate::code_workflow::event_binding(tx, source, principal).await?;
        }
        Some("calendar") if chosen["calendar_id"].is_string() => {
            if chosen["sample"].is_null() {
                return Err(unprocessable(
                    "Kalender und tatsächliches Beispiel auswählen.",
                ));
            }
            principal.area(tx, "inbox").await?;
        }
        Some("calendar") => {
            if blank("account_id") || blank("calendar") || chosen["sample"].is_null() {
                return Err(unprocessable(
                    "Kalenderverbindung, Kalender und tatsächliches Beispiel auswählen.",
                ));
            }
            crate::code_workflow::event_binding(tx, source, principal).await?;
        }
        Some("service") => {
            if blank("service_id") || blank("sample_id") {
                return Err(unprocessable(
                    "Dienst einrichten und eine authentifizierte Beispielmeldung auswählen.",
                ));
            }
            principal.area(tx, "services").await?;
            let service = uuid(&chosen["service_id"])?;
            let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('revision',s.revision,'service',to_jsonb(s)||jsonb_build_object('data_owner',lumen_data_key(s.data_owner)),'input',(SELECT jsonb_build_object('revision',i.revision,'service_revision',i.service_revision) FROM code_service_inputs i WHERE i.service_id=s.id)) FROM service_access s WHERE s.id=$1 AND s.user_id=lumen_uid() AND NOT s.revoked FOR SHARE")
                .bind(service).fetch_optional(tx.connection()).await?;
            let row = row.ok_or(missing("Dienstzugang nicht gefunden."))?.0;
            if crate::service_config::mcp(&crate::service_config::config(&row["service"])?) {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Diese Verbindung verwendet Remote-MCP-Werkzeuge.",
                ));
            }
            if row["revision"] != chosen["revision"] {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Die Dienstverbindung wurde geändert. Erneut auswählen und testen.",
                ));
            }
            if row["input"]["service_revision"] != row["revision"] {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Den Ereigniseingang dieser Dienstfassung zuerst einrichten.",
                ));
            }
            let event: Option<Option<String>> = sqlx::query_scalar("SELECT event FROM code_service_events WHERE id=$1 AND service_id=$2 AND service_revision=$3 AND input_revision=$4")
                .bind(uuid(&chosen["sample_id"])?).bind(service)
                .bind(row["revision"].as_i64().ok_or_else(invalid)? as i32)
                .bind(row["input"]["revision"].as_i64().ok_or_else(invalid)? as i32)
                .fetch_optional(tx.connection()).await?;
            let event = event.ok_or(missing(
                "Diese Dienstmeldung ist nicht mehr in der freigegebenen Eingangsfassung verfügbar.",
            ))?;
            if !blank("event") && chosen["event"].as_str() != event.as_deref() {
                return Err(unprocessable(
                    "Die Beispielmeldung passt nicht zum Ereignisfilter.",
                ));
            }
        }
        Some("note") => {
            if source["ref"]["kind"] != "note" {
                return Err(unprocessable(
                    "Eine freigegebene Notes-Notiz als Beispiel auswählen.",
                ));
            }
            if !chosen["project_id"].is_null() {
                let project = uuid(&chosen["project_id"])?;
                crate::project_collections::current(tx, project).await?;
                let linked:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM project_collection_links WHERE project_id=$1 AND kind='note' AND resource_id=$2)")
                    .bind(project).bind(uuid(&source["ref"]["id"])?).fetch_one(tx.connection()).await?;
                if !linked {
                    return Err(ApiError(
                        StatusCode::FORBIDDEN,
                        "Die Beispielnotiz gehört nicht zum gewählten Projekt.",
                    ));
                }
            } else if chosen["event"] == "created" {
                return Err(unprocessable(
                    "Für neue Notizen ein Projekt als Quelle wählen. Die vorhandene Notiz ist nur das Testbeispiel.",
                ));
            }
        }
        _ => {}
    }
    Ok(())
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Test {
    revision: i64,
    #[serde(default = "explain")]
    mode: String,
    #[serde(default)]
    event: Option<Map<String, Value>>,
    #[serde(default)]
    idempotency_key: Option<String>,
}
fn explain() -> String {
    "explain".into()
}

/// The input a test run's start step would see, as the native v3 runner assembles it.
async fn input(
    db: &Database,
    mut tx: RequestTransaction,
    reopen: crate::project_source::Reopen<'_, '_>,
    plan: &Value,
    source: &Value,
    proof: &crate::project_code::CodeTask,
    principal: Principal,
) -> Result<(RequestTransaction, Value), ApiError> {
    let read = |error: crate::document_source::Error| match error {
        crate::document_source::Error::Access(error) => error,
        crate::document_source::Error::Decoder(code) => ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            crate::document_read::detail(code),
        ),
    };
    let zone = jiff::tz::TimeZone::get(
        source["trigger"]["timezone"]
            .as_str()
            .unwrap_or("Europe/Zurich"),
    )
    .map_err(|_| invalid())?;
    let now = jiff::ZonedDateTime::now().with_time_zone(zone);
    let mut output =
        json!({"weekday":now.weekday().to_monday_zero_offset(),"hour":now.hour(),"success":true});
    for key in [
        "text",
        "sender",
        "recipient",
        "subject",
        "attachment_names",
        "has_attachment",
    ] {
        if let Some(value) = source.get(key) {
            output[key] = value.clone();
        }
    }
    if matches!(
        source["trigger"]["kind"].as_str(),
        Some("message" | "calendar" | "service")
    ) {
        let seen =
            crate::code_workflow::event_lookup(&mut tx, source, &Value::Null, principal).await?;
        let snapshot = match seen {
            Lookup::Here(value) => value,
            seen => {
                // A mailbox or calendar is asked with nothing held; the database is asked again afterwards.
                tx.commit().await?;
                let value = seen.read(db).await?;
                tx = reopen().await?;
                crate::code_workflow::event_lookup(&mut tx, source, &Value::Null, principal)
                    .await?;
                value
            }
        };
        let now = jiff::ZonedDateTime::now().with_time_zone(jiff::tz::TimeZone::UTC);
        output = snapshot["data"].clone();
        output["weekday"] = json!(now.weekday().to_monday_zero_offset());
        output["hour"] = json!(now.hour());
        output["success"] = json!(true);
    } else if source.get("blocks").is_some() {
        let contents = crate::code_context::metadata(&mut tx, plan, proof, None).await?;
        let (next, value) = crate::code_context::read(db, tx, reopen, &contents, source)
            .await
            .map_err(read)?;
        tx = next;
        let mut groups = value["groups"].clone();
        for group in groups.as_array_mut().ok_or_else(invalid)? {
            if group["kind"] == "inbox_tasks"
                && let Some(count) = group["items"].as_array().map(Vec::len).filter(|n| *n > 20)
            {
                group["count"] = json!(count);
                group["items"] = json!([]);
            }
        }
        output["text"] = value["text"].clone();
        output["content_signature"] = value["signature"].clone();
        output["source_projects"] = value["projects"].clone();
        output["content_sources"] = groups;
        if source["kind"] == "file" {
            let row: (String, i64) =
                sqlx::query_as("SELECT name,size FROM files WHERE id=$1 AND NOT trashed")
                    .bind(uuid(&source["ref"]["id"])?)
                    .fetch_one(tx.connection())
                    .await?;
            output["extension"] = json!(
                std::path::Path::new(&row.0)
                    .extension()
                    .and_then(|v| v.to_str())
                    .unwrap_or("")
                    .to_lowercase()
            );
            output["filename"] = json!(row.0);
            output["size"] = json!(row.1);
        }
    } else if source["kind"] == "file" {
        let reference = &source["ref"];
        let selected = crate::project_source::Source {
            id: uuid(&reference["id"])?,
            kind: reference["kind"].as_str().ok_or_else(invalid)?.into(),
            revision: reference["revision"].clone(),
        };
        let (next, value) =
            crate::project_source::content(db, tx, reopen, None, &selected, false, true)
                .await
                .map_err(read)?;
        tx = next;
        let file = crate::code_v3::file_context(&mut tx, reference, Some(Ok(value))).await?;
        for (key, value) in file.as_object().ok_or_else(invalid)? {
            output[key] = value.clone();
        }
    }
    if source["kind"] == "project" {
        let id = uuid(&source["project_id"])?;
        let row = crate::project_collections::current(&mut tx, id).await?;
        let snapshot = crate::code_workflow::project_snapshot(&mut tx, id).await?;
        output["text"] = json!(format!(
            "{}\n\n{}",
            text(&row, "title"),
            text(&row, "notes")
        ));
        output["project_id"] = json!(id);
        output["project_status"] = snapshot["status"].clone();
        output["project_revision"] = row["revision"].clone();
        output["project_event"] = json!(crate::code_v3::project_event(&mut tx, id).await?);
        output["project_metadata"] = snapshot["signature"].clone();
    }
    Ok((tx, output))
}

/// Explain mode never qualifies a trigger; run mode starts the ordinary saved test run.
pub(crate) async fn test(
    State(db): State<Database>,
    Path(id): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, uri, value) = crate::code_authoring::input(&db, request).await?;
    let id = identity(&id)?;
    let body: Test = serde_json::from_value(value).map_err(|_| invalid())?;
    if body.revision < 1
        || !matches!(body.mode.as_str(), "explain" | "run")
        || body
            .idempotency_key
            .as_ref()
            .is_some_and(|k| !(1..=80).contains(&k.chars().count()))
    {
        return Err(invalid());
    }
    let method = Method::POST;
    let mut tx = open(&db, &headers, &method, &uri).await?;
    let (_, grant) = bound(&mut tx).await?;
    let item = locked(&mut tx, id).await?;
    if item["archived"] == true || item["revision"] != body.revision {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Ablauf inzwischen geändert. Neu laden.",
        ));
    }
    let plan = crate::code_plan::parse(item["definition"]["flow"].as_str().unwrap_or(""))?;
    if plan["version"] != 3 {
        return Err(unprocessable("Ereignisse verwenden den v3-Ablauf."));
    }
    let revision = item["revision"].clone();
    if body.mode == "run" {
        if body.event.is_some() {
            return Err(unprocessable(
                "Für den vollständigen Test nur die tatsächlich gewählte Quelle verwenden.",
            ));
        }
        let key = body.idempotency_key.ok_or(unprocessable(
            "Eine eindeutige Testkennung ist erforderlich.",
        ))?;
        // The ordinary test run is admitted after this request released the entry lock.
        tx.commit().await?;
        let run =
            crate::code_block_runs::test_run(&db, &headers, &uri, id, body.revision, key).await?;
        return Ok(Json(
            json!({"mode":"run","qualified":false,"writes":false,"entry_revision":revision,"run":run}),
        ));
    }
    tx.commit().await?;
    let event = Value::Object(body.event.unwrap_or_default());
    let mut tx = open(&db, &headers, &method, &uri).await?;
    let (principal, current) = bound(&mut tx).await?;
    if current != grant {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            crate::code_library::DEVICE_DENIED,
        ));
    }
    if crate::file_upload::python_ascii(&crate::file_upload::python_json(&event)).len() > 16000 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Das Beispielereignis ist zu groß.",
        ));
    }
    let proof = crate::code_block_runs::proof(&item, grant)?;
    let nodes = plan["nodes"].as_array().ok_or_else(invalid)?;
    let source = config(&nodes[0])?;
    let setup = |error: ApiError| {
        if error.0 == StatusCode::UNPROCESSABLE_ENTITY && error.1 == invalid().1 {
            SETUP
        } else {
            error
        }
    };
    crate::code_plan::validate(&plan).map_err(setup)?;
    crate::code_plan::labels(&mut tx, &plan, &proof)
        .await
        .map_err(setup)?;
    checked(&mut tx, &source, principal).await.map_err(setup)?;
    crate::code_workflow::local_source(&mut tx, &source, principal)
        .await
        .map_err(setup)?;
    let reopen = || open(&db, &headers, &method, &uri).boxed();
    let (mut tx, mut data) = input(&db, tx, &reopen, &plan, &source, &proof, principal).await?;
    if bound(&mut tx).await?.1 != grant {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            crate::code_library::DEVICE_DENIED,
        ));
    }
    tx.commit().await?;
    for (key, value) in event.as_object().ok_or_else(invalid)? {
        data[key] = value.clone();
    }
    let chosen = &source["trigger"];
    let (duplicate, own) = (truthy(&data["duplicate"]), truthy(&data["own_change"]));
    let mut matched = !duplicate && !own;
    let mut trace = vec![
        json!({"stage":"source","title":"Quelle","matched":true,"reason":"Die ausgewählte Quelle ist aktuell lesbar."}),
        json!({"stage":"dedupe","title":"Doppelte Ereignisse","matched":!duplicate,"reason":if duplicate {"Bereits verarbeitete Ereigniskennung."} else {"Keine doppelte Ereigniskennung im Beispiel."}}),
        json!({"stage":"own_change","title":"Eigene Änderungen","matched":!own,"reason":if own {"Eigene Ergebnisaktion wird übersprungen."} else {"Kein eigener Ergebnisvorgang im Beispiel."}}),
    ];
    let sender = caseless::default_case_fold_str(text(chosen, "sender"));
    let shown = match &data["sender"] {
        Value::String(v) => v.clone(),
        Value::Null => String::new(),
        other => other.to_string(),
    };
    let mut filtered =
        Some(sender.is_empty() || caseless::default_case_fold_str(&shown).contains(&sender));
    let mut reason = if filtered == Some(true) {
        "Auslöserfilter trifft zu."
    } else {
        "Der ausgewählte Absender trifft nicht zu."
    };
    let wanted = chosen.get("event").cloned().unwrap_or(json!("any"));
    if matches!(
        chosen["kind"].as_str(),
        Some("folder" | "note" | "project" | "calendar" | "service")
    ) && wanted != ""
        && wanted != "any"
    {
        if data["event"].is_null() {
            filtered = None;
            reason = "Ohne Ereignisart im Beispiel ist dieser Filter erst bei einem tatsächlichen Ereignis entscheidbar.";
        } else {
            let same = data["event"] == wanted;
            filtered = Some(same);
            reason = if same {
                "Die Ereignisart trifft zu."
            } else {
                "Die Ereignisart trifft nicht zu."
            };
        }
    }
    trace.push(json!({"stage":"trigger","title":"Auslöserfilter","matched":filtered,"pending":filtered.is_none(),"reason":reason}));
    if let Some(filtered) = filtered {
        matched = matched && filtered;
    }
    let mut deferred = filtered.is_none();
    for node in &nodes[1..] {
        let kind = node["kind"].as_str().unwrap_or("");
        if kind == "condition" {
            if deferred {
                trace.push(json!({"stage":"condition","title":node["title"],"matched":null,"pending":true,"reason":"Erst der vollständige Test kann diese Bedingung nach dem vorherigen Schritt prüfen."}));
            } else {
                let result = crate::code_condition::evaluate(&config(node)?, &data)?;
                matched = matched && result;
                trace.push(json!({"stage":"condition","title":node["title"],"matched":result,"reason":if result {"UND/ODER-Bedingung trifft zu."} else {"Die Bedingung trifft nicht zu; folgende Aktionen werden übersprungen."}}));
            }
        } else if !matches!(
            kind,
            "approval" | "notify" | "save_note" | "save_file" | "create_task" | "project_note"
        ) {
            deferred = true;
        }
    }
    Ok(Json(json!({
        "mode":"explain","qualified":false,"writes":false,"entry_revision":revision,
        "matched":if matched && deferred {Value::Null} else {json!(matched)},
        "requires_full_test":deferred,"trace":trace,
    })))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Fence {
    purpose: String,
    actor: Uuid,
    run: Uuid,
}
/// The Python worker guard of a typed run's child task: its event source still holds.
pub(crate) async fn internal(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let denied = || ApiError(StatusCode::FORBIDDEN, "Ungültiger interner Auftrag.");
    let mut auth = headers.get_all("authorization").iter();
    let token = auth
        .next()
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.strip_prefix("Bearer "))
        .ok_or_else(denied)?;
    if auth.next().is_some() {
        return Err(denied());
    }
    let ticket: Fence =
        serde_json::from_value(crate::service_config::ticket(token, 60)?).map_err(|_| denied())?;
    if ticket.purpose != "code-event-check" {
        return Err(denied());
    }
    let (tx, seen) = held_source(&db, &ticket).await?;
    tx.commit().await?;
    if let Some((seen, proof)) = seen {
        let current = seen.read(&db).await?;
        // The mailbox answered while nothing was held: run, device and source are proven again.
        held_source(&db, &ticket).await?.0.commit().await?;
        if current["proof"] != proof {
            return Err(ApiError(
                StatusCode::CONFLICT,
                if proof["message_id"].is_null() {
                    "Die Ereignisquelle wurde geändert. Erneut auswählen und vollständig testen."
                } else {
                    "Die Ereignisquelle wurde geändert. Erneut prüfen."
                },
            ));
        }
    }
    Ok(Json(json!({"checked":true})))
}

/// What the database says about a run's event source: the run, its device and what it names, and what is left to
/// ask a mailbox or calendar.
async fn held_source(
    db: &Database,
    ticket: &Fence,
) -> Result<(RequestTransaction, Option<(Lookup, Value)>), ApiError> {
    let mut tx = db.mcp_actor(ticket.actor).await?;
    let run: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(r) FROM code_block_runs r WHERE id=$1 AND owner_id=$2")
            .bind(ticket.run)
            .bind(ticket.actor)
            .fetch_optional(tx.connection())
            .await?;
    let mut run = run.ok_or(missing("Durchlauf nicht gefunden."))?.0;
    let value = run["value"].take();
    let device = value["device_id"]
        .as_str()
        .map(|v| v.parse::<Uuid>().map_err(|_| invalid()))
        .transpose()?;
    let principal = Principal {
        device,
        bound: value.get("desktop_code_revision").is_some(),
    };
    if let Some(device) = device {
        tx.clock_device(device, principal.bound)
            .await
            .map_err(|_| ApiError(StatusCode::FORBIDDEN, crate::code_library::DEVICE_DENIED))?;
    }
    let source = config(&value["plan"]["nodes"][0])?;
    checked(&mut tx, &source, principal).await?;
    let proof = &value["remote_proof"];
    let seen = if proof.is_null() {
        None
    } else {
        let seen = crate::code_workflow::event_lookup(&mut tx, &source, proof, principal).await?;
        Some((seen, proof.clone()))
    };
    Ok((tx, seen))
}
