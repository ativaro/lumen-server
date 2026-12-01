//! taskexec: what the finished run of an approved flow plan or of a project leaves behind. An
//! ordinary routine run answers like any run: its answer is its result, and the person is told
//! only if the run tells her itself (`lumen_notification_send`), by her setting and her quiet time.
use crate::{
    access::RequestTransaction,
    api::ApiError,
    file_upload::Owner,
    notification_delivery::{self, Mode, Notice},
};
use jiff::Timestamp;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

/// The routine this run was started for, locked while its outcome is published; `None` when
/// it was changed or paused meanwhile.
pub(crate) async fn locked(
    tx: &mut RequestTransaction,
    task: &Value,
) -> Result<Option<Value>, ApiError> {
    let id: Option<Uuid> = task["routine_id"].as_str().and_then(|id| id.parse().ok());
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(r) FROM routines r WHERE id=$1 AND (enabled OR $2) AND revision=$3 FOR UPDATE")
        .bind(id).bind(task["manual_run"] == true).bind(task["routine_revision"].as_i64().map(|v| v as i32))
        .fetch_optional(tx.connection()).await?;
    Ok(row.map(|row| row.0))
}

/// The outputs of an approved flow plan, once per task; `true` when it asks for a notice.
async fn planned(
    tx: &mut RequestTransaction,
    task: &Value,
    plan: &Value,
    result: &str,
    changed: bool,
    owner: &Owner,
) -> Result<bool, ApiError> {
    let invalid = crate::api::invalid;
    let task_id: Uuid = task["id"]
        .as_str()
        .and_then(|id| id.parse().ok())
        .ok_or_else(invalid)?;
    let outputs: Vec<&str> = plan["outputs"]
        .as_array()
        .filter(|outputs| (1..=3).contains(&outputs.len()))
        .and_then(|outputs| outputs.iter().map(Value::as_str).collect())
        .ok_or_else(invalid)?;
    let known = outputs
        .iter()
        .all(|output| matches!(*output, "notify" | "note" | "task_draft"));
    if !known || !matches!(plan["condition"].as_str(), Some("always" | "changed")) {
        return Err(invalid());
    }
    // The receipt shares this transaction: a repeated completion changes nothing.
    let first =
        sqlx::query("INSERT INTO code_flow_receipts(task_id) VALUES($1) ON CONFLICT DO NOTHING")
            .bind(task_id)
            .execute(tx.connection())
            .await?
            .rows_affected()
            == 1;
    if !first || plan["condition"] == "changed" && !changed {
        return Ok(false);
    }
    for (index, action) in outputs.iter().enumerate() {
        if *action == "notify" {
            // The caller publishes the one routine notice, respecting quiet hours.
            continue;
        }
        let identity = Uuid::new_v5(
            &Uuid::NAMESPACE_URL,
            format!("lumen-code-flow:{task_id}:{index}").as_bytes(),
        );
        sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
            .bind(format!("memory-sync:{}", owner.key()))
            .execute(tx.connection())
            .await?;
        let body = if *action == "task_draft" {
            format!("# Aufgabenentwurf\n\n{result}")
        } else {
            result.to_owned()
        };
        let title: String = task["title"]
            .as_str()
            .unwrap_or("")
            .chars()
            .take(200)
            .collect();
        let row: Option<SqlJson<Value>> = sqlx::query_scalar("INSERT INTO documents(id,data_owner,author_id,kind,title,body,note_path,source_task) VALUES($1,$2::text::lumen_data_owner,lumen_uid(),'note',$3,$4,$5,$6) ON CONFLICT(id) DO NOTHING RETURNING jsonb_build_object('id',id,'kind',kind,'revision',revision)")
            .bind(identity).bind(owner.sql()).bind(title).bind(body)
            .bind(format!("Automationen/{identity}.md")).bind(task_id)
            .fetch_optional(tx.connection()).await?;
        if let Some(SqlJson(row)) = row {
            crate::notes::document_event(tx, owner, "document.changed", &row).await?;
        }
    }
    Ok(outputs.contains(&"notify"))
}

/// After the task is completed: an approved flow plan decides what its result becomes; a project
/// run tells the person when its result changed, outside quiet hours, and an unchanged repeat goes
/// out of sight. An ordinary routine run and a woken turn do nothing here.
pub(crate) async fn finish(
    tx: &mut RequestTransaction,
    task: &Value,
    routine: &Value,
    result: &str,
    owner: &Owner,
) -> Result<(), ApiError> {
    let plan = Some(&routine["code_plan"])
        .filter(|plan| plan.as_object().is_some_and(|plan| !plan.is_empty()));
    if plan.is_none() && routine["project_item_id"].is_null() {
        return Ok(());
    }
    let invalid = crate::api::invalid;
    let id: Uuid = routine["id"]
        .as_str()
        .and_then(|id| id.parse().ok())
        .ok_or_else(invalid)?;
    let task_id: Uuid = task["id"]
        .as_str()
        .and_then(|id| id.parse().ok())
        .ok_or_else(invalid)?;
    let fingerprint: String = Sha256::digest(result.as_bytes())
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect();
    let now = Timestamp::now();
    let changed = routine["last_fingerprint"] != fingerprint.as_str();
    let mut notify = changed;
    if let Some(plan) = plan {
        tx.originate(&task["engine_trace"]["automation_origin"])?;
        let outcome = planned(tx, task, plan, result, changed, owner).await;
        tx.unoriginated();
        notify = outcome?;
        if !notify {
            sqlx::query("UPDATE routines SET last_fingerprint=$1 WHERE id=$2")
                .bind(&fingerprint)
                .bind(id)
                .execute(tx.connection())
                .await?;
            return Ok(());
        }
    }
    if !notify {
        // The same report as last time needs no second card.
        sqlx::query("UPDATE tasks SET dismissed=true WHERE id=$1")
            .bind(task_id)
            .execute(tx.connection())
            .await?;
        return Ok(());
    }
    sqlx::query("UPDATE routines SET last_fingerprint=$1 WHERE id=$2")
        .bind(&fingerprint)
        .bind(id)
        .execute(tx.connection())
        .await?;
    let title: String = task["title"]
        .as_str()
        .unwrap_or("")
        .chars()
        .take(300)
        .collect();
    let body: String = result.chars().take(2000).collect();
    let visible = crate::notification_delivery::after_quiet(tx, now)
        .await?
        .unwrap_or(now);
    let mut prefs = notification_delivery::settings(tx).await?;
    let notice = notification_delivery::publish_in(
        tx,
        Notice {
            task_id: Some(task_id),
            title: &title,
            body: &body,
            kind: "suggestion",
            key: &format!("routine:{id}"),
            origin: json!({}),
            attention: true,
            proactive: true,
            visible,
        },
        &prefs,
        owner,
    )
    .await?;
    if !prefs.modes.contains_key("suggestion") {
        let selected: Option<(bool, bool)> = sqlx::query_as("SELECT proactive_push,delivery!='{}'::jsonb FROM notification_preferences WHERE user_id=lumen_uid()")
            .fetch_optional(tx.connection()).await?;
        let (push, configured) = selected.unwrap_or((false, false));
        sqlx::query("UPDATE notifications SET push_pending=$2,push_after=visible_after,push_mode='immediate' WHERE id=$1 AND NOT read AND NOT resolved AND NOT archived")
            .bind(notice).bind(push).execute(tx.connection()).await?;
        if push && configured {
            prefs.modes.insert("suggestion".into(), Mode::Immediate);
            notification_delivery::schedule(tx, notice, "suggestion", visible, &prefs).await?;
        }
    }
    Ok(())
}
