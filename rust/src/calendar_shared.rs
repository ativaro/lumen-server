//! Calendar ownership and explicit recipient membership use the existing RLS fence.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Path, Query, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

pub(crate) enum Access {
    Read,
    Write,
    Owner,
    Membership,
}

pub(crate) async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
) -> Result<RequestTransaction, ApiError> {
    Ok(db.begin(headers, method, Scope::Area("inbox")).await?)
}

fn stamp(value: &Value) -> Result<String, ApiError> {
    Ok(
        Sha256::digest(serde_json::to_vec(value).map_err(|_| invalid())?)
            .iter()
            .map(|b| format!("{b:02x}"))
            .collect(),
    )
}

pub(crate) async fn overview(
    State(db): State<Database>,
    Query(input): Query<crate::calendar_read::CalendarList>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let archived = match input.include_archived {
        Some(value) => crate::drive_edit::boolean(
            &json!({"include_archived":value}),
            "include_archived",
            None,
        )?,
        None => false,
    };
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    let items = overview_in(&mut tx, archived).await?;
    // An open calendar asks for this every 30 seconds and reads no events while nothing changes: it still looks at
    // what it has read last (`calendar_sync_candidate`).
    sqlx::query("UPDATE calendar_external_ranges SET requested_at=now() WHERE user_id=lumen_uid() AND requested_at>now()-interval '3 minutes' AND requested_at<now()-interval '1 minute'")
        .execute(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(Json(json!(items)))
}
pub(crate) async fn overview_in(
    tx: &mut RequestTransaction,
    archived: bool,
) -> Result<Vec<Value>, ApiError> {
    let mut items = crate::calendar_read::calendars(tx, archived).await?;
    let changes: Vec<(Uuid, SqlJson<Value>)> = sqlx::query_as("SELECT calendar_id,jsonb_build_object('count',count(*),'revision',coalesce(sum(revision),0),'latest',max(updated)) FROM inbox_calendar_events GROUP BY calendar_id")
        .fetch_all(tx.connection()).await?;
    let changes = changes
        .into_iter()
        .collect::<std::collections::HashMap<_, _>>();
    for row in &mut items {
        let id = crate::drive_edit::id(row, "id")?.ok_or_else(invalid)?;
        row["source"] = json!("native");
        // Clients treat this as an opaque cache tag, independent of language-specific repr.
        row["stamp"] = json!(stamp(&json!([
            row["revision"],
            row["role"],
            changes.get(&id).map(|v| &v.0)
        ]))?);
    }
    let external: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(c)||jsonb_build_object('provider',a.provider,'account_title',a.title,'connection_error',a.connection_error) FROM calendar_external_collections c JOIN calendar_accounts a ON a.id=c.account_id WHERE c.active AND NOT a.revoked AND c.account_revision=a.revision ORDER BY a.created,c.title,c.id")
        .fetch_all(tx.connection()).await?;
    for row in external {
        let row = row.0;
        items.push(json!({"id":row["id"],"title":row["title"],"role":if row["writable"]==true {"editor"} else {"reader"},
            "revision":row["account_revision"],"archived":false,"source":row["provider"].as_str().filter(|s|!s.is_empty()).unwrap_or("caldav"),
            "owner_name":row["account_title"],"account_id":row["account_id"],"rights_known":row["rights_known"],
            "stamp":stamp(&json!([row["account_revision"],row["content_revision"],row["writable"],row["rights_known"],row["connection_error"]]))?}));
    }
    Ok(items)
}

pub(crate) async fn guard(
    tx: &mut RequestTransaction,
    id: Uuid,
    access: Access,
    archived: bool,
) -> Result<Value, ApiError> {
    sqlx::query("SELECT lumen_lock_inbox_task($1)")
        .bind(crate::task_read::device(tx))
        .execute(tx.connection())
        .await
        .map_err(|e| crate::task_read::policy(e, crate::task_read::DENIED))?;
    let sql = if matches!(access, Access::Owner | Access::Membership) {
        "SELECT pg_advisory_xact_lock(hashtextextended($1,0))"
    } else {
        "SELECT pg_advisory_xact_lock_shared(hashtextextended($1,0))"
    };
    sqlx::query(sql)
        .bind(format!("shared-calendar:{id}"))
        .execute(tx.connection())
        .await?;
    let row: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(c)||jsonb_build_object('role',CASE WHEN owner_id=lumen_uid() THEN 'owner' ELSE lumen_calendar_role(id) END) FROM inbox_calendars c WHERE id=$1")
        .bind(id).fetch_optional(tx.connection()).await?;
    let row = row
        .ok_or(ApiError(StatusCode::NOT_FOUND, "Kalender nicht verfügbar."))?
        .0;
    if row["archived"] == true && !archived {
        return Err(ApiError(StatusCode::NOT_FOUND, "Kalender nicht verfügbar."));
    }
    if matches!(access, Access::Owner) && row["role"] != "owner" {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Nur der Eigentümer kann diesen Kalender verwalten.",
        ));
    }
    if !matches!(access, Access::Membership) && row["role"] == "invited" {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Bitte die Kalendereinladung zuerst annehmen.",
        ));
    }
    if matches!(access, Access::Write) && !matches!(row["role"].as_str(), Some("owner" | "editor"))
    {
        return Err(ApiError(
            StatusCode::FORBIDDEN,
            "Dieser Kalender ist nur zum Ansehen freigegeben.",
        ));
    }
    Ok(row)
}

fn calendar(row: Value) -> Value {
    let row = crate::drive::public_row(SqlJson(row));
    [
        "id", "owner_id", "title", "revision", "archived", "created", "updated",
    ]
    .into_iter()
    .map(|key| (key.to_owned(), row[key].clone()))
    .collect()
}
fn share(row: Value) -> Value {
    ["id", "recipient_id", "role", "state", "revision"]
        .into_iter()
        .map(|key| (key.to_owned(), row[key].clone()))
        .collect()
}
fn title(value: &str) -> Result<&str, ApiError> {
    if value.chars().count() > 100 || value.trim().is_empty() || value.contains('\0') {
        return Err(invalid());
    }
    Ok(value.trim())
}
fn role(value: &str, revision: i32) -> Result<(), ApiError> {
    if revision < 1 || !matches!(value, "reader" | "editor") {
        return Err(invalid());
    }
    Ok(())
}
const CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Kalender inzwischen geändert. Bitte neu laden.",
);
const SHARE_CHANGED: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Freigabe inzwischen geändert. Bitte neu laden.",
);

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Create {
    id: Uuid,
    title: String,
}
pub(crate) async fn create(
    State(db): State<Database>,
    headers: HeaderMap,
    Json(body): Json<Create>,
) -> Result<Json<Value>, ApiError> {
    let title = title(&body.title)?;
    let mut tx = begin(&db, &headers, &Method::POST).await?;
    sqlx::query("SELECT lumen_lock_inbox_task($1)")
        .bind(crate::task_read::device(&tx))
        .execute(tx.connection())
        .await?;

    let old: Option<SqlJson<Value>> =
        sqlx::query_scalar("SELECT to_jsonb(c) FROM inbox_calendars c WHERE id=$1")
            .bind(body.id)
            .fetch_optional(tx.connection())
            .await?;
    let row = if let Some(old) = old {
        if old.0["owner_id"] != tx.session.id.to_string()
            || old.0["title"] != title
            || old.0["archived"] != false
        {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Kalenderkennung wird bereits verwendet.",
            ));
        }
        old.0
    } else {
        sqlx::query_scalar::<_, SqlJson<Value>>("INSERT INTO inbox_calendars(id,owner_id,title) VALUES($1,lumen_uid(),$2) ON CONFLICT DO NOTHING RETURNING to_jsonb(inbox_calendars)")
            .bind(body.id).bind(title).fetch_optional(tx.connection()).await?
            .ok_or(ApiError(StatusCode::CONFLICT, "Diese Kalenderkennung wird bereits verwendet."))?.0
    };
    let mut result = calendar(row);
    result["role"] = json!("owner");
    tx.commit().await?;
    Ok(Json(result))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Edit {
    revision: i32,
    title: String,
    #[serde(default)]
    archived: bool,
}
pub(crate) async fn edit(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    Json(body): Json<Edit>,
) -> Result<Json<Value>, ApiError> {
    let title = title(&body.title)?;
    if body.revision < 1 {
        return Err(invalid());
    }
    let mut tx = begin(&db, &headers, &Method::PUT).await?;
    let old = guard(&mut tx, id, Access::Owner, true).await?;
    if old["revision"] != body.revision {
        return Err(CHANGED);
    }
    let row: SqlJson<Value> = sqlx::query_scalar("UPDATE inbox_calendars SET title=$2,archived=$3,revision=revision+1,updated=now() WHERE id=$1 RETURNING to_jsonb(inbox_calendars)")
        .bind(id).bind(title).bind(body.archived).fetch_one(tx.connection()).await?;
    tx.commit().await?;
    Ok(Json(calendar(row.0)))
}

pub(crate) async fn shares(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, &Method::GET).await?;
    guard(&mut tx, id, Access::Owner, false).await?;
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(m) FROM inbox_calendar_members m WHERE calendar_id=$1 ORDER BY created,id",
    )
    .bind(id)
    .fetch_all(tx.connection())
    .await?;
    let ids = rows
        .iter()
        .map(|r| {
            r.0["recipient_id"]
                .as_str()
                .and_then(|v| v.parse::<Uuid>().ok())
                .ok_or_else(invalid)
        })
        .collect::<Result<Vec<_>, _>>()?;
    // Names/emails are looked up only after calendar-owner authorization, for its own recipients.
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let people: Vec<(Uuid, SqlJson<Value>)> = sqlx::query_as("SELECT id,jsonb_build_object('id',id,'name',name,'email',email) FROM users WHERE id=ANY($1)")
        .bind(&ids).fetch_all(tx.connection()).await?;
    let people = people
        .into_iter()
        .collect::<std::collections::HashMap<_, _>>();
    let result = rows
        .into_iter()
        .zip(ids)
        .map(|(r, id)| {
            let mut row = share(r.0);
            row["person"] = people.get(&id).map_or(Value::Null, |v| v.0.clone());
            row
        })
        .collect::<Vec<_>>();
    tx.commit().await?;
    Ok(Json(json!(result)))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Invite {
    email: String,
    #[serde(default = "reader")]
    role: String,
    revision: i32,
}
fn reader() -> String {
    "reader".into()
}
pub(crate) async fn invite(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    Json(body): Json<Invite>,
) -> Result<Json<Value>, ApiError> {
    role(&body.role, body.revision)?;
    crate::inbox_identity::address(&body.email)?;
    let mut tx = begin(&db, &headers, &Method::POST).await?;
    crate::task_approvals::needs_key(&mut tx).await?;
    let row = guard(&mut tx, id, Access::Owner, false).await?;
    if row["revision"] != body.revision {
        return Err(CHANGED);
    }
    sqlx::query("RESET ROLE").execute(tx.connection()).await?;
    let recipient: Option<Uuid> =
        sqlx::query_scalar("SELECT id FROM users WHERE lower(email)=$1 AND active")
            .bind(body.email.trim().to_lowercase())
            .fetch_optional(tx.connection())
            .await?;
    sqlx::query("SET LOCAL ROLE lumen_app")
        .execute(tx.connection())
        .await?;
    let recipient = recipient.filter(|id| *id != tx.session.id).ok_or(ApiError(
        StatusCode::BAD_REQUEST,
        "Aktives anderes Lumen-Konto auf diesem Server erforderlich.",
    ))?;
    let old: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(m) FROM inbox_calendar_members m WHERE calendar_id=$1 AND recipient_id=$2",
    )
    .bind(id)
    .bind(recipient)
    .fetch_optional(tx.connection())
    .await?;
    let row = if let Some(row) = old {
        if row.0["role"] != body.role {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Diese Person wurde bereits eingeladen. Bearbeite die bestehende Freigabe.",
            ));
        }
        row.0
    } else {
        sqlx::query_scalar::<_, SqlJson<Value>>("INSERT INTO inbox_calendar_members(id,calendar_id,recipient_id,role) VALUES($1,$2,$3,$4) RETURNING to_jsonb(inbox_calendar_members)")
            .bind(Uuid::new_v4()).bind(id).bind(recipient).bind(body.role).fetch_one(tx.connection()).await?.0
    };
    tx.commit().await?;
    Ok(Json(share(row)))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct ShareEdit {
    role: String,
    revision: i32,
}
pub(crate) async fn edit_share(
    State(db): State<Database>,
    Path((id, grant)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
    Json(body): Json<ShareEdit>,
) -> Result<Json<Value>, ApiError> {
    role(&body.role, body.revision)?;
    let mut tx = begin(&db, &headers, &Method::PUT).await?;
    crate::task_approvals::needs_key(&mut tx).await?;
    guard(&mut tx, id, Access::Owner, false).await?;
    let row: SqlJson<Value> = sqlx::query_scalar("UPDATE inbox_calendar_members SET role=$3,revision=revision+1,updated=now() WHERE id=$1 AND calendar_id=$2 AND revision=$4 RETURNING to_jsonb(inbox_calendar_members)")
        .bind(grant).bind(id).bind(body.role).bind(body.revision).fetch_optional(tx.connection()).await?.ok_or(SHARE_CHANGED)?;
    tx.commit().await?;
    Ok(Json(share(row.0)))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Revision {
    revision: i32,
}
pub(crate) async fn remove_share(
    State(db): State<Database>,
    Path((id, grant)): Path<(Uuid, Uuid)>,
    Query(body): Query<Revision>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    if body.revision < 1 {
        return Err(invalid());
    }
    let mut tx = begin(&db, &headers, &Method::DELETE).await?;
    guard(&mut tx, id, Access::Owner, false).await?;
    if sqlx::query(
        "DELETE FROM inbox_calendar_members WHERE calendar_id=$1 AND id=$2 AND revision=$3",
    )
    .bind(id)
    .bind(grant)
    .bind(body.revision)
    .execute(tx.connection())
    .await?
    .rows_affected()
        != 1
    {
        return Err(SHARE_CHANGED);
    }
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Membership {
    grant_id: Uuid,
    action: String,
}
pub(crate) async fn membership(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    Json(body): Json<Membership>,
) -> Result<Json<Value>, ApiError> {
    if !matches!(body.action.as_str(), "accept" | "decline" | "leave") {
        return Err(invalid());
    }
    let mut tx = begin(&db, &headers, &Method::POST).await?;
    guard(&mut tx, id, Access::Membership, false).await?;
    let changed = if body.action == "accept" {
        sqlx::query_scalar::<_, bool>("SELECT lumen_calendar_accept($1,$2)")
            .bind(id)
            .bind(body.grant_id)
            .fetch_one(tx.connection())
            .await?
    } else {
        sqlx::query("DELETE FROM inbox_calendar_members WHERE calendar_id=$1 AND id=$2 AND recipient_id=lumen_uid()")
            .bind(id).bind(body.grant_id).execute(tx.connection()).await?.rows_affected() == 1
    };
    if !changed {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Diese Einladung ist nicht mehr aktuell.",
        ));
    }
    tx.commit().await?;
    Ok(Json(json!({"ok":true})))
}
