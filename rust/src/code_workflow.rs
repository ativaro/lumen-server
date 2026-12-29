//! A live Code child keeps its saved entry, step, device and source permissions.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    code_content::{self, Principal},
};
use axum::http::StatusCode;
use serde_json::{Value, json};
use sqlx::types::Json;
use std::collections::{BTreeMap, BTreeSet};
use uuid::Uuid;

/// Defaults for new plans and previews only.
pub(crate) async fn zone_name(
    tx: &mut RequestTransaction,
    named: Option<&str>,
) -> Result<String, ApiError> {
    match named {
        Some(zone) => Ok(zone.to_owned()),
        None => Ok(crate::notification_delivery::settings(tx)
            .await?
            .zone()
            .to_owned()),
    }
}
/// Use the same local day for a template and for examples offered by the catalog.
pub(crate) async fn account_today(
    tx: &mut RequestTransaction,
) -> Result<(String, jiff::civil::Date), ApiError> {
    let name = zone_name(tx, None).await?;
    let zone = jiff::tz::TimeZone::get(&name).map_err(|_| invalid())?;
    Ok((name, jiff::Timestamp::now().to_zoned_datetime(zone).date()))
}

/// Where a condition reads hour and weekday: a schedule's own zone, else the zone the entry remembers
/// (`code_library.condition_zone`). An entry from before that column keeps the zones it always had.
fn condition_zone<'a>(trigger: &'a Value, own: Option<&'a str>, remote: bool) -> &'a str {
    match own {
        Some(own) if trigger["kind"] != "clock" => own,
        _ if remote => "UTC",
        _ => trigger["timezone"].as_str().unwrap_or("Europe/Zurich"),
    }
}
/// The zone this entry reads its days and hours in. `remote`: the input came from outside.
pub(crate) async fn entry_zone(
    tx: &mut RequestTransaction,
    entry: Uuid,
    source: &Value,
    remote: bool,
) -> Result<String, ApiError> {
    let own: Option<String> =
        sqlx::query_scalar("SELECT condition_zone FROM code_library WHERE id=$1")
            .bind(entry)
            .fetch_one(tx.connection())
            .await?;
    Ok(condition_zone(&source["trigger"], own.as_deref(), remote).to_owned())
}
/// Now, as the conditions of this entry read it.
pub(crate) async fn condition_time(
    tx: &mut RequestTransaction,
    entry: Uuid,
    source: &Value,
    remote: bool,
) -> Result<jiff::ZonedDateTime, ApiError> {
    let zone = jiff::tz::TimeZone::get(&entry_zone(tx, entry, source, remote).await?)
        .map_err(|_| invalid())?;
    Ok(jiff::Timestamp::now().to_zoned_datetime(zone))
}

fn changed() -> ApiError {
    code_content::changed()
}
fn identity(v: &Value) -> Result<Uuid, ApiError> {
    v.as_str()
        .ok_or_else(invalid)?
        .parse()
        .map_err(|_| invalid())
}
fn config(node: &Value) -> Result<Value, ApiError> {
    serde_json::from_str(node["config"].as_str().ok_or_else(invalid)?).map_err(|_| invalid())
}
fn run_id(key: &str) -> Option<Uuid> {
    let mut fields = key.split(':');
    if fields.next()? != "block" {
        return None;
    }
    let id = fields.next()?.parse().ok()?;
    fields.next()?;
    Some(id)
}
async fn query(
    tx: &mut RequestTransaction,
    sql: &'static str,
    id: Uuid,
) -> Result<Value, ApiError> {
    let row: Option<Json<Value>> = sqlx::query_scalar(sql)
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    Ok(row.ok_or_else(changed)?.0)
}
async fn source(
    tx: &mut RequestTransaction,
    principal: Principal,
    value: &Value,
) -> Result<(), ApiError> {
    let kind = value["kind"].as_str().ok_or_else(invalid)?;
    let id = identity(&value["id"])?;
    match kind {
        "file" => {
            principal.area(tx, "artifacts").await?;
            if principal.bound {
                let area:Option<String>=sqlx::query_scalar("SELECT CASE WHEN purpose='user' THEN CASE WHEN lumen_photo_contains(data_owner,folder_id) THEN 'photos' ELSE 'drive' END ELSE 'artifacts' END FROM files WHERE id=$1 AND NOT trashed").bind(id).fetch_optional(tx.connection()).await?;
                principal.area(tx, &area.ok_or_else(changed)?).await?;
            }
        }
        "note" => principal.area(tx, "memory").await?,
        "conversation" => principal.area(tx, "tasks").await?,
        _ => return Err(invalid()),
    }
    let revision = value["revision"]
        .as_i64()
        .filter(|v| *v > 0)
        .ok_or_else(invalid)?;
    crate::project_source::check(
        tx,
        None,
        &crate::project_source::Source {
            id,
            kind: kind.into(),
            revision: json!(revision),
        },
        revision,
    )
    .await?;
    Ok(())
}
pub(crate) async fn folder(
    tx: &mut RequestTransaction,
    source: &Value,
) -> Result<Option<(Uuid, Value)>, ApiError> {
    let trigger = &source["trigger"];
    if trigger["kind"] != "folder" {
        return Ok(None);
    }
    let folder = identity(&trigger["folder_id"])?;
    let row=query(tx,"SELECT jsonb_build_object('revision',revision,'owner',lumen_data_key(data_owner)) FROM file_folders WHERE id=$1 AND NOT trashed",folder).await?;
    if row["revision"] != trigger["revision"] {
        return Err(changed());
    }
    let file = identity(&source["ref"]["id"])?;
    let folders = if trigger["recursive"] == true {
        let ids:Vec<Uuid>=sqlx::query_scalar("WITH RECURSIVE selected AS (SELECT id FROM file_folders WHERE id=$1 AND NOT trashed UNION SELECT f.id FROM file_folders f JOIN selected s ON f.parent_id=s.id WHERE NOT f.trashed) SELECT id FROM selected LIMIT 1001").bind(folder).fetch_all(tx.connection()).await?;
        if ids.len() > 1000 {
            return Err(ApiError(
                StatusCode::PAYLOAD_TOO_LARGE,
                "Zu viele Unterordner.",
            ));
        }
        ids
    } else {
        vec![folder]
    };
    let row:Option<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'family',family,'revision',version,'file_revision',revision,'sha256',sha256) FROM files WHERE id=$1 AND lumen_data_key(data_owner)=$2 AND folder_id=ANY($3) AND purpose='user' AND current AND NOT trashed").bind(file).bind(row["owner"].as_str().ok_or_else(invalid)?).bind(&folders).fetch_optional(tx.connection()).await?;
    let row = row.ok_or_else(changed)?.0;
    if row["revision"] != source["ref"]["revision"] {
        return Err(changed());
    }
    Ok(Some((folder, row)))
}
pub(crate) async fn project_snapshot(
    tx: &mut RequestTransaction,
    id: Uuid,
) -> Result<Value, ApiError> {
    let rows:Vec<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',i.id,'kind',i.kind,'done',i.done,'task_id',NULL,'state',CASE WHEN i.done THEN 'completed' ELSE 'open' END) FROM project_items i WHERE i.project_id=$1 AND i.kind NOT IN ('project','initiative') AND NOT i.archived ORDER BY i.id").bind(id).fetch_all(tx.connection()).await?;
    let rows = rows.into_iter().map(|r| r.0).collect::<Vec<_>>();
    let completed = !rows.is_empty() && rows.iter().all(|v| v["state"] == "completed");
    let rows = Value::Array(rows);
    Ok(
        json!({"status":if completed {"completed"}else{"open"},"signature":code_content::signature(&rows),"rows":rows}),
    )
}
async fn project_state(tx: &mut RequestTransaction, id: Uuid) -> Result<String, ApiError> {
    project_snapshot(tx, id).await?["signature"]
        .as_str()
        .map(str::to_owned)
        .ok_or_else(invalid)
}

pub(crate) async fn local_source(
    tx: &mut RequestTransaction,
    source: &Value,
    principal: Principal,
) -> Result<(), ApiError> {
    let chosen = &source["trigger"];
    match chosen["kind"].as_str() {
        Some("note") => {
            if source["ref"]["kind"] != "note" {
                return Err(changed());
            }
            if !chosen["project_id"].is_null() {
                let project = identity(&chosen["project_id"])?;
                principal.area(tx, "projects").await?;
                crate::project_collections::current(tx, project).await?;
                let linked:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM project_collection_links WHERE project_id=$1 AND kind='note' AND resource_id=$2)").bind(project).bind(identity(&source["ref"]["id"])?).fetch_one(tx.connection()).await?;
                if !linked {
                    return Err(changed());
                }
            } else if chosen["event"] == "created" {
                return Err(changed());
            }
        }
        Some("folder") => {
            if source["kind"] != "file" || source["ref"]["kind"] != "file" {
                return Err(changed());
            }
            principal.area(tx, "drive").await?;
            folder(tx, source).await?;
        }
        Some("file") if source["kind"] != "file" || source["ref"]["kind"] != "file" => {
            return Err(changed());
        }
        Some("project") if source["kind"] != "project" => return Err(changed()),
        Some("clock") => {
            jiff::tz::TimeZone::get(chosen["timezone"].as_str().unwrap_or("Europe/Zurich"))
                .map_err(|_| invalid())?;
        }
        _ => {}
    }
    Ok(())
}

pub(crate) async fn event_snapshot(
    db: &Database,
    tx: &mut RequestTransaction,
    source: &Value,
    proof: &Value,
    principal: Principal,
) -> Result<Value, ApiError> {
    event_lookup(tx, source, proof, principal)
        .await?
        .read(db)
        .await
}

/// What the database says about an event source, and what is left to ask a mailbox or calendar. A caller whose
/// transaction ends here closes it before `read` asks, and looks up once more before it writes.
pub(crate) enum Lookup {
    Here(Value),
    Mail {
        actor: Uuid,
        account: Uuid,
        uid: u32,
        validity: u32,
        folder: String,
        message: Option<Uuid>,
        revision: Value,
    },
    Calendar {
        actor: Uuid,
        chosen: Value,
    },
}

pub(crate) async fn event_lookup(
    tx: &mut RequestTransaction,
    source: &Value,
    proof: &Value,
    principal: Principal,
) -> Result<Lookup, ApiError> {
    let chosen = &source["trigger"];
    match chosen["kind"].as_str() {
        Some("service") => {
            principal.area(tx, "services").await?;
            let service = identity(&chosen["service_id"])?;
            let row:Option<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('revision',s.revision,'input_revision',i.revision,'input_service_revision',i.service_revision,'service',to_jsonb(s)||jsonb_build_object('data_owner',lumen_data_key(s.data_owner))) FROM service_access s JOIN code_service_inputs i ON i.service_id=s.id WHERE s.id=$1 AND s.user_id=lumen_uid() AND NOT s.revoked FOR SHARE OF s,i").bind(service).fetch_optional(tx.connection()).await?;
            let row = row.ok_or_else(changed)?.0;
            if row["revision"] != chosen["revision"]
                || row["input_service_revision"] != chosen["revision"]
                || crate::service_config::mcp(&crate::service_config::config(&row["service"])?)
            {
                return Err(changed());
            }
            let event:Option<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'event',event,'payload',payload,'input_revision',input_revision) FROM code_service_events WHERE id=$1 AND service_id=$2 AND service_revision=$3 AND input_revision=$4").bind(identity(&chosen["sample_id"])?).bind(service).bind(chosen["revision"].as_i64().ok_or_else(invalid)? as i32).bind(row["input_revision"].as_i64().ok_or_else(invalid)? as i32).fetch_optional(tx.connection()).await?;
            let event = event.ok_or_else(changed)?.0;
            if chosen["event"].as_str().is_some_and(|s| !s.is_empty())
                && chosen["event"] != event["event"]
            {
                return Err(changed());
            }
            return Ok(Lookup::Here(
                json!({"data":{"text":event["payload"]["text"],"event":event["event"]},"proof":{"kind":"service","signature":code_content::signature(&event)}}),
            ));
        }
        Some("note") => {
            local_source(tx, source, principal).await?;
            if !proof.is_null() {
                return Err(changed());
            }
        }
        Some("message") => {
            principal.area(tx, "inbox").await?;
            let account = identity(&chosen["account_id"])?;
            let (uid, validity, message, folder) = if proof.is_null() {
                let uid = chosen["sample"]["uid"]
                    .as_u64()
                    .and_then(|v| u32::try_from(v).ok())
                    .ok_or_else(invalid)?;
                let validity = chosen["sample"]["validity"]
                    .as_str()
                    .and_then(|v| v.parse::<u32>().ok())
                    .ok_or_else(invalid)?;
                (
                    uid,
                    validity,
                    None,
                    chosen["mailbox"].as_str().ok_or_else(invalid)?.to_owned(),
                )
            } else {
                let message = identity(&proof["message_id"])?;
                let row:Option<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('folder',folder,'uid',uid,'validity',validity,'revision',revision) FROM inbox_message_states WHERE id=$1 AND account_id=$2").bind(message).bind(account).fetch_optional(tx.connection()).await?;
                let row = row.ok_or_else(changed)?.0;
                if proof["kind"] != "message"
                    || (proof["message_revision"].is_null() && row["folder"] != chosen["mailbox"])
                    || (!proof["message_revision"].is_null()
                        && row["revision"] != proof["message_revision"])
                {
                    return Err(changed());
                }
                let uid = row["uid"]
                    .as_u64()
                    .and_then(|v| u32::try_from(v).ok())
                    .ok_or_else(changed)?;
                let validity = row["validity"]
                    .as_u64()
                    .and_then(|v| u32::try_from(v).ok())
                    .ok_or_else(changed)?;
                (
                    uid,
                    validity,
                    Some(message),
                    row["folder"].as_str().ok_or_else(changed)?.to_owned(),
                )
            };
            return Ok(Lookup::Mail {
                actor: tx.session.id,
                account,
                uid,
                validity,
                folder,
                message,
                revision: proof["message_revision"].clone(),
            });
        }
        Some("calendar") => {
            principal.area(tx, "inbox").await?;
            return Ok(Lookup::Calendar {
                actor: tx.session.id,
                chosen: chosen.clone(),
            });
        }
        _ => {
            if !proof.is_null() {
                return Err(changed());
            }
        }
    }
    Ok(Lookup::Here(Value::Null))
}

impl Lookup {
    pub(crate) async fn read(self, db: &Database) -> Result<Value, ApiError> {
        match self {
            Self::Here(value) => Ok(value),
            Self::Mail {
                actor,
                account,
                uid,
                validity,
                folder,
                message,
                revision,
            } => {
                let (_, mut mail) = crate::mail_folders::fetch(
                    db,
                    crate::mail_folders::Principal::Held(actor),
                    account,
                    crate::mail_folders::Read::Message(crate::mail_transport::MessagePage {
                        folder,
                        uid,
                        validity,
                    }),
                )
                .await?;
                if mail["truncated"] == true {
                    return Err(changed());
                }
                if let Some(message) = message {
                    mail["reference_id"] = json!(message);
                }
                let message = identity(&mail["reference_id"])?;
                let attachments = mail["attachments"].as_array().ok_or_else(changed)?;
                let data = json!({"message_id":message,"text":mail["body"],"sender":mail["sender"],"subject":mail["subject"],"recipient":mail["to"],"attachment_names":attachments.iter().map(|v|v["name"].as_str().unwrap_or("")).collect::<Vec<_>>().join("\n"),"has_attachment":!attachments.is_empty()});
                let mut checked = json!({"kind":"message","message_id":message,"signature":code_content::signature(&json!({"validity":mail["validity"],"uid":uid,"data":data}))});
                if !revision.is_null() {
                    if revision != mail["reference_revision"] {
                        return Err(changed());
                    }
                    checked["message_revision"] = mail["reference_revision"].clone();
                }
                Ok(
                    json!({"data":data,"proof":checked,"reference_revision":mail["reference_revision"]}),
                )
            }
            Self::Calendar { actor, chosen } => {
                let mut sample = None;
                let held = crate::mail_folders::Principal::Held(actor);
                for row in calendar_rows(db, held, &chosen).await? {
                    if row["uid"] == chosen["sample"]["uid"]
                        && row["start"] == chosen["sample"]["start"]
                        && sample.replace(row).is_some()
                    {
                        return Err(changed());
                    }
                }
                calendar_event(&sample.ok_or_else(changed)?)
            }
        }
    }
}

/// The observed window of a selected calendar, spelled as the established event proofs.
pub(crate) async fn calendar_rows(
    db: &Database,
    principal: crate::mail_folders::Principal<'_>,
    chosen: &Value,
) -> Result<Vec<Value>, ApiError> {
    let id = chosen["calendar_id"]
        .as_str()
        .map(|_| identity(&chosen["calendar_id"]))
        .transpose()?;
    let id = match id {
        None => crate::calendar_google::collection(db, principal, chosen).await?,
        id => id,
    };
    let zone = jiff::tz::TimeZone::get(chosen["timezone"].as_str().unwrap_or("UTC"))
        .map_err(|_| invalid())?;
    let start = jiff::Timestamp::now()
        .to_zoned_datetime(jiff::tz::TimeZone::UTC)
        .date()
        .checked_add(jiff::Span::new().days(-1))
        .map_err(|_| invalid())?;
    let end = start
        .checked_add(jiff::Span::new().days(90))
        .map_err(|_| invalid())?;
    let mut remote = if id.is_none() {
        Some(
            crate::calendar_remote::read(
                db,
                principal,
                identity(&chosen["account_id"])?,
                Some(crate::calendar_remote::Window {
                    calendar: chosen["calendar"].as_str().ok_or_else(invalid)?.to_owned(),
                    start: start.to_string(),
                    end: end.to_string(),
                }),
            )
            .await?,
        )
    } else {
        None
    };
    let (mut after, mut rows) = (None, Vec::new());
    loop {
        let page = if let Some(items) = remote.take() {
            json!({"items":items,"next":null})
        } else {
            crate::calendar_view::read(
                db,
                principal,
                id.ok_or_else(invalid)?,
                crate::calendar_view::Window {
                    start: start.to_string(),
                    end: end.to_string(),
                    after,
                    timezone: zone.iana_name().unwrap_or("UTC").into(),
                    fresh: Some("true".into()),
                },
            )
            .await?
        };
        let items = page["items"].as_array().ok_or_else(changed)?;
        if rows.len() + items.len() > 1000 {
            return Err(changed());
        }
        for value in items {
            let mut row = value.clone();
            if id.is_some() {
                row["uid"] = row["id"].clone();
                row["path"] = row["external"]["path"]
                    .as_str()
                    .map_or_else(|| row["id"].clone(), |s| json!(s));
                row["etag"] = row["external"]["etag"]
                    .as_str()
                    .map_or_else(|| json!(row["revision"].to_string()), |s| json!(s));
                // Event proofs encode database timestamps with Python's datetime spelling.
                for key in ["created", "updated"] {
                    if let Some(value) = row[key].as_str() {
                        row[key] = json!(value.replacen('T', " ", 1));
                    }
                }
            }
            rows.push(row);
        }
        if page["next"].is_null() {
            return Ok(rows);
        }
        let next = identity(&page["next"])?;
        if after == Some(next) {
            return Err(changed());
        }
        after = Some(next);
    }
}
/// The run input and proof of one selected calendar event.
pub(crate) fn calendar_event(sample: &Value) -> Result<Value, ApiError> {
    let text = format!(
        "{}\n{}",
        sample["title"].as_str().ok_or_else(changed)?,
        sample["description"].as_str().unwrap_or("")
    );
    Ok(
        json!({"data":{"text":text,"subject":sample["title"],"start":sample["start"],"end":sample["end"],"location":sample["location"].as_str().unwrap_or(""),"attendees":sample["attendees"].as_array().cloned().unwrap_or_default(),"calendar_id":sample["calendar_id"].as_str().unwrap_or(""),"event_id":sample["id"].as_str().unwrap_or("")},"proof":{"kind":"calendar","signature":code_content::signature(sample)}}),
    )
}

pub(crate) async fn event_binding(
    tx: &mut RequestTransaction,
    source: &Value,
    principal: Principal,
) -> Result<Value, ApiError> {
    let chosen = &source["trigger"];
    match chosen["kind"].as_str() {
        Some("message") => {
            principal.area(tx, "inbox").await?;
            let (row, _, target) =
                crate::mail_folders::state(tx, identity(&chosen["account_id"])?).await?;
            Ok(json!({"account":row["id"],"revision":row["revision"],"target":target["revision"]}))
        }
        Some("calendar") => {
            principal.area(tx, "inbox").await?;
            if chosen["calendar_id"].is_string() {
                let id = identity(&chosen["calendar_id"])?;
                if let Some(row) = crate::calendar_view::collection(tx, id).await? {
                    Ok(
                        json!({"calendar":id,"account":row["account_id"],"revision":row["account_revision"],"path":row["path"]}),
                    )
                } else {
                    crate::calendar_read::guard(tx, id).await?;
                    let event=query(tx,"SELECT jsonb_build_object('revision',revision,'payload',payload) FROM inbox_calendar_events WHERE id=$1 AND NOT coalesce((payload->>'_trashed')::boolean,false)",identity(&chosen["sample"]["uid"])?).await?;
                    Ok(json!({"calendar":id,"event":code_content::signature(&event)}))
                }
            } else {
                let (row, _, target) =
                    crate::calendar_remote::state(tx, identity(&chosen["account_id"])?).await?;
                Ok(
                    json!({"account":row["id"],"revision":row["revision"],"target":target["revision"]}),
                )
            }
        }
        Some("service") => {
            principal.area(tx, "services").await?;
            query(tx,"SELECT jsonb_build_object('revision',s.revision,'input_revision',i.revision,'service_revision',i.service_revision) FROM service_access s JOIN code_service_inputs i ON i.service_id=s.id WHERE s.id=$1 AND s.user_id=lumen_uid() AND NOT s.revoked",identity(&chosen["service_id"])?).await
        }
        _ => Ok(Value::Null),
    }
}

async fn event_source(
    db: &Database,
    tx: &mut RequestTransaction,
    source: &Value,
    proof: &Value,
    principal: Principal,
) -> Result<(), ApiError> {
    let current = event_snapshot(db, tx, source, proof, principal).await?;
    if current.is_null() {
        if !proof.is_null() {
            return Err(changed());
        }
    } else if current["proof"] != *proof
        && !(source["trigger"]["kind"] == "service" && proof.is_null())
    {
        return Err(changed());
    }
    Ok(())
}

async fn sources(
    db: &Database,
    tx: &mut RequestTransaction,
    item: &Value,
    run: &Value,
    principal: Principal,
) -> Result<(), ApiError> {
    let value = &run["value"];
    let plan = &value["plan"];
    let nodes = plan["nodes"]
        .as_array()
        .filter(|v| !v.is_empty() && v.len() <= 200)
        .ok_or_else(invalid)?;
    if plan["version"] != 3 {
        // An earlier plan format: only its read and task steps name anything to recheck.
        if item["archived"] == true || item["revision"] != run["entry_revision"] {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Gespeicherter Ablauf geändert. Diesen Durchlauf abbrechen und neu starten.",
            ));
        }
        for node in nodes {
            match node["kind"].as_str() {
                Some("read_file") => source(tx, principal, &config(node)?).await?,
                Some("create_task") => {
                    principal.area(tx, "projects").await?;
                    let project = identity(&config(node)?["project_id"])?;
                    let current = crate::project_collections::current(tx, project).await?;
                    if current["archived"] == true
                        || !matches!(current["role"].as_str(), Some("manager" | "editor"))
                    {
                        return Err(changed());
                    }
                }
                _ => {}
            }
        }
        return Ok(());
    }
    let start = config(&nodes[0])?;
    let mut projects = BTreeMap::<Uuid, bool>::new();
    let mut refs = Vec::new();
    let mut areas = BTreeSet::new();
    principal.area(tx, "tasks").await?;
    for node in nodes {
        let kind = node["kind"].as_str().ok_or_else(invalid)?;
        if kind == "read_file" {
            refs.push(config(node)?);
        }
        if kind == "manual" && start["kind"] == "file" && !start["ref"].is_null() {
            refs.push(start["ref"].clone());
        }
        match kind {
            "manual" if start["kind"] == "project" => {
                projects
                    .entry(identity(&start["project_id"])?)
                    .or_insert(false);
            }
            "project_note" | "create_task" => {
                projects.insert(identity(&config(node)?["project_id"])?, true);
            }
            "mail_action" => {
                areas.insert("inbox");
                let v = config(node)?;
                if v["action"] == "attachments" {
                    areas.insert("drive");
                }
                if v["action"] == "project" {
                    projects.insert(identity(&v["project_id"])?, true);
                }
            }
            "save_note" => {
                areas.insert("notes");
            }
            "save_file" => {
                areas.insert("artifacts");
            }
            "notify" => {
                areas.insert("notifications");
            }
            "tool" => {
                let tool = config(node)?;
                let current=query(tx,"SELECT jsonb_build_object('kind',kind,'archived',archived,'revision',revision) FROM code_library WHERE id=$1 FOR SHARE",identity(&tool["id"])?).await?;
                if current["archived"] == true
                    || current["kind"] != "tool"
                    || current["revision"] != tool["revision"]
                {
                    return Err(changed());
                }
            }
            _ => {}
        }
    }
    for area in areas {
        principal.area(tx, area).await?;
    }
    let bound_folder = folder(tx, &start).await?;
    for r in refs {
        source(tx, principal, &r).await?;
    }
    for (id, write) in projects {
        principal.area(tx, "projects").await?;
        let current = crate::project_collections::current(tx, id).await?;
        if current["archived"] == true
            || write && !matches!(current["role"].as_str(), Some("manager" | "editor"))
        {
            return Err(changed());
        }
        for node in nodes {
            let kind = node["kind"].as_str().ok_or_else(invalid)?;
            if !(matches!(kind, "project_note" | "create_task" | "mail_action")
                || kind == "manual" && start["kind"] == "project")
            {
                continue;
            }
            let v = config(node)?;
            if v["project_id"] != json!(id) {
                continue;
            }
            if kind == "create_task" {
                let parent:Option<Uuid>=sqlx::query_scalar("SELECT id FROM project_items WHERE id=$1 AND project_id=$2 AND kind='initiative' AND NOT archived").bind(identity(&v["parent_id"])?).bind(id).fetch_optional(tx.connection()).await?;
                if parent.is_none() {
                    return Err(changed());
                }
            } else {
                let expected = value["project_revisions"]
                    .get(id.to_string())
                    .unwrap_or(&v["revision"]);
                if current["revision"] != *expected {
                    return Err(changed());
                }
            }
        }
    }
    if let Some(blocks) = start.get("blocks") {
        let contents = &value["contents"];
        if contents.is_null() {
            return Err(changed());
        }
        let resolved = code_content::resolve(
            tx,
            principal,
            blocks,
            &contents["since"],
            &contents["until"],
            contents["zone"].as_str().ok_or_else(invalid)?,
        )
        .await?;
        if resolved["signature"] != contents["signature"] {
            return Err(changed());
        }
    }
    if !value["project_events"].is_null() {
        let actual = if start["kind"] == "project" {
            let id = identity(&start["project_id"])?;
            let latest:i64=sqlx::query_scalar("SELECT coalesce(max(id),0) FROM events WHERE project_id=$1 AND kind='project.changed'").bind(id).fetch_one(tx.connection()).await?;
            json!({id.to_string():latest})
        } else {
            json!({})
        };
        if value["project_events"] != actual {
            return Err(changed());
        }
    }
    if !value["project_metadata"].is_null() {
        let actual = if start["kind"] == "project" {
            let id = identity(&start["project_id"])?;
            json!({id.to_string():project_state(tx,id).await?})
        } else {
            json!({})
        };
        if value["project_metadata"] != actual {
            return Err(changed());
        }
    }
    event_source(db, tx, &start, &value["remote_proof"], principal).await?;
    if value["event"]["background"] == true {
        let trigger=query(tx,"SELECT jsonb_build_object('enabled',enabled,'entry_revision',entry_revision,'revision',revision,'device_id',device_id,'device_revision',device_revision,'desktop_bound',desktop_bound) FROM code_block_triggers WHERE entry_id=$1 FOR SHARE",identity(&run["entry_id"])?).await?;
        if trigger["enabled"] != true || trigger["entry_revision"] != run["entry_revision"] {
            return Err(changed());
        }
        if principal.bound
            && (trigger["desktop_bound"] != true
                || trigger["device_id"] != value["device_id"]
                || trigger["device_revision"] != value["desktop_code_revision"]
                || trigger["revision"] != value["event"]["trigger_revision"])
        {
            return Err(changed());
        }
        if value["event"]["kind"] == "folder" {
            let (folder, file) = bound_folder.ok_or_else(changed)?;
            let observed = &value["event"]["observed"];
            if observed["folder_id"] != json!(folder)
                || file
                    .as_object()
                    .ok_or_else(invalid)?
                    .iter()
                    .any(|(k, v)| observed[k] != *v)
            {
                return Err(changed());
            }
        }
    }
    if item["archived"] == true || item["revision"] != run["entry_revision"] {
        return Err(changed());
    }
    Ok(())
}

pub(crate) async fn task(
    db: &Database,
    tx: &mut RequestTransaction,
    task: &Value,
) -> Result<(), ApiError> {
    task_scope(db, tx, task, true, None).await.map(drop)
}

pub(crate) async fn local_tool(
    db: &Database,
    tx: &mut RequestTransaction,
    task: &Value,
    name: &str,
) -> Result<(), ApiError> {
    task_scope(db, tx, task, true, Some(name)).await.map(drop)
}

/// `true` when a Code block run owns the task (also through the retries of one).
pub(crate) async fn control_task(
    db: &Database,
    tx: &mut RequestTransaction,
    task: &Value,
) -> Result<bool, ApiError> {
    task_scope(db, tx, task, false, None).await
}

/// `true` when a Code block run in the task's retry lineage owns it and still holds.
async fn task_scope(
    db: &Database,
    tx: &mut RequestTransaction,
    task: &Value,
    for_tool: bool,
    tool_name: Option<&str>,
) -> Result<bool, ApiError> {
    if task["rerun_of"].is_null()
        && !task["idempotency_key"]
            .as_str()
            .is_some_and(|k| k.starts_with("block:"))
    {
        return Ok(false);
    }
    let id = identity(&task["id"])?;
    let direct = task["idempotency_key"].as_str().and_then(run_id);
    let keys:Vec<String>=sqlx::query_scalar("WITH RECURSIVE lineage AS (SELECT id,rerun_of,idempotency_key FROM tasks WHERE id=$1 UNION SELECT t.id,t.rerun_of,t.idempotency_key FROM tasks t JOIN lineage l ON t.id=l.rerun_of) SELECT idempotency_key FROM lineage LIMIT 1001").bind(id).fetch_all(tx.connection()).await?;
    if keys.len() > 1000 {
        return Err(changed());
    }
    let mut runs = BTreeSet::new();
    for key in keys {
        if let Some(id) = run_id(&key) {
            runs.insert(id);
        }
    }
    let mut bound = Vec::new();
    for identity in runs {
        let run:Option<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'owner_id',owner_id,'entry_id',entry_id,'entry_revision',entry_revision,'state',state,'cursor',cursor,'testing',testing,'value',value) FROM code_block_runs WHERE id=$1 AND owner_id=lumen_uid()").bind(identity).fetch_optional(tx.connection()).await?;
        let Some(Json(run)) = run else {
            return Err(changed());
        };
        bound.push(run);
    }
    if bound.len() > 1 {
        return Err(changed());
    }
    let Some(run) = bound.pop() else {
        return Ok(false);
    };
    if run["value"]["device_id"].as_str() != task["tool_device_id"].as_str() {
        return Err(changed());
    }
    let item=query(tx,"SELECT jsonb_build_object('id',id,'archived',archived,'revision',revision,'definition',definition) FROM code_library WHERE id=$1 FOR SHARE",identity(&run["entry_id"])?).await?;
    let current=query(tx,"SELECT jsonb_build_object('id',id,'owner_id',owner_id,'entry_id',entry_id,'entry_revision',entry_revision,'state',state,'cursor',cursor,'testing',testing,'value',value) FROM code_block_runs WHERE id=$1 FOR SHARE",identity(&run["id"])?).await?;
    if current != run || run["state"] == "cancelled" {
        return Err(changed());
    }
    if for_tool && direct.is_some() {
        let nodes = run["value"]["plan"]["nodes"]
            .as_array()
            .ok_or_else(invalid)?;
        let positions = nodes
            .iter()
            .enumerate()
            .filter(|(i, n)| {
                matches!(n["kind"].as_str(), Some("agent" | "tool"))
                    && run["value"]["steps"][*i]["task_id"] == task["id"]
            })
            .map(|(i, _)| i)
            .collect::<Vec<_>>();
        let cursor = run["cursor"].as_u64().ok_or_else(invalid)? as usize;
        if positions != [cursor] || run["state"] != "running" || run["testing"] == true {
            return Err(changed());
        }
    }
    let policy = item["definition"]["assistant_policy"]
        .as_str()
        .unwrap_or("");
    if for_tool
        && !policy.is_empty()
        && !match tool_name {
            Some(name) => crate::tool_contract::permits_policy(policy, name)?,
            None => false,
        }
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Ablauf erlaubt keine externen Dienstwerkzeuge.",
        ));
    }
    let principal = Principal {
        device: task["tool_device_id"]
            .as_str()
            .map(str::parse)
            .transpose()
            .map_err(|_| invalid())?,
        bound: run["value"].get("desktop_code_revision").is_some(),
    };
    if principal.bound {
        let revision = run["value"]["desktop_code_revision"]
            .as_i64()
            .filter(|v| *v > 0 && *v <= i64::from(i32::MAX))
            .ok_or_else(|| {
                if for_tool {
                    changed()
                } else {
                    ApiError(StatusCode::FORBIDDEN, crate::task_read::DENIED)
                }
            })?;
        sqlx::query("SELECT lumen_lock_code_workflow_device($1,$2)")
            .bind(principal.device.ok_or_else(changed)?)
            .bind(revision as i32)
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    }
    sources(db, tx, &item, &run, principal).await?;
    Ok(true)
}
