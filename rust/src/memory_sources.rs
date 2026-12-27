//! Source receipts expose current metadata, never retained copies of the text.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
};

use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method, Uri},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::{BTreeMap, BTreeSet};
use uuid::Uuid;

async fn device_area(
    tx: &mut RequestTransaction,
    device: Option<&Value>,
    area: &str,
) -> Result<bool, ApiError> {
    let Some(device) = device else {
        return Ok(true);
    };
    if !device["capabilities"]
        .as_array()
        .is_some_and(|caps| caps.iter().any(|value| value == area))
    {
        return Ok(false);
    }
    let sql = if device["kind"] == "mobile" {
        "SELECT lumen_lock_mobile($1,$2)"
    } else {
        "SELECT lumen_lock_desktop_device($1,$2)"
    };
    sqlx::query(sql)
        .bind(
            device["id"]
                .as_str()
                .ok_or_else(invalid)?
                .parse::<Uuid>()
                .map_err(|_| invalid())?,
        )
        .bind(area)
        .execute(tx.connection())
        .await
        .map_err(|error| {
            crate::task_read::policy(error, "Die Quellenfreigabe des Geräts wurde geändert.")
        })?;
    Ok(true)
}

/// Whether this run may be given the person's memory: where the rights of the run refuse its memory tool, nothing
/// is given along either (`tool_dispatch::Tools::permitted`: a member's run in a shared Bestand, a conversation others read, an
/// automation step that reads local content only). The device's grant and the memory switch are judged where the
/// memory is read.
async fn allowed(tx: &mut RequestTransaction, task: &Value, id: Uuid) -> Result<bool, ApiError> {
    const TOOL: &str = "lumen_memory_list";
    if crate::tool_dispatch::bestand_only(tx, id).await?
        || !crate::tool_contract::shared(TOOL) && crate::project_chat::shared(tx, id).await?
    {
        return Ok(false);
    }
    let policy = match crate::taskexec::step_of(task) {
        Some(run) => crate::taskexec::step_policy(tx, run).await?,
        None => String::new(),
    };
    crate::tool_contract::permits_policy(&policy, TOOL)
}

/// What fits the task of a run: the memory, where the run's rights give it (`allowed`), and with `notes` the notes
/// too, for a run that cannot search them itself.
pub(crate) async fn recall(
    tx: &mut RequestTransaction,
    task: &Value,
    notes: bool,
) -> Result<Value, ApiError> {
    use crate::memory_retrieval::{Kind, Selection, Shape};
    if task["kind"] != "assistant" {
        return Err(invalid());
    }
    if !task["quellen"].is_null() {
        return Ok(json!([]));
    }
    let destination = crate::photo_publish::owner(task)?;
    let owners: Vec<String> = sqlx::query_scalar("WITH source AS (SELECT lumen_data_destinations() AS owner) SELECT owner::text FROM source WHERE NOT EXISTS(SELECT 1 FROM lumen_data_members($1::text::lumen_data_owner) recipient WHERE NOT EXISTS(SELECT 1 FROM lumen_data_members(source.owner) allowed WHERE allowed.user_id=recipient.user_id))")
        .bind(destination.sql()).fetch_all(tx.connection()).await?;
    let id: Uuid = task["id"]
        .as_str()
        .ok_or_else(invalid)?
        .parse()
        .map_err(|_| invalid())?;
    let device = tx.task_device(id).await?;
    let memory = allowed(tx, task, id).await?;
    let mut rows = Vec::new();
    for (kind, area, limit, wanted) in [
        (Kind::Memory, "memory", 6, memory),
        (Kind::Note, "notes", 4, notes),
    ] {
        if !wanted || !device_area(tx, device.as_ref(), area).await? {
            continue;
        }
        let matches = crate::memory_retrieval::query(
            tx,
            kind,
            Some(&owners),
            Selection {
                query: task["prompt"].as_str().ok_or_else(invalid)?,
                offset: 0,
                limit,
                category: None,
                shape: Shape::Prompt,
            },
        )
        .await?;
        rows.extend(matches.rows.into_iter().map(|mut row| {
            if let Some(excerpt) = row["excerpt"].as_str() {
                let excerpt: String = excerpt.chars().take(1900).collect();
                // The search's own excerpt of a text is a part of it too.
                if excerpt.chars().count() < row["body"].as_str().unwrap_or("").chars().count() {
                    row["cut"] = json!(true);
                }
                row["excerpt"] = json!(excerpt);
            }
            row
        }));
    }
    Ok(json!(rows))
}

/// Whether one of these turns was given a memory that the run of `task` may not be given any more: deleted,
/// forgotten or withdrawn from Lumen (not released, the memory switched off, the device without the right). Asked
/// only after a source has refused, to tell the person what happened; it decides nothing.
pub(crate) async fn gone(
    tx: &mut RequestTransaction,
    task: &Value,
    turns: &[Uuid],
) -> Result<bool, ApiError> {
    let given: Vec<Uuid> = sqlx::query_scalar("SELECT DISTINCT d.id FROM tasks t CROSS JOIN LATERAL jsonb_array_elements(t.context_sources) given JOIN documents d ON d.id=(given->>'id')::uuid AND d.kind='memory' WHERE t.id=ANY($1)")
        .bind(turns)
        .fetch_all(tx.connection())
        .await?;
    if given.is_empty() {
        return Ok(false);
    }
    let id: Uuid = task["id"]
        .as_str()
        .ok_or_else(invalid)?
        .parse()
        .map_err(|_| invalid())?;
    let device = tx.task_device(id).await?;
    let destination = crate::photo_publish::owner(task)?;
    Ok(crate::proposal_sources::documents(tx, &given, &destination)
        .await
        .is_err()
        || !matches!(device_area(tx, device.as_ref(), "memory").await, Ok(true)))
}

pub(crate) async fn record(
    tx: &mut RequestTransaction,
    task: &Value,
    references: Value,
) -> Result<Value, ApiError> {
    references_map(&references)?;
    let task_id: Uuid = task["id"]
        .as_str()
        .ok_or_else(invalid)?
        .parse()
        .map_err(|_| invalid())?;
    sqlx::query(
        "UPDATE tasks SET context_sources=$1 WHERE id=$2 AND generation=$3 AND state='running'",
    )
    .bind(SqlJson(&references))
    .bind(task_id)
    .bind(task["generation"].as_i64().ok_or_else(invalid)? as i32)
    .execute(tx.connection())
    .await?;
    let device = tx.task_device(task_id).await?;
    check(
        tx,
        &crate::photo_publish::owner(task)?,
        None,
        &references,
        device.as_ref(),
    )
    .await?;
    Ok(json!({"ok":true}))
}

fn references_map(references: &Value) -> Result<BTreeMap<Uuid, i64>, ApiError> {
    let items = references
        .as_array()
        .filter(|items| items.len() <= 100)
        .ok_or_else(invalid)?;
    let mut result = BTreeMap::new();
    for item in items {
        if item.as_object().is_none_or(|row| row.len() != 2) {
            return Err(invalid());
        }
        let id = item["id"]
            .as_str()
            .ok_or_else(invalid)?
            .parse()
            .map_err(|_| invalid())?;
        let revision = item["revision"]
            .as_i64()
            .filter(|value| *value > 0 && *value <= i64::from(i32::MAX))
            .ok_or_else(invalid)?;
        if result.insert(id, revision).is_some() {
            return Err(invalid());
        }
    }
    Ok(result)
}

async fn check(
    tx: &mut RequestTransaction,
    destination: &crate::file_upload::Owner,
    run: Option<Uuid>,
    references: &Value,
    device: Option<&Value>,
) -> Result<(), ApiError> {
    let refs = references_map(references)?;
    let ids: Vec<_> = refs.keys().copied().collect();
    let mut checked = BTreeSet::new();
    for row in crate::proposal_sources::given_documents(tx, &ids, destination, run).await? {
        let area = if row["kind"] == "memory" {
            "memory"
        } else {
            "notes"
        };
        if checked.insert(area) && !device_area(tx, device, area).await? {
            return Err(crate::access::Error::DeviceCapability.into());
        }
        let id: Uuid = row["id"]
            .as_str()
            .ok_or_else(invalid)?
            .parse()
            .map_err(|_| invalid())?;
        crate::proposal_sources::given(&row, refs[&id])?;
    }
    Ok(())
}

pub(crate) async fn validate(
    tx: &mut RequestTransaction,
    task: &Value,
    ids: Value,
) -> Result<Value, ApiError> {
    let ids: Vec<Uuid> = serde_json::from_value(ids).map_err(|_| invalid())?;
    if ids.len() > 20 {
        return Err(invalid());
    }
    released(tx, task, &ids).await?;
    Ok(json!({"ok":true}))
}

/// What these turns were given has to be released to the run of `task` still. Each entry is judged once, so the cost
/// grows with what was given and not with the number of turns.
pub(crate) async fn released(
    tx: &mut RequestTransaction,
    task: &Value,
    ids: &[Uuid],
) -> Result<(), ApiError> {
    let destination = crate::photo_publish::owner(task)?;
    let run = task["id"]
        .as_str()
        .ok_or_else(invalid)?
        .parse()
        .map_err(|_| invalid())?;
    let device = tx.task_device(run).await?;
    let rows: Vec<(SqlJson<Value>, SqlJson<Vec<Value>>)> = sqlx::query_as(
        "SELECT to_jsonb(data_owner),context_sources FROM tasks WHERE id=ANY($1) FOR SHARE",
    )
    .bind(ids)
    .fetch_all(tx.connection())
    .await?;
    if rows.len() != ids.iter().collect::<BTreeSet<_>>().len() {
        return Err(crate::access::Error::Scope.into());
    }
    let mut owners = BTreeSet::new();
    let mut given = BTreeMap::<String, Value>::new();
    for (owner, references) in rows {
        owners.insert(crate::photo_publish::owner(&json!({"data_owner":owner.0}))?.sql());
        for reference in references.0 {
            // The oldest revision given: a source that must not have changed is judged by it, any other passes either way.
            let id = reference["id"].as_str().unwrap_or("").to_ascii_lowercase();
            let kept = given.entry(id).or_insert_with(|| reference.clone());
            if reference["revision"].as_i64() < kept["revision"].as_i64() {
                *kept = reference;
            }
        }
    }
    for owner in owners {
        crate::task_read::audience(tx, &owner, &destination.sql()).await?;
    }
    // A hundred is what one check takes.
    for some in given.into_values().collect::<Vec<_>>().chunks(100) {
        check(tx, &destination, Some(run), &json!(some), device.as_ref()).await?;
    }
    Ok(())
}

pub(crate) async fn listing(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db.begin(&headers, &Method::GET, Scope::Profile).await?;
    let task_uri: Uri = format!("/api/tasks/{id}").parse().map_err(|_| invalid())?;
    crate::task_access::reader(&db, &mut tx, &task_uri).await?;
    crate::task_api::result(&mut tx, id, db.origin(), crate::task_read::Columns::List).await?;
    let (source, part): (SqlJson<Value>, bool) =
        sqlx::query_as("SELECT context_sources,lumen_awaited(tasks) FROM tasks WHERE id=$1")
            .bind(id)
            .fetch_one(tx.connection())
            .await?;
    let mut refs = BTreeMap::<Uuid, BTreeSet<i64>>::new();
    for item in source.0.as_array().into_iter().flatten() {
        let id = item["id"]
            .as_str()
            .and_then(|v| v.parse().ok())
            .ok_or_else(invalid)?;
        refs.entry(id)
            .or_default()
            .insert(item["revision"].as_i64().ok_or_else(invalid)?);
    }
    let calls: Vec<SqlJson<Value>> =
        sqlx::query_scalar("SELECT source_revisions FROM assistant_tool_calls WHERE task_id=$1 AND state='completed' AND result IS NOT NULL AND result->>'uncertain' IS DISTINCT FROM 'true' AND error IS NULL")
            .bind(id)
            .fetch_all(tx.connection())
            .await?;
    for revisions in calls {
        for (key, revision) in revisions.0.as_object().into_iter().flatten() {
            // A document is keyed by its id. A key with a colon names another kind of source; one that begins with
            // an underscore is what the receipt keeps beside them (a quoted conversation, a remote service).
            if key.contains(':') || key.starts_with('_') {
                continue;
            }
            refs.entry(key.parse().map_err(|_| invalid())?)
                .or_default()
                .insert(revision.as_i64().ok_or_else(invalid)?);
        }
    }
    if !refs.is_empty()
        && let Device::Desktop { id, ref app } = tx.session.device
        && app == "code"
    {
        sqlx::query("SELECT lumen_lock_code_area($1,'memory')")
            .bind(id)
            .execute(tx.connection())
            .await
            .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    }
    let ids: Vec<_> = refs.keys().copied().collect();
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'kind',kind,'revision',revision,'memory_meta',memory_meta) FROM documents WHERE id=ANY($1) AND NOT deleted AND ((kind='memory' AND confirmed) OR (kind='note' AND ai_allowed)) ORDER BY id")
        .bind(&ids).fetch_all(tx.connection()).await?;
    let preferences = crate::memory_preferences::load(&mut tx).await?;
    let mut items = Vec::new();
    for SqlJson(row) in rows {
        if row["kind"] == "memory"
            && (preferences["enabled"] != true
                || preferences["solutions"] != true && row["memory_meta"]["kind"] == "solution")
        {
            continue;
        }
        let id: Uuid = row["id"]
            .as_str()
            .ok_or_else(invalid)?
            .parse()
            .map_err(|_| invalid())?;
        let revision = row["revision"].as_i64().ok_or_else(invalid)?;
        let current = refs
            .get(&id)
            .is_some_and(|r| r.len() == 1 && r.contains(&revision));
        if part
            && (!current
                || (!matches!(tx.session.device, Device::Browser)
                    && !tx.session.capabilities.iter().any(|v| {
                        v == if row["kind"] == "memory" {
                            "memory_sync"
                        } else {
                            "notes"
                        }
                    })))
        {
            continue;
        }
        items.push(json!({"id":id,"title":row["title"],"kind":row["kind"],"revision":revision,"state":if current{"current"}else{"changed"}}));
    }
    let mut result = json!({"unavailable":if part {0} else {refs.len()-items.len()},"items":items});
    // Only show the exact version this run saved. Never re-display a title from a stale receipt.
    if matches!(tx.session.device, Device::Browser) && preferences["enabled"] == true {
        let remembered: Vec<SqlJson<Value>> = sqlx::query_scalar(
            "SELECT jsonb_strip_nulls(jsonb_build_object('id',d.id,'title',d.title,'revision',d.revision,'undo',p.id))
             FROM assistant_tool_calls c JOIN documents d ON d.source_task=c.task_id
               AND c.result->>'id'=d.id::text AND c.result->'revision'=to_jsonb(d.revision)
             LEFT JOIN proposals p ON p.document_id=d.id AND p.task_id=c.task_id AND p.author_id=c.actor_id
               AND p.state='applied' AND p.document_revision=d.revision-1 AND p.before ? 'direct_memory'
             WHERE c.task_id=$1 AND c.actor_id=lumen_uid() AND c.state='completed'
               AND c.name='lumen_memory_propose' AND c.result->>'status'='gemerkt'
               AND d.kind='memory' AND d.confirmed AND NOT d.deleted
               AND ($2 OR d.memory_meta->>'kind' IS DISTINCT FROM 'solution')
             ORDER BY c.created,c.id",
        )
        .bind(id)
        .bind(preferences["solutions"] == true)
        .fetch_all(tx.connection())
        .await?;
        if !remembered.is_empty() {
            result["remembered"] = json!(remembered);
        }
    }
    crate::task_api::result(&mut tx, id, db.origin(), crate::task_read::Columns::List).await?;
    tx.commit().await?;
    Ok(Json(result))
}
