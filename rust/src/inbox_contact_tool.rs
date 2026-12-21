//! Contact tools use the address book's private readers and revision-bound mutations.
use crate::{
    access::ToolCall,
    api::{ApiError, invalid},
    inbox_contacts,
};
use serde::Deserialize;
use serde_json::Value;
use uuid::Uuid;

#[derive(Default, Deserialize)]
#[serde(default, deny_unknown_fields)]
struct List {
    search: String,
    after: Option<Uuid>,
    favorite: bool,
    trash: bool,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Save {
    contact: inbox_contacts::Contact,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Archive {
    contact_id: Uuid,
    revision: i32,
    #[serde(default = "yes")]
    trash: bool,
}
fn yes() -> bool {
    true
}
#[derive(Default, Deserialize)]
#[serde(default, deny_unknown_fields)]
struct Query {
    query: String,
}

pub(crate) async fn execute(
    call: &mut ToolCall,
    operation: Option<Uuid>,
) -> Result<Value, ApiError> {
    crate::inbox_metadata::lock(&mut call.request).await?;
    match call.name.as_str() {
        "lumen_inbox_contacts" => {
            let args: List =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            if args.search.chars().count() > if call.task_id().is_some() { 200 } else { 300 } {
                return Err(invalid());
            }
            inbox_contacts::list_in(
                &mut call.request,
                args.search,
                args.after,
                args.favorite,
                args.trash,
            )
            .await
        }
        "lumen_inbox_recipients" => {
            let args: Query =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            crate::inbox_recipients::suggest_in(&mut call.request, args.query).await
        }
        "lumen_inbox_contact_save" => {
            operation.ok_or_else(invalid)?;
            let args: Save =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            let target = (args.contact.revision > 0).then_some(args.contact.id);
            inbox_contacts::write_lock(&mut call.request).await?;
            let mut value =
                inbox_contacts::save_in(&mut call.request, args.contact, target).await?;
            // A new contact of a run about a message leads back to it; one that is only changed was not made from it.
            if let (None, Some(task), Some(id)) = (
                target,
                call.task_id(),
                value["id"].as_str().and_then(|id| id.parse::<Uuid>().ok()),
            ) {
                crate::chat_links::made_in_run(&mut call.request, task, "contact", id).await?;
            }
            value["url"] = Value::String(format!(
                "/?app=inbox&contact={}",
                value["id"].as_str().ok_or_else(invalid)?
            ));
            Ok(value)
        }
        "lumen_inbox_contact_archive" => {
            operation.ok_or_else(invalid)?;
            let args: Archive =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            inbox_contacts::write_lock(&mut call.request).await?;
            inbox_contacts::archive_in(
                &mut call.request,
                args.contact_id,
                args.revision,
                args.trash,
            )
            .await
        }
        _ => Err(invalid()),
    }
}
