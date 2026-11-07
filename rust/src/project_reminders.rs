use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, invalid},
    file_upload::Owner,
    notification_delivery::{self, Mode},
    project_collections,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::StatusCode,
};
use jiff::Timestamp;
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Reminder {
    revision: Value,
    #[serde(default)]
    reminder_revision: Value,
    #[serde(default)]
    due: Value,
    phone: bool,
}
pub(crate) async fn set(
    State(db): State<Database>,
    Path((project, id)): Path<(String, String)>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let uri = request.uri().clone();
    let method = request.method().clone();
    let (headers, value, slot) = crate::notes::input(
        &db,
        request,
        16 * 1024,
        Some(Scope::Area("projects")),
        "projects",
    )
    .await?;
    let project = project.parse::<Uuid>().map_err(|_| invalid())?;
    let id = id.parse::<Uuid>().map_err(|_| invalid())?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        let mut tx = project_collections::begin(&db, &headers, &method, &uri).await?;
        let result = apply(&mut tx, project, id, value).await?;
        tx.commit().await?;
        Ok(result)
    })
    .await
    .map(Json)
}

pub(crate) async fn apply(
    tx: &mut RequestTransaction,
    project: Uuid,
    id: Uuid,
    mut value: Value,
) -> Result<Value, ApiError> {
    value["phone"] = json!(crate::drive_edit::boolean(&value, "phone", Some(false))?);
    if value.get("reminder_revision").is_none() {
        value["reminder_revision"] = json!(0);
    }
    let body: Reminder = serde_json::from_value(value).map_err(|_| invalid())?;
    let revision = project_collections::revision(&body.revision)?;
    let reminder_revision = project_collections::item_revision(&body.reminder_revision)?;
    let due = if body.due.is_null() {
        None
    } else {
        let date = crate::note_capture::local_time(&body.due)?;
        if date.time.tz_offset.is_none() {
            return Err(invalid());
        }
        let timestamp = Timestamp::new(date.timestamp_tz(), (date.time.microsecond * 1000) as i32)
            .map_err(|_| invalid())?;
        let now = Timestamp::now();
        if timestamp <= now
            || timestamp
                > now
                    .checked_add(jiff::SignedDuration::from_secs(366 * 86400))
                    .map_err(|_| invalid())?
        {
            return Err(invalid());
        }
        Some(timestamp)
    };
    let collection = project_collections::current(tx, project).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("project:{project}"))
        .execute(tx.connection())
        .await?;
    let item: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(p) FROM project_items p WHERE id=$1 AND project_id=$2 AND kind='manual'",
    )
    .bind(id)
    .bind(project)
    .fetch_optional(tx.connection())
    .await?;
    let item = item
        .ok_or(ApiError(
            StatusCode::NOT_FOUND,
            "Projektaufgabe nicht gefunden.",
        ))?
        .0;
    if item["revision"].as_i64() != Some(revision) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Der Eintrag wurde inzwischen geändert. Neu laden und Änderungen vergleichen.",
        ));
    }
    if item["done"] == true || item["archived"] == true || collection["archived"] == true {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Nur offene Aufgaben können erinnern.",
        ));
    }
    let user = tx.session.id;
    let mut prefs = notification_delivery::settings(tx).await?;
    let old:Option<(i64,i64)>=sqlx::query_as("SELECT r.notification_id,n.state_revision FROM project_task_reminders r JOIN notifications n ON n.id=r.notification_id WHERE r.item_id=$1 AND r.user_id=$2 FOR UPDATE OF r,n").bind(id).bind(user).fetch_optional(tx.connection()).await?;
    if reminder_revision != old.map(|r| r.1).unwrap_or(0) {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Erinnerung inzwischen geändert. Bitte neu laden.",
        ));
    }
    if let Some(due) = due {
        let owner = Owner(user, None);
        let key = format!("project-task:{id}");
        let origin = json!({"kind":"project","id":project,"item_id":id});
        let notice:Option<i64>=sqlx::query_scalar("INSERT INTO notifications(user_id,data_owner,title,body,kind,source_key,origin,visible_after) VALUES($1,$2::text::lumen_data_owner,$3,$4,'reminder',$5,$6,$7::text::timestamptz) ON CONFLICT(user_id,source_key) WHERE source_key IS NOT NULL DO UPDATE SET title=excluded.title,body=excluded.body,kind=excluded.kind,task_id=excluded.task_id,origin=excluded.origin,attention=excluded.attention,proactive=excluded.proactive,visible_after=excluded.visible_after,updated=clock_timestamp(),read=false,archived=false,resolved=false,snoozed_until=NULL WHERE ROW(notifications.title,notifications.body,notifications.kind,notifications.origin,notifications.attention,notifications.task_id,notifications.proactive) IS DISTINCT FROM ROW(excluded.title,excluded.body,excluded.kind,excluded.origin,excluded.attention,excluded.task_id,excluded.proactive) RETURNING id")
                .bind(user).bind(owner.sql()).bind(item["title"].as_str().ok_or_else(invalid)?).bind(collection["title"].as_str().ok_or_else(invalid)?).bind(&key).bind(SqlJson(origin)).bind(due.to_string()).fetch_optional(tx.connection()).await?;
        let notice = if let Some(notice) = notice {
            notification_delivery::schedule(tx, notice, "reminder", due, &prefs).await?;
            crate::drive_edit::event(tx, &owner, "notification.created", json!({"id":notice}))
                .await?;
            notice
        } else {
            sqlx::query_scalar("SELECT id FROM notifications WHERE user_id=$1 AND source_key=$2")
                .bind(user)
                .bind(key)
                .fetch_one(tx.connection())
                .await?
        };
        sqlx::query("UPDATE notifications SET visible_after=$2::text::timestamptz,resolved=false,archived=false,read=false,snoozed_until=NULL,state_revision=state_revision+1,updated=clock_timestamp() WHERE id=$1").bind(notice).bind(due.to_string()).execute(tx.connection()).await?;
        sqlx::query("INSERT INTO project_task_reminders(item_id,project_id,user_id,due,phone,notification_id) VALUES($1,$2,$3,$4::text::timestamptz,$5,$6) ON CONFLICT(item_id,user_id) DO UPDATE SET due=excluded.due,phone=excluded.phone,notification_id=excluded.notification_id").bind(id).bind(project).bind(user).bind(due.to_string()).bind(body.phone).bind(notice).execute(tx.connection()).await?;
        prefs.modes.insert(
            "reminder".into(),
            if body.phone {
                Mode::Immediate
            } else {
                Mode::Inbox
            },
        );
        notification_delivery::schedule(tx, notice, "reminder", due, &prefs).await?;
    } else if let Some((notice, _)) = old {
        sqlx::query("UPDATE notifications SET resolved=true,push_pending=false,updated=clock_timestamp() WHERE id=$1").bind(notice).execute(tx.connection()).await?;
        sqlx::query("DELETE FROM project_task_reminders WHERE item_id=$1 AND user_id=$2")
            .bind(id)
            .bind(user)
            .execute(tx.connection())
            .await?;
    }
    let result = crate::project_tasks::values(tx, project, Some(id), None)
        .await?
        .pop()
        .ok_or_else(invalid)?;
    Ok(result)
}
