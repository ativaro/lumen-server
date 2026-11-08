//! Current authorized context for one running observation, including prior explicit decisions.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    automation_policy as policy,
};
use axum::http::StatusCode;
use serde_json::{Value, json};
use sqlx::types::Json;
use uuid::Uuid;

fn ended() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Die Beobachtung oder ihre Quellen wurden inzwischen geändert.",
    )
}
fn size(value: &Value) -> usize {
    crate::file_upload::python_json(value).chars().count()
}

pub(crate) async fn running(db: &Database, id: Uuid, generation: i32) -> Result<Value, ApiError> {
    let seed = db
        .observation_completion_seed(id, generation)
        .await?
        .ok_or_else(ended)?;
    let task = &seed["task"];
    let routine = &seed["routine"];
    if task["state"] != "running"
        || task["lease_current"] != true
        || task["dismissed"] == true
        || routine["enabled"] != true
        || routine["revision"] != task["routine_revision"]
    {
        return Err(ended());
    }
    Ok(seed)
}

pub(crate) async fn feedback_guard(
    tx: &mut RequestTransaction,
    routine: Uuid,
) -> Result<String, ApiError> {
    Ok(sqlx::query_scalar("SELECT encode(sha256(convert_to(coalesce(jsonb_agg(jsonb_build_array(key,feedback,snoozed_until) ORDER BY key)::text,'[]'),'UTF8')),'hex') FROM routine_findings WHERE routine_id=$1")
        .bind(routine).fetch_one(tx.connection()).await?)
}

pub(crate) async fn permissions(
    db: &Database,
    id: Uuid,
    generation: i32,
) -> Result<Value, ApiError> {
    let mut tx = db.task_context(id).await?;
    let current:Option<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('task',to_jsonb(t),'preparation',r.preparation) FROM tasks t JOIN routines r ON r.id=t.routine_id WHERE t.id=$1 AND t.actor_id=lumen_uid() AND r.user_id=lumen_uid() AND r.watch_project AND jsonb_typeof(t.watch_snapshot)='object' AND t.watch_snapshot!='{}'::jsonb AND t.kind='assistant' AND t.target='server' AND t.state IN ('queued','running') AND NOT t.dismissed AND t.generation=$2 AND (t.state='queued' OR t.lease_until>clock_timestamp()) AND r.enabled AND r.revision=t.routine_revision FOR SHARE OF t,r")
        .bind(id).bind(generation).fetch_optional(tx.connection()).await?;
    let value = current.ok_or_else(ended)?.0;
    crate::task_control::original(
        db,
        &mut tx,
        id,
        &value["task"],
        db.origin(),
        value["task"]["state"] == "running",
    )
    .await?;
    let preparation = &value["preparation"];
    let mut tools = vec![];
    if value["task"]["tools_enabled"] == true {
        if preparation["note_collection"].is_string() {
            tools.push("lumen_notes_create");
        }
        if preparation["mail_drafts"] == true {
            tools.push("lumen_inbox_draft");
        }
    }
    tx.commit().await?;
    Ok(json!({"preparation":preparation,"tools":tools}))
}

async fn fenced(
    db: &Database,
    id: Uuid,
    generation: i32,
    seed: &Value,
    snapshot: &Value,
    references: &[Value],
) -> Result<(RequestTransaction, Value), ApiError> {
    let task = &seed["task"];
    let routine = &seed["routine"];
    let mut tx = db.mcp_actor(policy::id(task, "actor_id")?).await?;
    let project = routine["project_id"]
        .as_str()
        .map(str::parse::<Uuid>)
        .transpose()
        .map_err(|_| invalid())?;
    crate::project_watch::validate_snapshot(db, &mut tx, project, routine, snapshot).await?;
    crate::mail_watch::validate_references(&mut tx, references).await?;
    let current: Option<Json<Value>> = sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t JOIN routines r ON r.id=t.routine_id WHERE t.id=$1 AND t.generation=$2 AND t.actor_id=lumen_uid() AND t.state='running' AND NOT t.dismissed AND t.lease_until>clock_timestamp() AND r.enabled AND r.revision=t.routine_revision AND t.routine_revision=$3 FOR SHARE OF t,r")
        .bind(id).bind(generation).bind(task["routine_revision"].as_i64().ok_or_else(invalid)?).fetch_optional(tx.connection()).await?;
    let current = current.ok_or_else(ended)?.0;
    if current["watch_snapshot"] != *snapshot {
        return Err(ended());
    }
    crate::task_control::original(db, &mut tx, id, &current, db.origin(), true).await?;
    Ok((tx, current))
}

pub(crate) async fn check(db: &Database, id: Uuid, generation: i32) -> Result<Value, ApiError> {
    let seed = running(db, id, generation).await?;
    let (tx, _) = fenced(
        db,
        id,
        generation,
        &seed,
        &seed["task"]["watch_snapshot"],
        &[],
    )
    .await?;
    tx.commit().await?;
    Ok(json!({"current":true}))
}

pub(crate) async fn read(db: &Database, id: Uuid, generation: i32) -> Result<Value, ApiError> {
    let seed = running(db, id, generation).await?;
    let task = &seed["task"];
    let routine = &seed["routine"];
    // No task/permission locks survive external source I/O; recheck everything before returning data.
    let (snapshot, mut context, previous, references) =
        crate::project_watch::capture_context(db, task, routine).await?;
    if snapshot != task["watch_snapshot"] {
        return Err(ended());
    }
    let (mut tx, current) = fenced(db, id, generation, &seed, &snapshot, &references).await?;
    if let Some(previous) = previous.filter(|v| *v != snapshot) {
        context["sources_changed"] = json!(true);
        note_changes(&mut tx, &mut context, &snapshot, &previous).await?;
    }
    let routine_id = policy::id(task, "routine_id")?;
    let feedback = feedback_guard(&mut tx, routine_id).await?;
    let history:Vec<Json<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('key',key,'feedback',feedback,'active',active,'snoozed_until',snoozed_until,'title',title,'detail',detail,'next_step',next_step,'evidence',evidence) FROM routine_findings WHERE routine_id=$1 ORDER BY updated DESC,key LIMIT 100")
        .bind(routine_id).fetch_all(tx.connection()).await?;
    let available = context["sources"].as_array().ok_or_else(invalid)?;
    let mut decisions = Vec::with_capacity(history.len());
    for (index, Json(item)) in history.into_iter().enumerate() {
        let mut decision = json!({"key":item["key"],"feedback":item["feedback"],"active":item["active"],"snoozed_until":item["snoozed_until"]});
        if index < 5
            && item["evidence"].as_array().is_some_and(|refs| {
                !refs.is_empty()
                    && refs.iter().all(|r| {
                        available
                            .iter()
                            .any(|s| s["kind"] == r["kind"] && s["id"] == r["id"])
                    })
            })
        {
            for key in ["title", "detail", "next_step"] {
                decision[key] = item[key].clone();
            }
        }
        decisions.push(decision);
    }
    context["previous_feedback"] = json!(decisions);
    let lower:Option<String> = sqlx::query_scalar("SELECT payload->>'preparation_revision' FROM events WHERE data_owner=$1::text::lumen_data_owner AND kind='observation.rescheduled' AND payload->>'id'=$2 AND payload->>'revision'=$3 ORDER BY id DESC LIMIT 1")
        .bind(crate::photo_publish::owner(task)?.sql()).bind(routine_id.to_string()).bind(task["routine_revision"].to_string()).fetch_optional(tx.connection()).await?.flatten();
    let revision = task["routine_revision"].as_i64().ok_or_else(invalid)?;
    let lower = lower
        .map(|v| v.parse::<i64>().map_err(|_| invalid()))
        .transpose()?
        .unwrap_or(revision);
    let prior:Option<(Uuid,Json<Value>)>=sqlx::query_as("SELECT t.id,t.watch_snapshot FROM tasks t WHERE t.routine_id=$1 AND t.routine_revision BETWEEN $2 AND $3 AND t.id<>$4 AND t.created<=(SELECT created FROM tasks WHERE id=$4) AND t.state IN ('completed','failed','interrupted') AND EXISTS(SELECT 1 FROM assistant_tool_calls c WHERE c.task_id=t.id AND c.state='completed' AND c.name IN ('lumen_notes_create','lumen_inbox_draft')) ORDER BY t.created DESC,t.id DESC LIMIT 1")
        .bind(routine_id).bind(lower).bind(revision).bind(id).fetch_optional(tx.connection()).await?;
    if let Some((prior, snapshot)) = prior {
        let mut prepared = crate::observation_complete::preparations(&mut tx, prior).await?;
        let ids = prepared
            .iter()
            .map(|p| policy::id(p, "id"))
            .collect::<Result<Vec<_>, _>>()?;
        let titles:Vec<(Uuid,String,String)>=sqlx::query_as("SELECT id,'note'::text,title FROM documents WHERE id=ANY($1) AND NOT deleted AND ai_allowed UNION ALL SELECT id,'inbox_draft'::text,subject FROM mail_drafts WHERE id=ANY($1) AND state='pending'")
            .bind(ids).fetch_all(tx.connection()).await?;
        for entry in &mut prepared {
            if let Some((_, _, title)) = titles
                .iter()
                .find(|(id, kind, _)| entry["id"] == json!(id) && entry["kind"] == *kind)
            {
                entry["title"] = json!(title);
            }
        }
        context["existing_preparations"] = json!(prepared);
        context["existing_preparations_current"] = json!(snapshot.0 == task["watch_snapshot"]);
    }
    context["observation_time"] = json!(jiff::Timestamp::now().to_string());
    context["scheduled_review_at"] = current["watch_review_at"].clone();
    if size(&context) > 60000 {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Beobachtungskontext überschreitet das Lesebudget.",
        ));
    }
    tx.commit().await?;
    Ok(json!({"context":context,"feedback_guard":feedback}))
}

async fn note_changes(
    tx: &mut RequestTransaction,
    context: &mut Value,
    snapshot: &Value,
    previous: &Value,
) -> Result<(), ApiError> {
    let changed = previous["notes"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|n| {
            snapshot["notes"].as_array().is_some_and(|list| {
                list.iter()
                    .any(|current| current["id"] == n["id"] && current["revision"] != n["revision"])
            })
        })
        .cloned()
        .collect::<Vec<_>>();
    if changed.is_empty() {
        return Ok(());
    }
    let versions:Vec<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',v.document_id,'previous_revision',v.revision,'old_body',left(v.body,3000),'truncated',length(v.body)>3000) FROM jsonb_to_recordset($1::jsonb) prior(id uuid,revision int) JOIN note_versions v ON (v.document_id,v.revision)=(prior.id,prior.revision) JOIN documents d ON d.id=v.document_id AND d.ai_allowed AND NOT d.deleted ORDER BY v.document_id")
        .bind(Json(changed)).fetch_all(tx.connection()).await?;
    let mut space = 12000.min(60000_usize.saturating_sub(size(context) + 200));
    let mut changes = vec![];
    for Json(version) in versions {
        let body = context["sources"]
            .as_array()
            .and_then(|sources| {
                sources
                    .iter()
                    .find(|source| source["kind"] == "note" && source["id"] == version["id"])
            })
            .and_then(|source| source["body"].as_str())
            .ok_or_else(invalid)?;
        let current = body.chars().take(3000).collect::<String>();
        let (additions, removed) =
            additions(version["old_body"].as_str().ok_or_else(invalid)?, &current);
        let change = json!({"id":version["id"],"previous_revision":version["previous_revision"],"current_additions":additions,"removed_words":removed,"truncated":version["truncated"]==true || body.chars().count()>3000});
        let length = size(&change) + 2;
        if length <= space {
            changes.push(change);
            space -= length;
        }
    }
    context["note_changes"] = json!(changes);
    Ok(())
}

fn additions(old: &str, new: &str) -> (Vec<String>, usize) {
    let old = old.split_whitespace().collect::<Vec<_>>();
    let new = new.split_whitespace().collect::<Vec<_>>();
    // Inputs are capped at 3,000 characters; the word alignment uses at most 4.6 MiB.
    let width = new.len() + 1;
    let mut lengths = vec![0_u16; (old.len() + 1) * width];
    for a in (0..old.len()).rev() {
        for b in (0..new.len()).rev() {
            lengths[a * width + b] = if old[a] == new[b] {
                1 + lengths[(a + 1) * width + b + 1]
            } else {
                lengths[(a + 1) * width + b].max(lengths[a * width + b + 1])
            };
        }
    }
    let removed = old.len() - usize::from(lengths[0]);
    let (mut a, mut b) = (0, 0);
    let mut groups = vec![];
    let mut current = vec![];
    while b < new.len() {
        if a < old.len() && old[a] == new[b] {
            if !current.is_empty() {
                groups.push(current.join(" "));
                current.clear();
            }
            a += 1;
            b += 1;
        } else if a < old.len() && lengths[(a + 1) * width + b] >= lengths[a * width + b + 1] {
            a += 1;
        } else {
            current.push(new[b]);
            b += 1;
        }
    }
    if !current.is_empty() {
        groups.push(current.join(" "));
    }
    (groups, removed)
}

#[cfg(test)]
mod tests {
    use super::additions;
    #[test]
    fn differences_only_expose_current_words() {
        assert_eq!(
            additions("Messpunkt private-marker", "Messpunkt Nord"),
            (vec!["Nord".to_owned()], 1)
        );
        assert_eq!(
            additions("eins zwei drei", "eins neu zwei später drei"),
            (vec!["neu".to_owned(), "später".to_owned()], 0)
        );
        assert_eq!(additions("alt alt bleibt", "alt bleibt"), (vec![], 1));
        assert_eq!(additions("löschen", ""), (vec![], 1));
        assert_eq!(additions("", "✨ neu"), (vec!["✨ neu".to_owned()], 0));
    }
}
