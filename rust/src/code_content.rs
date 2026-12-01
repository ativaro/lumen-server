//! Exact metadata selections for saved Code sources; resolving a snapshot never grants its contents.
use crate::{
    access::RequestTransaction,
    api::{ApiError, invalid},
    project_collections, project_source,
};
use axum::http::StatusCode;
use serde_json::{Value, json};
use sqlx::types::Json;
use std::collections::BTreeSet;
use uuid::Uuid;

pub(crate) fn changed() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Die ausgewählten Inhalte wurden geändert oder sind nicht mehr freigegeben.",
    )
}
pub(crate) fn signature(value: &Value) -> String {
    crate::file_upload::python_digest(&crate::file_upload::python_compact(value))
}
fn id(value: &Value) -> Result<Uuid, ApiError> {
    value
        .as_str()
        .ok_or_else(invalid)?
        .parse()
        .map_err(|_| invalid())
}
fn stamp(value: &Value) -> Result<jiff::Timestamp, ApiError> {
    value
        .as_str()
        .ok_or_else(invalid)?
        .replace(' ', "T")
        .parse()
        .map_err(|_| invalid())
}
fn too_many() -> ApiError {
    ApiError(
        StatusCode::PAYLOAD_TOO_LARGE,
        "Zu viele Inhalte. Bitte die Auswahl eingrenzen.",
    )
}

// Python's picker errors; `resolve` maps them to the native snapshot errors.
const ARCHIVED: &str = "Das Quellprojekt ist archiviert.";
const INBOX_GONE: &str = "Eine ausgewählte Inbox-Aufgabe ist nicht mehr verfügbar.";
const TASK_GONE: &str =
    "Eine ausgewählte Aufgabe ist nicht mehr freigegeben oder gehört nicht zum Projekt.";
const CONVERSATION_UNLINKED: &str = "Dieses Gespräch gehört nicht mehr zum gewählten Projekt.";
const CONVERSATION_GONE: &str = "Das ausgewählte Gespräch ist nicht mehr freigegeben.";
const SOURCE_UNLINKED: &str = "Diese Quelle gehört nicht mehr zum gewählten Projekt.";
const URL_GONE: &str = "Die Webadresse ist nicht mehr freigegeben.";
const SOURCE_GONE: &str = "Die ausgewählte Quelle ist nicht mehr freigegeben.";
const SELECTION: [&str; 8] = [
    ARCHIVED,
    INBOX_GONE,
    TASK_GONE,
    CONVERSATION_UNLINKED,
    CONVERSATION_GONE,
    SOURCE_UNLINKED,
    URL_GONE,
    SOURCE_GONE,
];
const INBOX_LARGE: &str = "Höchstens 500 persönliche Aufgaben auswählen.";
const TASKS_LARGE: &str = "Zu viele Aufgaben. Bitte ein Projekt oder einzelne Aufgaben auswählen.";
const CONVERSATIONS_LARGE: &str = "Bitte die Gesprächsauswahl weiter eingrenzen.";
const MESSAGES_LARGE: &str =
    "Mehr als fünfzig Gesprächsbeiträge. Bitte neue Beiträge statt des ganzen Verlaufs wählen.";
const SOURCES_LARGE: &str = "Bitte die Quellenauswahl weiter eingrenzen.";
const BLOCK_LARGE: &str =
    "Mehr als fünfzig Inhalte in einem Baustein. Bitte die Auswahl eingrenzen.";
const LARGE: [&str; 6] = [
    INBOX_LARGE,
    TASKS_LARGE,
    CONVERSATIONS_LARGE,
    MESSAGES_LARGE,
    SOURCES_LARGE,
    BLOCK_LARGE,
];
fn gone(text: &'static str) -> ApiError {
    ApiError(StatusCode::FORBIDDEN, text)
}
fn conflict(text: &'static str) -> ApiError {
    ApiError(StatusCode::CONFLICT, text)
}
fn large(text: &'static str) -> ApiError {
    ApiError(StatusCode::PAYLOAD_TOO_LARGE, text)
}
fn stored(error: ApiError) -> ApiError {
    if SELECTION.contains(&error.1) {
        changed()
    } else if LARGE.contains(&error.1) {
        too_many()
    } else {
        error
    }
}

pub(crate) async fn device(
    tx: &mut RequestTransaction,
    device: Uuid,
    areas: &[&str],
) -> Result<(), ApiError> {
    let actor = tx.session.id;
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let allowed:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM devices d WHERE d.id=$1 AND d.user_id=$2 AND NOT d.revoked AND $3::text[] <@ d.capabilities AND (d.kind!='mobile' OR EXISTS(SELECT 1 FROM sessions s WHERE s.device_id=d.id AND s.expires>clock_timestamp())) FOR SHARE)")
        .bind(device).bind(actor).bind(areas).fetch_one(tx.connection()).await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    if !allowed {
        return Err(ApiError(StatusCode::FORBIDDEN, crate::task_read::DENIED));
    }
    Ok(())
}

#[derive(Clone, Copy, Default)]
pub(crate) struct Principal {
    pub device: Option<Uuid>,
    pub bound: bool,
}
impl Principal {
    pub async fn area(&self, tx: &mut RequestTransaction, area: &str) -> Result<(), ApiError> {
        let Some(device) = self.device else {
            return Ok(());
        };
        if self.bound {
            sqlx::query("SELECT lumen_lock_code_area($1,$2)")
                .bind(device)
                .bind(area)
                .execute(tx.connection())
                .await
                .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
        } else {
            self::device(tx, device, &[area]).await?;
        }
        Ok(())
    }
    /// The picker also holds the plain device capability of a bound note, as Python's grant did.
    pub(crate) async fn pick(
        &self,
        tx: &mut RequestTransaction,
        kind: &str,
    ) -> Result<(), ApiError> {
        if self.bound && kind == "note" {
            self.area(tx, "notes").await.map_err(|e| {
                if e.0 == StatusCode::FORBIDDEN {
                    ApiError(
                        StatusCode::FORBIDDEN,
                        "Diese Gerätefähigkeit ist nicht freigegeben.",
                    )
                } else {
                    e
                }
            })?;
        }
        Ok(())
    }
    pub(crate) async fn source(
        &self,
        tx: &mut RequestTransaction,
        kind: &str,
        identity: Uuid,
    ) -> Result<(), ApiError> {
        self.area(
            tx,
            match kind {
                "note" if self.bound => "memory",
                "note" => "notes",
                "file" => "drive",
                "conversation" => "tasks",
                "url" => "projects",
                _ => return Err(invalid()),
            },
        )
        .await?;
        if self.bound && kind == "file" {
            self.area(tx, "artifacts").await?;
            let photo:Option<bool>=sqlx::query_scalar("SELECT lumen_photo_contains(data_owner,folder_id) FROM files WHERE id=$1 AND NOT trashed").bind(identity).fetch_optional(tx.connection()).await?;
            if photo == Some(true) {
                self.area(tx, "photos").await?;
            }
        }
        Ok(())
    }
}

pub(crate) fn validate(blocks: &Value) -> Result<&Vec<Value>, ApiError> {
    let blocks = blocks
        .as_array()
        .filter(|v| (1..=6).contains(&v.len()))
        .ok_or_else(invalid)?;
    for b in blocks {
        let o = b.as_object().ok_or_else(invalid)?;
        let kind = b["kind"].as_str().ok_or_else(invalid)?;
        if kind == "text" {
            if o.keys().any(|k| !["kind", "text"].contains(&k.as_str()))
                || b["text"]
                    .as_str()
                    .is_none_or(|s| s.contains('\0') || s.chars().count() > 8000)
            {
                return Err(invalid());
            }
            continue;
        }
        if o.keys()
            .any(|k| !["kind", "scope", "project_id", "ids", "refs"].contains(&k.as_str()))
        {
            return Err(invalid());
        }
        let scopes: &[&str] = match kind {
            "inbox_tasks" | "tasks" => &["open", "due", "selected"],
            "conversations" => &["new", "all"],
            "sources" => &["selected"],
            "changes" => &["new"],
            _ => return Err(invalid()),
        };
        if !scopes.contains(&b["scope"].as_str().unwrap_or("")) {
            return Err(invalid());
        }
        if !b["project_id"].is_null() {
            id(&b["project_id"])?;
            if kind == "inbox_tasks" {
                return Err(invalid());
            }
        }
        for key in ["ids", "refs"] {
            let empty = vec![];
            let values = match b.get(key) {
                None => &empty,
                Some(v) => v.as_array().ok_or_else(invalid)?,
            };
            let mut seen = BTreeSet::new();
            if values.len() > 20 {
                return Err(invalid());
            }
            for value in values {
                let identity = if key == "ids" {
                    id(value)?.to_string()
                } else {
                    if value.as_object().is_none_or(|o| o.len() != 2)
                        || !matches!(value["kind"].as_str(), Some("file" | "note" | "url"))
                    {
                        return Err(invalid());
                    }
                    format!("{}:{}", value["kind"], id(&value["id"])?)
                };
                if !seen.insert(identity) {
                    return Err(invalid());
                }
            }
            if !values.is_empty()
                && (key == "refs" && kind != "sources"
                    || key == "ids" && matches!(kind, "sources" | "changes"))
            {
                return Err(invalid());
            }
        }
    }
    Ok(blocks)
}

async fn project(
    tx: &mut RequestTransaction,
    principal: Principal,
    identity: Uuid,
) -> Result<Value, ApiError> {
    principal.area(tx, "projects").await?;
    let row = project_collections::current(tx, identity).await?;
    if row["archived"] == true {
        return Err(conflict(ARCHIVED));
    }
    Ok(json!({"title":row["title"],"revision":row["revision"]}))
}
async fn rows(
    tx: &mut RequestTransaction,
    sql: &'static str,
    project: Option<Uuid>,
) -> Result<Vec<Value>, ApiError> {
    let values: Vec<Json<Value>> = sqlx::query_scalar(sql)
        .bind(project)
        .fetch_all(tx.connection())
        .await?;
    Ok(values.into_iter().map(crate::drive::public_row).collect())
}
async fn tasks(
    tx: &mut RequestTransaction,
    principal: Principal,
    project: Option<Uuid>,
) -> Result<Vec<Value>, ApiError> {
    principal.area(tx, "projects").await?;
    rows(tx,"SELECT jsonb_build_object('id',i.id,'project_id',i.project_id,'title',i.title,'due',i.due,'revision',i.revision,'updated',greatest(i.updated,r.updated),'state',CASE WHEN i.done THEN 'completed' ELSE coalesce(r.state,'open') END) FROM project_items i JOIN project_collections p ON p.id=i.project_id LEFT JOIN LATERAL (SELECT state,updated FROM lumen_project_run_states(i.project_id) WHERE item_id=i.id) r ON true WHERE i.kind NOT IN ('project','initiative') AND NOT i.archived AND NOT p.archived AND (($1::uuid IS NOT NULL AND i.project_id=$1) OR ($1::uuid IS NULL AND p.owner_id=lumen_uid())) ORDER BY i.updated DESC,i.id LIMIT 1001",project).await
}

pub(crate) async fn reference(
    tx: &mut RequestTransaction,
    principal: Principal,
    value: &Value,
    project: Option<Uuid>,
    picker: bool,
) -> Result<Value, ApiError> {
    let identity = id(&value["id"])?;
    let kind = value["kind"].as_str().ok_or_else(invalid)?;
    if picker {
        principal.pick(tx, kind).await?;
    }
    principal.source(tx, kind, identity).await?;
    if kind == "url" {
        let row:Option<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'kind','url','title',title,'revision',revision,'url',url,'updated',updated) FROM project_web_links WHERE id=$1").bind(identity).fetch_optional(tx.connection()).await?;
        if let Some(project) = project {
            let linked:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM project_collection_links WHERE project_id=$1 AND kind='url' AND resource_id=$2)").bind(project).bind(identity).fetch_one(tx.connection()).await?;
            if !linked {
                return Err(gone(SOURCE_UNLINKED));
            }
        }
        let mut row =
            crate::drive::public_row(row.ok_or(ApiError(StatusCode::NOT_FOUND, URL_GONE))?);
        if let Some(s) = row["updated"].as_str() {
            row["updated"] = json!(s.replacen('T', " ", 1));
        }
        return Ok(row);
    }
    let query = match kind {
        "note" => {
            "SELECT jsonb_build_object('id',id,'kind','note','title',title,'revision',revision,'updated',updated,'mode','reference') FROM documents WHERE id=$1 AND kind='note' AND NOT deleted"
        }
        "file" => {
            "SELECT jsonb_build_object('id',f.id,'kind','file','title',f.name,'revision',f.version,'updated',f.updated,'mode','reference') FROM files a JOIN files f ON f.family=a.family AND f.data_owner=a.data_owner WHERE a.id=$1 AND a.purpose='user' AND NOT a.trashed AND f.purpose='user' AND f.current AND NOT f.trashed"
        }
        _ => return Err(invalid()),
    };
    let row: Option<Json<Value>> = sqlx::query_scalar(query)
        .bind(identity)
        .fetch_optional(tx.connection())
        .await?;
    let mut row =
        crate::drive::public_row(row.ok_or(ApiError(StatusCode::NOT_FOUND, SOURCE_GONE))?);
    let resolved = id(&row["id"])?;
    principal.source(tx, kind, resolved).await?;
    let source = project_source::Source {
        id: resolved,
        kind: kind.to_owned(),
        revision: row["revision"].clone(),
    };
    project_source::check(
        tx,
        project,
        &source,
        row["revision"].as_i64().ok_or_else(invalid)?,
    )
    .await?;
    if let Some(s) = row["updated"].as_str() {
        row["updated"] = json!(s.replacen('T', " ", 1));
    }
    Ok(row)
}

async fn conversations(
    tx: &mut RequestTransaction,
    principal: Principal,
    project: Option<Uuid>,
) -> Result<Vec<Value>, ApiError> {
    principal.area(tx, "tasks").await?;
    rows(tx,concat!("SELECT to_jsonb(c) FROM (SELECT DISTINCT ON(t.conversation_id) t.conversation_id AS id,t.title,t.created AS updated FROM tasks t WHERE t.kind='assistant' AND t.state='completed' AND NOT t.dismissed AND ", crate::task_read::listed!("t"), " AND t.conversation_id IS NOT NULL AND (($1::uuid IS NULL AND t.actor_id=lumen_uid()) OR EXISTS(SELECT 1 FROM project_collection_links l WHERE l.project_id=$1 AND l.kind='conversation' AND l.resource_id=t.conversation_id)) ORDER BY t.conversation_id,t.created DESC,t.id DESC) c ORDER BY updated DESC,id LIMIT 51"),project).await
}
async fn sources(
    tx: &mut RequestTransaction,
    principal: Principal,
    project: Option<Uuid>,
    picker: bool,
) -> Result<Vec<Value>, ApiError> {
    let values=rows(tx,"SELECT to_jsonb(s) FROM (SELECT d.id,'note' AS kind,d.title,d.revision,d.updated FROM documents d WHERE d.kind='note' AND NOT d.deleted AND (($1::uuid IS NULL AND d.author_id=lumen_uid()) OR EXISTS(SELECT 1 FROM project_collection_links l WHERE l.project_id=$1 AND l.kind='note' AND l.resource_id=d.id)) UNION ALL SELECT f.id,'file',f.name,f.version,f.updated FROM files f WHERE f.purpose='user' AND f.current AND NOT f.trashed AND (($1::uuid IS NULL AND f.author_id=lumen_uid()) OR EXISTS(SELECT 1 FROM project_collection_links l JOIN files a ON a.id=l.resource_id WHERE l.project_id=$1 AND l.kind='file' AND a.family=f.family AND a.data_owner=f.data_owner AND NOT a.trashed)) UNION ALL SELECT w.id,'url',w.title,w.revision,w.updated FROM project_web_links w WHERE (($1::uuid IS NULL AND w.owner_id=lumen_uid()) OR EXISTS(SELECT 1 FROM project_collection_links l WHERE l.project_id=$1 AND l.kind='url' AND l.resource_id=w.id))) s ORDER BY updated DESC,kind,id LIMIT 51",project).await?;
    if values.len() > 50 {
        return Err(large(SOURCES_LARGE));
    }
    let mut result = Vec::new();
    for row in values {
        // Eligibility failures stay local to this candidate, including aborted SQL policy checks.
        sqlx::query("SAVEPOINT code_source_candidate")
            .execute(tx.connection())
            .await?;
        let checked = reference(tx, principal, &row, project, picker).await;
        if checked.is_err() {
            sqlx::query("ROLLBACK TO SAVEPOINT code_source_candidate")
                .execute(tx.connection())
                .await?;
        }
        sqlx::query("RELEASE SAVEPOINT code_source_candidate")
            .execute(tx.connection())
            .await?;
        match checked {
            Ok(_) => {
                if row["kind"] == "file" {
                    let file: Json<Value> = sqlx::query_scalar(
                        "SELECT jsonb_build_object('name',name,'mime',mime) FROM files WHERE id=$1",
                    )
                    .bind(id(&row["id"])?)
                    .fetch_one(tx.connection())
                    .await?;
                    if !crate::document_source::capability(&file.0).supported {
                        continue;
                    }
                }
                result.push(row);
            }
            Err(e)
                if matches!(
                    e.0,
                    StatusCode::FORBIDDEN | StatusCode::NOT_FOUND | StatusCode::CONFLICT
                ) => {}
            Err(e) => return Err(e),
        }
    }
    Ok(result)
}

/// Resolves a stored snapshot; every vanished selection reports changed content.
pub(crate) async fn resolve(
    tx: &mut RequestTransaction,
    principal: Principal,
    blocks: &Value,
    since: &Value,
    until: &Value,
    zone: &str,
) -> Result<Value, ApiError> {
    select(tx, principal, blocks, since, until, zone, false)
        .await
        .map_err(stored)
}

/// Resolves a selection; the picker keeps Python's selection errors and source grants.
pub(crate) async fn select(
    tx: &mut RequestTransaction,
    principal: Principal,
    blocks: &Value,
    since: &Value,
    until: &Value,
    zone: &str,
    picker: bool,
) -> Result<Value, ApiError> {
    let blocks = validate(blocks)?;
    let until = stamp(until)?;
    let since = if since.is_null() {
        None
    } else {
        Some(stamp(since)?)
    };
    let today = jiff::tz::TimeZone::get(zone)
        .map_err(|_| invalid())?
        .to_datetime(until)
        .date();
    let upcoming = today
        .checked_add(jiff::Span::new().days(7))
        .map_err(|_| invalid())?;
    let mut projects = serde_json::Map::new();
    let ids = blocks
        .iter()
        .filter_map(|v| v["project_id"].as_str())
        .collect::<BTreeSet<_>>();
    for identity in ids {
        projects.insert(
            identity.to_owned(),
            project(tx, principal, identity.parse().map_err(|_| invalid())?).await?,
        );
    }
    let mut groups = Vec::new();
    let mut refs = Vec::new();
    for block in blocks {
        let kind = block["kind"].as_str().ok_or_else(invalid)?;
        let project_id = block["project_id"]
            .as_str()
            .map(|v| v.parse::<Uuid>())
            .transpose()
            .map_err(|_| invalid())?;
        let scope = block["scope"].as_str().unwrap_or("");
        let empty = vec![];
        let selected = block["ids"].as_array().unwrap_or(&empty);
        let mut items = Vec::new();
        if kind == "text" {
            items.push(json!({"kind":"text","text":block["text"]}));
        }
        if kind == "inbox_tasks" {
            principal.area(tx, "inbox").await?;
            sqlx::query("SELECT lumen_lock_inbox_task($1)")
                .bind(principal.device)
                .execute(tx.connection())
                .await
                .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
            let rows:Vec<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('kind','inbox_task','id',id,'title',title,'due',due,'revision',revision,'updated',updated,'state',CASE WHEN done THEN 'completed' ELSE 'open' END) FROM inbox_tasks WHERE state='ready' AND NOT trashed ORDER BY due NULLS LAST,created,id LIMIT 501").fetch_all(tx.connection()).await?;
            if rows.len() > 500 {
                return Err(large(INBOX_LARGE));
            }
            if scope == "selected"
                && selected
                    .iter()
                    .any(|i| !rows.iter().any(|r| r.0["id"] == *i))
            {
                return Err(gone(INBOX_GONE));
            }
            for row in rows {
                let row = crate::drive::public_row(row);
                let due = row["due"]
                    .as_str()
                    .map(|v| v.parse::<jiff::civil::Date>())
                    .transpose()
                    .map_err(|_| invalid())?;
                if row["state"] != "completed"
                    && (scope == "open"
                        || scope == "selected" && selected.contains(&row["id"])
                        || scope == "due" && due.is_some_and(|v| v <= upcoming))
                {
                    items.push(row);
                }
            }
        }
        if matches!(kind, "tasks" | "changes") {
            let rows = tasks(tx, principal, project_id).await?;
            if rows.len() > 1000 {
                return Err(large(TASKS_LARGE));
            }
            for row in rows {
                let due = row["due"]
                    .as_str()
                    .map(|v| v.parse::<jiff::civil::Date>())
                    .transpose()
                    .map_err(|_| invalid())?;
                let modified = stamp(&row["updated"])?;
                let keep = if kind == "changes" {
                    modified <= until && since.is_none_or(|s| modified > s)
                } else {
                    match scope {
                        "selected" => selected.contains(&row["id"]),
                        "open" => row["state"] != "completed",
                        "due" => {
                            row["state"] != "completed"
                                && due.is_some_and(|v| today <= v && v <= upcoming)
                        }
                        _ => false,
                    }
                };
                if keep {
                    let mut row = row;
                    row["kind"] = json!("task");
                    items.push(row);
                }
            }
            if kind == "tasks"
                && scope == "selected"
                && selected
                    .iter()
                    .any(|i| !items.iter().any(|r| r["id"] == *i))
            {
                return Err(gone(TASK_GONE));
            }
        }
        if matches!(kind, "conversations" | "changes") {
            principal.area(tx, "tasks").await?;
            let identities = if kind == "changes" {
                let rows = conversations(tx, principal, project_id).await?;
                if rows.len() > 50 {
                    return Err(large(CONVERSATIONS_LARGE));
                }
                rows.into_iter().map(|v| v["id"].clone()).collect()
            } else {
                selected.clone()
            };
            for identity in identities {
                let conversation = id(&identity)?;
                if let Some(project) = project_id {
                    let linked:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM project_collection_links WHERE project_id=$1 AND kind='conversation' AND resource_id=$2)").bind(project).bind(conversation).fetch_one(tx.connection()).await?;
                    if !linked {
                        return Err(gone(CONVERSATION_UNLINKED));
                    }
                }
                let from = if kind == "changes" || scope == "new" {
                    since
                } else {
                    None
                };
                let rows:Vec<Json<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'kind','conversation','revision',context_revision,'mode','reference','title',title,'conversation_id',$1::uuid) FROM tasks WHERE conversation_id=$1 AND kind='assistant' AND state='completed' AND NOT dismissed AND updated<=$2::text::timestamptz AND ($3::text IS NULL OR updated>$3::text::timestamptz) ORDER BY created,id LIMIT 51").bind(conversation).bind(until.to_string()).bind(from.map(|v|v.to_string())).fetch_all(tx.connection()).await?;
                if rows.len() > 50 {
                    return Err(large(MESSAGES_LARGE));
                }
                if rows.is_empty() {
                    let exists:bool=sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks WHERE conversation_id=$1 AND kind='assistant' AND state='completed' AND NOT dismissed)").bind(conversation).fetch_one(tx.connection()).await?;
                    if !exists {
                        return Err(gone(CONVERSATION_GONE));
                    }
                }
                for Json(row) in rows {
                    let identity = id(&row["id"])?;
                    principal.source(tx, "conversation", identity).await?;
                    project_source::check(
                        tx,
                        None,
                        &project_source::Source {
                            id: identity,
                            kind: "conversation".into(),
                            revision: row["revision"].clone(),
                        },
                        row["revision"].as_i64().ok_or_else(invalid)?,
                    )
                    .await?;
                    refs.push(row.clone());
                    items.push(row);
                }
            }
        }
        if matches!(kind, "sources" | "changes") {
            let values = if kind == "changes" {
                sources(tx, principal, project_id, picker).await?
            } else {
                block["refs"].as_array().unwrap_or(&empty).clone()
            };
            for value in values {
                let row = reference(tx, principal, &value, project_id, picker).await?;
                let modified = stamp(&row["updated"])?;
                if kind == "changes" && (modified > until || since.is_some_and(|s| modified <= s)) {
                    continue;
                }
                refs.push(row.clone());
                items.push(row);
            }
        }
        if items.len() > if kind == "inbox_tasks" { 500 } else { 50 } {
            return Err(large(BLOCK_LARGE));
        }
        let missing = items
            .iter()
            .filter_map(|v| v["project_id"].as_str())
            .filter(|s| !projects.contains_key(*s))
            .map(str::to_owned)
            .collect::<BTreeSet<_>>();
        for identity in missing {
            projects.insert(
                identity.clone(),
                project(tx, principal, identity.parse().map_err(|_| invalid())?).await?,
            );
        }
        groups.push(json!({"kind":kind,"project_id":project_id,"items":items}));
    }
    let value = json!({"groups":groups,"projects":projects});
    Ok(
        json!({"groups":value["groups"],"projects":value["projects"],"refs":refs,"signature":signature(&value)}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn stored_snapshots_keep_the_native_errors() {
        for text in SELECTION {
            let error = stored(gone(text));
            assert_eq!((error.0, error.1), (changed().0, changed().1));
        }
        for text in LARGE {
            assert_eq!(stored(large(text)).1, too_many().1);
        }
        assert_eq!(stored(gone("andere")).1, "andere");
    }
    #[test]
    fn blocks_reject_ambiguous_sources_and_keep_the_existing_signature() {
        let good = json!([{"kind":"text","text":"Grüße 🦀"},{"kind":"tasks","scope":"due"}]);
        assert!(validate(&good).is_ok());
        for value in [
            json!([]),
            json!([{"kind":"text","text":"x","path":"/"}]),
            json!([{"kind":"tasks","scope":"all"}]),
            json!([{"kind":"sources","scope":"selected","refs":[{"kind":"note","id":Uuid::nil(),"revision":1}]}]),
        ] {
            assert!(validate(&value).is_err());
        }
        assert_eq!(
            signature(&json!({"text":"Grüße 🦀"})),
            "4033ef5c8be1475055967a70800a80a51b9a3ae6acae1ed077ebab05e796f6be"
        );
    }
}
