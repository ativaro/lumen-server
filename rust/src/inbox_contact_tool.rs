//! Contact tools use the address book's private readers and revision-bound mutations.
use crate::{
    access::{Database, ToolCall},
    api::{ApiError, invalid},
    inbox_contacts,
    inbox_recipients::{self, Connected},
};
use serde::Deserialize;
use serde_json::{Map, Value};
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
    contact: Map<String, Value>,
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

/// Own contacts, correspondence and, from three characters, the connection chosen for contacts. That one is asked
/// while no lock is held on the call.
pub(crate) async fn recipients(
    db: &Database,
    mut call: ToolCall,
    proof: &[u8],
) -> Result<Value, ApiError> {
    call.workflow(db).await?;
    crate::inbox_metadata::lock(&mut call.request).await?;
    let args: Query = serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
    let user = call.request.session.id;
    let mut connected = Ok(Connected::Found(Vec::new()));
    if let Some(chosen) = inbox_recipients::chosen(&mut call.request, &args.query).await? {
        let asked = async { Ok(inbox_recipients::ask(db, user, chosen, &args.query).await) };
        (call, connected) = crate::tool::unlocked(db, call, proof, asked).await?;
        crate::inbox_metadata::lock(&mut call.request).await?;
    }
    let (found, failed) = match connected {
        Ok(Connected::Found(found)) => (found, None),
        Ok(Connected::SignIn(_)) => (Vec::new(), Some(inbox_recipients::SIGN_IN)),
        Err(error) => (Vec::new(), Some(error)),
    };
    let value = inbox_recipients::suggest_in(&mut call.request, args.query, found).await?;
    call.finish().await?;
    match failed {
        // An empty answer would say that there is nobody.
        Some(error) if value.as_array().is_some_and(Vec::is_empty) => Err(error),
        _ => Ok(value),
    }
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
        "lumen_inbox_contact_save" => {
            operation.ok_or_else(invalid)?;
            let Save { contact: mut named } =
                serde_json::from_value(call.arguments.clone()).map_err(|_| invalid())?;
            inbox_contacts::write_lock(&mut call.request).await?;
            // A change keeps what it does not name; a new contact (revision 0) has that empty.
            if named.get("revision").and_then(Value::as_i64) > Some(0) {
                let id = named.get("id").and_then(|id| id.as_str()?.parse().ok());
                let stored = inbox_contacts::row(&mut call.request, id.ok_or_else(invalid)?)
                    .await?
                    .ok_or(inbox_contacts::MISSING)?;
                let Value::Object(mut contact) = inbox_contacts::record(stored)? else {
                    return Err(invalid());
                };
                contact.extend(named);
                named = contact;
            } else if named.get("name").is_none_or(Value::is_null) {
                return Err(ApiError(
                    axum::http::StatusCode::UNPROCESSABLE_ENTITY,
                    "Ein neuer Kontakt braucht einen Namen.",
                ));
            }
            let contact: inbox_contacts::Contact =
                serde_json::from_value(Value::Object(named)).map_err(|_| invalid())?;
            let target = (contact.revision > 0).then_some(contact.id);
            let mut value = inbox_contacts::save_in(&mut call.request, contact, target).await?;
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
