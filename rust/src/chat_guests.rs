//! Guests of a group chat (migration 360): somebody without an account reads what is written from the day of the
//! invitation on, opens its files, writes text and joins a running meeting; nothing else of Lumen. A guest's requests
//! carry their link in the body, never a session, and run as the role `lumen_guest` (`access/guests.rs`). Who manages
//! the group invites, after seeing what the guest will see, and ends the access; both from the browser. Lumen invites
//! with `lumen_chat_write` and her yes (`chat_tool`, `tool_approval`); the link never goes into the model's words.

use crate::{
    access::{Database, Device, Error, RequestTransaction},
    api::{ApiError, invalid},
    chat, chat_meetings,
    file_storage::{DAMAGED, Object},
    livekit, meeting_recording, notification_delivery as delivery,
};
use axum::{
    Json,
    body::{Body, Bytes},
    extract::{Path, Request, State, rejection::JsonRejection},
    http::{HeaderMap, Method, StatusCode},
    response::Response,
};
use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD};
use percent_encoding::{NON_ALPHANUMERIC, utf8_percent_encode};
use ring::hmac;
use serde::Deserialize;
use serde_json::{Value, json};
use std::time::Duration;
use tokio::sync::{SemaphorePermit, mpsc::Sender};
use uuid::Uuid;

/// The longest guest name (the column of migration 360 holds the same).
const NAME: usize = 60;
/// Every way a link can fail answers this, so that nothing tells a wrong one from an ended one.
const LINK: ApiError = ApiError(StatusCode::NOT_FOUND, "Dieser Link gilt nicht mehr.");
const ENDED: ApiError = ApiError(StatusCode::NOT_FOUND, "Dieser Zugang ist beendet.");
const NO_FILE: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Diese Datei ist nicht mehr verfügbar.",
);
const FLOOD: ApiError = ApiError(
    StatusCode::TOO_MANY_REQUESTS,
    "Zu viele Nachrichten auf einmal. Bitte warte eine Minute.",
);
const TAKEN: ApiError = ApiError(
    StatusCode::CONFLICT,
    "So heißt schon jemand in diesem Chat.",
);
const STALE: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Seit der Vorschau hat ein neuer Tag begonnen. Sieh noch einmal nach, was der Gast sieht.",
);
const BUSY_FILES: ApiError = ApiError(
    StatusCode::TOO_MANY_REQUESTS,
    "Gerade werden schon mehrere Dateien geladen. Bitte versuche es gleich noch einmal.",
);
// four guest downloads at once for the whole server, so that nobody without an account ties up its
// database connections; a count per guest once more than a few guests load at the same time.
static DOWNLOADS: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(4);
// A download of which nothing is taken for this long ends and gives its slot back.
const STALL: Duration = Duration::from_secs(60);
// eight requests of guests at once for the whole server, so that nobody without an account takes all of the
// database's connections from the members; a count per guest once many guests write at the same time.
static GUESTS: tokio::sync::Semaphore = tokio::sync::Semaphore::const_new(8);
const BUSY: ApiError = ApiError(
    StatusCode::TOO_MANY_REQUESTS,
    "Gerade fragen zu viele Gäste zugleich. Bitte versuche es gleich noch einmal.",
);
const NO_MEETING: ApiError = ApiError(StatusCode::NOT_FOUND, "Gerade läuft keine Besprechung.");

/// The key of the links: its own use of the server's secret, so that no other proof of this server opens a chat.
fn mac() -> Result<hmac::Key, ApiError> {
    let secret = std::env::var("LUMEN_SECRET_KEY").map_err(|_| DAMAGED)?;
    if secret.len() < 32 {
        return Err(DAMAGED);
    }
    Ok(hmac::Key::new(hmac::HMAC_SHA256, secret.as_bytes()))
}

// The line breaks keep this apart from every other text signed with the secret.
fn signed(guest: Uuid, number: i32) -> String {
    format!("lumen-chat-guest\n{guest}\n{number}")
}

/// The part after `/gast#`: the guest, the number of the link and a proof nobody can make without the secret.
fn key(mac: &hmac::Key, guest: Uuid, number: i32) -> String {
    let tag = hmac::sign(mac, signed(guest, number).as_bytes());
    format!(
        "{}.{number}.{}",
        guest.simple(),
        URL_SAFE_NO_PAD.encode(tag)
    )
}

/// The guest and link number a key proves; nothing is asked of the database for one that proves nothing.
fn proven(mac: &hmac::Key, key: &str) -> Option<(Uuid, i32)> {
    let mut parts = key.split('.');
    let guest: Uuid = parts.next()?.parse().ok()?;
    let number: i32 = parts.next()?.parse().ok()?;
    let tag = URL_SAFE_NO_PAD.decode(parts.next()?).ok()?;
    hmac::verify(mac, signed(guest, number).as_bytes(), &tag).ok()?;
    parts.next().is_none().then_some((guest, number))
}

fn claimed(key: &str) -> Result<(Uuid, i32), ApiError> {
    proven(&mac()?, key).ok_or(LINK)
}

/// Held while a request without an account uses the database.
pub(crate) fn slot() -> Result<SemaphorePermit<'static>, ApiError> {
    GUESTS.try_acquire().map_err(|_| BUSY)
}

/// The same for one that waits its turn: the guests of a meeting all come in when it begins, and each press on "join",
/// each question at the door and each message is a short one. A page that only reads again asks again by itself.
pub(crate) async fn turn() -> Result<SemaphorePermit<'static>, ApiError> {
    tokio::time::timeout(Duration::from_secs(10), GUESTS.acquire())
        .await
        .ok()
        .and_then(Result::ok)
        .ok_or(BUSY)
}

/// One part to the one who downloads. `false`: they are gone, or took nothing `within` that time.
async fn handed<T>(send: &Sender<T>, part: T, within: Duration) -> bool {
    matches!(
        tokio::time::timeout(within, send.send(part)).await,
        Ok(Ok(()))
    )
}

// The guest routes: no session, no cookie. The link in the body is all the right there is, so they ask for no
// particular origin and work under whatever public name the page was opened.

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Asking {
    key: String,
}

/// Whether somebody records the meeting a view names: beside `meeting`, said before a microphone opens. The preview
/// and the members' look at the view say the same.
fn taped(view: &Value) -> Value {
    let meeting: Option<Uuid> = view["meeting"].as_str().and_then(|id| id.parse().ok());
    json!(meeting.is_some_and(|id| meeting_recording::taping().contains(&id)))
}

/// Everything a guest sees. `meeting` only says whether one can be joined.
pub(crate) async fn look(
    State(db): State<Database>,
    body: Result<Json<Asking>, JsonRejection>,
) -> Result<Json<Value>, ApiError> {
    let Json(body) = body.map_err(|_| invalid())?;
    let (guest, number) = claimed(&body.key)?;
    let _slot = slot()?;
    let mut view = db.guest_view(guest, number).await?.ok_or(LINK)?;
    view["recording"] = taped(&view);
    view["meeting"] = json!(view["meeting"].is_string() && livekit::load().is_some());
    Ok(Json(view))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Writing {
    key: String,
    text: String,
    /// The page's key for one message: sending it again stores nothing twice.
    id: Uuid,
}

/// A guest writes text, and nothing but text. It starts no run; the members get their Mitteilung.
pub(crate) async fn write(
    State(db): State<Database>,
    body: Result<Json<Writing>, JsonRejection>,
) -> Result<Json<Value>, ApiError> {
    let Json(body) = body.map_err(|_| invalid())?;
    let (guest, number) = claimed(&body.key)?;
    let text = chat::written(&body.text)?;
    let _slot = turn().await?;
    let stored = db
        .guest_send(guest, number, &text, body.id)
        .await
        .map_err(
            |error| match error.as_database_error().and_then(|e| e.code()) {
                Some(code) if code == "LG429" => FLOOD,
                _ => error.into(),
            },
        )?
        .ok_or(LINK)?;
    // Stored; a Mitteilung that cannot be made takes nothing back.
    if let Some(new) = stored.get("new")
        && chat::told(&db, &stored["chat"], new).await.is_err()
    {
        eprintln!("lumen-backend warning: a guest's message got no notification");
    }
    Ok(Json(json!({})))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Fetching {
    key: String,
    message: Uuid,
}

/// The file of one message the guest sees, always as a download that no browser runs. The right is asked again before
/// every part, so ending the access also ends a download.
pub(crate) async fn file(
    State(db): State<Database>,
    body: Result<Json<Fetching>, JsonRejection>,
) -> Result<Response, ApiError> {
    let Json(body) = body.map_err(|_| invalid())?;
    let (guest, number) = claimed(&body.key)?;
    // For what is looked up before the download; the download itself has its own slots.
    let _slot = slot()?;
    let Some((name, size, location)) = db.guest_file(guest, number, body.message).await? else {
        // A link that is no good answers as everywhere else.
        db.guest_view(guest, number).await?.ok_or(LINK)?;
        return Err(NO_FILE);
    };
    let size = u64::try_from(size).map_err(|_| DAMAGED)?;
    let slot = DOWNLOADS.try_acquire().map_err(|_| BUSY_FILES)?;
    let mut source = Object::open(location).await?;
    let (send, receive) = tokio::sync::mpsc::channel::<Result<Bytes, std::io::Error>>(1);
    tokio::spawn(async move {
        let _slot = slot;
        let mut position = 0;
        while position < size {
            let part = source.read(position, (size - position).min(128 * 1024) as usize);
            let still = db.guest_file(guest, number, body.message);
            let part = match tokio::join!(part, still) {
                (Ok(data), Ok(Some(_))) if !data.is_empty() => data,
                _ => {
                    let ended = Err(std::io::Error::other("Dateiübertragung beendet."));
                    handed(&send, ended, STALL).await;
                    return;
                }
            };
            position += part.len() as u64;
            if !handed(&send, Ok(Bytes::from(part)), STALL).await {
                return;
            }
        }
    });
    Response::builder()
        .header("content-type", "application/octet-stream")
        .header("content-security-policy", "default-src 'none'; sandbox")
        .header(
            "content-disposition",
            format!(
                "attachment; filename*=UTF-8''{}",
                utf8_percent_encode(&name, NON_ALPHANUMERIC)
            ),
        )
        .header("content-length", size)
        .header("cache-control", "no-store")
        .body(Body::from_stream(
            tokio_stream::wrappers::ReceiverStream::new(receive),
        ))
        .map_err(|_| DAMAGED)
}

/// The way into the running meeting of the chat, under one fixed identity that says they are a guest. A guest starts
/// none.
pub(crate) async fn meet(
    State(db): State<Database>,
    headers: HeaderMap,
    body: Result<Json<Asking>, JsonRejection>,
) -> Result<Json<Value>, ApiError> {
    let Json(body) = body.map_err(|_| invalid())?;
    let (guest, number) = claimed(&body.key)?;
    let _slot = turn().await?;
    let view = db.guest_view(guest, number).await?.ok_or(LINK)?;
    let live = livekit::load()
        .ok_or(NO_MEETING)?
        .for_request(&db, &headers)
        .await?;
    let meeting: Uuid = view["meeting"]
        .as_str()
        .and_then(|id| id.parse().ok())
        .ok_or(NO_MEETING)?;
    // The room marks a `guest:` identity as Gast beside the name.
    let name = view["you"].as_str().unwrap_or_default();
    Ok(Json(chat_meetings::entry(
        &live,
        meeting,
        &format!("guest:{guest}"),
        name,
        view["script"] == true,
    )))
}

// What members do. Inviting and ending: from the browser, like the meetings.

async fn begin(
    db: &Database,
    headers: &HeaderMap,
    method: Method,
) -> Result<RequestTransaction, ApiError> {
    let tx = chat::begin(db, headers, method).await?;
    if tx.session.device != Device::Browser {
        return Err(Error::Scope.into());
    }
    Ok(tx)
}

/// A guest name: one line, 1 to 60 characters.
fn named(value: &str) -> Result<String, ApiError> {
    let plain = value.replace(char::is_control, " ");
    let name = plain.split_whitespace().collect::<Vec<_>>().join(" ");
    if name.is_empty() || name.chars().count() > NAME {
        return Err(invalid());
    }
    Ok(name)
}

/// The last number before today began where the one inviting lives, never before what they read themselves; with the
/// date of today there.
async fn boundary(tx: &mut RequestTransaction, chat: Uuid) -> Result<(i64, String), ApiError> {
    let zone = delivery::settings(tx).await?.zone().to_owned();
    Ok(sqlx::query_as("SELECT greatest(lumen_chat_since($1),coalesce((SELECT max(seq) FROM chat_messages WHERE chat_id=$1 AND created<date_trunc('day',now() AT TIME ZONE $2) AT TIME ZONE $2),0)),to_char(now() AT TIME ZONE $2,'DD.MM.YYYY')")
        .bind(chat)
        .bind(zone)
        .fetch_one(tx.connection())
        .await?)
}

async fn entered(
    tx: &mut RequestTransaction,
    chat: Uuid,
    name: &str,
    since: i64,
) -> Result<Uuid, ApiError> {
    let guest = Uuid::new_v4();
    sqlx::query(
        "INSERT INTO chat_guests(id,chat_id,invited_by,name,since) VALUES($1,$2,lumen_uid(),$3,$4)",
    )
    .bind(guest)
    .bind(chat)
    .bind(name)
    .bind(since)
    .execute(tx.connection())
    .await
    .map_err(
        |error| match error.as_database_error().and_then(|e| e.code()) {
            Some(code) if code == "LG409" => TAKEN,
            _ => error.into(),
        },
    )?;
    Ok(guest)
}

/// What a guest of this name would see if invited now: the guest is entered, their own function is asked, and both
/// are taken back. The caller manages the group (`chat::managed`).
pub(crate) async fn preview(
    tx: &mut RequestTransaction,
    chat: Uuid,
    name: &str,
) -> Result<Value, ApiError> {
    let name = named(name)?;
    let (since, today) = boundary(tx, chat).await?;
    sqlx::query("SAVEPOINT guest_preview")
        .execute(tx.connection())
        .await?;
    let seen = match entered(tx, chat, &name, since).await {
        Ok(guest) => tx.as_guest(guest, 1).await.map_err(ApiError::from),
        Err(error) => Err(error),
    };
    // Also after a refusal: a tool call writes its receipt in this transaction.
    sqlx::query("ROLLBACK TO SAVEPOINT guest_preview")
        .execute(tx.connection())
        .await?;
    let mut view = seen?.ok_or(DAMAGED)?;
    view["recording"] = taped(&view);
    view["meeting"] = json!(view["meeting"].is_string());
    Ok(json!({"name": name, "since": since, "today": today, "view": view}))
}

/// Invites with the yes to a preview: `since` is the one of that preview, and a new day asks again. The chat is told.
pub(crate) async fn add(
    tx: &mut RequestTransaction,
    chat: Uuid,
    name: &str,
    since: i64,
) -> Result<Uuid, ApiError> {
    let name = named(name)?;
    // Nobody is let in whose link could not be made.
    mac()?;
    chat::managed(tx, chat).await?;
    if boundary(tx, chat).await?.0 != since {
        return Err(STALE);
    }
    let guest = entered(tx, chat, &name, since).await?;
    chat::note(tx, chat, "guest", None, &name).await?;
    tx.chat_announce(chat, None).await?;
    Ok(guest)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Previewing {
    name: String,
}

pub(crate) async fn look_ahead(
    State(db): State<Database>,
    Path(chat): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, _slot) = chat::input::<Previewing>(&db, request).await?;
    let mut tx = begin(&db, &headers, Method::POST).await?;
    chat::managed(&mut tx, chat).await?;
    let seen = preview(&mut tx, chat, &body.name).await?;
    // Nothing of a preview is kept.
    drop(tx);
    Ok(Json(seen))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Inviting {
    name: String,
    since: i64,
}

pub(crate) async fn invite(
    State(db): State<Database>,
    Path(chat): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, _slot) = chat::input::<Inviting>(&db, request).await?;
    let mut tx = begin(&db, &headers, Method::POST).await?;
    let guest = add(&mut tx, chat, &body.name, body.since).await?;
    let mut invitation = json!({"id": guest, "key": key(&mac()?, guest, 1)});
    links(&db, &mut tx, std::slice::from_mut(&mut invitation)).await?;
    tx.commit().await?;
    Ok(Json(invitation))
}

/// Address every guest link in a response alike, and only where a key is already visible.
pub(crate) async fn links(
    db: &Database,
    tx: &mut RequestTransaction,
    items: &mut [Value],
) -> Result<(), ApiError> {
    if items.iter().any(|item| item["key"].is_string()) {
        let main = Database::main_on(tx.connection(), db.origin()).await?;
        for item in items.iter_mut().filter(|item| item["key"].is_string()) {
            item["main_address"] = json!(main);
        }
    }
    Ok(())
}

/// The guests of a chat the caller is in; the link only for who invited, in the browser.
pub(crate) async fn listed(
    tx: &mut RequestTransaction,
    chat: Uuid,
) -> Result<Vec<Value>, ApiError> {
    let rows: Vec<(Uuid, String, i32, bool)> = sqlx::query_as("SELECT id,name,link,invited_by=lumen_uid() FROM chat_guests WHERE chat_id=$1 AND revoked IS NULL AND coalesce(seen,created)>clock_timestamp()-interval '30 days' ORDER BY created,id")
        .bind(chat)
        .fetch_all(tx.connection())
        .await?;
    let browser = tx.session.device == Device::Browser;
    rows.into_iter()
        .map(|(id, name, number, own)| {
            let mut guest = json!({"id": id, "name": name});
            if own
                && browser
                && let Ok(mac) = mac()
            {
                guest["key"] = json!(key(&mac, id, number));
            }
            Ok(guest)
        })
        .collect()
}

/// „So sieht Frau Keller es“: any member of the chat, what the guest gets, as far back as the member reads themselves.
pub(crate) async fn view(
    State(db): State<Database>,
    Path((chat, guest)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = chat::begin(&db, &headers, Method::GET).await?;
    chat::room(&mut tx, chat).await?;
    // Row security answers only guests of the caller's chats.
    let number: i32 = sqlx::query_scalar("SELECT link FROM chat_guests WHERE id=$1 AND chat_id=$2")
        .bind(guest)
        .bind(chat)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(ENDED)?;
    let mut seen = tx.as_guest(guest, number).await?.ok_or(ENDED)?;
    tx.commit().await?;
    seen["recording"] = taped(&seen);
    seen["meeting"] = json!(seen["meeting"].is_string());
    Ok(Json(seen))
}

/// Ends a guest's access: at once for every request of theirs, and out of the running meeting.
pub(crate) async fn end(
    State(db): State<Database>,
    Path((chat, guest)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = begin(&db, &headers, Method::POST).await?;
    chat::managed(&mut tx, chat).await?;
    let name: Option<String> = sqlx::query_scalar("UPDATE chat_guests SET revoked=clock_timestamp() WHERE id=$1 AND chat_id=$2 AND revoked IS NULL RETURNING name")
        .bind(guest)
        .bind(chat)
        .fetch_optional(tx.connection())
        .await?;
    if let Some(name) = name {
        chat::note(&mut tx, chat, "guest_left", None, &name).await?;
        tx.chat_announce(chat, None).await?;
    }
    tx.commit().await?;
    chat_meetings::left(&db, chat, None).await;
    Ok(Json(json!({"id": chat})))
}

// Lumen where a guest reads along.

/// The names of the guests who are in this chat now.
pub(crate) async fn reading_along(
    tx: &mut RequestTransaction,
    chat: Uuid,
) -> Result<Vec<String>, ApiError> {
    Ok(listed(tx, chat)
        .await?
        .iter()
        .filter_map(|guest| guest["name"].as_str().map(str::to_owned))
        .collect())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_link_proves_one_guest_and_one_number() {
        let mac = hmac::Key::new(hmac::HMAC_SHA256, &[7; 32]);
        let [one, two] = [1, 2].map(Uuid::from_u128);
        let good = key(&mac, one, 1);
        assert_eq!(proven(&mac, &good), Some((one, 1)));
        let tag = good.rsplit_once('.').unwrap().1;
        for no in [
            String::new(),
            "a.1.b".into(),
            format!("{}.1.{tag}", two.simple()),
            format!("{}.2.{tag}", one.simple()),
            format!("{good}.x"),
            good[..good.len() - 1].into(),
            // The link of a meeting has two parts.
            format!("{}.{tag}", one.simple()),
        ] {
            assert_eq!(proven(&mac, &no), None, "{no}");
        }
        let other = hmac::Key::new(hmac::HMAC_SHA256, &[8; 32]);
        assert_eq!(proven(&other, &good), None);
    }

    #[tokio::test]
    async fn a_download_nobody_takes_is_given_up() {
        let (send, mut receive) = tokio::sync::mpsc::channel(1);
        let soon = Duration::from_millis(20);
        assert!(handed(&send, 1, soon).await);
        assert!(!handed(&send, 2, soon).await, "full, and nobody takes it");
        assert_eq!(receive.recv().await, Some(1));
        assert!(handed(&send, 3, soon).await);
        drop(receive);
        assert!(!handed(&send, 4, soon).await, "gone");
    }
}
