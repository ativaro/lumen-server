//! Private cached mail metadata remains useful without disclosing any login material.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use caseless::Caseless;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

pub async fn organize(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, slot) =
        crate::notes::input(&db, request, 32 * 1024, Some(Scope::Area("inbox")), "inbox").await?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        let mut tx = db
            .begin(&headers, &Method::PATCH, Scope::Area("inbox"))
            .await?;
        let result = organize_in(&mut tx, id, value).await?;
        tx.commit().await?;
        Ok(result)
    })
    .await
    .map(Json)
}

pub(crate) async fn organize_in(
    tx: &mut RequestTransaction,
    id: Uuid,
    mut value: Value,
) -> Result<Value, ApiError> {
    let fields = value.as_object().ok_or_else(invalid)?;
    if fields.len() < 2
        || fields.keys().any(|key| {
            !matches!(
                key.as_str(),
                "revision" | "snoozed_until" | "followup_at" | "labels" | "wait_for_reply"
            )
        })
    {
        return Err(invalid());
    }
    let revision = value["revision"]
        .as_i64()
        .filter(|v| *v > 0)
        .ok_or_else(invalid)?;
    if value.get("wait_for_reply").is_some_and(|v| !v.is_boolean()) {
        return Err(invalid());
    }
    for key in ["snoozed_until", "followup_at"] {
        if let Some(v) = value.get(key).filter(|v| !v.is_null()) {
            let timestamp: jiff::Timestamp = v
                .as_str()
                .ok_or_else(invalid)?
                .parse()
                .map_err(|_| invalid())?;
            value[key] = json!(timestamp.to_string());
        }
    }
    if let Some(labels) = value.get("labels") {
        let labels = labels
            .as_array()
            .filter(|v| v.len() <= 20)
            .ok_or_else(invalid)?;
        let mut folded = std::collections::HashSet::new();
        let mut checked = vec![];
        for label in labels {
            let label = label.as_str().ok_or_else(invalid)?;
            if label.trim().is_empty()
                || label.chars().count() > 100
                || label.chars().any(|c| c < ' ')
                || !folded.insert(label.trim().chars().default_case_fold().collect::<String>())
            {
                return Err(invalid());
            }
            checked.push(label.trim().to_owned());
        }
        value["labels"] = json!(checked);
    }
    let old = reference(tx, id, true).await?;
    let select = |key: &str| value.get(key).unwrap_or(&old[key]).clone();
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("UPDATE inbox_message_states SET snoozed_until=$3::text::timestamptz,followup_at=$4::text::timestamptz,wait_for_reply=$5,metadata=metadata||$6,revision=revision+1,updated=now() WHERE id=$1 AND revision=$2 RETURNING to_jsonb(inbox_message_states)")
        .bind(id).bind(revision)
        .bind(select("snoozed_until").as_str().map(str::to_owned)).bind(select("followup_at").as_str().map(str::to_owned))
        .bind(select("wait_for_reply").as_bool().ok_or_else(invalid)?)
        .bind(SqlJson(value.get("labels").map_or_else(||json!({}), |labels|json!({"labels":labels}))))
        .fetch_optional(tx.connection()).await?;
    metadata(
        row.ok_or(ApiError(
            StatusCode::CONFLICT,
            "Nachricht inzwischen geändert. Bitte neu laden.",
        ))?
        .0,
    )
}

pub async fn account(tx: &mut RequestTransaction, id: Uuid) -> Result<(), ApiError> {
    sqlx::query("SELECT lumen_lock_inbox_task($1)")
        .bind(crate::task_read::device(tx))
        .execute(tx.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    let exists:Option<Uuid>=sqlx::query_scalar("SELECT id FROM mail_accounts WHERE id=$1 AND user_id=lumen_uid() AND NOT revoked FOR SHARE").bind(id).fetch_optional(tx.connection()).await?;
    exists.ok_or(ApiError(StatusCode::NOT_FOUND, "Mailkonto nicht gefunden."))?;
    Ok(())
}
/// What a mail stood as before an organizing change set `keys` (`organize_in`): the old values, which the way back puts back.
pub(crate) fn organized_before<'a>(
    old: &Value,
    keys: impl Iterator<Item = &'a String>,
) -> serde_json::Map<String, Value> {
    keys.filter(|key| key.as_str() != "revision")
        .map(|key| {
            let old = if key == "labels" {
                old["metadata"]
                    .get("labels")
                    .cloned()
                    .unwrap_or_else(|| json!([]))
            } else {
                old[key.as_str()].clone()
            };
            (key.clone(), old)
        })
        .collect()
}

pub async fn reference(
    tx: &mut RequestTransaction,
    id: Uuid,
    write: bool,
) -> Result<Value, ApiError> {
    let row = stored_reference(tx, id, write).await?;
    crate::inbox_sync::valid_reference(tx, id).await?;
    Ok(row)
}

pub(crate) async fn stored_reference(
    tx: &mut RequestTransaction,
    id: Uuid,
    write: bool,
) -> Result<Value, ApiError> {
    let selected: Option<Uuid> =
        sqlx::query_scalar("SELECT account_id FROM inbox_message_states WHERE id=$1")
            .bind(id)
            .fetch_optional(tx.connection())
            .await?;
    account(
        tx,
        selected.ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Originalnachricht nicht gefunden.",
        ))?,
    )
    .await?;
    let query = if write {
        "SELECT to_jsonb(m) FROM inbox_message_states m WHERE id=$1 FOR UPDATE"
    } else {
        "SELECT to_jsonb(m) FROM inbox_message_states m WHERE id=$1 FOR SHARE"
    };
    let row: SqlJson<Value> = sqlx::query_scalar(query)
        .bind(id)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Originalnachricht nicht gefunden.",
        ))?;
    Ok(row.0)
}
pub(crate) fn metadata(row: Value) -> Result<Value, ApiError> {
    let row = crate::drive::public_row(SqlJson(row));
    let mut result = row["metadata"].as_object().ok_or_else(invalid)?.clone();
    for (key, source) in [
        ("reference_id", "id"),
        ("account_id", "account_id"),
        ("folder", "folder"),
        ("uid", "uid"),
        ("favorite", "favorite"),
        ("snoozed_until", "snoozed_until"),
        ("followup_at", "followup_at"),
        ("wait_for_reply", "wait_for_reply"),
        ("reference_revision", "revision"),
    ] {
        result.insert(key.into(), row[source].clone());
    }
    result.insert(
        "validity".into(),
        json!(row["validity"].as_i64().ok_or_else(invalid)?.to_string()),
    );
    Ok(Value::Object(result))
}
async fn begin(db: &Database, headers: &HeaderMap) -> Result<RequestTransaction, ApiError> {
    Ok(db
        .begin(headers, &Method::GET, Scope::Area("inbox"))
        .await?)
}
pub async fn read_reference(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let tx = begin(&db, &headers).await?;
    let principal = crate::mail_folders::Principal::Inbox(&headers);
    let (mut tx, id) = crate::mail_google::successor(&db, principal, tx, id).await?;
    let result = metadata(reference(&mut tx, id, false).await?)?;
    tx.commit().await?;
    Ok(Json(result))
}
pub async fn read(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let tx = begin(&db, &headers).await?;
    let principal = crate::mail_folders::Principal::Inbox(&headers);
    Ok(Json(read_as(&db, principal, tx, id).await?))
}
/// One message by its private reference for a session or a tool call; the caller's
/// transaction ends before the mailbox is contacted.
pub(crate) async fn read_as(
    db: &Database,
    principal: crate::mail_folders::Principal<'_>,
    tx: RequestTransaction,
    id: Uuid,
) -> Result<Value, ApiError> {
    let (mut tx, id) = crate::mail_google::successor(db, principal, tx, id).await?;
    let (account, page) = page(&reference(&mut tx, id, false).await?)?;
    tx.commit().await?;
    let (mut tx, _, mut result) = crate::mail_folders::request_as(
        db,
        principal,
        account,
        crate::mail_folders::Read::Message(page),
    )
    .await?;
    if matches!(principal, crate::mail_folders::Principal::Inbox(_)) {
        crate::mail_messages::remember_read(&mut tx, account, std::slice::from_mut(&mut result))
            .await?;
    } else {
        crate::mail_messages::remember(&mut tx, account, std::slice::from_mut(&mut result)).await?;
    }
    tx.commit().await?;
    Ok(result)
}
/// Where a referenced message lives in its mailbox.
pub(crate) fn page(
    selected: &Value,
) -> Result<(Uuid, crate::mail_transport::MessagePage), ApiError> {
    let number = |key: &str| {
        selected[key]
            .as_u64()
            .and_then(|v| u32::try_from(v).ok())
            .ok_or_else(invalid)
    };
    Ok((
        selected["account_id"]
            .as_str()
            .and_then(|v| v.parse::<Uuid>().ok())
            .ok_or_else(invalid)?,
        crate::mail_transport::MessagePage {
            folder: selected["folder"].as_str().ok_or_else(invalid)?.to_owned(),
            uid: number("uid")?,
            validity: number("validity")?,
        },
    ))
}
#[derive(Deserialize)]
pub struct Ahead {
    ids: String,
}
/// Up to eight listed messages of one folder, read in one mailbox session, so that opening one of them
/// afterwards needs no mailbox. Rights are those of reading each message alone; nothing is marked read.
pub async fn ahead(
    State(db): State<Database>,
    headers: HeaderMap,
    Query(query): Query<Ahead>,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers).await?;
    let ids = query
        .ids
        .split(',')
        .map(|id| id.parse::<Uuid>().map_err(|_| invalid()))
        .collect::<Result<Vec<_>, _>>()?;
    if ids.len() > 8 {
        return Err(invalid());
    }
    let mut pages = Vec::with_capacity(ids.len());
    let mut account = None;
    for id in ids {
        let (owner, page) = page(&reference(&mut tx, id, false).await?)?;
        if *account.get_or_insert(owner) != owner {
            return Err(invalid());
        }
        pages.push(page);
    }
    tx.commit().await?;
    let account = account.ok_or_else(invalid)?;
    let principal = crate::mail_folders::Principal::Inbox(&headers);
    let (mut tx, _, result) = crate::mail_folders::request_as(
        &db,
        principal,
        account,
        crate::mail_folders::Read::Messages(pages),
    )
    .await?;
    let Value::Array(mut messages) = result else {
        return Err(invalid());
    };
    crate::mail_messages::remember_read(&mut tx, account, &mut messages).await?;
    tx.commit().await?;
    Ok(Json(json!({"messages":messages})))
}
#[derive(Deserialize)]
pub struct Organization {
    view: String,
    after: Option<Uuid>,
    label: Option<String>,
}
pub async fn organized(
    State(db): State<Database>,
    headers: HeaderMap,
    Query(query): Query<Organization>,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers).await?;
    let value = organized_in(&mut tx, &query.view, query.after, query.label.as_deref()).await?;
    tx.commit().await?;
    Ok(Json(value))
}
/// Shared by the HTTP route and the assistant tool; the caller commits.
pub(crate) async fn organized_in(
    tx: &mut RequestTransaction,
    view: &str,
    after: Option<Uuid>,
    label: Option<&str>,
) -> Result<Value, ApiError> {
    if !matches!(view, "favorites" | "later" | "waiting" | "label") {
        return Err(invalid());
    }
    if label.is_some_and(|s| s.chars().count() > 100)
        || (view == "label" && label.is_none_or(|s| s.is_empty()))
    {
        return Err(invalid());
    }
    sqlx::query("SELECT lumen_lock_inbox_task($1)")
        .bind(crate::task_read::device(tx))
        .execute(tx.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    let mut rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(m) FROM inbox_message_states m JOIN mail_accounts a ON a.id=m.account_id WHERE NOT a.revoked AND CASE $2::text WHEN 'favorites' THEN m.favorite WHEN 'later' THEN m.snoozed_until IS NOT NULL WHEN 'waiting' THEN m.wait_for_reply WHEN 'label' THEN coalesce(m.metadata->'labels','[]'::jsonb) ? $3::text ELSE false END AND ($1::uuid IS NULL OR m.id>$1) ORDER BY m.id LIMIT 201")
        .bind(after).bind(view).bind(label).fetch_all(tx.connection()).await?;
    let next = if rows.len() > 200 {
        Some(rows[199].0["id"].clone())
    } else {
        None
    };
    rows.truncate(200);
    let items = rows
        .into_iter()
        .map(|v| metadata(v.0))
        .collect::<Result<Vec<_>, _>>()?;
    let mut result = json!({"items":items,"next":next});
    // Stored mail of a mailbox whose sign-in ended is old, and whoever reads it says so.
    let stale = crate::account_sign_in::stale(tx, None).await?;
    if !stale.is_empty() {
        result["stale"] = json!(stale);
    }
    Ok(result)
}
#[derive(Deserialize)]
pub struct Labels {
    account: Option<Uuid>,
}
pub async fn labels(
    State(db): State<Database>,
    headers: HeaderMap,
    Query(query): Query<Labels>,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers).await?;
    let value = labels_in(&mut tx, query.account).await?;
    tx.commit().await?;
    Ok(Json(value))
}
/// Shared by the HTTP route and paired MCP; the caller commits.
pub async fn labels_in(
    tx: &mut RequestTransaction,
    account_id: Option<Uuid>,
) -> Result<Value, ApiError> {
    sqlx::query("SELECT lumen_lock_inbox_task($1)")
        .bind(crate::task_read::device(tx))
        .execute(tx.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    if let Some(id) = account_id {
        account(tx, id).await?;
    }
    let mut rows:Vec<(String,i64)>=sqlx::query_as("SELECT label,count(*) FROM inbox_message_states m JOIN mail_accounts a ON a.id=m.account_id CROSS JOIN LATERAL jsonb_array_elements_text(m.metadata->'labels') label WHERE NOT a.revoked AND ($1::uuid IS NULL OR m.account_id=$1) GROUP BY label ORDER BY label LIMIT 201").bind(account_id).fetch_all(tx.connection()).await?;
    let limited = rows.len() > 200;
    rows.truncate(200);
    Ok(
        json!({"items":rows.into_iter().map(|(name,count)|json!({"name":name,"count":count})).collect::<Vec<_>>(),"limited":limited}),
    )
}

pub(crate) fn sent_time(value: &Value) -> i128 {
    let Some(raw) = value.as_str() else { return 0 };
    if let Ok(time) = raw.parse::<jiff::Timestamp>() {
        return time.as_nanosecond();
    }
    if let Ok(time) = raw.parse::<jiff::civil::DateTime>()
        && let Ok(zone) = jiff::tz::TimeZone::try_system()
        && let Ok(time) = zone.to_timestamp(time)
    {
        return time.as_nanosecond();
    }
    mail_parser::DateTime::parse_rfc822(raw)
        .map(|time| i128::from(time.to_timestamp()) * 1_000_000_000)
        .unwrap_or(0)
}
pub async fn thread(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers).await?;
    if let Some((account, page)) = carried(&mut tx, id).await? {
        tx.commit().await?;
        let principal = crate::mail_folders::Principal::Inbox(&headers);
        return Ok(Json(carried_thread(&db, principal, account, page).await?));
    }
    let value = thread_in(&mut tx, id).await?;
    tx.commit().await?;
    Ok(Json(value))
}
/// Where a referenced mail lies if a service connection carries its mailbox: Google then tells the conversation,
/// with no transaction open.
pub async fn carried(
    tx: &mut RequestTransaction,
    id: Uuid,
) -> Result<Option<(Uuid, crate::mail_transport::MessagePage)>, ApiError> {
    let (account, page) = page(&reference(tx, id, false).await?)?;
    let carried = crate::mail_google::carries(tx, account).await?;
    Ok(carried.then_some((account, page)))
}
pub async fn carried_thread(
    db: &Database,
    principal: crate::mail_folders::Principal<'_>,
    account: Uuid,
    page: crate::mail_transport::MessagePage,
) -> Result<Value, ApiError> {
    let operation = crate::mail_folders::Read::Thread(page);
    let (mut tx, _, mut result) =
        crate::mail_folders::request_as(db, principal, account, operation).await?;
    let items = result["messages"].as_array_mut().ok_or_else(invalid)?;
    if matches!(principal, crate::mail_folders::Principal::Inbox(_)) {
        crate::mail_messages::remember_read(&mut tx, account, items).await?;
    } else {
        crate::mail_messages::remember(&mut tx, account, items).await?;
    }
    tx.commit().await?;
    Ok(
        json!({"items":result["messages"],"truncated":false,"coverage":"complete","hidden":result["hidden"]}),
    )
}
/// Shared by the HTTP route and paired MCP; the caller commits.
pub async fn thread_in(tx: &mut RequestTransaction, id: Uuid) -> Result<Value, ApiError> {
    let selected = reference(tx, id, false).await?;
    let account = selected["account_id"]
        .as_str()
        .and_then(|v| v.parse::<Uuid>().ok())
        .ok_or_else(invalid)?;
    let rows:Vec<SqlJson<Value>>=sqlx::query_scalar(r#"
          WITH RECURSIVE snapshots AS MATERIALIZED (
            SELECT account_id,folder,validity,checked_at,uids || '{}'::jsonb AS uids
            FROM inbox_sync_folders WHERE account_id=$1
          ), source AS MATERIALIZED (
            SELECT m.id,m.metadata||jsonb_build_object('reference_id',m.id,'account_id',m.account_id,
              'folder',m.folder,'uid',m.uid,'validity',m.validity::text,'reference_revision',m.revision) AS item,
              ARRAY(SELECT r[1] FROM regexp_matches(concat_ws(' ',m.metadata->>'message_id',m.metadata->>'in_reply_to',m.metadata->>'references'),
                '(<[^<>[:space:]]+@[^<>[:space:]]+>)','g') r)||ARRAY['source:'||m.id::text] AS links
            FROM inbox_message_states m LEFT JOIN snapshots snap ON snap.account_id=m.account_id AND snap.folder=m.folder
            LEFT JOIN inbox_sync_state sync ON sync.account_id=m.account_id
            WHERE m.account_id=$1 AND (
              m.updated>coalesce(snap.checked_at,'infinity'::timestamptz)
              OR (((snap.validity IS NULL AND snap.checked_at IS NULL) OR snap.validity=m.validity)
              AND (snap.uids IS NULL OR snap.uids ? m.uid::text))
            ) AND (sync.discovered IS NULL OR sync.folders_truncated OR snap.folder IS NOT NULL)
            UNION ALL
            SELECT d.id,jsonb_build_object('reference_id',d.id,'draft_id',d.id,'account_id',d.account_id,
              'subject',d.subject,'sender',a.address,'to',(SELECT string_agg(value,', ') FROM jsonb_array_elements_text(d.recipients)),'sent',coalesce(d.started,d.created)::text,
              'state',d.state,'message_id','<'||d.id::text||'@lumen.invalid>'),
              ARRAY(SELECT r[1] FROM regexp_matches(concat_ws(' ',d.details->>'in_reply_to',d.details->>'references'),
                '(<[^<>[:space:]]+@[^<>[:space:]]+>)','g') r)||ARRAY['<'||d.id::text||'@lumen.invalid>','source:'||(d.details->>'source_id')]
            FROM mail_drafts d JOIN mail_accounts a ON a.id=d.account_id
            WHERE d.account_id=$1 AND d.state IN ('accepted','uncertain')
          ), linked AS (
            SELECT id,links FROM source WHERE id=$2
            UNION
            SELECT s.id,s.links FROM source s JOIN linked l ON s.links&&l.links
          )
          SELECT item FROM (
          SELECT DISTINCT ON(coalesce(nullif(s.item->>'message_id',''),s.id::text)) s.id,s.item
          FROM source s JOIN linked l ON l.id=s.id
          ORDER BY coalesce(nullif(s.item->>'message_id',''),s.id::text),(s.id=$2) DESC,(s.item ? 'draft_id'),s.id
          ) unique_messages ORDER BY (id=$2) DESC,id LIMIT 101
        "#).bind(account).bind(id).fetch_all(tx.connection()).await?;
    let truncated = rows.len() > 100;
    let mut items = rows.into_iter().take(100).map(|v| v.0).collect::<Vec<_>>();
    items.sort_by(|a, b| {
        sent_time(&a["sent"])
            .cmp(&sent_time(&b["sent"]))
            .then_with(|| a["reference_id"].as_str().cmp(&b["reference_id"].as_str()))
    });
    let sync = crate::inbox_sync::public(tx, account).await?;
    let mut result = json!({"items":items,"truncated":truncated,"coverage":if sync["complete"]==true {"complete"} else {"known_headers"}});
    if sync["sign_in_ended"] == true {
        result["stale"] = json!(crate::account_sign_in::stale(tx, Some(account)).await?);
    }
    Ok(result)
}
