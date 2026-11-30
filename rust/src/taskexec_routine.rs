//! taskexec: what a finished routine run leaves behind. The model only reports; which
//! findings are new, whether the user is told and when (quiet hours) is decided here, in the
//! same transaction that completes the task.
use crate::{
    access::RequestTransaction,
    api::ApiError,
    file_upload::Owner,
    notification_delivery::{self, Mode, Notice},
    taskexec_engine::Failure,
};
use jiff::Timestamp;
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use std::collections::{BTreeSet, HashMap};
use uuid::Uuid;

const INVALID: &str = "Die proaktive Prüfung hat kein gültiges Ergebnis geliefert. Es wurde keine Meldung verschickt.";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Finding {
    key: String,
    title: String,
    detail: String,
    #[serde(default)]
    due: Option<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Evaluation {
    pub summary: String,
    findings: Vec<Finding>,
}

/// The structured answer of a proactive check: a summary and at most ten findings with
/// stable, distinct keys. A due date carries its timezone.
pub(crate) fn parse(text: &str) -> Result<Evaluation, Failure> {
    let invalid = || Failure::Shown(INVALID.into());
    let mut value: Evaluation = serde_json::from_str(text).map_err(|_| invalid())?;
    let length = |text: &str| text.chars().count();
    let keys: BTreeSet<&str> = value.findings.iter().map(|f| f.key.as_str()).collect();
    if length(&value.summary) > 16000
        || value.findings.len() > 10
        || keys.len() != value.findings.len()
        || value.findings.iter().any(|f| {
            !(1..=160).contains(&length(&f.key))
                || !(1..=160).contains(&length(&f.title))
                || length(&f.detail) > 2000
        })
    {
        return Err(invalid());
    }
    for finding in &mut value.findings {
        if let Some(due) = &finding.due {
            // An aware timestamp only; a date or a local time names no moment.
            let moment: Timestamp = due.parse().map_err(|_| invalid())?;
            finding.due = Some(moment.to_string());
        }
    }
    Ok(value)
}

/// `household_check`: the household entries whose reminder window has opened, as one finding
/// each. Trusted records are bounded at 500; the model's ten-finding schema is unaffected.
pub(crate) async fn household(
    tx: &mut RequestTransaction,
    task: &Value,
    owner: &Owner,
) -> Result<Evaluation, ApiError> {
    let routine: Option<Uuid> = task["routine_id"].as_str().and_then(|id| id.parse().ok());
    let zone: Option<String> = sqlx::query_scalar("SELECT timezone FROM routines WHERE id=$1")
        .bind(routine)
        .fetch_optional(tx.connection())
        .await?;
    let zone = jiff::tz::TimeZone::get(zone.as_deref().unwrap_or("UTC"))
        .map_err(|_| crate::api::invalid())?;
    let today = Timestamp::now().to_zoned_datetime(zone.clone()).date();
    let rows = household_due(tx, today, &owner.sql()).await?;
    let summary = rows
        .iter()
        .map(|(_, title, due)| format!("{due} · {title}"))
        .collect::<Vec<_>>()
        .join("\n");
    let summary = if summary.is_empty() {
        "Keine anstehenden Fristen.".to_owned()
    } else if summary.chars().count() > 15900 {
        format!("{}\n…", summary.chars().take(15900).collect::<String>())
    } else {
        summary
    };
    let mut findings = Vec::with_capacity(rows.len());
    for (id, title, due) in rows {
        let day: jiff::civil::Date = due.parse().map_err(|_| crate::api::invalid())?;
        let midnight = day
            .to_zoned_datetime(zone.clone())
            .map_err(|_| crate::api::invalid())?
            .timestamp();
        findings.push(Finding {
            key: format!("household:{id}"),
            title,
            detail: due,
            due: Some(midnight.to_string()),
        });
    }
    Ok(Evaluation { summary, findings })
}

/// Household entries whose reminder window is open on `today`, of the owners everyone reading
/// `destination` may see; also `lumen_news_since`.
pub(crate) async fn household_due(
    tx: &mut RequestTransaction,
    today: jiff::civil::Date,
    destination: &str,
) -> Result<Vec<(Uuid, String, String)>, ApiError> {
    Ok(sqlx::query_as("WITH source AS (SELECT lumen_data_destinations() AS owner) SELECT h.id,h.title,h.due::text FROM household h WHERE NOT h.archived AND h.due IS NOT NULL AND h.due-h.remind_days<=$2::text::date AND h.data_owner IN (SELECT owner FROM source WHERE NOT EXISTS(SELECT 1 FROM lumen_data_members($1::text::lumen_data_owner) recipient WHERE NOT EXISTS(SELECT 1 FROM lumen_data_members(source.owner) allowed WHERE allowed.user_id=recipient.user_id))) ORDER BY h.due,h.id LIMIT 500")
        .bind(destination).bind(today.to_string()).fetch_all(tx.connection()).await?)
}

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

/// Store the findings; the titles of those the user has not been told about yet.
async fn record(
    tx: &mut RequestTransaction,
    routine: Uuid,
    owner: &Owner,
    evaluation: &Evaluation,
    now: Timestamp,
) -> Result<Vec<String>, ApiError> {
    let old: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('key',key,'active',active,'due',due,'due_notified',due_notified) FROM routine_findings WHERE routine_id=$1 FOR UPDATE")
        .bind(routine).fetch_all(tx.connection()).await?;
    let old: HashMap<String, Value> = old
        .into_iter()
        .map(|row| (row.0["key"].as_str().unwrap_or("").to_owned(), row.0))
        .collect();
    let moment = |value: &Value| value.as_str().and_then(|due| due.parse::<Timestamp>().ok());
    let mut changed = Vec::new();
    for item in &evaluation.findings {
        let due = item
            .due
            .as_deref()
            .and_then(|due| due.parse::<Timestamp>().ok());
        let due_now = due.is_some_and(|due| due <= now);
        let new = old.get(&item.key).is_none_or(|previous| {
            previous["active"] != true
                || moment(&previous["due"]) != due
                || due_now && previous["due_notified"] != true
        });
        sqlx::query("INSERT INTO routine_findings(routine_id,data_owner,key,title,detail,due,due_notified) VALUES($1,$2::text::lumen_data_owner,$3,$4,$5,$6::text::timestamptz,$7) ON CONFLICT(routine_id,key) DO UPDATE SET title=excluded.title,detail=excluded.detail,due=excluded.due,due_notified=excluded.due_notified,active=true,updated=now()")
            .bind(routine).bind(owner.sql()).bind(&item.key).bind(&item.title).bind(&item.detail)
            .bind(item.due.as_deref()).bind(due_now).execute(tx.connection()).await?;
        if new {
            changed.push(item.title.clone());
        }
    }
    let keys: Vec<&str> = evaluation.findings.iter().map(|f| f.key.as_str()).collect();
    sqlx::query("UPDATE routine_findings SET active=false,updated=now() WHERE routine_id=$1 AND NOT(key=ANY($2))")
        .bind(routine).bind(&keys).execute(tx.connection()).await?;
    Ok(changed)
}

/// After the task is completed: remember what was found, tell the user about new findings or
/// a changed report outside quiet hours, and put an unchanged repeat out of sight.
pub(crate) async fn finish(
    tx: &mut RequestTransaction,
    task: &Value,
    routine: &Value,
    evaluation: Option<&Evaluation>,
    result: &str,
    owner: &Owner,
) -> Result<(), ApiError> {
    if routine["template"] == crate::day_watch::TEMPLATE {
        return crate::day_watch::finish(tx, task, routine, result, owner).await;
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
    // Each Morgen- and Abendüberblick is that day's notice, even when it says the same as before.
    let changed = routine["last_fingerprint"] != fingerprint.as_str()
        || crate::taskexec_engine::overview(routine["template"].as_str().unwrap_or_default())
            .is_some();
    let mut notify = match evaluation {
        Some(evaluation) => !record(tx, id, owner, evaluation, now).await?.is_empty(),
        None => changed,
    };
    // An approved flow plan decides itself what its result becomes.
    let plan = Some(&routine["code_plan"])
        .filter(|plan| plan.as_object().is_some_and(|plan| !plan.is_empty()));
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
    let findings = evaluation.map_or(&[][..], |evaluation| &evaluation.findings);
    let title = match findings {
        [only] => only.title.as_str(),
        _ => task["title"].as_str().unwrap_or(""),
    };
    let title: String = title.chars().take(300).collect();
    let body = findings
        .iter()
        .map(|item| format!("{}\n{}", item.title, item.detail))
        .collect::<Vec<_>>()
        .join("\n\n");
    let body: String = if body.is_empty() { result } else { &body }
        .chars()
        .take(2000)
        .collect();
    let visible = crate::notification_delivery::after_quiet(tx, now)
        .await?
        .unwrap_or(now);
    let initiative = routine["template"] == "initiative";
    let mut prefs = notification_delivery::settings(tx).await?;
    let notice = notification_delivery::publish_in(
        tx,
        Notice {
            task_id: Some(task_id),
            title: &title,
            body: &body,
            // A Vorhaben reports what it did; its notice opens the Vorhaben in its project.
            kind: if initiative { "result" } else { "suggestion" },
            key: &format!("routine:{id}"),
            origin: if initiative {
                json!({"kind":"project","id":routine["project_id"],"initiative":routine["project_item_id"]})
            } else {
                json!({})
            },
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn evaluations_need_distinct_keys_bounds_and_aware_due_dates() {
        let good = r#"{"summary":"Report","findings":[{"key":"a","title":"A","detail":"d","due":"2026-12-01T08:00:00+01:00"},{"key":"b","title":"B","detail":""}]}"#;
        let value = parse(good).ok().unwrap();
        assert_eq!(value.summary, "Report");
        assert_eq!(
            value.findings[0].due.as_deref(),
            Some("2026-12-01T07:00:00Z")
        );
        for bad in [
            r#"{"summary":"x","findings":[{"key":"a","title":"A","detail":""},{"key":"a","title":"B","detail":""}]}"#,
            r#"{"summary":"x","findings":[{"key":"","title":"A","detail":""}]}"#,
            r#"{"summary":"x","findings":[{"key":"a","title":"A","detail":"","due":"2026-12-01"}]}"#,
            r#"{"summary":"x","findings":[],"extra":1}"#,
            r#"{"summary":"x"}"#,
            "not json",
        ] {
            assert!(parse(bad).is_err(), "{bad}");
        }
    }
}
