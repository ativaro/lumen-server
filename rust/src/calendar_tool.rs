//! Calendar tools use the same readers and proposal writers as the visible Inbox.
use crate::{
    access::{Database, ToolCall},
    api::{ApiError, invalid},
    calendar_proposals::{self as proposals, Asked, Target},
    mail_folders::Principal,
};
use axum::http::StatusCode;
use serde::Deserialize;
use serde_json::{Value, json};
use std::collections::BTreeMap;
use uuid::Uuid;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Account {
    account_id: Uuid,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Window {
    calendar_id: Uuid,
    start: String,
    end: String,
    #[serde(default)]
    after: Option<Uuid>,
    #[serde(default = "utc")]
    timezone: String,
}
fn utc() -> String {
    "UTC".into()
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct RemoteWindow {
    account_id: Uuid,
    calendar: String,
    start: String,
    end: String,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Filters<T> {
    filters: T,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Edit {
    calendar_id: Uuid,
    change: Change,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Change {
    request_id: Uuid,
    /// `id` and `revision` as read, and only the fields that change.
    event: BTreeMap<String, Value>,
    #[serde(default)]
    whole_series: bool,
    #[serde(default)]
    occurrence: Option<String>,
    #[serde(default)]
    cancel: bool,
}

pub(crate) async fn execute(
    db: &Database,
    mut call: ToolCall,
    operation: Option<Uuid>,
    proof: &[u8],
) -> Result<Value, ApiError> {
    let args = call.arguments.clone();
    let result = match call.name.as_str() {
        "lumen_inbox_calendars" => {
            if args != json!({}) {
                return Err(invalid());
            }
            json!(
                crate::calendar_shared::overview_in(&mut call.request, false)
                    .await?
                    .into_iter()
                    .filter(|v| v["role"] != "invited")
                    .collect::<Vec<_>>()
            )
        }
        "lumen_calendar_accounts" => {
            if args != json!({}) {
                return Err(invalid());
            }
            json!(crate::calendar_accounts::list_in(&mut call.request).await?)
        }
        "lumen_inbox_calendar_edit" => {
            operation.ok_or_else(invalid)?;
            let Edit {
                calendar_id,
                change,
            } = serde_json::from_value(args).map_err(|_| invalid())?;
            // A connected calendar is changed at its provider, and from Lumen only as far as the app does there.
            let connected: bool = sqlx::query_scalar(
                "SELECT EXISTS(SELECT 1 FROM calendar_external_collections WHERE id=$1)",
            )
            .bind(calendar_id)
            .fetch_one(call.request.connection())
            .await?;
            if connected {
                return Err(ApiError(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    "Verbundener Kalender: Absagen und einzelne Termine einer Serie gehen nur im ursprünglichen Kalender. Andere Änderungen dort schlägt lumen_calendar_propose vor.",
                ));
            }
            let mut fields = change.event;
            let id = fields
                .remove("id")
                .and_then(|v| v.as_str()?.parse().ok())
                .ok_or_else(invalid)?;
            let revision = fields
                .remove("revision")
                .and_then(|v| i32::try_from(v.as_i64()?).ok())
                .ok_or_else(invalid)?;
            proposals::prepare_local(
                &mut call.request,
                calendar_id,
                Asked::Named { revision, fields },
                Some(change.request_id),
                Some(Target {
                    id,
                    whole_series: change.whole_series,
                    occurrence: change.occurrence,
                    cancel: change.cancel,
                }),
            )
            .await?
        }
        "lumen_inbox_calendar_propose" => {
            let id = operation.ok_or_else(invalid)?;
            let mut args = args;
            let fields = args.as_object_mut().ok_or_else(invalid)?;
            let calendar = fields
                .remove("calendar_id")
                .and_then(|v| v.as_str().and_then(|s| s.parse::<Uuid>().ok()))
                .ok_or_else(invalid)?;
            if fields.get("recurrence").is_some_and(Value::is_null) {
                fields.insert("recurrence".into(), json!({}));
            }
            fields.insert("id".into(), json!(id));
            // No zone named: the person's own. A series under UTC would slip an hour at the change of the clocks.
            if fields
                .get("timezone")
                .and_then(Value::as_str)
                .unwrap_or_default()
                .is_empty()
            {
                let zone = crate::notification_delivery::settings(&mut call.request)
                    .await?
                    .zone()
                    .to_owned();
                fields.insert("timezone".into(), json!(zone));
            }
            let event = serde_json::from_value(args).map_err(|_| invalid())?;
            proposals::prepare_local(&mut call.request, calendar, Asked::Whole(event), None, None)
                .await?
        }
        _ => {
            // A calendar's server answers while no lock is held on the task.
            let name = call.name.clone();
            call.release().await?;
            return remote(db, &name, args, operation, Principal::Call(proof)).await;
        }
    };
    call.finish().await?;
    Ok(result)
}

/// Gives every listed appointment the address that opens it, for the sources of an answer.
fn linked(result: &mut Value) {
    for item in result["items"].as_array_mut().into_iter().flatten() {
        if let (Some(calendar), Some(id)) = (item["calendar_id"].as_str(), item["id"].as_str()) {
            let link = format!("/?app=inbox&calendar={calendar}&event={id}");
            item["link"] = json!(one_time_link(link, item, item["occurrence_key"].as_str()));
        }
    }
}

/// The address of the appointment `shown`. One time of a series is named by its `occurrence_key`, as the app does; a
/// single one needs none and is still found after it moved.
pub(crate) fn one_time_link(mut link: String, shown: &Value, occurrence: Option<&str>) -> String {
    let series = shown["repeat"].as_str().is_some_and(|kind| kind != "none");
    if let Some(key) = occurrence.filter(|_| series) {
        link.push_str("&occurrence=");
        link.extend(form_urlencoded::byte_serialize(key.as_bytes()));
    }
    link
}

/// The tools that ask a calendar's server; every transaction of theirs proves the call again.
async fn remote(
    db: &Database,
    name: &str,
    args: Value,
    operation: Option<Uuid>,
    principal: Principal<'_>,
) -> Result<Value, ApiError> {
    match name {
        "lumen_calendars_list" => {
            let args: Account = serde_json::from_value(args).map_err(|_| invalid())?;
            crate::calendar_remote::read(db, principal, args.account_id, None).await
        }
        "lumen_calendar_events" => {
            let args: RemoteWindow = serde_json::from_value(args).map_err(|_| invalid())?;
            crate::calendar_remote::read(
                db,
                principal,
                args.account_id,
                Some(crate::calendar_remote::Window {
                    calendar: args.calendar,
                    start: args.start,
                    end: args.end,
                }),
            )
            .await
        }
        "lumen_inbox_calendar_events" => {
            let args: Window = serde_json::from_value(args).map_err(|_| invalid())?;
            let mut result = crate::calendar_view::read(
                db,
                principal,
                args.calendar_id,
                crate::calendar_view::Window {
                    start: args.start,
                    end: args.end,
                    after: args.after,
                    timezone: args.timezone,
                    fresh: Some("true".into()),
                },
            )
            .await?;
            linked(&mut result);
            Ok(result)
        }
        "lumen_inbox_calendar_search" => {
            let args: Filters<crate::calendar_search::Search> =
                serde_json::from_value(args).map_err(|_| invalid())?;
            let mut result = crate::calendar_search::search_in(db, principal, args.filters).await?;
            linked(&mut result);
            Ok(result)
        }
        "lumen_inbox_calendar_availability" => {
            let args: Filters<crate::calendar_search::Availability> =
                serde_json::from_value(args).map_err(|_| invalid())?;
            crate::calendar_search::availability_in(db, principal, args.filters).await
        }
        "lumen_calendar_propose" => {
            let mut args = args;
            args.as_object_mut()
                .ok_or_else(invalid)?
                .insert("id".into(), json!(operation.ok_or_else(invalid)?));
            let event = serde_json::from_value(args).map_err(|_| invalid())?;
            proposals::prepare_external(db, principal, event).await
        }
        _ => Err(invalid()),
    }
}
