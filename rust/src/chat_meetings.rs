//! Lumen Chat & Meet, the meeting half: a meeting belongs to a chat, begins at once or at a set time, and everyone
//! in the chat may join. Whoever invited, or manages the group, ends it, renews the guest link, mutes and removes
//! (row security, migration 293). A guest has no account: the link opens this one meeting and nothing else of Lumen.
//! Members use it in the browser and on their own devices with the right "chat".
//! A meeting that begins at once rings: the end of the ringing is written into each person's Mitteilung
//! (`origin.ring`), and reading that Mitteilung ends it everywhere. One set for a time is also a Termin in the calendar
//! of everyone in the chat (`chat_meeting_dates.rs`). No new table.
//! Sound, picture and screen go through LiveKit (`livekit.rs`); where it is not set up there are no meetings. The
//! transcript is `meeting_script.rs`.
//! No run, no model, no tool.

use crate::{
    access::{Database, RequestTransaction, meetings::Invitation},
    api::{ApiError, invalid},
    chat, chat_meeting_dates as dates,
    infrastructure_shares::act_as,
    livekit::{self, LiveKit, Missed},
    media_catalog, meeting_recording,
    notification_delivery::{self as delivery, Notice},
};
use axum::{
    Json,
    body::Bytes,
    extract::{Path, Request, State, rejection::JsonRejection},
    http::{HeaderMap, Method, StatusCode},
};
use percent_encoding::percent_decode_str;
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
pub(crate) const TITLE: usize = 120;
const NAME: usize = 60;
/// How many seconds a meeting that begins at once rings.
const RING: i64 = 45;

pub(crate) const OFF: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Besprechungen sind auf diesem Server nicht eingerichtet.",
);
pub(crate) const GONE: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Diese Besprechung gibt es nicht oder sie ist beendet.",
);
const NO_CHAT: ApiError = ApiError(StatusCode::NOT_FOUND, "Diesen Chat gibt es nicht.");
const HOSTS: ApiError = ApiError(
    StatusCode::FORBIDDEN,
    "Das kann nur, wer eingeladen hat oder die Gruppe verwaltet.",
);
pub(crate) const PAST: ApiError = ApiError(
    StatusCode::BAD_REQUEST,
    "Der Zeitpunkt liegt in der Vergangenheit.",
);
const LINK: ApiError = ApiError(StatusCode::NOT_FOUND, "Dieser Link gilt nicht mehr.");
const NOT_IN: ApiError = ApiError(
    StatusCode::NOT_FOUND,
    "Diese Person ist nicht in der Besprechung.",
);
pub(crate) const SILENT: ApiError = ApiError(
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
pub(crate) fn line(value: &str, most: usize) -> Result<String, ApiError> {
    let plain = value.replace(char::is_control, " ");
    let text = plain.split_whitespace().collect::<Vec<_>>().join(" ");
    if text.chars().count() > most {
        return Err(invalid());
    }
    Ok(text)
}

/// An open meeting as the caller is in it: its chat, whether they host it and the number of its guest link.
pub(crate) async fn seen(
    tx: &mut RequestTransaction,
    meeting: Uuid,
) -> Result<(Uuid, bool, i32), ApiError> {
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
/// there is nothing to show. `hears`: what is said can be written, so the page offers the transcript.
pub(crate) async fn list(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = chat::begin(&db, &headers, Method::GET).await?;
    let Some(live) = livekit::load() else {
        tx.commit().await?;
        return Ok(Json(json!({"on": false, "meetings": []})));
    };
    let rows: Vec<(Uuid, i32, SqlJson<Value>)> = sqlx::query_as(sqlx::AssertSqlSafe(format!("SELECT m.id,m.link,jsonb_build_object('id',m.id,'chat',m.chat_id,'title',m.title,'starts',m.starts,'created',m.created,'by',m.created_by,'host',{HOST},'script',m.script,'ring',(SELECT jsonb_build_object('seconds',ceil(extract(epoch FROM (n.origin->>'ring')::timestamptz-clock_timestamp()))::int,'group',CASE WHEN c.kind='group' THEN c.name END) FROM notifications n WHERE n.user_id=lumen_uid() AND n.source_key='meeting:'||m.id AND NOT n.read AND NOT n.resolved AND NOT n.archived AND n.snoozed_until IS NULL AND (n.origin->>'ring')::timestamptz>clock_timestamp())) FROM chat_meetings m JOIN chats c ON c.id=m.chat_id WHERE {OPEN} ORDER BY coalesce(m.starts,m.created),m.id")))
        .fetch_all(tx.connection())
        .await?;
    let taped = meeting_recording::taping();
    let mut meetings: Vec<Value> = rows
        .into_iter()
        .map(|(id, link, row)| {
            let mut meeting = row.0;
            meeting["key"] = json!(live.guest_key(id, link));
            meeting["recording"] = json!(taped.contains(&id));
            meeting
        })
        .collect();
    crate::chat_guests::links(&db, &mut tx, &mut meetings).await?;
    dates::mark(&mut tx, &mut meetings).await?;
    if meetings.iter().any(|meeting| !meeting["ring"].is_null()) {
        let known = chat::names(&mut tx).await?;
        for meeting in meetings.iter_mut().filter(|one| !one["ring"].is_null()) {
            let caller = meeting["by"].as_str().and_then(|id| id.parse().ok());
            meeting["ring"]["from"] = json!(caller.and_then(|id: Uuid| known.get(&id)));
        }
    }
    tx.commit().await?;
    Ok(Json(
        json!({"on": true, "hears": media_catalog::speech_ready(), "meetings": meetings}),
    ))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Opening {
    #[serde(default)]
    title: String,
    /// RFC 3339; without it the meeting begins now.
    starts: Option<String>,
    /// A new one for each meeting that is meant; the same again, after a lost answer, finds that meeting.
    key: Option<Uuid>,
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
    let mut tx = chat::begin(&db, &headers, Method::POST).await?;
    livekit::load().ok_or(OFF)?;
    let (id, _, failed) = open(&mut tx, chat, &title, starts, body.key).await?;
    tx.commit().await?;
    // Only the organizer's reply, never the meeting shared with the chat.
    let mut result = json!({"id": id});
    if !failed.is_empty() {
        result["calendar_failed"] = json!(failed);
    }
    Ok(Json(result))
}

/// The meeting of this chat that began at once and is still on.
pub(crate) async fn running(
    tx: &mut RequestTransaction,
    chat: Uuid,
) -> Result<Option<Uuid>, ApiError> {
    Ok(sqlx::query_scalar(sqlx::AssertSqlSafe(format!(
        "SELECT m.id FROM chat_meetings m WHERE m.chat_id=$1 AND m.starts IS NULL AND {OPEN} LIMIT 1"
    )))
    .bind(chat)
    .fetch_optional(tx.connection())
    .await?)
}

/// Serialize inviting the members with a member muting the chat.
pub(crate) async fn lock(tx: &mut RequestTransaction, chat: Uuid) -> Result<(), ApiError> {
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended('lumen-meeting:'||$1,0))")
        .bind(chat.to_string())
        .execute(tx.connection())
        .await?;
    Ok(())
}

/// Sets a meeting in a chat the person is in for `starts`, or begins one now (`None`), which rings the others. `key`
/// names one that is meant: the same again finds it. Answers the meeting that is meant and whether that is another one,
/// already on, so that this one was not made. The last value names calendar writes that failed on this request.
pub(crate) async fn open(
    tx: &mut RequestTransaction,
    chat: Uuid,
    title: &str,
    starts: Option<jiff::Timestamp>,
    key: Option<Uuid>,
) -> Result<(Uuid, bool, Vec<String>), ApiError> {
    lock(tx, chat).await?;
    // Row security answers only a chat the caller is in.
    let (group, name): (bool, String) =
        sqlx::query_as("SELECT kind='group',name FROM chats WHERE id=$1")
            .bind(chat)
            .fetch_optional(tx.connection())
            .await?
            .ok_or(NO_CHAT)?;
    let sent: Option<Uuid> = sqlx::query_scalar(
        "SELECT id FROM chat_meetings WHERE chat_id=$1 AND created_by=lumen_uid() AND client_key=$2",
    )
    .bind(chat)
    .bind(key)
    .fetch_optional(tx.connection())
    .await?;
    if let Some(id) = sent {
        return Ok((id, false, Vec::new()));
    }
    if starts.is_some_and(|time| time <= jiff::Timestamp::now()) {
        return Err(PAST);
    }
    if starts.is_none()
        && let Some(id) = running(tx, chat).await?
    {
        return Ok((id, true, Vec::new()));
    }
    let id = Uuid::new_v4();
    sqlx::query("INSERT INTO chat_meetings(id,chat_id,created_by,title,starts,client_key) VALUES($1,$2,lumen_uid(),$3,$4::text::timestamptz,$5)")
        .bind(id)
        .bind(chat)
        .bind(title)
        .bind(starts.map(|time| time.to_string()))
        .bind(key)
        .execute(tx.connection())
        .await?;
    invite(
        tx,
        chat,
        id,
        group.then_some(name.as_str()),
        if starts.is_some() {
            "angesetzt"
        } else {
            "gestartet"
        },
        None,
    )
    .await?;
    let failed = if let Some(time) = starts {
        dates::set(
            tx,
            (chat, id),
            (title, group.then_some(name.as_str())),
            time,
        )
        .await?
    } else {
        Vec::new()
    };
    tx.chat_announce(chat, None).await?;
    Ok((id, false, failed))
}

/// A Mitteilung to everyone else who has not muted the chat; it is settled when they join or the meeting ends.
/// One that begins at once also rings them, unless it is their quiet time or one they allowed Lumen ("Ruhe bis")
/// holds this chat back. `moved`: the new time of one that was set before; each new time is told anew.
pub(crate) async fn invite(
    tx: &mut RequestTransaction,
    chat: Uuid,
    meeting: Uuid,
    group: Option<&str>,
    what: &str,
    moved: Option<&str>,
) -> Result<(), ApiError> {
    let known = chat::names(tx).await?;
    let me = tx.session.id;
    let sender: String = known
        .get(&me)
        .map(|name| name.chars().take(100).collect())
        .unwrap_or_default();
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
        let mut prefs = delivery::settings(tx).await?;
        let mut origin = json!({"kind": "chat", "id": chat, "meeting": meeting});
        if let Some(start) = moved {
            origin["moved"] = json!(start);
        }
        if what == "gestartet" {
            // A call is meant for her: to the phone at once, unless she chose otherwise.
            prefs = prefs.for_her("message");
            let (from, until, zone) = prefs.quiet();
            let now = jiff::Timestamp::now();
            let held: bool = sqlx::query_scalar("SELECT lumen_quiet_until($1) IS NOT NULL")
                .bind(SqlJson(&origin))
                .fetch_one(tx.connection())
                .await?;
            if !held && delivery::quiet(zone, from, until, now)? == now {
                let end =
                    jiff::Timestamp::from_second(now.as_second() + RING).map_err(|_| invalid())?;
                origin["ring"] = json!(end.to_string());
            }
        }
        let notice = Notice {
            task_id: None,
            title: &title,
            body: &body,
            kind: "message",
            key: &key,
            origin,
            attention: false,
            proactive: false,
            visible: jiff::Timestamp::now(),
        };
        delivery::publish(tx, notice, &prefs).await?;
    }
    act_as(tx, me).await
}

/// What opens the room: the address and token of LiveKit, and the ticket under which one's speech is taken.
pub(crate) fn entry(
    live: &LiveKit,
    meeting: Uuid,
    identity: &str,
    name: &str,
    script: bool,
) -> Value {
    json!({"url": live.url, "token": live.pass(meeting, identity, name), "identity": identity, "meeting": meeting,
        "ticket": live.speak_ticket(meeting, identity, name), "script": script, "ports": live.ports})
}

/// The way into the room for a member of the chat. A second device of the same person takes the first one's place.
pub(crate) async fn join(
    State(db): State<Database>,
    Path(meeting): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let live = livekit::load()
        .ok_or(OFF)?
        .for_request(&db, &headers)
        .await?;
    let mut tx = chat::begin(&db, &headers, Method::POST).await?;
    let (chat, host, _) = seen(&mut tx, meeting).await?;
    answered(&mut tx, chat, meeting, true).await?;
    let script: bool = sqlx::query_scalar("SELECT script FROM chat_meetings WHERE id=$1")
        .bind(meeting)
        .fetch_one(tx.connection())
        .await?;
    let me = tx.session.id.to_string();
    let mut value = entry(&live, meeting, &me, &tx.session.name, script);
    value["host"] = json!(host);
    tx.commit().await?;
    Ok(Json(value))
}

/// The caller has answered the call: their Mitteilung is read, and settled once they are in. That ends the ringing
/// on all their devices.
async fn answered(
    tx: &mut RequestTransaction,
    chat: Uuid,
    meeting: Uuid,
    joined: bool,
) -> Result<(), ApiError> {
    let read: Vec<i64> = sqlx::query_scalar("UPDATE notifications SET read=true,resolved=resolved OR $2,push_pending=false WHERE user_id=lumen_uid() AND source_key=$1 AND NOT (read AND (resolved OR NOT $2)) RETURNING id")
        .bind(format!("meeting:{meeting}"))
        .bind(joined)
        .fetch_all(tx.connection())
        .await?;
    if read.is_empty() {
        return Ok(());
    }
    for id in read {
        crate::events::account(tx, "notification.changed", json!({"id": id})).await?;
    }
    // A window with the right "chat" alone hears nothing of Mitteilungen.
    crate::events::account(tx, "chat.changed", json!({"id": chat})).await
}

/// Stops the ringing on all the caller's devices: "Später", and "Annehmen" on the way to the entrance. The
/// Mitteilung stays open, to join from later.
pub(crate) async fn later(
    State(db): State<Database>,
    Path(meeting): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = chat::begin(&db, &headers, Method::POST).await?;
    let (chat, _, _) = seen(&mut tx, meeting).await?;
    answered(&mut tx, chat, meeting, false).await?;
    tx.commit().await?;
    Ok(Json(json!({"id": meeting})))
}

/// Ends a meeting for everyone. It has ended even where LiveKit does not answer; `closed` says whether its room is.
pub(crate) async fn end(
    State(db): State<Database>,
    Path(meeting): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let (mut tx, chat) = hosted(&db, &headers, meeting).await?;
    let live = livekit::load().ok_or(OFF)?;
    // Called off before it begins: its Termin goes from the calendars. One that has begun leaves it: it happened.
    let ahead: Option<bool> =
        sqlx::query_scalar("SELECT starts>clock_timestamp() FROM chat_meetings WHERE id=$1")
            .bind(meeting)
            .fetch_one(tx.connection())
            .await?;
    if ahead == Some(true) {
        dates::called_off(&mut tx, chat, meeting).await?;
    }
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
    let mut invitation = json!({"key": live.guest_key(meeting, link)});
    crate::chat_guests::links(&db, &mut tx, std::slice::from_mut(&mut invitation)).await?;
    tx.commit().await?;
    Ok(Json(invitation))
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
    let (headers, body, _) = chat::input::<Removing>(&db, request).await?;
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
    let (headers, body, _) = chat::input::<Muting>(&db, request).await?;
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

/// Someone was taken out of a chat or left it, or a guest's access ended: they also leave its meetings. A member who
/// goes takes their guests along (migration 360).
pub(crate) async fn left(db: &Database, chat: Uuid, person: Option<Uuid>) {
    let Some(live) = livekit::load() else { return };
    let (Ok(meetings), Ok(guests)) = (db.meetings_of(chat).await, db.guests_ended(chat).await)
    else {
        eprintln!("lumen-backend warning: a former member may still be in a meeting");
        return;
    };
    let gone: Vec<String> = person
        .map(|person| person.to_string())
        .into_iter()
        .chain(guests.into_iter().map(|guest| format!("guest:{guest}")))
        .collect();
    for meeting in meetings {
        for identity in &gone {
            put_out(&live, meeting, identity).await;
        }
    }
}

/// A disabled account takes its guests with it (`lumen_guest_now`): whoever of them is in a meeting leaves it.
pub(crate) async fn host_gone(db: &Database, person: Uuid) {
    let Ok(chats) = db.chats_hosted(person).await else {
        eprintln!("lumen-backend warning: a former guest may still be in a meeting");
        return;
    };
    for chat in chats {
        left(db, chat, None).await;
    }
}

/// What the web server asks before it hands a meeting's signalling to LiveKit (`deploy/Caddyfile`). The pass a chat
/// guest was given stays good at LiveKit after their access ended; here they are not let back in with it.
pub(crate) async fn gate(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<StatusCode, ApiError> {
    let Some(live) = livekit::load() else {
        return Ok(StatusCode::NO_CONTENT);
    };
    let header = |name: &str| {
        headers
            .get(name)
            .and_then(|value| value.to_str().ok())
            .unwrap_or_default()
    };
    let asked = format!(
        "{} {}",
        percent_decode_str(header("x-forwarded-uri")).decode_utf8_lossy(),
        header("authorization")
    );
    let guests = live.guests_in(&asked);
    if !guests.is_empty() {
        let _slot = crate::chat_guests::turn().await?;
        for guest in guests {
            if db.guest_barred(guest).await? {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Dieser Zugang ist beendet.",
                ));
            }
        }
    }
    Ok(StatusCode::NO_CONTENT)
}

/// Takes one identity out of one room; not being in it is the usual answer.
async fn put_out(live: &LiveKit, meeting: Uuid, identity: &str) {
    let gone = live
        .call("RemoveParticipant", meeting, json!({"identity": identity}))
        .await;
    if matches!(gone, Err(Missed::Unreachable)) {
        eprintln!("lumen-backend warning: a former member may still be in a meeting");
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
    let (meeting, found) = guest(&db, &live, &body.key).await?;
    let recording = meeting_recording::taping().contains(&meeting);
    Ok(Json(
        json!({"title": found.title, "by": found.by, "starts": found.starts, "script": found.script, "recording": recording}),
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
    headers: HeaderMap,
    body: Result<Json<Entering>, JsonRejection>,
) -> Result<Json<Value>, ApiError> {
    let Json(body) = body.map_err(|_| invalid())?;
    let name = line(&body.name, NAME)?;
    if name.is_empty() {
        return Err(invalid());
    }
    let live = livekit::load()
        .ok_or(OFF)?
        .for_request(&db, &headers)
        .await?;
    let (meeting, found) = guest(&db, &live, &body.key).await?;
    let identity = format!("guest:{}", Uuid::new_v4());
    Ok(Json(entry(&live, meeting, &identity, &name, found.script)))
}

/// LiveKit's report. An empty room ends the meeting; whoever comes in as an ended guest of the chat (a token lasts
/// ten minutes) is put out again.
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
    let Some(meeting) = event["room"]["name"].as_str().and_then(livekit::meeting_of) else {
        return Ok(Json(json!({})));
    };
    if event["event"] == "room_finished" {
        db.meeting_end(meeting, true).await?;
    }
    if event["event"] == "participant_joined"
        && let Some(identity) = event["participant"]["identity"].as_str()
        && let Some(guest) = identity
            .strip_prefix("guest:")
            .and_then(|id| id.parse().ok())
        && db.guest_barred(guest).await?
    {
        put_out(&live, meeting, identity).await;
    }
    Ok(Json(json!({})))
}
