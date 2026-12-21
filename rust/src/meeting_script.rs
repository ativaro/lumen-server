//! The transcript of a meeting of Lumen Chat & Meet: switched on and off in the room; each one's own page hands in
//! what it hears, sentence by sentence; this server recognizes it and keeps it as lines of the chat (migration 350).
//! No sound is kept. No run, no tool, no model that answers.

use crate::{
    access::Database,
    api::ApiError,
    audio_setup, chat,
    chat_meetings::{GONE, OFF, SILENT, seen},
    livekit::{self, Missed},
    media_catalog,
    taskexec_audio::{Recognition, recognize},
    taskexec_engine::{Failure, Guard},
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{HeaderMap, Method, StatusCode},
};
use base64::{Engine, engine::general_purpose::STANDARD};
use serde::Deserialize;
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::{
    collections::BTreeSet,
    sync::{Mutex, PoisonError},
};
use tokio::sync::Semaphore;
use uuid::Uuid;

const OFF_NOW: ApiError = ApiError(StatusCode::CONFLICT, "Die Mitschrift ist aus.");
const STRANGER: ApiError = ApiError(
    StatusCode::UNAUTHORIZED,
    "Du bist nicht in dieser Besprechung.",
);
const BEHIND: ApiError = ApiError(
    StatusCode::TOO_MANY_REQUESTS,
    "Die Spracherkennung kommt gerade nicht nach.",
);
const DEAF: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Die lokale Spracherkennung ist noch nicht eingerichtet.",
);
const UNHEARD: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Die Aufnahme konnte nicht erkannt werden.",
);

/// How many recordings may wait for the one recognizer.
// a sentence beyond that is lost; a queue of its own once meetings outgrow one recognizer.
static WAITING: Semaphore = Semaphore::const_new(12);

/// Whose piece is under way: one at a time for each ticket's identity, so that nobody holds many uploads or places.
static HANDING: Mutex<BTreeSet<(Uuid, String)>> = Mutex::new(BTreeSet::new());

struct Hand((Uuid, String));
impl Hand {
    fn take(meeting: Uuid, identity: &str) -> Option<Self> {
        let key = (meeting, identity.to_owned());
        HANDING
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .insert(key.clone())
            .then(|| Self(key))
    }
}
impl Drop for Hand {
    fn drop(&mut self) {
        HANDING
            .lock()
            .unwrap_or_else(PoisonError::into_inner)
            .remove(&self.0);
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Switching {
    on: bool,
}

/// Any member of the chat switches the transcript. `first` says that this meeting had none until now.
pub(crate) async fn switch(
    State(db): State<Database>,
    Path(meeting): Path<Uuid>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, _slot) = chat::input::<Switching>(&db, request).await?;
    let mut tx = chat::begin(&db, &headers, Method::POST).await?;
    let live = livekit::load().ok_or(OFF)?;
    let (chat, _, _) = seen(&mut tx, meeting).await?;
    tx.commit().await?;
    // The page says that a transcript runs only where something hears.
    if body.on && !media_catalog::speech_ready() {
        return Err(DEAF);
    }
    // The room's own word to everyone in it, guests too; without a room there is nobody to tell. Nothing is heard
    // before the room knows.
    let tell = || {
        let metadata = json!({"script": body.on}).to_string();
        live.call("UpdateRoomMetadata", meeting, json!({"metadata": metadata}))
    };
    if body.on && matches!(tell().await, Err(Missed::Unreachable)) {
        return Err(SILENT);
    }
    let first = db.meeting_script(meeting, body.on).await?;
    if !body.on && matches!(tell().await, Err(Missed::Unreachable)) {
        eprintln!(
            "lumen-backend warning: a meeting's room was not told that the transcript is off"
        );
    }
    Ok(Json(
        json!({"script": body.on, "first": first, "chat": chat}),
    ))
}

/// The recording of a sentence is recognized only as long as its meeting takes speech.
struct Hearing<'a> {
    db: &'a Database,
    meeting: Uuid,
    member: Option<Uuid>,
}
impl Guard for Hearing<'_> {
    async fn check(&self) -> Result<(), Failure> {
        match self.db.meeting_hearing(self.meeting, self.member).await {
            Ok(Some(_)) => Ok(()),
            _ => Err(Failure::Denied),
        }
    }
}

#[derive(Deserialize)]
pub(crate) struct Aged {
    /// How long ago what is in the recording began.
    #[serde(default)]
    age_ms: i64,
}

/// What the recognizer heard, without its notes on noise ("[Musik]", "(hustet)").
fn spoken(text: &str) -> String {
    let note = |part: &str| {
        (part.starts_with('[') && part.ends_with(']'))
            || (part.starts_with('(') && part.ends_with(')'))
    };
    let parts: Vec<&str> = text
        .split("\n\n")
        .map(str::trim)
        .filter(|part| !part.is_empty() && !note(part))
        .collect();
    parts.join(" ").chars().take(4000).collect()
}

/// What someone in the meeting just said, as WAV of at most 30 seconds. The ticket of their entrance says who they
/// are, so members and guests hand in alike and nobody speaks as another.
pub(crate) async fn speech(
    State(db): State<Database>,
    Path(meeting): Path<Uuid>,
    Query(query): Query<Aged>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let began = jiff::Timestamp::now().as_millisecond() - query.age_ms.clamp(0, 120_000);
    let live = livekit::load().ok_or(OFF)?;
    let (identity, name) = request
        .headers()
        .get("x-lumen-speak")
        .and_then(|value| value.to_str().ok())
        .and_then(|ticket| live.speaker(ticket, meeting))
        .ok_or(STRANGER)?;
    let guest = identity.starts_with("guest:");
    let member = match guest {
        true => None,
        false => Some(identity.parse::<Uuid>().map_err(|_| STRANGER)?),
    };
    // A chat guest whose access ended hands in nothing more, whatever room they are still in.
    if let Some(id) = identity
        .strip_prefix("guest:")
        .and_then(|id| id.parse().ok())
        && db.guest_barred(id).await?
    {
        return Err(STRANGER);
    }
    let (chat, open) = db.meeting_hearing(meeting, member).await?.ok_or(OFF_NOW)?;
    // Only who is in the room speaks there; a meeting that just ended has no room left to ask.
    if open {
        live.call("GetParticipant", meeting, json!({"identity": identity}))
            .await?;
    }
    if !media_catalog::speech_ready() {
        return Err(DEAF);
    }
    let _hand = Hand::take(meeting, &identity).ok_or(BEHIND)?;
    let folder = audio_setup::recording(
        request,
        30,
        "Ein Stück Sprache darf höchstens 30 Sekunden dauern.",
    )
    .await?;
    // A place in the recognizer's queue only for what is here: a slow upload, which may take half a minute, holds none.
    let _place = WAITING.try_acquire().map_err(|_| BEHIND)?;
    let heard = {
        let _turn = audio_setup::TURN.lock().await;
        let hearing = Hearing {
            db: &db,
            meeting,
            member,
        };
        // The recording is at most 30 s (`recording`); the recognizer works in windows of that length and may
        // stamp a sentence past the end of a short one.
        let bounds = Recognition {
            seconds: 90,
            timeout: 60,
            timestamps: false,
        };
        recognize(folder.path(), "auto", &hearing, bounds)
            .await
            .map_err(|_| UNHEARD)?
    };
    let words = spoken(&heard);
    if words.is_empty() {
        return Ok(Json(json!({"line": null})));
    }
    let mut speaker: String = name.chars().take(180).collect();
    if guest {
        speaker.push_str(" (Gast)");
    }
    let said = jiff::Timestamp::from_millisecond(began)
        .map_err(|_| UNHEARD)?
        .to_string();
    let number = db
        .meeting_line(meeting, chat, member, &speaker, &said, &words)
        .await?;
    if open {
        // The caption for everyone in the room.
        let line = json!({"number": number, "from": speaker, "words": words}).to_string();
        let caption = json!({"data": STANDARD.encode(line), "kind": "RELIABLE", "topic": "line"});
        if live.call("SendData", meeting, caption).await.is_err() {
            eprintln!("lumen-backend warning: a caption did not reach its meeting");
        }
    }
    Ok(Json(json!({"line": number})))
}

/// The transcript of a meeting for a member of its chat, running or over, in the order it was said.
pub(crate) async fn lines(
    State(db): State<Database>,
    Path(meeting): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = chat::begin(&db, &headers, Method::GET).await?;
    // Row security answers only the chats of the caller, and of a chat only what was said since they are in it.
    let found: Option<SqlJson<Value>> = sqlx::query_scalar("SELECT jsonb_build_object('title',m.title,'began',coalesce(m.starts,m.created),'ended',m.ended,'script',m.script,'lines',coalesce((SELECT jsonb_agg(jsonb_build_object('number',l.seq,'at',l.said,'from',l.speaker,'words',l.words) ORDER BY l.said,l.seq) FROM meeting_lines l WHERE l.meeting_id=m.id),'[]'::jsonb)) FROM chat_meetings m WHERE m.id=$1")
        .bind(meeting)
        .fetch_optional(tx.connection())
        .await?;
    tx.commit().await?;
    Ok(Json(found.ok_or(GONE)?.0))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn notes_on_noise_are_not_what_was_said() {
        assert_eq!(
            spoken("Hallo\n\n[Musik]\n\n (hustet) \n\nBis (gleich) dann"),
            "Hallo Bis (gleich) dann"
        );
        assert_eq!(spoken("[BLANK_AUDIO]"), "");
    }
}
