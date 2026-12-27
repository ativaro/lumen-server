//! The transcript of a meeting of Lumen Chat & Meet: switched on and off in the room; each one's own page hands in
//! what it hears, sentence by sentence; this server takes each sentence, recognizes them one after another and keeps
//! them as lines of the chat (migration 350). Busy means later, never gone: the page keeps a sentence until its line
//! stands and hands it in again to a server that has started anew. No sound is kept once it is written. No run, no
//! tool, no model that answers.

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
    collections::{BTreeSet, VecDeque},
    sync::{Mutex, MutexGuard, PoisonError},
    time::Duration,
};
use tokio::sync::{Semaphore, SemaphorePermit};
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
pub(crate) const DEAF: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Die lokale Spracherkennung ist noch nicht eingerichtet.",
);
const UNHEARD: ApiError = ApiError(
    StatusCode::UNPROCESSABLE_ENTITY,
    "Die Aufnahme konnte nicht erkannt werden.",
);

/// What a line says where a sentence could not be written down. The recognizer's own notes in brackets never become
/// lines (`spoken`), so no one can be taken for having said this.
const MISSING: &str = "[Hier fehlt etwas]";

/// Recordings that were taken and wait for the one recognizer, counted in KiB: about 50 minutes of speech in the
/// memory-backed temporary folder. Beyond that the page keeps the sentence and sends it again.
// one line in this process, gone with a restart. Nothing is stored for that: each page holds its sentence,
// with our receipt for it, until the line stands.
const ROOM_KIB: usize = 96 * 1024;
static ROOM: Semaphore = Semaphore::const_new(ROOM_KIB);

/// The sentences of meetings line up here, so that only one of them ever stands before a dictation (`audio_setup::TURN`).
/// A piece of a voice message (`chat_said`) lines up with them, behind those that wait.
pub(crate) static LINE: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());

/// The sentences this process took: those that wait, and those it is done with. A page that asks after one, or sends
/// one again because it could not tell whether it arrived, is answered from here, and it is written once.
struct Desk {
    /// The server ends: nothing more is taken.
    closing: bool,
    taken: VecDeque<Taken>,
}

static DESK: Mutex<Desk> = Mutex::new(Desk {
    closing: false,
    taken: VecDeque::new(),
});

struct Taken {
    sentence: Sentence,
    /// The page's own word for when it began, the same each time it sends this sentence.
    began: Option<i64>,
    /// What the page keeps while it waits.
    receipt: String,
    done: bool,
}

fn desk() -> MutexGuard<'static, Desk> {
    DESK.lock().unwrap_or_else(PoisonError::into_inner)
}

/// What is known here of one sentence of a speaker, found by the page's word or by the time of its receipt.
fn known(meeting: Uuid, identity: &str, began: Option<i64>, said: Option<i64>) -> Option<Value> {
    desk()
        .taken
        .iter()
        .find(|one| {
            one.sentence.meeting == meeting
                && one.sentence.identity == identity
                && (began.is_some() && one.began == began || said == Some(one.sentence.said))
        })
        .map(|one| match one.done {
            true => json!({"line": null}),
            false => json!({"line": null, "waiting": true, "receipt": one.receipt}),
        })
}

/// Notes a sentence; false while this server ends, so that the page hands it to the next one.
fn note(taken: Taken) -> bool {
    let mut desk = desk();
    if desk.closing {
        return false;
    }
    // Only what is done makes room: what waits is owed an answer.
    if desk.taken.len() >= 4096
        && let Some(at) = desk.taken.iter().position(|one| one.done)
    {
        desk.taken.remove(at);
    }
    desk.taken.push_back(taken);
    true
}

/// A sentence that could not be kept is forgotten, so that the page hands it in again.
fn settle(sentence: &Sentence, kept: bool) {
    let mut desk = desk();
    let found = desk.taken.iter().position(|one| {
        one.sentence.meeting == sentence.meeting
            && one.sentence.identity == sentence.identity
            && one.sentence.said == sentence.said
    });
    if let Some(at) = found {
        match kept {
            true => desk.taken[at].done = true,
            false => drop(desk.taken.remove(at)),
        }
    }
}

/// How long a page's answer waits for its line; after that the sentence is on its way and the page goes on.
const PATIENCE: Duration = Duration::from_secs(1);

/// How often a sentence that waits says so to the minutes of an ended meeting (`written!` gives them one minute).
const STILL_HERE: Duration = Duration::from_secs(30);

/// The pauses, in seconds, before a database that did not answer is asked again: what was taken is not dropped for it.
const AGAIN: [u64; 5] = [1, 2, 4, 8, 16];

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
    let (headers, body, _) = chat::input::<Switching>(&db, request).await?;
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

/// Who spoke a sentence that was taken: it is written while they still belong there, however late that is.
struct Hearing<'a> {
    db: &'a Database,
    meeting: Uuid,
    member: Option<Uuid>,
    guest: Option<Uuid>,
}
impl Hearing<'_> {
    /// Whether the meeting is still on; nothing for who has lost the right to speak in it.
    async fn open(&self) -> Result<bool, Failure> {
        if let Some(id) = self.guest
            && self.db.guest_barred(id).await.map_err(|_| Failure::Other)?
        {
            return Err(Failure::Denied);
        }
        // Only an answer takes the right away; a database that gives none does not.
        self.db
            .meeting_speaker(self.meeting, self.member)
            .await
            .map_err(|_| Failure::Other)?
            .ok_or(Failure::Denied)
    }
}
impl Guard for Hearing<'_> {
    async fn check(&self) -> Result<(), Failure> {
        self.open().await.map(|_| ())
    }
}

#[derive(Deserialize)]
pub(crate) struct Aged {
    /// How long ago what is in the recording began.
    #[serde(default)]
    age_ms: i64,
    /// The page's own word for when it began, the same each time it sends this sentence.
    began: Option<i64>,
    /// No recording: the page had a sentence that will not arrive any more, and the transcript says so.
    #[serde(default)]
    lost: bool,
    /// No recording: the page asks after a sentence it was told waits here.
    #[serde(default)]
    ask: bool,
    /// What that answer gave the page to keep.
    receipt: Option<String>,
}

/// What the recognizer heard, without its notes on noise ("[Musik]", "(hustet)").
pub(crate) fn spoken(text: &str) -> String {
    let note = |part: &str| {
        (part.starts_with('[') && part.ends_with(']'))
            || (part.starts_with('(') && part.ends_with(')'))
    };
    let parts: Vec<&str> = text
        .split("\n\n")
        .map(str::trim)
        .filter(|part| !part.is_empty() && !note(part))
        .collect();
    parts.join(" ")
}

/// The time of a line as the database takes it.
fn time(said: i64) -> Result<String, ApiError> {
    Ok(jiff::Timestamp::from_millisecond(said)
        .map_err(|_| UNHEARD)?
        .to_string())
}

/// One sentence that was taken: who said it, when, and its recording until it is written.
#[derive(Clone)]
struct Sentence {
    db: Database,
    meeting: Uuid,
    chat: Uuid,
    member: Option<Uuid>,
    guest: Option<Uuid>,
    /// Who handed it in, as their ticket names them.
    identity: String,
    speaker: String,
    /// When it was said.
    said: i64,
    /// How long the recording is, in milliseconds.
    length: i64,
}

impl Sentence {
    fn hearing(&self) -> Hearing<'_> {
        Hearing {
            db: &self.db,
            meeting: self.meeting,
            member: self.member,
            guest: self.guest,
        }
    }

    /// Waits for the recognizer and writes what it heard; a recognition that fails twice leaves a line that says so.
    /// Answers the line, and whether its caption told the room that the transcript does not lag.
    async fn write(
        self,
        folder: tempfile::TempDir,
        room: SemaphorePermit<'static>,
    ) -> Result<(Option<i64>, bool), ApiError> {
        let words = {
            let _line = LINE.lock().await;
            let _turn = audio_setup::TURN.lock().await;
            // The recording is at most 30 s (`recording`); the recognizer counts in windows of that length and may
            // stamp a sentence past the end of a short one.
            let bounds = || Recognition {
                seconds: 90,
                timeout: 60,
                timestamps: false,
            };
            let hearing = self.hearing();
            match recognize(folder.path(), "auto", &hearing, bounds()).await {
                Ok(heard) => Ok(heard),
                Err(Failure::Denied) => Err(Failure::Denied),
                Err(_) => {
                    self.reached().await;
                    recognize(folder.path(), "auto", &hearing, bounds()).await
                }
            }
        };
        drop((folder, room));
        match words {
            Ok(heard) => match spoken(&heard) {
                words if words.is_empty() => {
                    self.db
                        .meeting_ungap(self.meeting, &self.speaker, &time(self.said)?)
                        .await?;
                    Ok((None, false))
                }
                words => {
                    let words: String = words.chars().take(4000).collect();
                    self.kept(&words).await
                }
            },
            Err(Failure::Denied) => Ok((None, false)),
            Err(_) => {
                eprintln!("lumen-backend warning: a sentence of a meeting could not be recognized");
                self.kept(MISSING).await
            }
        }
    }

    /// Returns once the database answers about the speaker again, or after the last pause.
    async fn reached(&self) {
        for pause in AGAIN {
            if !matches!(self.hearing().open().await, Err(Failure::Other)) {
                return;
            }
            tokio::time::sleep(Duration::from_secs(pause)).await;
        }
    }

    /// `line`, tried again while it fails: the page was told that the sentence is taken.
    async fn kept(&self, words: &str) -> Result<(Option<i64>, bool), ApiError> {
        for pause in AGAIN {
            if let Ok((number, current)) = self.line(words).await {
                return Ok((Some(number), current));
            }
            tokio::time::sleep(Duration::from_secs(pause)).await;
        }
        let last = self.line(words).await;
        if last.is_err() {
            eprintln!("lumen-backend warning: a sentence of a meeting could not be kept");
        }
        last.map(|(number, current)| (Some(number), current))
    }

    /// The line in the chat; `false` where the speaker's note of a gap stands for it: one note for one gap, nothing
    /// more until they have a sentence again.
    async fn entered(&self, words: &str) -> Result<(i64, bool), ApiError> {
        if words == MISSING
            && let Some(number) = self.db.meeting_gap(self.meeting, &self.speaker).await?
        {
            return Ok((number, false));
        }
        let number = self
            .db
            .meeting_line(
                self.meeting,
                self.chat,
                self.member,
                &self.speaker,
                &time(self.said)?,
                words,
            )
            .await?;
        Ok((number, true))
    }

    /// The line of the chat, and its caption for everyone in a room that is still there. `true`: the caption said
    /// that the transcript does not lag.
    async fn line(&self, words: &str) -> Result<(i64, bool), ApiError> {
        let (number, new) = self.entered(words).await?;
        if new && let (Ok(true), Some(live)) = (self.hearing().open().await, livekit::load()) {
            let mut line = json!({"number": number, "from": self.speaker, "words": words});
            // While more sentences wait, the page says how far behind the transcript is.
            let waits = ROOM.available_permits() < ROOM_KIB;
            if waits {
                let since = jiff::Timestamp::now().as_millisecond() - self.said - self.length;
                line["late"] = json!(since.max(0) / 1000);
            }
            self.tell(&live, "line", line).await;
            return Ok((number, !waits));
        }
        Ok((number, false))
    }

    /// A small data message of the room, from the server alone.
    async fn tell(&self, live: &livekit::LiveKit, topic: &str, message: Value) {
        let data = json!({"data": STANDARD.encode(message.to_string()), "kind": "RELIABLE", "topic": topic});
        if live.call("SendData", self.meeting, data).await.is_err() {
            eprintln!("lumen-backend warning: a caption did not reach its meeting");
        }
    }

    /// „The transcript lags“ clears where nothing of this meeting waits any more and the last piece did not say so
    /// itself: it had no words, say. Asked only once a piece is done with, its caption sent before.
    async fn caught_up(&self) {
        let waits = desk()
            .taken
            .iter()
            .any(|one| !one.done && one.sentence.meeting == self.meeting);
        if !waits
            && matches!(
                self.db.meeting_speaker(self.meeting, None).await,
                Ok(Some(true))
            )
            && let Some(live) = livekit::load()
        {
            self.tell(&live, "caught-up", json!({})).await;
        }
    }

    /// Runs `write` to its end, and holds back the minutes of an ended meeting while it takes.
    async fn written(
        self,
        folder: tempfile::TempDir,
        room: SemaphorePermit<'static>,
    ) -> Result<Option<i64>, ApiError> {
        let (db, meeting) = (self.db.clone(), self.meeting);
        let taken = self.clone();
        let work = self.write(folder, room);
        tokio::pin!(work);
        // The first tick comes at once: an ended meeting's minutes wait from the moment a sentence is here again.
        let mut still = tokio::time::interval(STILL_HERE);
        let done = loop {
            tokio::select! {
                done = &mut work => break done,
                _ = still.tick() => {}
            }
            if db.meeting_unwritten(meeting).await.is_err() {
                eprintln!("lumen-backend warning: the minutes of a meeting were not held back");
            }
        };
        settle(&taken, done.is_ok());
        if !matches!(done, Ok((_, true))) {
            taken.caught_up().await;
        }
        if db.meeting_unwritten(meeting).await.is_err() {
            eprintln!("lumen-backend warning: the minutes of a meeting were not held back");
        }
        done.map(|(line, _)| line)
    }
}

/// The server ends (an update, say): what still waits leaves its note where it was said. A page that still holds the
/// sound hands it to the next server, and the words take the note's place.
pub async fn closing() {
    let waiting: Vec<Sentence> = {
        let mut desk = desk();
        desk.closing = true;
        let waiting = desk.taken.iter().filter(|one| !one.done);
        waiting.map(|one| one.sentence.clone()).collect()
    };
    // The newest first: a speaker's one note then stands at the last sentence that is missing, and an earlier one that
    // still gets written does not take it away.
    for sentence in waiting.into_iter().rev() {
        if sentence.hearing().open().await.is_err() {
            continue;
        }
        // Its words may stand already, with only the caption still under way: then nothing is missing.
        if let Ok(said) = time(sentence.said)
            && matches!(
                sentence
                    .db
                    .meeting_written(sentence.meeting, &sentence.speaker, sentence.member, &said)
                    .await,
                Ok(true)
            )
        {
            continue;
        }
        if sentence.entered(MISSING).await.is_err()
            || sentence
                .db
                .meeting_unwritten(sentence.meeting)
                .await
                .is_err()
        {
            eprintln!("lumen-backend warning: a waiting sentence of a meeting left no note");
        }
    }
}

/// The server has started: minutes of a meeting with a gap wait their minute from now (`meetings_resumed`). Not before
/// Lumen has opened after an update: the worker, which waits until then, does this before its first tick.
pub async fn resumed(db: &Database) {
    if !crate::server_updates::maintenance() && db.meetings_resumed().await.is_err() {
        eprintln!("lumen-backend warning: the minutes of a meeting were not held back");
    }
}

/// What someone in the meeting just said, as WAV of at most 30 seconds. The ticket of their entrance says who they
/// are, so members and guests hand in alike and nobody speaks as another. Once taken, it is written however long the
/// recognizer takes; a full line says „later“ (429) and the page sends it again. While it waits, the answer gives the
/// page a receipt: with it the page asks after the sentence, and hands it in again where the server has started anew.
pub(crate) async fn speech(
    State(db): State<Database>,
    Path(meeting): Path<Uuid>,
    Query(query): Query<Aged>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let by_age = jiff::Timestamp::now().as_millisecond() - query.age_ms.clamp(0, 6 * 3_600_000);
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
    let chat_guest = identity
        .strip_prefix("guest:")
        .and_then(|id| id.parse::<Uuid>().ok());
    if let Some(id) = chat_guest
        && db.guest_barred(id).await?
    {
        return Err(STRANGER);
    }
    // This server's own word that it took the sentence before, perhaps before it started anew.
    let before = query
        .receipt
        .as_deref()
        .and_then(|receipt| live.receipted(receipt, meeting, &identity));
    let kept_time = before.as_ref().map(|(said, _)| *said);
    let here = || known(meeting, &identity, query.began, kept_time);
    if let Some(answer) = here() {
        // The note that it is missing changes nothing about one that is here.
        return Ok(Json(match query.lost {
            true => json!({"line": null}),
            false => answer,
        }));
    }
    let mut speaker: String = name.chars().take(180).collect();
    if guest {
        speaker.push_str(" (Gast)");
    }
    if let Some(said) = kept_time
        && db
            .meeting_written(meeting, &speaker, member, &time(said)?)
            .await?
    {
        return Ok(Json(json!({"line": null})));
    }
    // Neither here nor written: this server never had it, or has forgotten it.
    if query.ask {
        return Ok(Json(json!({"line": null, "again": true})));
    }
    // The note that something is missing holds no words, so a member may still leave it an hour after the end.
    let (chat, open) = db
        .meeting_hearing(
            meeting,
            member,
            if query.lost { 60 } else { 1 },
            before.is_some(),
        )
        .await?
        .ok_or(OFF_NOW)?;
    let sentence = Sentence {
        db: db.clone(),
        meeting,
        chat,
        member,
        guest: chat_guest,
        identity: identity.clone(),
        speaker,
        said: kept_time.unwrap_or(by_age),
        length: 0,
    };
    if query.lost {
        let (number, current) = sentence.line(MISSING).await?;
        if !current {
            sentence.caught_up().await;
        }
        // Noted only once the line is there: a page that sends it again after an error is heard.
        note(Taken {
            sentence,
            began: query.began,
            receipt: String::new(),
            done: true,
        });
        return Ok(Json(json!({"line": number})));
    }
    // Only who is in the room speaks there; a meeting that just ended has no room left to ask, and what was taken
    // once was said there.
    if open && before.is_none() {
        live.call("GetParticipant", meeting, json!({"identity": identity}))
            .await?;
    }
    if !media_catalog::speech_ready() {
        return Err(DEAF);
    }
    let hand = Hand::take(meeting, &identity).ok_or(BEHIND)?;
    if let Some(answer) = here() {
        return Ok(Json(answer));
    }
    let folder = audio_setup::recording(
        request,
        30,
        "Ein Stück Sprache darf höchstens 30 Sekunden dauern.",
    )
    .await?;
    let sound = tokio::fs::read(folder.path().join("audio.wav"))
        .await
        .map_err(|_| UNHEARD)?;
    let mark = livekit::mark(&sound);
    // A receipt stands for the very recording it was given for.
    if before.is_some_and(|(_, kept)| kept != mark) {
        return Err(UNHEARD);
    }
    // A place only for what is here: a slow upload, which may take half a minute, holds none.
    let room = ROOM
        .try_acquire_many(u32::try_from(sound.len() / 1024 + 1).map_err(|_| UNHEARD)?)
        .map_err(|_| BEHIND)?;
    // 16 kHz mono of 16 bits: 32 bytes a millisecond.
    let sentence = Sentence {
        length: i64::try_from(sound.len() / 32).unwrap_or(0),
        ..sentence
    };
    drop(sound);
    let receipt = live.receipt(meeting, &identity, sentence.said, &mark);
    if !note(Taken {
        sentence: sentence.clone(),
        began: query.began,
        receipt: receipt.clone(),
        done: false,
    }) {
        return Err(BEHIND);
    }
    // Its own task: the sentence is written whether or not anyone still waits for the answer.
    let writing = tokio::spawn(sentence.written(folder, room));
    drop(hand);
    match tokio::time::timeout(PATIENCE, writing).await {
        Ok(done) => Ok(Json(json!({"line": done.map_err(|_| UNHEARD)??}))),
        Err(_) => Ok(Json(
            json!({"line": null, "waiting": true, "receipt": receipt}),
        )),
    }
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
