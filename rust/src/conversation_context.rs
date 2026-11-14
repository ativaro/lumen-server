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
    pub refs: Vec<(Source, Uuid)>,
    /// The selected sources exactly as their turns stored them (a confirmed copy keeps its
    /// text), in the order they were first selected.
    pub attachments: Vec<Value>,
    pub ids: Vec<Uuid>,
}
type Key = (String, Uuid);
type Versions = BTreeMap<Key, BTreeSet<(Option<i64>, String)>>;
fn uuid(value: &Value) -> Result<Uuid, ApiError> {
    value
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(invalid)
}
fn reset(refs: &BTreeMap<Key, (Source, Uuid)>) -> Versions {
    refs.iter()
        .map(|(key, (source, _))| {
            (
                key.clone(),
                BTreeSet::from([(source.revision.as_i64(), source.mode.clone())]),
            )
        })
        .collect()
}

fn select(rows: Vec<Value>, calls: BTreeMap<Uuid, Vec<(Key, i64)>>) -> Result<Selection, ApiError> {
    let mut known = Versions::new();
    let mut refs = BTreeMap::<Key, (Source, Uuid)>::new();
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
            let version = (source.revision.as_i64(), source.mode.clone());
            let changed = refs
                .get(&key)
                .is_some_and(|(old, _)| (old.revision.as_i64(), old.mode.clone()) != version)
                || known
                    .get(&key)
                    .is_some_and(|values| values.iter().any(|old| old != &version));
            refs.insert(key.clone(), (source, origin));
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
            .map(|r| Ok((uuid(&r["id"])?, r["revision"].as_i64().ok_or_else(invalid)?)))
            .collect::<Result<BTreeMap<_, _>, ApiError>>()?;
        for value in row["context_ids"].as_array().ok_or_else(invalid)? {
            let id = uuid(value)?;
            let key = ("note".to_owned(), id);
            let reselected = known.contains_key(&key);
            refs.remove(&key);
            stored.retain(|(known, _)| *known != key);
            if reselected {
                start = index;
                known = reset(&refs);
            }
            known
                .entry(key)
                .or_default()
                .insert((recorded.get(&id).copied(), "reference".into()));
            ids.insert(id);
        }
        for (id, revision) in recorded {
            known
                .entry(("note".into(), id))
                .or_default()
                .insert((Some(revision), "reference".into()));
        }
        for (key, revision) in calls.get(&origin).into_iter().flatten() {
            known
                .entry(key.clone())
                .or_default()
                .insert((Some(*revision), "reference".into()));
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
    let rows:Vec<Json<Value>>=sqlx::query_scalar("WITH RECURSIVE chain AS (SELECT id,parent_id,rerun_of FROM tasks WHERE id=$1 AND conversation_id=$2 AND data_owner=$3::text::lumen_data_owner UNION SELECT t.id,t.parent_id,t.rerun_of FROM chain c CROSS JOIN LATERAL (VALUES(c.parent_id),(c.rerun_of)) edge(id) JOIN tasks t ON t.id=edge.id WHERE t.data_owner=$3::text::lumen_data_owner) SELECT jsonb_build_object('id',t.id,'parent_id',t.parent_id,'conversation_id',t.conversation_id,'kind',t.kind,'created',t.created,'attachments',t.attachments,'context_ids',t.context_ids,'context_sources',t.context_sources) FROM tasks t JOIN chain c ON c.id=t.id ORDER BY t.created,t.id LIMIT 1001").bind(uuid(&task["id"])?).bind(uuid(&task["conversation_id"])?).bind(crate::photo_publish::owner(task)?.sql()).fetch_all(tx.connection()).await?;
    if rows.len() > 1000 {
        return Err(ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Der Gesprächskontext ist zu groß. Bitte ein neues Gespräch beginnen.",
        ));
    }
    let rows = rows.into_iter().map(|v| v.0).collect::<Vec<_>>();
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
    let stored:Vec<(Uuid,String,Json<Value>)>=sqlx::query_as("SELECT DISTINCT ON(c.task_id,r.key) c.task_id,r.key,r.value FROM assistant_tool_calls c CROSS JOIN LATERAL jsonb_each(c.source_revisions) r WHERE c.task_id=ANY($1) AND r.key=ANY($2) AND jsonb_typeof(r.value)='number' ORDER BY c.task_id,r.key,c.created DESC,c.id DESC").bind(&tasks).bind(keys.into_iter().collect::<Vec<_>>()).fetch_all(tx.connection()).await?;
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

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    #[test]
    fn reselection_drops_old_receipts_but_keeps_unrelated_explicit_sources() {
        let first = Uuid::new_v4();
        let second = Uuid::new_v4();
        let note = Uuid::new_v4();
        let file = Uuid::new_v4();
        let row = |id, revision| json!({"id":id,"context_ids":[],"context_sources":[],"attachments":[{"id":note,"kind":"note","mode":"reference","revision":revision},{"id":file,"kind":"file","mode":"reference","revision":1}]});
        let value = select(vec![row(first, 1), row(second, 2)], BTreeMap::new())
            .unwrap_or_else(|e| panic!("{}", e.1));
        assert_eq!(value.rows.len(), 1);
        assert_eq!(value.rows[0]["id"], json!(second));
        assert_eq!(value.refs.len(), 2);
        let mut old = row(first, 1);
        old["attachments"] = json!([]);
        old["context_ids"] = json!([note]);
        let mut new = row(second, 1);
        new["attachments"] = json!([]);
        new["context_ids"] = json!([note]);
        let value = select(vec![old, new], BTreeMap::new()).unwrap_or_else(|e| panic!("{}", e.1));
        assert_eq!(value.rows.len(), 1);
        assert_eq!(value.ids, vec![note]);
    }
}
