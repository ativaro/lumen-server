//! Safe tool execution evidence of one readable task; never arguments or result bodies.
use crate::{
    access::Database,
    api::{ApiError, invalid},
    task_read::Columns,
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Uri},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

/// `step` says what became of the change a call held for her yes: of a held change (`acts`) its state, of a plan that
/// asked (`assistant_tool_calls.decision_state`, a message, a mark or an invitation in a chat) the same words. Her yes
/// (`queued`) to a call that carries itself out on it and a call that asked for nothing say none: those the page counts as
/// executed. `allowed`: the call only asked and she said yes; what she allowed is done by the call made once more, on a
/// receipt of its own. `expired`: nobody answered
/// in time, nothing was done, and `state` says so too: an app that knows no such step must not show it as completed.
/// `partly`: a done change that went through only in part (`acts::settle`). `withdrawn`: Lumen
/// took its proposal back before she answered (`acts::WITHDRAWN`). A call that asked her ends refused on its receipt,
/// so that the run makes it again (`tool_approval`): that is no failure, and its refusal is said to the model, not to her.
const RECEIPTS: &str = "SELECT jsonb_build_object('id',id,'name',name,'state',CASE WHEN s.step='expired' THEN 'expired' WHEN state='failed' AND decision_state IN ('pending','queued','declined','expired') THEN 'completed' ELSE state END,'created',created,'finished',finished,'error',CASE WHEN decision_state IN ('pending','queued','declined','expired') THEN NULL ELSE error END,'uncertain',CASE WHEN result->>'settled' IN ('cut','stopping') THEN 'true'::jsonb ELSE result->'uncertain' END,'step',s.step,'remote',CASE WHEN jsonb_typeof(source_revisions)='object' AND source_revisions ? '_remote_mcp' THEN coalesce(source_revisions->'_remote_mcp','{}'::jsonb) END) FROM assistant_tool_calls CROSS JOIN LATERAL (SELECT coalesce((SELECT CASE WHEN a.state='proposed' AND a.expires<=now() THEN 'expired' WHEN a.state='done' AND a.error<>'' THEN 'partly' WHEN a.state='declined' AND a.error=$2 THEN 'withdrawn' ELSE a.state END FROM acts a WHERE a.id=assistant_tool_calls.id),CASE decision_state WHEN 'pending' THEN CASE WHEN decision_expires<=now() THEN 'expired' ELSE 'proposed' END WHEN 'queued' THEN CASE WHEN state='failed' THEN 'allowed' END WHEN 'declined' THEN 'declined' WHEN 'expired' THEN 'expired' WHEN 'changed' THEN 'failed' WHEN 'unreachable' THEN 'failed' END) AS step) s WHERE task_id=$1 ORDER BY created,id";

pub async fn tools(
    State(db): State<Database>,
    Path(id): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = crate::task_api::begin(&db, &headers, &uri).await?;
    let id: Uuid = id.parse().map_err(|_| invalid())?;
    let evidence = steps(&mut tx, id, db.origin()).await?;
    tx.commit().await?;
    Ok(Json(evidence))
}

/// The tool steps of a task the transaction may read, in the order they ran.
pub(crate) async fn steps(
    tx: &mut crate::access::RequestTransaction,
    id: Uuid,
    origin: &str,
) -> Result<Value, ApiError> {
    crate::task_api::result(tx, id, origin, Columns::Full).await?;
    let evidence = steps_of(tx, id).await?;
    crate::task_api::result(tx, id, origin, Columns::Full).await?;
    Ok(evidence)
}

/// The tool steps of a task whose reading the caller checked otherwise (a run of the
/// Infrastruktur app in a Bestand shared with the person).
pub(crate) async fn steps_of(
    tx: &mut crate::access::RequestTransaction,
    id: Uuid,
) -> Result<Value, ApiError> {
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(RECEIPTS)
        .bind(id)
        .bind(crate::acts::WITHDRAWN)
        .fetch_all(tx.connection())
        .await?;
    let trace: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT engine_trace->'activity' FROM tasks WHERE id=$1")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?
            .flatten();
    let mut evidence = rows
        .into_iter()
        .map(|row| receipt(row.0))
        .collect::<Vec<_>>();
    // SDK and MCP request IDs are different; a shared tool name is not call identity.
    evidence.extend(engine_rows(trace.map(|t| t.0)));
    Ok(json!(evidence))
}

fn truthy(value: &Value) -> bool {
    match value {
        Value::Null => false,
        Value::Bool(b) => *b,
        Value::Number(n) => n.as_f64() != Some(0.0),
        Value::String(s) => !s.is_empty(),
        Value::Array(a) => !a.is_empty(),
        Value::Object(o) => !o.is_empty(),
    }
}

fn word(value: &str, max: usize) -> bool {
    (1..=max).contains(&value.len())
        && value
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'.' | b'-'))
}

fn lower_hex(value: &str, len: usize) -> bool {
    value.len() == len
        && value
            .bytes()
            .all(|b| matches!(b, b'0'..=b'9' | b'a'..=b'f'))
}

fn receipt(row: Value) -> Value {
    let uncertain = truthy(&row["uncertain"]);
    let Some(meta) = row.get("remote").filter(|m| !m.is_null()) else {
        let label = crate::tool_contract::label(row["name"].as_str().unwrap_or_default());
        return json!({"id":row["id"],"name":row["name"],"label":label,"state":row["state"],"created":row["created"],
            "finished":row["finished"],"error":row["error"],"source":"receipt","uncertain":uncertain,"step":row["step"]});
    };
    let tool = meta["tool"]
        .as_str()
        .filter(|t| word(t, 128))
        .unwrap_or("tool");
    let alias = meta["id"]
        .as_str()
        .and_then(|id| Uuid::parse_str(id).ok())
        .map(|id| format!("m_{}", &id.simple().to_string()[..12]))
        .unwrap_or_else(|| "remote_mcp".into());
    let name = format!("{alias}_{tool}");
    json!({"id":row["id"],"state":row["state"],"created":row["created"],"finished":row["finished"],
    "label":crate::tool_contract::label(&name),"name":name,"source":"receipt","uncertain":uncertain,"step":row["step"],
    "error":match row["error"].as_str() {
        Some(crate::mcp_receipts::REFUSED) => Some(crate::mcp_receipts::REFUSED),
        _ => truthy(&row["error"]).then_some("MCP-Ausführung fehlgeschlagen oder Ausgang unklar."),
    }})
}

/// Public lifecycle metadata only; never project tool input, output or model text.
fn engine_rows(value: Option<Value>) -> Vec<Value> {
    let Some(Value::Array(rows)) = value else {
        return vec![];
    };
    let name = |n: &str| n == "skill" || crate::tool_contract::remote(n).is_some();
    rows[rows.len().saturating_sub(128)..]
        .iter()
        .filter(|row| {
            row["name"].as_str().is_some_and(name)
                && matches!(
                    row["state"].as_str(),
                    Some("queued" | "started" | "completed" | "failed")
                )
                && row["id"]
                    .as_str()
                    .and_then(|id| id.strip_prefix("engine:"))
                    .is_some_and(|h| lower_hex(h, 24))
        })
        .map(|row| {
            let label = crate::tool_contract::label(row["name"].as_str().unwrap_or_default());
            json!({"id":row["id"],"name":row["name"],"label":label,"state":row["state"],"error":null,
                "source":"engine","created":null,"finished":null})
        })
        .collect()
}

#[cfg(test)]
mod tests {
    use serde_json::json;

    #[test]
    fn engine_rows_keep_only_public_lifecycle_metadata() {
        let id = "engine:".to_owned() + &"a".repeat(24);
        let good =
            json!({"id":id,"name":"m_0123456789ab_search.v2","state":"completed","input":"secret"});
        let rows = super::engine_rows(Some(json!([
            good,
            {"id":id,"name":"skill","state":"queued"},
            {"id":id,"name":"m_0123456789AB_x","state":"completed"},
            {"id":id,"name":"m_0123456789ab_","state":"completed"},
            {"id":id,"name":"lumen_notes_read","state":"completed"},
            {"id":"engine:short","name":"skill","state":"completed"},
            {"id":id,"name":"skill","state":"running"},
            "text"
        ])));
        assert_eq!(rows.len(), 2);
        assert_eq!(
            rows[0],
            json!({"id":id,"name":"m_0123456789ab_search.v2","label":"Dienstwerkzeug: search.v2","state":"completed","error":null,"source":"engine","created":null,"finished":null})
        );
        // The engine's own `skill` is called what the person reads.
        assert_eq!(rows[1]["label"], "Anleitung verwenden");
        assert!(super::engine_rows(Some(json!({"activity":[]}))).is_empty());
        let many = (0..130)
            .map(|_| json!({"id":id,"name":"skill","state":"started"}))
            .collect::<Vec<_>>();
        assert_eq!(super::engine_rows(Some(json!(many))).len(), 128);
    }

    #[test]
    fn remote_receipts_use_a_stable_alias_and_generic_error() {
        let row = super::receipt(
            json!({"id":"r","name":"x","state":"failed","created":"c","finished":null,
            "error":"upstream said secret","uncertain":"yes",
            "remote":{"id":"12345678-9ABC-4def-8123-456789abcdef","tool":"get_issue"}}),
        );
        assert_eq!(row["name"], "m_123456789abc_get_issue");
        assert_eq!(
            row["error"],
            "MCP-Ausführung fehlgeschlagen oder Ausgang unklar."
        );
        assert_eq!(row["uncertain"], true);
        let row = super::receipt(
            json!({"id":"r","name":"x","state":"completed","error":null,"uncertain":null,"remote":{"id":7,"tool":"a b"}}),
        );
        assert_eq!(row["name"], "remote_mcp_tool");
        assert_eq!(row["error"], serde_json::Value::Null);
        assert_eq!(row["label"], "Serverwerkzeug");
        let local = super::receipt(
            json!({"id":"r","name":"lumen_wait","state":"completed","error":null,"uncertain":false,"remote":null}),
        );
        assert_eq!(local["source"], "receipt");
        assert_eq!(local["uncertain"], false);
        // A step says what the person calls the tool, never its name: also one the program no longer has.
        assert_eq!(local["label"], "Wartezeit ausführen");
        let gone = super::receipt(
            json!({"id":"r","name":"lumen_gone_since","state":"completed","error":null,"uncertain":false,"remote":null}),
        );
        assert_eq!(gone["label"], "Serverwerkzeug");
    }
}
