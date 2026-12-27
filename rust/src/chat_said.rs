//! The text of a voice message of Lumen Chat & Meet (migration 461): written by this server's speech recognizer in the
//! background, one message after the other, behind dictation and the transcript of a meeting. The message row holds
//! what waits, so a restart loses nothing. No run, no tool, no model that answers.

use crate::{
    access::{Database, chat_said::Unwritten},
    api::ApiError,
    audio_setup, chat, media_catalog, meeting_script,
    taskexec_audio::{self, Recognition},
    taskexec_engine::{Failure, Guard},
};
use axum::{
    Json,
    extract::{Path, State},
    http::{HeaderMap, Method},
};
use serde_json::{Value, json};
use std::time::Duration;
use tokio::sync::{Notify, oneshot};
use uuid::Uuid;

static WAKE: Notify = Notify::const_new();

/// A voice message now waits for its text: called once that is committed.
pub(crate) fn wake() {
    WAKE.notify_one();
}

/// The name of a message's lock: two processes of this server never write the same one.
const PLACE: &str = "chat-said";
/// After this many starts that never ended, the server died with each of them, a recording is left as it is.
const STARTS: i16 = 3;

/// The API owns this task and stops it before it closes its pool.
pub async fn run(db: Database, mut stopped: oneshot::Receiver<()>) {
    let mut places = None;
    loop {
        let found = tokio::select! {
            _ = &mut stopped => break,
            // Not before Lumen has opened after an update: `next` writes already.
            found = async {
                crate::server_updates::opened().await;
                next(&db, &mut places).await
            } => found,
        };
        if let Some(one) = found {
            tokio::select! {
                _ = &mut stopped => {
                    drop(db.said_returned(one.id).await);
                    break;
                }
                () = write(&db, &one) => {}
            }
            if let Some(held) = &mut places
                && held.free(PLACE, one.id).await.is_err()
            {
                places = None;
            }
            continue;
        }
        tokio::select! {
            _ = &mut stopped => break,
            () = WAKE.notified() => {}
            () = tokio::time::sleep(Duration::from_secs(10)) => {}
        }
    }
}

/// The next message that waits, held by this process and counted as begun.
async fn next(
    db: &Database,
    places: &mut Option<crate::access::SourcePlaces>,
) -> Option<Unwritten> {
    let waiting = db.said_waiting().await.ok()?;
    if waiting.is_empty() {
        return None;
    }
    if places.is_none() {
        *places = db.source_places().await.ok();
    }
    for one in waiting {
        let held = places.as_mut()?;
        match held.take(PLACE, one.id).await {
            Ok(true) => {}
            Ok(false) => continue,
            Err(_) => {
                *places = None;
                return None;
            }
        }
        if one.tries < STARTS && db.said_begun(one.id).await.unwrap_or(false) {
            return Some(one);
        }
        if one.tries >= STARTS {
            drop(db.said_written(one.id, None).await);
        }
        drop(held.free(PLACE, one.id).await);
    }
    None
}

/// Whether the message still waits and may still be heard: what takes it back or bins it ends the recognizer.
struct Standing<'a> {
    db: &'a Database,
    message: Uuid,
}
impl Guard for Standing<'_> {
    async fn check(&self) -> Result<(), Failure> {
        match self.db.said_stands(self.message).await {
            Ok(true) => Ok(()),
            Ok(false) => Err(Failure::Denied),
            Err(_) => Err(Failure::Other),
        }
    }
}

async fn write(db: &Database, one: &Unwritten) {
    let kept = match heard(db, one).await {
        Ok(words) => db.said_written(one.id, Some(&words)).await,
        Err(Failure::Denied) => db.said_dropped(one.id).await,
        Err(_) => {
            eprintln!("lumen-backend warning: a voice message could not be written down");
            db.said_written(one.id, None).await
        }
    };
    if kept.is_err() {
        // It still waits and is begun again, at most `STARTS` times.
        eprintln!("lumen-backend warning: the text of a voice message could not be kept");
    }
}

fn other<E>(_: E) -> Failure {
    Failure::Other
}

/// The largest voice message file.
const MOST_FILE: u64 = 64 * 1024 * 1024;
/// The most sound, in bytes of 16 kHz mono 16 bit: a voice message lasts ten minutes at most (`chat::VOICE`), and a
/// file that holds far more than that is none.
const MOST_SOUND: u64 = 900 * 32_000;

/// The words of the recording, read with the sender's rights like the page that plays it.
async fn heard(db: &Database, one: &Unwritten) -> Result<String, Failure> {
    let guard = Standing {
        db,
        message: one.id,
    };
    guard.check().await?;
    // Passed on while it was still being written: what waits is taken in order, so the message it came from has the
    // words by now, and they are not heard again.
    if let Some(words) = db.said_before(one.id).await.map_err(other)? {
        return Ok(words);
    }
    let folder = tempfile::Builder::new()
        .prefix("lumen-said-")
        .tempdir()
        .map_err(other)?;
    let mut tx = db.mcp_actor(one.sender).await.map_err(other)?;
    let (row, location) = chat::sent_file(&mut tx, one.file, true)
        .await
        .map_err(other)?;
    tx.commit().await.map_err(other)?;
    if row["size"].as_u64().is_none_or(|size| size > MOST_FILE) {
        return Err(Failure::Other);
    }
    let stored = crate::file_storage::Object::open(location.ok_or(Failure::Other)?)
        .await
        .map_err(other)?;
    let source = std::fs::File::create_new(folder.path().join("source")).map_err(other)?;
    crate::file_copy::verified(stored, &row, Some(source), false)
        .await
        .map_err(other)?;
    taskexec_audio::prepare(folder.path(), &guard, MOST_SOUND).await?;
    let (audio, transcript) = (
        folder.path().join("audio.wav"),
        folder.path().join("transcript.json"),
    );
    let raw = tokio::fs::read(&audio).await.map_err(other)?;
    let samples = taskexec_audio::wav(&raw).ok_or(Failure::Other)?.data;
    let mut words = Vec::new();
    for piece in taskexec_audio::pieces(&samples) {
        tokio::fs::write(&audio, taskexec_audio::pcm(piece, 16000))
            .await
            .map_err(other)?;
        let heard = {
            // In line as a sentence of a meeting is (`meeting_script`): what waits there or dictates goes first, and
            // the turn is given back after each piece.
            let _line = meeting_script::LINE.lock().await;
            let _turn = audio_setup::TURN.lock().await;
            guard.check().await?;
            // The bounds of a meeting's sentence: the recognizer may stamp one past the end of a short piece.
            let bounds = Recognition {
                seconds: 90,
                timeout: 120,
                timestamps: false,
            };
            taskexec_audio::recognize(folder.path(), "auto", &guard, bounds).await?
        };
        // A silent piece writes none, so the last one's never counts twice.
        drop(tokio::fs::remove_file(&transcript).await);
        let said = meeting_script::spoken(&heard);
        if !said.is_empty() {
            words.push(said);
        }
    }
    Ok(words.join(" "))
}

/// „Als Text“: whoever reads a voice message without words has them written now, again after a failure.
pub(crate) async fn ask(
    State(db): State<Database>,
    Path((room, message)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = chat::begin(&db, &headers, Method::POST).await?;
    chat::room(&mut tx, room).await?;
    // Row security answers only what the caller can read; `lumen_chat_said` whether it can still be heard.
    let heard: bool = sqlx::query_scalar("SELECT lumen_chat_said(m) IS NOT NULL FROM chat_messages m WHERE m.id=$1 AND m.chat_id=$2 AND m.voice IS NOT NULL AND m.withdrawn IS NULL")
        .bind(message)
        .bind(room)
        .fetch_optional(tx.connection())
        .await?
        .ok_or(chat::NO_MESSAGE)?;
    tx.commit().await?;
    if !heard {
        return Err(chat::NO_FILE);
    }
    if !media_catalog::speech_ready() {
        return Err(meeting_script::DEAF);
    }
    db.said_asked(message).await?;
    wake();
    Ok(Json(json!({"id": room})))
}
