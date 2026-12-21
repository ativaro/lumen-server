//! Calendar tools use the same readers and proposal writers as the visible Inbox.
use crate::{
    access::{Database, ToolCall},
    api::{ApiError, invalid},
    mail_folders::Principal,
};
use serde::Deserialize;
use serde_json::{Value, json};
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
struct Change {
    calendar_id: Uuid,
    change: crate::calendar_proposals::Change,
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
            let args: Change = serde_json::from_value(args).map_err(|_| invalid())?;
            let target = args.change.event.id;
            crate::calendar_proposals::prepare_local(
                &mut call.request,
                args.calendar_id,
                args.change.event,
                Some(args.change.request_id),
                Some(target),
                args.change.whole_series,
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
            let event = serde_json::from_value(args).map_err(|_| invalid())?;
            crate::calendar_proposals::prepare_local(
                &mut call.request,
                calendar,
                event,
                None,
                None,
                false,
            )
            .await?
        }
        _ => {
            // A calendar's server answers while no lock is held on the task.
            let name = call.name.clone();
            call.finish().await?;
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
            item["link"] = json!(format!("/?app=inbox&calendar={calendar}&event={id}"));
        }
    }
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
            crate::calendar_proposals::prepare_external(db, principal, event).await
        }
        _ => Err(invalid()),
    }
}
