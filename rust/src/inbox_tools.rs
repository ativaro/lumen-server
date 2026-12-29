//! Inbox read tools of the assistant: accounts, folders, labels, organized mail, provider search,
//! threads, opened Inbox views and attachment text. The same readers as the Inbox app; account
//! credentials never leave, and no call marks, moves or sends a message.
use crate::{
    access::{Database, ToolCall},
    api::{ApiError, invalid},
    file_upload::python_json,
    inbox_chat::{ChatScope, Who},
    mail_folders::{Principal, Read, request_as},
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
struct Labels {
    #[serde(default)]
    account_id: Option<Uuid>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Organized {
    view: String,
    #[serde(default)]
    after: Option<Uuid>,
    #[serde(default)]
    label: Option<String>,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Search {
    account_id: Uuid,
    #[serde(default)]
    filters: Option<crate::inbox_search::Search>,
    #[serde(default)]
    checked: bool,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Message {
    message_id: Uuid,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct View {
    area: String,
    #[serde(default)]
    resource: Option<Uuid>,
    #[serde(default)]
    calendar: Option<Uuid>,
    #[serde(default)]
    occurrence: Option<String>,
    #[serde(default)]
    offset: usize,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Attachment {
    message_id: Uuid,
    part: usize,
    #[serde(default)]
    offset: u64,
}

fn parse<T: serde::de::DeserializeOwned>(value: &Value) -> Result<T, ApiError> {
    serde_json::from_value(value.clone()).map_err(|_| invalid())
}

/// An opened Inbox view as paged JSON text; mail, contact and event text is untrusted data.
/// Gives every listed thing the address that opens it, for the sources of an answer.
fn linked(items: &mut Value, id: &str, field: &str) {
    for item in items.as_array_mut().into_iter().flatten() {
        if let Some(found) = item[id].as_str() {
            item["link"] = json!(format!("/?app=inbox&{field}={found}"));
        }
    }
}

async fn view(db: &Database, call: ToolCall, proof: &[u8]) -> Result<Value, ApiError> {
    let args: View = parse(&call.arguments)?;
    if args.offset > 2_000_000 {
        return Err(invalid());
    }
    if args.area == "mail" && args.resource.is_none() {
        return Err(ApiError(
            axum::http::StatusCode::UNPROCESSABLE_ENTITY,
            "Bitte die Nachrichtenreferenz verwenden.",
        ));
    }
    // Where an answer can point for what it read here: a tap opens it.
    let link = args.resource.and_then(|id| match args.area.as_str() {
        "mail" => Some(format!("/?app=inbox&mail={id}")),
        "calendar" => args
            .calendar
            .map(|calendar| format!("/?app=inbox&calendar={calendar}&event={id}")),
        _ => None,
    });
    let occurrence = args.occurrence.clone();
    let scope = ChatScope::of(args.area, args.resource, args.calendar, args.occurrence)?;
    call.finish().await?;
    let (title, mut value) = crate::inbox_chat::source(db, Who::Tool(proof), &scope, false).await?;
    // Said beside the text, where the receipt reads it (`tool_dispatch`).
    let checked = value
        .as_object_mut()
        .and_then(|value| value.remove("checked_senders"));
    let link =
        link.map(|link| crate::calendar_tool::one_time_link(link, &value, occurrence.as_deref()));
    let text = python_json(&value);
    let length = text.chars().count();
    let end = args.offset + 24000;
    let mut result = json!({"title":title,"link":link,
        "text":text.chars().skip(args.offset).take(24000).collect::<String>(),
        "next_offset":if length > end { Some(end) } else { None }});
    if let Some(checked) = checked {
        result["checked_senders"] = checked;
    }
    Ok(result)
}

/// Attachment text through the shared isolated document reader, without a Drive copy.
/// One attachment of a mail of hers into `output`: its name, MIME type, size and sum. The call's transaction ends
/// before the mailbox is asked.
pub(crate) async fn fetch(
    db: &Database,
    mut call: ToolCall,
    proof: &[u8],
    message: Uuid,
    part: usize,
    output: std::fs::File,
    limit: u64,
) -> Result<(Value, Value), ApiError> {
    let source = crate::inbox_messages::reference(&mut call.request, message, false).await?;
    call.pause().await?;
    let number = |key: &str| {
        source[key]
            .as_u64()
            .and_then(|value| u32::try_from(value).ok())
            .ok_or_else(invalid)
    };
    let account = crate::drive_edit::id(&source, "account_id")?.ok_or_else(invalid)?;
    let page = crate::mail_transport::AttachmentPage {
        message: crate::mail_transport::MessagePage {
            folder: source["folder"].as_str().ok_or_else(invalid)?.into(),
            uid: number("uid")?,
            validity: number("validity")?,
        },
        part,
        output: crate::mail_transport::AttachmentOutput::File(output),
        limit,
    };
    let (mut tx, _, value) =
        request_as(db, Principal::Tool(proof), account, Read::Attachment(page)).await?;
    let current = crate::inbox_messages::reference(&mut tx, message, false).await?;
    if ["account_id", "folder", "uid", "validity"]
        .iter()
        .any(|key| current[*key] != source[*key])
    {
        return Err(ApiError(
            axum::http::StatusCode::CONFLICT,
            "Die Mail wurde inzwischen verschoben. Bitte neu laden.",
        ));
    }
    tx.commit().await?;
    Ok((value, current))
}

async fn attachment(db: &Database, call: ToolCall, proof: &[u8]) -> Result<Value, ApiError> {
    let args: Attachment = parse(&call.arguments)?;
    if args.part >= 1000 || args.offset > 2_000_000 {
        return Err(invalid());
    }
    let temporary = tokio::task::spawn_blocking(tempfile::tempfile)
        .await
        .map_err(|_| invalid())?
        .map_err(crate::file_write::io_error)?;
    let output = temporary.try_clone().map_err(crate::file_write::io_error)?;
    let limit = crate::file_upload::quota()?.min(512 * 1024 * 1024);
    let wait = crate::waiting::of_a_tool(call.task_id());
    let (value, _) = fetch(db, call, proof, args.message_id, args.part, output, limit).await?;
    let name = value["name"].as_str().ok_or_else(invalid)?.to_owned();
    let reading = crate::document_source::capability(&json!({"name":name,"mime":value["mime"]}));
    if !reading.supported {
        return Ok(json!({"name":name,"supported":false,"reason":reading.reason}));
    }
    let mut place = db
        .reading_place(args.offset > 0, wait)
        .await?
        .ok_or(ApiError(
            axum::http::StatusCode::SERVICE_UNAVAILABLE,
            crate::document_source::BUSY,
        ))?;
    let root = tokio::task::spawn_blocking(|| {
        use std::os::unix::fs::DirBuilderExt;
        let root = std::env::var_os("LUMEN_DATA")
            .map_or_else(|| ".runtime/data".into(), std::path::PathBuf::from)
            .join("document-jobs");
        std::fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(&root)?;
        root.canonicalize()
    })
    .await
    .map_err(|_| invalid())?
    .map_err(crate::file_write::io_error)?;
    let mut tx = Principal::Tool(proof).begin(db).await?;
    // A mail attachment is read in the languages of the mailbox's person.
    let languages = crate::text_languages::of_person(&mut tx).await?;
    tx.commit().await?;
    use std::io::Seek;
    let mut file = temporary;
    file.rewind().map_err(crate::file_write::io_error)?;
    let mut text = crate::document_read::decode(
        file,
        reading.format,
        args.offset,
        None,
        None,
        &root,
        &mut place,
        false,
        &languages,
    )
    .await
    .map_err(|code| crate::document_source::Error::reading(code).told().0)?;
    // The mailbox may have changed while the reader worked.
    Principal::Tool(proof).begin(db).await?.commit().await?;
    text["name"] = json!(name);
    Ok(text)
}

/// Of a page of found mails only those whose whole content is checked as this sender's (`mail_sender`), with
/// nothing beside what that covers. Those that could not be looked at are named by their reference alone, the
/// others are counted.
async fn only_checked(
    db: &Database,
    proof: &[u8],
    wanted: &str,
    result: &mut Value,
) -> Result<(), ApiError> {
    let rows = std::mem::take(result["messages"].as_array_mut().ok_or_else(invalid)?);
    // Its own stop: a search takes up to 40 s and one check up to 55 s (turn, original, name server), and past the
    // 170 s of a tool call (`tool_dispatch::mode`) the whole answer is lost.
    let until = std::time::Instant::now() + std::time::Duration::from_secs(60);
    let mut kept = Vec::new();
    let mut unchecked = Vec::new();
    let total = rows.len();
    for row in rows {
        // A mail that shows another address can never be checked as this one (IMAP finds parts of an address): its
        // original is not fetched and no name server of its asked.
        let shown =
            crate::infrastructure_wishes::sender(row["sender"].as_str().unwrap_or_default()).1;
        let Some(reference) = row["reference_id"]
            .as_str()
            .filter(|_| shown == wanted.to_lowercase())
            .and_then(|id| id.parse().ok())
        else {
            continue;
        };
        let found = if std::time::Instant::now() < until {
            crate::mail_sender::of(db, Principal::Tool(proof), reference)
                .await
                .ok()
                .flatten()
        } else {
            None
        };
        let Some(found) = found else {
            unchecked.push(json!({"reference_id": reference}));
            continue;
        };
        if found["whole"] == true && found["sender"] == wanted {
            kept.push(Value::Object(
                [
                    "reference_id",
                    "reference_revision",
                    "account_id",
                    "folder",
                    "subject",
                    "sender",
                    "to",
                    "cc",
                    "sent",
                    "unread",
                ]
                .into_iter()
                .filter_map(|key| row.get(key).map(|value| (key.to_owned(), value.clone())))
                .collect(),
            ));
        }
    }
    result["left_out"] = json!(total - kept.len() - unchecked.len());
    result["unchecked"] = json!(unchecked);
    result["messages"] = json!(kept);
    result["checked_senders"] = json!([wanted]);
    Ok(())
}

pub(crate) async fn execute(
    db: &Database,
    mut call: ToolCall,
    proof: &[u8],
) -> Result<Value, ApiError> {
    call.workflow(db).await?;
    match call.name.as_str() {
        "lumen_inbox_read" => return view(db, call, proof).await,
        "lumen_inbox_attachment_read" => return attachment(db, call, proof).await,
        "lumen_inbox_folders" => {
            let args: Account = parse(&call.arguments)?;
            call.finish().await?;
            let (tx, _, result) =
                request_as(db, Principal::Tool(proof), args.account_id, Read::Folders).await?;
            tx.commit().await?;
            return Ok(result);
        }
        "lumen_inbox_search" => {
            let args: Search = parse(&call.arguments)?;
            let options = args.filters.unwrap_or_default();
            options.criteria()?;
            options.resume()?;
            let wanted = options.sender.trim().to_ascii_lowercase();
            if args.checked && crate::inbox_identity::address(&wanted).is_err() {
                return Err(ApiError(
                    axum::http::StatusCode::UNPROCESSABLE_ENTITY,
                    "Geprüfte Mails suchst du je Absender: filters.sender mit genau einer Mailadresse.",
                ));
            }
            call.finish().await?;
            let (mut tx, _, mut result) = request_as(
                db,
                Principal::Tool(proof),
                args.account_id,
                Read::Search(options),
            )
            .await?;
            crate::mail_messages::remember(
                &mut tx,
                args.account_id,
                result["messages"].as_array_mut().ok_or_else(invalid)?,
            )
            .await?;
            tx.commit().await?;
            if args.checked {
                only_checked(db, proof, &wanted, &mut result).await?;
            }
            linked(&mut result["messages"], "reference_id", "mail");
            return Ok(result);
        }
        "lumen_inbox_thread" => {
            let args: Message = parse(&call.arguments)?;
            let carried =
                crate::inbox_messages::carried(&mut call.request, args.message_id).await?;
            if let Some((account, page)) = carried {
                call.finish().await?;
                return crate::inbox_messages::carried_thread(
                    db,
                    Principal::Tool(proof),
                    account,
                    page,
                )
                .await;
            }
        }
        _ => {}
    }
    let result = match call.name.as_str() {
        "lumen_inbox_accounts" => {
            if call.arguments != json!({}) {
                return Err(invalid());
            }
            json!(crate::inbox_metadata::account_values(&mut call.request).await?)
        }
        "lumen_inbox_labels" => {
            let args: Labels = parse(&call.arguments)?;
            crate::inbox_messages::labels_in(&mut call.request, args.account_id).await?
        }
        "lumen_inbox_organized" => {
            let args: Organized = parse(&call.arguments)?;
            let mut result = crate::inbox_messages::organized_in(
                &mut call.request,
                &args.view,
                args.after,
                args.label.as_deref(),
            )
            .await?;
            linked(&mut result["items"], "id", "mail");
            result
        }
        "lumen_inbox_thread" => {
            let args: Message = parse(&call.arguments)?;
            crate::inbox_messages::thread_in(&mut call.request, args.message_id).await?
        }
        _ => return Err(invalid()),
    };
    call.finish().await?;
    Ok(result)
}
