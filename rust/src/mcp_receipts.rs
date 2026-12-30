//! Persist remote call intent before I/O; an unknown outcome is never an automatic retry.
use crate::{
    access::RequestTransaction,
    api::{ApiError, invalid},
    file_upload,
};
use axum::http::StatusCode;
use serde_json::{Value, json};
use sqlx::types::Json;
use std::sync::atomic::{AtomicBool, Ordering};
use uuid::Uuid;

pub(crate) struct Record {
    pub id: Uuid,
    pub task: Uuid,
    actor: Uuid,
    generation: i32,
    pub rpc: Value,
    meta: Value,
    /// What the engine asked, as the receipt keeps it.
    pub arguments: Value,
    /// To a tool the service declares reading: the same call may go out again, whatever became of an earlier one.
    pub reads: bool,
    reserved: AtomicBool,
}
/// How the JSON-RPC id of a call that a command made begins (`tool_dispatch::service`). The engine counts its ids.
pub(crate) const COMMAND: &str = "lumen-tool:";
pub(crate) fn by_command(rpc: &Value) -> bool {
    rpc.as_str().is_some_and(|id| id.starts_with(COMMAND))
}
/// The receipt of the call with this JSON-RPC id. The engine of a continuation (generation 2 and later) counts its
/// ids from one again: its calls must not meet the receipts of the engine before it. A command goes on through a
/// restart, and its call keeps its name.
pub(crate) fn receipt_id(task: Uuid, connection: Uuid, rpc: &Value, generation: i32) -> Uuid {
    let identity = if generation > 1 && !by_command(rpc) {
        json!([connection, rpc, generation])
    } else {
        json!([connection, rpc])
    };
    let identity = file_upload::python_ascii(&file_upload::python_json(&identity));
    Uuid::new_v5(&task, identity.as_bytes())
}
/// Her answer to the card of this very call in this run (`mcp_questions`): the service's question, or her permission
/// (a question with no forms).
pub(crate) enum Answered {
    Yes(Value),
    No,
}
/// Whether the card of a call to a service of this run waits for her.
pub(crate) async fn asked(tx: &mut RequestTransaction, task: Uuid) -> Result<bool, ApiError> {
    Ok(sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM assistant_tool_calls WHERE task_id=$1 AND actor_id=lumen_uid() AND decision_state='pending' AND jsonb_exists(confirmation,'question'))")
        .bind(task).fetch_one(tx.connection()).await?)
}
/// The receipt text of a call the Infrastructure guard refused; shown to the owner as it is.
pub(crate) const REFUSED: &str =
    "Von der Leitplanke abgelehnt: kein lesendes Werkzeug. Nichts wurde gesendet.";
pub(crate) struct Outcome {
    pub status: &'static str,
    pub uncertain: bool,
    pub body: Option<Value>,
}
impl Outcome {
    pub fn unknown() -> Self {
        Self {
            status: "uncertain",
            uncertain: true,
            body: None,
        }
    }
    /// Refused before anything was sent: nothing happened at the service.
    pub fn refused() -> Self {
        Self::without_effect("refused")
    }
    /// Nothing happened at the service: refused here, or the service asked before it did anything.
    pub fn without_effect(status: &'static str) -> Self {
        Self {
            status,
            uncertain: false,
            body: None,
        }
    }
}
/// The fingerprint of a call: its tool and arguments under the server key. A repeated request is told by it.
pub(crate) fn request_hash(name: &str, arguments: &Value, secret: &[u8]) -> String {
    let payload = file_upload::python_compact(&json!([name, arguments]));
    let key = ring::hmac::Key::new(ring::hmac::HMAC_SHA256, secret);
    let mut context = ring::hmac::Context::with_key(&key);
    context.update(b"lumen-remote-mcp-request/v1\0");
    context.update(payload.as_bytes());
    context
        .sign()
        .as_ref()
        .iter()
        .map(|v| format!("{v:02x}"))
        .collect::<String>()
}

impl Record {
    pub fn tool(&self) -> &str {
        self.meta["tool"].as_str().unwrap_or("")
    }
    pub fn prepare(
        actor: Uuid,
        task: Uuid,
        generation: i32,
        reference: &Value,
        request: &Value,
        secret: &[u8],
    ) -> Result<Self, ApiError> {
        let bad = || ApiError(StatusCode::BAD_REQUEST, "Ungültiger MCP-Werkzeugaufruf.");
        let name = request["params"]["name"]
            .as_str()
            .filter(|s| {
                !s.is_empty()
                    && s.len() <= 128
                    && s.bytes()
                        .all(|c| c.is_ascii_alphanumeric() || b"_.-".contains(&c))
            })
            .ok_or_else(bad)?;
        let arguments = request["params"]
            .get("arguments")
            .cloned()
            .unwrap_or_else(|| json!({}));
        let rpc = request.get("id").ok_or_else(bad)?;
        if request["jsonrpc"] != "2.0"
            || request["method"] != "tools/call"
            || !arguments.is_object()
            || (!rpc.as_str().is_some_and(|s| s.chars().count() <= 200)
                && !rpc.is_i64()
                && !rpc.is_u64())
            || generation < 0
        {
            return Err(bad());
        }
        let connection = reference["id"]
            .as_str()
            .and_then(|s| s.parse::<Uuid>().ok())
            .ok_or_else(bad)?;
        let revision = reference["revision"]
            .as_i64()
            .filter(|n| *n > 0)
            .ok_or_else(bad)?;
        let origin = reference["origin"].as_str().ok_or_else(bad)?;
        let hash = request_hash(name, &arguments, secret);
        // Kept like the arguments of Lumen's own tools. The service's key is a header the relay adds; it is not
        // among them. jsonb keeps no NUL, so the copy has a replacement sign there; the call goes out as it is.
        let kept = serde_json::from_str(&arguments.to_string().replace("\\u0000", "\\ufffd"))
            .map_err(|_| bad())?;
        Ok(Self {
            id: receipt_id(task, connection, rpc, generation),
            actor,
            task,
            generation,
            rpc: rpc.clone(),
            arguments: kept,
            reads: false,
            reserved: AtomicBool::new(false),
            meta: json!({"id":connection,"revision":revision,"origin":origin,"generation":generation,"tool":name,"request_hash":hash}),
        })
    }
    fn revisions(&self) -> Value {
        let mut revisions = json!({"_remote_mcp":self.meta});
        // What a command read is not told after a restart or a pause (`taskexec_resume::writes`).
        if self.reads && by_command(&self.rpc) {
            revisions["command:read"] = true.into();
        }
        revisions
    }
    /// Persists the intent; says what she answered if the service asked about this very call before.
    pub async fn reserve(&self, mut tx: RequestTransaction) -> Result<Option<Answered>, ApiError> {
        if tx.session.id != self.actor {
            return Err(invalid());
        }
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(self.task.to_string())
            .execute(tx.connection())
            .await?;
        let running:Option<Uuid>=sqlx::query_scalar("SELECT id FROM tasks WHERE id=$1 AND actor_id=lumen_uid() AND generation=$2 AND state='running' AND lease_until>clock_timestamp() FOR SHARE")
            .bind(self.task).bind(self.generation).fetch_optional(tx.connection()).await?;
        if running.is_none() {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Der zugehörige Dienstauftrag ist nicht mehr aktiv.",
            ));
        }
        // Nothing new goes out while a request of the task waits for the person's answer.
        if crate::service_jobs::waiting(&mut tx, self.task).await? {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Der Lauf wartet auf die Antwort der Person auf eine frühere Anfrage. Solange startet nichts Neues.",
            ));
        }
        // A call that may change something repeats an earlier one when it is the same request to the same service
        // and that one is unfinished, unclear, or finished but its result never reached the engine that asked
        // (`taskexec_resume`: the receipts a continuation carried over).
        let name = format!(
            "remote_mcp.{}.{}",
            self.meta["id"].as_str().ok_or_else(invalid)?,
            self.meta["tool"].as_str().ok_or_else(invalid)?
        );
        let repeated:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM assistant_tool_calls WHERE task_id=$1 AND (id=$2 OR (NOT $5 AND source_revisions->'_remote_mcp'->>'id'=$3 AND source_revisions->'_remote_mcp'->>'request_hash'=$4 AND (state='started' OR result->>'uncertain'='true' OR id::text IN (SELECT jsonb_array_elements_text(coalesce((SELECT engine_trace->'resume'->'carried' FROM tasks WHERE id=$1),'[]'::jsonb)))))))")
            .bind(self.task).bind(self.id).bind(self.meta["id"].as_str()).bind(self.meta["request_hash"].as_str()).bind(self.reads).fetch_one(tx.connection()).await?;
        if repeated
            || !self.reads
                && crate::taskexec_resume::prior_write(
                    &mut tx,
                    self.task,
                    &name,
                    &self.arguments,
                    self.meta["request_hash"].as_str(),
                )
                .await?
                .is_some()
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "MCP-Aufruf bereits belegt oder Ausgang unklar. Ergebnis zuerst prüfen; nicht wiederholen.",
            ));
        }
        sqlx::query("INSERT INTO assistant_tool_calls(id,task_id,data_owner,actor_id,name,arguments,source_revisions,delivered_foreign) SELECT $1,id,data_owner,actor_id,$3,$5,$4,false FROM tasks WHERE id=$2 AND actor_id=lumen_uid()")
            .bind(self.id).bind(self.task).bind(name).bind(Json(self.revisions())).bind(Json(&self.arguments)).execute(tx.connection()).await?;
        let answered = self.answered(&mut tx).await?;
        self.event(&mut tx).await?;
        tx.commit().await?;
        self.reserved.store(true, Ordering::Release);
        Ok(answered)
    }
    /// The latest card of this call: the same connection as she saw it, tool and arguments. Her yes goes with one
    /// call, so it is marked used with the reservation.
    async fn answered(&self, tx: &mut RequestTransaction) -> Result<Option<Answered>, ApiError> {
        let same = json!({"_remote_mcp":{"id":self.meta["id"],"revision":self.meta["revision"],
            "origin":self.meta["origin"],"request_hash":self.meta["request_hash"]}});
        let card: Option<(Uuid, String, bool, Json<Value>)> = sqlx::query_as("SELECT id,decision_state,jsonb_exists(confirmation,'used'),confirmation FROM assistant_tool_calls WHERE task_id=$1 AND actor_id=lumen_uid() AND jsonb_exists(confirmation,'question') AND decision_state IS NOT NULL AND source_revisions@>$2 ORDER BY created DESC,id DESC LIMIT 1 FOR UPDATE")
            .bind(self.task).bind(Json(same)).fetch_optional(tx.connection()).await?;
        let Some((card, state, used, Json(plan))) = card else {
            return Ok(None);
        };
        if state == "declined" || state == "expired" {
            return Ok(Some(Answered::No));
        }
        if state != "queued" || used {
            return Ok(None);
        }
        sqlx::query("UPDATE assistant_tool_calls SET confirmation=confirmation||jsonb_build_object('used',$2::uuid) WHERE id=$1 AND actor_id=lumen_uid()")
            .bind(card).bind(self.id).execute(tx.connection()).await?;
        Ok(Some(Answered::Yes(plan)))
    }
    async fn event(&self, tx: &mut RequestTransaction) -> Result<(), ApiError> {
        sqlx::query("INSERT INTO events(data_owner,kind,payload) SELECT data_owner,'task.changed',$2 FROM tasks WHERE id=$1 AND actor_id=lumen_uid()")
            .bind(self.task).bind(Json(json!({"id":self.task}))).execute(tx.connection()).await?;
        Ok(())
    }
    pub fn accept(&self, value: &Value) -> Option<Outcome> {
        if value.get("id") != Some(&self.rpc)
            || value["jsonrpc"] != "2.0"
            || value.get("result").is_some() == value.get("error").is_some()
        {
            return None;
        }
        if let Some(error) = value.get("error") {
            let code = error["code"].as_i64()?;
            error["message"].as_str()?;
            return Some(Outcome {
                status: "error",
                uncertain: ![-32600, -32601, -32602].contains(&code),
                body: None,
            });
        }
        let body = value["result"].as_object()?;
        if body.get("resultType").is_some_and(|v| v != "complete") {
            return None;
        }
        let error = match body.get("isError") {
            Some(value) => value.as_bool()?,
            None => false,
        };
        let contents = body.get("content").and_then(Value::as_array);
        if contents.is_none() && !body.get("structuredContent").is_some_and(Value::is_object) {
            return None;
        }
        if contents.is_some_and(|values| values.iter().any(|v| !content(v))) {
            return None;
        }
        Some(Outcome {
            status: if error { "error" } else { "success" },
            uncertain: error,
            body: Some(Value::Object(body.clone())),
        })
    }
    /// True only when this call closed its own receipt and committed the supplied outcome.
    pub async fn finish(
        &self,
        mut tx: RequestTransaction,
        outcome: Outcome,
    ) -> Result<bool, ApiError> {
        // A rejected duplicate must never finalize the original in-flight call's receipt.
        if !self.reserved.load(Ordering::Acquire) {
            return Ok(false);
        }
        if tx.session.id != self.actor {
            return Err(invalid());
        }
        let mut value = json!({"status":outcome.status,"uncertain":outcome.uncertain});
        if let Some(body) = outcome.body {
            let (raw, size, omitted, truncated) = bounded(&body);
            value["content_cipher"] = json!(crate::file_storage::encrypt_config(&raw)?);
            value["content_bytes"] = json!(size);
            value["omitted"] = json!(omitted);
            value["truncated"] = json!(truncated);
        }
        let success = outcome.status == "success";
        let updated=sqlx::query("UPDATE assistant_tool_calls SET result=$4,state=$5,error=$6,finished=now() WHERE id=$1 AND task_id=$2 AND actor_id=$3 AND state='started'")
            .bind(self.id).bind(self.task).bind(self.actor).bind(Json(value)).bind(if success{"completed"}else{"failed"})
            .bind(match outcome.status {
                "success" => None,
                "refused" => Some(REFUSED),
                "asked" => Some("Der Dienst fragt nach; noch nichts ausgeführt."),
                "held" => Some("Wartet auf deine Erlaubnis; noch nichts ausgeführt."),
                "declined" => Some("Nicht ausgeführt: abgelehnt oder nicht beantwortet."),
                "unanswered" => Some("Der Dienst verlangt etwas, das Lumen nicht weiterreicht; nichts ausgeführt."),
                _ => Some("MCP-Ausführung fehlgeschlagen oder Ausgang unklar."),
            }).execute(tx.connection()).await?.rows_affected();
        if updated == 1 {
            self.event(&mut tx).await?;
        }
        tx.commit().await?;
        Ok(updated == 1)
    }
}

fn content(value: &Value) -> bool {
    match value["type"].as_str() {
        Some("text") => value["text"].is_string(),
        Some("image" | "audio") => value["data"].is_string() && value["mimeType"].is_string(),
        Some("resource_link") => value["uri"].is_string() && value["name"].is_string(),
        Some("resource") => {
            value["resource"]["uri"].is_string()
                && (value["resource"]["text"].is_string() || value["resource"]["blob"].is_string())
        }
        _ => false,
    }
}
fn redact(value: &str) -> String {
    let bytes = value.as_bytes();
    let mut output = String::new();
    let mut at = 0;
    let mut retained = 0;
    while at < bytes.len() {
        let width = if bytes[at..]
            .get(..6)
            .is_some_and(|v| v.eq_ignore_ascii_case(b"Bearer"))
        {
            6
        } else if bytes[at..]
            .get(..5)
            .is_some_and(|v| v.eq_ignore_ascii_case(b"Basic"))
        {
            5
        } else {
            at += 1;
            continue;
        };
        if value[..at]
            .chars()
            .next_back()
            .is_some_and(|v| v.is_alphanumeric() || v == '_')
        {
            at += width;
            continue;
        }
        let mut start = at + width;
        while start < bytes.len() && bytes[start].is_ascii_whitespace() {
            start += 1;
        }
        let mut end = start;
        while end < bytes.len()
            && (bytes[end].is_ascii_alphanumeric() || b"._~+/-=".contains(&bytes[end]))
        {
            end += 1;
        }
        if start > at + width && end > start {
            output.push_str(&value[retained..at]);
            output.push_str("[redacted credential]");
            retained = end;
            at = end;
        } else {
            at += width;
        }
    }
    output.push_str(&value[retained..]);
    output
}
fn clean(value: &Value, depth: usize, limited: &mut bool) -> Value {
    if depth > 12 {
        *limited = true;
        return json!("[omitted: nesting limit]");
    }
    match value {
        Value::Object(fields) => {
            *limited |= fields.len() > 200;
            Value::Object(
                fields
                    .iter()
                    .take(200)
                    .filter_map(|(key, value)| {
                        let normalized = key
                            .chars()
                            .flat_map(char::to_lowercase)
                            .filter(char::is_ascii_lowercase)
                            .collect::<String>();
                        if [
                            "auth",
                            "authorization",
                            "authentication",
                            "headers",
                            "cookie",
                            "cookies",
                            "password",
                            "credentials",
                            "secret",
                            "token",
                            "accesstoken",
                            "refreshtoken",
                            "apikey",
                            "clientsecret",
                        ]
                        .contains(&normalized.as_str())
                            || ["token", "secret", "password"]
                                .iter()
                                .any(|s| normalized.ends_with(s))
                            || ["_meta", "blob"].contains(&key.as_str())
                        {
                            None
                        } else {
                            Some((key.clone(), clean(value, depth + 1, limited)))
                        }
                    })
                    .collect(),
            )
        }
        Value::Array(values) => {
            *limited |= values.len() > 200;
            Value::Array(
                values
                    .iter()
                    .take(200)
                    .map(|v| clean(v, depth + 1, limited))
                    .collect(),
            )
        }
        Value::String(value) => json!(redact(value)),
        _ => value.clone(),
    }
}
fn bounded(value: &Value) -> (Vec<u8>, usize, usize, bool) {
    let mut payload = json!({});
    let mut limited = false;
    let mut omitted = 0;
    if value["structuredContent"].is_object() {
        payload["structuredContent"] = clean(&value["structuredContent"], 0, &mut limited);
    }
    let mut contents = Vec::new();
    if let Some(values) = value["content"].as_array() {
        for v in values {
            if matches!(v["type"].as_str(), Some("text" | "resource_link"))
                && !v["uri"]
                    .as_str()
                    .unwrap_or("")
                    .to_ascii_lowercase()
                    .starts_with("data:")
                || v["type"] == "resource" && v["resource"]["text"].is_string()
            {
                contents.push(clean(v, 0, &mut limited));
            } else {
                omitted += 1;
            }
        }
    }
    if !contents.is_empty() {
        payload["content"] = json!(contents);
    }
    let mut raw = file_upload::python_json(&payload).into_bytes();
    let size = raw.len();
    if size > 65536 {
        limited = true;
        let mut length = 32768;
        loop {
            while std::str::from_utf8(&raw[..length]).is_err() {
                length -= 1;
            }
            let text = std::str::from_utf8(&raw[..length]).expect("bounded UTF-8 prefix");
            let reduced =
                file_upload::python_json(&json!({"truncated":true,"text":text})).into_bytes();
            if reduced.len() <= 65536 {
                raw = reduced;
                break;
            }
            length /= 2;
        }
    }
    (raw, size, omitted, limited)
}

#[cfg(test)]
mod tests {
    use super::*;
    fn record() -> Record {
        Record::prepare(Uuid::new_v4(),"11111111-2222-3333-4444-555555555555".parse().unwrap(),1,&json!({"id":"aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee","revision":1,"origin":"https://example.com"}),&json!({"jsonrpc":"2.0","id":"ä😀","method":"tools/call","params":{"name":"read","arguments":{"space":"a : b, c","name":"ä😀","n":1e-6,"large":1e20,"bool":true}}}),b"synthetic-test-key").unwrap_or_else(|_|panic!("prepare"))
    }
    #[test]
    fn existing_python_fingerprints_and_rpc_ids_stay_identical() {
        let record = record();
        assert_eq!(
            record.meta["request_hash"],
            "5e29238afdde1d397ab7ecbb28164a8ade7f7b82fbed2a59cf8f32a6d01ca336"
        );
        assert_eq!(
            record.id.to_string(),
            "d98a2487-36a3-51c6-b7c3-71f3274718f6"
        );
    }
    #[test]
    fn a_receipt_keeps_the_arguments_and_no_nul() {
        assert_eq!(record().arguments["space"], "a : b, c");
        let nul = Record::prepare(Uuid::new_v4(),Uuid::new_v4(),1,&json!({"id":"aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee","revision":1,"origin":"https://example.com"}),&json!({"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"write","arguments":{"text":"a\u{0}b"}}}),b"synthetic-test-key").unwrap_or_else(|_|panic!("prepare"));
        assert_eq!(nul.arguments, json!({"text":"a\u{fffd}b"}));
    }
    #[test]
    fn receipts_require_matching_complete_valid_results() {
        let record = record();
        assert!(
            record
                .accept(&json!({"jsonrpc":"2.0","id":"other","result":{"content":[]}}))
                .is_none()
        );
        assert!(record.accept(&json!({"jsonrpc":"2.0","id":"ä😀","result":{"resultType":"input_required","content":[]}})).is_none());
        assert!(record.accept(&json!({"jsonrpc":"2.0","id":"ä😀","result":{"content":[{"type":"text","text":7}]}})).is_none());
        let accepted=record.accept(&json!({"jsonrpc":"2.0","id":"ä😀","error":{"code":-32602,"message":"Invalid params"}})).unwrap();
        assert!(!accepted.uncertain && accepted.status == "error");
    }
    #[test]
    fn retained_results_remove_credentials_binary_and_excess() {
        let (bytes, _, omitted, limited) = bounded(
            &json!({"structuredContent":{"headers":{"token":"secret"},"normal":"Bearer abc.def and Basic YWJjZA==","secretKey":"ignored","values":vec![1;201]},"content":[{"type":"image","data":"blob","mimeType":"image/png"}]}),
        );
        let value: Value = serde_json::from_slice(&bytes).unwrap();
        assert!(value["structuredContent"].get("headers").is_none());
        assert_eq!(
            value["structuredContent"]["normal"],
            "[redacted credential] and [redacted credential]"
        );
        assert_eq!(omitted, 1);
        assert!(limited);
        let (bytes, size, _, limited) =
            bounded(&json!({"content":[{"type":"text","text":"ä😀\"".repeat(30000)}]}));
        assert!(limited && size > 65536 && bytes.len() <= 65536);
        assert_eq!(
            serde_json::from_slice::<Value>(&bytes).unwrap()["truncated"],
            true
        );
    }
}
