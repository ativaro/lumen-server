//! Private learner snapshots are derived from the stored task, never from model identity fields.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    file_upload::Owner,
};
use axum::http::StatusCode;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use std::io::{Read, Write};
use uuid::Uuid;

fn changed() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Die Lernfreigabe oder eine verwendete Quelle wurde geändert.",
    )
}
fn hash(text: &str) -> String {
    Sha256::digest(text.as_bytes())
        .iter()
        .map(|v| format!("{v:02x}"))
        .collect()
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Source {
    id: Uuid,
    revision: i64,
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Previous {
    id: Uuid,
    digest: String,
}
#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Proof {
    settings: Value,
    device_revision: Option<i64>,
    sources: Vec<Source>,
    previous: Option<Previous>,
    prompt_digest: String,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    parent: i32,
    task: Uuid,
    generation: i32,
    device: Option<Uuid>,
    operation: String,
    arguments: Value,
}
async fn load(db: &Database, input: &Input) -> Result<(RequestTransaction, Value), ApiError> {
    if input.generation < 1 {
        return Err(invalid());
    }
    let mut tx = db.task_context(input.task).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("memory-learning:{}", input.task))
        .execute(tx.connection())
        .await?;
    let row:SqlJson<Value>=sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1 AND actor_id=lumen_uid() AND generation=$2 AND tool_device_id IS NOT DISTINCT FROM $3 AND state='completed' AND NOT dismissed FOR SHARE")
        .bind(input.task).bind(input.generation).bind(input.device).fetch_optional(tx.connection()).await?.ok_or_else(changed)?;
    let task = row.0;
    if crate::photo_publish::owner(&task)? != Owner(tx.session.id, None) {
        return Err(changed());
    }
    Ok((tx, task))
}
async fn device(
    tx: &mut RequestTransaction,
    task: Uuid,
    expected: Option<i64>,
) -> Result<Option<i64>, ApiError> {
    let Some(device) = tx.task_device(task).await? else {
        return if expected.is_some() {
            Err(changed())
        } else {
            Ok(None)
        };
    };
    let id: Uuid = device["id"]
        .as_str()
        .ok_or_else(invalid)?
        .parse()
        .map_err(|_| invalid())?;
    for area in ["tasks", "memory"] {
        let sql = if device["kind"] == "mobile" {
            "SELECT lumen_lock_mobile($1,$2)"
        } else {
            "SELECT lumen_lock_desktop_device($1,$2)"
        };
        sqlx::query(sql)
            .bind(id)
            .bind(area)
            .execute(tx.connection())
            .await
            .map_err(|e| {
                crate::task_read::policy(e, "Die Lernfreigabe des Geräts wurde geändert.")
            })?;
    }
    let revision = device["revision"].as_i64().ok_or_else(invalid)?;
    if expected.is_some_and(|old| old != revision) {
        return Err(changed());
    }
    Ok(Some(revision))
}
fn candidates(rows: &[Value]) -> Vec<Value> {
    rows.iter().map(|r|json!({"path":r["id"],"title":r["title"],"text":r["body"].as_str().unwrap_or("").chars().take(1600).collect::<String>(),"memory":r["memory_meta"]})).collect()
}

async fn prepare(db: &Database, input: &Input) -> Result<Value, ApiError> {
    if input.arguments != json!({}) {
        return Err(invalid());
    }
    let (mut tx, task) = load(db, input).await?;
    let prompt = task["prompt"].as_str().ok_or_else(invalid)?;
    if !matches!(task["kind"].as_str(), Some("assistant" | "memory_learning"))
        || !task["routine_id"].is_null()
        || crate::task_read::lumens_text(&mut tx, input.task).await?
        || prompt
            .trim_matches(lumen_memory::unicode::whitespace)
            .is_empty()
        || prompt.chars().count() > 6000
    {
        return Ok(Value::Null);
    }
    let settings = crate::memory_preferences::load(&mut tx).await?;
    let receipt = task["kind"] == "memory_learning";
    let checkpoint: Value = if receipt {
        serde_json::from_str(task["checkpoint"].as_str().unwrap_or("{}")).map_err(|_| invalid())?
    } else {
        json!({})
    };
    if settings["enabled"] != true
        || settings["learn"] != true
        || receipt && settings["revision"] != checkpoint["memory_preferences_revision"]
    {
        return Ok(Value::Null);
    }
    let revision = match device(
        &mut tx,
        input.task,
        checkpoint["memory_device_revision"].as_i64(),
    )
    .await
    {
        Ok(value) => value,
        Err(error)
            if matches!(
                error.0,
                StatusCode::UNAUTHORIZED | StatusCode::FORBIDDEN | StatusCode::CONFLICT
            ) =>
        {
            return Ok(Value::Null);
        }
        Err(error) => return Err(error),
    };
    // `updated` is the start of the pass: the clock gives one up five minutes after it (`worker::clock::recover`).
    let id:Option<Uuid>=sqlx::query_scalar("UPDATE tasks SET memory_learning='running',updated=now() WHERE id=$1 AND generation=$2 AND state='completed' AND memory_learning='' RETURNING id")
        .bind(input.task).bind(input.generation).fetch_optional(tx.connection()).await?;
    if id.is_none() {
        return Ok(Value::Null);
    }
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'body',body,'revision',revision,'memory_meta',memory_meta) FROM documents WHERE kind='memory' AND confirmed AND NOT deleted ORDER BY updated DESC LIMIT 40")
        .fetch_all(tx.connection()).await?;
    // A guide is written in the run that did the work (`memory_tool`); this pass neither writes nor changes one.
    let rows: Vec<_> = rows
        .into_iter()
        .map(|r| r.0)
        .filter(|r| r["memory_meta"]["kind"] != "solution")
        .collect();
    let previous = if receipt {
        None
    } else {
        let mut history = crate::task_api::history_values(&mut tx, input.task, db.origin()).await?;
        history.pop();
        history.pop().filter(|row| {
            row["state"] == "completed"
                && row["result"]
                    .as_str()
                    .is_some_and(|r| !r.is_empty() && r.chars().count() <= 8000)
        })
    };
    let context = previous
        .as_ref()
        .map(|r| json!({"id":r["id"],"answer":r["result"]}))
        .unwrap_or_else(|| {
            checkpoint
                .get("previous_answer")
                .cloned()
                .unwrap_or_else(|| json!({}))
        });
    let proof = Proof {
        settings,
        device_revision: revision,
        sources: rows
            .iter()
            .map(|r| {
                Ok(Source {
                    id: r["id"]
                        .as_str()
                        .ok_or_else(invalid)?
                        .parse()
                        .map_err(|_| invalid())?,
                    revision: r["revision"].as_i64().ok_or_else(invalid)?,
                })
            })
            .collect::<Result<_, ApiError>>()?,
        previous: previous
            .map(|r| {
                Ok::<Previous, ApiError>(Previous {
                    id: r["id"]
                        .as_str()
                        .ok_or_else(invalid)?
                        .parse()
                        .map_err(|_| invalid())?,
                    digest: hash(r["result"].as_str().ok_or_else(invalid)?),
                })
            })
            .transpose()?,
        prompt_digest: hash(prompt),
    };
    if let Some(previous) = &proof.previous {
        crate::memory_sources::validate(&mut tx, &task, json!([previous.id])).await?;
    }
    let result = json!({"proof":proof,"candidates":candidates(&rows),"context":context});
    tx.commit().await?;
    Ok(result)
}

async fn verify(tx: &mut RequestTransaction, task: &Value, proof: &Proof) -> Result<(), ApiError> {
    let task_id: Uuid = task["id"]
        .as_str()
        .ok_or_else(invalid)?
        .parse()
        .map_err(|_| invalid())?;
    if proof.sources.len() > 40
        || proof
            .sources
            .iter()
            .map(|s| s.id)
            .collect::<std::collections::BTreeSet<_>>()
            .len()
            != proof.sources.len()
        || proof.settings["enabled"] != true
        || proof.settings["learn"] != true
        || !matches!(task["kind"].as_str(), Some("assistant" | "memory_learning"))
        || !task["routine_id"].is_null()
        || crate::task_read::lumens_text(tx, task_id).await?
        || proof.prompt_digest != hash(task["prompt"].as_str().ok_or_else(invalid)?)
        || task["memory_learning"] != "running"
    {
        return Err(changed());
    }
    if crate::memory_preferences::load(tx).await? != proof.settings {
        return Err(changed());
    }
    if device(tx, task_id, proof.device_revision).await? != proof.device_revision {
        return Err(changed());
    }
    for source in &proof.sources {
        let exists:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM documents WHERE id=$1 AND revision=$2 AND kind='memory' AND confirmed AND NOT deleted)").bind(source.id).bind(source.revision).fetch_one(tx.connection()).await?;
        if !exists {
            return Err(changed());
        }
    }
    if let Some(previous) = &proof.previous {
        let text: Option<String> = sqlx::query_scalar(
            "SELECT result FROM tasks WHERE id=$1 AND state='completed' AND NOT dismissed",
        )
        .bind(previous.id)
        .fetch_optional(tx.connection())
        .await?
        .flatten();
        if text.is_none_or(|text| hash(&text) != previous.digest) {
            return Err(changed());
        }
        crate::memory_sources::validate(tx, task, json!([previous.id])).await?;
    }
    Ok(())
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Submission {
    proof: Proof,
    items: Value,
}

async fn store(
    tx: &mut RequestTransaction,
    input: &Input,
    task: &Value,
) -> Result<Value, ApiError> {
    let submission: Submission =
        serde_json::from_value(input.arguments.clone()).map_err(|_| invalid())?;
    crate::memory_retrieval::lock_preferences(tx).await?;
    verify(tx, task, &submission.proof).await?;
    let ids: Vec<_> = submission
        .proof
        .sources
        .iter()
        .map(|source| source.id)
        .collect();
    let owners = sqlx::query("SELECT DISTINCT (data_owner).user_id AS owner,(data_owner).project_id AS project FROM documents WHERE id=ANY($1)")
        .bind(&ids).fetch_all(tx.connection()).await?;
    let mut boundaries = std::collections::BTreeMap::new();
    let personal = Owner(tx.session.id, None);
    boundaries.insert(personal.key(), personal.sql());
    for row in owners {
        let owner = Owner::row(&row)?;
        boundaries.insert(owner.key(), owner.sql());
    }
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("proposal-task:{}", input.task))
        .execute(tx.connection())
        .await?;
    for (key, owner) in boundaries {
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(format!("memory-sync:{key}"))
            .execute(tx.connection())
            .await?;
        sqlx::query("SELECT lumen_lock_data_owner($1::text::lumen_data_owner,false)")
            .bind(owner)
            .execute(tx.connection())
            .await?;
    }
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'title',title,'body',body,'revision',revision,'memory_meta',memory_meta) FROM documents WHERE id=ANY($1) AND kind='memory' AND confirmed AND NOT deleted ORDER BY array_position($1,id) FOR SHARE")
        .bind(&ids).fetch_all(tx.connection()).await?;
    let rows: Vec<_> = rows.into_iter().map(|row| row.0).collect();
    verify(tx, task, &submission.proof).await?;
    let previous = if let Some(previous) = &submission.proof.previous {
        let answer: String = sqlx::query_scalar("SELECT result FROM tasks WHERE id=$1 AND state='completed' AND NOT dismissed FOR SHARE")
            .bind(previous.id).fetch_one(tx.connection()).await?;
        if hash(&answer) != previous.digest {
            return Err(changed());
        }
        json!({"id":previous.id,"answer":answer})
    } else if task["kind"] == "memory_learning" {
        let checkpoint: Value = serde_json::from_str(task["checkpoint"].as_str().unwrap_or("{}"))
            .map_err(|_| invalid())?;
        checkpoint
            .get("previous_answer")
            .cloned()
            .unwrap_or_else(|| json!({}))
    } else {
        json!({})
    };
    let items = crate::learning_session::accepted(
        json!({"user_message":task["prompt"],"existing":candidates(&rows),"previous_answer":previous}),
        submission.items,
    )?;
    let mut pending = 0;
    for item in items {
        if item["scope"] != "global" {
            continue;
        }
        let old = rows.iter().position(|row| row["id"] == item["path"]);
        if item["path"] != ""
            && old.is_none_or(|index| rows[index]["memory_meta"]["automatic"] != true)
        {
            continue;
        }
        if item["path"] == ""
            && rows
                .iter()
                .any(|row| row["title"] == item["title"] || row["body"] == item["text"])
        {
            continue;
        }
        // The ordinary run may already have proposed this statement. Under the shared
        // proposal-task lock, skip just that item, keeping the original preview intact.
        let proposed: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM proposals
             WHERE task_id=$1 AND operation='remember' AND state='pending' AND expires>now()
               AND (before->>'kind' IS NULL OR before->>'kind'='memory')
               AND coalesce(memory_meta->>'kind',before->>'memory_kind','fact')<>'solution'
               AND (document_id::text=$2 OR lower(btrim(title))=lower(btrim($3))
                    OR lower(btrim(body)) IN (lower(btrim($4)),lower(btrim($5)))))",
        )
        .bind(input.task)
        .bind(item["path"].as_str())
        .bind(item["title"].as_str())
        .bind(item["text"].as_str())
        .bind(item["evidence"].as_str())
        .fetch_one(tx.connection())
        .await?;
        if proposed {
            continue;
        }
        let digests = ["title", "text", "evidence"]
            .map(|key| lumen_memory::fingerprint(item[key].as_str().unwrap_or("")));
        let forgotten: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM memory_forgotten WHERE digest=ANY($1))",
        )
        .bind(digests.as_slice())
        .fetch_one(tx.connection())
        .await?;
        if forgotten {
            continue;
        }
        crate::memory_proposals::create(
            tx,
            input.task,
            crate::memory_proposals::Proposal {
                operation: "remember".into(),
                title: item["title"].as_str().ok_or_else(invalid)?.into(),
                body: item["text"].as_str().ok_or_else(invalid)?.into(),
                document_id: old
                    .map(|index| {
                        rows[index]["id"]
                            .as_str()
                            .ok_or_else(invalid)?
                            .parse()
                            .map_err(|_| invalid())
                    })
                    .transpose()?,
                document_revision: old
                    .map_or(0, |index| rows[index]["revision"].as_i64().unwrap_or(0)),
                memory_meta: Some(crate::memory_sync::Metadata {
                    kind: item["kind"].as_str().ok_or_else(invalid)?.into(),
                    evidence: item["evidence"].as_str().ok_or_else(invalid)?.into(),
                    automatic: true,
                    correction: item["correction"] == true,
                    source: format!("Lumen conversation {}", input.task),
                    ..Default::default()
                }),
                reason: String::new(),
                manual_review: false,
                related_notes: Vec::new(),
            },
        )
        .await?;
        pending += 1;
    }
    sqlx::query("UPDATE tasks SET memory_learning='completed' WHERE id=$1 AND generation=$2 AND memory_learning='running'")
        .bind(input.task).bind(input.generation).execute(tx.connection()).await?;
    Ok(json!({"saved":0,"pending":pending}))
}

async fn execute(db: &Database, input: &Input) -> Result<Value, ApiError> {
    if input.operation == "finish" {
        let state = input
            .arguments
            .as_str()
            .filter(|s| matches!(*s, "completed" | "failed"))
            .ok_or_else(invalid)?;
        db.settle_learning(input.task, input.generation, state)
            .await?;
        return Ok(json!({"ok":true}));
    }
    if input.operation == "prepare" {
        return prepare(db, input).await;
    }
    let (mut tx, task) = load(db, input).await?;
    let result = match input.operation.as_str() {
        "store" => store(&mut tx, input, &task).await?,
        "check" => {
            let proof: Proof =
                serde_json::from_value(input.arguments.clone()).map_err(|_| invalid())?;
            verify(&mut tx, &task, &proof).await?;
            json!({"active":true})
        }
        _ => return Err(invalid()),
    };
    tx.commit().await?;
    Ok(result)
}

/// taskexec: the same operations for the worker's in-process learning pass.
pub(crate) async fn operate(
    db: &Database,
    task: Uuid,
    generation: i32,
    device: Option<Uuid>,
    operation: &str,
    arguments: Value,
) -> Result<Value, ApiError> {
    let input = Input {
        parent: 0,
        task,
        generation,
        device,
        operation: operation.to_owned(),
        arguments,
    };
    execute(db, &input).await
}

pub async fn run() -> Result<(), Box<dyn std::error::Error>> {
    rustix::process::set_parent_process_death_signal(Some(rustix::process::Signal::KILL))?;
    let mut raw = Vec::new();
    std::io::stdin()
        .take(1024 * 1024 + 1)
        .read_to_end(&mut raw)?;
    let result = async {
        if raw.len() > 1024 * 1024 {
            return Err(invalid());
        }
        let input: Input = serde_json::from_slice(&raw).map_err(|_| invalid())?;
        if rustix::process::getppid().map(|p| p.as_raw_nonzero().get()) != Some(input.parent) {
            return Err(invalid());
        }
        let db = Database::connect(
            &std::env::var("LUMEN_DATABASE_URL").map_err(|_| invalid())?,
            &std::env::var("LUMEN_ORIGIN").map_err(|_| invalid())?,
        )
        .await?;
        let result = execute(&db, &input).await;
        db.close().await;
        result
    }
    .await;
    let value = match result {
        Ok(value) => json!({"result":value}),
        Err(error) => json!({"status":error.0.as_u16(),"detail":error.1}),
    };
    std::io::stdout().write_all(&serde_json::to_vec(&value)?)?;
    Ok(())
}
