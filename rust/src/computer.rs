//! Watched runs ask their own computer over the existing outbound desktop action queue.
use crate::{
    access::{Database, ToolCall},
    api::{ApiError, invalid},
    device_actions,
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::{PgConnection, types::Json};
use uuid::Uuid;

const REFUSED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Diese Ordnerfreigabe ist für diesen Auftrag nicht verfügbar.",
);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct List {
    id: Uuid,
    grant: Option<String>,
    #[serde(default)]
    relative: String,
}

fn relative(path: &str) -> bool {
    !path.starts_with('/') && !path.contains('\0') && !path.split('/').any(|s| s == "..")
}
pub(crate) fn grant_id(id: &str) -> bool {
    id.len() == 32
        && id
            .bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
}

/// The row belongs to a single invocation. Dropping a timed-out wait also retires it.
struct Attempt<'a> {
    db: &'a Database,
    id: Option<Uuid>,
}
impl Drop for Attempt<'_> {
    fn drop(&mut self) {
        let Some(id) = self.id else { return };
        let db = self.db.clone();
        tokio::spawn(async move {
            if let Ok(mut tx) = db.registry_transaction().await {
                let _ = sqlx::query("DELETE FROM desktop_actions WHERE id=$1 AND app='computer'")
                    .bind(id)
                    .execute(&mut *tx)
                    .await;
                let _ = tx.commit().await;
            }
        });
    }
}

pub(crate) async fn request(
    db: &Database,
    call: ToolCall,
    receipt: Uuid,
    proof: &[u8],
) -> Result<Value, ApiError> {
    let args: List = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    if !relative(&args.relative)
        || args.grant.as_ref().is_some_and(|id| !grant_id(id))
        || (args.grant.is_none() && !args.relative.is_empty())
    {
        return Err(invalid());
    }
    let plan = json!({"operation":"list","grant":args.grant,"relative":args.relative,"limit":crate::tool_dispatch::RESULT_LIMIT});
    let (call, answer) = exchange(db, call, receipt, proof, args.id, plan).await?;
    call.finish().await?;
    Ok(answer)
}

/// One bound round trip to the watching person's desktop, including reauthorization after the wait.
pub(crate) async fn exchange(
    db: &Database,
    mut call: ToolCall,
    receipt: Uuid,
    proof: &[u8],
    device: Uuid,
    plan: Value,
) -> Result<(ToolCall, Value), ApiError> {
    let (task, generation) = call.run().filter(|_| call.watched()).ok_or(REFUSED)?;
    crate::ops_tools::target(&call, device)?;
    let user = call.request.session.id;
    let conn = call.request.registry().await?;
    let (folders,effects,online):(bool,bool,bool)=sqlx::query_as("SELECT coalesce(inventory->'folder_listing'='true'::jsonb,false),coalesce(inventory->'computer_effects'='true'::jsonb,false),coalesce(last_seen>now()-interval '90 seconds',false) FROM devices WHERE user_id=$1 AND id=$2 AND NOT revoked AND 'desktop'=ANY(capabilities) FOR UPDATE")
        .bind(user).bind(device).fetch_optional(&mut *conn).await?.ok_or(REFUSED)?;
    if !online || !folders || (plan["operation"] == "preview" && !effects) {
        let answer = if !online {
            json!({"state":"unreachable"})
        } else if plan["operation"] == "preview" {
            json!({"state":"unsupported","message":"Für Handlungen braucht dieser Rechner eine neuere Lumen-Version."})
        } else {
            json!({"state":"unsupported","message":"Für Ordnerlisten braucht dieser Rechner eine neuere Lumen-Version."})
        };
        return Ok((call, answer));
    }
    device_actions::queue_room(conn, device).await?;
    let id = Uuid::new_v4();
    // An idle pooled backend identifies this worker process without checking out a connection while waiting.
    // If it goes away early, the read fails closed.
    sqlx::query("INSERT INTO desktop_actions(id,user_id,device_id,app,run_call,run_generation,run_request,run_backend,run_backend_start) SELECT $1,$2,$3,'computer',$4,$5,$6,pid,backend_start FROM pg_stat_activity WHERE pid=pg_backend_pid()")
        .bind(id).bind(user).bind(device).bind(receipt).bind(generation).bind(Json(plan)).execute(&mut *conn).await?;
    validate(conn, user, id, Some((task, generation))).await?;
    let mut attempt = Attempt { db, id: Some(id) };
    let (mut call, ready) = crate::tool::unlocked(db, call, proof, async {
        loop {
            let mut tx = db.registry_transaction().await?;
            let state: Option<String> = sqlx::query_scalar(
                "SELECT state FROM live_computer_actions WHERE id=$1 AND user_id=$2 AND run_call=$3")
                .bind(id).bind(user).bind(receipt).fetch_optional(&mut *tx).await?;
            tx.commit().await?;
            match state.as_deref() {
                Some("pending" | "claimed") => {
                    tokio::time::sleep(std::time::Duration::from_millis(200)).await;
                }
                _ => break Ok(state.as_deref()==Some("completed")),
            }
        }
    }).await?;
    let conn = call.request.registry().await?;
    if ready {
        validate(conn, user, id, Some((task, generation))).await?;
    }
    let value:Option<Option<Json<Value>>> = sqlx::query_scalar("DELETE FROM desktop_actions WHERE id=$1 AND run_call=$2 AND user_id=$3 RETURNING CASE WHEN state='completed' AND expires>clock_timestamp() THEN result END")
        .bind(id).bind(receipt).bind(user).fetch_optional(conn).await?;
    attempt.id = None;
    Ok((
        call,
        value
            .flatten()
            .filter(|_| ready)
            .map(|v| v.0)
            .unwrap_or_else(|| json!({"state":"unavailable"})),
    ))
}

/// A personal task and its open receipt must still belong to the same live run.
pub(crate) async fn validate(
    conn: &mut PgConnection,
    user: Uuid,
    id: Uuid,
    expected: Option<(Uuid, i32)>,
) -> Result<(), ApiError> {
    let found: Option<(Uuid, i32)> = sqlx::query_as(
        "SELECT task_id,generation FROM live_computer_actions WHERE id=$1 AND user_id=$2 FOR SHARE",
    )
    .bind(id)
    .bind(user)
    .fetch_optional(conn)
    .await?;
    let bound = found.ok_or(REFUSED)?;
    if expected.is_some_and(|pair| pair != bound) {
        return Err(REFUSED);
    }
    Ok(())
}
pub(crate) fn result(value: &Value, discovery: bool) -> Result<Option<Value>, ApiError> {
    #[derive(Deserialize, serde::Serialize)]
    #[serde(deny_unknown_fields)]
    struct Listing {
        entries: Vec<Entry>,
        truncated: bool,
    }
    #[derive(Deserialize, serde::Serialize)]
    #[serde(deny_unknown_fields)]
    struct Entry {
        name: String,
        #[serde(rename = "type")]
        kind: String,
    }
    if value.is_null() {
        return Ok(None);
    }
    if value.to_string().len() > crate::tool_dispatch::RESULT_LIMIT {
        return Err(invalid());
    }
    if discovery {
        #[derive(Deserialize)]
        #[serde(deny_unknown_fields)]
        struct Roots {
            folders: std::collections::BTreeMap<String, String>,
        }
        let roots: Roots = serde_json::from_value(value.clone()).map_err(|_| invalid())?;
        if roots.folders.iter().any(|(id, label)| {
            !grant_id(id)
                || label.is_empty()
                || label.contains('\0')
                || (label != "/" && label.contains('/'))
        }) {
            return Err(invalid());
        }
        return Ok(Some(json!({"folders":roots.folders})));
    }
    let result: Listing = serde_json::from_value(value.clone()).map_err(|_| invalid())?;
    if result.entries.iter().any(|e| {
        e.name.is_empty()
            || matches!(e.name.as_str(), "." | "..")
            || e.name.contains(['/', '\0'])
            || !matches!(e.kind.as_str(), "file" | "directory" | "link" | "other")
    }) {
        return Err(invalid());
    }
    Ok(Some(json!(result)))
}
