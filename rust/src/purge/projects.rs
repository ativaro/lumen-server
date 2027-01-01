//! The trash of the projects, each its owner's to empty, and only without own content (notes, memories, files, folders,
//! mail or calendar accounts, a photo library that is on). The project keeps its row, emptied (`purged`): what she
//! still owns under it (conversations, runs, their results) keeps its owner, and nothing that names it breaks.
//! Migration 565 hides the row from everybody and lets nothing new be put into it.
use super::{
    CHANGED, Entry, Found, Stays, Wanted,
    project_tasks::{self, RUNNING, person_again, server},
    receipts,
};
use crate::{access::RequestTransaction, api::ApiError};
use serde_json::json;
use uuid::Uuid;

pub const AREA: &str = "projects";
const NOT_HERS: &str = "„{0}“ kann nur endgültig löschen, wem es gehört.";
const CONTENT: &str =
    "„{0}“ enthält noch eigene Inhalte. Lösche sie zuerst, auch in den Papierkörben.";

pub async fn find(
    tx: &mut RequestTransaction,
    _kind: &str,
    wanted: &Wanted,
) -> Result<Found, ApiError> {
    let chosen = (!wanted.all)
        .then(|| super::bookmarks::ids(wanted.ids.iter()))
        .transpose()?;
    // Hers, locked: a writer into the project waits for this row. The stamp names the members, so a new one is seen.
    let own: Vec<(Uuid, String, String)> = sqlx::query_as(
        "SELECT id,title,jsonb_build_array(revision,title,notes,(SELECT coalesce(jsonb_agg(user_id||':'||role ORDER BY user_id),'[]')
           FROM project_collection_members m WHERE m.project_id=p.id))::text
         FROM project_collections p WHERE archived AND owner_id=lumen_uid() AND ($1::uuid[] IS NULL OR id=ANY($1))
         ORDER BY id FOR UPDATE",
    )
    .bind(&chosen)
    .fetch_all(tx.connection())
    .await?;
    let others: Vec<(Uuid, String)> = sqlx::query_as(
        "SELECT id,title FROM project_collections WHERE archived AND owner_id<>lumen_uid() AND ($1::uuid[] IS NULL OR id=ANY($1))",
    )
    .bind(&chosen)
    .fetch_all(tx.connection())
    .await?;
    let ids: Vec<Uuid> = own.iter().map(|row| row.0).collect();
    server(tx).await?;
    // Its tasks and plans go with it: how many for the dialog, and which ones for the signature, from the same rows.
    // The kind 'project' mirrors the project.
    let along: Vec<(Uuid, i64, String)> = sqlx::query_as(
        "SELECT project_id,count(*) FILTER (WHERE kind<>'project'),jsonb_agg(id||':'||revision ORDER BY id)::text
         FROM project_items WHERE project_id=ANY($1) AND purged IS NULL GROUP BY project_id",
    )
    .bind(&ids)
    .fetch_all(tx.connection())
    .await?;
    // Every member's work counts, not only what she may see.
    let blocked: Vec<(Uuid, bool, bool)> = sqlx::query_as(
        "SELECT p.id,
           EXISTS(SELECT 1 FROM tasks t WHERE (t.owner_project_id=p.id
               OR t.id IN (SELECT task_id FROM project_chat_contexts c WHERE c.project_id=p.id))
             AND t.state NOT IN ('completed','cancelled','failed','interrupted')),
           EXISTS(SELECT 1 FROM documents WHERE owner_project_id=p.id AND CASE WHEN kind='note' THEN purged IS NULL ELSE NOT deleted END)
           OR EXISTS(SELECT 1 FROM files WHERE owner_project_id=p.id AND purpose='user')
           OR EXISTS(SELECT 1 FROM file_folders WHERE owner_project_id=p.id)
           OR EXISTS(SELECT 1 FROM mail_accounts WHERE owner_project_id=p.id AND NOT revoked)
           OR EXISTS(SELECT 1 FROM calendar_accounts WHERE owner_project_id=p.id AND NOT revoked)
           OR EXISTS(SELECT 1 FROM photo_libraries WHERE owner_project_id=p.id AND enabled)
         FROM unnest($1::uuid[]) p(id)",
    )
    .bind(&ids)
    .fetch_all(tx.connection())
    .await?;
    let mut unfinished = Vec::new();
    for id in &ids {
        if !project_tasks::running(tx, *id).await?.is_empty() {
            unfinished.push(*id);
        }
    }
    person_again(tx).await?;
    let mut found = Found::default();
    for (id, name, stamp) in own {
        let reason = match blocked.iter().find(|row| row.0 == id) {
            Some((_, busy, _)) if *busy || unfinished.contains(&id) => RUNNING,
            Some((_, _, true)) => CONTENT,
            Some(_) => {
                let (count, which) = along
                    .iter()
                    .find(|row| row.0 == id)
                    .map_or((0, ""), |row| (row.1 as usize, row.2.as_str()));
                found.goes += count;
                found.items.push(Entry {
                    id: id.to_string(),
                    name,
                    stamp: stamp + which,
                });
                continue;
            }
            None => return Err(CHANGED),
        };
        found.stays.push(Stays {
            id: id.to_string(),
            name,
            reason,
        });
    }
    found
        .stays
        .extend(others.into_iter().map(|(id, name)| Stays {
            id: id.to_string(),
            name,
            reason: NOT_HERS,
        }));
    Ok(found)
}

pub async fn remove(
    tx: &mut RequestTransaction,
    _kind: &str,
    found: &Found,
) -> Result<(), ApiError> {
    let projects = super::bookmarks::ids(found.items.iter().map(|e| &e.id))?;
    let mut gone = projects.clone();
    server(tx).await?;
    for project in &projects {
        // Its tasks and initiatives go with it, before the members: their reminders and notices are found by them.
        let items: Vec<Uuid> = sqlx::query_scalar(
            "SELECT id FROM project_items WHERE project_id=$1 AND purged IS NULL FOR UPDATE",
        )
        .bind(project)
        .fetch_all(tx.connection())
        .await?;
        project_tasks::empty(tx, *project, &items).await?;
        gone.extend(items);
    }
    let who = receipts::Who::projects(receipts::members(tx, &projects).await?);
    for statement in [
        "DELETE FROM project_collection_members WHERE project_id=ANY($1)",
        // Her own web links of it go too, unless another project or an entry of the code library uses them. Before the
        // links that name them. A member's link is that member's own and only leaves the project.
        "DELETE FROM project_web_links w WHERE w.owner_id=lumen_uid() AND EXISTS(SELECT 1 FROM project_collection_links l
         WHERE l.kind='url' AND l.resource_id=w.id AND l.project_id=ANY($1)) AND NOT EXISTS(SELECT 1
         FROM project_collection_links l WHERE l.kind='url' AND l.resource_id=w.id AND NOT l.project_id=ANY($1))
         AND NOT EXISTS(SELECT 1 FROM code_library c WHERE strpos(c.definition::text,w.id::text)>0)",
        "DELETE FROM project_collection_links WHERE project_id=ANY($1)",
        "DELETE FROM project_folder_exclusions WHERE project_id=ANY($1)",
        "DELETE FROM note_collections WHERE owner_project_id=ANY($1)",
        // The link of a group chat, and every mention of the project as a thing.
        "DELETE FROM chat_links WHERE kind='project' AND resource_id=ANY($1)",
        // A routine of the project would keep running into it.
        "UPDATE routines SET enabled=false WHERE owner_project_id=ANY($1) AND enabled",
        "UPDATE code_library SET project_id=NULL WHERE project_id=ANY($1)",
        // The conversation keeps its words; its copy of the project's name and notes goes.
        "UPDATE project_chat_contexts SET metadata=(metadata-'web_links')||'{\"title\":\"—\",\"notes\":\"\"}' WHERE project_id=ANY($1)",
        "UPDATE notifications SET title='—',body='',resolved=true,push_pending=false,updated=clock_timestamp()
         WHERE origin->>'kind'='project' AND origin->>'id'=ANY($1::uuid[]::text[])",
    ] {
        sqlx::query(statement)
            .bind(&projects)
            .execute(tx.connection())
            .await?;
    }
    let emptied = sqlx::query(
        "UPDATE project_collections SET title='—',notes='',purged=now(),revision=revision+1,updated=now()
         WHERE id=ANY($1) AND archived AND purged IS NULL",
    )
    .bind(&projects)
    .execute(tx.connection())
    .await?
    .rows_affected();
    if emptied != projects.len() as u64 {
        return Err(CHANGED);
    }
    person_again(tx).await?;
    for project in &projects {
        crate::events::account(tx, "project.changed", json!({"id":project})).await?;
    }
    receipts::blank_shared(tx, &who, &gone).await
}
