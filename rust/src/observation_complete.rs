//! A source-bound observation commits its result, findings and notification together.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    automation_policy as policy,
};
use axum::http::StatusCode;
use jiff::Timestamp;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json;
use std::collections::{BTreeMap, HashMap};
use uuid::Uuid;

const RESULT: &str =
    "Prüfung abgeschlossen. Aktuelle Ergebnisse stehen in Lumen Heute und beim beobachteten Thema.";
fn ended() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Die Beobachtung wurde geändert, beendet oder ist nicht mehr freigegeben.",
    )
}
fn digest(text: &str) -> String {
    Sha256::digest(text.as_bytes())
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect()
}
fn completed(task: &Value, hash: &str) -> Result<bool, ApiError> {
    if task["state"] == "completed" {
        return if task["engine_trace"]["observation_result_sha256"] == hash {
            Ok(true)
        } else {
            Err(ended())
        };
    }
    if task["state"] != "running" || task["lease_current"] != true {
        return Err(ended());
    }
    Ok(false)
}

pub(crate) async fn complete(
    db: &Database,
    id: Uuid,
    generation: i32,
    raw: &str,
) -> Result<Value, ApiError> {
    let received = Timestamp::now();
    let seed = db
        .observation_completion_seed(id, generation)
        .await?
        .ok_or_else(ended)?;
    let hash = digest(raw);
    if completed(&seed["task"], &hash)? {
        return Ok(json!({"completed":true}));
    }
    let routine = &seed["routine"];
    if routine["enabled"] != true || routine["revision"] != seed["task"]["routine_revision"] {
        return Err(ended());
    }
    let (snapshot, context, _, references) =
        crate::project_watch::capture_context(db, &seed["task"], routine).await?;
    if snapshot != seed["task"]["watch_snapshot"] {
        return Err(ended());
    }
    let evaluation = crate::observation_result::verify(raw, &context["sources"], received)?;
    let _publication = crate::routine_jobs::PUBLICATIONS.lock().await;
    let _gate = db.routine_gate().await?;
    let actor = policy::id(&seed["task"], "actor_id")?;
    let mut tx = db.mcp_actor(actor).await?;
    let project = routine["project_id"]
        .as_str()
        .map(|s| s.parse::<Uuid>().map_err(|_| invalid()))
        .transpose()?;
    crate::project_watch::validate_snapshot(db, &mut tx, project, routine, &snapshot).await?;
    crate::mail_watch::validate_references(&mut tx, &references).await?;
    let current:Option<Json<Value>>=sqlx::query_scalar("SELECT to_jsonb(r) FROM routines r WHERE id=$1 AND user_id=$2 AND enabled AND revision=$3 FOR UPDATE")
        .bind(policy::id(routine,"id")?).bind(actor).bind(routine["revision"].as_i64().ok_or_else(invalid)?).fetch_optional(tx.connection()).await?;
    let current = current.ok_or_else(ended)?.0;
    let task:Option<Json<Value>>=sqlx::query_scalar("SELECT to_jsonb(t)||jsonb_build_object('lease_current',lease_until>clock_timestamp()) FROM tasks t WHERE id=$1 AND actor_id=$2 AND generation=$3 FOR UPDATE")
        .bind(id).bind(actor).bind(generation).fetch_optional(tx.connection()).await?;
    let task = task.ok_or_else(ended)?.0;
    if completed(&task, &hash)? {
        return Ok(json!({"completed":true}));
    }
    if task["routine_revision"] != current["revision"] || task["watch_snapshot"] != snapshot {
        return Err(ended());
    }
    crate::task_control::original(db, &mut tx, id, &task, db.origin(), true).await?;
    tx.inherit_observation_origin(id, generation).await?;
    let owner = crate::photo_publish::owner(&task)?;
    let preparations = preparations(&mut tx, id).await?;
    let notify = findings(&mut tx, &task, &evaluation).await?
        || preparations.iter().any(|p| p["created"] == true);
    let mut next = current.clone();
    if next["next_review_at"].is_null() {
        next["next_review_at"] = evaluation["next_review_at"].clone();
    }
    let now = Timestamp::now();
    let next_run = crate::routine_clock::next(&next, now)?.ok_or_else(invalid)?;
    let next_run = crate::notification_delivery::after_quiet(&mut tx, next_run)
        .await?
        .unwrap_or(next_run);
    sqlx::query("UPDATE routines SET next_review_at=$2::text::timestamptz,next_run=$3::text::timestamptz WHERE id=$1")
        .bind(policy::id(&current,"id")?).bind(next["next_review_at"].as_str()).bind(next_run.to_string()).execute(tx.connection()).await?;
    let artifact = crate::photo_publish::text_result(db, &mut tx, &task, RESULT).await?;
    let progress = progress(&evaluation, &preparations)?;
    let changed=sqlx::query("UPDATE tasks SET state='completed',result=$4,artifact_id=$5,dismissed=$6,updated=now(),revision=revision+1,engine_trace=coalesce(engine_trace,'{}')||$7 WHERE id=$1 AND actor_id=$2 AND generation=$3 AND state='running' AND lease_until>clock_timestamp()")
        .bind(id).bind(actor).bind(generation).bind(RESULT).bind(artifact).bind(!notify).bind(Json(json!({"watch_progress":progress,"observation_result_sha256":hash}))).execute(tx.connection()).await?;
    if changed.rows_affected() != 1 {
        return Err(ended());
    }
    sqlx::query("UPDATE notifications SET resolved=true,attention=false,push_pending=false,updated=clock_timestamp() WHERE user_id=$1 AND source_key LIKE $2 AND NOT resolved")
        .bind(actor).bind(format!("watch-problem:{}:%",policy::id(&current,"id")?)).execute(tx.connection()).await?;
    notification(&mut tx, &task, &current, &evaluation, notify, now).await?;
    if notify {
        sqlx::query("UPDATE routines SET last_fingerprint=$2 WHERE id=$1")
            .bind(policy::id(&current, "id")?)
            .bind(digest(RESULT))
            .execute(tx.connection())
            .await?;
    }
    crate::drive_edit::event(&mut tx, &owner, "task.completed", json!({"id":id})).await?;
    tx.commit().await?;
    Ok(json!({"completed":true}))
}

async fn findings(
    tx: &mut RequestTransaction,
    task: &Value,
    evaluation: &Value,
) -> Result<bool, ApiError> {
    let id = policy::id(task, "routine_id")?;
    let items = evaluation["findings"].as_array().ok_or_else(invalid)?;
    let keys = items
        .iter()
        .map(|f| f["key"].as_str().map(str::to_owned).ok_or_else(invalid))
        .collect::<Result<Vec<_>, _>>()?;
    let old:Vec<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('key',key,'active',active,'feedback',feedback) FROM routine_findings WHERE routine_id=$1 AND (active OR key=ANY($2)) FOR UPDATE")
        .bind(id).bind(&keys).fetch_all(tx.connection()).await?;
    let old: HashMap<_, _> = old
        .into_iter()
        .map(|v| (v.0["key"].as_str().unwrap_or_default().to_owned(), v.0))
        .collect();
    let mut changed = false;
    let owner = crate::photo_publish::owner(task)?;
    for item in items {
        let key = item["key"].as_str().ok_or_else(invalid)?;
        changed |= old
            .get(key)
            .is_none_or(|p| p["active"] == false && p["feedback"] == "open");
        sqlx::query("INSERT INTO routine_findings(routine_id,data_owner,key,title,detail,due,evidence,next_step,task_id) VALUES($1,$2::text::lumen_data_owner,$3,$4,$5,$6::text::timestamptz,$7,$8,$9) ON CONFLICT(routine_id,key) DO UPDATE SET title=excluded.title,detail=excluded.detail,due=excluded.due,evidence=excluded.evidence,next_step=excluded.next_step,task_id=excluded.task_id,active=true,updated=now(),revision=routine_findings.revision+1")
            .bind(id).bind(owner.sql()).bind(key).bind(item["title"].as_str().ok_or_else(invalid)?).bind(item["detail"].as_str().ok_or_else(invalid)?).bind(item["due"].as_str()).bind(Json(&item["evidence"])).bind(item["next_step"].as_str().ok_or_else(invalid)?).bind(policy::id(task,"id")?).execute(tx.connection()).await?;
    }
    sqlx::query(
        "UPDATE routine_findings SET active=false WHERE routine_id=$1 AND NOT(key=ANY($2))",
    )
    .bind(id)
    .bind(keys)
    .execute(tx.connection())
    .await?;
    Ok(changed)
}

pub(crate) async fn preparations(
    tx: &mut RequestTransaction,
    task: Uuid,
) -> Result<Vec<Value>, ApiError> {
    let calls:Vec<(String,Json<Value>)>=sqlx::query_as("SELECT name,result FROM assistant_tool_calls WHERE task_id=$1 AND state='completed' AND name IN ('lumen_notes_create','lumen_inbox_draft') ORDER BY created,id")
        .bind(task).fetch_all(tx.connection()).await?;
    let mut entries = BTreeMap::new();
    for (name, result) in calls {
        if let Some(id) = result.0["id"].as_str().and_then(|v| v.parse::<Uuid>().ok()) {
            entries.insert((name, id), result.0["created"] == true);
        }
    }
    let ids = entries.keys().map(|(_, id)| *id).collect::<Vec<_>>();
    let notes: Vec<Uuid> = sqlx::query_scalar(
        "SELECT id FROM documents WHERE id=ANY($1) AND NOT deleted AND ai_allowed",
    )
    .bind(&ids)
    .fetch_all(tx.connection())
    .await?;
    let drafts: Vec<Uuid> =
        sqlx::query_scalar("SELECT id FROM mail_drafts WHERE id=ANY($1) AND state='pending'")
            .bind(&ids)
            .fetch_all(tx.connection())
            .await?;
    Ok(entries.into_iter().filter(|((name,id),_)|if name=="lumen_notes_create"{notes.contains(id)}else{drafts.contains(id)})
        .map(|((name,id),created)|json!({"kind":if name=="lumen_notes_create"{"note"}else{"inbox_draft"},"id":id,"created":created})).collect())
}
fn progress(evaluation: &Value, preparations: &[Value]) -> Result<String, ApiError> {
    let mut state = Vec::new();
    for f in evaluation["findings"].as_array().ok_or_else(invalid)? {
        let mut refs = f["evidence"]
            .as_array()
            .ok_or_else(invalid)?
            .iter()
            .map(|e| json!([e["id"], e["revision"]]))
            .collect::<Vec<_>>();
        refs.sort_by_key(Value::to_string);
        let due = f["due"]
            .as_str()
            .map(|s| s.replace('T', " ").replace('Z', "+00:00"))
            .unwrap_or_else(|| "None".into());
        state.push(json!([f["key"], due, refs]));
    }
    state.sort_by(|a, b| a[0].as_str().cmp(&b[0].as_str()));
    let mut effects = preparations
        .iter()
        .filter(|p| p["created"] == true)
        .map(|p| p["id"].clone())
        .collect::<Vec<_>>();
    effects.sort_by_key(Value::to_string);
    Ok(digest(&crate::file_upload::python_ascii(
        &crate::file_upload::python_json(&json!([state, effects])),
    )))
}
async fn notification(
    tx: &mut RequestTransaction,
    task: &Value,
    routine: &Value,
    evaluation: &Value,
    notify: bool,
    now: Timestamp,
) -> Result<(), ApiError> {
    use crate::notification_delivery::{self, Mode, Notice};
    let findings = evaluation["findings"].as_array().ok_or_else(invalid)?;
    let title = if findings.len() == 1 {
        findings[0]["title"].as_str()
    } else {
        task["title"].as_str()
    }
    .ok_or_else(invalid)?
    .chars()
    .take(300)
    .collect::<String>();
    let text = findings
        .iter()
        .map(|f| {
            format!(
                "{}\n{}",
                f["title"].as_str().unwrap_or_default(),
                f["detail"].as_str().unwrap_or_default()
            )
        })
        .collect::<Vec<_>>()
        .join("\n\n");
    let body = if text.is_empty() { RESULT } else { &text }
        .chars()
        .take(2000)
        .collect::<String>();
    let key = format!("routine:{}", policy::id(routine, "id")?);
    let id = policy::id(task, "id")?;
    let actor = tx.session.id;
    if !notify {
        if findings.is_empty() {
            sqlx::query("UPDATE notifications SET resolved=true,attention=false,push_pending=false,updated=clock_timestamp() WHERE user_id=$1 AND source_key=$2 AND NOT resolved").bind(actor).bind(key).execute(tx.connection()).await?;
        } else {
            sqlx::query("UPDATE notifications SET title=$3,body=$4,task_id=$5,updated=clock_timestamp() WHERE user_id=$1 AND source_key=$2").bind(actor).bind(key).bind(title).bind(body).bind(id).execute(tx.connection()).await?;
        }
        return Ok(());
    }
    let visible = crate::notification_delivery::after_quiet(tx, now)
        .await?
        .unwrap_or(now);
    let mut prefs = notification_delivery::settings(tx).await?;
    let notice = notification_delivery::publish(
        tx,
        Notice {
            task_id: Some(id),
            title: &title,
            body: &body,
            kind: "suggestion",
            key: &key,
            origin: json!({}),
            attention: true,
            proactive: true,
            visible,
        },
        &prefs,
    )
    .await?;
    if !prefs.modes.contains_key("suggestion") {
        let selected:Option<(bool,bool)>=sqlx::query_as("SELECT proactive_push,delivery!='{}'::jsonb FROM notification_preferences WHERE user_id=$1").bind(actor).fetch_optional(tx.connection()).await?;
        let (push, configured) = selected.unwrap_or((false, false));
        sqlx::query("UPDATE notifications SET push_pending=$2,push_after=visible_after,push_mode='immediate' WHERE id=$1 AND NOT read AND NOT resolved AND NOT archived").bind(notice).bind(push).execute(tx.connection()).await?;
        if push && configured {
            prefs.modes.insert("suggestion".into(), Mode::Immediate);
            notification_delivery::schedule(tx, notice, "suggestion", visible, &prefs).await?;
        }
    }
    Ok(())
}

pub(crate) async fn fail(
    db: &Database,
    id: Uuid,
    generation: i32,
    message: &str,
) -> Result<Value, ApiError> {
    if message.chars().count() > 300 || message.contains('\0') {
        return Err(invalid());
    }
    let _publication = crate::routine_jobs::PUBLICATIONS.lock().await;
    let _gate = db.routine_gate().await?;
    if let Some(failed) = db
        .fail_inactive_observation(id, generation, message)
        .await?
    {
        return Ok(json!({"failed":failed}));
    }
    let mut tx = db.task_context(id).await?;
    let value:Option<Json<Value>>=sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1 AND actor_id=lumen_uid() AND generation=$2 AND kind='assistant' AND target='server' AND jsonb_typeof(watch_snapshot)='object' AND watch_snapshot!='{}'::jsonb FOR UPDATE")
        .bind(id).bind(generation).fetch_optional(tx.connection()).await?;
    let Some(Json(task)) = value else {
        return Ok(json!({"failed":false}));
    };
    if task["state"] == "failed" {
        return Ok(json!({"failed":true}));
    }
    if task["state"] != "running" {
        return Ok(json!({"failed":false}));
    }
    tx.inherit_observation_origin(id, generation).await?;
    sqlx::query("UPDATE tasks SET state='failed',error=$2,updated=now() WHERE id=$1")
        .bind(id)
        .bind(message)
        .execute(tx.connection())
        .await?;
    if let Some(routine) = task["routine_id"].as_str() {
        let occurrence = task["idempotency_key"]
            .as_str()
            .ok_or_else(invalid)?
            .split(":retry:")
            .next()
            .ok_or_else(invalid)?;
        let key = format!("watch-problem:{routine}:{}", digest(occurrence));
        let previous: Option<(i64, String)> = sqlx::query_as(
            "SELECT id,body FROM notifications WHERE user_id=$1 AND source_key=$2 FOR UPDATE",
        )
        .bind(tx.session.id)
        .bind(&key)
        .fetch_optional(tx.connection())
        .await?;
        let reference = json!({"kind":"task","id":id});
        if let Some((notice, _)) = previous.filter(|(_, body)| body == message) {
            sqlx::query("UPDATE notifications SET task_id=$2,origin=$3 WHERE id=$1")
                .bind(notice)
                .bind(id)
                .bind(Json(reference))
                .execute(tx.connection())
                .await?;
        } else {
            use crate::notification_delivery::{self, Notice};
            let prefs = notification_delivery::settings(&mut tx).await?;
            notification_delivery::publish(
                &mut tx,
                Notice {
                    task_id: Some(id),
                    title: "Lumen konnte das Thema nicht prüfen",
                    body: message,
                    kind: "problem",
                    key: &key,
                    origin: reference,
                    attention: true,
                    proactive: false,
                    visible: Timestamp::now(),
                },
                &prefs,
            )
            .await?;
        }
    }
    crate::drive_edit::event(
        &mut tx,
        &crate::photo_publish::owner(&task)?,
        "task.changed",
        json!({"id":id}),
    )
    .await?;
    tx.commit().await?;
    Ok(json!({"failed":true}))
}
