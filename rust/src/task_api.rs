//! Account conversation views retain the current result-reader and original source fences.
use crate::{
    access::{Database, Device, RequestTransaction, Scope},
    api::{ApiError, invalid},
    task_read,
};
use axum::{
    Json,
    extract::{Path, Query, State},
    http::{HeaderMap, Method, StatusCode, Uri},
};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::HashMap;
use uuid::Uuid;
const MISSING: ApiError = ApiError(StatusCode::NOT_FOUND, "Auftrag nicht gefunden.");

pub(crate) async fn begin(
    db: &Database,
    headers: &HeaderMap,
    uri: &Uri,
) -> Result<RequestTransaction, ApiError> {
    let mut tx = if uri.path().starts_with("/bridge/") {
        db.begin_device(headers, "tasks").await?
    } else {
        db.begin(headers, &Method::GET, Scope::Profile).await?
    };
    crate::task_access::reader(db, &mut tx, uri).await?;
    Ok(tx)
}

pub async fn result(
    tx: &mut RequestTransaction,
    id: Uuid,
    origin: &str,
    columns: task_read::Columns,
) -> Result<Value, ApiError> {
    // A row lock needs write access; a project reader reads the same row without it, as the former owner did.
    const SOURCE: &str = "SELECT jsonb_build_object('kind',kind,'context_ids',context_ids,'attachments',attachments,'media_file',media_file) FROM tasks WHERE id=$1";
    let locked: Option<SqlJson<Value>> =
        sqlx::query_scalar(sqlx::AssertSqlSafe(format!("{SOURCE} FOR SHARE")))
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
    let source = match locked {
        Some(source) => source,
        None => sqlx::query_scalar::<_, SqlJson<Value>>(SOURCE)
            .bind(id)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(MISSING)?,
    };
    if tx.session.device.phone_like()
        && matches!(
            source.0["kind"].as_str(),
            Some(
                "photo_process"
                    | "photo_analyze"
                    | "photo_edit"
                    | "photo_ocr"
                    | "transcription"
                    | "speech"
                    | "radio_script"
                    | "meeting_summary"
            )
        )
        && (columns != task_read::Columns::List
            || source.0["kind"]
                .as_str()
                .is_some_and(|kind| kind.starts_with("photo_")))
        && !crate::mobile_events::task_sources(tx, &source.0).await?
    {
        return Err(ApiError(StatusCode::FORBIDDEN, task_read::DENIED));
    }
    let bound = task_read::result_area(tx, id, origin, "tasks").await?;
    let root:Option<Uuid>=sqlx::query_scalar("SELECT root.id FROM tasks t JOIN tasks root ON root.id=t.conversation_id AND root.data_owner=t.data_owner WHERE t.id=$1")
        .bind(id).fetch_optional(tx.connection()).await?;
    if let Some(root) = root.filter(|root| *root != id) {
        task_read::result_area(tx, root, origin, "tasks").await?;
    }
    let mut row = task_read::selected_row(tx, id, bound, columns).await?;
    if root.is_none() {
        row["conversation_title"] = Value::Null;
    }
    // The task row is held by the result fence; an absent root may not add metadata later.
    task_read::result_area(tx, id, origin, "tasks").await?;
    Ok(public(row))
}

pub(crate) fn public(mut row: Value) -> Value {
    row = crate::file_read::public(row);
    if let Some(fields) = row.as_object_mut() {
        fields.remove("photo_background");
        fields.remove("quellen");
    }
    if let Some(references) = row["attachments"].as_array()
        && let Some(inbox) = references.iter().find(|r| r["kind"] == "inbox")
    {
        let scope = &inbox["scope"];
        let area = scope["area"].as_str().unwrap_or("");
        let mut query = form_urlencoded::Serializer::new(String::new());
        query.append_pair("app", "inbox");
        if matches!(area, "mail" | "drafts") && scope["resource"].is_string() {
            query.append_pair(
                if area == "mail" { "mail" } else { "draft" },
                scope["resource"].as_str().unwrap_or(""),
            );
        } else {
            query.append_pair("area", area);
        }
        let public = references
            .iter()
            .filter(|r| r["kind"] != "inbox")
            .cloned()
            .collect::<Vec<_>>();
        row["inbox_context"] = json!({"title":inbox["title"],"url":format!("/?{}",query.finish())});
        row["attachments"] = json!(public);
    }
    row
}

async fn optional_result(
    tx: &mut RequestTransaction,
    id: Uuid,
    origin: &str,
    columns: task_read::Columns,
) -> Result<Option<Value>, ApiError> {
    sqlx::query("SAVEPOINT task_candidate")
        .execute(tx.connection())
        .await?;
    let value = result(tx, id, origin, columns).await;
    let value = match value {
        Ok(value) => Some(value),
        Err(error) if matches!(error.0, StatusCode::FORBIDDEN | StatusCode::NOT_FOUND) => {
            sqlx::query("ROLLBACK TO SAVEPOINT task_candidate")
                .execute(tx.connection())
                .await?;
            None
        }
        Err(error) => return Err(error),
    };
    sqlx::query("RELEASE SAVEPOINT task_candidate")
        .execute(tx.connection())
        .await?;
    Ok(value)
}

/// One page of candidates in candidate order. Plain tasks pass the same fences as `result`, set-wise in a
/// handful of statements. An ID-only search can also batch Code turns without a linked project and
/// Audio tasks without sources. Other app proofs and failed proofs go through the single-row reader.
pub(crate) async fn page(
    tx: &mut RequestTransaction,
    ids: &[Uuid],
    origin: &str,
    columns: task_read::Columns,
) -> Result<Vec<Option<Value>>, ApiError> {
    let mut plain = HashMap::new();
    let mut groups = match tx.session.device {
        Device::Desktop { .. } => Vec::new(),
        _ => vec![ids.to_vec()],
    };
    while let Some(group) = groups.pop() {
        if group.len() < 2 {
            continue;
        }
        sqlx::query("SAVEPOINT task_page")
            .execute(tx.connection())
            .await?;
        match plain_rows(tx, &group, origin, columns).await {
            Ok(rows) => {
                sqlx::query("RELEASE SAVEPOINT task_page")
                    .execute(tx.connection())
                    .await?;
                plain.extend(rows);
            }
            // A refused row stops its whole group: halve it until that row stands alone. Whatever stopped
            // it is decided again by the row reader, with its own status and text.
            Err(_) => {
                sqlx::query("ROLLBACK TO SAVEPOINT task_page")
                    .execute(tx.connection())
                    .await?;
                sqlx::query("RELEASE SAVEPOINT task_page")
                    .execute(tx.connection())
                    .await?;
                let (first, second) = group.split_at(group.len() / 2);
                groups.push(first.to_vec());
                groups.push(second.to_vec());
            }
        }
    }
    let mut rows = Vec::with_capacity(ids.len());
    for id in ids {
        let row = match plain.remove(id) {
            Some(row) => {
                // Test builds can prove every page row against the row reader.
                #[cfg(debug_assertions)]
                if std::env::var_os("LUMEN_TEST_TASK_PAGE").is_some() {
                    let single = optional_result(tx, *id, origin, columns).await?;
                    let same = single.as_ref().is_some_and(|single| {
                        [
                            "id",
                            "can_write",
                            "can_control",
                            "conversation_title",
                            "inbox_context",
                        ]
                        .iter()
                        .all(|key| single[key] == row[key])
                    });
                    if !same {
                        eprintln!("task page mismatch for {id}: page={row} row={single:?}");
                        return Err(ApiError(
                            StatusCode::INTERNAL_SERVER_ERROR,
                            "task page mismatch",
                        ));
                    }
                }
                Some(row)
            }
            None => optional_result(tx, *id, origin, columns).await?,
        };
        rows.push(row);
    }
    Ok(rows)
}

async fn plain_rows(
    tx: &mut RequestTransaction,
    ids: &[Uuid],
    origin: &str,
    columns: task_read::Columns,
) -> Result<HashMap<Uuid, Value>, ApiError> {
    let mobile = tx.session.device.phone_like();
    // The row lock of `result`; a project reader's rows stay unlocked there as well.
    sqlx::query("SELECT id FROM tasks WHERE id=ANY($1) FOR SHARE")
        .bind(ids)
        .execute(tx.connection())
        .await?;
    type Meta = (
        Uuid,
        String,
        SqlJson<Value>,
        Uuid,
        Option<SqlJson<Value>>,
        Option<Uuid>,
        Option<bool>,
        bool,
    );
    // These kinds and Code turns need an app proof, including when they are the conversation root.
    const BOUND: [&str; 5] = [
        "transcription",
        "speech",
        "radio_script",
        "meeting_summary",
        "compose_pdf",
    ];
    let found: Vec<Meta> = sqlx::query_as("SELECT t.id,t.kind,(SELECT coalesce(jsonb_agg(CASE WHEN jsonb_typeof(e)='object' THEN e-'text' ELSE e END),'[]'::jsonb) FROM jsonb_array_elements(t.attachments) e),t.conversation_id,CASE WHEN r.id IS NOT NULL THEN (SELECT coalesce(jsonb_agg(CASE WHEN jsonb_typeof(e)='object' THEN e-'text' ELSE e END),'[]'::jsonb) FROM jsonb_array_elements(r.attachments) e) END,r.conversation_id,r.data_owner=t.data_owner,t.kind=ANY($2) OR coalesce(r.kind=ANY($2),false) OR EXISTS(SELECT 1 FROM code_native_turns n WHERE n.task_id=t.id OR n.task_id=r.id) FROM tasks t LEFT JOIN tasks r ON r.id=t.conversation_id WHERE t.id=ANY($1)")
        .bind(ids)
        .bind(BOUND.as_slice())
        .fetch_all(tx.connection())
        .await?;
    // id -> the root `result` reads as well: itself, its conversation, or none.
    let mut roots: HashMap<Uuid, Option<Uuid>> = HashMap::new();
    let simple_apps = columns == task_read::Columns::Id
        && matches!(tx.session.device, Device::Browser | Device::Worker);
    for (id, kind, refs, conversation, root_refs, root_conversation, same_owner, bound) in found {
        let media = mobile
            && matches!(
                kind.as_str(),
                "photo_process"
                    | "photo_analyze"
                    | "photo_edit"
                    | "photo_ocr"
                    | "transcription"
                    | "speech"
                    | "radio_script"
                    | "meeting_summary"
            );
        let own = matches!(task_read::inbox_context(&refs.0), Ok(false));
        let root = conversation == id
            || match &root_refs {
                // The conversation is not visible: `result` reads no root either.
                None => true,
                Some(refs) => {
                    root_conversation == Some(conversation)
                        && matches!(task_read::inbox_context(&refs.0), Ok(false))
                }
            };
        if !media && (!bound || simple_apps) && own && root {
            roots.insert(id, (same_owner == Some(true)).then_some(conversation));
        }
    }
    let mut checked = ids
        .iter()
        .filter(|id| roots.contains_key(id))
        .copied()
        .collect::<Vec<_>>();
    for root in roots.values().flatten() {
        if !checked.contains(root) {
            checked.push(*root);
        }
    }
    let fences = task_read::plain_fences(tx, &checked, origin, "tasks", simple_apps)
        .await?
        .into_iter()
        .filter_map(|(id, bound)| Some((id, bound?)))
        .collect::<HashMap<_, _>>();
    let (passed, bound): (Vec<Uuid>, Vec<bool>) = ids
        .iter()
        .filter(|id| {
            roots
                .get(id)
                .is_some_and(|root| root.is_none_or(|root| fences.contains_key(&root)))
        })
        .filter_map(|id| Some((*id, *fences.get(id)?)))
        .unzip();
    let mut rows = task_read::selected_rows(tx, &passed, &bound, columns)
        .await?
        .into_iter()
        .collect::<HashMap<_, _>>();
    // The task rows are held by the fences; `result` proves them once more after the read.
    let again = task_read::plain_fences(tx, &passed, origin, "tasks", simple_apps).await?;
    if again.len() != passed.len()
        || again
            .iter()
            .any(|(id, bound)| bound.is_none() || *bound != fences.get(id).copied())
    {
        return Err(MISSING);
    }
    for id in &passed {
        if let Some(row) = rows.get_mut(id) {
            if roots[id].is_none() {
                row["conversation_title"] = Value::Null;
            }
            *row = public(row.take());
        }
    }
    Ok(rows)
}

pub async fn details(
    State(db): State<Database>,
    Path(id): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &uri).await?;
    let id = id.parse().map_err(|_| invalid())?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    if let Some(offset) = params.get("progress") {
        let offset = offset.parse::<usize>().map_err(|_| invalid())?;
        // The very same task, source, device and conversation fences as the full page.
        // Only the length travels in the URL. A different prefix means a retry or replacement.
        let row = result(&mut tx, id, db.origin(), task_read::Columns::Progress).await?;
        let text = row["result"].as_str().unwrap_or_default();
        let (before, tail) = text.split_at_checked(offset).unwrap_or(("", text));
        tx.commit().await?;
        return Ok(Json(
            json!({"id":id,"state":row["state"],"prefix":crate::access::digest(before),"result":tail}),
        ));
    }
    let mut row = result(&mut tx, id, db.origin(), task_read::Columns::Full).await?;
    crate::task_sources::report::attach(&mut tx, &mut row, db.origin()).await?;
    if row["parent_id"].is_string() || row["rerun_of"].is_string() {
        let before = crate::taskexec_resume::asking_before(&mut tx, id).await?;
        if !before.is_empty() {
            row["asks_before"] = json!(before);
        }
    }
    crate::notifications::shown(&mut tx, &[id], crate::notifications::visible(&headers)).await?;
    tx.commit().await?;
    Ok(Json(row))
}

pub async fn list(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &uri).await?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let limit = crate::project_collections::integer(
        params.get("limit").map(String::as_str).unwrap_or("100"),
    )?;
    if !(1..=500).contains(&limit) {
        return Err(invalid());
    }
    let include = crate::drive_edit::boolean(
        &json!({"include":params.get("include_dismissed").map(String::as_str).unwrap_or("false")}),
        "include",
        None,
    )?;
    let mobile = tx.session.device.phone_like();
    let compose = matches!(&tx.session.device,Device::Desktop{app,..} if app=="compose");
    let mut hidden = vec!["memory_learning"];
    if mobile && !tx.session.capabilities.iter().any(|a| a == "media") {
        hidden.extend(["transcription", "speech", "radio_script", "meeting_summary"]);
    }
    let mut result = Vec::new();
    let mut cursor: Option<(bool, String, Uuid)> = None;
    while result.len() < limit as usize {
        let (active, created, id) = cursor
            .as_ref()
            .map(|(a, c, id)| (*a, c.as_str(), *id))
            .unwrap_or((false, "1970-01-01T00:00:00Z", Uuid::nil()));
        let rows:Vec<(Uuid,bool,String)>=sqlx::query_as(concat!("SELECT id,state NOT IN ('completed','failed','cancelled','interrupted') AS active,created::text FROM tasks WHERE NOT conversation_deleted AND NOT photo_background AND ($1 OR (NOT dismissed AND ", crate::task_read::listed!("tasks"), ")) AND ", crate::task_read::not_trashed!("tasks"), " AND NOT kind=ANY($2) AND (NOT $3 OR (actor_id=lumen_uid() AND kind='text_transform' AND target='server' AND NOT tools_enabled)) AND ($4 OR (state NOT IN ('completed','failed','cancelled','interrupted'),created,id)<($5,$6::text::timestamptz,$7)) ORDER BY active DESC,created DESC,id DESC LIMIT $8"))
            .bind(include).bind(&hidden).bind(compose).bind(cursor.is_none()).bind(active).bind(created).bind(id).bind(limit.min(100)).fetch_all(tx.connection()).await?;
        if rows.is_empty() {
            break;
        }
        let columns = if mobile {
            task_read::Columns::List
        } else {
            task_read::Columns::Listed
        };
        let ids = rows.iter().map(|(id, _, _)| *id).collect::<Vec<_>>();
        let found = page(&mut tx, &ids, db.origin(), columns).await?;
        for ((id, active, created), row) in rows.into_iter().zip(found) {
            cursor = Some((active, created, id));
            if let Some(row) = row {
                result.push(row);
            }
            if result.len() == limit as usize {
                break;
            }
        }
    }
    task_read::check_reader_area(&mut tx, db.origin(), "tasks").await?;
    tx.commit().await?;
    Ok(Json(json!(result)))
}

pub async fn conversations(
    State(db): State<Database>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &uri).await?;
    let Query(params) =
        Query::<HashMap<String, String>>::try_from_uri(&uri).map_err(|_| invalid())?;
    let mut after = params
        .get("before")
        .map(|s| s.parse::<Uuid>().map_err(|_| invalid()))
        .transpose()?;
    let mut items = Vec::new();
    while items.len() < 6 {
        let ids:Vec<Uuid>=sqlx::query_scalar(concat!("WITH latest AS (SELECT DISTINCT ON(conversation_id) id,conversation_id,data_owner,created FROM tasks WHERE kind='assistant' AND NOT dismissed AND ", crate::task_read::listed!("tasks"), " AND ", crate::task_read::not_trashed!("tasks"), " ORDER BY conversation_id,created DESC,id DESC) SELECT latest.id FROM latest JOIN tasks root ON root.id=latest.conversation_id AND root.data_owner=latest.data_owner WHERE ($1::uuid IS NULL OR (latest.created,latest.id)<(SELECT created,id FROM tasks WHERE id=$1)) ORDER BY latest.created DESC,latest.id DESC LIMIT 6"))
            .bind(after).fetch_all(tx.connection()).await?;
        if ids.is_empty() {
            break;
        }
        let found = page(&mut tx, &ids, db.origin(), task_read::Columns::Conversation).await?;
        for (id, row) in ids.into_iter().zip(found) {
            after = Some(id);
            if let Some(row) = row
                && row["kind"] == "assistant"
            {
                let mut item = json!({"id":row["id"],"title":row["conversation_title"],"state":row["state"],"waits_for_part":row["waits_for_part"],"created":row["created"],"conversation_id":row["conversation_id"],"can_write":row["can_write"],"can_delete":row["can_delete"] == true && matches!(tx.session.device, Device::Browser | Device::Mobile(_))});
                if !row["engine_trace"].is_null() {
                    item["engine_trace"] = row["engine_trace"].clone();
                }
                items.push(item);
            }
            if items.len() == 6 {
                break;
            }
        }
    }
    task_read::check_reader_area(&mut tx, db.origin(), "tasks").await?;
    tx.commit().await?;
    let next = if items.len() > 5 {
        items[4]["id"].clone()
    } else {
        Value::Null
    };
    items.truncate(5);
    Ok(Json(json!({"items":items,"next":next})))
}

pub async fn latest(
    State(db): State<Database>,
    Path(id): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &uri).await?;
    let id: Uuid = id.parse().map_err(|_| invalid())?;
    let latest:Uuid=sqlx::query_scalar("SELECT id FROM tasks WHERE conversation_id=$1 AND kind='assistant' AND NOT dismissed ORDER BY created DESC,id DESC LIMIT 1")
        .bind(id).fetch_optional(tx.connection()).await?.ok_or(ApiError(StatusCode::NOT_FOUND,"Gespräch nicht gefunden."))?;
    let row = result(&mut tx, latest, db.origin(), task_read::Columns::Full).await?;
    if row["conversation_id"] != id.to_string()
        || row["kind"] != "assistant"
        || row["dismissed"] != false
    {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Gespräch inzwischen geändert. Bitte neu laden.",
        ));
    }
    crate::notifications::shown(&mut tx, &[latest], crate::notifications::visible(&headers))
        .await?;
    tx.commit().await?;
    Ok(Json(row))
}

const CHAIN: &str = "WITH RECURSIVE chain AS (SELECT id,parent_id,1 AS depth FROM tasks WHERE id=$1 UNION ALL SELECT t.id,t.parent_id,c.depth+1 FROM tasks t JOIN chain c ON t.id=c.parent_id WHERE c.depth<10) SELECT id,parent_id FROM chain ORDER BY id";
pub async fn history(
    State(db): State<Database>,
    Path(id): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &uri).await?;
    let id: Uuid = id.parse().map_err(|_| invalid())?;
    let mut values = history_values(&mut tx, id, db.origin()).await?;
    crate::code_runtime::history::present_turns(&mut tx, values.iter_mut().collect()).await?;
    // The same words as the full row of a task says for a turn: whether it waits for a subtask, and whether it has
    // commands on a computer, whose cards stay with that turn in the conversation.
    let ids: Vec<Uuid> = values
        .iter()
        .filter_map(|value| value["id"].as_str()?.parse().ok())
        .collect();
    let marks: Vec<(Uuid, bool, SqlJson<Value>)> = sqlx::query_as(concat!(
        "SELECT t.id,",
        task_read::waits_for_part!("t"),
        ",",
        task_read::outcomes!(),
        " FROM tasks t WHERE t.id=ANY($1)"
    ))
    .bind(&ids)
    .fetch_all(tx.connection())
    .await?;
    for value in &mut values {
        let id = value["id"].as_str().and_then(|id| id.parse::<Uuid>().ok());
        let mark = marks.iter().find(|mark| Some(mark.0) == id);
        if let Some(turn) = value.as_object_mut() {
            turn.insert("waits_for_part".into(), json!(mark.is_some_and(|m| m.1)));
            // Historical snapshots can outlive the original task. Only attach live, authorized outcomes.
            turn.remove("outcomes");
            if let Some((_, _, SqlJson(rows))) = mark
                && rows.as_array().is_some_and(|items| !items.is_empty())
            {
                turn.insert("outcomes".into(), rows.clone());
            }
        }
    }
    tx.commit().await?;
    Ok(Json(json!(values)))
}

pub async fn history_values(
    tx: &mut RequestTransaction,
    id: Uuid,
    origin: &str,
) -> Result<Vec<Value>, ApiError> {
    result(tx, id, origin, task_read::Columns::Full).await?;
    let identities: Vec<(Uuid, Option<Uuid>)> = sqlx::query_as(CHAIN)
        .bind(id)
        .fetch_all(tx.connection())
        .await?;
    for (id, _) in &identities {
        task_read::result_area(tx, *id, origin, "tasks").await?;
    }
    let current: Vec<(Uuid, Option<Uuid>)> = sqlx::query_as(CHAIN)
        .bind(id)
        .fetch_all(tx.connection())
        .await?;
    if current != identities {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Gesprächsverlauf inzwischen geändert. Bitte neu laden.",
        ));
    }
    let mut rows:Vec<SqlJson<Value>>=sqlx::query_scalar("WITH RECURSIVE chain AS (SELECT id,parent_id,prompt,result,state,history_snapshot,said,asked,nullif(jsonb_strip_nulls(jsonb_build_object('model',CASE WHEN actor_id=lumen_uid() THEN engine_trace->'model' END,'composed',CASE WHEN jsonb_exists_any(engine_trace,ARRAY['words','event_from']) THEN true END,'woken',CASE WHEN jsonb_exists(engine_trace,'woken') THEN true END,'waited',CASE WHEN actor_id=lumen_uid() AND jsonb_exists(engine_trace,'waited') THEN true END,'shortened',engine_trace->'shortened','fallback',CASE WHEN actor_id=lumen_uid() THEN engine_trace->'fallback' END,'stood_in',CASE WHEN actor_id=lumen_uid() THEN engine_trace->'stood_in' END)),'{}') AS engine_trace,1 AS depth FROM tasks WHERE id=$1 UNION ALL SELECT t.id,t.parent_id,t.prompt,t.result,t.state,t.history_snapshot,t.said,t.asked,nullif(jsonb_strip_nulls(jsonb_build_object('model',CASE WHEN t.actor_id=lumen_uid() THEN t.engine_trace->'model' END,'composed',CASE WHEN jsonb_exists_any(t.engine_trace,ARRAY['words','event_from']) THEN true END,'woken',CASE WHEN jsonb_exists(t.engine_trace,'woken') THEN true END,'waited',CASE WHEN t.actor_id=lumen_uid() AND jsonb_exists(t.engine_trace,'waited') THEN true END,'shortened',t.engine_trace->'shortened','fallback',CASE WHEN t.actor_id=lumen_uid() THEN t.engine_trace->'fallback' END,'stood_in',CASE WHEN t.actor_id=lumen_uid() THEN t.engine_trace->'stood_in' END)),'{}'),c.depth+1 FROM tasks t JOIN chain c ON t.id=c.parent_id WHERE c.depth<10) SELECT to_jsonb(chain)-'depth' FROM chain ORDER BY depth DESC")
        .bind(id).fetch_all(tx.connection()).await?;
    let mut values = rows
        .first()
        .and_then(|r| r.0["history_snapshot"].as_array())
        .cloned()
        .unwrap_or_default();
    for row in &mut rows {
        row.0
            .as_object_mut()
            .ok_or_else(invalid)?
            .remove("history_snapshot");
        values.push(row.0.clone());
    }
    values = values.into_iter().rev().take(10).collect::<Vec<_>>();
    values.reverse();
    for (id, _) in identities {
        task_read::result_area(tx, id, origin, "tasks").await?;
    }
    Ok(values)
}

pub async fn activity(
    State(db): State<Database>,
    Path(id): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &uri).await?;
    let id: Uuid = id.parse().map_err(|_| invalid())?;
    result(&mut tx, id, db.origin(), task_read::Columns::Full).await?;
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar("SELECT jsonb_build_object('id',id,'kind',kind,'created',created,'payload',payload) FROM events WHERE subject=$1::text AND data_owner=(SELECT data_owner FROM tasks WHERE id=$1) AND kind LIKE 'task.%' ORDER BY id DESC LIMIT 30")
        .bind(id).fetch_all(tx.connection()).await?;
    result(&mut tx, id, db.origin(), task_read::Columns::Full).await?;
    tx.commit().await?;
    Ok(Json(json!(
        rows.into_iter()
            .map(|r| crate::file_read::public(r.0))
            .collect::<Vec<_>>()
    )))
}

pub async fn receipt(
    State(db): State<Database>,
    Path(key): Path<String>,
    uri: Uri,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &uri).await?;
    let key: Uuid = key.parse().map_err(|_| invalid())?;
    let id: Option<Uuid> = sqlx::query_scalar(
        "SELECT id FROM tasks WHERE actor_id=lumen_uid() AND idempotency_key=$1",
    )
    .bind(key.to_string())
    .fetch_optional(tx.connection())
    .await?;
    let Some(id) = id else {
        tx.commit().await?;
        return Ok(Json(Value::Null));
    };
    let value = receipt_result(&mut tx, id, db.origin()).await?;
    tx.commit().await?;
    Ok(Json(value))
}

pub(crate) async fn receipt_result(
    tx: &mut RequestTransaction,
    id: Uuid,
    origin: &str,
) -> Result<Value, ApiError> {
    task_read::result_area(tx, id, origin, "tasks").await?;
    let row: SqlJson<Value> =
        sqlx::query_scalar("SELECT to_jsonb(t) FROM tasks t WHERE id=$1 AND actor_id=lumen_uid()")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(MISSING)?;
    task_read::result_area(tx, id, origin, "tasks").await?;
    Ok(public(row.0))
}
