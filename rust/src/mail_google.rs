//! Gmail over one of the person's MCP connections (`service_client`). It answers in the shapes `mail_transport` has for
//! IMAP, so that the app, the tools and a paired computer read both alike (`mail_folders::read_in`). The mailbox is read
//! live: of a mail only the number Lumen gave it is kept. A change is one call for one mail (`change`), sending one
//! call for one mail (`send`).
//!
//! Google's daily quota counts a search or a list ten and nearly all else one, so little is asked that nobody looks at:
//! ahead of her the app reads only the next few mails (`Read::Messages`, one call each). On its own Lumen only takes one look at the inbox now and then (`Recent`, `inbox_sync_job`);
//! rules, notices and triggers read what that look found, not Google.
use crate::{
    access::{Database, RequestTransaction, Scope},
    api::{ApiError, carried, invalid},
    mail_folders::{Principal, Read},
    mail_outbound::Attachment,
    service_client::{self, Answer, Service},
    service_questions,
};
use axum::{
    Json,
    extract::{Request, State},
    http::{Method, StatusCode},
};
use base64::{
    Engine,
    engine::general_purpose::{STANDARD, URL_SAFE_NO_PAD},
};
use futures_util::{StreamExt, TryStreamExt};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use std::{collections::HashMap, sync::atomic::Ordering};
use uuid::Uuid;

/// The tools a connection must offer to carry a mailbox.
const NEEDED: [&str; 4] = ["search_threads", "get_thread", "get_message", "list_labels"];

/// The folders every Gmail mailbox has: the label, the name shown, and the search that lists it.
const FOLDERS: [(&str, &str, &str); 6] = [
    ("INBOX", "Posteingang", "in:inbox"),
    ("STARRED", "Markiert", "is:starred"),
    ("IMPORTANT", "Wichtig", "is:important"),
    ("SENT", "Gesendet", "in:sent"),
    ("ARCHIVE", "Archiv", "in:archive"),
    ("TRASH", "Papierkorb", "in:trash"),
];
/// Google hands no spam out; the folder is there so that the app can say so.
const SPAM: &str = "SPAM";
/// Only the inbox is looked at on its own; each further folder would cost Google's quota.
pub(crate) const INBOX_ONLY: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Bei diesem Gmail-Postfach gibt es Auslöser nur für den Posteingang.",
);
/// Without the automatic look nothing arrives, so a trigger would never start.
pub(crate) const NO_LOOK: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Der automatische Abruf ist aus. Wähle in den Inbox-Einstellungen ein Abrufintervall.",
);

/// Google asks before some calls, and a run shows her no card there.
pub(crate) const ONLY_HER: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Das geht nur in der Inbox: Google fragt dabei nach.",
);
const NO_SUCH_MOVE: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Dorthin kann man in Gmail keine Mail verschieben.",
);
const ATTACHMENTS: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Anhänge dieses Gmail-Postfachs kannst du nur in Gmail öffnen.",
);
const RELOAD: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Die Liste ist nicht mehr aktuell. Bitte neu laden.",
);
const UNREADABLE: ApiError = ApiError(
    StatusCode::BAD_GATEWAY,
    "Google hat eine Antwort geliefert, die Lumen nicht versteht.",
);
const GONE: ApiError = ApiError(StatusCode::NOT_FOUND, "Originalnachricht nicht gefunden.");

/// The connection that carries this account, if one does.
pub(crate) fn connection(row: &Value) -> Option<Uuid> {
    row["service_id"].as_str().and_then(|id| id.parse().ok())
}

/// The id the app knows a label's folder by (`mail_transport::mailbox_name` reads it back).
fn folder_id(label: &str) -> String {
    if label == "INBOX" {
        label.into()
    } else {
        URL_SAFE_NO_PAD.encode(label)
    }
}

/// An error of the connection as the mailbox's. The app reads 401, 403, 404 and 409 as something about its own rights
/// or records, so none of these goes through.
pub(crate) fn trouble(error: ApiError) -> ApiError {
    if error.1 == crate::mcp_oauth_tokens::SIGN_IN || crate::mcp_oauth_tokens::refused(&error) {
        return crate::account_sign_in::ENDED;
    }
    crate::inbox_recipients::trouble(error)
}

/// What a tool answered, as data: its structured content, else the JSON in its text.
fn data(answer: Answer) -> Result<Value, ApiError> {
    answer
        .data
        .clone()
        .or_else(|| serde_json::from_str(&answer.text()).ok())
        .filter(Value::is_object)
        .ok_or(UNREADABLE)
}

async fn ask(google: &mut Service, tool: &str, arguments: Value) -> Result<Value, ApiError> {
    let answer = google
        .ask(tool, arguments)
        .await
        .map_err(|failed| trouble(failed.error))?;
    data(answer)
}

/// Whose connection reads. A client holds one call at a time: what is asked at the same time has one of its own.
struct Place<'a> {
    db: &'a Database,
    owner: Uuid,
    service: Uuid,
}
impl Place<'_> {
    async fn open(&self) -> Result<Service, ApiError> {
        service_client::reader(self.db, self.owner, self.service)
            .await
            .map_err(trouble)
    }

    /// The mails of these conversations, all of them, five conversations at a time.
    async fn whole(&self, threads: Vec<String>) -> Result<HashMap<String, Vec<Value>>, ApiError> {
        futures_util::stream::iter(threads.into_iter().map(async |id| {
            let mut google = self.open().await?;
            let arguments = json!({"threadId":id,"messageFormat":"MINIMAL"});
            let thread = ask(&mut google, "get_thread", arguments).await?;
            Ok((id, list(&thread["messages"]).to_vec()))
        }))
        .buffer_unordered(5)
        .try_collect()
        .await
    }
}

fn list(value: &Value) -> &[Value] {
    value.as_array().map_or(&[], Vec::as_slice)
}

/// Her own labels, by id and name.
async fn labels(google: &mut Service) -> Result<Vec<(String, String)>, ApiError> {
    let answer = ask(google, "list_labels", json!({})).await?;
    let mut labels = list(&answer["labels"])
        .iter()
        .filter(|label| label["labelType"] == "USER")
        .filter_map(|label| {
            Some((
                label["labelId"].as_str()?.to_owned(),
                label["name"].as_str()?.to_owned(),
            ))
        })
        .collect::<Vec<_>>();
    labels.sort_by_key(|(_, name)| name.to_lowercase());
    Ok(labels)
}

/// What the app lists to choose from, and whether some are left out.
fn folders(own: &[(String, String)]) -> (Vec<Value>, bool) {
    let system = FOLDERS
        .iter()
        // Nothing is moved into `fixed`: Gmail keeps these by itself.
        .map(|(label, name, _)| json!({"id":folder_id(label),"name":name,"system":true,"fixed":matches!(*label,"STARRED"|"IMPORTANT"|"SENT")}));
    let own_folders = own
        .iter()
        .take(200)
        .map(|(id, name)| json!({"id":folder_id(id),"name":name}));
    (system.chain(own_folders).collect(), own.len() > 200)
}

/// The search that lists a folder: Gmail finds her own labels by their name, not by their id.
fn folder_query(label: &str, own: &[(String, String)]) -> Result<String, ApiError> {
    if let Some((_, _, query)) = FOLDERS.iter().find(|(id, _, _)| *id == label) {
        return Ok((*query).into());
    }
    own.iter()
        .find(|(id, _)| id == label)
        .map(|(_, name)| format!("label:{}", quoted(name)))
        .ok_or(ApiError(
            StatusCode::UNPROCESSABLE_ENTITY,
            "Diesen Ordner gibt es bei Google nicht mehr. Bitte neu laden.",
        ))
}

fn quoted(text: &str) -> String {
    format!("\"{}\"", text.replace('"', " "))
}

fn has(message: &Value, label: &str) -> bool {
    list(&message["labelIds"]).iter().any(|id| id == label)
}

/// Whether a mail lies in this folder.
fn within(message: &Value, label: &str) -> bool {
    match label {
        "ARCHIVE" => !has(message, "INBOX") && !has(message, "TRASH"),
        _ => has(message, label),
    }
}

/// The one folder a mail is kept under, so that each has one record, whichever list showed it.
fn home(message: &Value) -> String {
    let label = ["TRASH", SPAM, "INBOX", "SENT"]
        .into_iter()
        .find(|label| has(message, label))
        .unwrap_or("ARCHIVE");
    folder_id(label)
}

fn sent(message: &Value) -> Option<jiff::Timestamp> {
    message["date"]
        .as_str()
        .and_then(|date| date.parse().ok())
        .or_else(|| {
            let millis = message["internalDate"]
                .as_str()
                .and_then(|date| date.parse().ok())
                .or_else(|| message["internalDate"].as_i64())?;
            jiff::Timestamp::from_millisecond(millis).ok()
        })
}

/// A mail as a row of the app's list. Google gives no Message-ID and no Reply-To: the row has none.
fn row(message: &Value, uid: u32) -> Value {
    let person = |address: &Value| -> String {
        let address = address.as_str().unwrap_or_default();
        list(&message["addressDisplayNames"])
            .iter()
            .find(|known| known["emailAddress"] == address)
            .and_then(|known| known["displayName"].as_str())
            .filter(|name| !name.is_empty() && !address.contains('<'))
            .map_or_else(|| address.to_owned(), |name| format!("{name} <{address}>"))
    };
    let people = |key: &str| {
        list(&message[key])
            .iter()
            .map(person)
            .collect::<Vec<_>>()
            .join(", ")
    };
    json!({
        "subject": message["subject"].as_str().unwrap_or_default(),
        "sender": person(&message["sender"]),
        "sent": sent(message).map(|date| date.to_string()).unwrap_or_default(),
        "to": people("toRecipients"),
        "cc": people("ccRecipients"),
        "uid": uid,
        "validity": VALIDITY,
        "folder": home(message),
        "unread": has(message, "UNREAD"),
        "favorite": has(message, "STARRED"),
    })
}
const VALIDITY: &str = "1";

/// One mail with its text. Attachments are named; Google's connection does not hand their content out.
fn full(message: &Value, uid: u32) -> Value {
    let mut value = row(message, uid);
    let html: String = message["htmlBody"]
        .as_str()
        .unwrap_or_default()
        .chars()
        .take(120_000)
        .collect();
    let (extracted, images) = if html.is_empty() {
        (String::new(), Vec::new())
    } else {
        crate::mail_html::extract(&html)
    };
    let text = message["plaintextBody"]
        .as_str()
        .filter(|text| !text.trim().is_empty())
        .unwrap_or(&extracted);
    let long = |name: &str| {
        message[name]
            .as_str()
            .is_some_and(|t| t.chars().count() > 120_000)
    };
    value["truncated"] = json!(long("plaintextBody") || long("htmlBody"));
    value["body"] = json!(text.chars().take(120_000).collect::<String>());
    value["body_html"] = json!(html);
    value["external_images"] = json!(images);
    if let Some(url) = message["viewUrl"]
        .as_str()
        .filter(|url| url.starts_with("https://"))
    {
        value["view_url"] = json!(url);
    }
    value["attachments"] = list(&message["attachments"])
        .iter()
        .enumerate()
        .map(|(id, file)| json!({"id":id,"name":file["filename"].as_str().filter(|n| !n.is_empty()).unwrap_or("attachment")}))
        .collect();
    value
}

/// Google's mark of the page after this answer.
fn next_page(answer: &Value) -> Option<String> {
    answer["nextPageToken"]
        .as_str()
        .filter(|token| !token.is_empty() && token.len() <= 1000)
        .map(str::to_owned)
}

/// One page of threads: the mails each contributes to the list.
struct Page {
    messages: Vec<Value>,
    next: Option<String>,
    hidden: u64,
}

fn left_out(answer: &Value) -> u64 {
    list(&answer["omittedContent"]["omittedReasonCounts"])
        .iter()
        .filter_map(|reason| {
            let count = &reason["omittedCount"];
            count.as_u64().or_else(|| count.as_str()?.parse().ok())
        })
        .sum()
}

/// The threads of one search. `pick` chooses the mails of a thread that belong in the list; with `newest` only the
/// latest of them, and a thread Google names only in part is read whole (it counts one, the search ten).
async fn page(
    place: &Place<'_>,
    google: &mut Service,
    query: &str,
    trash: bool,
    mut token: Option<String>,
    newest: bool,
    pick: impl Fn(&Value) -> bool,
) -> Result<Page, ApiError> {
    let (mut messages, mut hidden, mut whole) = (Vec::new(), 0, 0);
    // Google's pages may be empty and still have a next one.
    for _ in 0..5 {
        let mut arguments = json!({"query":query,"pageSize":50,"view":"THREAD_VIEW_MINIMAL"});
        if let Some(token) = &token {
            arguments["pageToken"] = json!(token);
        }
        if trash {
            arguments["includeTrash"] = json!(true);
        }
        let answer = ask(google, "search_threads", arguments).await?;
        hidden += left_out(&answer);
        token = next_page(&answer);
        let threads = list(&answer["threads"]);
        // at most ten long conversations of a page are read whole; a later one shows the newest of the
        // mails the search named.
        let long = threads
            .iter()
            .filter(|thread| {
                newest
                    && thread["messageCount"].as_u64()
                        > Some(list(&thread["messages"]).len() as u64)
            })
            .filter_map(|thread| thread["id"].as_str().map(str::to_owned))
            .take(10 - whole)
            .collect::<Vec<_>>();
        whole += long.len();
        let mut long = place.whole(long).await?;
        for thread in threads {
            let Some(id) = thread["id"].as_str() else {
                continue;
            };
            let mut found = long
                .remove(id)
                .unwrap_or_else(|| list(&thread["messages"]).to_vec());
            found.retain(|message| message["id"].is_string() && pick(message));
            for message in &mut found {
                message["threadId"] = json!(id);
            }
            if newest {
                messages.extend(found.into_iter().max_by_key(sent));
            } else {
                messages.extend(found);
            }
        }
        if !messages.is_empty() || token.is_none() {
            break;
        }
    }
    messages.sort_by_key(|message| std::cmp::Reverse(sent(message)));
    Ok(Page {
        messages,
        next: token,
        hidden,
    })
}

/// The numbers of these mails, new ones numbered from the oldest up.
async fn numbers(
    tx: &mut RequestTransaction,
    account: Uuid,
    messages: &[Value],
) -> Result<HashMap<String, u32>, ApiError> {
    let mut seen = std::collections::HashSet::new();
    let pairs = messages
        .iter()
        .rev()
        .filter_map(|message| Some((message["id"].as_str()?, message["threadId"].as_str()?)))
        .filter(|(id, _)| seen.insert(*id))
        .map(|(id, thread)| json!([id, thread]))
        .collect::<Vec<_>>();
    let rows: Vec<(i64, String)> = sqlx::query_as("INSERT INTO mail_gmail_messages(account_id,message,thread) SELECT $1,v->>0,v->>1 FROM jsonb_array_elements($2) WITH ORDINALITY AS t(v,n) ORDER BY n ON CONFLICT(account_id,message) DO UPDATE SET thread=excluded.thread RETURNING uid,message")
        .bind(account)
        .bind(SqlJson(json!(pairs)))
        .fetch_all(tx.connection())
        .await?;
    rows.into_iter()
        .map(|(uid, id)| Ok((id, u32::try_from(uid).map_err(|_| invalid())?)))
        .collect()
}

/// The rows of these mails. A record Lumen keeps of one follows it into the folder it lies in now.
async fn rows(
    tx: &mut RequestTransaction,
    account: Uuid,
    messages: &[Value],
    build: fn(&Value, u32) -> Value,
) -> Result<Vec<Value>, ApiError> {
    let numbers = numbers(tx, account, messages).await?;
    let rows = messages
        .iter()
        .map(|message| {
            let uid = message["id"].as_str().and_then(|id| numbers.get(id));
            Ok(build(message, *uid.ok_or(UNREADABLE)?))
        })
        .collect::<Result<Vec<_>, ApiError>>()?;
    sqlx::query("UPDATE inbox_message_states s SET folder=v->>'folder' FROM jsonb_array_elements($2) v WHERE s.account_id=$1 AND s.uid=(v->>'uid')::bigint AND s.folder<>v->>'folder'")
        .bind(account)
        .bind(SqlJson(json!(rows)))
        .execute(tx.connection())
        .await?;
    Ok(rows)
}

/// What one read asked Google for, before anything is written.
enum Got {
    Folders(Vec<(String, String)>),
    /// A folder's page or a search's: `key` is the question a next page belongs to.
    List {
        page: Page,
        key: String,
        search: bool,
        own: Option<Vec<(String, String)>>,
    },
    Message(Value),
    Messages(Vec<Value>),
    Thread {
        messages: Vec<Value>,
        hidden: u64,
    },
    /// What the look found, and whether it left pages unread.
    Recent(Vec<Value>, bool),
}

/// The reading of `mail_folders::read_in` for an account a connection carries.
pub(crate) async fn read(
    db: &Database,
    principal: Principal<'_>,
    account: Uuid,
    operation: Read,
    stored: &Value,
    owner: Uuid,
    service: Uuid,
) -> Result<(RequestTransaction, Value, Value), ApiError> {
    let got = match operation {
        Read::Attachment(_) => return Err(ATTACHMENTS),
        operation => {
            // What the database knows is read first: no transaction is open while Google answers.
            let mut tx = principal.begin(db).await?;
            let asked = Asked::of(&mut tx, account, operation).await?;
            tx.commit().await?;
            let place = Place { db, owner, service };
            asked.answer(&place, &mut place.open().await?).await?
        }
    };
    let mut tx = principal.begin(db).await?;
    let (current, _, _) = crate::mail_folders::state(&mut tx, account).await?;
    if current["config_cipher"] != stored["config_cipher"] {
        return Err(ApiError(
            StatusCode::CONFLICT,
            "Die Kontoanbindung wurde geändert. Bitte erneut laden.",
        ));
    }
    // A sign-in that ended is renewed at the connection: that it reads again says so.
    crate::account_sign_in::clear(&mut tx, crate::mail_oauth::Store::Mail, account).await?;
    let value = match got {
        Got::Folders(own) => {
            let (folders, truncated) = folders(&own);
            json!({"folders":folders,"truncated":truncated})
        }
        Got::List {
            page,
            key,
            search,
            own,
        } => {
            let rows = rows(&mut tx, account, &page.messages, row).await?;
            let mut value = json!({"messages":rows,"validity":VALIDITY,"hidden":page.hidden});
            if search {
                // The shape of the cursor of a search in IMAP, with Google's mark in place of the folder.
                value["next"] = json!(page.next.map(|token| {
                    URL_SAFE_NO_PAD.encode(
                        json!([URL_SAFE_NO_PAD.encode(token), Value::Null, Value::Null])
                            .to_string(),
                    )
                }));
            } else {
                // The app asks for what comes before the last number; Google knows only its own mark for that.
                let last = rows.last().and_then(|row| row["uid"].as_u64());
                value["before"] = Value::Null;
                if let (Some(token), Some(uid)) = (page.next, last) {
                    sqlx::query("UPDATE mail_gmail_messages SET page=page||jsonb_build_object($3::text,$4::text) WHERE account_id=$1 AND uid=$2")
                        .bind(account)
                        .bind(i64::try_from(uid).map_err(|_| invalid())?)
                        .bind(key)
                        .bind(token)
                        .execute(tx.connection())
                        .await?;
                    value["before"] = json!(uid);
                }
            }
            if let Some(own) = own {
                let (folders, truncated) = folders(&own);
                value["folders"] = json!(folders);
                value["truncated"] = json!(truncated);
            }
            value
        }
        Got::Message(message) => {
            let mut row = rows(&mut tx, account, std::slice::from_ref(&message), full).await?;
            row.pop().ok_or(UNREADABLE)?
        }
        Got::Messages(messages) => json!(rows(&mut tx, account, &messages, full).await?),
        Got::Thread { messages, hidden } => {
            let rows = rows(&mut tx, account, &messages, row).await?;
            json!({"messages":rows,"hidden":hidden})
        }
        // Not numbered here: the look numbers only what is new (`arrivals`).
        Got::Recent(messages, more) => json!({"messages":messages,"more":more}),
    };
    Ok((tx, current, value))
}

/// What a look on Lumen's own asks: the mails of the inbox of the last `days`, each one. `seen` is what the looks
/// before found, by Google's id, as `[last seen, conversation, its length]`; none on the first look.
pub struct Recent {
    pub(crate) days: i64,
    pub(crate) seen: Option<serde_json::Map<String, Value>>,
}

/// Pages of fifty conversations one look reads at most.
const PAGES: usize = 20;

/// The mails of the inbox no older than the look reaches back. Google sorts by the newest mail of a conversation, so
/// after the first look a page with nothing unknown ends it. Of a longer conversation the search names only some mails:
/// it is read whole (it counts one, the search ten) when its length is not what a look saw before.
async fn recent(google: &mut Service, look: &Recent) -> Result<(Vec<Value>, bool), ApiError> {
    // No further back than the search: an older mail of a conversation that a new one brought along is no news, and
    // no look before has noted it.
    let since = jiff::Timestamp::now().as_second() - look.days * 86_400;
    let mut found: Vec<Value> = Vec::new();
    let mut token: Option<String> = None;
    for _ in 0..PAGES {
        let mut arguments = json!({"query":format!("in:inbox newer_than:{}d", look.days),"pageSize":50,"view":"THREAD_VIEW_MINIMAL"});
        if let Some(token) = &token {
            arguments["pageToken"] = json!(token);
        }
        let answer = ask(google, "search_threads", arguments).await?;
        token = next_page(&answer);
        let threads = list(&answer["threads"]);
        let mut unknown = false;
        for thread in threads {
            let Some(id) = thread["id"].as_str() else {
                continue;
            };
            let count = thread["messageCount"].as_u64().unwrap_or(0);
            let mut mails = list(&thread["messages"]).to_vec();
            let read_before = look
                .seen
                .as_ref()
                .is_some_and(|seen| seen.values().any(|v| v[1] == id && v[2] == count));
            if count > mails.len() as u64 && !read_before {
                let whole = ask(
                    google,
                    "get_thread",
                    json!({"threadId":id,"messageFormat":"MINIMAL"}),
                )
                .await?;
                mails = list(&whole["messages"]).to_vec();
            }
            // The search found a mail alone by Google's own clock; only in a longer conversation the date tells old
            // from new.
            let alone = count.max(mails.len() as u64) <= 1;
            mails.retain(|mail| {
                mail["id"].is_string()
                    && has(mail, "INBOX")
                    && (alone || sent(mail).is_none_or(|at| at.as_second() >= since))
            });
            for mail in &mut mails {
                mail["threadId"] = json!(id);
                mail["count"] = json!(count);
                let id = mail["id"].as_str().unwrap_or_default();
                unknown |= look.seen.as_ref().is_none_or(|seen| !seen.contains_key(id));
            }
            found.extend(mails);
        }
        if token.is_none() || look.seen.is_some() && !unknown && !threads.is_empty() {
            return Ok((found, false));
        }
    }
    Ok((found, true))
}

/// When Google says a mail was sent, in seconds.
pub(crate) fn when(message: &Value) -> Option<i64> {
    sent(message).map(jiff::Timestamp::as_second)
}

/// The rows of mails a look found new, numbered now.
pub(crate) async fn arrivals(
    tx: &mut RequestTransaction,
    account: Uuid,
    messages: &[Value],
) -> Result<Vec<Value>, ApiError> {
    rows(tx, account, messages, row).await
}

/// Minutes between two looks into this mailbox: at least what she chose (`minutes`). A look costs ten of Google's
/// 5,000 a day, which all mailboxes of one OAuth client share; five minutes for each of them leave her the rest.
/// Connections without a client of their own count as one.
// only her own mailboxes are counted; another person's over the same client shows as "too much" and the
// pause of `inbox_sync_job` answers it. Cheaper looks (`list_labels` costs one) once Google is known to count there.
pub(crate) async fn every(
    tx: &mut RequestTransaction,
    service: Uuid,
    minutes: i64,
) -> Result<i64, ApiError> {
    let rows: Vec<SqlJson<Value>> = sqlx::query_scalar("SELECT to_jsonb(s)||jsonb_build_object('data_owner',lumen_data_key(s.data_owner)) FROM mail_accounts a JOIN service_access s ON s.id=a.service_id WHERE a.user_id=lumen_uid() AND NOT a.revoked")
        .fetch_all(tx.connection())
        .await?;
    let client = |row: &Value| {
        let config = crate::service_config::config(row).ok()?;
        config["oauth_data"]["client"]["client_id"]
            .as_str()
            .map(str::to_owned)
    };
    let service = json!(service);
    let mine = rows
        .iter()
        .find(|row| row.0["id"] == service)
        .and_then(|row| client(&row.0));
    let sharing = rows.iter().filter(|row| client(&row.0) == mine).count();
    Ok(minutes.max(5 * sharing.max(1) as i64))
}

/// The mails that wait for a reply in the conversation of the one that arrived. Google names no Message-ID to tell an
/// answer by and no `Auto-Submitted`, so their waiting stays.
pub(crate) async fn answered(
    tx: &mut RequestTransaction,
    account: Uuid,
    arrived: Uuid,
) -> Result<Vec<Uuid>, ApiError> {
    Ok(sqlx::query_scalar("SELECT s.id FROM inbox_message_states a JOIN mail_gmail_messages n ON n.account_id=a.account_id AND n.uid=a.uid JOIN mail_gmail_messages w ON w.account_id=n.account_id AND w.thread=n.thread AND w.uid<>n.uid JOIN inbox_message_states s ON s.account_id=w.account_id AND s.uid=w.uid WHERE a.id=$2 AND a.account_id=$1 AND s.wait_for_reply")
        .bind(account)
        .bind(arrived)
        .fetch_all(tx.connection())
        .await?)
}

/// The person signed the connection in anew: the mailbox over it is looked at again at once.
pub(crate) async fn signed_in(db: &Database, user: Uuid, service: Uuid) -> Result<(), ApiError> {
    let mut tx = db.mcp_actor(user).await?;
    let accounts: Vec<Uuid> = sqlx::query_scalar(
        "SELECT id FROM mail_accounts WHERE user_id=lumen_uid() AND service_id=$1 AND NOT revoked",
    )
    .bind(service)
    .fetch_all(tx.connection())
    .await?;
    let mut checks = Vec::new();
    for account in accounts {
        checks.push((crate::mail_oauth::Store::Mail, account));
        crate::account_sign_in::clear(&mut tx, crate::mail_oauth::Store::Mail, account).await?;
    }
    crate::account_read::start(db, tx, &checks).await
}

/// Whether a service connection carries this mailbox of hers.
pub(crate) async fn carries(tx: &mut RequestTransaction, account: Uuid) -> Result<bool, ApiError> {
    Ok(
        sqlx::query_scalar("SELECT service_id IS NOT NULL FROM mail_accounts WHERE id=$1")
            .bind(account)
            .fetch_optional(tx.connection())
            .await?
            .unwrap_or(false),
    )
}

/// Google's names of a listed mail and of its conversation.
async fn known(
    tx: &mut RequestTransaction,
    account: Uuid,
    page: &crate::mail_transport::MessagePage,
) -> Result<(String, String), ApiError> {
    if page.validity.to_string() != VALIDITY {
        return Err(RELOAD);
    }
    sqlx::query_as("SELECT message,thread FROM mail_gmail_messages WHERE account_id=$1 AND uid=$2")
        .bind(account)
        .bind(i64::from(page.uid))
        .fetch_optional(tx.connection())
        .await?
        .ok_or(GONE)
}

/// The mailbox that carries the address now, its connection, the person, the old record, and the record already there.
type Successor = (Uuid, Uuid, Uuid, SqlJson<Value>, Option<Uuid>);

/// A reference to a mail of a mailbox that is gone, or whose sign-in ended: the same mail in the Gmail mailbox
/// that carries the address now, found by its Message-ID. The old record stays as it is.
pub(crate) async fn successor(
    db: &Database,
    principal: Principal<'_>,
    mut tx: RequestTransaction,
    id: Uuid,
) -> Result<(RequestTransaction, Uuid), ApiError> {
    let found: Option<Successor> = sqlx::query_as("SELECT n.id,n.service_id,lumen_uid(),old.metadata,(SELECT s.id FROM inbox_message_states s WHERE s.account_id=n.id AND s.metadata->>'message_id'=old.metadata->>'message_id' LIMIT 1) FROM inbox_message_states old JOIN mail_accounts o ON o.id=old.account_id AND o.user_id=lumen_uid() AND o.service_id IS NULL JOIN mail_accounts n ON n.user_id=lumen_uid() AND NOT n.revoked AND n.service_id IS NOT NULL AND lower(n.address)=lower(o.address) WHERE old.id=$1 AND old.metadata->>'message_id'<>'' AND (o.revoked OR o.auth_provider='google' OR lumen_sign_in_ended(o.id,'mail')) ORDER BY n.created LIMIT 1")
        .bind(id)
        .fetch_optional(tx.connection())
        .await?;
    let Some((account, service, owner, old, known)) = found else {
        return Ok((tx, id));
    };
    if let Some(known) = known {
        return Ok((tx, known));
    }
    // What a mail header names goes into Google's search as one word, or not at all.
    let name = old["message_id"]
        .as_str()
        .unwrap_or_default()
        .trim_matches(['<', '>']);
    if name.is_empty()
        || name.len() > 500
        || name
            .chars()
            .any(|c| c.is_whitespace() || c == '"' || c.is_control())
    {
        return Ok((tx, id));
    }
    tx.commit().await?;
    let mut google = Place { db, owner, service }.open().await?;
    let found = ask(
        &mut google,
        "search_threads",
        json!({"query":format!("rfc822msgid:{name}"),"pageSize":1,"includeTrash":true,"view":"THREAD_VIEW_MINIMAL"}),
    )
    .await?;
    let mut message = None;
    if let Some(thread) = list(&found["threads"])
        .first()
        .and_then(|thread| thread["id"].as_str())
    {
        let whole = ask(
            &mut google,
            "get_thread",
            json!({"threadId":thread,"messageFormat":"MINIMAL"}),
        )
        .await?;
        // Google does not say which mail of the conversation it was: the sender and the time she saw do.
        let when = crate::inbox_messages::sent_time(&old["sent"]);
        let sender = old["sender"].as_str().unwrap_or_default().to_lowercase();
        // The closest in time: one person may have written twice within minutes.
        message = list(&whole["messages"])
            .iter()
            .filter(|message| {
                message["id"].is_string()
                    && message["sender"]
                        .as_str()
                        .is_some_and(|from| sender.contains(&from.to_lowercase()))
            })
            .filter_map(|message| {
                let off = (sent(message)?.as_nanosecond() - when).abs();
                (off < 3_600_000_000_000).then_some((off, message))
            })
            .min_by_key(|(off, _)| *off)
            .map(|(_, message)| message.clone());
        if let Some(message) = &mut message {
            message["threadId"] = json!(thread);
        }
    }
    let mut tx = principal.begin(db).await?;
    let Some(message) = message else {
        return Ok((tx, id));
    };
    crate::mail_folders::state(&mut tx, account).await?;
    let mut rows = rows(&mut tx, account, std::slice::from_ref(&message), row).await?;
    for row in &mut rows {
        row["message_id"] = old["message_id"].clone();
    }
    crate::mail_messages::remember(&mut tx, account, &mut rows).await?;
    let new = rows.first().ok_or(UNREADABLE)?;
    let new = crate::automation_policy::id(new, "reference_id")?;
    Ok((tx, new))
}

/// One mail with its text.
async fn message(google: &mut Service, id: String, thread: String) -> Result<Value, ApiError> {
    let arguments = json!({"messageId":id,"messageFormat":"FULL_CONTENT"});
    let mut message = ask(google, "get_message", arguments).await?;
    // Google's description does not promise it here.
    if message.is_object() {
        message["threadId"] = json!(thread);
    }
    Ok(message)
}

/// A read, with what the database had to say for it.
enum Asked {
    Folders,
    List {
        label: String,
        search: String,
        token: Option<String>,
        folders: bool,
    },
    Search(Box<crate::inbox_search::Search>),
    Message(String, String),
    /// Mails she may open next.
    Messages(Vec<(String, String)>),
    Thread(String),
    Recent(Recent),
}
impl Asked {
    async fn of(tx: &mut RequestTransaction, account: Uuid, read: Read) -> Result<Self, ApiError> {
        let page = match read {
            Read::Folders => return Ok(Self::Folders),
            Read::Search(search) => return Ok(Self::Search(Box::new(search))),
            Read::Message(page) => {
                let (id, thread) = known(tx, account, &page).await?;
                return Ok(Self::Message(id, thread));
            }
            Read::Messages(pages) => {
                let mut mails = Vec::with_capacity(pages.len());
                for page in &pages {
                    mails.push(known(tx, account, page).await?);
                }
                return Ok(Self::Messages(mails));
            }
            Read::Thread(page) => return Ok(Self::Thread(known(tx, account, &page).await?.1)),
            Read::Recent(look) => return Ok(Self::Recent(look)),
            Read::Headers(page) => page,
            Read::Scan(scan) => scan.page,
            Read::Attachment(_) | Read::Original(_) => return Err(invalid()),
        };
        let label = crate::mail_transport::mailbox_name(&page.folder)?;
        let token = match page.before {
            None => None,
            Some(before) => {
                let key = serde_json::to_string(&[&label, &page.search]).map_err(|_| invalid())?;
                let token: Option<String> = sqlx::query_scalar(
                    "SELECT page->>$3 FROM mail_gmail_messages WHERE account_id=$1 AND uid=$2",
                )
                .bind(account)
                .bind(i64::from(before))
                .bind(key)
                .fetch_optional(tx.connection())
                .await?
                .flatten();
                Some(token.ok_or(RELOAD)?)
            }
        };
        Ok(Self::List {
            label,
            search: page.search,
            token,
            folders: page.include_folders,
        })
    }

    async fn answer(self, place: &Place<'_>, google: &mut Service) -> Result<Got, ApiError> {
        Ok(match self {
            Self::Folders => Got::Folders(labels(google).await?),
            Self::Recent(look) => {
                let (messages, more) = recent(google, &look).await?;
                Got::Recent(messages, more)
            }
            Self::Message(id, thread) => Got::Message(message(google, id, thread).await?),
            Self::Messages(mails) => {
                google.quiet();
                let mut messages = Vec::with_capacity(mails.len());
                for (id, thread) in mails {
                    match message(google, id, thread).await {
                        Ok(message) => messages.push(message),
                        // Google's own refusal of this one mail, gone since: opening it says so.
                        Err(error) if error.0 == StatusCode::UNPROCESSABLE_ENTITY => {}
                        Err(error) => return Err(error),
                    }
                }
                Got::Messages(messages)
            }
            Self::Thread(id) => {
                let thread = ask(
                    google,
                    "get_thread",
                    json!({"threadId":id,"messageFormat":"MINIMAL"}),
                )
                .await?;
                let mut messages = list(&thread["messages"]).to_vec();
                messages.retain(|message| message["id"].is_string());
                for message in &mut messages {
                    message["threadId"] = json!(id);
                }
                Got::Thread {
                    messages,
                    hidden: left_out(&thread),
                }
            }
            Self::List {
                label,
                search,
                token,
                folders,
            } => {
                let key = serde_json::to_string(&[&label, &search]).map_err(|_| invalid())?;
                let system = label == SPAM || FOLDERS.iter().any(|(id, _, _)| *id == label);
                // One of her own labels has to be known before its mails can be asked for.
                let mut own = if system {
                    None
                } else {
                    Some(labels(google).await?)
                };
                let mails = async {
                    if label == SPAM {
                        return Ok(Page {
                            messages: Vec::new(),
                            next: None,
                            hidden: 0,
                        });
                    }
                    let mut query = folder_query(&label, own.as_deref().unwrap_or_default())?;
                    if !search.trim().is_empty() {
                        query = format!("{query} {}", search.trim());
                    }
                    page(
                        place,
                        google,
                        &query,
                        label == "TRASH",
                        token,
                        true,
                        |message| within(message, &label),
                    )
                    .await
                };
                let page = if system && folders {
                    let names = async { labels(&mut place.open().await?).await };
                    let (names, page) = tokio::try_join!(names, mails)?;
                    own = Some(names);
                    page
                } else {
                    mails.await?
                };
                Got::List {
                    page,
                    key,
                    search: false,
                    own: own.filter(|_| folders),
                }
            }
            Self::Search(search) => {
                let own = labels(google).await?;
                let label = search
                    .folder
                    .as_deref()
                    .map(crate::mail_transport::mailbox_name)
                    .transpose()?;
                let token = search
                    .resume()?
                    .map(|resume| crate::mail_transport::mailbox_name(&resume.folder))
                    .transpose()?;
                let mut words = Vec::new();
                if let Some(label) = &label {
                    words.push(folder_query(label, &own)?);
                }
                words.extend(gmail_words(&search)?);
                let unread = search.status.as_deref().filter(|status| *status != "any");
                let page = page(
                    place,
                    google,
                    &words.join(" "),
                    label.as_deref() == Some("TRASH"),
                    token,
                    false,
                    |message| {
                        label.as_deref().is_none_or(|label| within(message, label))
                            && unread
                                .is_none_or(|status| has(message, "UNREAD") == (status == "unread"))
                            && (!search.flagged || has(message, "STARRED"))
                    },
                )
                .await?;
                Got::List {
                    page,
                    key: String::new(),
                    search: true,
                    own: Some(own),
                }
            }
        })
    }
}

/// The search of the app in Gmail's words. What she types goes as it is: Gmail's own operators work.
fn gmail_words(search: &crate::inbox_search::Search) -> Result<Vec<String>, ApiError> {
    search.criteria()?;
    let mut words = Vec::new();
    if !search.query.trim().is_empty() {
        words.push(search.query.trim().to_owned());
    }
    for (name, value) in [("from", &search.sender), ("to", &search.recipient)] {
        if !value.is_empty() {
            words.push(format!("{name}:{}", quoted(value)));
        }
    }
    for (name, value) in [
        ("after", &search.after_date),
        ("before", &search.before_date),
    ] {
        if let Some(value) = value {
            words.push(format!("{name}:{}", value.replace('-', "/")));
        }
    }
    match search.status.as_deref() {
        Some("read") => words.push("is:read".into()),
        Some("unread") => words.push("is:unread".into()),
        _ => {}
    }
    if search.flagged {
        words.push("is:starred".into());
    }
    Ok(words)
}

/// The connection for the changes of one operation.
pub(crate) async fn open(db: &Database, actor: Uuid, service: Uuid) -> Result<Service, ApiError> {
    service_client::connect(db, actor, service)
        .await
        .map_err(trouble)
}

/// The calls that make one change, in order. Gmail has labels, not folders: a mail that is moved leaves the inbox
/// and the label it is moved out of (`source`), and gains the one it is moved to. `from` is where it is kept.
fn calls(
    action: &str,
    from: &str,
    to: Option<&str>,
    source: Option<&str>,
) -> Result<Vec<(&'static str, Value)>, ApiError> {
    let relabel = |add: &[&str], remove: &[&str]| {
        (
            "update_message_labels",
            json!({"addLabelIds":add,"removeLabelIds":remove}),
        )
    };
    Ok(match (action, to) {
        ("read", _) => vec![relabel(&[], &["UNREAD"])],
        ("unread", _) => vec![relabel(&["UNREAD"], &[])],
        ("star", _) => vec![relabel(&["STARRED"], &[])],
        ("unstar", _) => vec![relabel(&[], &["STARRED"])],
        ("move", Some("TRASH")) => vec![("trash_message", json!({}))],
        ("move", Some(SPAM)) => vec![("mark_message_spam", json!({}))],
        ("move", Some("SENT" | "STARRED" | "IMPORTANT")) => return Err(NO_SUCH_MOVE),
        ("move", Some(to)) => {
            let mut calls = Vec::new();
            match from {
                "TRASH" => calls.push(("untrash_message", json!({}))),
                SPAM => calls.push(("unmark_message_spam", json!({}))),
                _ => {}
            }
            let add: &[&str] = if to == "ARCHIVE" { &[] } else { &[to] };
            // Out of the trash Google puts nothing back into the inbox; all else leaves it, unless that is the way.
            let mut remove = Vec::new();
            if to != "INBOX" && from != "TRASH" {
                remove.push("INBOX");
            }
            let system =
                |label: &str| label == SPAM || FOLDERS.iter().any(|(id, _, _)| *id == label);
            if let Some(source) = source.filter(|label| !system(label) && *label != to) {
                remove.push(source);
            }
            if !add.is_empty() || !remove.is_empty() {
                calls.push(relabel(add, &remove));
            }
            calls
        }
        _ => return Err(invalid()),
    })
}

/// One change of one mail: Google takes one per call. Takes and answers what `mail_transport::change` does.
/// `change.asked` is set from the moment something may have changed at Google.
pub(crate) async fn change(
    db: &Database,
    principal: Principal<'_>,
    google: &mut Service,
    account: Uuid,
    change: crate::mail_transport::Change,
    source: Option<&str>,
) -> Result<Value, ApiError> {
    use crate::mail_transport::mailbox_name;
    let uid = *change.uids.first().ok_or_else(invalid)?;
    let from = mailbox_name(&change.folder)?;
    let to = change
        .destination
        .as_deref()
        .map(mailbox_name)
        .transpose()?;
    let source = source.map(mailbox_name).transpose()?;
    let click = matches!(principal, Principal::Inbox(_) | Principal::InboxProject(..));
    // Google asks before every mail that goes to the trash: that stays hers.
    if to.as_deref() == Some("TRASH") && !click {
        return Err(ONLY_HER);
    }
    let calls = calls(&change.action, &from, to.as_deref(), source.as_deref())?;
    let mut tx = principal.begin(db).await?;
    let id: String = sqlx::query_scalar(
        "SELECT message FROM mail_gmail_messages WHERE account_id=$1 AND uid=$2",
    )
    .bind(account)
    .bind(i64::from(uid))
    .fetch_optional(tx.connection())
    .await?
    .ok_or(GONE)?;
    tx.commit().await?;
    let mut said = None;
    for (tool, mut arguments) in calls {
        arguments["messageId"] = json!(id);
        match google.ask(tool, arguments).await {
            Ok(answer) => {
                change.asked.store(true, Ordering::SeqCst);
                // Only this tool's description says that its answer names the labels the mail has now.
                said = data(answer).ok().filter(|mail| {
                    tool == "update_message_labels" && mail.get("labelIds").is_some()
                });
            }
            Err(failed) => {
                if failed.unclear {
                    change.asked.store(true, Ordering::SeqCst);
                }
                return Err(match failed.error.0 == service_questions::ASKED.0 {
                    true if click => failed.error,
                    true => ONLY_HER,
                    false => trouble(failed.error),
                });
            }
        }
    }
    // What Google answers says where the mail lies now; a call that answers nothing of that, where it was put.
    let folder = match (said, to.as_deref()) {
        (Some(mail), _) => home(&mail),
        (None, Some(to @ ("TRASH" | SPAM | "INBOX"))) => folder_id(to),
        (None, Some(_)) => folder_id("ARCHIVE"),
        (None, None) => change.folder,
    };
    Ok(json!({"folder":folder,"validity":1,"uids":{uid.to_string():uid}}))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct New {
    id: Uuid,
    service_id: Uuid,
    title: String,
    address: String,
}

/// Adds a mailbox that one of her connections carries. Google's connection does not tell the address: she does.
pub async fn create(State(db): State<Database>, request: Request) -> Result<Json<Value>, ApiError> {
    let (headers, value, slot) =
        crate::notes::input(&db, request, 10_000, Some(Scope::Area("inbox")), "inbox").await?;
    let new: New = serde_json::from_value(value).map_err(|_| invalid())?;
    if new.title.is_empty() || new.title.chars().count() > 100 || new.title.contains('\0') {
        return Err(invalid());
    }
    crate::inbox_identity::address(&new.address)?;
    crate::telemetry::owned_request(async move {
        let _slot = slot;
        let tx = db
            .begin(&headers, &Method::POST, Scope::Area("inbox"))
            .await?;
        let actor = tx.session.id;
        tx.commit().await?;
        let failed = |error: ApiError| {
            if error.0.is_server_error() {
                error
            } else {
                ApiError(StatusCode::FAILED_DEPENDENCY, error.1)
            }
        };
        let offered = service_client::connect(&db, actor, new.service_id)
            .await
            .map_err(failed)?
            .tools()
            .await
            .map_err(failed)?;
        let missing = NEEDED
            .iter()
            .filter(|name| !offered.iter().any(|tool| tool["name"] == **name))
            .copied()
            .collect::<Vec<_>>();
        if !missing.is_empty() {
            return Err(carried(
                StatusCode::UNPROCESSABLE_ENTITY,
                &format!(
                    "Dieser Dienstzugang taugt nicht für Gmail. Es fehlt: {}.",
                    missing.join(", ")
                ),
                "Dieser Dienstzugang taugt nicht für Gmail.",
            ));
        }
        let mut tx = db
            .begin(&headers, &Method::POST, Scope::Area("inbox"))
            .await?;
        let (row, created) = insert(&mut tx, &new).await?;
        if created {
            crate::account_read::start(&db, tx, &[(crate::mail_oauth::Store::Mail, new.id)])
                .await?;
        } else {
            tx.commit().await?;
        }
        Ok(Json(crate::inbox_accounts::public(row)))
    })
    .await
}

async fn insert(tx: &mut RequestTransaction, new: &New) -> Result<(Value, bool), ApiError> {
    let actor = tx.session.id;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("mail:{actor}"))
        .execute(tx.connection())
        .await?;
    sqlx::query("SELECT lumen_lock_data_owner(ROW(lumen_uid(),NULL)::lumen_data_owner,true)")
        .execute(tx.connection())
        .await?;
    let same: Option<SqlJson<Value>> = sqlx::query_scalar(
        "SELECT to_jsonb(a) FROM mail_accounts a WHERE user_id=lumen_uid() AND NOT revoked AND (id=$1 OR service_id=$2) FOR UPDATE",
    )
    .bind(new.id)
    .bind(new.service_id)
    .fetch_optional(tx.connection())
    .await?;
    if let Some(SqlJson(old)) = same {
        // The same request again answers with what it made.
        return if old["id"] == json!(new.id)
            && old["service_id"] == json!(new.service_id)
            && old["address"] == json!(new.address)
        {
            Ok((old, false))
        } else {
            Err(ApiError(
                StatusCode::CONFLICT,
                "Dieser Dienstzugang trägt schon ein Postfach.",
            ))
        };
    }
    let count: i64 = sqlx::query_scalar(
        "SELECT count(*) FROM mail_accounts WHERE user_id=lumen_uid() AND NOT revoked",
    )
    .fetch_one(tx.connection())
    .await?;
    if count >= 10 {
        return Err(ApiError(StatusCode::CONFLICT, "Maximal zehn Mailkonten."));
    }
    let config = crate::service_config::encrypt(
        &json!({"id":new.id,"title":new.title,"address":new.address,"service_id":new.service_id,"user_id":actor,"data_owner":actor}),
    )?;
    // Her signature from the mailbox that had this address before.
    let signature: Option<String> = sqlx::query_scalar("SELECT preferences->>'signature' FROM mail_accounts WHERE user_id=lumen_uid() AND lower(address)=lower($1) AND preferences->>'signature'<>'' ORDER BY revoked,created DESC LIMIT 1")
        .bind(&new.address)
        .fetch_optional(tx.connection())
        .await?;
    // Where the app's boxes lead: Gmail's own.
    let preferences = json!({"sender_name":"","signature":signature.unwrap_or_default(),"archive_folder":folder_id("ARCHIVE"),
        "trash_folder":folder_id("TRASH"),"sent_folder":folder_id("SENT"),"drafts_folder":null,
        "spam_folder":folder_id(SPAM)});
    let SqlJson(row): SqlJson<Value> = sqlx::query_scalar("INSERT INTO mail_accounts(id,user_id,data_owner,title,address,config_cipher,service_id,preferences) VALUES($1,lumen_uid(),ROW(lumen_uid(),NULL)::lumen_data_owner,$2,$3,$4,$5,$6) RETURNING to_jsonb(mail_accounts)")
        .bind(new.id)
        .bind(&new.title)
        .bind(&new.address)
        .bind(config)
        .bind(new.service_id)
        .bind(SqlJson(preferences))
        .fetch_one(tx.connection())
        .await?;
    Ok((row, true))
}

/// Gmail takes at most this much as attachments of one mail.
const ATTACHMENT_BYTES: u64 = 25 * 1024 * 1024;

/// Why a released mail did not go out, or may have.
pub(crate) enum NotSent {
    /// Google asks her first: nothing went out.
    Asked,
    /// No way to Google for now and nothing went out: the only case for a later try.
    Unreached(&'static str),
    /// Nothing went out: her no, a question left unanswered, or something that does not let it leave.
    Unsent(&'static str),
    /// Google answered no, with its words.
    Refused(&'static str),
    /// Google may have it.
    Unclear,
}
impl From<ApiError> for NotSent {
    fn from(error: ApiError) -> Self {
        Self::Unsent(error.1)
    }
}

fn busy(status: StatusCode) -> bool {
    status.is_server_error() || status == StatusCode::TOO_MANY_REQUESTS
}

/// What a call that did not answer means for the mail.
fn not_sent(failed: service_client::Failed) -> NotSent {
    let ApiError(status, text) = failed.error;
    if failed.unclear {
        return NotSent::Unclear;
    }
    if status == service_questions::ASKED.0 {
        return NotSent::Asked;
    }
    let own = [
        service_questions::DECLINED.1,
        service_questions::EXPIRED.1,
        service_questions::UNSHOWABLE.1,
    ];
    if own.contains(&text) {
        return NotSent::Unsent(text);
    }
    if busy(status) {
        return NotSent::Unreached(text);
    }
    match trouble(ApiError(status, text)).1 {
        ended if ended == crate::account_sign_in::ENDED.1 => NotSent::Unsent(ended),
        said => NotSent::Refused(said),
    }
}

/// Google's id of the mail a draft answers or forwards, if it is one of this mailbox.
pub(crate) async fn source(
    tx: &mut RequestTransaction,
    account: Uuid,
    draft: &Value,
) -> Result<Option<String>, ApiError> {
    let Some(reference) = crate::drive_edit::id(&draft["details"], "source_id")? else {
        return Ok(None);
    };
    Ok(sqlx::query_scalar("SELECT g.message FROM inbox_message_states s JOIN mail_gmail_messages g ON g.account_id=s.account_id AND g.uid=s.uid WHERE s.id=$1 AND s.account_id=$2")
        .bind(reference)
        .bind(account)
        .fetch_optional(tx.connection())
        .await?)
}

/// The bytes of one attachment, checked against what she released.
async fn content(file: Attachment) -> Result<(Value, Vec<u8>), ApiError> {
    let size = file.row["size"].as_u64().ok_or_else(invalid)?;
    let mut object = crate::file_storage::Object::open(file.location).await?;
    let mut bytes = Vec::new();
    while object.size == size && (bytes.len() as u64) < size {
        let part = object.read(bytes.len() as u64, 57 * 1024).await?;
        if part.is_empty() {
            break;
        }
        bytes.extend(part);
    }
    let digest = Sha256::digest(&bytes)
        .iter()
        .map(|v| format!("{v:02x}"))
        .collect::<String>();
    if bytes.len() as u64 != size || file.row["sha256"] != digest {
        return Err(crate::file_storage::DAMAGED);
    }
    Ok((file.row, bytes))
}

/// The call that sends a released draft. Only from its row and files, so that every try makes the very same call
/// (`service_questions`). `source` is the mail of this mailbox it answers or forwards.
fn outgoing(
    draft: &Value,
    source: Option<String>,
    files: &[(Value, Vec<u8>)],
) -> Result<(&'static str, Value), ApiError> {
    let details = &draft["details"];
    // Forwarding its own mail, Google attaches the original with all its files; it gets only what she wrote.
    let forward = source.is_some()
        && details["forwarded"]
            .as_object()
            .is_some_and(|original| !original.is_empty());
    let (text, mut html) = if forward {
        (
            draft["body"].as_str().unwrap_or("").to_owned(),
            details["body_html"].as_str().map(str::to_owned),
        )
    } else {
        crate::mail_outbound::content(draft)
    };
    let mut attachments = Vec::new();
    for (at, (file, bytes)) in files.iter().enumerate() {
        let inline = file["inline_type"].as_str();
        if let (Some(_), Some(html)) = (inline, &mut html) {
            let id = file["id"].as_str().ok_or_else(invalid)?;
            // Google names the pictures in the text after their place among the attachments.
            *html = html.replace(&format!("cid:{id}@lumen.invalid"), &format!("cid:att{at}"));
        }
        attachments.push(json!({
            "filename": file["name"],
            "mimeType": inline.or(file["content_type"].as_str()).unwrap_or("application/octet-stream"),
            "content": STANDARD.encode(bytes),
            "inline": inline.is_some(),
        }));
    }
    let mut arguments = json!({"to": draft["recipients"]});
    for key in ["cc", "bcc"] {
        if details[key].as_array().is_some_and(|list| !list.is_empty()) {
            arguments[key] = details[key].clone();
        }
    }
    if let Some(html) = html {
        arguments["htmlBody"] = json!(html);
    }
    if !attachments.is_empty() {
        arguments["attachments"] = json!(attachments);
    }
    if forward {
        arguments["messageId"] = json!(source);
        arguments["forwardText"] = json!(text);
        return Ok(("forward", arguments));
    }
    arguments["subject"] = draft["subject"].clone();
    arguments["body"] = json!(text);
    if let Some(source) = source {
        arguments["replyToMessageId"] = json!(source);
    }
    Ok(("send_message", arguments))
}

/// Hands a released mail to Google, once. `work` names this release, so that her answer to a question of Google's finds
/// it again.
pub(crate) async fn send(
    db: &Database,
    actor: Uuid,
    service: Uuid,
    work: &str,
    draft: &Value,
    source: Option<String>,
    files: Vec<Attachment>,
) -> Result<(), NotSent> {
    let size: u64 = files.iter().filter_map(|f| f.row["size"].as_u64()).sum();
    if size > ATTACHMENT_BYTES {
        return Err(NotSent::Unsent(
            "Gmail nimmt höchstens 25 MB an Anhängen an.",
        ));
    }
    let mut google = match service_client::connect(db, actor, service).await {
        Ok(google) => google,
        Err(error) if busy(error.0) => return Err(NotSent::Unreached(error.1)),
        Err(error) => return Err(NotSent::Unsent(trouble(error).1)),
    };
    let mut read = Vec::new();
    for file in files {
        read.push(content(file).await?);
    }
    let (tool, arguments) = outgoing(draft, source, &read)?;
    google.background(work);
    google
        .ask(tool, arguments)
        .await
        .map(drop)
        .map_err(not_sent)
}

#[cfg(test)]
mod outgoing_tests {
    use super::*;

    #[test]
    fn a_picture_in_the_text_is_named_by_its_place_and_a_forward_leaves_the_original_to_google() {
        let id = Uuid::new_v4().to_string();
        let draft = json!({"recipients":["kim@example.test"],"subject":"S","body":"Hi","details":{
            "body_html": format!("<p>Hi</p><img src='cid:{id}@lumen.invalid'>"), "cc": [], "bcc": ["b@example.test"],
            "forwarded": {"sender":"anna@example.test","body":"Old"}}});
        let files = [
            (
                json!({"id":Uuid::new_v4(),"name":"a.pdf","content_type":"application/pdf"}),
                b"a".to_vec(),
            ),
            (
                json!({"id":id,"name":"p.png","inline_type":"image/png"}),
                b"p".to_vec(),
            ),
        ];
        let (tool, sent) = outgoing(&draft, None, &files)
            .map_err(|e| e.1)
            .expect("a mail");
        assert_eq!(tool, "send_message");
        assert!(
            sent["htmlBody"]
                .as_str()
                .is_some_and(|html| html.contains("cid:att1") && html.contains("Old"))
        );
        assert!(
            sent["body"]
                .as_str()
                .is_some_and(|text| text.contains("Old"))
        );
        assert!(
            sent.get("cc").is_none()
                && sent["bcc"][0] == "b@example.test"
                && sent["subject"] == "S"
        );
        assert_eq!(
            sent["attachments"][1],
            json!({"filename":"p.png","mimeType":"image/png","content":"cA==","inline":true})
        );
        let (tool, sent) = outgoing(&draft, Some("g1".into()), &files)
            .map_err(|e| e.1)
            .expect("a forward");
        assert_eq!(tool, "forward");
        assert!(
            sent["messageId"] == "g1"
                && sent["forwardText"] == "Hi"
                && sent.get("subject").is_none()
        );
        assert!(!sent["htmlBody"].as_str().unwrap_or("Old").contains("Old"));
    }
}
