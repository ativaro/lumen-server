//! The trash of Code & Automation (`library`) and of the Inbox rules (`rules`), which are automations of the same
//! library. The row keeps its id (project tasks, runs and old conversations point to it) and nothing of its content:
//! versions, trigger, run records, own routine and the command of a published app go. Of the definition only the tool
//! policy stays, so a run repeated later does not get more rights. The project folder goes with the worker's next
//! round (`worker/clock.rs`).
use super::{CHANGED, Entry, Found, Stays, Wanted, receipts};
use crate::{
    access::RequestTransaction,
    api::{ApiError, invalid},
};
use serde_json::json;
use uuid::Uuid;

pub const AREA: &str = "code";

fn ids<'a>(named: impl Iterator<Item = &'a String>) -> Result<Vec<Uuid>, ApiError> {
    named.map(|id| id.parse().map_err(|_| invalid())).collect()
}

const RUNNING: &str = "Für „{0}“ läuft noch ein Auftrag. Er bleibt im Papierkorb.";

pub async fn find(
    tx: &mut RequestTransaction,
    kind: &str,
    wanted: &Wanted,
) -> Result<Found, ApiError> {
    crate::code_library::authority(tx).await?;
    let chosen = (!wanted.all).then(|| ids(wanted.ids.iter())).transpose()?;
    let sql = concat!(
        "SELECT e.id FROM code_library e WHERE e.owner_id=lumen_uid() AND e.archived AND e.purged IS NULL
           AND ($1::uuid[] IS NULL OR e.id=ANY($1)) AND (NOT $2 OR ",
        crate::code_library::rule!(),
        ") ORDER BY e.id"
    );
    let named: Vec<Uuid> = sqlx::query_scalar(sql)
        .bind(chosen)
        .bind(kind == "rules")
        .fetch_all(tx.connection())
        .await?;
    let mut found = Found::default();
    for item in crate::code_library::lock_entries(tx, &named, &[]).await? {
        if item["archived"] != true || !item["purged"].is_null() {
            continue;
        }
        let id = crate::code_library::identity(item["id"].as_str().unwrap_or(""))?;
        let name = item["title"].as_str().unwrap_or("").to_string();
        // A run, a task of the project's own conversation or a look of its routine under way.
        let busy = crate::code_writes::busy(tx, &item, &Default::default()).await?
            || sqlx::query_scalar::<_, bool>(
                "SELECT EXISTS(SELECT 1 FROM code_native_turns n JOIN tasks t ON t.id=n.task_id WHERE n.entry_id=$1
                   AND t.state IN ('queued','running','waiting_approval','waiting_device','device_running','pause_requested'))
                 OR EXISTS(SELECT 1 FROM routines WHERE id::text=$2 AND user_id=lumen_uid() AND check_pending IS NOT NULL)
                 OR EXISTS(SELECT 1 FROM tasks t WHERE t.actor_id=lumen_uid()
                   AND t.state IN ('queued','running','waiting_approval','waiting_device','device_running','pause_requested')
                   AND t.conversation_id IN (SELECT conversation_id FROM tasks WHERE routine_id::text=$2 AND actor_id=lumen_uid()))",
            )
            .bind(id)
            .bind(item["definition"]["routine_id"].as_str())
            .fetch_one(tx.connection())
            .await?;
        if busy {
            found.stays.push(Stays {
                id: id.to_string(),
                name,
                reason: RUNNING,
            });
        } else {
            found.items.push(Entry {
                id: id.to_string(),
                name,
                stamp: item.to_string(),
            });
        }
    }
    Ok(found)
}

pub async fn remove(
    tx: &mut RequestTransaction,
    _kind: &str,
    found: &Found,
) -> Result<(), ApiError> {
    let entries = ids(found.items.iter().map(|e| &e.id))?;
    // Her own routine of an entry goes with it, unless another entry still uses it.
    let routines: Vec<Uuid> = sqlx::query_scalar(
        "SELECT r.id FROM routines r WHERE r.user_id=lumen_uid()
           AND EXISTS(SELECT 1 FROM code_library e WHERE e.id=ANY($1) AND e.definition->>'routine_id'=r.id::text)
           AND NOT EXISTS(SELECT 1 FROM code_library e WHERE e.id<>ALL($1) AND e.purged IS NULL AND e.definition->>'routine_id'=r.id::text)
         ORDER BY r.id",
    )
    .bind(&entries)
    .fetch_all(tx.connection())
    .await?;
    // A wake still waiting in a conversation of the entry's runs (a block step, its Code project) is over with it.
    let wakes: Vec<Uuid> = sqlx::query_scalar(
        "SELECT id FROM routines WHERE user_id=lumen_uid() AND origin='lumen' AND ended IS NULL AND wake_conversation IN (
           SELECT t.conversation_id FROM tasks t WHERE t.actor_id=lumen_uid() AND (
             t.id IN (SELECT task_id FROM code_native_turns WHERE entry_id=ANY($1))
             OR EXISTS(SELECT 1 FROM code_block_runs b WHERE b.entry_id=ANY($1) AND t.idempotency_key LIKE 'block:'||b.id||':%')))",
    )
    .bind(&entries)
    .fetch_all(tx.connection())
    .await?;
    crate::wake::end_open(tx, &wakes).await?;
    for routine in &routines {
        // Nothing of it is under way (`find`), so there is no command or look to call off after the commit.
        crate::routines::remove_in(tx, *routine).await?;
    }
    let mut told: Vec<String> =
        sqlx::query_scalar("SELECT id::text FROM code_block_runs WHERE entry_id=ANY($1)")
            .bind(&entries)
            .fetch_all(tx.connection())
            .await?;
    told.extend(routines.iter().map(Uuid::to_string));
    let notices: Vec<i64> = sqlx::query_scalar(
        "UPDATE notifications SET title='—',body='',resolved=true,attention=false,updated=clock_timestamp()
         WHERE user_id=lumen_uid() AND origin->>'id'=ANY($1) RETURNING id",
    )
    .bind(&told)
    .fetch_all(tx.connection())
    .await?;
    let owner = crate::file_upload::Owner(tx.session.id, None);
    for notice in notices {
        crate::drive_edit::event(tx, &owner, "notification.changed", json!({"id":notice})).await?;
    }
    // A run keeps which tasks were its steps, and no plan, result or source.
    for statement in [
        "UPDATE code_block_runs SET state=CASE WHEN state='paused' THEN 'cancelled' ELSE state END,
           value=jsonb_build_object('steps',coalesce((SELECT jsonb_agg(jsonb_build_object('task_id',s->'task_id'))
             FROM jsonb_array_elements(value->'steps') s WHERE s ? 'task_id'),'[]'::jsonb))
         WHERE entry_id=ANY($1)",
        "DELETE FROM code_block_triggers WHERE entry_id=ANY($1)",
        "DELETE FROM code_library_versions WHERE entry_id=ANY($1)",
        "DELETE FROM code_native_apps WHERE entry_id=ANY($1)",
    ] {
        sqlx::query(statement)
            .bind(&entries)
            .execute(tx.connection())
            .await?;
    }
    // The revision stays, so no new version is remembered.
    let gone = sqlx::query(
        "UPDATE code_library SET purged=clock_timestamp(),updated=clock_timestamp(),title='—',description='',favorite=false,
           definition=jsonb_strip_nulls(jsonb_build_object('assistant_policy',definition->'assistant_policy'))
         WHERE id=ANY($1) AND archived AND purged IS NULL",
    )
    .bind(&entries)
    .execute(tx.connection())
    .await?
    .rows_affected();
    if gone != entries.len() as u64 {
        return Err(CHANGED);
    }
    let mut named = entries;
    named.extend(routines);
    receipts::blank(tx, &named).await
}
