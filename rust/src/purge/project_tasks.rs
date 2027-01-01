//! The trash of one project's tasks (`wanted.project`), its managers' to empty. A task keeps its row, emptied
//! (`purged`), so nothing that names it breaks and no retry makes it anew; migration 565 hides it from every read.
use super::{CHANGED, Entry, Found, Stays, Wanted, receipts};
use crate::{
    access::RequestTransaction,
    api::{ApiError, invalid},
    project_collections,
};
use serde_json::Value;
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

pub const AREA: &str = "projects";
const NOT_HERS: &str = "„{0}“ kann nur endgültig löschen, wem es gehört.";
pub(super) const RUNNING: &str = "Für „{0}“ läuft noch ein Auftrag. Er bleibt im Papierkorb.";

pub(super) async fn server(tx: &mut RequestTransaction) -> Result<(), ApiError> {
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    Ok(())
}
pub(super) async fn person_again(tx: &mut RequestTransaction) -> Result<(), ApiError> {
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// Which runs belong to a task, for the running check and the emptying alike: every flow run started from it (their
/// key names it, `project_code::publish`) and the action linked to it.
const CHOSEN: &str = "WITH chosen AS (
   SELECT i.id item_id,r.id run_id FROM project_items i JOIN code_block_runs r
     ON r.idempotency_key LIKE 'pt:%' AND split_part(r.idempotency_key,':',2)=i.id::text WHERE i.project_id=$1
   UNION SELECT item_id,run_id FROM project_task_actions WHERE project_id=$1)";

/// The tasks of a project with an unfinished run: anyone's, also one that waits or is paused, as it would write on.
/// As the server.
pub(super) async fn running(
    tx: &mut RequestTransaction,
    project: Uuid,
) -> Result<Vec<Uuid>, ApiError> {
    Ok(sqlx::query_scalar(sqlx::AssertSqlSafe(format!(
        "{CHOSEN} SELECT item_id FROM chosen c WHERE EXISTS(
           SELECT 1 FROM code_block_runs r WHERE r.id=c.run_id AND r.state NOT IN ('completed','cancelled','failed','interrupted')
           UNION ALL SELECT 1 FROM tasks t WHERE t.id=c.run_id AND t.state NOT IN ('completed','cancelled','failed','interrupted'))"
    )))
    .bind(project)
    .fetch_all(tx.connection())
    .await?)
}

/// Every place where a run keeps the words of its task: what it was given and what its steps read and answered, the
/// helper tasks of its AI steps and the notices its steps sent. Plan and shape of the run stay. The conversation of an
/// agent step is a conversation and keeps its text.
async fn forget_runs(
    tx: &mut RequestTransaction,
    project: Uuid,
    ids: &[Uuid],
) -> Result<(), ApiError> {
    let runs: Vec<SqlJson<Value>> = sqlx::query_scalar(sqlx::AssertSqlSafe(format!(
        "{CHOSEN} SELECT to_jsonb(r) FROM code_block_runs r WHERE r.id IN (SELECT run_id FROM chosen WHERE item_id=ANY($2))"
    )))
    .bind(project)
    .bind(ids)
    .fetch_all(tx.connection())
    .await?;
    let mut notices = Vec::new();
    let mut blocks = Vec::new();
    let mut chosen = Vec::new();
    for SqlJson(run) in &runs {
        let id: Uuid = run["id"]
            .as_str()
            .and_then(|v| v.parse().ok())
            .ok_or_else(invalid)?;
        chosen.push(id);
        blocks.push(format!("block:{id}:%"));
        // A typed run is given no words of the task; only its steps know its notice keys.
        if run["value"]["plan"]["version"] != 3 {
            for node in run["value"]["plan"]["nodes"]
                .as_array()
                .into_iter()
                .flatten()
            {
                if node["kind"] == "notify" {
                    notices.push(format!(
                        "code-notify:{}",
                        crate::code_flow::token(run, node)?
                    ));
                }
            }
        }
    }
    for (statement, keys) in [
        (
            "UPDATE notifications SET title='—',body='',resolved=true,push_pending=false,updated=clock_timestamp()
             WHERE task_id IN (SELECT id FROM tasks WHERE kind='text_transform' AND idempotency_key LIKE ANY($1))",
            &blocks,
        ),
        (
            "UPDATE tasks SET title='—',prompt='—',result=CASE WHEN result IS NULL THEN NULL ELSE '—' END
             WHERE kind='text_transform' AND idempotency_key LIKE ANY($1)",
            &blocks,
        ),
        (
            "UPDATE notifications SET title='—',body='',resolved=true,push_pending=false,updated=clock_timestamp()
             WHERE source_key=ANY($1)",
            &notices,
        ),
    ] {
        sqlx::query(statement)
            .bind(keys)
            .execute(tx.connection())
            .await?;
    }
    sqlx::query(
        "UPDATE code_block_runs SET value=value
           || CASE WHEN value ? 'initial' THEN '{\"initial\":\"—\"}'::jsonb ELSE '{}' END
           || CASE WHEN value ? 'text' THEN '{\"text\":\"—\"}'::jsonb ELSE '{}' END
           || CASE WHEN value ? 'context' THEN '{\"context\":{}}'::jsonb ELSE '{}' END
           || CASE WHEN value ? 'steps' THEN jsonb_build_object('steps',(SELECT coalesce(jsonb_agg(
                s||'{\"input\":\"—\",\"output\":\"—\"}'
                 ||CASE WHEN s->>'error'<>'' THEN '{\"error\":\"—\"}'::jsonb ELSE '{}' END
                 ||CASE WHEN s ? 'context' THEN '{\"context\":{}}'::jsonb ELSE '{}' END ORDER BY n),'[]') FROM jsonb_array_elements(value->'steps') WITH ORDINALITY e(s,n)))
              ELSE '{}' END
         WHERE id=ANY($1)",
    )
    .bind(chosen)
    .execute(tx.connection())
    .await?;
    Ok(())
}

pub async fn find(
    tx: &mut RequestTransaction,
    _kind: &str,
    wanted: &Wanted,
) -> Result<Found, ApiError> {
    let project = wanted.project.ok_or_else(invalid)?;
    let manager = project_collections::current(tx, project).await?["role"] == "manager";
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("project:{project}"))
        .execute(tx.connection())
        .await?;
    let chosen = (!wanted.all)
        .then(|| super::bookmarks::ids(wanted.ids.iter()))
        .transpose()?;
    // A reader may not lock rows, and deletes nothing.
    let rows: Vec<(Uuid, String, String)> = sqlx::query_as(if manager {
        "SELECT id,title,to_jsonb(i)::text FROM project_items i WHERE project_id=$1 AND kind='manual' AND archived AND purged IS NULL AND ($2::uuid[] IS NULL OR id=ANY($2)) ORDER BY id FOR UPDATE"
    } else {
        "SELECT id,title,to_jsonb(i)::text FROM project_items i WHERE project_id=$1 AND kind='manual' AND archived AND purged IS NULL AND ($2::uuid[] IS NULL OR id=ANY($2)) ORDER BY id"
    })
    .bind(project)
    .bind(chosen)
    .fetch_all(tx.connection())
    .await?;
    let busy: Vec<Uuid> = if manager {
        server(tx).await?;
        let busy = running(tx, project).await?;
        person_again(tx).await?;
        busy
    } else {
        vec![]
    };
    let mut found = Found::default();
    for (id, name, stamp) in rows {
        let reason = if !manager {
            NOT_HERS
        } else if busy.contains(&id) {
            RUNNING
        } else {
            found.items.push(Entry {
                id: id.to_string(),
                name,
                stamp,
            });
            continue;
        };
        found.stays.push(Stays {
            id: id.to_string(),
            name,
            reason,
        });
    }
    Ok(found)
}

/// Empties these entries of one project, as the server (the caller has checked the right and resets the role): content,
/// everybody's reminders and notices, action links, and the references from elsewhere.
pub(super) async fn empty(
    tx: &mut RequestTransaction,
    project: Uuid,
    ids: &[Uuid],
) -> Result<(), ApiError> {
    // Before the action links go: they are one of the two ways a run is found.
    forget_runs(tx, project, ids).await?;
    for delete in [
        "DELETE FROM project_task_reminders WHERE item_id=ANY($1)",
        "DELETE FROM project_task_actions WHERE item_id=ANY($1)",
        "DELETE FROM project_collection_links WHERE kind='project_task' AND resource_id=ANY($1)",
        "DELETE FROM chat_links WHERE kind='project_task' AND resource_id=ANY($1)",
        // A reminder's body is the project's title, its title the task's.
        "UPDATE notifications SET title='—',body='',resolved=true,push_pending=false,updated=clock_timestamp()
         WHERE origin->>'item_id'=ANY($1::uuid[]::text[])",
    ] {
        sqlx::query(delete)
            .bind(ids)
            .execute(tx.connection())
            .await?;
    }
    sqlx::query(
        "UPDATE project_items SET depends=ARRAY(SELECT d FROM unnest(depends) d WHERE d<>ALL($2))
         WHERE project_id=$1 AND depends && $2",
    )
    .bind(project)
    .bind(ids)
    .execute(tx.connection())
    .await?;
    let gone = sqlx::query(
        "UPDATE project_items SET title='—',notes='',goal='',attachments='[]',due=NULL,code_entry_id=NULL,
           code_revision=NULL,archived=true,purged=now(),revision=revision+1,updated=now()
         WHERE id=ANY($1) AND purged IS NULL",
    )
    .bind(ids)
    .execute(tx.connection())
    .await?
    .rows_affected();
    if gone != ids.len() as u64 {
        return Err(CHANGED);
    }
    Ok(())
}

pub async fn remove(
    tx: &mut RequestTransaction,
    _kind: &str,
    found: &Found,
) -> Result<(), ApiError> {
    let ids = super::bookmarks::ids(found.items.iter().map(|e| &e.id))?;
    let first = *ids.first().ok_or_else(invalid)?;
    // `find` has held these ids to one project of a manager.
    let project: Uuid = sqlx::query_scalar("SELECT project_id FROM project_items WHERE id=$1")
        .bind(first)
        .fetch_one(tx.connection())
        .await?;
    server(tx).await?;
    empty(tx, project, &ids).await?;
    let who = receipts::Who::projects(receipts::members(tx, &[project]).await?);
    person_again(tx).await?;
    project_collections::changed(tx, project, first).await?;
    receipts::blank_shared(tx, &who, &ids).await
}
