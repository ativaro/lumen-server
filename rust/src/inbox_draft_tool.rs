//! Inbox draft tools share the HTTP writer.
use crate::inbox_draft_files::{self as files, Source};
use crate::{
    access::{Database, RequestTransaction, ToolCall},
    api::{ApiError, invalid},
};
use serde::Deserialize;
use serde_json::{Map, Value, json};
use std::io::{Read, Write};
use uuid::Uuid;

const CHANGED: ApiError = ApiError(
    axum::http::StatusCode::CONFLICT,
    "Entwurf inzwischen geändert oder bereits freigegeben. Bitte neu laden.",
);
const INCOMPLETE: ApiError = ApiError(
    axum::http::StatusCode::UNPROCESSABLE_ENTITY,
    "Für einen neuen Entwurf account_id, recipients, subject und body angeben.",
);

fn replay(row: &Value, operation: Uuid, ids: &[Uuid]) -> Result<bool, ApiError> {
    let Some(saved) = row["details"]["attachment_calls"].get(operation.to_string()) else {
        return Ok(false);
    };
    let attached = row["details"]["attachments"]
        .as_array()
        .ok_or_else(invalid)?;
    if saved != &json!(ids)
        || ids
            .iter()
            .any(|id| !attached.iter().any(|a| a["id"] == json!(id)))
    {
        return Err(CHANGED);
    }
    Ok(true)
}

/// The tool that changes a draft that is there; `lumen_inbox_draft` makes a new one.
pub(crate) const EDIT: &str = "lumen_inbox_draft_edit";

/// What a change of a draft names, besides the files it adds (`files::sources`).
struct Edit {
    id: Uuid,
    revision: i64,
    /// The fields it names: null or empty takes one away, one that is not here stays as stored.
    fields: Map<String, Value>,
    removed: Vec<Uuid>,
}

impl Edit {
    fn keep_formatting(&mut self, row: &Value, english: bool) {
        // The text that stands, sent back, is no new one: its formatting and pictures stay.
        if (self.fields.get("body"))
            .is_some_and(|body| crate::inbox_draft_write::unchanged(row, body, english))
        {
            self.fields.remove("body");
        }
    }
}

fn edit_of(mut args: Value) -> Result<(Edit, Vec<crate::inbox_draft_files::Source>), ApiError> {
    crate::code_source::fields(
        &args,
        &[
            "id",
            "revision",
            "recipients",
            "cc",
            "bcc",
            "subject",
            "body",
            "attachments",
            "remove_attachments",
        ],
    )?;
    if args["attachments"].is_null() {
        args.as_object_mut()
            .ok_or_else(invalid)?
            .remove("attachments");
    }
    let sources = crate::inbox_draft_files::sources(&mut args)?;
    let mut fields = args.as_object().ok_or_else(invalid)?.clone();
    let id = fields
        .remove("id")
        .and_then(|id| id.as_str()?.parse().ok())
        .ok_or_else(invalid)?;
    let revision = fields
        .remove("revision")
        .and_then(|revision| revision.as_i64())
        .filter(|revision| *revision >= 1)
        .ok_or_else(invalid)?;
    let removed: Vec<Uuid> = match fields.remove("remove_attachments") {
        None | Some(Value::Null) => vec![],
        Some(ids) => serde_json::from_value(ids).map_err(|_| invalid())?,
    };
    let text = |value: &Value, limit: usize, breaks: bool| {
        value.as_str().is_some_and(|text| {
            text.chars().count() <= limit
                && !text.contains('\0')
                && (breaks || !text.contains(['\r', '\n']))
        })
    };
    for (key, value) in &fields {
        let fine = value.is_null()
            || match key.as_str() {
                "subject" => text(value, 200, false),
                "body" => text(value, 60000, true),
                _ => value.as_array().is_some_and(|list| {
                    list.iter().all(|address| {
                        address
                            .as_str()
                            .is_some_and(|a| crate::inbox_identity::address(a).is_ok())
                    })
                }),
            };
        if !fine {
            return Err(invalid());
        }
    }
    if fields.is_empty() && removed.is_empty() && sources.is_empty() {
        return Err(invalid());
    }
    Ok((
        Edit {
            id,
            revision,
            fields,
            removed,
        },
        sources,
    ))
}

/// The draft and the state of it a stop names, and nothing else.
fn stop_of(arguments: &Value) -> Result<(Uuid, i64), ApiError> {
    crate::code_source::fields(arguments, &["id", "revision", "action"])?;
    let id = arguments["id"].as_str().and_then(|id| id.parse().ok());
    let revision = arguments["revision"].as_i64().filter(|at| *at >= 1);
    match (id, revision) {
        (Some(id), Some(revision)) if arguments["action"] == "unschedule" => Ok((id, revision)),
        _ => Err(invalid()),
    }
}

/// Only a mail that still waits can be stopped. One that went out, or goes out now, is said so, whatever revision the
/// call names: nothing is asked of her then.
fn waiting(row: &Value, revision: i64) -> Result<(), ApiError> {
    let gone = match row["state"].as_str() {
        Some("queued" | "scheduled") => {
            return (row["revision"] == revision).then_some(()).ok_or(CHANGED);
        }
        Some("sending") => "Diese Mail wird gerade gesendet; anhalten geht nicht mehr.",
        Some("accepted") => "Diese Mail ist schon gesendet; anhalten geht nicht mehr.",
        Some("uncertain") => "Ob diese Mail gesendet wurde, ist offen; anhalten geht nicht mehr.",
        _ => "Diese Mail ist nicht geplant; es gibt nichts anzuhalten.",
    };
    Err(ApiError(axum::http::StatusCode::CONFLICT, gone))
}

/// „Versand anhalten“, as the app's own cancel does it: the mail is a draft again, and only she releases it anew.
async fn stop(db: &Database, call: &mut ToolCall) -> Result<Value, ApiError> {
    let (id, revision) = stop_of(&call.arguments)?;
    call.workflow(db).await?;
    crate::inbox_metadata::lock(&mut call.request).await?;
    let row = crate::inbox_drafts::record(&mut call.request, id, true).await?;
    waiting(&row, revision)?;
    let mut value =
        crate::inbox_drafts::transition_in(&mut call.request, id, revision, false, true).await?;
    value["was_scheduled_at"] = row["scheduled_at"].clone();
    Ok(value)
}

/// Whether the last write on the draft was a run's: it keeps the revision it left (`details.own_revision`), and every
/// write of hers moves past it.
fn own(row: &Value) -> bool {
    row["details"]["own_revision"] == row["revision"]
}

/// Whether the draft a change names is still this run's own proposal that she has not touched: writing on it needs no
/// permission then (`acts::hold`, `own_proposal`). Its own is what the run made itself and, while she watches, what an
/// earlier turn of the same conversation made (`details.own_run`, the run that made it). Leave refusals to the
/// writer: the change can depend on a step still waiting on this card.
pub(crate) async fn untouched(
    tx: &mut RequestTransaction,
    arguments: &Value,
    operation: Uuid,
    task: Uuid,
    watched: bool,
) -> Result<bool, ApiError> {
    if !arguments["action"].is_null() {
        return Ok(false);
    }
    let Some(id) = arguments["id"].as_str().and_then(|id| id.parse().ok()) else {
        return Ok(false);
    };
    let Some(row) = crate::inbox_drafts::optional(tx, id, false).await? else {
        return Ok(false);
    };
    // A call that was made already: the tool answers with what is there.
    if !row["details"]["attachment_calls"][operation.to_string()].is_null() {
        return Ok(true);
    }
    if !own(&row) || row["state"] != "pending" || row["revision"] != arguments["revision"] {
        return Ok(false);
    }
    let made = row["details"]["own_run"]
        .as_str()
        .and_then(|id| id.parse::<Uuid>().ok());
    Ok(sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM tasks made JOIN tasks run ON run.id=$2 WHERE made.id=$1 AND (made.id=run.id OR $3 AND made.conversation_id=run.conversation_id))")
        .bind(made)
        .bind(task)
        .bind(watched)
        .fetch_one(tx.connection())
        .await?)
}

/// A draft Lumen makes carries the signature of the account that will send it, like one she starts in the app.
async fn sign(tx: &mut RequestTransaction, args: &mut Value) -> Result<(), ApiError> {
    let account: Option<Uuid> = args["account_id"].as_str().and_then(|id| id.parse().ok());
    let signature: Option<String> =
        sqlx::query_scalar("SELECT preferences->>'signature' FROM mail_accounts WHERE id=$1")
            .bind(account)
            .fetch_optional(tx.connection())
            .await?
            .flatten();
    if let (Some(signature), Some(body)) = (signature, args["body"].as_str()) {
        args["body"] = json!(crate::inbox_draft_write::signed(body, &signature));
    }
    Ok(())
}

/// The call once more after something was asked outside the database; on her permission the step stands for the run
/// (`tool::authorize`).
async fn again(
    db: &Database,
    run: Option<(Uuid, i32)>,
    operation: Uuid,
    proof: &[u8],
) -> Result<ToolCall, ApiError> {
    Ok(match run {
        Some((task, generation)) => db.tool_call(task, operation, generation, true).await?,
        None => crate::tool::authorize(db, proof).await?.0,
    })
}

/// What a draft tool answers: the draft without the forwarded original, which is the whole mail once more.
fn told(row: Value, id: Uuid, created: bool) -> Result<Value, ApiError> {
    let mut value = crate::inbox_drafts::public(row, true)?;
    if let Some(value) = value.as_object_mut() {
        value.remove("forwarded");
    }
    value["created"] = json!(created);
    value["url"] = json!(format!("/?app=inbox&area=mail&draft={id}"));
    Ok(value)
}

/// What „Weiterleiten“ gives a new draft: the call as it goes on, with what it leaves out taken from the mail, the files
/// of the original as the app takes them over, and what the composer would say about them.
async fn forwarding(
    db: &Database,
    call: ToolCall,
    operation: Uuid,
    proof: &[u8],
    mail: Uuid,
    args: &mut Value,
    sources: &mut Vec<crate::inbox_draft_files::Source>,
) -> Result<(ToolCall, Value, Vec<&'static str>), ApiError> {
    let run = call.run().filter(|_| !call.allowed());
    call.pause().await?;
    let principal = crate::mail_folders::Principal::Tool(proof);
    let tx = principal.begin(db).await?;
    let source = crate::inbox_messages::read_as(db, principal, tx, mail).await?;
    let mut call = again(db, run, operation, proof).await?;
    call.workflow(db).await?;
    // An older reference of the mail answers with the one it has now.
    let reference = crate::drive_edit::id(&source, "reference_id")?.ok_or_else(invalid)?;
    let mut original =
        crate::inbox_incoming::start(&mut call.request, &source, reference, "forward").await?;
    let own = crate::drive_edit::id(&source, "account_id")?.ok_or_else(invalid)?;
    let sender = match args["account_id"].as_str() {
        Some(id) => id.parse().map_err(|_| invalid())?,
        None => own,
    };
    args["account_id"] = json!(sender);
    // The sender address the mail's account would take is none of another account.
    if sender != own
        && let Some(original) = original.as_object_mut()
    {
        original.remove("from_address");
    }
    args["source_id"] = json!(reference);
    if args["subject"].is_null() {
        args["subject"] = original["subject"].clone();
    }
    if args["body"].is_null() {
        args["body"] = json!("");
    }
    for file in original["source_attachments"]
        .as_array()
        .into_iter()
        .flatten()
    {
        let part = file["id"].as_u64().ok_or_else(invalid)? as usize;
        let file = crate::inbox_draft_files::Source::Mail {
            message_id: reference,
            part,
        };
        if !sources.contains(&file) {
            sources.push(file);
        }
    }
    // Gmail hands out no files (the list above is empty then) and forwards its own mail with them.
    let gmail = crate::mail_google::carries(&mut call.request, own).await?;
    let mut notes = vec![];
    if gmail {
        notes.push(if sender == own {
            "Gmail leitet die ganze Originalmail mit allen Anhängen weiter und setzt den Betreff selbst."
        } else {
            "Aus einem anderen Postfach gehen die Anhänge dieser Gmail-Mail nicht mit."
        });
    }
    if original["forwarded"]["truncated"] == true && !(gmail && sender == own) {
        notes.push("Das Original wurde vom Mailanbieter nur gekürzt geliefert.");
    }
    Ok((call, original, notes))
}

/// A new draft (`lumen_inbox_draft`) or a change of one (`lumen_inbox_draft_edit`), with the files either adds.
pub(crate) async fn create(
    db: &Database,
    mut call: ToolCall,
    operation: Uuid,
    proof: &[u8],
) -> Result<Value, ApiError> {
    if call.name == EDIT {
        return crate::acts::staged(
            db,
            call,
            Some(operation),
            |db, call| {
                Box::pin(async move {
                    if !call.arguments["action"].is_null() {
                        return stop(db, call).await.map(Prepared::Saved);
                    }
                    let (edit, sources) = edit_of(call.arguments.clone())?;
                    let plan = Draft::prepare(db, call, operation, Some(edit), sources).await?;
                    if plan.needs_files {
                        return Ok(Prepared::Files(plan));
                    }
                    plan.write(db, call, None, Default::default())
                        .await
                        .map(Prepared::Saved)
                })
            },
            |call, prepared| async move {
                match prepared {
                    Prepared::Saved(value) => {
                        call.finish().await?;
                        Ok(value)
                    }
                    Prepared::Files(plan) => plan.finish(db, call, proof, None).await,
                }
            },
        )
        .await;
    }
    let mut args = call.arguments.clone();
    // The mail that is passed on; what the call leaves out comes from it.
    let forward = match args.as_object_mut().and_then(|args| args.remove("forward")) {
        None | Some(Value::Null) => None,
        Some(mail) => {
            Some((mail.as_str().and_then(|mail| mail.parse::<Uuid>().ok())).ok_or_else(invalid)?)
        }
    };
    let mut sources = files::sources(&mut args)?;
    if forward.is_none()
        && ["account_id", "recipients", "subject", "body"]
            .iter()
            .any(|key| args.get(key).is_none())
    {
        return Err(INCOMPLETE);
    }
    let id = operation;
    let (mut original, mut notes) = (Value::Null, vec![]);
    if let Some(mail) = forward {
        call.workflow(db).await?;
        // The same call again answers with the draft it made, without asking the mailbox: as it was made, or not at all.
        if let Some(row) = crate::inbox_drafts::optional(&mut call.request, id, false).await? {
            if row["state"] != "pending" || row["revision"] != 1 {
                return Err(CHANGED);
            }
            let value = told(row, id, false)?;
            call.finish().await?;
            return Ok(value);
        }
        (call, original, notes) =
            forwarding(db, call, operation, proof, mail, &mut args, &mut sources).await?;
    }
    let plan = Draft::prepare(db, &mut call, operation, None, sources).await?;
    plan.finish(db, call, proof, Some((args, original, notes)))
        .await
}

enum Prepared {
    Saved(Value),
    Files(Draft),
}
type NewDraft = (Value, Value, Vec<&'static str>);
struct Draft {
    operation: Uuid,
    id: Uuid,
    edit: Option<Edit>,
    revision: i64,
    sources: Vec<Source>,
    ids: Vec<Uuid>,
    needs_files: bool,
}
impl Draft {
    async fn prepare(
        db: &Database,
        call: &mut ToolCall,
        operation: Uuid,
        mut edit: Option<Edit>,
        sources: Vec<Source>,
    ) -> Result<Self, ApiError> {
        let id = edit.as_ref().map_or(operation, |edit| edit.id);
        // On her yes: the draft as the steps before it on the card left it, and what it did not set out to change stays as
        // it stands now.
        let revision = match &mut edit {
            Some(edit) => {
                call.workflow(db).await?;
                let (at, base) = crate::acts::chain(call, edit.id, edit.revision).await?;
                if let Some(base) = &base {
                    let english = crate::english::chosen(&mut call.request).await?;
                    // A file added or taken off is something else said, beside which the old values are only repeated.
                    if !sources.is_empty() || !edit.removed.is_empty() {
                        edit.fields.insert("attachments".into(), Value::Null);
                    }
                    crate::acts::meant(&mut edit.fields, |key, value| match key {
                        "attachments" => false,
                        "body" => crate::inbox_draft_write::unchanged(base, value, english),
                        "subject" => base["subject"] == value.as_str().unwrap_or(""),
                        _ => {
                            let was = match key {
                                "recipients" => &base[key],
                                _ => &base["details"][key],
                            };
                            let list = |v: &Value| v.as_array().cloned().unwrap_or_default();
                            list(was) == list(value)
                        }
                    });
                    edit.fields.remove("attachments");
                }
                at
            }
            None => 0,
        };
        let ids = sources
            .iter()
            .map(|s| s.attachment_id(operation))
            .collect::<Result<Vec<_>, _>>()?;
        let needs_files = if sources.is_empty() {
            false
        } else {
            call.workflow(db).await?;
            // A retry reads the saved copy even when the original has since gone away.
            let previous = crate::inbox_drafts::optional(&mut call.request, id, false).await?;
            match (&mut edit, previous) {
                (None, previous) => previous.is_none(),
                (Some(_), None) => {
                    return Err(ApiError(
                        axum::http::StatusCode::NOT_FOUND,
                        "Entwurf nicht gefunden.",
                    ));
                }
                (Some(edit), Some(row)) => {
                    let done = replay(&row, operation, &ids)?;
                    if row["state"] != "pending" || !done && row["revision"] != revision {
                        return Err(CHANGED);
                    }
                    if !done {
                        edit.keep_formatting(
                            &row,
                            crate::english::chosen(&mut call.request).await?,
                        );
                        attachments(&row["details"], Some(edit), sources.len())?;
                    }
                    !done
                }
            }
        };
        Ok(Self {
            operation,
            id,
            edit,
            revision,
            sources,
            ids,
            needs_files,
        })
    }

    async fn finish(
        self,
        db: &Database,
        mut call: ToolCall,
        proof: &[u8],
        new: Option<NewDraft>,
    ) -> Result<Value, ApiError> {
        let operation = self.operation;
        let mut mail = std::collections::HashMap::new();
        if self.needs_files {
            for source in &self.sources {
                if let Source::Mail { message_id, part } = *source {
                    let run = call.run().filter(|_| !call.allowed());
                    let copy = files::fetch_mail(db, call, proof, message_id, part).await?;
                    call = again(db, run, operation, proof).await?;
                    call.workflow(db).await?;
                    mail.insert((message_id, part), copy);
                }
            }
        }

        let value = self.write(db, &mut call, new, mail).await?;
        call.finish().await?;
        Ok(value)
    }

    async fn write(
        self,
        db: &Database,
        call: &mut ToolCall,
        new: Option<NewDraft>,
        mut mail: std::collections::HashMap<(Uuid, usize), files::Mail>,
    ) -> Result<Value, ApiError> {
        use sqlx::types::Json;
        let Self {
            operation,
            id,
            mut edit,
            revision,
            sources,
            ids,
            ..
        } = self;
        let (mut args, original, notes) = new.unwrap_or_default();
        let created = match &edit {
            Some(_) => false,
            None => {
                sign(&mut call.request, &mut args).await?;
                crate::inbox_draft_write::create_in(&mut call.request, id, args, &original)
                    .await?
                    .1
            }
        };
        let mut row = crate::inbox_drafts::active(&mut call.request, id).await?;
        let repeated = replay(&row, operation, &ids)?;
        if edit.is_some() {
            if row["state"] != "pending" || !repeated && row["revision"] != revision {
                return Err(CHANGED);
            }
        } else if !created && !repeated && !ids.is_empty() {
            return Err(CHANGED);
        }
        // Lumen's own proposal that she has not touched stays one (`untouched`); hers never becomes one.
        let (mut stamp, mut before) = (created && call.task_id().is_some(), None);
        // A change does not move the proposal: it stays with the run that made the draft.
        let mut maker = json!(call.task_id());
        if let (Some(edit), false) = (&mut edit, repeated) {
            stamp = own(&row);
            maker = row["details"]["own_run"].clone();
            before = Some(crate::inbox_draft_write::version(&row));
            edit.keep_formatting(&row, crate::english::chosen(&mut call.request).await?);
            crate::inbox_draft_write::change_in(&mut call.request, &row, &edit.fields).await?;
            row = crate::inbox_drafts::active(&mut call.request, id).await?;
        }
        if !repeated && (edit.is_some() || !sources.is_empty()) {
            let mut details = row["details"].clone();
            let mut items = attachments(&details, edit.as_ref(), sources.len())?;
            if let Some(edit) = &edit {
                // The pictures of the old text have no place in a new one: they go along as files.
                if edit.fields.contains_key("body") {
                    details["inline_images"] = json!({});
                }
                // Only mark files removed: taking the step back brings them back.
                for attachment in &edit.removed {
                    sqlx::query("UPDATE inbox_draft_attachments SET removed=true WHERE id=$1 AND draft_id=$2")
                        .bind(attachment)
                        .bind(id)
                        .execute(call.request.connection())
                        .await?;
                }
            }
            if !sources.is_empty() {
                let _slot = db.upload_slot_now()?;
                sqlx::query("SET LOCAL idle_in_transaction_session_timeout='250s'")
                    .execute(call.request.connection())
                    .await?;
                let target = call.request.app_data_target().await?;
                for (source, attachment_id) in sources.iter().zip(&ids) {
                    let fetched = match source {
                        Source::Mail { message_id, part } => mail.remove(&(*message_id, *part)),
                        _ => None,
                    };
                    let copy = source.copy(db, call, fetched).await?;
                    let (item, drive) =
                        files::publish(db, call, id, *attachment_id, &target, copy).await?;
                    items.push(item);
                    if let Some(drive) = drive {
                        details["attachment_sources"][attachment_id.to_string()] = drive;
                    }
                }
            }
            details["attachments"] = json!(items);
            details["attachment_calls"][operation.to_string()] = json!(ids);
            let changed: Json<Value> = sqlx::query_scalar("UPDATE mail_drafts SET details=$2,approved_revision=NULL,expires=now()+interval '24 hours' WHERE id=$1 RETURNING to_jsonb(mail_drafts)")
            .bind(id).bind(Json(details)).fetch_one(call.request.connection()).await?;
            row = changed.0;
        }
        if stamp && !repeated {
            let changed: Json<Value> = sqlx::query_scalar("UPDATE mail_drafts SET details=details||jsonb_build_object('own_revision',revision,'own_run',$2::jsonb) WHERE id=$1 RETURNING to_jsonb(mail_drafts)")
            .bind(id).bind(Json(maker)).fetch_one(call.request.connection()).await?;
            row = changed.0;
        }
        let mut value = told(row, id, created)?;
        if !notes.is_empty() {
            value["note"] = json!(notes.join(" "));
        }
        if let Some(before) = before {
            crate::acts::way_back(
                call.allowed(),
                &mut value,
                |draft| json!({"op":"draft_change","draft":id,"revision":draft["revision"],"before":before,"target":id,"from":revision,"to":draft["revision"]}),
            );
        }
        // A new draft of a run about a message leads back to it, like what a step made.
        if let (true, Some(task)) = (created, call.task_id()) {
            crate::chat_links::made_in_run(&mut call.request, task, "mail_draft", id).await?;
        }
        Ok(value)
    }
}

/// The attachments left after the edit, before fetching any new ones and again under the final lock.
fn attachments(details: &Value, edit: Option<&Edit>, added: usize) -> Result<Vec<Value>, ApiError> {
    let mut items = details["attachments"]
        .as_array()
        .cloned()
        .unwrap_or_default();
    if items.len() + added > crate::inbox_attachment_upload::MAX_ATTACHMENTS {
        return Err(ApiError(
            axum::http::StatusCode::UNPROCESSABLE_ENTITY,
            "Für mehr als 1000 Anhänge mehrere Nachrichten verwenden.",
        ));
    }
    let Some(edit) = edit else { return Ok(items) };
    let removed = &edit.removed;
    let shown = match details["body_html"].as_str() {
        Some(html) if !removed.is_empty() && !edit.fields.contains_key("body") => {
            crate::mail_document::document(html, false)?.images
        }
        _ => Default::default(),
    };
    for id in removed {
        let at = items
            .iter()
            .position(|item| item["id"] == json!(id))
            .ok_or(ApiError(
                axum::http::StatusCode::NOT_FOUND,
                "Anhang nicht gefunden.",
            ))?;
        if shown.contains(id) {
            return Err(ApiError(
                axum::http::StatusCode::CONFLICT,
                "Das Bild zuerst aus dem Nachrichtentext entfernen.",
            ));
        }
        items.remove(at);
    }
    Ok(items)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Proof {
    task: Uuid,
    call: Uuid,
    generation: i32,
    parent: i32,
}

async fn execute(input: &[u8]) -> Result<Value, ApiError> {
    let proof: Proof = serde_json::from_slice(input).map_err(|_| invalid())?;
    if proof.generation < 1
        || rustix::process::getppid().map(|p| p.as_raw_nonzero().get()) != Some(proof.parent)
    {
        return Err(invalid());
    }
    let db = Database::connect(
        &std::env::var("LUMEN_DATABASE_URL").map_err(|_| invalid())?,
        &std::env::var("LUMEN_ORIGIN").map_err(|_| invalid())?,
    )
    .await?;
    let call = db
        .tool_call(proof.task, proof.call, proof.generation, true)
        .await?;
    if call.name != "lumen_inbox_draft" {
        return Err(invalid());
    }
    let invocation = serde_json::to_vec(
        &json!({"task":proof.task,"call":proof.call,"generation":proof.generation}),
    )
    .map_err(|_| invalid())?;
    let result = create(&db, call, proof.call, &invocation).await?;
    db.close().await;
    Ok(result)
}
pub async fn run() -> Result<(), Box<dyn std::error::Error>> {
    rustix::process::set_parent_process_death_signal(Some(rustix::process::Signal::KILL))?;
    let mut input = vec![];
    std::io::stdin().take(8193).read_to_end(&mut input)?;
    let result = if input.len() > 8192 {
        Err(invalid())
    } else {
        let draft = crate::mail_folders::IN_TOOL_RUN.scope(30, execute(&input));
        tokio::time::timeout(std::time::Duration::from_secs(240), draft)
            .await
            .unwrap_or(Err(ApiError(
                axum::http::StatusCode::GATEWAY_TIMEOUT,
                "Die Mailvorbereitung hat zu lange gedauert.",
            )))
    };
    let value = match result {
        Ok(value) => json!({"result":value}),
        Err(error) => json!({"status":error.0.as_u16(),"detail":error.1}),
    };
    std::io::stdout().write_all(&serde_json::to_vec(&value)?)?;
    Ok(())
}
