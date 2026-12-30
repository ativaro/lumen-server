//! The recording of a meeting. The page of who records makes it (`web/src/meeting-record.ts`) and hands it in piece by
//! piece; this server keeps the pieces in a folder of its own, and when the recording is over, or no piece has come for
//! a while (the browser is gone), puts them into one file that says its length and can be wound, lays it into the
//! Drive of who recorded and sends it into the chat of the meeting as her file message. No table, no run, no model.
//! Everyone in the room sees who records: an attribute of that participant, which only this server can set.

use crate::{
    access::Database,
    api::{ApiError, invalid},
    chat,
    chat_meetings::{OFF, SILENT, seen},
    file_upload::{self, Owner},
    livekit::{self, LiveKit, Missed},
    notification_delivery::{self as delivery, Notice},
    taskexec_engine::{Failure, Guard},
};
use axum::{
    Json,
    extract::{Path, Query, Request, State},
    http::{Method, StatusCode},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sqlx::types::Json as SqlJson;
use std::{
    collections::{HashMap, HashSet},
    path::PathBuf,
    process::Stdio,
    time::{Duration, Instant, SystemTime},
};
use tokio::sync::{Notify, oneshot};
use uuid::Uuid;

/// The most one piece holds, as for a piece of an upload into Drive.
const CHUNK: usize = 4 * 1024 * 1024;
/// A page hands in a piece every two seconds; after this long without one it is taken to be gone.
const GONE_AFTER: Duration = Duration::from_secs(60);
/// What could not be filed (the Drive is full, say) is tried again after this long.
const AGAIN_AFTER: Duration = Duration::from_secs(600);
/// A browser hands in the head of the file before any picture, about a KiB: that much alone is no recording.
const HEAD: u64 = 4096;
/// Wakes the one who files recordings as soon as one is finished.
static FINISHED: Notify = Notify::const_new();

const UNKNOWN: ApiError = ApiError(StatusCode::NOT_FOUND, "Diese Aufnahme gibt es nicht.");
const OVER: ApiError = ApiError(StatusCode::GONE, "Diese Aufnahme ist schon beendet.");
const OUTSIDE: ApiError = ApiError(StatusCode::CONFLICT, "Du bist nicht in dieser Besprechung.");
const UNSAVED: ApiError = ApiError(
    StatusCode::SERVICE_UNAVAILABLE,
    "Zwischenspeicher ist nicht verfügbar. Bitte erneut versuchen.",
);
const OFFSET: ApiError = ApiError(StatusCode::CONFLICT, "Übertragungsstand neu abfragen.");

/// What is known of a recording besides its bytes; lies beside them as `meta.json`.
#[derive(Clone, Serialize, Deserialize)]
struct Recording {
    user: Uuid,
    meeting: Uuid,
    chat: Uuid,
    name: String,
    /// The type the browser records in, with its codecs.
    kind: String,
    over: bool,
    #[serde(default)]
    recovered: bool,
}

fn root() -> Result<PathBuf, ApiError> {
    let data = std::env::var_os("LUMEN_DATA").unwrap_or_else(|| ".runtime/data".into());
    Ok(std::path::absolute(data)
        .map_err(|_| UNSAVED)?
        .join("meeting-recordings"))
}

/// The folder of one recording: `meta.json`, the bytes under the recording's own id, and what is made of them.
fn folder(id: Uuid) -> Result<PathBuf, ApiError> {
    Ok(root()?.join(id.to_string()))
}

fn load(id: Uuid) -> Option<Recording> {
    serde_json::from_slice(&std::fs::read(folder(id).ok()?.join("meta.json")).ok()?).ok()
}

fn save(id: Uuid, recording: &Recording) -> Result<(), ApiError> {
    let folder = folder(id)?;
    let text = serde_json::to_vec(recording).map_err(|_| UNSAVED)?;
    std::fs::create_dir_all(&folder)
        .and_then(|()| std::fs::write(folder.join("meta.new"), text))
        .and_then(|()| std::fs::rename(folder.join("meta.new"), folder.join("meta.json")))
        .map_err(|_| UNSAVED)
}

fn all() -> Vec<(Uuid, Recording)> {
    let Ok(entries) = root().and_then(|root| std::fs::read_dir(root).map_err(|_| UNSAVED)) else {
        return Vec::new();
    };
    entries
        .filter_map(|entry| entry.ok()?.file_name().to_str()?.parse().ok())
        .filter_map(|id| Some((id, load(id)?)))
        .collect()
}

/// Whether the page of an unfinished recording is still there: a piece, or its start, came a moment ago.
fn live(id: Uuid, folder: &std::path::Path) -> bool {
    let bytes = folder.join(id.to_string());
    let last = if bytes.exists() {
        bytes
    } else {
        folder.join("meta.json")
    };
    still(&last).is_none_or(|quiet| quiet < GONE_AFTER)
}

/// The recordings pages are still handing in: a restart would cut them off (`update-probe active`).
pub(crate) fn running() -> usize {
    all()
        .into_iter()
        .filter(|(id, one)| !one.over && folder(*id).is_ok_and(|folder| live(*id, &folder)))
        .count()
}

/// The meetings somebody records right now: said at the door, before a microphone opens.
pub(crate) fn taping() -> HashSet<Uuid> {
    let running = all().into_iter().filter(|(_, one)| !one.over);
    running.map(|(_, one)| one.meeting).collect()
}

/// The members' lists of meetings learn that a recording began or ended.
async fn changed(db: &Database, meeting: Uuid) {
    if db.meeting_changed(meeting).await.is_err() {
        eprintln!("lumen-backend warning: a list of meetings may not say that one is recorded");
    }
}

/// The room's word about one participant: whether a recording of theirs is running.
async fn tell(live: &LiveKit, meeting: Uuid, user: Uuid) -> Result<(), Missed> {
    let on = all()
        .iter()
        .any(|(_, one)| !one.over && one.meeting == meeting && one.user == user);
    let attributes = json!({"recording": if on { "1" } else { "" }});
    live.call(
        "UpdateParticipant",
        meeting,
        json!({"identity": user.to_string(), "attributes": attributes}),
    )
    .await
}

/// The caller's own recording of this meeting.
fn mine(id: Uuid, meeting: Uuid, user: Uuid) -> Result<Recording, ApiError> {
    load(id)
        .filter(|one| one.user == user && one.meeting == meeting)
        .ok_or(UNKNOWN)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Starting {
    /// What the file is called, as the page words it, ending as its type does.
    name: String,
    kind: String,
}

/// Begins a recording and shows it to the room; only then does the page record. The same again (after a connection
/// that broke) shows it once more. Only a member who is in the room records.
pub async fn start(
    State(db): State<Database>,
    Path((meeting, id)): Path<(Uuid, Uuid)>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, body, _) = chat::input::<Starting>(&db, request).await?;
    let mut tx = chat::begin(&db, &headers, Method::POST).await?;
    let live = livekit::load().ok_or(OFF)?;
    let user = tx.session.id;
    let fresh = if folder(id)?.join("meta.json").exists() {
        if mine(id, meeting, user)?.over {
            return Err(OVER);
        }
        None
    } else {
        if !(body.kind.starts_with("video/mp4") || body.kind.starts_with("video/webm"))
            || body.kind.len() > 100
        {
            return Err(invalid());
        }
        let (chat, _, _) = seen(&mut tx, meeting).await?;
        tx.upload_quota(&Owner(user, None), 1, file_upload::quota()?)
            .await?;
        Some(Recording {
            user,
            meeting,
            chat,
            name: file_upload::filename(&body.name)?,
            kind: body.kind,
            over: false,
            recovered: false,
        })
    };
    tx.commit().await?;
    if let Some(recording) = &fresh {
        save(id, recording)?;
    }
    let began = fresh.is_some();
    if let Err(missed) = tell(&live, meeting, user).await {
        if fresh.is_some() {
            let _ = std::fs::remove_dir_all(folder(id)?);
        }
        return Err(match missed {
            Missed::NotThere => OUTSIDE,
            Missed::Unreachable => SILENT,
        });
    }
    if began {
        changed(&db, meeting).await;
    }
    Ok(Json(json!({"id": id})))
}

#[derive(Deserialize)]
pub struct At {
    offset: u64,
}

/// The next piece. It is taken after the meeting has ended too: the last one comes then.
pub async fn part(
    State(db): State<Database>,
    Path((meeting, id)): Path<(Uuid, Uuid)>,
    Query(At { offset }): Query<At>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let headers = request.headers().clone();
    let tx = chat::begin(&db, &headers, Method::PUT).await?;
    let user = tx.session.id;
    tx.commit().await?;
    if mine(id, meeting, user)?.over {
        return Err(OVER);
    }
    let _arriving = db.arriving_upload().await?;
    let data = tokio::time::timeout(
        Duration::from_secs(60),
        axum::body::to_bytes(request.into_body(), CHUNK),
    )
    .await
    .map_err(|_| UNSAVED)?
    .map_err(|_| {
        ApiError(
            StatusCode::PAYLOAD_TOO_LARGE,
            "Übertragungsabschnitt zu groß.",
        )
    })?;
    let _slot = db.upload_slot().await?;
    let folder = folder(id)?;
    let held = std::fs::metadata(folder.join(id.to_string())).map_or(0, |file| file.len());
    let end = offset.checked_add(data.len() as u64).ok_or(OFFSET)?;
    // Sent again because the answer was lost.
    if end <= held {
        return Ok(Json(json!({"offset": held})));
    }
    if offset != held || data.is_empty() {
        return Err(OFFSET);
    }
    let directory = rustix::fs::open(
        &folder,
        rustix::fs::OFlags::RDONLY
            | rustix::fs::OFlags::DIRECTORY
            | rustix::fs::OFlags::NOFOLLOW
            | rustix::fs::OFlags::CLOEXEC,
        rustix::fs::Mode::empty(),
    )
    .map_err(|_| UNSAVED)?;
    // The person's room in Drive and the reserve on the disk, as for an upload.
    let mut tx = chat::begin(&db, &headers, Method::PUT).await?;
    tx.upload_quota(&Owner(user, None), end, file_upload::quota()?)
        .await?;
    crate::drive_upload::check_staging(&mut tx, &directory, data.len() as u64).await?;
    tokio::task::spawn_blocking(move || {
        crate::drive_upload::write_chunk(directory, id, offset, &data)
    })
    .await
    .map_err(|_| UNSAVED)??;
    tx.commit().await?;
    Ok(Json(json!({"offset": end})))
}

/// The page is done. The file is put together and sent by `run`. The page asks again until it lies in the chat
/// (`state`): `saving` meanwhile, `waits` where it could not be filed yet (her Drive is full, say) and is safe here,
/// `chat` once it is sent, `none` where nothing was sent (too short to keep, or the chat is not hers any more).
pub async fn finish(
    State(db): State<Database>,
    Path((meeting, id)): Path<(Uuid, Uuid)>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let mut tx = chat::begin(&db, request.headers(), Method::POST).await?;
    let user = tx.session.id;
    let state = |state: &str| Ok(Json(json!({"id": id, "state": state})));
    // Filed already: nothing is left to do.
    if !folder(id)?.join("meta.json").exists() {
        let sent: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM chat_messages m JOIN chat_meetings c ON c.chat_id=m.chat_id WHERE c.id=$1 AND m.sender_id=lumen_uid() AND m.client_key=$2)")
            .bind(meeting)
            .bind(id)
            .fetch_one(tx.connection())
            .await?;
        tx.commit().await?;
        return state(if sent { "chat" } else { "none" });
    }
    tx.commit().await?;
    let mut recording = mine(id, meeting, user)?;
    if !recording.over {
        recording.over = true;
        save(id, &recording)?;
        if let Some(live) = livekit::load() {
            // Whoever has left the room shows nothing any more.
            let _ = tell(&live, meeting, user).await;
        }
        changed(&db, meeting).await;
        FINISHED.notify_one();
    }
    // One set aside is dated ahead (`pass`).
    let meta = folder(id)?.join("meta.json");
    let waits = meta
        .metadata()
        .and_then(|file| file.modified())
        .is_ok_and(|at| at > SystemTime::now() + Duration::from_secs(60));
    state(if waits { "waits" } else { "saving" })
}

/// How long nothing has happened to a file; nothing for one that is set aside until later.
fn still(path: &std::path::Path) -> Option<Duration> {
    SystemTime::now()
        .duration_since(path.metadata().ok()?.modified().ok()?)
        .ok()
}

/// Files what is over: finished by its page, or with no piece for a while.
// one after another; side by side once a long one is felt to hold up the next.
async fn pass(db: &Database) {
    for (id, mut recording) in all() {
        // Before Lumen has opened after an update nothing is filed: a way back would lose it.
        crate::server_updates::opened().await;
        let Ok(folder) = folder(id) else { continue };
        let meta = folder.join("meta.json");
        if recording.over {
            if still(&meta).is_none() {
                continue;
            }
        } else {
            if live(id, &folder) {
                continue;
            }
            recording.over = true;
            if save(id, &recording).is_err() {
                continue;
            }
            if let Some(live) = livekit::load() {
                let _ = tell(&live, recording.meeting, recording.user).await;
            }
            changed(db, recording.meeting).await;
        }
        if let Err(error) = file(db, id, &recording).await {
            eprintln!(
                "lumen-backend warning: a recording of a meeting could not be filed yet: {}",
                error.1
            );
            // Only her own full Drive is hers to clear; the rest is for who runs the server.
            if error.0 == StatusCode::PAYLOAD_TOO_LARGE
                && let Err(error) = waits(db, id, &recording).await
            {
                eprintln!(
                    "lumen-backend warning: nobody was told that a recording waits: {}",
                    error.1
                );
            }
            let later = std::fs::File::options().write(true).open(&meta);
            let _ = later.and_then(|file| file.set_modified(SystemTime::now() + AGAIN_AFTER));
        }
    }
}

fn waiting(id: Uuid) -> String {
    format!("meeting-recording:{id}")
}

/// Tells who recorded that it waits for room in her Drive. The same Mitteilung again changes nothing, so it is said
/// once however often the filing is tried.
async fn waits(db: &Database, id: Uuid, recording: &Recording) -> Result<(), ApiError> {
    let mut tx = db.mcp_actor(recording.user).await?;
    let prefs = delivery::settings(&mut tx).await?;
    let body = format!(
        "„{}“ kommt von selbst in den Chat, sobald Platz ist. Lösche dafür Dateien im Drive und leere den Papierkorb.",
        recording.name
    );
    let notice = Notice {
        task_id: None,
        title: "Aufnahme wartet: Dein Drive ist voll",
        body: &body,
        kind: "problem",
        key: &waiting(id),
        // It names no thing: the web leads to Drive by the key, as for a Server update.
        origin: json!({}),
        attention: true,
        proactive: false,
        visible: jiff::Timestamp::now(),
    };
    delivery::publish(&mut tx, notice, &prefs).await?;
    tx.commit().await?;
    Ok(())
}

/// It is filed: a Mitteilung that said it waits is done with.
async fn settle(db: &Database, id: Uuid, user: Uuid) -> Result<(), ApiError> {
    let mut tx = db.mcp_actor(user).await?;
    let said: Option<i64> = sqlx::query_scalar("UPDATE notifications SET read=true,resolved=true,push_pending=false WHERE user_id=lumen_uid() AND source_key=$1 AND NOT resolved RETURNING id")
        .bind(waiting(id))
        .fetch_optional(tx.connection())
        .await?;
    if let Some(notice) = said {
        crate::events::account(&mut tx, "notification.changed", json!({"id": notice})).await?;
    }
    tx.commit().await?;
    Ok(())
}

/// Nobody withdraws the right to tidy up one's own recording.
struct Unasked;
impl Guard for Unasked {
    async fn check(&self) -> Result<(), Failure> {
        Ok(())
    }
}

/// A browser's recording names no length and cannot be wound; rewritten by FFmpeg, behind `isolate` with only its own
/// folder, it does both. Picture stays as it is, and so does sound that plays everywhere (AAC in MP4).
async fn rewrite(
    folder: &std::path::Path,
    bytes: &std::path::Path,
    kind: &str,
) -> Result<(), ApiError> {
    let binary = std::env::var_os("LUMEN_FFMPEG_BIN").unwrap_or_else(|| "/usr/bin/ffmpeg".into());
    let binary = std::fs::canonicalize(binary).map_err(|_| UNSAVED)?;
    let path = |path: &std::path::Path| path.to_str().map(str::to_owned).ok_or(UNSAVED);
    let (root, program, made) = (path(folder)?, path(&binary)?, path(&folder.join("making"))?);
    let mp4 = kind.starts_with("video/mp4");
    let mut argv = vec![
        program.clone(),
        "-nostdin".into(),
        "-hide_banner".into(),
        "-loglevel".into(),
        "error".into(),
        "-y".into(),
        "-i".into(),
        path(bytes)?,
        "-c".into(),
        "copy".into(),
    ];
    if mp4 && !kind.contains("mp4a") {
        argv.extend(["-c:a", "aac", "-b:a", "128k"].map(String::from));
    }
    if mp4 {
        argv.extend(["-movflags", "+faststart", "-f", "mp4"].map(String::from));
    } else {
        argv.extend(["-f", "webm"].map(String::from));
    }
    argv.push(made);
    let started = Instant::now();
    crate::taskexec_audio::engine(
        json!({"root": root, "binary": program, "argv": argv, "env": {"HOME": root, "LANG": "C.UTF-8"},
            "parent": std::process::id(), "chdir": true,
            "limits": {"memory": 2u64 << 30, "file": 1u64 << 34, "cpu": 3600}}),
        Stdio::null(),
        &Unasked,
        || (started.elapsed() > Duration::from_secs(3600)).then_some("Zeitlimit erreicht."),
        "Die Aufnahme konnte nicht umgeschrieben werden.",
    )
    .await
    .map_err(|_| UNSAVED)
}

/// One finished recording into the Drive of who recorded, and from there into the chat. Everything here may be done
/// again after a failure or a restart: the same file, the same message.
async fn file(db: &Database, id: Uuid, recording: &Recording) -> Result<(), ApiError> {
    let folder = folder(id)?;
    let bytes = folder.join(id.to_string());
    if std::fs::metadata(&bytes).map_or(0, |file| file.len()) > HEAD {
        let whole = folder.join("whole");
        if !whole.exists() {
            // One that FFmpeg cannot read is filed as it came: better than none. The pieces themselves stay until all
            // is done, so that a filing that fails (the Drive is full, say) finds them again.
            match rewrite(&folder, &bytes, &recording.kind).await {
                Ok(()) => std::fs::rename(folder.join("making"), &whole),
                Err(error) => {
                    eprintln!(
                        "lumen-backend warning: a recording of a meeting is filed as it came: {}",
                        error.1
                    );
                    std::fs::hard_link(&bytes, &whole)
                }
            }
            .map_err(|_| UNSAVED)?;
        }
        let mime = recording.kind.split(';').next().unwrap_or_default();
        let publish = async |name: String| {
            let source = std::fs::File::open(&whole).map_err(|_| UNSAVED)?;
            let tx = db.mcp_actor(recording.user).await?;
            file_upload::recording(db, tx, name, mime.into(), source, id, false).await
        };
        let saved = match publish(recording.name.clone()).await {
            // A file of that name lies there already.
            Err(ApiError(StatusCode::CONFLICT, _)) => {
                publish(format!(
                    "{} {}",
                    &id.simple().to_string()[..6],
                    recording.name
                ))
                .await?
            }
            saved => saved?,
        };
        let stored = saved["id"].as_str().and_then(|v| v.parse().ok());
        // A restored recording may have been sent after the dump. It remains
        // a private Drive file until the owner chooses to share it.
        if !recording.recovered {
            send(db, id, recording, stored.ok_or(UNSAVED)?).await?;
        }
        settle(db, id, recording.user).await?;
    }
    let _hold = crate::storage_hold::deletion().ok_or(UNSAVED)?;
    std::fs::remove_dir_all(&folder).map_err(|_| UNSAVED)
}

/// An ordinary file message of who recorded. Who has left the chat meanwhile keeps the file in Drive.
async fn send(
    db: &Database,
    id: Uuid,
    recording: &Recording,
    stored: Uuid,
) -> Result<(), ApiError> {
    let chat = recording.chat;
    let mut tx = db.mcp_actor(recording.user).await?;
    let known = chat::names(&mut tx).await?;
    chat::lock(&mut tx, &chat.to_string()).await?;
    match chat::room(&mut tx, chat).await {
        Err(ApiError(StatusCode::NOT_FOUND, _)) => return Ok(()),
        member => member?,
    };
    let sent: bool = sqlx::query_scalar(
        "SELECT EXISTS(SELECT 1 FROM chat_messages WHERE chat_id=$1 AND sender_id=lumen_uid() AND client_key=$2)",
    )
    .bind(chat)
    .bind(id)
    .fetch_one(tx.connection())
    .await?;
    if sent {
        return Ok(());
    }
    let draft = chat::Draft {
        text: String::new(),
        reply_to: None,
        in_thread: false,
        key: id,
        file: Some(SqlJson(chat::own_file(&mut tx, stored, true).await?.0)),
        voice: None,
        said: None,
        links: Vec::new(),
        lend: Vec::new(),
        write: Vec::new(),
        forwarded: None,
        since: HashMap::new(),
    };
    chat::store(&mut tx, chat, draft, &[], &known, None).await?;
    tx.commit().await?;
    Ok(())
}

/// The API owns this task. What a restart cut off is filed by the next one.
pub async fn run(db: Database, mut stopped: oneshot::Receiver<()>) {
    loop {
        tokio::select! { _ = &mut stopped => break, () = pass(&db) => {} }
        tokio::select! {
            _ = &mut stopped => break,
            () = FINISHED.notified() => {}
            () = tokio::time::sleep(Duration::from_secs(10)) => {}
        }
    }
}
