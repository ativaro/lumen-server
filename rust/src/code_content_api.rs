//! Code content picker: a paged catalogue and a metadata-only preview through the native resolver.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    code_content::Principal,
    code_library::{Route, begin, bound},
};
use axum::{
    Json,
    extract::{Query, Request, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;

const PAGE: usize = 50;

type Rows<'q> =
    sqlx::query::QueryScalar<'q, sqlx::Postgres, SqlJson<Value>, sqlx::postgres::PgArguments>;

async fn rows(tx: &mut RequestTransaction, query: Rows<'_>) -> Result<Vec<Value>, ApiError> {
    let values = query.fetch_all(tx.connection()).await?;
    Ok(values.into_iter().map(crate::drive::public_row).collect())
}

fn page(mut rows: Vec<Value>, offset: usize) -> Value {
    let next = (rows.len() > offset + PAGE).then_some(offset + PAGE);
    let items: Vec<Value> = rows.drain(offset.min(rows.len())..).take(PAGE).collect();
    json!({"items":items,"next_offset":next})
}

fn window(mut rows: Vec<Value>, offset: usize) -> Value {
    let next = (rows.len() > PAGE).then_some(offset + PAGE);
    rows.truncate(PAGE);
    json!({"items":rows,"next_offset":next})
}

/// Hidden when the caller may not read it; shown but ineligible when Code cannot read its content.
async fn visible(
    tx: &mut RequestTransaction,
    principal: Principal,
    row: &Value,
) -> Result<bool, ApiError> {
    let kind = row["kind"].as_str().ok_or_else(invalid)?;
    let identity: Uuid = row["id"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(invalid)?;
    sqlx::query("SAVEPOINT code_content_candidate")
        .execute(tx.connection())
        .await?;
    let checked = match principal.pick(tx, kind).await {
        Ok(()) => principal.source(tx, kind, identity).await,
        Err(e) => Err(e),
    };
    if checked.is_err() {
        sqlx::query("ROLLBACK TO SAVEPOINT code_content_candidate")
            .execute(tx.connection())
            .await?;
    }
    sqlx::query("RELEASE SAVEPOINT code_content_candidate")
        .execute(tx.connection())
        .await?;
    match checked {
        Ok(()) => Ok(true),
        Err(e)
            if matches!(
                e.0,
                StatusCode::FORBIDDEN | StatusCode::NOT_FOUND | StatusCode::CONFLICT
            ) =>
        {
            Ok(false)
        }
        Err(e) => Err(e),
    }
}

async fn eligible(tx: &mut RequestTransaction, row: &Value) -> Result<bool, ApiError> {
    let identity: Uuid = row["id"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or_else(invalid)?;
    Ok(match row["kind"].as_str() {
        Some("url") => true,
        Some("note") => sqlx::query_scalar::<_, bool>(
            "SELECT ai_allowed FROM documents WHERE id=$1 AND kind='note' AND NOT deleted AND revision=$2::bigint",
        )
        .bind(identity)
        .bind(row["revision"].as_i64())
        .fetch_optional(tx.connection())
        .await?
            == Some(true),
        Some("file") => {
            let file: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('name',name,'mime',mime) FROM files WHERE id=$1 AND NOT trashed AND version=$2::bigint")
                .bind(identity)
                .bind(row["revision"].as_i64())
                .fetch_optional(tx.connection())
                .await?;
            file.is_some_and(|f| crate::document_source::capability(&f.0).supported)
        }
        _ => false,
    })
}

const PROJECTS: &str = "SELECT jsonb_build_object('id',id,'title',title,'revision',revision) FROM project_collections WHERE NOT archived ORDER BY updated DESC,id LIMIT 51 OFFSET $1";
const TASKS: &str = "SELECT jsonb_build_object('id',i.id,'project_id',i.project_id,'title',i.title,'notes',i.notes,'goal',i.goal,'due',i.due,'revision',i.revision,'updated',greatest(i.updated,r.updated),'state',CASE WHEN i.done THEN 'completed' ELSE coalesce(r.state,'open') END) FROM project_items i JOIN project_collections p ON p.id=i.project_id LEFT JOIN LATERAL (SELECT state,updated FROM lumen_project_run_states(i.project_id) WHERE item_id=i.id) r ON true WHERE i.kind NOT IN ('project','initiative') AND NOT i.archived AND NOT p.archived AND (($1::uuid IS NOT NULL AND i.project_id=$1) OR ($1::uuid IS NULL AND p.owner_id=lumen_uid())) ORDER BY i.updated DESC,i.id LIMIT 1001";
const INBOX: &str = "SELECT jsonb_build_object('id',id,'title',title,'due',due,'revision',revision,'updated',updated,'state',CASE WHEN done THEN 'completed' ELSE 'open' END) FROM inbox_tasks WHERE state='ready' AND NOT trashed ORDER BY due NULLS LAST,created,id LIMIT 501";
const CONVERSATIONS: &str = concat!(
    "SELECT to_jsonb(c) FROM (SELECT DISTINCT ON(t.conversation_id) t.conversation_id AS id,t.title,t.created AS updated FROM tasks t WHERE t.kind='assistant' AND t.state='completed' AND NOT t.dismissed AND ",
    crate::task_read::listed!("t"),
    " AND t.conversation_id IS NOT NULL AND (($1::uuid IS NULL AND t.actor_id=lumen_uid()) OR EXISTS(SELECT 1 FROM project_collection_links l WHERE l.project_id=$1 AND l.kind='conversation' AND l.resource_id=t.conversation_id)) ORDER BY t.conversation_id,t.created DESC,t.id DESC) c ORDER BY updated DESC,id LIMIT 51 OFFSET $2"
);
const SOURCES: &str = "SELECT to_jsonb(s) FROM (SELECT d.id,'note' AS kind,d.title,d.revision,d.updated FROM documents d WHERE d.kind='note' AND NOT d.deleted AND (($1::uuid IS NULL AND d.author_id=lumen_uid()) OR EXISTS(SELECT 1 FROM project_collection_links l WHERE l.project_id=$1 AND l.kind='note' AND l.resource_id=d.id)) UNION ALL SELECT f.id,'file',f.name,f.version,f.updated FROM files f WHERE f.purpose='user' AND f.current AND NOT f.trashed AND (($1::uuid IS NULL AND f.author_id=lumen_uid()) OR EXISTS(SELECT 1 FROM project_collection_links l JOIN files a ON a.id=l.resource_id WHERE l.project_id=$1 AND l.kind='file' AND a.family=f.family AND a.data_owner=f.data_owner AND NOT a.trashed)) UNION ALL SELECT w.id,'url',w.title,w.revision,w.updated FROM project_web_links w WHERE (($1::uuid IS NULL AND w.owner_id=lumen_uid()) OR EXISTS(SELECT 1 FROM project_collection_links l WHERE l.project_id=$1 AND l.kind='url' AND l.resource_id=w.id))) s ORDER BY updated DESC,kind,id LIMIT 51 OFFSET $2";

pub(crate) async fn catalog(
    State(db): State<Database>,
    Query(params): Query<HashMap<String, String>>,
    headers: HeaderMap,
    uri: Uri,
) -> Result<Json<Value>, ApiError> {
    let kind = params.get("kind").map(String::as_str).ok_or_else(invalid)?;
    if !matches!(
        kind,
        "projects" | "tasks" | "inbox_tasks" | "conversations" | "sources"
    ) {
        return Err(invalid());
    }
    let project = params
        .get("project_id")
        .map(|v| v.parse::<Uuid>().map_err(|_| invalid()))
        .transpose()?;
    let offset = params
        .get("offset")
        .map(|v| v.parse::<usize>().map_err(|_| invalid()))
        .transpose()?
        .unwrap_or(0);
    if offset > 5000 {
        return Err(invalid());
    }
    if kind == "inbox_tasks" && project.is_some() {
        return Err(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Persönliche Aufgaben haben kein Quellprojekt.",
        ));
    }
    let mut tx = begin(&db, &headers, &Method::GET, &uri, Route::Content).await?;
    let (principal, _) = bound(&mut tx).await?;
    let start = offset as i64;
    let value = if kind == "projects" {
        principal.area(&mut tx, "projects").await?;
        window(
            rows(&mut tx, sqlx::query_scalar(PROJECTS).bind(start)).await?,
            offset,
        )
    } else {
        if let Some(project) = project {
            principal.area(&mut tx, "projects").await?;
            let row = crate::project_collections::current(&mut tx, project).await?;
            if row["archived"] == true {
                return Err(ApiError(
                    StatusCode::CONFLICT,
                    "Das Quellprojekt ist archiviert.",
                ));
            }
        }
        match kind {
            "inbox_tasks" => {
                principal.area(&mut tx, "inbox").await?;
                sqlx::query("SELECT lumen_lock_inbox_task($1)")
                    .bind(principal.device)
                    .execute(tx.connection())
                    .await
                    .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
                page(rows(&mut tx, sqlx::query_scalar(INBOX)).await?, offset)
            }
            "tasks" => {
                principal.area(&mut tx, "projects").await?;
                page(
                    rows(&mut tx, sqlx::query_scalar(TASKS).bind(project)).await?,
                    offset,
                )
            }
            "conversations" => {
                principal.area(&mut tx, "tasks").await?;
                let query = sqlx::query_scalar(CONVERSATIONS).bind(project).bind(start);
                window(rows(&mut tx, query).await?, offset)
            }
            _ => {
                let query = sqlx::query_scalar(SOURCES).bind(project).bind(start);
                let candidates = rows(&mut tx, query).await?;
                let next = (candidates.len() > PAGE).then_some(offset + PAGE);
                let mut items = Vec::new();
                for mut row in candidates.into_iter().take(PAGE) {
                    if visible(&mut tx, principal, &row).await? {
                        row["eligible"] = json!(eligible(&mut tx, &row).await?);
                        items.push(row);
                    }
                }
                json!({"items":items,"next_offset":next})
            }
        }
    };
    tx.commit().await?;
    Ok(Json(value))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Preview {
    blocks: Value,
    #[serde(default)]
    entry_id: Option<Uuid>,
    #[serde(default)]
    revision: Option<i64>,
    #[serde(default = "zurich")]
    timezone: String,
}
fn zurich() -> String {
    "Europe/Zurich".into()
}

fn python_time(value: &str) -> Result<String, ApiError> {
    let time: jiff::Timestamp = value.replace(' ', "T").parse().map_err(|_| invalid())?;
    Ok(crate::routine_clock::timestamp(
        time,
        jiff::tz::TimeZone::UTC,
    ))
}

pub(crate) async fn preview(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, uri, value) = crate::code_authoring::input(&db, request).await?;
    let body: Preview = serde_json::from_value(value).map_err(|_| invalid())?;
    crate::code_content::validate(&body.blocks)?;
    if body.revision.is_some_and(|v| v < 1)
        || !(1..=80).contains(&body.timezone.chars().count())
        || jiff::tz::TimeZone::get(&body.timezone).is_err()
    {
        return Err(invalid());
    }
    let mut tx = begin(&db, &headers, &Method::POST, &uri, Route::Content).await?;
    let (principal, _) = bound(&mut tx).await?;
    let mut since = None;
    if let Some(entry) = body.entry_id {
        let item = crate::code_block_runs::record(&mut tx, entry).await?;
        if item["revision"].as_i64() != body.revision {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Ablauf inzwischen geändert. Bitte neu laden.",
            ));
        }
        let last: Option<String> = sqlx::query_scalar("SELECT value->'contents'->>'until' FROM code_block_runs WHERE entry_id=$1 AND entry_revision=$2 AND state='completed' AND NOT testing AND value->'contents'->>'until' IS NOT NULL ORDER BY created DESC,id DESC LIMIT 1")
            .bind(entry)
            .bind(body.revision.map(|v| v as i32))
            .fetch_optional(tx.connection())
            .await?;
        since = last.as_deref().map(python_time).transpose()?;
    }
    let until = crate::routine_clock::timestamp(jiff::Timestamp::now(), jiff::tz::TimeZone::UTC);
    let value = crate::code_content::select(
        &mut tx,
        principal,
        &body.blocks,
        &json!(since),
        &json!(until),
        &body.timezone,
        true,
    )
    .await?;
    tx.commit().await?;
    Ok(Json(json!({
        "groups": value["groups"],
        "projects": value["projects"],
        "since": since,
        "until": until,
        "writes": false,
    })))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn pages_keep_the_python_offsets() {
        let list = |n: usize| (0..n).map(|i| json!(i)).collect::<Vec<_>>();
        assert_eq!(
            page(list(120), 50),
            json!({"items":list(120)[50..100],"next_offset":100})
        );
        assert_eq!(page(list(100), 50)["next_offset"], Value::Null);
        assert_eq!(page(list(10), 50)["items"], json!([]));
        assert_eq!(window(list(51), 50)["next_offset"], json!(100));
        assert_eq!(window(list(50), 0)["next_offset"], Value::Null);
        assert_eq!(
            python_time("2026-11-12 07:00:00.1234+00").ok().as_deref(),
            Some("2026-11-12T07:00:00.123400+00:00")
        );
    }
}
