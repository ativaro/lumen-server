//! Autosave retains the reviewed draft identity, source headers and attachment bindings.
use crate::{
    access::{Database, RequestTransaction},
    api::{ApiError, invalid},
    inbox_drafts,
};
use axum::{
    Json,
    extract::{Path, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use serde::{Deserialize, Serialize};
use serde_json::{Map, Value, json};
use sqlx::types::Json as SqlJson;
use std::collections::BTreeSet;
use uuid::Uuid;

#[derive(Default, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct RecipientText {
    #[serde(default)]
    to: String,
    #[serde(default)]
    cc: String,
    #[serde(default)]
    bcc: String,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Draft {
    id: Uuid,
    account_id: Uuid,
    from_message: Option<Uuid>,
    from_address: Option<String>,
    #[serde(default)]
    recipients: Vec<String>,
    #[serde(default)]
    cc: Vec<String>,
    #[serde(default)]
    bcc: Vec<String>,
    #[serde(default)]
    subject: String,
    #[serde(default)]
    body: String,
    body_html: Option<String>,
    recipient_text: Option<RecipientText>,
    source_id: Option<Uuid>,
    #[serde(default)]
    forward: bool,
    #[serde(default)]
    revision: i32,
}
struct Input {
    body: Draft,
    images: BTreeSet<Uuid>,
    valid: bool,
}

fn addresses(raw: &str) -> (Vec<String>, bool) {
    let raw = raw.trim_matches([' ', ',', ';', '\t', '\r', '\n']);
    if raw.is_empty() {
        return (vec![], true);
    }
    if raw.contains('\r') {
        return (vec![], false);
    }
    let header = format!("To: {}\r\n\r\n", raw.replace([';', '\n'], ","));
    let Some(parsed) = mail_parser::MessageParser::new().parse(header.as_bytes()) else {
        return (vec![], false);
    };
    let mut out = Vec::new();
    let mut valid = true;
    if let Some(list) = parsed.to() {
        for mailbox in list.mailboxes() {
            if let Some(address) = mailbox
                .address()
                .filter(|s| crate::inbox_identity::address(s).is_ok())
            {
                out.push(address.to_owned());
            } else {
                valid = false;
            }
        }
    }
    valid &= !out.is_empty();
    (out, valid)
}
impl Input {
    fn parse(value: Value, english: bool) -> Result<Self, ApiError> {
        let mut body: Draft = serde_json::from_value(value).map_err(|_| invalid())?;
        if body.revision < 0
            || body.subject.chars().count() > 200
            || body.subject.contains(['\0', '\r', '\n'])
            || body.body.chars().count() > 60000
            || body.body.contains('\0')
            || body.forward && body.source_id.is_none()
        {
            return Err(invalid());
        }
        let mut valid = true;
        if let Some(text) = &body.recipient_text {
            for raw in [&text.to, &text.cc, &text.bcc] {
                if raw.chars().count() > 25500 {
                    return Err(invalid());
                }
            }
            let (to, a) = addresses(&text.to);
            let (cc, b) = addresses(&text.cc);
            let (bcc, c) = addresses(&text.bcc);
            body.recipients = to;
            body.cc = cc;
            body.bcc = bcc;
            valid = a && b && c;
        }
        if body.recipients.len() + body.cc.len() + body.bcc.len() > 100 {
            return Err(invalid());
        }
        for address in body.recipients.iter().chain(&body.cc).chain(&body.bcc) {
            crate::inbox_identity::address(address)?;
        }
        let images = if let Some(html) = &body.body_html {
            let doc = crate::mail_document::document(html, english)?;
            body.body_html = Some(doc.html);
            body.body = doc.text;
            doc.images
        } else {
            BTreeSet::new()
        };
        Ok(Self {
            body,
            images,
            valid,
        })
    }
}
fn same(row: &Value, body: &Draft) -> bool {
    let details = &row["details"];
    row["account_id"] == body.account_id.to_string()
        && details["from_address"] == json!(body.from_address)
        && row["recipients"] == json!(body.recipients)
        && row["subject"] == body.subject
        && row["body"] == body.body
        && details.get("cc").cloned().unwrap_or_else(|| json!([])) == json!(body.cc)
        && details.get("bcc").cloned().unwrap_or_else(|| json!([])) == json!(body.bcc)
        && details["source_id"] == json!(body.source_id)
        && details["body_html"] == json!(body.body_html)
        && details["forwarded"]
            .as_object()
            .is_some_and(|v| !v.is_empty())
            == body.forward
        && details["recipient_text"] == json!(body.recipient_text)
}
/// A new text with the account's signature under it, as „Neue Nachricht“, „Antworten“ and „Weiterleiten“ put it there for
/// her. A text that has it, line for line, keeps it once; one with no room left for it stays as it is.
pub(crate) fn signed(text: &str, signature: &str) -> String {
    let lines = |text: &str| {
        let kept: Vec<&str> = (text.lines().map(str::trim))
            .filter(|line| !line.is_empty())
            .collect();
        format!("\n{}\n", kept.join("\n"))
    };
    let own = lines(signature);
    let with = format!("{}\n\n{signature}", text.trim_end());
    if own == "\n\n" || lines(text).contains(&own) || with.chars().count() > 60000 {
        return text.to_owned();
    }
    with
}
fn conflict() -> ApiError {
    ApiError(
        StatusCode::CONFLICT,
        "Entwurf inzwischen geändert oder bereits freigegeben. Bitte neu laden.",
    )
}

async fn source_headers(
    tx: &mut RequestTransaction,
    old: &Value,
    body: &Draft,
) -> Result<serde_json::Map<String, Value>, ApiError> {
    let mut out = serde_json::Map::new();
    let Some(source) = body.source_id else {
        return Ok(out);
    };
    if old["details"]["source_id"] == source.to_string() {
        for key in ["source_id", "in_reply_to", "references"] {
            if let Some(value) = old["details"].get(key) {
                out.insert(key.into(), value.clone());
            }
        }
        return Ok(out);
    }
    let row = crate::inbox_messages::stored_reference(tx, source, false).await?;
    out.insert("source_id".into(), json!(source));
    let message = row["metadata"]["message_id"].as_str().unwrap_or("");
    if crate::code_mail::valid_message_id(message) {
        let text = row["metadata"]["references"].as_str().unwrap_or("");
        let mut refs = Vec::new();
        let mut rest = text;
        while let Some(start) = rest.find('<') {
            rest = &rest[start..];
            let Some(end) = rest.find('>') else {
                break;
            };
            let value = &rest[..=end];
            if crate::code_mail::valid_message_id(value) {
                refs.push(value);
            }
            rest = &rest[end + 1..];
        }
        let first = refs.len().saturating_sub(19);
        out.insert("in_reply_to".into(), json!(message));
        out.insert(
            "references".into(),
            json!([&refs[first..], &[message]].concat().join(" ")),
        );
    }
    Ok(out)
}

pub(crate) async fn create(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    write(db, None, request).await
}
pub(crate) async fn edit(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    write(db, Some(id), request).await
}

async fn write(db: Database, id: Option<Uuid>, request: Request) -> Result<Json<Value>, ApiError> {
    let method = request.method().clone();
    let (headers, value, _) = crate::notes::input(
        &db,
        request,
        2 * 1024 * 1024,
        Some(crate::access::Scope::Area("inbox")),
        "inbox",
    )
    .await?;
    let mut tx = inbox_drafts::begin(&db, &headers, &method).await?;
    let english = crate::english::chosen(&mut tx).await?;
    tx.commit().await?;
    let input = Input::parse(value, english)?;
    if id.is_some() && input.body.from_message.is_some() {
        return Err(invalid());
    }
    if id.is_some_and(|id| id != input.body.id) {
        return Err(ApiError(
            StatusCode::BAD_REQUEST,
            "Entwurfskennung stimmt nicht überein.",
        ));
    }
    crate::telemetry::owned_request(async move {
        save(&db, &headers, &method, input, id.is_some()).await
    })
    .await
}

async fn save(
    db: &Database,
    headers: &HeaderMap,
    method: &Method,
    input: Input,
    update: bool,
) -> Result<Json<Value>, ApiError> {
    let body = input.body;
    let mut forwarded = Value::Null;
    if body.forward {
        let mut tx = inbox_drafts::begin(db, headers, method).await?;
        crate::inbox_messages::account(&mut tx, body.account_id).await?;
        if let Some(old) = inbox_drafts::optional(&mut tx, body.id, false).await?
            && old["details"]["source_id"] == json!(body.source_id)
        {
            forwarded = old["details"]["forwarded"].clone();
        }
        tx.commit().await?;
        if forwarded.is_null() {
            let Json(source) = crate::inbox_messages::read(
                State(db.clone()),
                Path(body.source_id.ok_or_else(invalid)?),
                headers.clone(),
            )
            .await?;
            forwarded = crate::mail_forward::snapshot(&source);
        }
    }
    let mut tx = inbox_drafts::begin(db, headers, method).await?;
    let origin = body.from_message;
    let id = body.id;
    let (result, _) = store(
        &mut tx,
        Input {
            body,
            images: input.images,
            valid: input.valid,
        },
        update,
        forwarded,
    )
    .await?;
    if let Some(message) = origin {
        crate::chat_links::record(&mut tx, message, "mail_draft", id).await?;
    }
    tx.commit().await?;
    Ok(Json(result))
}

async fn store(
    tx: &mut RequestTransaction,
    input: Input,
    update: bool,
    forwarded: Value,
) -> Result<(Value, bool), ApiError> {
    let body = input.body;
    crate::inbox_metadata::lock(tx).await?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("mail:{}", tx.session.id))
        .execute(tx.connection())
        .await?;
    crate::inbox_messages::account(tx, body.account_id).await?;
    let account:SqlJson<Value>=sqlx::query_scalar("SELECT jsonb_build_object('data_owner',to_jsonb(data_owner),'preferences',preferences,'address',address,'user_id',user_id,'imap_target',imap_target,'smtp_target',smtp_target,'service_id',service_id,'auth_provider',auth_provider) FROM mail_accounts WHERE id=$1").bind(body.account_id).fetch_one(tx.connection()).await?;
    if body.from_address.as_deref().is_some_and(|s| !s.is_empty()) {
        crate::inbox_bridge::sender(&account.0, body.from_address.as_deref())?;
    }
    let old = inbox_drafts::optional(tx, body.id, true).await?;
    if let Some(row) = &old {
        if !update
            || row["state"] == "pending"
                && body
                    .revision
                    .checked_add(1)
                    .is_some_and(|next| row["revision"] == next)
        {
            if !same(row, &body) {
                return Err(conflict());
            }
            let result = inbox_drafts::public(row.clone(), true)?;
            return Ok((result, false));
        }
        if row["revision"] != body.revision || row["state"] != "pending" {
            return Err(conflict());
        }
        if row["data_owner"] != account.0["data_owner"] {
            return Err(ApiError(
                StatusCode::FORBIDDEN,
                "Dieser Absender gehört nicht zu diesem Entwurf.",
            ));
        }
    } else if update {
        return Err(ApiError(StatusCode::NOT_FOUND, "Entwurf nicht gefunden."));
    }
    // Nothing new goes to a resting account; what is there already stays hers to change.
    if crate::account_sign_in::moved(&account.0)
        && old
            .as_ref()
            .is_none_or(|row| row["account_id"] != body.account_id.to_string())
    {
        return Err(crate::account_sign_in::MOVED);
    }
    let created = old.is_none();
    let empty = json!({});
    let old = old.as_ref().unwrap_or(&empty);
    let mut details = source_headers(tx, old, &body).await?;
    if let Some(address) = body.from_address.as_deref() {
        if !old["details"]["calendar"].is_null() && account.0["address"] != address {
            return Err(invalid());
        }
        details.insert("from_address".into(), json!(address));
    }
    for id in input.images {
        let id = id.to_string();
        if old["details"]["image_types"].get(&id).is_none()
            || !old["details"]["attachments"]
                .as_array()
                .is_some_and(|items| items.iter().any(|v| v["id"] == id))
        {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Bilder im Text müssen zuerst in diesen Entwurf hochgeladen werden.",
            ));
        }
    }
    for (key, default) in [
        ("attachments", json!([])),
        ("attachment_sources", json!({})),
        ("image_types", json!({})),
        ("inline_images", json!({})),
    ] {
        details.insert(
            key.into(),
            old["details"].get(key).cloned().unwrap_or(default),
        );
    }
    if let Some(ids) = old["details"].get("attachment_calls") {
        details.insert("attachment_calls".into(), ids.clone());
    }
    details.extend(serde_json::Map::from_iter([
        ("forwarded".into(), forwarded),
        ("cc".into(), json!(body.cc)),
        ("bcc".into(), json!(body.bcc)),
        ("body_html".into(), json!(body.body_html)),
        ("recipient_text".into(), json!(body.recipient_text)),
        ("recipients_valid".into(), json!(input.valid)),
        (
            "sender_name".into(),
            account.0["preferences"]
                .get("sender_name")
                .cloned()
                .unwrap_or_else(|| json!("")),
        ),
    ]));
    if let Some(calendar) = old["details"].get("calendar").filter(|v| !v.is_null()) {
        if old["account_id"] != body.account_id.to_string() {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Den Einladungsabsender im Kalender neu wählen.",
            ));
        }
        details.insert("calendar".into(), calendar.clone());
    }
    let changed: SqlJson<Value> = if update {
        sqlx::query_scalar("UPDATE mail_drafts SET account_id=$2,recipients=$3,subject=$4,body=$5,details=$6,revision=revision+1,approved_revision=NULL,detail='',expires=now()+interval '24 hours' WHERE id=$1 RETURNING to_jsonb(mail_drafts)")
            .bind(body.id).bind(body.account_id).bind(SqlJson(json!(body.recipients))).bind(body.subject).bind(body.body).bind(SqlJson(Value::Object(details))).fetch_one(tx.connection()).await?
    } else {
        let count: i64 = sqlx::query_scalar(
            "SELECT count(*) FROM mail_drafts WHERE created>now()-interval '1 day'",
        )
        .fetch_one(tx.connection())
        .await?;
        if count >= 100 {
            return Err(ApiError(
                StatusCode::TOO_MANY_REQUESTS,
                "Maximal 100 Entwürfe pro Tag.",
            ));
        }
        sqlx::query_scalar("INSERT INTO mail_drafts(id,user_id,data_owner,account_id,recipients,subject,body,details) SELECT $1,lumen_uid(),a.data_owner,a.id,$3,$4,$5,$6 FROM mail_accounts a WHERE a.id=$2 ON CONFLICT DO NOTHING RETURNING to_jsonb(mail_drafts)")
            .bind(body.id).bind(body.account_id).bind(SqlJson(json!(body.recipients))).bind(body.subject).bind(body.body).bind(SqlJson(Value::Object(details))).fetch_optional(tx.connection()).await?.ok_or_else(conflict)?
    };
    let result = inbox_drafts::public(changed.0, true)?;
    Ok((result, created))
}

/// A new draft a run, a paired program or a calendar invitation makes. `original` is the mail it forwards, as
/// „Weiterleiten“ starts it (`inbox_incoming::start`), null for none.
pub(crate) async fn create_in(
    tx: &mut RequestTransaction,
    id: Uuid,
    mut arguments: Value,
    original: &Value,
) -> Result<(Value, bool), ApiError> {
    if arguments.as_object().ok_or_else(invalid)?.keys().any(|k| {
        !matches!(
            k.as_str(),
            "account_id" | "recipients" | "subject" | "body" | "cc" | "bcc" | "source_id"
        )
    }) {
        return Err(invalid());
    }
    arguments["id"] = json!(id);
    if !original.is_null() {
        arguments["forward"] = json!(true);
        arguments["from_address"] = original["from_address"].clone();
    }
    let input = Input::parse(arguments, crate::english::chosen(tx).await?)?;
    store(tx, input, false, original["forwarded"].clone()).await
}

/// Whether a new text is the one that stands: as stored, or as a model reads it, with the targets of its links.
pub(crate) fn unchanged(row: &Value, body: &Value, english: bool) -> bool {
    let html = row["details"]["body_html"].as_str();
    let read = html.and_then(|html| crate::mail_document::linked(html, english).ok());
    let body = body.as_str().unwrap_or("").trim_end();
    [row["body"].as_str(), read.as_deref()]
        .into_iter()
        .flatten()
        .any(|stands| stands.trim_end() == body)
}

/// A change of a stored draft as a run names it (`lumen_inbox_draft_edit`): a field it does not name stays as stored,
/// null or empty takes it away. The writer of the app makes it (`store`): new recipients are read like hers, a new text
/// replaces a formatted one, and every change lifts an earlier allowance to send.
pub(crate) async fn change_in(
    tx: &mut RequestTransaction,
    row: &Value,
    fields: &Map<String, Value>,
) -> Result<(), ApiError> {
    let details = &row["details"];
    let list = |key: &str| {
        let stored = details.get(key).filter(|v| !v.is_null()).cloned();
        stored.unwrap_or_else(|| json!([]))
    };
    let mut draft = json!({
        "id": row["id"], "account_id": row["account_id"], "from_address": details["from_address"],
        "recipients": row["recipients"], "cc": list("cc"), "bcc": list("bcc"),
        "subject": row["subject"], "body": row["body"], "body_html": details["body_html"],
        "recipient_text": details["recipient_text"], "source_id": details["source_id"],
        "forward": details["forwarded"].as_object().is_some_and(|v| !v.is_empty()),
        "revision": row["revision"],
    });
    for (key, value) in fields {
        match key.as_str() {
            "recipients" | "cc" | "bcc" => {
                let addresses: Vec<&str> = (value.as_array().into_iter().flatten())
                    .filter_map(Value::as_str)
                    .collect();
                // What stands in the app's fields wins over the lists (`Input::parse`): the named one changes there.
                if draft["recipient_text"].is_object() {
                    let field = if key == "recipients" { "to" } else { key };
                    draft["recipient_text"][field] = json!(addresses.join(", "));
                }
                draft[key] = json!(addresses);
            }
            "subject" => draft["subject"] = json!(value.as_str().unwrap_or("")),
            _ => {
                draft["body"] = json!(value.as_str().unwrap_or(""));
                draft["body_html"] = Value::Null;
            }
        }
    }
    let input = Input::parse(draft, crate::english::chosen(tx).await?)?;
    store(tx, input, true, details["forwarded"].clone()).await?;
    Ok(())
}

/// A draft as it stands, kept with a held change as its way back (`acts::WAYS`, „draft_change“). The forwarded original
/// is no part of it: no change of a draft writes it.
pub(crate) fn version(row: &Value) -> Value {
    let mut details = row["details"].clone();
    if let Some(details) = details.as_object_mut() {
        details.remove("forwarded");
    }
    json!({"recipients":row["recipients"],"subject":row["subject"],"body":row["body"],"details":details})
}

/// Her „Zurücknehmen“ of a change: the draft as it was before, while nobody has written on it since. A file the change
/// took out was only marked, so it comes back; one it added goes out the same way.
pub(crate) async fn restore(
    tx: &mut RequestTransaction,
    id: Uuid,
    revision: i64,
    before: &Value,
) -> Result<(), ApiError> {
    let row = inbox_drafts::active(tx, id).await?;
    // In the bin, released for sending or sent: nothing newer was written over it, and that is what she is told.
    crate::trash_tool::state(row["state"] == "declined", true)?;
    if row["state"] != "pending" {
        return Err(crate::trash_tool::RELEASED);
    }
    if row["revision"] != revision {
        return Err(conflict());
    }
    let mut details = before["details"].clone();
    details["forwarded"] = row["details"]["forwarded"].clone();
    let files = |details: &Value| -> Vec<Uuid> {
        (details["attachments"].as_array().into_iter().flatten())
            .filter_map(|item| item["id"].as_str()?.parse().ok())
            .collect()
    };
    let was = files(&details);
    let both = [was.as_slice(), &files(&row["details"])].concat();
    sqlx::query("UPDATE inbox_draft_attachments SET removed=NOT(id=ANY($2)) WHERE draft_id=$1 AND id=ANY($3)")
        .bind(id)
        .bind(was)
        .bind(both)
        .execute(tx.connection())
        .await?;
    sqlx::query("UPDATE mail_drafts SET recipients=$2,subject=$3,body=$4,details=$5,revision=revision+1,approved_revision=NULL,detail='',expires=now()+interval '24 hours' WHERE id=$1")
        .bind(id)
        .bind(SqlJson(&before["recipients"]))
        .bind(before["subject"].as_str().ok_or_else(invalid)?)
        .bind(before["body"].as_str().ok_or_else(invalid)?)
        .bind(SqlJson(details))
        .execute(tx.connection())
        .await?;
    Ok(())
}
