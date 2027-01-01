//! Bounded metadata lookup under the caller's resource RLS and current device grants.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
};
use axum::{
    Json as ResponseJson,
    extract::{Query, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Value, json};
use sqlx::types::Json;
use std::collections::{HashMap, HashSet};
use uuid::Uuid;

pub async fn search(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<ResponseJson<Value>, ApiError> {
    let mut tx = crate::project_collections::begin(&db, &headers, &Method::GET, &uri).await?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let kind = params.get("kind").map(String::as_str).ok_or_else(invalid)?;
    let query = params.get("query").map(String::as_str).unwrap_or("");
    let after = crate::project_collections::offset(params.get("offset"))?;
    let category = params.get("category").map(String::as_str).unwrap_or("all");
    let result = search_values(&mut tx, kind, query, after, category).await?;
    tx.commit().await?;
    Ok(ResponseJson(result))
}

/// What a project can take as material, searched by name.
pub(crate) async fn search_values(
    tx: &mut RequestTransaction,
    kind: &str,
    query: &str,
    after: i64,
    category: &str,
) -> Result<Value, ApiError> {
    area(kind)?;
    lookup(tx, kind, query, after, category).await
}

/// The same name lookup for project materials and Chat links.
pub(crate) async fn lookup(
    tx: &mut RequestTransaction,
    kind: &str,
    query: &str,
    after: i64,
    category: &str,
) -> Result<Value, ApiError> {
    if !(0..=5000).contains(&after) {
        return Err(invalid());
    }
    let rows = matching(
        tx,
        &[kind],
        MatchPage {
            query,
            offset: after,
            most: 51,
            category,
            text: MatchText::Name,
            from: None,
            to: None,
            task_origin: None,
        },
    )
    .await?;
    let next = (rows.len() > 50).then_some(after + 50);
    let items: Vec<Value> = rows
        .into_iter()
        .take(50)
        .map(|mut row| {
            row.as_object_mut().unwrap().retain(|key, _| {
                matches!(
                    key.as_str(),
                    "id" | "title" | "updated" | "task_kind" | "kind"
                )
            });
            crate::drive::public_row(Json(row))
        })
        .collect();
    Ok(json!({"items":items,"next_offset":next}))
}

/// The shared metadata search: the browser and the existing agent search use the same rows and filters.
#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum MatchText {
    Name,
    Words,
    Ranked,
}

#[derive(Clone, Copy)]
pub(crate) struct MatchPage<'a> {
    pub query: &'a str,
    pub offset: i64,
    pub most: i64,
    pub category: &'a str,
    pub text: MatchText,
    pub from: Option<&'a str>,
    pub to: Option<&'a str>,
    /// Common search tasks pass the same source and app fences as their detail reader.
    pub task_origin: Option<&'a str>,
}

pub(crate) async fn matching(
    tx: &mut RequestTransaction,
    kinds: &[&str],
    page: MatchPage<'_>,
) -> Result<Vec<Value>, ApiError> {
    if page.offset < 0 || !(1..=51).contains(&page.most) {
        return Err(invalid());
    }
    if page.text != MatchText::Ranked {
        return visible(tx, kinds, page).await;
    }
    // As in the original project search, rank the newest 5000 readable rows, not just a
    // literal-match page. Partial and related words must reach the existing Ranking.
    let mut rows = visible(
        tx,
        kinds,
        MatchPage {
            offset: 0,
            most: 5000,
            ..page
        },
    )
    .await?;
    let query = page.query.to_owned();
    let (offset, most) = (page.offset as usize, page.most as usize);
    tokio::task::spawn_blocking(move || {
        let mut ranking = lumen_memory::Ranking::new(&query);
        for (index, row) in rows.iter().enumerate() {
            let title = row["title"].as_str().unwrap_or_default();
            let text = row["text"].as_str().unwrap_or_default();
            let id: Uuid = row["id"]
                .as_str()
                .ok_or_else(invalid)?
                .parse()
                .map_err(|_| invalid())?;
            let updated = row["updated"]
                .as_str()
                .ok_or_else(invalid)?
                .parse::<jiff::Timestamp>()
                .map_err(|_| invalid())?;
            // Ranking deduplicates equal text; distinct resources must remain distinct.
            let text = format!("{text}\n{}", id.simple());
            ranking.push(
                index,
                title,
                &text,
                updated.as_microsecond() as f64 / 1_000_000.0,
                false,
            );
        }
        Ok(ranking
            .ordered(None, &[], false)
            .into_iter()
            .skip(offset)
            .take(most)
            .map(|index| {
                let mut row = rows[index].take();
                row["text"] = json!(
                    row["text"]
                        .as_str()
                        .unwrap_or_default()
                        .chars()
                        .take(200)
                        .collect::<String>()
                );
                row
            })
            .collect())
    })
    .await
    .map_err(|_| {
        ApiError(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Die Suche konnte nicht verarbeitet werden.",
        )
    })?
}

async fn visible(
    tx: &mut RequestTransaction,
    kinds: &[&str],
    page: MatchPage<'_>,
) -> Result<Vec<Value>, ApiError> {
    if page.task_origin.is_none() || !kinds.contains(&"task") {
        return matching_page(tx, kinds, page).await;
    }
    let mut offset = 0;
    let mut skipped = 0;
    let mut found = Vec::new();
    loop {
        let candidates = matching_page(tx, kinds, MatchPage { offset, ..page }).await?;
        let more = candidates.len() == page.most as usize;
        offset += candidates.len() as i64;
        let ids: Vec<Uuid> = candidates
            .iter()
            .filter(|row| row["kind"] == "task")
            .filter_map(|row| row["id"].as_str()?.parse().ok())
            .collect();
        let visible = crate::task_api::page(
            tx,
            &ids,
            page.task_origin.unwrap(),
            crate::task_read::Columns::Id,
        )
        .await?;
        let allowed: HashSet<String> = ids
            .into_iter()
            .zip(visible)
            .filter(|(_, row)| row.is_some())
            .map(|(id, _)| id.to_string())
            .collect();
        for row in candidates {
            if row["kind"] == "task" && !row["id"].as_str().is_some_and(|id| allowed.contains(id)) {
                continue;
            }
            if skipped < page.offset {
                skipped += 1;
                continue;
            }
            found.push(row);
            if found.len() == page.most as usize {
                return Ok(found);
            }
        }
        if !more {
            return Ok(found);
        }
    }
}

async fn matching_page(
    tx: &mut RequestTransaction,
    kinds: &[&str],
    page: MatchPage<'_>,
) -> Result<Vec<Value>, ApiError> {
    if page.offset < 0
        || !(1..=if page.text == MatchText::Ranked {
            5000
        } else {
            51
        })
            .contains(&page.most)
        || page.query.chars().count() > 200
        || kinds.is_empty()
        || !matches!(page.category, "all" | "results")
        || (page.category == "results" && kinds.iter().any(|kind| *kind != "task"))
    {
        return Err(invalid());
    }
    let grants = tx.project_resource_grants().await?;
    let allowed = |area: &str| grants.as_ref().is_none_or(|v| v.iter().any(|s| s == area));
    let mut sql = sqlx::QueryBuilder::<sqlx::Postgres>::new(
        "SELECT hit || jsonb_build_object('text',left(coalesce(hit->>'text',''),",
    );
    sql.push(if page.text == MatchText::Ranked {
        // The old project-task ranking searched the project name plus 20000 note characters.
        "CASE WHEN hit->>'kind'='project_task' THEN char_length(hit->>'project')+20001 ELSE 20000 END"
    } else {
        "200"
    })
    .push(")) FROM (");
    for (at, kind) in kinds.iter().enumerate() {
        let required = match *kind {
            "project" => "projects",
            "inbox_task" | "event" | "mail" => "inbox",
            "recording" => "audio",
            "code" => "code",
            "system" | "incident" => "infrastructure",
            // No device holds a right of this name: bookmarks go with `tasks`, as their own routes do.
            "bookmark" => "tasks",
            "household" => "household",
            _ => area(kind)?,
        };
        let mobile_files = tx.session.device.phone_like() && matches!(*kind, "file" | "folder");
        if (mobile_files && !allowed("photos") && !allowed("drive"))
            || (!mobile_files && !allowed(required))
        {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Diese Gerätefähigkeit ist nicht freigegeben.",
            ));
        }
        if at > 0 {
            sql.push(" UNION ALL ");
        }
        sql.push("SELECT to_jsonb(r)||jsonb_build_object('kind',")
            .push_bind((*kind).to_owned())
            .push("::text) AS hit,r.id,r.title,r.updated FROM (")
            .push(selection(kind)?);
        if *kind == "task" && page.task_origin.is_some() {
            sql.push(" AND NOT photo_background AND kind<>'memory_learning' AND ")
                .push(crate::task_read::not_trashed!("tasks"));
            // No run may read a PDF job of Compose. Offered to the reader's fences, each one would split its page
            // until it stands alone: hundreds of them took longer than a tool call lasts.
            if matches!(tx.session.device, crate::access::Device::Worker) {
                sql.push(" AND kind<>'compose_pdf'");
            }
        }
        if mobile_files {
            sql.push(if *kind == "file" {
                " AND CASE WHEN folder_id=ANY(ARRAY(SELECT lumen_photo_folders())) THEN "
            } else {
                " AND CASE WHEN id=ANY(ARRAY(SELECT lumen_photo_folders())) THEN "
            });
            sql.push_bind(allowed("photos"))
                .push(" ELSE ")
                .push_bind(allowed("drive"))
                .push(" END");
        }
        sql.push(") r");
    }
    sql.push(") found WHERE ");
    match page.text {
        MatchText::Words => {
            sql.push("concat_ws(E'\\n',title,hit->>'text') ILIKE ALL(")
                .push_bind(crate::search::patterns(page.query))
                .push(")");
        }
        MatchText::Name => {
            sql.push("strpos(lower(title),lower(")
                .push_bind(page.query)
                .push("))>0");
        }
        MatchText::Ranked => {
            sql.push("TRUE");
        }
    }
    if page.category == "results" {
        sql.push(" AND hit->>'task_kind' IN ('analysis','research','photo_analyze')");
    }
    if let Some(from) = page.from {
        sql.push(" AND updated>=")
            .push_bind(from)
            .push("::timestamptz");
    }
    if let Some(to) = page.to {
        sql.push(" AND updated<")
            .push_bind(to)
            .push("::timestamptz");
    }
    sql.push(" ORDER BY updated DESC,id,hit->>'kind' LIMIT ")
        .push_bind(page.most)
        .push(" OFFSET ")
        .push_bind(page.offset);
    let rows = sql
        .build_query_scalar::<Json<Value>>()
        .fetch_all(tx.connection())
        .await?;
    Ok(rows.into_iter().map(|row| row.0).collect())
}

fn selection(kind: &str) -> Result<&'static str, ApiError> {
    Ok(match kind {
        "note" => "SELECT id,title,updated FROM documents WHERE kind='note' AND NOT deleted",
        "file" => {
            "SELECT id,name AS title,updated FROM files WHERE purpose='user' AND current AND NOT trashed"
        }
        "folder" => {
            "SELECT id,name AS title,created AS updated FROM file_folders WHERE NOT trashed"
        }
        "url" => "SELECT id,title,updated FROM project_web_links",
        "project" => {
            "SELECT id,title,updated,notes AS text,left(notes,200) AS notes FROM project_collections WHERE NOT archived"
        }
        "inbox_task" => {
            "SELECT id,title,updated,done,due FROM inbox_tasks WHERE NOT trashed AND state='ready'"
        }
        "event" => {
            "SELECT e.id,e.payload->>'title' AS title,e.updated,concat_ws(E'\n',e.payload->>'description',e.payload->>'location',(SELECT string_agg(person,', ') FROM jsonb_array_elements_text(coalesce(e.payload->'attendees','[]'::jsonb)) person)) AS text,e.calendar_id,e.payload->>'start' AS start,c.title AS calendar FROM inbox_calendar_events e JOIN inbox_calendars c ON c.id=e.calendar_id WHERE e.payload->>'_trashed' IS DISTINCT FROM 'true'"
        }
        "mail" => {
            "SELECT m.id,coalesce(m.metadata->>'subject','') AS title,m.created AS updated,concat_ws(E'\n',m.metadata->>'sender',m.metadata->>'to',m.metadata->>'cc') AS text,m.metadata->>'sender' AS sender,m.account_id,m.folder,m.uid,m.validity::text AS validity FROM inbox_message_states m JOIN mail_accounts a ON a.id=m.account_id AND NOT a.revoked AND m.updated>to_timestamp(0)"
        }
        "recording" => "SELECT id,title,updated FROM audio_records WHERE NOT archived",
        "code" => "SELECT id,title,updated FROM code_library WHERE NOT archived",
        "system" => "SELECT id,name AS title,created AS updated FROM infrastructure_systems",
        "incident" => "SELECT id,title,opened AS updated FROM infrastructure_incidents",
        "bookmark" => {
            "SELECT id,name AS title,created AS updated FROM bookmarks WHERE deleted IS NULL"
        }
        "household" => "SELECT id,title,updated FROM household WHERE NOT archived",
        "task" => {
            concat!(
                "SELECT id,title,updated,prompt AS text,kind AS task_kind FROM tasks WHERE kind!='assistant' AND NOT dismissed AND ",
                crate::task_read::listed!("tasks")
            )
        }
        "project_task" => {
            "SELECT i.id,i.title,i.updated,i.kind AS task_kind,concat_ws(E'\n',p.title,i.notes) AS text,left(i.notes,200) AS notes,i.project_id,p.title AS project,i.done,i.due FROM project_items i JOIN project_collections p ON p.id=i.project_id WHERE i.kind NOT IN ('project','initiative') AND NOT i.archived AND NOT p.archived"
        }
        "conversation" => {
            concat!(
                "SELECT DISTINCT ON(conversation_id) conversation_id AS id,title,created AS updated FROM tasks WHERE kind='assistant' AND NOT dismissed AND ",
                crate::task_read::listed!("tasks"),
                " AND conversation_id IS NOT NULL ORDER BY conversation_id,created DESC,id DESC"
            )
        }
        _ => return Err(invalid()),
    })
}

pub(crate) fn area(kind: &str) -> Result<&'static str, ApiError> {
    match kind {
        "note" => Ok("notes"),
        "file" | "folder" => Ok("drive"),
        "task" | "conversation" => Ok("tasks"),
        "project_task" | "url" => Ok("projects"),
        _ => Err(invalid()),
    }
}

pub async fn require(tx: &mut RequestTransaction, kind: &str, id: Uuid) -> Result<(), ApiError> {
    let mut area = area(kind)?;
    let grants = tx.project_resource_grants().await?;
    if tx.session.device.phone_like() && matches!(kind, "file" | "folder") {
        let query = if kind == "file" {
            "SELECT lumen_photo_contains(data_owner,folder_id) FROM files WHERE id=$1 AND current AND NOT trashed AND purpose='user'"
        } else {
            "SELECT lumen_photo_contains(data_owner,id) FROM file_folders WHERE id=$1 AND NOT trashed"
        };
        let photo: Option<bool> = sqlx::query_scalar(query)
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
        if photo.ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Inhalt nicht verfügbar oder nicht freigegeben.",
        ))? {
            area = "photos";
        }
    }
    if grants.is_some_and(|v| !v.iter().any(|g| g == area)) {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Gerätefähigkeit ist nicht freigegeben.",
        ));
    }
    Ok(())
}

pub async fn resolve(
    tx: &mut RequestTransaction,
    references: &[(String, Uuid)],
) -> Result<HashMap<(String, Uuid), Value>, ApiError> {
    let grants = tx.project_resource_grants().await?;
    let allowed = |area: &str| grants.as_ref().is_none_or(|v| v.iter().any(|g| g == area));
    let mobile = tx.session.device.phone_like();
    let mut result = HashMap::new();
    for (kind, area, query) in [
        (
            "note",
            "notes",
            "SELECT id,jsonb_build_object('id',id,'title',title,'revision',revision,'ai_allowed',ai_allowed) FROM documents WHERE id=ANY($1) AND kind='note' AND NOT deleted",
        ),
        (
            "file",
            "drive",
            "SELECT a.id,jsonb_build_object('id',f.id,'anchor_id',f.family,'title',f.name,'mime',f.mime,'size',f.size,'revision',f.version) FROM files a JOIN files f ON f.family=a.family AND f.data_owner=a.data_owner WHERE a.id=ANY($1) AND a.purpose='user' AND NOT a.trashed AND f.purpose='user' AND f.current AND NOT f.trashed AND (NOT $2 OR CASE WHEN f.folder_id=ANY(ARRAY(SELECT lumen_photo_folders())) THEN $3 ELSE $4 END)",
        ),
        (
            "folder",
            "drive",
            "SELECT id,jsonb_build_object('id',id,'title',name,'revision',revision) FROM file_folders WHERE id=ANY($1) AND NOT trashed AND (NOT $2 OR CASE WHEN id=ANY(ARRAY(SELECT lumen_photo_folders())) THEN $3 ELSE $4 END)",
        ),
        (
            "task",
            "tasks",
            "SELECT id,jsonb_build_object('id',id,'title',title,'kind',kind,'state',state,'revision',revision) FROM tasks WHERE id=ANY($1) AND (kind!='assistant' OR jsonb_exists(engine_trace,'audio')) AND NOT dismissed",
        ),
        (
            "url",
            "projects",
            "SELECT id,jsonb_build_object('id',id,'title',title,'url',url,'revision',revision) FROM project_web_links WHERE id=ANY($1)",
        ),
        (
            "conversation",
            "tasks",
            "SELECT DISTINCT ON (conversation_id) conversation_id,jsonb_build_object('id',id,'conversation_id',conversation_id,'title',title,'state',state,'revision',revision,'kind',coalesce((SELECT CASE WHEN metadata->>'purpose' IN ('analysis','research') THEN metadata->>'purpose' ELSE 'assistant' END FROM project_chat_contexts WHERE task_id=tasks.id),'assistant')) || coalesce((SELECT jsonb_build_object('format',metadata->'format') FROM project_chat_contexts WHERE task_id=tasks.id AND metadata->>'format' IS NOT NULL),'{}'::jsonb) || coalesce((SELECT jsonb_build_object('output',jsonb_build_object('id',root.id,'title',root.title,'kind',pc.metadata->>'purpose','format',pc.metadata->>'format','state',root.state)) FROM tasks root JOIN project_chat_contexts pc ON pc.task_id=root.id WHERE root.id=tasks.conversation_id AND root.actor_id=lumen_uid() AND pc.metadata->>'format' IS NOT NULL AND NOT root.dismissed),'{}'::jsonb) FROM tasks WHERE conversation_id=ANY($1) AND kind='assistant' AND NOT dismissed ORDER BY conversation_id,created DESC,id DESC",
        ),
        (
            "project_task",
            "projects",
            "SELECT id,jsonb_build_object('id',id,'title',title,'kind',kind,'done',done,'archived',archived,'revision',revision,'project_id',project_id,'state',CASE WHEN done THEN 'completed' ELSE 'open' END) FROM project_items WHERE id=ANY($1) AND kind!='project'",
        ),
        (
            "project",
            "projects",
            "SELECT id,jsonb_build_object('id',id,'title',title,'archived',archived) FROM project_collections WHERE id=ANY($1)",
        ),
        (
            "inbox_task",
            "inbox",
            "SELECT id,jsonb_build_object('id',id,'title',title,'done',done,'due',due) FROM inbox_tasks WHERE id=ANY($1) AND NOT trashed AND state='ready'",
        ),
        (
            "event",
            "inbox",
            "SELECT e.id,jsonb_build_object('id',e.id,'title',e.payload->>'title','start',e.payload->'start','calendar_id',e.calendar_id,'calendar',c.title) FROM inbox_calendar_events e JOIN inbox_calendars c ON c.id=e.calendar_id WHERE e.id=ANY($1) AND e.payload->>'_trashed' IS DISTINCT FROM 'true'",
        ),
        (
            "contact",
            "inbox",
            "SELECT id,jsonb_build_object('id',id,'title',payload->>'name') FROM inbox_contacts WHERE id=ANY($1) AND payload->>'trashed' IS DISTINCT FROM 'true'",
        ),
        (
            "mail_draft",
            "inbox",
            "SELECT d.id,jsonb_build_object('id',d.id,'title',coalesce(nullif(d.subject,''),d.recipients->>0,'')) FROM mail_drafts d JOIN mail_accounts a ON a.id=d.account_id WHERE d.id=ANY($1) AND NOT a.revoked AND d.state<>'declined'",
        ),
        (
            "reminder",
            "notifications",
            "SELECT reminder_key,jsonb_build_object('id',reminder_key,'title',left(title,300),'due',snoozed_until,'done',resolved,'archived',archived) FROM notifications WHERE reminder_key=ANY($1) AND user_id=lumen_uid()",
        ),
        (
            "mail",
            "inbox",
            "SELECT m.id,jsonb_build_object('id',m.id,'title',coalesce(m.metadata->>'subject',''),'sender',m.metadata->>'sender') FROM inbox_message_states m JOIN mail_accounts a ON a.id=m.account_id AND NOT a.revoked WHERE m.id=ANY($1)",
        ),
        (
            "recording",
            "audio",
            "SELECT id,jsonb_build_object('id',id,'title',title) FROM audio_records WHERE id=ANY($1) AND NOT archived",
        ),
        (
            "code",
            "code",
            "SELECT id,jsonb_build_object('id',id,'title',title,'type',kind) FROM code_library WHERE id=ANY($1) AND NOT archived",
        ),
        (
            "system",
            "infrastructure",
            "SELECT id,jsonb_build_object('id',id,'title',name,'location',location) FROM infrastructure_systems WHERE id=ANY($1)",
        ),
        (
            "incident",
            "infrastructure",
            "SELECT id,card FROM lumen_chat_incidents($1)",
        ),
        (
            "bookmark",
            "tasks",
            "SELECT id,jsonb_build_object('id',id,'title',name,'url',url) FROM bookmarks WHERE id=ANY($1) AND deleted IS NULL",
        ),
        (
            "household",
            "household",
            "SELECT id,jsonb_build_object('id',id,'title',title,'type',kind,'due',due) FROM household WHERE id=ANY($1) AND NOT archived",
        ),
        (
            "routine",
            "tasks",
            "SELECT id,jsonb_build_object('id',id,'title',name) FROM routines WHERE id=ANY($1)",
        ),
        (
            "mail_account",
            "inbox",
            "SELECT id,jsonb_build_object('id',id,'title',title) FROM mail_accounts WHERE id=ANY($1) AND NOT revoked",
        ),
        (
            "memory",
            "memory",
            "SELECT id,jsonb_build_object('id',id,'title',title) FROM documents WHERE id=ANY($1) AND kind='memory' AND NOT deleted",
        ),
    ] {
        let ids = references
            .iter()
            .filter(|(k, _)| k == kind)
            .map(|(_, id)| *id)
            .collect::<Vec<_>>();
        if ids.is_empty()
            || (!allowed(area)
                && !(mobile && matches!(kind, "file" | "folder") && allowed("photos")))
        {
            continue;
        }
        let rows: Vec<(Uuid, Json<Value>)> = if matches!(kind, "file" | "folder") {
            sqlx::query_as(query)
                .bind(&ids)
                .bind(mobile)
                .bind(allowed("photos"))
                .bind(allowed("drive"))
                .fetch_all(tx.connection())
                .await?
        } else {
            sqlx::query_as(query)
                .bind(&ids)
                .fetch_all(tx.connection())
                .await?
        };
        for (id, value) in rows {
            result.insert((kind.to_owned(), id), value.0);
        }
    }
    Ok(result)
}
