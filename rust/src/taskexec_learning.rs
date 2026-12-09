//! taskexec: one bounded learning pass after an opted-in personal conversation. The model sees
//! only the learning tool of this run; consent and revisions are proven before and after it.
use crate::{
    access::Database,
    api::ApiError,
    file_upload::python_json,
    learning_session::Session,
    memory_learner::operate,
    taskexec_engine::{self as engine, Binding, Failure, Guard, Run},
    tool_host::Listener,
};
use axum::http::StatusCode;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::{
    collections::HashMap,
    future::Future,
    pin::Pin,
    sync::{
        Arc,
        atomic::{AtomicBool, Ordering},
    },
};
use uuid::Uuid;

const ENDED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Native Werkzeugverbindung ist beendet oder fehlgeschlagen.",
);
const STOPPED: &str = "Lumen stopped this tool connection. Check the task before retrying.";

struct Tool {
    session: Session,
    /// A retried request id answers with its first result and never counts twice.
    answered: HashMap<String, (Value, Value, Value)>,
}
struct Pass {
    db: Database,
    task: Uuid,
    generation: i32,
    device: Option<Uuid>,
    proof: Value,
    tool: tokio::sync::Mutex<Tool>,
    active: AtomicBool,
    failed: AtomicBool,
}
enum Refusal {
    /// Shown to the model while it stays within its call budget.
    Told(&'static str),
    Stop,
}

impl Pass {
    async fn check(&self) -> Result<(), ApiError> {
        let proof = self.proof.clone();
        operate(
            &self.db,
            self.task,
            self.generation,
            self.device,
            "check",
            proof,
        )
        .await
        .map(drop)
    }
    fn open(&self) -> bool {
        self.active.load(Ordering::Acquire) && !self.failed.load(Ordering::Acquire)
    }
    async fn validate(&self) -> Result<(), ApiError> {
        if !self.open() {
            return Err(ENDED);
        }
        self.check().await
    }
    async fn call(&self, data: &Value) -> Result<Value, Refusal> {
        self.validate().await.map_err(|_| Refusal::Stop)?;
        let (name, arguments) = (&data["name"], &data["arguments"]);
        let key = data["id"].to_string();
        let mut tool = self.tool.lock().await;
        if let Some((old_name, old_arguments, result)) = tool.answered.get(&key) {
            if old_name != name || old_arguments != arguments {
                return Err(self.told(&tool, "Changed learning retry"));
            }
            return Ok(result.clone());
        }
        let called = tool
            .session
            .call(name.as_str().unwrap_or(""), arguments.clone());
        let result = called.map_err(|text| self.told(&tool, text))?;
        self.validate().await.map_err(|_| Refusal::Stop)?;
        tool.answered
            .insert(key, (name.clone(), arguments.clone(), result.clone()));
        Ok(result)
    }
    fn told(&self, tool: &Tool, text: &'static str) -> Refusal {
        if tool.session.calls() <= 6 {
            Refusal::Told(text)
        } else {
            Refusal::Stop
        }
    }
    async fn dispatch(&self, operation: &str, data: Value) -> Result<Value, ApiError> {
        match operation {
            "check" if !self.open() => Ok(json!(false)),
            "check" => Ok(match self.check().await {
                Ok(()) => json!(true),
                Err(error) => json!({"status": error.0.as_u16()}),
            }),
            "list" => {
                let listed = async {
                    self.validate().await?;
                    let tools = engine::contract()["learning_tools"].clone();
                    self.validate().await?;
                    Ok(json!({"tools": tools}))
                }
                .await;
                if listed.is_err() {
                    self.failed.store(true, Ordering::Release);
                }
                listed
            }
            "call" => Ok(match self.call(&data).await {
                Ok(result) => {
                    let failed = result.get("error").is_some() || result["isError"] == true;
                    json!({"content":[{"type":"text","text":python_json(&result)}],"isError":failed})
                }
                Err(Refusal::Told(text)) => {
                    json!({"content":[{"type":"text","text":text}],"isError":true})
                }
                Err(Refusal::Stop) => {
                    self.failed.store(true, Ordering::Release);
                    crate::worker::log("memory.tool.failed", "");
                    json!({"content":[{"type":"text","text":STOPPED}],"isError":true})
                }
            }),
            _ => Err(ENDED),
        }
    }
}
impl Guard for Pass {
    async fn check(&self) -> Result<(), Failure> {
        self.validate().await.map_err(engine::shown)
    }
}

async fn pass(db: &Database, task: &Value, pass: Arc<Pass>) -> Result<(), Failure> {
    pass.check().await.map_err(engine::shown)?;
    let token = crate::access::secret(32).map_err(engine::shown)?;
    let hook = pass.clone();
    let listener = Listener::start(
        token.clone(),
        Default::default(),
        Arc::new(move |operation, data| {
            let pass = hook.clone();
            Box::pin(async move { pass.dispatch(&operation, data).await })
        }),
    )
    .await
    .map_err(engine::shown)?;
    let binding = Binding {
        id: Uuid::new_v4(),
        url: format!("http://127.0.0.1:{}/mcp", listener.host.port),
        token,
        port: listener.host.port,
        learning: true,
        ..Default::default()
    };
    let run = Run {
        task: pass.task,
        actor: task["actor_id"]
            .as_str()
            .and_then(|id| id.parse().ok())
            .ok_or(Failure::Other)?,
        generation: Some(pass.generation),
        title: task["title"].as_str().unwrap_or(""),
        prompt: engine::contract()["learning_prompt"]
            .as_str()
            .ok_or(Failure::Other)?,
        model: task["model"].as_str(),
        native: Some(&binding),
        ..Default::default()
    };
    let answered = engine::respond(db, &run, "", &*pass).await;
    engine::finish_native(db, &run, &binding).await;
    pass.active.store(false, Ordering::Release);
    drop(listener);
    answered?;
    pass.check().await.map_err(engine::shown)?;
    // The model has to submit through the tool; an answer text alone learns nothing.
    let items = pass
        .tool
        .lock()
        .await
        .session
        .items()
        .ok_or(Failure::Other)?;
    let submission = json!({"proof": pass.proof, "items": items});
    operate(
        db,
        pass.task,
        pass.generation,
        pass.device,
        "store",
        submission,
    )
    .await
    .map_err(engine::shown)?;
    Ok(())
}

/// Learn from a completed task. `Err` only when the consent proof itself could not be read
/// or settled; a failed pass is settled as failed and never retried.
pub(crate) async fn learn(db: &Database, task: &Value) -> Result<(), ApiError> {
    if !matches!(task["kind"].as_str(), Some("assistant" | "memory_learning"))
        || !task["routine_id"].is_null()
    {
        return Ok(());
    }
    let invalid = crate::api::invalid;
    let id: Uuid = task["id"]
        .as_str()
        .and_then(|id| id.parse().ok())
        .ok_or_else(invalid)?;
    let generation = task["generation"]
        .as_i64()
        .and_then(|generation| i32::try_from(generation).ok())
        .ok_or_else(invalid)?;
    let device = task["tool_device_id"]
        .as_str()
        .map(|id| id.parse())
        .transpose()
        .map_err(|_| invalid())?;
    let prepared = operate(db, id, generation, device, "prepare", json!({})).await?;
    if prepared.is_null() {
        return Ok(());
    }
    let previous = match &prepared["context"] {
        Value::Null => json!({}),
        value => value.clone(),
    };
    let session = Session::new(
        task["prompt"].as_str().unwrap_or(""),
        prepared["candidates"]
            .as_array()
            .cloned()
            .unwrap_or_default(),
        previous,
    );
    let state = match session {
        Ok(session) => {
            let shared = Arc::new(Pass {
                db: db.clone(),
                task: id,
                generation,
                device,
                proof: prepared["proof"].clone(),
                tool: tokio::sync::Mutex::new(Tool {
                    session,
                    answered: HashMap::new(),
                }),
                active: AtomicBool::new(true),
                failed: AtomicBool::new(false),
            });
            // Boxed: the model exchange is a deep future the queue owner should not carry inline.
            let work: Pin<Box<dyn Future<Output = Result<(), Failure>> + Send + '_>> =
                Box::pin(pass(db, task, shared));
            work.await.is_ok()
        }
        Err(_) => false,
    };
    if !state {
        // No source text or provider output in logs; no automatic retry or chat backlog.
        crate::worker::log("memory.learning.failed", "");
    }
    let state = if state { "completed" } else { "failed" };
    operate(db, id, generation, device, "finish", json!(state)).await?;
    Ok(())
}

/// Queue the pass that learns from a completed answer. The queue's lock `memory:<person>` (also the one of a paired
/// conversation, `worker::clock`) runs a person's passes one at a time in the order they were queued, so a pass reads
/// what the one before it saved; a waiting pass holds neither a place nor a worker.
pub(crate) async fn queue(db: &Database, task: &Value) -> Result<(), ApiError> {
    let invalid = crate::api::invalid;
    let id = task["id"].as_str().ok_or_else(invalid)?;
    let actor = task["actor_id"].as_str().ok_or_else(invalid)?;
    let generation = task["generation"].as_i64().ok_or_else(invalid)?;
    let mut tx = db.worker_transaction().await?;
    crate::worker::clock::defer(
        &mut tx,
        "default",
        "lumen.memory.learn",
        Some(format!("memory:{actor}")),
        &format!("learn:{id}:{generation}"),
        json!({"task_id": id, "generation": generation}),
        0,
    )
    .await?;
    tx.commit().await?;
    Ok(())
}

/// The completed answer a pass was queued for, unless it was dismissed or lost its consent while the pass waited. What
/// else may have changed since (settings, a phone's session and grants) the pass itself proves before it starts.
async fn answer(db: &Database, id: Uuid, generation: i32) -> Result<Option<Value>, ApiError> {
    let mut tx = db.task_context(id).await?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1 AND actor_id=lumen_uid() AND generation=$2 AND state='completed' AND kind='assistant' AND memory_learning='' AND NOT dismissed FOR SHARE")
        .bind(id).bind(generation).fetch_optional(tx.connection()).await?;
    let Some(SqlJson(row)) = row else {
        return Ok(None);
    };
    crate::task_control::original(db, &mut tx, id, &row, db.origin(), false).await?;
    tx.commit().await?;
    Ok(Some(row))
}

/// Queue body `lumen.memory.learn`: the pass after a completed answer, or a learning-only task of a paired
/// conversation. `place` is the job's place in the queue: nobody waits for a learning pass, so it is given back before
/// the pass starts.
pub(crate) async fn job(
    db: &Database,
    task: Uuid,
    generation: i32,
    place: impl Send,
) -> Result<(), ApiError> {
    let mut tx = db.worker_transaction().await?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("UPDATE tasks t SET state='completed',updated=now() WHERE id=$1 AND generation=$2 AND state='queued' AND target='server' AND kind='memory_learning' RETURNING to_jsonb(t)")
        .bind(task).bind(generation).fetch_optional(&mut *tx).await?;
    tx.commit().await?;
    let Some(SqlJson(row)) = row else {
        // An answer. A delivery that repeats finds its pass begun and does nothing.
        let answered = answer(db, task, generation).await;
        drop(place);
        let learned = match answered {
            Ok(Some(row)) => learn(db, &row).await,
            other => other.map(drop),
        };
        if let Err(error) = learned {
            crate::worker::log("memory.learning.failed", &error.0.as_u16().to_string());
        }
        return Ok(());
    };
    drop(place);
    let state = if learn(db, &row).await.is_ok() {
        "skipped"
    } else {
        crate::worker::log("memory.learning.failed", "");
        "failed"
    };
    let mut tx = db.worker_transaction().await?;
    sqlx::query(
        "UPDATE tasks SET memory_learning=$1 WHERE id=$2 AND generation=$3 AND memory_learning=''",
    )
    .bind(state)
    .bind(task)
    .bind(generation)
    .execute(&mut *tx)
    .await?;
    tx.commit().await?;
    Ok(())
}
