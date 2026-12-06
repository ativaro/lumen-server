//! Human decisions and what the computer answers travel over the existing task and desktop routes.
use crate::{
    access::{Database, RequestTransaction, ToolCall},
    api::{ApiError, invalid},
};
use axum::http::StatusCode;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::{PgConnection, types::Json};
use uuid::Uuid;

const DENIED: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Diese Handlung gehört in deinen eigenen Auftrag.",
);
const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Angaben haben sich geändert. Bitte die Handlung erneut ansehen.",
);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Command {
    id: Uuid,
    grant: String,
    #[serde(default)]
    relative: String,
    command: String,
    #[serde(default)]
    inputs: Vec<String>,
}
fn selection(arguments: Value) -> Result<(Uuid, Value), ApiError> {
    let a: Command = serde_json::from_value(arguments).map_err(|_| invalid())?;
    if !crate::computer::grant_id(&a.grant)
        || !relative(&a.relative, true)
        || a.command.trim().is_empty()
        || a.command.len() > 16_000
        || a.command.contains('\0')
        || a.inputs.len() > 32
        || a.inputs.iter().any(|f| !relative(f, false))
    {
        return Err(invalid());
    }
    Ok((
        a.id,
        json!({"grant":a.grant,"relative":a.relative,"action":{"operation":"command","command":a.command,"inputs":a.inputs}}),
    ))
}

fn relative(path: &str, root: bool) -> bool {
    path.is_empty() && root
        || !path.contains('\0')
            && path
                .split('/')
                .all(|s| !s.is_empty() && s != "." && s != "..")
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Snapshot {
    directory: String,
    fingerprint: String,
    files: Vec<Input>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Input {
    name: String,
    path: String,
    sha256: String,
    bytes: u64,
}

fn hex_digest(s: &str) -> bool {
    s.len() == 64
        && s.bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
}

pub(crate) fn snapshot(value: &Value) -> Result<Value, ApiError> {
    let s: Snapshot = serde_json::from_value(value.clone()).map_err(|_| invalid())?;
    if !hex_digest(&s.fingerprint)
        || !s.directory.starts_with('/')
        || s.directory.contains('\0')
        || s.files.len() > 32
        || s.files.iter().any(|f| {
            !hex_digest(&f.sha256)
                || !f.path.starts_with('/')
                || f.path.contains('\0')
                || !relative(&f.name, false)
                || f.name.contains('/')
        })
        || value.to_string().len() > crate::tool_dispatch::RESULT_LIMIT
    {
        return Err(invalid());
    }
    Ok(json!(s))
}

/// What a decided command says before its computer has answered: while the computer holds it within its time it is
/// at work. Its outcome is unknown only once that time is over, or when the computer gave it up.
macro_rules! unanswered {
    () => {
        "CASE WHEN a.state='failed' OR a.state='claimed' AND a.expires<=clock_timestamp() THEN 'unknown' WHEN a.state='pending' AND a.expires<=clock_timestamp() THEN 'expired' ELSE a.state END"
    };
}

async fn own(tx: &mut RequestTransaction, task: Uuid) -> Result<(), ApiError> {
    tx.actor_role().await?;
    let allowed:bool=sqlx::query_scalar("SELECT EXISTS(SELECT FROM tasks WHERE id=$1 AND actor_id=lumen_uid() AND coalesce(initiator_id,actor_id)=actor_id AND watched AND lumen_root(id)=id AND routine_id IS NULL AND (data_owner).user_id=lumen_uid() AND (data_owner).project_id IS NULL)")
        .bind(task).fetch_one(tx.connection()).await?;
    if !allowed || crate::project_chat::shared(tx, task).await? {
        return Err(DENIED);
    }
    Ok(())
}

pub(crate) async fn prepare(
    db: &Database,
    mut call: ToolCall,
    id: Uuid,
    proof: &[u8],
) -> Result<Value, ApiError> {
    let (task, generation) = call.run().filter(|_| call.watched()).ok_or(DENIED)?;
    own(&mut call.request, task).await?;
    let (device, selection) = selection(call.arguments.clone())?;
    let (mut call, answer) = crate::computer::exchange(
        db,
        call,
        id,
        proof,
        device,
        json!({"operation":"preview","selection":selection}),
    )
    .await?;
    if answer.get("state").is_some() {
        call.finish().await?;
        return Ok(answer);
    }
    let snapshot = snapshot(&answer)?;
    own(&mut call.request, task).await?;
    let user = call.request.session.id;
    let owner_name = call.request.session.name.clone();
    let conn = call.request.registry().await?;
    let name:String=sqlx::query_scalar("SELECT name FROM devices WHERE id=$1 AND user_id=$2 AND NOT revoked AND 'desktop'=ANY(capabilities) AND inventory->'computer_effects'='true'::jsonb")
        .bind(device).bind(user).fetch_optional(&mut *conn).await?.ok_or(DENIED)?;
    sqlx::query(
        "INSERT INTO desktop_effects(call_id,device_id,selection,snapshot) VALUES($1,$2,$3,$4)",
    )
    .bind(id)
    .bind(device)
    .bind(Json(selection))
    .bind(Json(snapshot))
    .execute(&mut *conn)
    .await?;
    call.request.actor_role().await?;
    let plan = json!({"kind":"computer_effect","operation":"command","title":"Befehl am Rechner prüfen","body":"Die Person prüft die Handlung am Auftrag.","device":device,"name":name,"owner_name":owner_name});
    let result = crate::tool_approval::record(&mut call, id, task, generation, plan).await?;
    call.finish().await?;
    Ok(result)
}

fn fingerprint(value: &Value) -> String {
    Sha256::digest(value.to_string().as_bytes())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}

/// Only the approving person reads these rows. The common action receipt never carries output.
pub(crate) async fn listing(
    db: &Database,
    headers: &axum::http::HeaderMap,
    task: Uuid,
    bridge: bool,
) -> Result<axum::Json<Value>, ApiError> {
    let mut tx =
        crate::task_approvals::receiver(db, headers, &axum::http::Method::GET, bridge).await?;
    crate::task_read::result_area(&mut tx, task, db.origin(), "tasks").await?;
    let value = view(&mut tx, task, true).await?;
    tx.commit().await?;
    Ok(axum::Json(value))
}

async fn view(
    tx: &mut RequestTransaction,
    task: Uuid,
    include_output: bool,
) -> Result<Value, ApiError> {
    crate::task_approvals::needs_key(tx).await?;
    let user = tx.session.id;
    let conn = tx.registry().await?;
    let history:Vec<Json<Value>>=sqlx::query_scalar(concat!(
        "SELECT jsonb_build_object('id',c.id,'operation',c.confirmation->>'operation','device_name',c.confirmation->>'name','selection',e.selection,'snapshot',e.snapshot,'time',a.created,'state',coalesce(e.private_result->>'state',", unanswered!(), "))
         FROM desktop_effects e JOIN assistant_tool_calls c ON c.id=e.call_id JOIN tasks t ON t.id=c.task_id JOIN desktop_actions a ON a.effect_call=e.call_id
         WHERE t.id=$1 AND t.actor_id=$2 AND c.actor_id=$2 AND e.decided_by=$2 ORDER BY a.created,c.id"))
        .bind(task).bind(user).fetch_all(&mut *conn).await?;
    let history = json!(history.iter().map(|v| &v.0).collect::<Vec<_>>());
    let mut outputs = Vec::new();
    if include_output {
        let rows: Vec<(Uuid,String)> = sqlx::query_as("SELECT e.call_id,e.private_result->>'body' FROM desktop_effects e JOIN assistant_tool_calls c ON c.id=e.call_id JOIN tasks t ON t.id=c.task_id WHERE t.id=$1 AND t.actor_id=$2 AND c.actor_id=$2 AND e.decided_by=$2 AND e.private_result IS NOT NULL ORDER BY c.created,c.id")
            .bind(task).bind(user).fetch_all(&mut *conn).await?;
        for (id, body) in rows {
            outputs.push(json!({"id":id,"result":answered(&body)?}));
        }
    }
    let pending:Vec<Json<Value>>=sqlx::query_scalar(
        "SELECT jsonb_build_object('id',c.id,'device',e.device_id,'device_name',c.confirmation->>'name','selection',e.selection,'snapshot',e.snapshot)
         FROM desktop_effects e JOIN assistant_tool_calls c ON c.id=e.call_id JOIN tasks t ON t.id=c.task_id
         WHERE t.id=$1 AND t.actor_id=$2 AND c.actor_id=$2 AND e.decided_by IS NULL AND c.decision_state='pending' AND c.decision_expires>clock_timestamp() AND t.state='waiting_approval' AND t.generation=c.decision_generation ORDER BY c.created,c.id")
        .bind(task).bind(user).fetch_all(&mut *conn).await?;
    tx.actor_role().await?;
    let pending: Vec<_> = pending
        .into_iter()
        .map(|Json(mut p)| {
            p["fingerprint"] = json!(fingerprint(&json!([p, history])));
            p
        })
        .collect();
    Ok(json!({"history":history,"pending":pending,"outputs":outputs}))
}

pub(crate) async fn queue(
    tx: &mut RequestTransaction,
    task: Uuid,
    id: Uuid,
    device: Uuid,
    seen: Option<&str>,
) -> Result<&'static str, ApiError> {
    own(tx, task).await?;
    // Serialize this decision with receipt updates that would change the history the person saw.
    sqlx::query("SELECT a.id FROM desktop_actions a JOIN assistant_tool_calls c ON a.effect_call=c.id WHERE c.task_id=$1 ORDER BY a.id FOR UPDATE OF a")
        .bind(task).fetch_all(tx.registry().await?).await?;
    let view = view(tx, task, false).await?;
    let Some(preview) = view["pending"]
        .as_array()
        .and_then(|rows| rows.iter().find(|v| v["id"] == id.to_string()))
    else {
        return Err(CHANGED);
    };
    if seen.is_none() || preview["fingerprint"].as_str() != seen {
        return Err(CHANGED);
    }
    let user = tx.session.id;
    let conn = tx.registry().await?;
    let online:bool=sqlx::query_scalar("SELECT EXISTS(SELECT FROM devices WHERE user_id=$1 AND id=$2 AND NOT revoked AND 'desktop'=ANY(capabilities) AND inventory->'computer_effects'='true'::jsonb AND last_seen>clock_timestamp()-interval '90 seconds' FOR UPDATE)")
        .bind(user).bind(device).fetch_one(&mut *conn).await?;
    if !online {
        tx.actor_role().await?;
        return Ok("unreachable");
    }
    let count=sqlx::query("UPDATE desktop_effects SET decided_by=$2 WHERE call_id=$1 AND device_id=$3 AND decided_by IS NULL")
        .bind(id).bind(user).bind(device).execute(&mut *conn).await?.rows_affected();
    if count != 1 {
        return Err(CHANGED);
    }
    crate::device_actions::enqueue_effect(conn, device, user, id).await?;
    tx.actor_role().await?;
    Ok("queued")
}

/// While the person's computer is at work on a command of this run that she allowed, the status call waits, as a
/// folder list waits for her computer: the queue of the computer ends the wait with its answer, with giving up or with
/// the time of the action. A run that ends meanwhile stops waiting and the call is refused.
pub(crate) async fn settled(
    db: &Database,
    call: ToolCall,
    proof: &[u8],
) -> Result<ToolCall, ApiError> {
    let Some((task, generation)) = call.run() else {
        return Ok(call);
    };
    let Some(id) = call.arguments["id"]
        .as_str()
        .and_then(|id| id.parse::<Uuid>().ok())
    else {
        return Ok(call);
    };
    let user = call.request.session.id;
    let (call, ()) = crate::tool::unlocked(db, call, proof, async {
        loop {
            let mut tx = db.registry_transaction().await?;
            let at_work: bool = sqlx::query_scalar(
                "SELECT EXISTS(SELECT FROM desktop_actions a JOIN assistant_tool_calls c ON c.id=a.effect_call JOIN tasks t ON t.id=c.task_id WHERE c.id=$1 AND c.actor_id=$2 AND t.id=$3 AND t.generation=$4 AND t.state='running' AND a.state IN ('pending','claimed') AND a.expires>clock_timestamp())")
                .bind(id).bind(user).bind(task).bind(generation).fetch_one(&mut *tx).await?;
            tx.commit().await?;
            if !at_work {
                return Ok(());
            }
            tokio::time::sleep(std::time::Duration::from_millis(200)).await;
        }
    })
    .await?;
    Ok(call)
}

/// The model may ask what became of this call in its own task. Once the computer has answered, the run of the person
/// who allowed it also reads what the command wrote, as long as it may still be handed to that computer.
pub(crate) async fn status(call: &mut ToolCall, id: Uuid) -> Result<Option<Value>, ApiError> {
    let Some(task) = call.task_id() else {
        return Ok(None);
    };
    let user = call.request.session.id;
    let row:Option<(Uuid,String,Option<String>)>=sqlx::query_as(concat!(
        "SELECT e.device_id,coalesce(e.private_result->>'state',", unanswered!(), ",c.decision_state),e.private_result->>'body' FROM desktop_effects e JOIN assistant_tool_calls c ON c.id=e.call_id LEFT JOIN desktop_actions a ON a.effect_call=c.id WHERE c.id=$1 AND c.task_id=$2 AND c.actor_id=$3"))
        .bind(id).bind(task).bind(user).fetch_optional(call.request.registry().await?).await?;
    let mut found = None;
    if let Some((device, state, body)) = row {
        let mut action = json!({"device_id":device,"state":state});
        if let Some(body) = body
            && handed(call.request.registry().await?, id, user, device)
                .await?
                .is_some()
        {
            let wrote = answered(&body)?;
            // A stored receipt holds no U+0000.
            action["stdout"] = json!(wrote.stdout.replace('\0', "\u{fffd}"));
            action["stderr"] = json!(wrote.stderr.replace('\0', "\u{fffd}"));
            action["truncated"] = json!(wrote.truncated);
        }
        found = Some(json!({"request_id":id,"actions":[action]}));
    }
    call.request.actor_role().await?;
    Ok(found)
}

/// What a computer takes over, only while the yes, that computer and this conversation are still what they were when
/// the person allowed it: her own, unshared, watched conversation.
async fn handed(
    conn: &mut PgConnection,
    id: Uuid,
    user: Uuid,
    device: Uuid,
) -> Result<Option<Value>, ApiError> {
    let plan:Option<Json<Value>>=sqlx::query_scalar(
        "SELECT jsonb_build_object('approval',c.id,'selection',e.selection,'snapshot',e.snapshot)
         FROM desktop_effects e JOIN assistant_tool_calls c ON c.id=e.call_id JOIN tasks t ON t.id=c.task_id JOIN devices d ON d.id=e.device_id
         WHERE e.call_id=$1 AND t.actor_id=$2 AND c.actor_id=$2 AND e.decided_by=$2 AND d.id=$3 AND d.user_id=$2 AND NOT d.revoked AND 'desktop'=ANY(d.capabilities) AND d.inventory->'computer_effects'='true'::jsonb AND c.decision_state='queued' AND t.state NOT IN ('cancelled','failed','interrupted') AND t.watched AND t.routine_id IS NULL AND lumen_root(t.id)=t.id AND coalesce(t.initiator_id,t.actor_id)=t.actor_id AND (t.data_owner).user_id=t.actor_id AND (t.data_owner).project_id IS NULL AND NOT EXISTS(SELECT FROM project_chat_contexts WHERE task_id=t.id) AND NOT EXISTS(SELECT FROM project_runs WHERE task_id=t.id)")
        .bind(id).bind(user).bind(device).fetch_optional(conn).await?;
    Ok(plan.map(|plan| plan.0))
}

pub(crate) async fn delivery(
    conn: &mut PgConnection,
    row: &Value,
    user: Uuid,
    device: Uuid,
) -> Result<Value, ApiError> {
    let id = serde_json::from_value::<Uuid>(row["effect_call"].clone()).map_err(|_| invalid())?;
    handed(conn, id, user, device).await?.ok_or(CHANGED)
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct PrivateOutput {
    state: String,
    stdout: String,
    stderr: String,
    truncated: bool,
}

/// The stored reply of a computer.
fn answered(body: &str) -> Result<PrivateOutput, ApiError> {
    serde_json::from_str(body).map_err(|_| {
        ApiError(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Befehlsausgabe konnte nicht geladen werden.",
        )
    })
}

pub(crate) fn output(value: &Value) -> Result<Value, ApiError> {
    let r: PrivateOutput = serde_json::from_value(value.clone()).map_err(|_| invalid())?;
    if !matches!(
        r.state.as_str(),
        "completed" | "failed" | "unknown" | "changed"
    ) || r.stdout.chars().count() + r.stderr.chars().count() > crate::tool_dispatch::RESULT_LIMIT
    {
        return Err(invalid());
    }
    // JSONB strings cannot contain U+0000. Keep the private reply as its JSON text;
    // only its checked state is queried without opening the reply.
    Ok(json!({"state":r.state,"body":json!(r).to_string()}))
}
