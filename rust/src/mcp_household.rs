//! Household devices/contracts/events under their data owner; explicit revisions, no implicit actions.
use crate::{
    access::{Database, Device, RequestTransaction, Scope, ToolCall},
    api::{ApiError, invalid},
    file_upload::Owner,
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Map, Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

/// Compared for an idempotent retry; `revision` and the owner are checked separately.
const FIELDS: [&str; 10] = [
    "kind",
    "title",
    "provider",
    "reference",
    "starts",
    "due",
    "remind_days",
    "notes",
    "file_ids",
    "archived",
];

fn contract() -> String {
    "contract".into()
}
fn thirty() -> i64 {
    30
}

#[derive(Deserialize)]
pub(crate) struct Entry {
    id: Uuid,
    #[serde(default = "contract")]
    kind: String,
    title: String,
    #[serde(default)]
    provider: String,
    #[serde(default)]
    reference: String,
    #[serde(default)]
    starts: Option<String>,
    #[serde(default)]
    due: Option<String>,
    #[serde(default = "thirty")]
    remind_days: i64,
    #[serde(default)]
    notes: String,
    #[serde(default)]
    file_ids: Vec<Uuid>,
    #[serde(default)]
    archived: bool,
    #[serde(default)]
    revision: i64,
}

fn date(value: &Option<String>) -> Result<Value, ApiError> {
    let Some(value) = value else {
        return Ok(Value::Null);
    };
    let day: jiff::civil::Date = (value.len() == 10)
        .then(|| value.parse().ok())
        .flatten()
        .filter(|d: &jiff::civil::Date| d.year() >= 1)
        .ok_or_else(invalid)?;
    Ok(json!(day.to_string()))
}

/// Display fields of a returned row (`can_write`, `linked_files`, times) are ignored as before.
pub(crate) fn entry(mut value: Value) -> Result<(Entry, Value), ApiError> {
    let object = value.as_object_mut().ok_or_else(invalid)?;
    if ["data_owner", "owner_user_id", "owner_project_id"]
        .iter()
        .any(|k| object.contains_key(*k))
    {
        return Err(invalid());
    }
    // The same lax number/boolean text as the former model validation.
    for key in ["remind_days", "revision"] {
        let number = match object.get(key) {
            Some(Value::String(text)) => text.trim().parse::<i64>().map_err(|_| invalid())?,
            Some(Value::Number(n)) if n.as_f64().is_some_and(|f| f.fract() == 0.0) => {
                n.as_f64().unwrap_or_default() as i64
            }
            _ => continue,
        };
        object.insert(key.into(), json!(number));
    }
    if object.contains_key("archived") {
        let archived =
            crate::drive_edit::boolean(&json!({"archived": object["archived"]}), "archived", None)?;
        object.insert("archived".into(), json!(archived));
    }
    let entry: Entry = serde_json::from_value(value).map_err(|_| invalid())?;
    let text = |value: &str, min: usize, max: usize| {
        (min..=max).contains(&value.chars().count()) && !value.contains('\0')
    };
    if !matches!(entry.kind.as_str(), "device" | "contract" | "event")
        || !text(&entry.title, 1, 160)
        || !text(&entry.provider, 0, 160)
        || !text(&entry.reference, 0, 160)
        || !text(&entry.notes, 0, 8000)
        || !(0..=365).contains(&entry.remind_days)
        || entry.file_ids.len() > 20
        || !(0..=i64::from(i32::MAX)).contains(&entry.revision)
    {
        return Err(invalid());
    }
    let values = json!({"kind":entry.kind,"title":entry.title,"provider":entry.provider,
        "reference":entry.reference,"starts":date(&entry.starts)?,"due":date(&entry.due)?,
        "remind_days":entry.remind_days,"notes":entry.notes,"file_ids":entry.file_ids,
        "archived":entry.archived});
    Ok((entry, values))
}

fn public(SqlJson(mut row): SqlJson<Value>) -> Result<Value, ApiError> {
    let object = row.as_object_mut().ok_or_else(invalid)?;
    // `holds_foreign` is the stored mark (464), not what a reader is told: `outflow::mark_entries` says that, with all
    // else that makes an entry another's. So an answer without it counts as foreign.
    for key in [
        "data_owner",
        "owner_user_id",
        "owner_project_id",
        "holds_foreign",
    ] {
        object.remove(key);
    }
    Ok(crate::drive::public_row(SqlJson(row)))
}

/// `owners` narrows rows and linked files to a conversation's audience; `linked_only` then reports
/// only those file IDs.
pub(crate) async fn list_in(
    tx: &mut RequestTransaction,
    archived: bool,
    offset: i64,
    owners: Option<Vec<String>>,
    linked_only: bool,
) -> Result<Value, ApiError> {
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(h)||jsonb_build_object('can_write',lumen_data_role(h.data_owner) IN ('manager','editor'),'linked_files',COALESCE((SELECT jsonb_agg(jsonb_build_object('id',f.id,'name',f.name,'version',f.version)) FROM files f WHERE f.id=ANY(h.file_ids) AND ($3::text[] IS NULL OR f.data_owner=ANY($3::text[]::lumen_data_owner[]))),'[]'::jsonb)) FROM household h WHERE archived=$1 AND ($3::text[] IS NULL OR h.data_owner=ANY($3::text[]::lumen_data_owner[])) ORDER BY due NULLS LAST,title,id LIMIT 500 OFFSET $2")
        .bind(archived).bind(offset).bind(owners).fetch_all(tx.connection()).await?;
    let mut items = Vec::with_capacity(rows.len());
    for row in rows {
        let mut row = public(row)?;
        if linked_only {
            row["file_ids"] = row["linked_files"]
                .as_array()
                .map(|files| files.iter().map(|f| f["id"].clone()).collect())
                .unwrap_or_default();
        }
        items.push(row);
    }
    Ok(json!(items))
}

pub(crate) async fn save_in(
    tx: &mut RequestTransaction,
    (body, values): (Entry, Value),
) -> Result<Value, ApiError> {
    if !body.file_ids.is_empty()
        && !matches!(tx.session.device, Device::Browser | Device::Worker)
        && !tx.session.capabilities.iter().any(|c| c == "artifacts")
    {
        return Err(crate::access::Error::DeviceCapability.into());
    }
    let found: Option<(Uuid, Option<Uuid>)> = sqlx::query_as(
        "SELECT (data_owner).user_id,(data_owner).project_id FROM household WHERE id=$1",
    )
    .bind(body.id)
    .fetch_optional(tx.connection())
    .await?;
    let existing = found.is_some();
    let owner = found.map_or(Owner(tx.session.id, None), |(user, project)| {
        Owner(user, project)
    });
    let role: Option<String> =
        sqlx::query_scalar("SELECT lumen_data_role($1::text::lumen_data_owner)")
            .bind(owner.sql())
            .fetch_one(tx.connection())
            .await?;
    if role.is_none_or(|role| role == "reader") {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Bereich ist nicht freigegeben.",
        ));
    }
    // The same per-owner key serializes event allocation for this recipient.
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(owner.key())
        .execute(tx.connection())
        .await?;
    let mut reactivates = true;
    let mut attached: Vec<Uuid> = vec![];
    if existing {
        let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(h) FROM household h WHERE id=$1 AND data_owner=$2::text::lumen_data_owner FOR UPDATE")
            .bind(body.id).bind(owner.sql()).fetch_optional(tx.connection()).await?;
        let row = row.ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Eintrag nicht mehr zum Bearbeiten freigegeben.",
        ))?;
        // A lost successful response may be retried with the identical previous revision.
        if FIELDS.iter().all(|k| row.0[*k] == values[*k]) {
            let mut value = public(row)?;
            value["can_write"] = json!(true);
            return Ok(value);
        }
        if row.0["revision"] != json!(body.revision) {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Dieser Eintrag wurde inzwischen geändert. Bitte neu laden.",
            ));
        }
        reactivates = row.0["archived"] == true;
        attached = serde_json::from_value(row.0["file_ids"].clone()).map_err(|_| invalid())?;
    } else if body.revision != 0 {
        return Err(ApiError(StatusCode::NOT_FOUND, "Eintrag nicht gefunden."));
    }
    let unique: std::collections::HashSet<_> = body.file_ids.iter().collect();
    if unique.len() != body.file_ids.len() {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Belege nur einmal auswählen.",
        ));
    }
    // Only a receipt that is new on the entry has to be one she sees. What is on it stays: one deleted for good since,
    // and one another member of a shared project attached that she cannot see.
    let added: Vec<Uuid> = body
        .file_ids
        .iter()
        .filter(|id| !attached.contains(id))
        .copied()
        .collect();
    if !added.is_empty() {
        let visible: i64 = sqlx::query_scalar("SELECT count(*) FROM files WHERE id=ANY($1)")
            .bind(&added)
            .fetch_one(tx.connection())
            .await?;
        if visible != added.len() as i64 {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Ein Beleg ist nicht für dein Konto freigegeben.",
            ));
        }
    }
    if !body.archived && reactivates {
        let active: i64 = sqlx::query_scalar("SELECT count(*) FROM household WHERE data_owner=$1::text::lumen_data_owner AND NOT archived")
            .bind(owner.sql()).fetch_one(tx.connection()).await?;
        if active >= 500 {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Maximal 500 aktive Haushaltseinträge. Bitte alte Einträge archivieren.",
            ));
        }
    }
    let sql = if existing {
        "UPDATE household SET kind=$3,title=$4,provider=$5,reference=$6,starts=$7::date,due=$8::date,remind_days=$9,notes=$10,file_ids=$11,archived=$12,revision=revision+1,updated=now() WHERE id=$1 AND data_owner=$2::text::lumen_data_owner RETURNING to_jsonb(household)"
    } else {
        "INSERT INTO household(id,data_owner,kind,title,provider,reference,starts,due,remind_days,notes,file_ids,archived) VALUES($1,$2::text::lumen_data_owner,$3,$4,$5,$6,$7::date,$8::date,$9,$10,$11,$12) ON CONFLICT(id) DO NOTHING RETURNING to_jsonb(household)"
    };
    let row: Option<SqlJson<Value>> = sqlx::query_scalar(sql)
        .bind(body.id)
        .bind(owner.sql())
        .bind(&body.kind)
        .bind(&body.title)
        .bind(&body.provider)
        .bind(&body.reference)
        .bind(values["starts"].as_str())
        .bind(values["due"].as_str())
        .bind(body.remind_days as i32)
        .bind(&body.notes)
        .bind(&body.file_ids)
        .bind(body.archived)
        .fetch_optional(tx.connection())
        .await?;
    let row = row.ok_or(ApiError(
        StatusCode::CONFLICT,
        "Diese Eintrags-ID ist bereits vergeben.",
    ))?;
    crate::drive_edit::event(tx, &owner, "household.changed", json!({"id": body.id})).await?;
    let mut value = public(row)?;
    value["can_write"] = json!(true);
    Ok(value)
}

#[derive(Deserialize)]
pub(crate) struct List {
    archived: Option<String>,
    offset: Option<String>,
}

pub(crate) async fn entries(
    State(db): State<Database>,
    Query(input): Query<List>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db
        .begin(&headers, &Method::GET, Scope::Area("household"))
        .await?;
    let archived = match input.archived {
        None => false,
        Some(value) => crate::drive_edit::boolean(&json!({ "value": value }), "value", None)?,
    };
    let offset = match input.offset {
        None => 0,
        Some(value) => value
            .parse()
            .ok()
            .filter(|v| (0..=1_000_000).contains(v))
            .ok_or_else(invalid)?,
    };
    let value = list_in(&mut tx, archived, offset, None, false).await?;
    tx.commit().await?;
    Ok(Json(value))
}

pub(crate) async fn save(
    State(db): State<Database>,
    Path(identity): Path<String>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, mut value, slot) = crate::notes::input(
        &db,
        request,
        256 * 1024,
        Some(Scope::Area("household")),
        "household",
    )
    .await?;
    let identity = Uuid::parse_str(&identity).map_err(|_| invalid())?;
    // "Daraus anlegen" in Chat & Meet: the message whose words the entry takes, recorded with it (`lumen_chat_taken`).
    let from = crate::chat_links::take_origin(&mut value)?;
    let body = entry(value)?;
    if body.0.id != identity {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Eintrag und Adresse stimmen nicht überein.",
        ));
    }
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        let mut tx = db
            .begin(&headers, &Method::PUT, Scope::Area("household"))
            .await?;
        let value = save_in(&mut tx, body).await?;
        if let Some(message) = from {
            crate::chat_links::record(&mut tx, message, "household", identity).await?;
        }
        tx.commit().await?;
        Ok(value)
    })
    .await
    .map(Json)
}

#[derive(Default, Deserialize)]
#[serde(default, deny_unknown_fields)]
struct Read {
    archived: bool,
    offset: i64,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Save {
    entry: Value,
}

/// A tool's save names what changes: what it leaves out stays as stored, `null` or an empty value takes it away, and
/// without an id it is a new entry under the call's own. (The app's save, `save_in`, replaces every field.)
async fn save_named(call: &mut ToolCall, named: Value, operation: Uuid) -> Result<Value, ApiError> {
    let Value::Object(mut named) = named else {
        return Err(invalid());
    };
    let id = match named.get("id").and_then(Value::as_str) {
        None | Some("") => operation,
        Some(id) => id.parse().map_err(|_| invalid())?,
    };
    let stored: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(h) FROM household h WHERE id=$1")
            .bind(id)
            .fetch_optional(call.request.connection())
            .await?;
    let at = stored
        .as_ref()
        .and_then(|row| row.0["revision"].as_i64())
        .unwrap_or(0);
    let kept = |row: &Value| -> Map<String, Value> {
        FIELDS
            .iter()
            .map(|key| ((*key).to_owned(), row[*key].clone()))
            .collect()
    };
    let before = stored.map(|SqlJson(row)| kept(&row));
    // The steps of one card on one entry follow each other, and what a step did not set out to change stays as it
    // stands (`acts::meant`).
    let named_at = named.get("revision").and_then(Value::as_i64).unwrap_or(0);
    if before.is_some() && named_at > 0 {
        let (from, base) = crate::acts::chain(call, id, named_at).await?;
        if let Some(base) = &base {
            named.remove("id");
            named.remove("revision");
            // A field named `null` or empty says what an entry without it says.
            let empty =
                |v: &Value| v.is_null() || v == "" || v.as_array().is_some_and(Vec::is_empty);
            crate::acts::meant(&mut named, |key, value| {
                base.get(key)
                    .is_some_and(|was| was == value || empty(was) && empty(value))
            });
        }
        named.insert("revision".into(), json!(from));
    }
    let mut fields = before.clone().unwrap_or_default();
    for (key, value) in named {
        // Only the fields the contract lets be `null` can be taken away: without them `Entry` has its empty value.
        if value.is_null() || value == "" {
            fields.remove(&key);
        } else {
            fields.insert(key, value);
        }
    }
    fields.insert("id".into(), json!(id));
    let saved = save_in(&mut call.request, entry(Value::Object(fields))?).await?;
    let mut answer = json!({"id": id, "revision": saved["revision"]});
    crate::acts::way_back(call.allowed(), &mut answer, |answer| {
        // The app removes an entry by archiving it, so does taking a new one back.
        let mut was = before.unwrap_or_else(|| {
            let mut new = kept(&saved);
            new.insert("archived".into(), json!(true));
            new
        });
        was.insert("id".into(), json!(id));
        let mut back = json!({"op":"household_change","before":was,"revision":answer["revision"]});
        // A step that found everything done moved nothing: it is no link between the steps of a card (`acts::chain`),
        // or her own change in the meantime would count as one of them.
        if answer["revision"] != at {
            back["target"] = json!(id);
            back["from"] = json!(at);
            back["to"] = answer["revision"].clone();
        }
        back
    });
    Ok(answer)
}

/// The run's and the paired computer's household tools.
pub(crate) async fn tool(call: &mut ToolCall, operation: Option<Uuid>) -> Result<Value, ApiError> {
    match call.name.as_str() {
        "lumen_household_list" => {
            let args: Read =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            if !(0..=5000).contains(&args.offset) {
                return Err(invalid());
            }
            let owners = call.file_owners().await?;
            let mut rows =
                list_in(&mut call.request, args.archived, args.offset, owners, true).await?;
            // It counts by content (`reads_foreign: "content"`): each entry says it.
            crate::outflow::mark_entries(&mut call.request, &mut rows).await?;
            Ok(rows)
        }
        "lumen_household_entries" => {
            let args: Read =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            if !(0..=1_000_000).contains(&args.offset) {
                return Err(invalid());
            }
            list_in(&mut call.request, args.archived, args.offset, None, false).await
        }
        "lumen_household_save" => {
            let operation = operation.ok_or_else(invalid)?;
            let args: Save =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            save_named(call, args.entry, operation).await
        }
        _ => Err(invalid()),
    }
}
