//! Select the current source boundary without reviving superseded conversation context.
use crate::{
    access::RequestTransaction,
    api::{ApiError, invalid},
    task_sources::Source,
};
use axum::http::StatusCode;
use serde_json::Value;
use sqlx::types::Json;
use std::collections::{BTreeMap, BTreeSet};
use uuid::Uuid;

pub(crate) struct Selection {
    pub rows: Vec<Value>,
    pub boundary: Option<Uuid>,
    pub refs: Vec<Source>,
    /// The selected sources exactly as their turns stored them (a confirmed copy keeps its
    /// text), in the order they were first selected.
    pub attachments: Vec<Value>,
    pub ids: Vec<Uuid>,
}
type Key = (String, Uuid);
type Version = (Option<i64>, String);
type Versions = BTreeMap<Key, BTreeSet<Version>>;
fn uuid(value: &Value) -> Result<Uuid, ApiError> {
    value
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(invalid)
}
/// What a selection holds on to: the version that was chosen, of a named note none (`Source::named`).
fn chosen(source: &Source) -> Version {
    let revision = source.revision.as_i64().filter(|_| !source.named());
    (revision, source.mode.clone())
}
/// A note or a memory the turn was given along or read itself.
fn named() -> Version {
    (None, "reference".into())
}
fn reset(refs: &BTreeMap<Key, Source>) -> Versions {
    refs.iter()
        .map(|(key, source)| (key.clone(), BTreeSet::from([chosen(source)])))
        .collect()
}

fn select(rows: Vec<Value>, calls: BTreeMap<Uuid, Vec<(Key, i64)>>) -> Result<Selection, ApiError> {
    let mut known = Versions::new();
    let mut refs = BTreeMap::<Key, Source>::new();
    let mut stored = Vec::<(Key, Value)>::new();
    let mut ids = BTreeSet::new();
    let mut start = 0;
    for (index, row) in rows.iter().enumerate() {
        let origin = uuid(&row["id"])?;
        let sources: Vec<Source> =
            serde_json::from_value(row["attachments"].clone()).map_err(|_| invalid())?;
        let raw = row["attachments"].as_array().ok_or_else(invalid)?;
        for (mut source, raw) in sources.into_iter().zip(raw) {
            if source.mode == "copy"
                && !matches!(source.kind.as_str(), "note" | "conversation" | "file")
            {
                // An app's own snapshot (the opened Inbox view) carries its text; there is no
                // source behind it to select again.
                source.revision =
                    serde_json::json!(crate::project_collections::revision(&source.revision)?);
            } else {
                source.normalize()?;
            }
            let key = (source.kind.clone(), source.id);
            match stored.iter_mut().find(|(known, _)| *known == key) {
                Some(entry) => entry.1 = raw.clone(),
                None => stored.push((key.clone(), raw.clone())),
            }
            let version = chosen(&source);
            let changed = refs.get(&key).is_some_and(|old| chosen(old) != version)
                || known
                    .get(&key)
                    .is_some_and(|values| values.iter().any(|old| old != &version));
            refs.insert(key.clone(), source);
            if changed {
                start = index;
                known = reset(&refs);
            }
            known.entry(key).or_default().insert(version);
        }
        let recorded = row["context_sources"]
            .as_array()
            .ok_or_else(invalid)?
            .iter()
            .map(|r| uuid(&r["id"]))
            .collect::<Result<Vec<_>, _>>()?;
        for value in row["context_ids"].as_array().ok_or_else(invalid)? {
            let id = uuid(value)?;
            let key = ("note".to_owned(), id);
            let reselected = known
                .get(&key)
                .is_some_and(|values| values.iter().any(|old| *old != named()));
            refs.remove(&key);
            stored.retain(|(known, _)| *known != key);
            if reselected {
                start = index;
                known = reset(&refs);
            }
            known.entry(key).or_default().insert(named());
            ids.insert(id);
        }
        for id in recorded {
            known
                .entry(("note".into(), id))
                .or_default()
                .insert(named());
        }
        for (key, revision) in calls.get(&origin).into_iter().flatten() {
            known
                .entry(key.clone())
                .or_default()
                .insert(((key.0 != "note").then_some(*revision), "reference".into()));
        }
    }
    Ok(Selection {
        boundary: if start > 0 {
            Some(uuid(&rows[start]["id"])?)
        } else {
            None
        },
        rows: rows.into_iter().skip(start).collect(),
        refs: refs.into_values().collect(),
        attachments: stored.into_iter().map(|(_, value)| value).collect(),
        ids: ids.into_iter().collect(),
    })
}

pub(crate) async fn load(tx: &mut RequestTransaction, task: &Value) -> Result<Selection, ApiError> {
    // A start of the clock that takes over what a failed one left (`routine_jobs`) goes on with what arrived, not with
    // its conversation: the routine as it is now says what the run may read.
    let rows:Vec<Json<Value>>=sqlx::query_scalar("WITH RECURSIVE chain AS (SELECT id,parent_id,CASE WHEN manual_run OR NOT coalesce(jsonb_exists(engine_trace,'arrived'),false) THEN rerun_of END AS rerun_of FROM tasks WHERE id=$1 AND conversation_id=$2 AND data_owner=$3::text::lumen_data_owner UNION SELECT t.id,t.parent_id,CASE WHEN t.manual_run OR NOT coalesce(jsonb_exists(t.engine_trace,'arrived'),false) THEN t.rerun_of END FROM chain c CROSS JOIN LATERAL (VALUES(c.parent_id),(c.rerun_of)) edge(id) JOIN tasks t ON t.id=edge.id WHERE t.data_owner=$3::text::lumen_data_owner) SELECT jsonb_build_object('id',t.id,'parent_id',t.parent_id,'conversation_id',t.conversation_id,'kind',t.kind,'created',t.created,'attachments',t.attachments,'context_ids',t.context_ids,'context_sources',t.context_sources) FROM tasks t JOIN chain c ON c.id=t.id ORDER BY t.created,t.id LIMIT 1001").bind(uuid(&task["id"])?).bind(uuid(&task["conversation_id"])?).bind(crate::photo_publish::owner(task)?.sql()).fetch_all(tx.connection()).await?;
    if rows.len() > 1000 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Der Gesprächskontext ist zu groß. Bitte ein neues Gespräch beginnen.",
        ));
    }
    let mut rows = rows.into_iter().map(|v| v.0).collect::<Vec<_>>();
    // What the conversation put away itself is handed to no turn any more (`proposal_sources::still_there`).
    let mut attached: Vec<Value> = rows
        .iter()
        .flat_map(|row| row["attachments"].as_array().into_iter().flatten().cloned())
        .collect();
    let mut handed: Vec<Value> = rows
        .iter()
        .flat_map(|row| row["context_ids"].as_array().into_iter().flatten().cloned())
        .collect();
    crate::proposal_sources::still_there(tx, uuid(&task["id"])?, &mut attached, &mut handed)
        .await?;
    for row in &mut rows {
        if let Some(refs) = row["attachments"].as_array_mut() {
            refs.retain(|reference| attached.contains(reference));
        }
        if let Some(ids) = row["context_ids"].as_array_mut() {
            ids.retain(|id| handed.contains(id));
        }
    }
    let mut keys = BTreeSet::new();
    let mut files = BTreeSet::new();
    let mut tasks = Vec::new();
    for row in &rows {
        tasks.push(uuid(&row["id"])?);
        for id in row["context_ids"].as_array().ok_or_else(invalid)? {
            keys.insert(uuid(id)?.to_string());
        }
        for source in row["attachments"].as_array().ok_or_else(invalid)? {
            let id = uuid(&source["id"])?;
            let kind = source["kind"].as_str().ok_or_else(invalid)?;
            keys.insert(format!("project-source:{kind}:{id}"));
            if kind == "note" {
                keys.insert(id.to_string());
            }
            if kind == "file" {
                files.insert(id.to_string());
            }
        }
    }
    let mut calls = BTreeMap::<Uuid, Vec<(Key, i64)>>::new();
    // With nothing given or attached there is no id to look for, and the question would still walk every receipt.
    let stored: Vec<(Uuid, String, Json<Value>)> = if keys.is_empty() {
        Vec::new()
    } else {
        sqlx::query_as("SELECT DISTINCT ON(c.task_id,r.key) c.task_id,r.key,r.value FROM assistant_tool_calls c CROSS JOIN LATERAL jsonb_each(c.source_revisions) r WHERE c.task_id=ANY($1) AND r.key=ANY($2) AND jsonb_typeof(r.value)='number' ORDER BY c.task_id,r.key,c.created DESC,c.id DESC").bind(&tasks).bind(keys.into_iter().collect::<Vec<_>>()).fetch_all(tx.connection()).await?
    };
    for (task, key, Json(revision)) in stored {
        let (kind, id) = if let Some(rest) = key.strip_prefix("project-source:") {
            rest.split_once(':').ok_or_else(invalid)?
        } else {
            ("note", key.as_str())
        };
        calls.entry(task).or_default().push((
            (kind.into(), id.parse().map_err(|_| invalid())?),
            revision.as_i64().ok_or_else(invalid)?,
        ));
    }
    // Only reads that named a revision pin one; a read without it used the attachment's own revision.
    let stored:Vec<(Uuid,String,Json<Value>)>=sqlx::query_as("SELECT DISTINCT ON(task_id,arguments->>'id') task_id,arguments->>'id',arguments->'revision' FROM assistant_tool_calls WHERE task_id=ANY($1) AND name='lumen_files_read' AND arguments->>'id'=ANY($2) AND jsonb_typeof(arguments->'revision')='number' ORDER BY task_id,arguments->>'id',created DESC,id DESC").bind(&tasks).bind(files.into_iter().collect::<Vec<_>>()).fetch_all(tx.connection()).await?;
    for (task, id, Json(revision)) in stored {
        calls.entry(task).or_default().push((
            ("file".into(), id.parse().map_err(|_| invalid())?),
            revision.as_i64().ok_or_else(invalid)?,
        ));
    }
    select(rows, calls)
}

/// What a turn takes along of its conversation, the copies and the notes, goes into its request: within what
/// that takes. Asked when the turn is sent, so that one that cannot run is not taken up.
pub(crate) async fn weigh(tx: &mut RequestTransaction, task: Uuid) -> Result<(), ApiError> {
    let row: Json<Value> = sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1")
        .bind(task)
        .fetch_one(tx.connection())
        .await?;
    let carried = load(tx, &row.0).await?;
    let copies: usize = carried
        .attachments
        .iter()
        .filter_map(|reference| reference["text"].as_str())
        .map(str::len)
        .sum();
    let notes: i64 = sqlx::query_scalar("SELECT coalesce(sum(octet_length(body)),0)::bigint FROM documents WHERE id=ANY($1) AND NOT deleted")
        .bind(&carried.ids)
        .fetch_one(tx.connection())
        .await?;
    crate::task_sources::weigh(copies + notes as usize)
        .map_err(|_| crate::task_sources::CARRIED_TOO_HEAVY)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn another_version_starts_anew_except_of_a_named_note() {
        let (first, second) = (Uuid::new_v4(), Uuid::new_v4());
        let (note, file) = (Uuid::new_v4(), Uuid::new_v4());
        let row = |id, mode, written, version| json!({"id":id,"context_ids":[],"context_sources":[],"attachments":[{"id":note,"kind":"note","mode":mode,"revision":written},{"id":file,"kind":"file","mode":"reference","revision":version}]});
        let kept = |rows| {
            let read = BTreeMap::from([(first, vec![(("note".to_owned(), note), 1)])]);
            let value = select(rows, read).unwrap_or_else(|e| panic!("{}", e.1));
            assert_eq!(value.refs.len(), 2);
            value.rows
        };
        // The note given again in another version, read or not: the conversation stays as it is.
        let rows = vec![
            row(first, "reference", 1, 1),
            row(second, "reference", 2, 1),
        ];
        assert_eq!(kept(rows).len(), 2);
        // Another version of the file, or a text confirmed as a copy: what was said before is no evidence for it.
        for (mode, version) in [("reference", 2), ("copy", 1)] {
            let rows = vec![row(first, "reference", 1, 1), row(second, mode, 1, version)];
            let rows = kept(rows);
            assert_eq!(rows.len(), 1);
            assert_eq!(rows[0]["id"], json!(second));
        }
        let given = |id| json!({"id":id,"context_ids":[note],"context_sources":[{"id":note,"revision":1}],"attachments":[]});
        let value = select(vec![given(first), given(second)], BTreeMap::new())
            .unwrap_or_else(|e| panic!("{}", e.1));
        assert_eq!(value.rows.len(), 2);
        assert_eq!(value.ids, vec![note]);
    }
}
