//! Read original conversation turns and receipts under their current source grants.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json;
use std::collections::BTreeSet;
use uuid::Uuid;

#[derive(Deserialize, Default, PartialEq)]
#[serde(rename_all = "lowercase")]
enum View {
    #[default]
    Turns,
    Turn,
    Calls,
    Call,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Arguments {
    #[serde(default)]
    view: View,
    id: Option<Uuid>,
    before: Option<Uuid>,
    #[serde(default)]
    offset: usize,
}
fn missing() -> ApiError {
    ApiError(
        StatusCode::NOT_FOUND,
        "Dieser Beitrag gehört nicht zum aktuellen Gespräch.",
    )
}
fn uuid(value: &Value) -> Result<Uuid, ApiError> {
    value
        .as_str()
        .and_then(|s| s.parse().ok())
        .ok_or_else(invalid)
}
pub(crate) fn excerpt(value: &Value, limit: usize) -> String {
    let text = value.as_str().unwrap_or_default();
    if text.chars().count() <= limit {
        return text.to_owned();
    }
    format!(
        "{}\n[... omitted; read the original turn ...]\n{}",
        text.chars().take(limit / 2).collect::<String>(),
        text.chars()
            .rev()
            .take(limit / 2)
            .collect::<Vec<_>>()
            .into_iter()
            .rev()
            .collect::<String>()
    )
}
fn uncertain(row: &Value) -> bool {
    row["state"] == "started" || row["result"]["uncertain"] == true
}

fn query(
    calls: bool,
    conversation: Uuid,
    destination: &str,
    created: &str,
    task: Uuid,
) -> sqlx::QueryBuilder<sqlx::Postgres> {
    let mut query = sqlx::QueryBuilder::new(if calls {
        "SELECT to_jsonb(c) FROM assistant_tool_calls c JOIN tasks t ON t.id=c.task_id"
    } else {
        "SELECT to_jsonb(t) FROM tasks t"
    });
    query.push(" WHERE t.conversation_id=").push_bind(conversation)
        .push(" AND t.data_owner=").push_bind(destination).push("::text::lumen_data_owner AND NOT t.dismissed AND t.kind='assistant' AND (t.created,t.id)<=(")
        .push_bind(created).push("::text::timestamptz,").push_bind(task).push(")");
    query
}

pub(crate) async fn execute(
    db: &Database,
    tx: &mut RequestTransaction,
    current: &Value,
    arguments: Value,
) -> Result<Value, ApiError> {
    let args: Arguments = serde_json::from_value(arguments).map_err(|_| invalid())?;
    let detail = matches!(args.view, View::Turn | View::Call);
    let calls = matches!(args.view, View::Calls | View::Call);
    if detail != args.id.is_some()
        || detail && args.before.is_some()
        || !detail && args.offset != 0
        || args.offset > 4 * 1024 * 1024
    {
        return Err(invalid());
    }
    if current["kind"] != "assistant" {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Auftrag ist kein Gespräch.",
        ));
    }
    let alias = if calls { "c" } else { "t" };
    let conversation = uuid(&current["conversation_id"])?;
    let destination = crate::photo_publish::owner(current)?.sql();
    let created = current["created"].as_str().ok_or_else(invalid)?;
    let task = uuid(&current["id"])?;
    let cursor = if let Some(before) = args.before {
        let mut query = query(calls, conversation, &destination, created, task);
        query
            .push(" AND ")
            .push(alias)
            .push(".id=")
            .push_bind(before)
            .push(if calls {
                " FOR SHARE OF c,t"
            } else {
                " FOR SHARE OF t"
            });
        let row: Json<Value> = query
            .build_query_scalar()
            .fetch_optional(tx.connection())
            .await?
            .ok_or_else(missing)?;
        Some(row.0)
    } else {
        None
    };
    let limit: i64 = if calls { 20 } else { 10 };
    let mut query = query(calls, conversation, &destination, created, task);
    if let Some(id) = args.id {
        query.push(" AND ").push(alias).push(".id=").push_bind(id);
    }
    if let Some(cursor) = cursor.as_ref() {
        query
            .push(" AND (")
            .push(alias)
            .push(".created,")
            .push(alias)
            .push(".id)<(")
            .push_bind(cursor["created"].as_str().ok_or_else(invalid)?)
            .push("::text::timestamptz,")
            .push_bind(args.before)
            .push(")");
    }
    query
        .push(" ORDER BY ")
        .push(alias)
        .push(".created DESC,")
        .push(alias)
        .push(".id DESC LIMIT ")
        .push_bind(if detail { 1 } else { limit + 1 });
    query.push(if calls {
        " FOR SHARE OF c,t"
    } else {
        " FOR SHARE OF t"
    });
    let mut rows: Vec<Json<Value>> = query
        .build_query_scalar()
        .fetch_all(tx.connection())
        .await?;
    if detail && rows.is_empty() {
        return Err(missing());
    }
    let more = rows.len() > limit as usize;
    rows.truncate(limit as usize);
    let identities = rows
        .iter()
        .map(|r| uuid(&r.0[if calls { "task_id" } else { "id" }]))
        .collect::<Result<Vec<_>, _>>()?;
    let turns: Vec<Json<Value>> = if calls {
        sqlx::query_scalar(
            "SELECT to_jsonb(t) FROM tasks t WHERE id=ANY($1) ORDER BY created,id FOR SHARE",
        )
        .bind(&identities)
        .fetch_all(tx.connection())
        .await?
    } else {
        rows.clone()
    };
    let selection = crate::conversation_context::load(tx, current).await?;
    let selected = selection
        .rows
        .iter()
        .map(|r| uuid(&r["id"]))
        .collect::<Result<BTreeSet<_>, _>>()?;
    let mut readable = BTreeSet::new();
    let mut other = Vec::new();
    let mut evidence = Vec::new();
    for Json(turn) in &turns {
        let id = uuid(&turn["id"])?;
        crate::task_control::original(db, tx, id, turn, db.origin(), false).await?;
        if detail || selection.boundary.is_none() || selected.contains(&id) {
            readable.insert(id);
            evidence.push(json!({"id":id,"revision":turn["context_revision"],"generation":turn["generation"]}));
            if !selected.contains(&id) {
                other.push(turn.clone());
            }
        }
    }
    if !readable.is_empty() {
        crate::proposal_sources::conversation(db, tx, current, &other).await?;
    }
    if !detail {
        let mut items = Vec::with_capacity(rows.len());
        for Json(row) in &rows {
            if calls {
                if row["source_revisions"].get("_remote_mcp").is_some() {
                    crate::mcp_tasks::receipt(db, tx, current, row).await?;
                }
                items.push(json!({"id":row["id"],"task_id":row["task_id"],"name":row["name"],"state":row["state"],"created":row["created"],"finished":row["finished"],"uncertain":uncertain(row)}));
            } else if readable.contains(&uuid(&row["id"])?) {
                items.push(json!({"id":row["id"],"parent_id":row["parent_id"],"state":row["state"],"prompt":excerpt(&row["prompt"],400),"result":excerpt(&row["result"],600)}));
            } else {
                items.push(json!({"id":row["id"],"parent_id":row["parent_id"],"state":row["state"],"content_available":false,"reason":"Earlier source context was replaced."}));
            }
        }
        return Ok(
            json!({"items":items,"next":if more {rows.last().map(|r|r.0["id"].clone())} else {None},"evidence":{"turns":evidence},"source_boundary":selection.boundary}),
        );
    }
    let row = &rows[0].0;
    let text = if calls {
        let mut result = row["result"].clone();
        if row["source_revisions"].get("_remote_mcp").is_some() {
            crate::mcp_tasks::receipt(db, tx, current, row).await?;
            let mut public = serde_json::Map::new();
            for key in [
                "status",
                "uncertain",
                "truncated",
                "content_bytes",
                "omitted",
            ] {
                if let Some(v) = result.get(key) {
                    public.insert(key.into(), v.clone());
                }
            }
            if let Some(cipher) = result["content_cipher"].as_str() {
                let content = crate::file_storage::config(Some(cipher))?;
                if serde_json::to_vec(&content).map_err(|_| invalid())?.len() > 65536 {
                    return Err(invalid());
                }
                public.insert("content".into(), content);
                public.insert("untrusted_source".into(), json!(true));
            }
            result = Value::Object(public);
        } else if row["name"] == "lumen_conversation_read"
            && let Some(cipher) = result["_conversation_cipher"].as_str()
        {
            result = crate::file_storage::config(Some(cipher))?;
        }
        serde_json::to_string(&json!({"arguments":row["arguments"],"result":result}))
            .map_err(|_| invalid())?
    } else {
        format!(
            "User:\n{}\n\nEarlier assistant answer (not execution proof):\n{}",
            row["prompt"].as_str().unwrap_or_default(),
            row["result"].as_str().unwrap_or_default()
        )
    };
    let length = text.chars().count();
    Ok(
        json!({"id":row["id"],"state":row["state"],"uncertain":calls && uncertain(row),"text":text.chars().skip(args.offset).take(12000).collect::<String>(),"next_offset":if length>args.offset+12000 {Some(args.offset+12000)} else {None},"evidence":{"turns":evidence}}),
    )
}
