//! The optional source boundary of a task. Only the server resolves the mode.
//! An absent selection inherits the caller's boundary. An empty one is closed.
use super::*;
use std::collections::BTreeSet;

const DENIED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Diese Quelle gehört nicht zur Auswahl des Auftrags.",
);
const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die gewählte Quelle hat einen anderen Stand.",
);
const BAD: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Bitte jede Quelle einmal mit Art, ID und Stand angeben.",
);

#[derive(Deserialize, Serialize, Clone, PartialEq, Eq, PartialOrd, Ord)]
#[serde(deny_unknown_fields)]
pub(crate) struct Key {
    kind: String,
    id: Uuid,
    revision: i64,
}

#[derive(Deserialize, Serialize, PartialEq, Eq)]
#[serde(deny_unknown_fields)]
struct Entry {
    kind: String,
    id: Uuid,
    revision: i64,
    mode: String,
}

impl Entry {
    fn key(&self) -> Key {
        Key {
            kind: self.kind.clone(),
            id: self.id,
            revision: self.revision,
        }
    }
}

pub(crate) fn requested<'de, D: serde::Deserializer<'de>>(
    d: D,
) -> Result<Option<Vec<Key>>, D::Error> {
    Vec::<Key>::deserialize(d).map(Some)
}

fn stored(value: &Value) -> Result<Option<Vec<Entry>>, ApiError> {
    if value.is_null() {
        return Ok(None);
    }
    if !value
        .as_array()
        .is_some_and(|list| list.iter().all(Value::is_object))
    {
        return Err(BAD);
    }
    let entries: Vec<Entry> = serde_json::from_value(value.clone()).map_err(|_| BAD)?;
    let mut seen = BTreeSet::new();
    for e in &entries {
        if !matches!(
            e.kind.as_str(),
            "note" | "file" | "conversation" | "context"
        ) || !matches!(e.mode.as_str(), "copy" | "reference")
            || !(1..=i64::from(i32::MAX)).contains(&e.revision)
            || e.kind == "context" && e.mode != "reference"
            || !seen.insert((&e.kind, e.id))
        {
            return Err(BAD);
        }
    }
    Ok(Some(entries))
}

/// A bounded parent can delegate a narrower selection but never a wider one.
/// With no explicit selection it delegates the same inputs, including an empty set.
pub(crate) fn bound(task: &Value, wanted: Option<Vec<Key>>) -> Result<Vec<Key>, ApiError> {
    let mut allowed = BTreeSet::new();
    for a in task["attachments"].as_array().ok_or(BAD)? {
        let key: Key = serde_json::from_value(
            serde_json::json!({"kind":a["kind"],"id":a["id"],"revision":a["revision"]}),
        )
        .map_err(|_| BAD)?;
        if !allowed.insert(key) {
            return Err(BAD);
        }
    }
    match wanted {
        Some(keys) if keys.iter().all(|key| allowed.contains(key)) => Ok(keys),
        Some(_) => Err(DENIED),
        None => Ok(allowed.into_iter().collect()),
    }
}

/// Resolve against the caller's actual material, never against an account-wide search.
pub(crate) fn resolve(
    task: &Value,
    wanted: Option<Vec<Key>>,
    attachments: &mut Vec<Value>,
    ids: &mut Vec<Uuid>,
) -> Result<Option<Value>, ApiError> {
    let inherited = stored(&task["quellen"])?;
    let Some(mut keys) = wanted.or_else(|| {
        inherited
            .as_ref()
            .map(|list| list.iter().map(Entry::key).collect())
    }) else {
        return Ok(None);
    };
    keys.sort();
    let mut entries = Vec::new();
    let mut selected = Vec::new();
    let mut contexts = Vec::new();
    let mut seen = BTreeSet::new();
    for key in keys {
        if !(1..=i64::from(i32::MAX)).contains(&key.revision)
            || !seen.insert((key.kind.clone(), key.id))
        {
            return Err(BAD);
        }
        let mode = match key.kind.as_str() {
            "context" => {
                if !ids.contains(&key.id) {
                    return Err(DENIED);
                }
                let mut proof = task["context_sources"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .filter(|v| v["id"] == json!(key.id));
                let item = proof.next().ok_or(DENIED)?;
                if item["revision"] != key.revision || proof.next().is_some() {
                    return Err(CHANGED);
                }
                contexts.push(key.id);
                "reference".to_owned()
            }
            "note" | "conversation" | "file" => {
                let mut matches = attachments
                    .iter()
                    .filter(|v| v["kind"] == key.kind && v["id"] == json!(key.id));
                let source = matches.next().ok_or(DENIED)?;
                if source["revision"] != key.revision || matches.next().is_some() {
                    return Err(CHANGED);
                }
                let mode = source["mode"]
                    .as_str()
                    .filter(|m| matches!(*m, "copy" | "reference"))
                    .ok_or(BAD)?;
                selected.push(source.clone());
                mode.to_owned()
            }
            _ => return Err(BAD),
        };
        let entry = Entry {
            kind: key.kind,
            id: key.id,
            revision: key.revision,
            mode,
        };
        if inherited
            .as_ref()
            .is_some_and(|limit| !limit.contains(&entry))
        {
            return Err(DENIED);
        }
        entries.push(entry);
    }
    *attachments = selected;
    *ids = contexts;
    Ok(Some(json!(entries)))
}

/// Recheck the material before opening it and after any transaction-free extraction.
/// A copy belongs to the task. A live document must still count (`proposal_sources::given`).
pub(crate) fn verify(task: &Value, documents: &[Value]) -> Result<(), ApiError> {
    let Some(entries) = stored(&task["quellen"])? else {
        return Ok(());
    };
    let refs = task["attachments"].as_array().ok_or(BAD)?;
    let ids = task["context_ids"].as_array().ok_or(BAD)?;
    if entries.len() != refs.len() + ids.len() || documents.len() != ids.len() {
        return Err(DENIED);
    }
    for e in entries {
        if e.kind == "context" {
            if !ids.contains(&json!(e.id))
                || !documents.iter().any(|row| {
                    row["id"] == json!(e.id)
                        && crate::proposal_sources::given(row, e.revision).is_ok()
                })
            {
                return Err(CHANGED);
            }
        } else if !refs.iter().any(|r| {
            r["kind"] == e.kind
                && r["id"] == json!(e.id)
                && r["revision"] == e.revision
                && r["mode"] == e.mode
        }) {
            return Err(DENIED);
        }
    }
    Ok(())
}

pub(crate) async fn live(tx: &mut RequestTransaction, task: &Value) -> Result<(), ApiError> {
    let id = crate::taskexec_context::uuid(&task["id"])?;
    // Check the snapshot even if a selection was cleared. With both rows open,
    // the ordinary run and tool checks alone govern the parent and its routine.
    let valid:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks t JOIN tasks r ON r.id=(SELECT lumen_root($1))
        WHERE t.id=$1 AND t.actor_id=lumen_uid() AND t.quellen IS NOT DISTINCT FROM $2
        AND (t.engine_trace->'source_start' IS NULL OR t.engine_trace#>'{source_start,selection}'=coalesce(t.quellen,'null'::jsonb))
        AND ((t.quellen IS NULL AND r.quellen IS NULL) OR (
        t.quellen IS NOT NULL AND (r.quellen IS NULL OR r.quellen @> t.quellen)
        AND r.actor_id=t.actor_id AND r.data_owner=t.data_owner
        AND (t.id=r.id OR (r.state IN ('running','waiting_approval','queued') AND r.generation=t.delegated_generation))
        AND t.attachments=$3 AND t.context_ids=$4 AND t.tool_device_id IS NOT DISTINCT FROM r.tool_device_id AND t.tool_device_id IS NOT DISTINCT FROM $5
        AND ((t.engine_session IS NULL AND t.engine_trace#>>'{source_start,session}' IS NULL) OR (t.engine_trace#>>'{source_start,session}'=t.engine_session
             AND t.engine_trace#>>'{source_start,task}'=t.id::text
             AND jsonb_typeof(t.engine_trace#>'{source_start,generation}')='number'
             AND (t.engine_trace#>'{source_start,generation}') BETWEEN '1'::jsonb AND to_jsonb(t.generation) AND t.engine_trace#>'{source_start,selection}'=t.quellen))
        AND (t.engine_trace->'resume'->>'count' IS NULL OR t.engine_session IS NOT NULL)
        AND (r.routine_id IS NULL OR EXISTS(SELECT 1 FROM routines a WHERE a.id=r.routine_id AND a.user_id=r.actor_id
          AND a.data_owner=r.data_owner AND a.revision=r.routine_revision AND (a.enabled OR r.manual_run)))
        )))")
        .bind(id).bind(task["quellen"].as_array().map(SqlJson)).bind(SqlJson(&task["attachments"])).bind(SqlJson(&task["context_ids"]))
        .bind(task["tool_device_id"].as_str().map(str::parse::<Uuid>).transpose().map_err(|_| BAD)?)
        .fetch_one(tx.connection()).await?;
    if !valid {
        return Err(DENIED);
    }
    Ok(())
}

/// A task passed to a device cannot acquire a source outside its current areas.
pub(crate) async fn device(
    tx: &mut RequestTransaction,
    id: Uuid,
    task: &Value,
) -> Result<(), ApiError> {
    if task["quellen"].is_null() {
        return Ok(());
    }
    let Some(device) = tx.task_device(id).await? else {
        return Ok(());
    };
    let grants = serde_json::from_value(device["capabilities"].clone()).map_err(|_| DENIED)?;
    crate::taskexec_device::sources(tx, task, &grants)
        .await
        .map_err(|_| DENIED)
}

/// No arbitrary tool access with a closed selection, for any task.
pub(crate) fn tools(open: bool) -> Result<(), ApiError> {
    if !open {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Auftrag darf nur die gewählten Quellen lesen.",
        ));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn inherited_selection_cannot_be_widened_or_reinterpreted() {
        let a = json!({"id":Uuid::new_v4(),"kind":"note","mode":"copy","revision":1});
        let b = json!({"id":Uuid::new_v4(),"kind":"note","mode":"reference","revision":1});
        let task = json!({"quellen":[a]});
        let mut refs = vec![b.clone(), a.clone()];
        assert_eq!(
            resolve(&task, None, &mut refs, &mut vec![]).ok().flatten(),
            Some(json!([a]))
        );
        assert_eq!(refs, vec![a.clone()]);
        let key = serde_json::from_value::<Entry>(b.clone()).unwrap().key();
        assert!(resolve(&task, Some(vec![key]), &mut vec![b], &mut vec![]).is_err());
        let mut changed = a.clone();
        changed["mode"] = json!("reference");
        assert!(resolve(&task, None, &mut vec![changed], &mut vec![]).is_err());
        assert!(resolve(&task, None, &mut vec![a.clone(), a], &mut vec![]).is_err());
        assert!(resolve(&json!({"quellen":{}}), None, &mut vec![], &mut vec![]).is_err());
    }
}
