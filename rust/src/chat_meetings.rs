//! Lumen Chat & Meet, the meeting half: a meeting belongs to a chat, begins at once or at a set time, and everyone
//! in the chat may join. Whoever invited, or manages the group, ends it, renews the guest link, mutes and removes
//! (row security, migration 293). A guest has no account: the link opens this one meeting and nothing else of Lumen.
//! Sound, picture and screen go through LiveKit (`livekit.rs`); where it is not set up there are no meetings.
//! No run, no model, no tool.

use crate::{
    access::{Database, RequestTransaction, meetings::Invitation},
    api::{ApiError, invalid},
    chat,
    infrastructure_shares::act_as,
    livekit::{self, LiveKit, Missed},
    notification_delivery::{self as delivery, Notice},
};
use axum::{
    Json,
    body::Bytes,
    extract::{Path, Request, State, rejection::JsonRejection},
    http::{HeaderMap, Method, StatusCode},
};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use uuid::Uuid;

/// A meeting `m` that has not ended. One that nobody ended falls away a day after it began or was set for.
// LiveKit's report ends an empty spontaneous one at once; the day covers set ones and a lost report.
pub(crate) const OPEN: &str =
    "m.ended IS NULL AND coalesce(m.starts,m.created)>clock_timestamp()-interval '1 day'";
/// Whether the caller invited to `m` or manages the group `c` it belongs to.
const HOST: &str = "(m.created_by=lumen_uid() OR (c.kind='group' AND lumen_chat_admin(m.chat_id)))";
/// The longest title (the column of migration 293 holds the same) and guest name.
const TITLE: usize = 120;
const NAME: usize = 60;

const OFF: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Besprechungen sind auf diesem Server nicht eingerichtet.",
);
const GONE: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Diese Besprechung gibt es nicht oder sie ist beendet.",
);
const NO_CHAT: ApiError = ApiError(StatusCode::NOT_FOUND, "Diesen Chat gibt es nicht.");
const HOSTS: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Das kann nur, wer eingeladen hat oder die Gruppe verwaltet.",
);
const PAST: ApiError = ApiError(
    StatusCode::BAD_REQUEST,
    "Der Zeitpunkt liegt in der Vergangenheit.",
);
const LINK: ApiError = ApiError(StatusCode::NOT_FOUND, "Dieser Link gilt nicht mehr.");
const NOT_IN: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Diese Person ist nicht in der Besprechung.",
);
const SILENT: ApiError = ApiError(
    StatusCode::BAD_GATEWAY,
    "Der Besprechungsdienst antwortet nicht.",
);

impl From<Missed> for ApiError {
    fn from(missed: Missed) -> Self {
        match missed {
            Missed::NotThere => NOT_IN,
            Missed::Unreachable => SILENT,
        }
    }
}

/// One line without control characters, at most `most` characters.
fn line(value: &str, most: usize) -> Result<String, ApiError> {
    let plain = value.replace(char::is_control, " ");
    let text = plain.split_whitespace().collect::<Vec<_>>().join(" ");
    if text.chars().count() > most {
        return Err(invalid());
    }
    Ok(text)
}

/// An open meeting as the caller is in it: its chat, whether they host it and the number of its guest link.
async fn seen(tx: &mut RequestTransaction, meeting: Uuid) -> Result<(Uuid, bool, i32), ApiError> {
    sqlx::query_as(sqlx::AssertSqlSafe(format!("SELECT m.chat_id,{HOST},m.link FROM chat_meetings m JOIN chats c ON c.id=m.chat_id WHERE m.id=$1 AND {OPEN}")))
        .bind(meeting)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(GONE)
}

/// The same for a request that only a host may make: the chat of the meeting.
async fn hosted(
    db: &Database,
    headers: &HeaderMap,
    meeting: Uuid,
) -> Result<(RequestTransaction, Uuid), ApiError> {
    let mut tx = chat::begin(db, headers, Method::POST).await?;
    let (chat, host, _) = seen(&mut tx, meeting).await?;
    if !host {
        return Err(HOSTS);
    }
    Ok((tx, chat))
}

/// The meetings of the caller's chats that are on or set. `on` is false where meetings are not set up, and then
/// there is nothing to show.
pub(crate) async fn list(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = chat::begin(&db, &headers, Method::GET).await?;
    let Some(live) = livekit::load() else {
        tx.commit().await?;
        return Ok(Json(json!({"on": false, "meetings": []})));
    };
    let rows: Vec<(Uuid, i32, SqlJson<Value>)> = sqlx::query_as(sqlx::AssertSqlSafe(format!("SELECT m.id,m.link,jsonb_build_object('id',m.id,'chat',m.chat_id,'title',m.title,'starts',m.starts,'created',m.created,'by',m.created_by,'host',{HOST}) FROM chat_meetings m JOIN chats c ON c.id=m.chat_id WHERE {OPEN} ORDER BY coalesce(m.starts,m.created),m.id")))
        .fetch_all(tx.connection())
        .await?;
    tx.commit().await?;
    let meetings: Vec<Value> = rows
        .into_iter()
        .map(|(id, link, row)| {
            let mut meeting = row.0;
            meeting["key"] = json!(live.guest_key(id, link));
            meeting
        })
        .collect();
    Ok(Json(json!({"on": true, "meetings": meetings})))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Opening {
    #[serde(default)]
    title: String,
    /// RFC 3339; without it the meeting begins now.
    starts: Option<String>,
}

/// Starts a meeting in a chat, or sets one for a time. Starting while one that began at once is still on answers
/// that one: a chat has one at a time.
pub(crate) async fn start(
    State(db): State<Database>,
    Path(chat): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, _slot) = chat::input::<Opening>(&db, request).await?;
    let title = line(&body.title, TITLE)?;
    let starts = body
        .starts
        .map(|value| value.parse::<jiff::Timestamp>().map_err(|_| invalid()))
        .transpose()?;
    if starts.is_some_and(|time| time <= jiff::Timestamp::now()) {
        return Err(PAST);
    }
    let mut tx = chat::begin(&db, &headers, Method::POST).await?;
    livekit::load().ok_or(OFF)?;
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended('lumen-meeting:'||$1,0))")
        .bind(chat.to_string())
        .execute(tx.connection())
        .await?;
    // Row security answers only a chat the caller is in.
    let (group, name): (bool, String) =
        sqlx::query_as("SELECT kind='group',name FROM chats WHERE id=$1")
            .bind(chat)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(NO_CHAT)?;
    if starts.is_none() {
        let running: Option<Uuid> = sqlx::query_scalar(sqlx::AssertSqlSafe(format!(
            "SELECT m.id FROM chat_meetings m WHERE m.chat_id=$1 AND m.starts IS NULL AND {OPEN} LIMIT 1"
        )))
        .bind(chat)
        .fetch_optional(tx.connection())
        .await?;
        if let Some(id) = running {
            tx.commit().await?;
            return Ok(Json(json!({"id": id})));
        }
    }
    let id = Uuid::new_v4();
    sqlx::query("INSERT INTO chat_meetings(id,chat_id,created_by,title,starts) VALUES($1,$2,lumen_uid(),$3,$4::text::timestamptz)")
        .bind(id)
        .bind(chat)
        .bind(&title)
        .bind(starts.map(|time| time.to_string()))
        .execute(tx.connection())
        .await?;
    invite(
        &mut tx,
        chat,
        id,
        group.then_some(name.as_str()),
        starts.is_some(),
    )
    .await?;
    tx.chat_announce(chat, None).await?;
    tx.commit().await?;
    Ok(Json(json!({"id": id})))
}

/// A Mitteilung to everyone else who has not muted the chat; it is settled when they join or the meeting ends.
async fn invite(
    tx: &mut RequestTransaction,
    chat: Uuid,
    meeting: Uuid,
    group: Option<&str>,
    set: bool,
) -> Result<(), ApiError> {
    let known = chat::names(tx).await?;
    let me = tx.session.id;
    let sender: String = known
        .get(&me)
        .map(|name| name.chars().take(100).collect())
        .unwrap_or_default();
    let what = if set { "angesetzt" } else { "gestartet" };
    let (title, body) = match group {
        Some(name) => (
            format!("Besprechung in „{name}“ {what}"),
            format!("Von {sender}"),
        ),
        None => (
            format!("{sender} hat eine Besprechung {what}"),
            String::new(),
        ),
    };
    let others: Vec<Uuid> = sqlx::query_scalar(
        "SELECT user_id FROM chat_members WHERE chat_id=$1 AND user_id<>lumen_uid() AND NOT muted ORDER BY user_id",
    )
    .bind(chat)
    .fetch_all(tx.connection())
    .await?;
    let key = format!("meeting:{meeting}");
    // one round per member inside the request, like a message; a job once groups have hundreds.
    for person in others.into_iter().filter(|id| known.contains_key(id)) {
        act_as(tx, person).await?;
        let prefs = delivery::settings(tx).await?;
        let notice = Notice {
            task_id: None,
            title: &title,
            body: &body,
            kind: "message",
            key: &key,
            origin: json!({"kind": "chat", "id": chat}),
            attention: false,
            proactive: false,
            visible: jiff::Timestamp::now(),
        };
        delivery::publish(tx, notice, &prefs).await?;
    }
    act_as(tx, me).await
}

fn entry(live: &LiveKit, meeting: Uuid, identity: &str, name: &str) -> Value {
    json!({"url": live.url, "token": live.pass(meeting, identity, name), "identity": identity})
}

/// The way into the room for a member of the chat. A second device of the same person takes the first one's place.
pub(crate) async fn join(
    State(db): State<Database>,
    Path(meeting): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = chat::begin(&db, &headers, Method::POST).await?;
    let live = livekit::load().ok_or(OFF)?;
    let (_, host, _) = seen(&mut tx, meeting).await?;
    let settled: Vec<i64> = sqlx::query_scalar("UPDATE notifications SET read=true,resolved=true,push_pending=false WHERE user_id=lumen_uid() AND source_key=$1 AND NOT (read AND resolved) RETURNING id")
        .bind(format!("meeting:{meeting}"))
        .fetch_all(tx.connection())
        .await?;
    for id in settled {
        crate::events::account(&mut tx, "notification.changed", json!({"id": id})).await?;
    }
    let mut value = entry(&live, meeting, &tx.session.id.to_string(), &tx.session.name);
    value["host"] = json!(host);
    tx.commit().await?;
    Ok(Json(value))
}

/// Ends a meeting for everyone. It has ended even where LiveKit does not answer; `closed` says whether its room is.
pub(crate) async fn end(
    State(db): State<Database>,
    Path(meeting): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let (tx, _) = hosted(&db, &headers, meeting).await?;
    let live = livekit::load().ok_or(OFF)?;
    tx.commit().await?;
    db.meeting_end(meeting, false).await?;
    let closed = !matches!(
        live.call("DeleteRoom", meeting, json!({})).await,
        Err(Missed::Unreachable)
    );
    Ok(Json(json!({"id": meeting, "closed": closed})))
}

/// A new guest link; the earlier one opens nothing from now on. Who is already in stays until removed.
pub(crate) async fn renew(
    State(db): State<Database>,
    Path(meeting): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, chat) = hosted(&db, &headers, meeting).await?;
    let live = livekit::load().ok_or(OFF)?;
    let link: i32 =
        sqlx::query_scalar("UPDATE chat_meetings SET link=link+1 WHERE id=$1 RETURNING link")
            .bind(meeting)
            .fetch_one(tx.connection())
            .await?;
    tx.chat_announce(chat, None).await?;
    tx.commit().await?;
    Ok(Json(json!({"key": live.guest_key(meeting, link)})))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Removing {
    identity: String,
}

/// Takes someone out of the room. They can come back as long as they may join: for a guest, renew the link too.
pub(crate) async fn remove(
    State(db): State<Database>,
    Path(meeting): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, _slot) = chat::input::<Removing>(&db, request).await?;
    let (tx, _) = hosted(&db, &headers, meeting).await?;
    let live = livekit::load().ok_or(OFF)?;
    tx.commit().await?;
    live.call(
        "RemoveParticipant",
        meeting,
        json!({"identity": body.identity}),
    )
    .await?;
    Ok(Json(json!({"id": meeting})))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Muting {
    identity: String,
    /// LiveKit's id of the microphone track, as the page of the host knows it.
    track: String,
}

/// Mutes someone's microphone; only they switch it on again.
pub(crate) async fn mute(
    State(db): State<Database>,
    Path(meeting): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, _slot) = chat::input::<Muting>(&db, request).await?;
    let (tx, _) = hosted(&db, &headers, meeting).await?;
    let live = livekit::load().ok_or(OFF)?;
    tx.commit().await?;
    live.call(
        "MutePublishedTrack",
        meeting,
        json!({"identity": body.identity, "track_sid": body.track, "muted": true}),
    )
    .await?;
    Ok(Json(json!({"id": meeting})))
}

/// Someone was taken out of a chat or left it: they also leave its meetings.
pub(crate) async fn left(db: &Database, chat: Uuid, person: Uuid) {
    let Some(live) = livekit::load() else { return };
    let Ok(meetings) = db.meetings_of(chat).await else {
        eprintln!("lumen-backend warning: a former member may still be in a meeting");
        return;
    };
    for meeting in meetings {
        // Not being in the room is the usual answer.
        let gone = live
            .call(
                "RemoveParticipant",
                meeting,
                json!({"identity": person.to_string()}),
            )
            .await;
        if matches!(gone, Err(Missed::Unreachable)) {
            eprintln!("lumen-backend warning: a former member may still be in a meeting");
        }
    }
}

// The guest requests carry no session and no cookie: the link in the body is all the right there is, so they ask for
// no particular origin and work under whatever public name the page was opened.

/// The open meeting a guest link leads to.
async fn guest(db: &Database, live: &LiveKit, key: &str) -> Result<(Uuid, Invitation), ApiError> {
    let meeting = livekit::claimed(key).ok_or(LINK)?;
    let invitation = db.meeting_invitation(meeting).await?.ok_or(LINK)?;
    if !live.guest_key_fits(key, meeting, invitation.link) {
        return Err(LINK);
    }
    Ok((meeting, invitation))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Asking {
    key: String,
}

/// What a guest sees before joining: the title, who invited and the set time. Nothing of the chat.
pub(crate) async fn invitation(
    State(db): State<Database>,
    body: Result<Json<Asking>, JsonRejection>,
) -> Result<Json<Value>, ApiError> {
    let Json(body) = body.map_err(|_| invalid())?;
    let live = livekit::load().ok_or(OFF)?;
    let (_, found) = guest(&db, &live, &body.key).await?;
    Ok(Json(
        json!({"title": found.title, "by": found.by, "starts": found.starts}),
    ))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Entering {
    key: String,
    name: String,
}

/// The way into the room for a guest, under the name they give. Their identity says that they are one.
pub(crate) async fn enter(
    State(db): State<Database>,
    body: Result<Json<Entering>, JsonRejection>,
) -> Result<Json<Value>, ApiError> {
    let Json(body) = body.map_err(|_| invalid())?;
    let name = line(&body.name, NAME)?;
    if name.is_empty() {
        return Err(invalid());
    }
    let live = livekit::load().ok_or(OFF)?;
    let (meeting, _) = guest(&db, &live, &body.key).await?;
    let identity = format!("guest:{}", Uuid::new_v4());
    Ok(Json(entry(&live, meeting, &identity, &name)))
}

/// LiveKit's report. Only an empty room matters: it ends the meeting.
pub(crate) async fn report(
    State(db): State<Database>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    let live = livekit::load().ok_or(OFF)?;
    let proof = headers
        .get("authorization")
        .and_then(|value| value.to_str().ok())
        .unwrap_or_default();
    if !live.proven(proof, &body) {
        return Err(ApiError(StatusCode::UNAUTHORIZED, "Nicht von LiveKit."));
    }
    let event: Value = serde_json::from_slice(&body).map_err(|_| invalid())?;
    if event["event"] == "room_finished"
        && let Some(meeting) = event["room"]["name"].as_str().and_then(livekit::meeting_of)
    {
        db.meeting_end(meeting, true).await?;
    }
    Ok(Json(json!({})))
}
