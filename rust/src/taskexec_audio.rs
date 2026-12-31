//! taskexec: local speech recognition and synthesis of a task. The pinned engines run as
//! isolated children without network behind the shared Landlock/seccomp launcher (`isolate`).
//! This body owns everything around them: their arguments and budgets, consent, the
//! synthesis slot, private scratch, format limits, deadlines and the result.
use crate::{
    access::Database,
    file_upload::Owner,
    media_catalog,
    taskexec_engine::{Failure, Guard},
};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{
    path::{Path, PathBuf},
    process::Stdio,
    sync::atomic::{AtomicU64, Ordering},
    time::{Duration, Instant},
};
use uuid::Uuid;

fn shown(text: &str) -> Failure {
    Failure::Shown(text.to_owned())
}
fn other<E>(_: E) -> Failure {
    Failure::Other
}

/// A private job directory that disappears with the run.
pub(crate) struct Scratch(PathBuf);
impl Scratch {
    pub(crate) fn path(&self) -> &Path {
        &self.0
    }
}
impl Drop for Scratch {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

pub(crate) fn scratch(kind: &str, task: Uuid) -> Result<Scratch, Failure> {
    use std::os::unix::fs::DirBuilderExt;
    let root = std::path::absolute(media_catalog::jobs(kind)).map_err(other)?;
    let mut private = std::fs::DirBuilder::new();
    private.mode(0o700);
    if !root.is_dir() {
        std::fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(&root)
            .map_err(other)?;
    }
    let path = root.join(format!("{task}-{}", Uuid::new_v4().simple()));
    private.create(&path).map_err(other)?;
    Ok(Scratch(path))
}

/// The scratch folders of a task's runs.
fn folders(kind: &str, task: Uuid) -> Vec<PathBuf> {
    let Ok(entries) = std::fs::read_dir(media_catalog::jobs(kind)) else {
        return vec![];
    };
    entries
        .flatten()
        .filter(|entry| {
            entry
                .file_name()
                .to_str()
                .is_some_and(|name| name.starts_with(&format!("{task}-")))
                && entry.file_type().is_ok_and(|kind| kind.is_dir())
        })
        .map(|entry| entry.path())
        .collect()
}

/// Scratch a crashed run left behind; the clock already committed the task's recovery.
pub(crate) fn cleanup(kind: &str, task: Uuid) {
    for folder in folders(kind, task) {
        let _ = std::fs::remove_dir_all(folder);
    }
}

/// How many parts the running speech task has, and how many of them are ready to be heard.
pub(crate) fn parts(task: Uuid) -> (usize, usize) {
    let Some(folder) = folders("voice-jobs", task).pop() else {
        return (0, 0);
    };
    let total = std::fs::read_to_string(folder.join("parts"))
        .ok()
        .and_then(|text| text.parse().ok())
        .unwrap_or(0);
    let ready = (1..=total)
        .take_while(|part| folder.join(format!("part-{part}.wav")).is_file())
        .count();
    (total, ready)
}

/// One ready part of the running speech task as mono 24 kHz WAV.
pub(crate) async fn part(task: Uuid, part: usize) -> Option<Vec<u8>> {
    let folder = folders("voice-jobs", task).pop()?;
    tokio::fs::read(folder.join(format!("part-{part}.wav")))
        .await
        .ok()
}

pub(crate) fn digest(path: &Path) -> Result<String, Failure> {
    use std::io::Read;
    let mut file = std::fs::File::open(path).map_err(other)?;
    let mut hash = Sha256::new();
    let mut buffer = vec![0; 1024 * 1024];
    loop {
        let read = file.read(&mut buffer).map_err(other)?;
        if read == 0 {
            break;
        }
        hash.update(&buffer[..read]);
    }
    Ok(hash
        .finalize()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect())
}

/// Whether `path` has the pinned digest. A file is hashed once per process and again only after it
/// changed: a write or a replacement changes its inode, size or one of its times.
fn has_digest(path: &Path, expected: &'static str) -> Result<bool, Failure> {
    use std::collections::BTreeMap;
    use std::os::unix::fs::MetadataExt;
    use std::sync::{Arc, Mutex};
    type Seen = (&'static str, [u64; 3], [i64; 4]);
    type Entry = Arc<Mutex<Option<Seen>>>;
    static PROVEN: Mutex<BTreeMap<PathBuf, Entry>> = Mutex::new(BTreeMap::new());
    // Concurrent runs share the first check of this file. Other models can be checked independently.
    let entry = PROVEN
        .lock()
        .map_err(other)?
        .entry(path.to_owned())
        .or_default()
        .clone();
    let mut proven = entry.lock().map_err(other)?;
    // Looked at before hashing: a change during the hash is seen again the next time.
    let file = path.metadata().map_err(other)?;
    let seen: Seen = (
        expected,
        [file.dev(), file.ino(), file.size()],
        [
            file.mtime(),
            file.mtime_nsec(),
            file.ctime(),
            file.ctime_nsec(),
        ],
    );
    if proven.as_ref() == Some(&seen) {
        return Ok(true);
    }
    let matching = digest(path)? == expected;
    if matching {
        *proven = Some(seen);
    }
    Ok(matching)
}

/// Uncompressed PCM as the engines read and write it.
pub(crate) struct Wav {
    pub(crate) channels: u16,
    pub(crate) width: u16,
    pub(crate) rate: u32,
    pub(crate) frames: u64,
    /// The byte of the file at which the samples begin.
    pub(crate) at: u64,
    /// The sample bytes actually present; shorter than `frames` for a cut-off file.
    pub(crate) data: Vec<u8>,
}

pub(crate) fn wav(raw: &[u8]) -> Option<Wav> {
    if raw.get(..4)? != b"RIFF" || raw.get(8..12)? != b"WAVE" {
        return None;
    }
    let mut at = 12;
    let mut format = None;
    while let (Some(id), Some(size)) = (raw.get(at..at + 4), raw.get(at + 4..at + 8)) {
        let size = u32::from_le_bytes(size.try_into().ok()?) as usize;
        let body = at + 8;
        match id {
            b"fmt " => {
                let fmt = raw.get(body..body + size.min(40))?;
                let word = |i: usize| Some(u16::from_le_bytes(fmt.get(i..i + 2)?.try_into().ok()?));
                let tag = word(0)?;
                // Plain PCM, or the extensible form declaring PCM.
                if !(tag == 1 || tag == 0xFFFE && word(24)? == 1) {
                    return None;
                }
                let width = word(14)?.div_ceil(8);
                let rate = u32::from_le_bytes(fmt.get(4..8)?.try_into().ok()?);
                if word(2)? == 0 || width == 0 {
                    return None;
                }
                format = Some((word(2)?, width, rate));
            }
            b"data" => {
                let (channels, width, rate) = format?;
                let end = body.saturating_add(size).min(raw.len());
                return Some(Wav {
                    channels,
                    width,
                    rate,
                    frames: (size / (channels as usize * width as usize)) as u64,
                    at: body as u64,
                    data: raw.get(body..end)?.to_vec(),
                });
            }
            _ => {}
        }
        at = body.checked_add(size + size % 2)?;
    }
    None
}

pub(crate) fn wav_duration(raw: &[u8]) -> Option<f64> {
    let audio = wav(raw)?;
    (audio.rate > 0
        && audio.frames > 0
        && audio.data.len() as u64
            == audio.frames * u64::from(audio.channels) * u64::from(audio.width))
    .then(|| audio.frames as f64 / f64::from(audio.rate))
}

/// The process group of an isolated child; whatever is left of it dies with this value.
pub(crate) struct Group(Option<rustix::process::Pid>);
impl Group {
    pub(crate) fn of(child: &tokio::process::Child) -> Self {
        Self(
            child
                .id()
                .and_then(|id| rustix::process::Pid::from_raw(id as i32)),
        )
    }
}
impl Drop for Group {
    fn drop(&mut self) {
        if let Some(group) = self.0 {
            let _ = rustix::process::kill_process_group(group, rustix::process::Signal::KILL);
        }
    }
}

/// Run one isolated engine child to its end under the task's live consent.
/// A path as the isolation request carries it.
pub(crate) fn text(path: &Path) -> Result<String, Failure> {
    path.to_str().map(str::to_owned).ok_or(Failure::Other)
}

pub(crate) async fn engine(
    request: serde_json::Value,
    log: Stdio,
    guard: &impl Guard,
    deadline: impl Fn() -> Option<&'static str>,
    failed: &'static str,
) -> Result<(), Failure> {
    // One offline native program behind `isolate`: no network, only this job folder writable.
    let mut child = tokio::process::Command::new(std::env::current_exe().map_err(other)?)
        .args(lumen_isolate::arguments(&request))
        .env_clear()
        .stdin(Stdio::null())
        .stdout(Stdio::null())
        .stderr(log)
        .process_group(0)
        .kill_on_drop(true)
        .spawn()
        .map_err(other)?;
    let _group = Group::of(&child);
    let status = loop {
        if let Ok(status) = tokio::time::timeout(Duration::from_millis(500), child.wait()).await {
            break status.map_err(other)?;
        }
        // Withdrawn consent or an overrun deadline ends the child with this scope.
        guard.check().await?;
        if let Some(text) = deadline() {
            return Err(shown(text));
        }
    };
    if status.success() {
        Ok(())
    } else {
        Err(shown(failed))
    }
}

/// The selected recording must still be this owner's readable WAV.
async fn recording(
    db: &Database,
    actor: Uuid,
    owner: &Owner,
    file: Uuid,
) -> Result<(crate::file_storage::Location, Value), Failure> {
    let mut tx = db.mcp_actor(actor).await?;
    let (row, _) = crate::file_read::file(&mut tx, file, None, db.origin())
        .await
        .map_err(other)?;
    let audio = row["mime"]
        .as_str()
        .is_some_and(|mime| crate::audio_media::AUDIO_MIMES.contains(&mime));
    if crate::photo_publish::owner(&row).map_err(other)?.sql() != owner.sql() || !audio {
        return Err(Failure::Other);
    }
    let location = tx.file_storage(file).await?;
    tx.commit().await?;
    Ok((location, row))
}

struct Consent<'a, G> {
    db: &'a Database,
    actor: Uuid,
    owner: &'a Owner,
    file: Uuid,
    guard: &'a G,
}
impl<G: Guard> Guard for Consent<'_, G> {
    async fn check(&self) -> Result<(), Failure> {
        self.guard.check().await?;
        recording(self.db, self.actor, self.owner, self.file)
            .await
            .map(|_| ())
    }
    async fn progress(&self, text: &str) -> Result<(), Failure> {
        self.guard.progress(text).await
    }
}

/// The server's one speech synthesis, for a run. A run waits for it while another one holds it. Consent is checked while it
/// waits, so stopping the task ends the wait.
async fn turn(
    db: &Database,
    key: i64,
    guard: &impl Guard,
) -> Result<sqlx::Transaction<'static, sqlx::Postgres>, Failure> {
    loop {
        if let Some(slot) = db.worker_lock(key).await? {
            return Ok(slot);
        }
        guard.check().await?;
        tokio::time::sleep(Duration::from_secs(1)).await;
    }
}

/// What a transcription has heard so far, kept with the task (`engine_trace.heard`) after each piece: of which
/// recording, up to which byte of its sound, and the Stellen in milliseconds.
#[derive(Default, serde::Serialize, serde::Deserialize)]
struct Heard {
    of: Value,
    at: u64,
    parts: Vec<(u64, u64, String)>,
}

/// The timestamped transcript of the task's recording, written piece after piece: however long it is, a step needs the
/// memory of one piece, and a run after a restart goes on behind the last one heard. `None`: another recording waited,
/// the task is queued again and goes on after it.
pub(crate) async fn transcribe(
    db: &Database,
    task: &Value,
    actor: Uuid,
    owner: &Owner,
    guard: &impl Guard,
) -> Result<Option<String>, Failure> {
    let id: Uuid = task["id"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or(Failure::Other)?;
    let file: Uuid = task["media_file"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or(Failure::Other)?;
    let generation = task["generation"].as_i64().ok_or(Failure::Other)?;
    let consent = Consent {
        db,
        actor,
        owner,
        file,
        guard,
    };
    consent.check().await?;
    // One recording at a time is the job queue's `speech-recognition` lock (`worker::clock`). A dictation
    // is no part of it and runs beside a recording (`audio_setup::dictate`).
    let directory = scratch("speech-jobs", id)?;
    let (location, row) = recording(db, actor, owner, file).await?;
    let stored = crate::file_storage::Object::open(location)
        .await
        .map_err(other)?;
    let output = std::fs::OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(directory.0.join("source"))
        .map_err(other)?;
    // The private copy is exactly the stored recording: size and digest are verified. It takes what room there is.
    let mut copy = std::pin::pin!(crate::file_copy::verified(stored, &row, Some(output), true));
    // A large one takes a while: the run's consent, and with it its lease, is renewed meanwhile.
    loop {
        tokio::select! {
            copied = &mut copy => {
                copied.map_err(crate::taskexec_engine::shown)?;
                break;
            }
            () = tokio::time::sleep(Duration::from_secs(10)) => consent.check().await?,
        }
    }
    let room = std::fs::File::open(&directory.0).map_err(other)?;
    let room = crate::file_copy::room(&room).map_err(crate::taskexec_engine::shown)?;
    let (start, length) = prepare(&directory.0, &consent, room).await?;
    let language = task["speech_language"].as_str().unwrap_or("auto");
    let mut kept = task["engine_trace"]["heard"].clone();
    if kept.is_null() {
        kept = heard_before(db, actor, file, language).await?;
    }
    let mut heard: Heard = serde_json::from_value(kept).unwrap_or_default();
    if heard.of != row["sha256"] || heard.at > length {
        heard = Heard {
            of: row["sha256"].clone(),
            ..Heard::default()
        };
    }
    let folder = directory.0.join("piece");
    while heard.at < length {
        consent
            .progress(&if length > PIECE {
                format!(
                    "Sprache wird auf deinem Server erkannt · {} von {} Minuten",
                    heard.at / SECOND / 60,
                    length.div_ceil(SECOND * 60)
                )
            } else {
                "Sprache wird auf deinem Server erkannt …".to_owned()
            })
            .await?;
        let mut sound = read(
            &directory.0.join("audio.wav"),
            start + heard.at,
            PIECE.min(length - heard.at),
        )
        .await?;
        if length - heard.at > PIECE {
            sound.truncate(cut(&sound));
        }
        // The recognizer is locked into a folder of its own, made anew: it sees this piece and no other one's text.
        let _ = tokio::fs::remove_dir_all(&folder).await;
        tokio::fs::create_dir(&folder).await.map_err(other)?;
        tokio::fs::write(folder.join("audio.wav"), pcm(&sound, 16000))
            .await
            .map_err(other)?;
        let found = transcribed(&folder, language, &consent, PIECE_BOUNDS).await?;
        let from = heard.at / (SECOND / 1000);
        heard.at += sound.len() as u64;
        // A stamp past the end of a piece would stand behind the next one's first.
        let until = if heard.at < length {
            heard.at / (SECOND / 1000)
        } else {
            u64::MAX
        };
        heard.parts.extend(
            found.into_iter().map(|(start, end, text)| {
                ((from + start).min(until), (from + end).min(until), text)
            }),
        );
        if heard.at < length {
            keep(db, actor, id, generation, &heard).await?;
            if gave_way(db, actor, owner, id, generation).await? {
                return Ok(None);
            }
        }
    }
    let text = written(&heard.parts, true);
    let text = crate::speakers::label(&directory.0, &consent, text, heard.parts).await?;
    Ok(Some(if text.is_empty() {
        "Keine Sprache erkannt.".to_owned()
    } else {
        text
    }))
}

/// `length` bytes of the file from byte `at` on.
async fn read(path: &Path, at: u64, length: u64) -> Result<Vec<u8>, Failure> {
    use tokio::io::{AsyncReadExt, AsyncSeekExt};
    let mut file = tokio::fs::File::open(path).await.map_err(other)?;
    file.seek(std::io::SeekFrom::Start(at))
        .await
        .map_err(other)?;
    let mut bytes = vec![0; usize::try_from(length).map_err(other)?];
    file.read_exact(&mut bytes).await.map_err(other)?;
    Ok(bytes)
}

/// What an earlier try at this recording in this language had heard: „Noch einmal versuchen“ and „Erneut versuchen“
/// make a new task, which goes on behind it. Null once the recording has been written down since: asking again then
/// is a new transcription.
async fn heard_before(
    db: &Database,
    actor: Uuid,
    file: Uuid,
    language: &str,
) -> Result<Value, Failure> {
    let mut tx = db.mcp_actor(actor).await.map_err(other)?;
    let kept: Option<Option<sqlx::types::Json<Value>>> = sqlx::query_scalar("SELECT CASE WHEN state<>'completed' THEN engine_trace->'heard' END FROM tasks WHERE actor_id=lumen_uid() AND kind='transcription' AND media_file=$1 AND speech_language=$2 AND (state='completed' OR engine_trace ? 'heard') ORDER BY created DESC LIMIT 1")
        .bind(file)
        .bind(language)
        .fetch_optional(tx.connection())
        .await?;
    tx.commit().await.map_err(other)?;
    Ok(kept.flatten().map_or(Value::Null, |kept| kept.0))
}

/// Keeps what was heard with the running task. Its own answers never carry it (`task_read::hide_sources`).
async fn keep(
    db: &Database,
    actor: Uuid,
    task: Uuid,
    generation: i64,
    heard: &Heard,
) -> Result<(), Failure> {
    let mut tx = db.mcp_actor(actor).await.map_err(other)?;
    sqlx::query("UPDATE tasks SET engine_trace=coalesce(engine_trace,'{}'::jsonb)||jsonb_build_object('heard',$3::jsonb) WHERE id=$1 AND generation=$2 AND state='running'")
        .bind(task)
        .bind(generation)
        .bind(sqlx::types::Json(heard))
        .execute(tx.connection())
        .await?;
    tx.commit().await.map_err(other)
}

/// Whether another recording waits in the line of the job queue (`speech-recognition`) and would have its turn: then
/// this task is queued again, behind it.
async fn gave_way(
    db: &Database,
    actor: Uuid,
    owner: &Owner,
    task: Uuid,
    generation: i64,
) -> Result<bool, Failure> {
    let mut line = db.worker_transaction().await.map_err(other)?;
    let waits: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM procrastinate_jobs WHERE status='todo' AND lock='speech-recognition' AND priority>=coalesce((SELECT max(priority) FROM procrastinate_jobs WHERE status='doing' AND args->>'task_id'=$1),0))")
        .bind(task.to_string())
        .fetch_one(&mut *line)
        .await?;
    drop(line);
    if !waits {
        return Ok(false);
    }
    queue_again(db, actor, owner, task, generation).await
}

/// A run gives its place back: the task is queued again and takes its turn anew. `false` when it was stopped meanwhile.
pub(crate) async fn queue_again(
    db: &Database,
    actor: Uuid,
    owner: &Owner,
    task: Uuid,
    generation: i64,
) -> Result<bool, Failure> {
    let mut tx = db.mcp_actor(actor).await.map_err(other)?;
    // Stopped or paused in this moment: the next check of the run sees it.
    let queued = sqlx::query("UPDATE tasks SET state='queued',generation=generation+1,revision=revision+1,lease_until=NULL,updated=now() WHERE id=$1 AND generation=$2 AND state='running'")
        .bind(task)
        .bind(generation)
        .execute(tx.connection())
        .await?;
    if queued.rows_affected() == 0 {
        return Ok(false);
    }
    sqlx::query("UPDATE outbox SET queued=false WHERE task_id=$1")
        .bind(task)
        .execute(tx.connection())
        .await?;
    crate::drive_edit::event(
        &mut tx,
        owner,
        "task.changed",
        serde_json::json!({"id":task}),
    )
    .await
    .map_err(other)?;
    tx.commit().await.map_err(other)?;
    Ok(true)
}

/// The bytes of one second of sound as the recognizer takes it: mono, 16 kHz, 16 bit.
const SECOND: u64 = 32_000;
/// The sound one step of a transcription takes: after each, what was heard is kept and another recording gets its turn.
const PIECE: u64 = 300 * SECOND;
/// The bounds of recognizing one such piece; the recognizer may stamp past the end of a short one.
const PIECE_BOUNDS: Recognition = Recognition {
    seconds: 330,
    timestamps: true,
};
const UNREADABLE: &str = "Die Aufnahme konnte nicht gelesen werden.";
const NO_ROOM: &str = "Auf dem Server ist nicht genug Platz für diese Aufnahme.";

/// The WAV header of a private file; the head is enough for format and length.
async fn header(path: &Path) -> Result<Option<Wav>, Failure> {
    use tokio::io::AsyncReadExt;
    let mut head = Vec::with_capacity(64 * 1024);
    tokio::fs::File::open(path)
        .await
        .map_err(other)?
        .take(64 * 1024)
        .read_to_end(&mut head)
        .await
        .map_err(other)?;
    Ok(wav(&head))
}

/// The copied recording `source` becomes `audio.wav` as the recognizer reads it: mono, 16 kHz,
/// 16 bit. Such a recording is taken as it is; any other is converted on this server by FFmpeg
/// behind `isolate` (offline, only this job folder). Nothing of it is stored outside the job folder.
/// `room` is how many bytes it may take; a recording that needs more is refused. Returns at which
/// byte of the file the sound begins and how many bytes of it there are.
pub(crate) async fn prepare(
    directory: &Path,
    guard: &impl Guard,
    room: u64,
) -> Result<(u64, u64), Failure> {
    let (source, target) = (directory.join("source"), directory.join("audio.wav"));
    let ready = header(&source)
        .await?
        .is_some_and(|audio| (audio.channels, audio.width, audio.rate) == (1, 2, 16000));
    if ready {
        tokio::fs::rename(&source, &target).await.map_err(other)?;
    } else {
        guard.progress("Aufnahme wird vorbereitet …").await?;
        let binary =
            std::env::var_os("LUMEN_FFMPEG_BIN").unwrap_or_else(|| "/usr/bin/ffmpeg".into());
        let binary = std::fs::canonicalize(binary).map_err(|_| shown(UNREADABLE))?;
        let started = Instant::now();
        let (root, program) = (text(directory)?, text(&binary)?);
        // The time follows the recording: five minutes and a second for each MiB of it.
        let size = tokio::fs::metadata(&source).await.map_err(other)?.len();
        let seconds = 300 + size / (1 << 20);
        engine(
            serde_json::json!({
                "root": root,
                "binary": program,
                "argv": convert(&program, &text(&source)?, &text(&target)?, room),
                "env": {"HOME": root, "LANG": "C.UTF-8"},
                "parent": std::process::id(),
                "chdir": true,
                "limits": {"memory": 2u64 << 30, "file": room.saturating_add(16 << 20), "cpu": 2 * seconds},
            }),
            Stdio::null(),
            guard,
            || {
                (started.elapsed() > Duration::from_secs(seconds))
                    .then_some("Die Vorbereitung der Aufnahme hat das Zeitlimit erreicht.")
            },
            UNREADABLE,
        )
        .await?;
        tokio::fs::remove_file(&source).await.map_err(other)?;
    }
    let audio = header(&target).await?.ok_or_else(|| shown(UNREADABLE))?;
    let length = tokio::fs::metadata(&target).await.map_err(other)?.len();
    // FFmpeg stops a little beyond what it may write.
    if length >= room {
        return Err(shown(NO_ROOM));
    }
    let sound = (audio.frames * 2).min(length.saturating_sub(audio.at));
    if sound < 2 {
        return Err(shown(UNREADABLE));
    }
    Ok((audio.at, sound - sound % 2))
}

/// FFmpeg's arguments: only local files of the Audio Studio's formats, the first audio stream,
/// no metadata, mono 16 kHz 16-bit PCM of at most `bytes`.
fn convert(program: &str, source: &str, target: &str, bytes: u64) -> Vec<String> {
    [
        program,
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-protocol_whitelist",
        "file",
        "-format_whitelist",
        "wav,mp3,ogg,flac,mov,matroska,webm",
        "-threads",
        "2",
        "-i",
        source,
        "-map",
        "0:a:0",
        "-map_metadata",
        "-1",
        "-ac",
        "1",
        "-ar",
        "16000",
        "-c:a",
        "pcm_s16le",
        "-fs",
        &bytes.to_string(),
        "-fflags",
        "+bitexact",
        "-f",
        "wav",
        target,
    ]
    .map(str::to_owned)
    .to_vec()
}

/// The bounds of one recognition: the longest recording in seconds, and whether each segment is prefixed with its
/// start time.
#[derive(Clone, Copy)]
pub(crate) struct Recognition {
    pub seconds: u64,
    pub timestamps: bool,
}

/// What one window of 30 s may take on a computer that has not been timed, before the recognizer counts as hanging.
/// A full window took 10 s on two processors with AVX2 and 67 s without them, on a busy computer (30.12.2026).
const WINDOW_PATIENCE: Duration = Duration::from_secs(300);
/// The longest one window has taken this process's recognizer so far, in milliseconds.
static PACE: AtomicU64 = AtomicU64::new(0);

fn windows(frames: u64) -> u32 {
    u32::try_from(frames.div_ceil(30 * 16000).max(1)).unwrap_or(u32::MAX)
}

/// How long a recognition of `frames` may run, only against one that hangs: for each window of the recording four
/// times what the slowest one took here (`pace`, in milliseconds), and never less than `WINDOW_PATIENCE`.
fn patience(frames: u64, pace: u64) -> Duration {
    WINDOW_PATIENCE
        .max(Duration::from_millis(pace.saturating_mul(4)))
        .saturating_mul(windows(frames))
}
/// How much of its 30 s window the recognizer works through for a recording of `samples`, counted in its steps of
/// 20 ms (`--audio-ctx`); nothing for the whole of it. Every step costs the same, spoken or not. `QUIET` steps stay
/// behind the recording; under `LEAST` it makes up more text out of noise than with the whole window.
fn window(samples: u64) -> Option<u64> {
    const QUIET: u64 = 64;
    const LEAST: u64 = 896;
    let steps = (samples.div_ceil(320) + QUIET)
        .max(LEAST)
        .next_multiple_of(64);
    (steps < 1500).then_some(steps)
}

/// Where a window of sound (16 kHz, mono, 16 bit) is cut: at the quietest tenth of a second of its last five seconds,
/// where hardly a word is.
fn cut(window: &[u8]) -> usize {
    const TENTH: usize = 16000 * 2 / 10;
    let end = window.len();
    let loudness = |at: usize| {
        window[at..at + TENTH]
            .as_chunks::<2>()
            .0
            .iter()
            .map(|one| u64::from(i16::from_le_bytes(*one).unsigned_abs()))
            .sum::<u64>()
    };
    (end - 50 * TENTH..end)
        .step_by(TENTH)
        .min_by_key(|at| loudness(*at))
        .unwrap_or(end - TENTH)
        + TENTH / 2
}

/// A long recording (16 kHz, mono, 16 bit) in pieces that fit the recognizer's window of 30 s, each cut where it is
/// quiet (`cut`). A short one stays whole.
pub(crate) fn pieces(mut samples: &[u8]) -> Vec<&[u8]> {
    const WINDOW: usize = 30 * 16000 * 2;
    let mut pieces = Vec::new();
    while samples.len() > WINDOW {
        let (piece, rest) = samples.split_at(cut(&samples[..WINDOW]));
        pieces.push(piece);
        samples = rest;
    }
    pieces.push(samples);
    pieces
}

/// The CPU seconds one recognition may take: more than its threads can use within its bound in time, so that the bound
/// in time ends it first and is what the person reads.
fn recognizer_cpu(threads: u64, timeout: u64) -> u64 {
    threads * (timeout + 30)
}

/// The words of `directory/audio.wav`, of at most `bounds.seconds`.
pub(crate) async fn recognize(
    directory: &Path,
    language: &str,
    guard: &impl Guard,
    bounds: Recognition,
) -> Result<String, Failure> {
    let parts = transcribed(directory, language, guard, bounds).await?;
    let result = written(&parts, bounds.timestamps);
    if result.chars().count() > 200000 {
        return Err(shown("Der Text der Aufnahme ist zu lang."));
    }
    Ok(result)
}

/// The recognizer's Stellen of `directory/audio.wav`; none for digital silence.
async fn transcribed(
    directory: &Path,
    language: &str,
    guard: &impl Guard,
    bounds: Recognition,
) -> Result<Vec<(u64, u64, String)>, Failure> {
    if !media_catalog::speech_ready() {
        return Err(shown(
            "Die lokale Spracherkennung ist noch nicht eingerichtet.",
        ));
    }
    let (binary, model, expected) = media_catalog::speech();
    let model = std::path::absolute(model).map_err(other)?;
    let path = model.clone();
    if !tokio::task::spawn_blocking(move || has_digest(&path, expected))
        .await
        .map_err(other)??
    {
        return Err(shown(
            "Das Sprachmodell ist beschädigt. Bitte erneut einrichten.",
        ));
    }
    let raw = tokio::fs::read(directory.join("audio.wav"))
        .await
        .map_err(other)?;
    let audio = wav(&raw).ok_or(Failure::Other)?;
    if (audio.channels, audio.width, audio.rate) != (1, 2, 16000)
        || !(1..=16000 * bounds.seconds).contains(&audio.frames)
    {
        return Err(shown(
            "Spracherkennung benötigt Mono-WAV, 16 kHz und 16 Bit.",
        ));
    }
    if audio.data.len() as u64 != audio.frames * 2 {
        return Err(shown("Die Audioaufnahme ist unvollständig."));
    }
    guard.check().await?;
    if audio.data.iter().all(|byte| *byte == 0) {
        // Digital silence never reaches a model that could invent speech.
        return Ok(Vec::new());
    }
    let started = Instant::now();
    let (root, program, weights) = (text(directory)?, text(binary.as_ref())?, text(&model)?);
    // Never more threads than processors: the recognizer's threads wait spinning for each other, which
    // then makes decoding many times slower.
    let threads = processors().min(4);
    let allowed = patience(audio.frames, PACE.load(Ordering::Relaxed));
    let cpu = recognizer_cpu(threads as u64, allowed.as_secs());
    let threads = threads.to_string();
    let (recorded, heard) = (
        text(&directory.join("audio.wav"))?,
        text(&directory.join("transcript"))?,
    );
    let mut argv: Vec<String> = [
        &program, "-m", &weights, "-f", &recorded, "-l", language, "-t", &threads, "-ng", "-oj",
        "-of", &heard,
    ]
    .map(str::to_owned)
    .to_vec();
    if let Some(steps) = window(audio.frames) {
        argv.extend(["-ac".to_owned(), steps.to_string()]);
    }
    engine(
        serde_json::json!({
            "root": root,
            "binary": program,
            "argv": argv,
            "env": {"HOME": root, "LANG": "C.UTF-8"},
            "parent": std::process::id(),
            "chdir": true,
            "limits": {"memory": 2u64 << 30, "file": 4u64 << 20, "cpu": cpu},
            "scope": {"read_only": [weights]},
        }),
        Stdio::null(),
        guard,
        || {
            (started.elapsed() > allowed)
                .then_some("Die Spracherkennung hat das Zeitlimit erreicht.")
        },
        "Die lokale Spracherkennung ist fehlgeschlagen. Prüfe Aufnahme und Serverspeicher.",
    )
    .await?;
    // Only a recognition that ended tells how fast this computer is: one that hung does not raise what is allowed.
    let took = u64::try_from(started.elapsed().as_millis()).unwrap_or(u64::MAX);
    PACE.fetch_max(took / u64::from(windows(audio.frames)), Ordering::Relaxed);
    let output = directory.join("transcript.json");
    if !output
        .metadata()
        .is_ok_and(|meta| meta.is_file() && meta.len() <= 4 * 1024 * 1024)
    {
        return Err(shown("Aus der Aufnahme ist kein Text entstanden."));
    }
    let data: Value =
        serde_json::from_slice(&tokio::fs::read(output).await.map_err(other)?).map_err(other)?;
    let parts = segments(&data, bounds.seconds).ok_or(Failure::Other)?;
    guard.check().await?;
    Ok(parts)
}

/// The recognizer's segments in order, each with start and end in milliseconds; anything
/// unordered, out of bounds or malformed is no transcript.
pub(crate) fn segments(data: &Value, seconds: u64) -> Option<Vec<(u64, u64, String)>> {
    let none = vec![];
    let segments = match data.as_object()?.get("transcription") {
        None => &none,
        Some(segments) => segments.as_array()?,
    };
    if segments.len() > 10000 {
        return None;
    }
    let mut result = Vec::with_capacity(segments.len());
    let mut previous = 0;
    for segment in segments {
        let offset = |key: &str| segment["offsets"][key].as_u64();
        let (start, end) = (offset("from")?, offset("to")?);
        if !(previous <= start && start <= end && end <= seconds * 1000) {
            return None;
        }
        result.push((start, end, segment["text"].as_str()?.trim().to_owned()));
        previous = end;
    }
    Some(result)
}

/// `[mm:ss] ` before a Stelle that starts at `start` milliseconds.
pub(crate) fn mark(start: u64) -> String {
    format!("[{:02}:{:02}] ", start / 60000, start / 1000 % 60)
}

/// The Stellen as text, each on its own, with its start before it when `timestamps` asks for that.
fn written(parts: &[(u64, u64, String)], timestamps: bool) -> String {
    let lines: Vec<String> = parts
        .iter()
        .map(|(start, _, text)| {
            if timestamps {
                mark(*start) + text
            } else {
                text.clone()
            }
        })
        .collect();
    lines.join("\n\n")
}

/// The longest part the voice gets, in characters.
const WIDTH: usize = 100;

/// `textwrap.wrap(text, 100, break_long_words=True, break_on_hyphens=False)`: small fixed
/// chunks bound the vocoder's memory.
fn chunks(text: &str) -> Vec<String> {
    // Tabs expand to their column, then every ASCII whitespace is one space.
    let mut flat = String::with_capacity(text.len());
    let mut column = 0;
    for letter in text.chars() {
        match letter {
            '\t' => {
                let pad = 8 - column % 8;
                flat.extend(std::iter::repeat_n(' ', pad));
                column += pad;
            }
            '\n' | '\r' => {
                flat.push(' ');
                column = 0;
            }
            '\x0b' | '\x0c' | ' ' => {
                flat.push(' ');
                column += 1;
            }
            other => {
                flat.push(other);
                column += 1;
            }
        }
    }
    // Alternating runs of spaces and of everything else.
    let mut pieces: Vec<Vec<char>> = vec![];
    for letter in flat.chars() {
        match pieces.last_mut() {
            Some(piece) if (piece[0] == ' ') == (letter == ' ') => piece.push(letter),
            _ => pieces.push(vec![letter]),
        }
    }
    let blank = |piece: &Vec<char>| {
        piece
            .iter()
            .all(|c| c.is_whitespace() || ('\x1c'..='\x1f').contains(c))
    };
    pieces.reverse();
    let mut lines = vec![];
    while !pieces.is_empty() {
        let mut line: Vec<Vec<char>> = vec![];
        let mut length = 0;
        if !lines.is_empty() && pieces.last().is_some_and(blank) {
            pieces.pop();
        }
        while let Some(piece) = pieces.last() {
            if length + piece.len() > WIDTH {
                break;
            }
            length += piece.len();
            line.push(pieces.pop().unwrap_or_default());
        }
        if let Some(piece) = pieces.last_mut().filter(|piece| piece.len() > WIDTH) {
            let rest = piece.split_off((WIDTH - length).max(1));
            line.push(std::mem::replace(piece, rest));
        }
        if line.last().is_some_and(blank) {
            line.pop();
        }
        if !line.is_empty() {
            lines.push(line.into_iter().flatten().collect());
        }
    }
    lines
}

/// Words before a full stop that do not end a sentence.
const ABBREVIATIONS: [&str; 30] = [
    "abb", "abs", "art", "bsp", "bzw", "ca", "dr", "etc", "evtl", "exkl", "fr", "ggf", "hr",
    "inkl", "max", "min", "mind", "mio", "mrd", "mr", "mrs", "nr", "prof", "sog", "st", "str",
    "tel", "usw", "vgl", "zzgl",
];

/// Whether `word` ends a sentence before `next`.
// a word list, not a grammar. A full stop after a digit („30.11.“), a single letter
// („z. B.“), a known abbreviation or before a lower-case word ends nothing; a missed end only
// makes a longer part. An unknown abbreviation before a capital splits early: extend the list.
fn ends(word: &str, next: Option<&str>) -> bool {
    let word = word.trim_end_matches(['"', '“', '”', '»', '«', '‘', '’', '\'', ')']);
    match word.chars().last() {
        Some('!' | '?' | '…') => true,
        Some('.') => {
            let stem = word
                .trim_end_matches('.')
                .trim_start_matches(|letter: char| !letter.is_alphanumeric());
            !(stem.contains('.')
                || stem.chars().count() == 1
                || stem.chars().last().is_none_or(char::is_numeric)
                || ABBREVIATIONS.contains(&stem.to_lowercase().as_str())
                || next.is_some_and(|next| next.starts_with(char::is_lowercase)))
        }
        _ => false,
    }
}

/// The sentences of a text; a line break ends one as well.
fn sentences(text: &str) -> Vec<String> {
    let mut found = vec![];
    for line in text.lines() {
        let words: Vec<&str> = line.split_whitespace().collect();
        let mut sentence = vec![];
        for (index, word) in words.iter().enumerate() {
            sentence.push(*word);
            if ends(word, words.get(index + 1).copied()) {
                found.push(std::mem::take(&mut sentence).join(" "));
            }
        }
        if !sentence.is_empty() {
            found.push(sentence.join(" "));
        }
    }
    found
}

/// A sentence within the vocoder's bound: beyond it, cut after the last comma, semicolon or
/// colon that fits and leaves no scrap; without one, wrapped.
fn fitted(sentence: &str) -> Vec<String> {
    let mut pieces = vec![];
    let mut rest: Vec<&str> = sentence.split(' ').collect();
    while rest.join(" ").chars().count() > WIDTH {
        let (mut length, mut cut) = (0, None);
        for (index, word) in rest.iter().enumerate() {
            length += word.chars().count() + usize::from(index > 0);
            if length > WIDTH {
                break;
            }
            if length >= WIDTH / 4 && word.ends_with([',', ';', ':']) {
                cut = Some(index + 1);
            }
        }
        let Some(cut) = cut else { break };
        pieces.push(rest.drain(..cut).collect::<Vec<_>>().join(" "));
    }
    pieces.extend(chunks(&rest.join(" ")));
    pieces
}

/// The parts the voice reads one after the other: whole sentences as far as they fit the
/// vocoder's bound. The first sentence stays alone, so that the first sound comes soon.
fn split(text: &str) -> Vec<String> {
    let mut groups: Vec<String> = vec![];
    for (index, sentence) in sentences(text).into_iter().enumerate() {
        match groups.last_mut() {
            Some(group)
                if index > 1 && group.chars().count() + 1 + sentence.chars().count() <= WIDTH =>
            {
                group.push(' ');
                group.push_str(&sentence);
            }
            _ => groups.push(sentence),
        }
    }
    groups.iter().flat_map(|group| fitted(group)).collect()
}

const SYNTHESIS_CPU_SECONDS: u64 = 600;

/// The processors this process may use: its affinity and the CPU quota of its container (rounded
/// down, at least one), as the standard library reads them.
fn processors() -> usize {
    std::thread::available_parallelism().map_or(1, std::num::NonZeroUsize::get)
}

fn synthesis_budget(cpus: usize) -> (usize, Duration) {
    let threads = cpus.clamp(1, 4);
    (
        threads,
        Duration::from_secs(SYNTHESIS_CPU_SECONDS / threads as u64),
    )
}

/// Why speech does not run under this memory limit of the control group ("max" or bytes), said to whoever asked.
pub(crate) fn memory_refusal(limit: &str) -> Option<&'static str> {
    limit
        .trim()
        .parse::<u64>()
        .is_ok_and(|bytes| bytes < media_catalog::VOICE_MEMORY)
        .then_some(media_catalog::VOICE_MEMORY_SHORT)
}

/// The spoken text as one mono 24 kHz WAV.
pub(crate) async fn render(
    db: &Database,
    task: &Value,
    guard: &impl Guard,
    spoken_turns: Option<&[String]>,
) -> Result<Vec<u8>, Failure> {
    const LIMIT: usize = 64 * 1024 * 1024;
    if let Some(why) = media_catalog::worker_voice_lacks() {
        return Err(shown(why));
    }
    if !media_catalog::voice_files_ready() {
        return Err(shown("Die lokale Sprachausgabe ist noch nicht bereit."));
    }
    let id: Uuid = task["id"]
        .as_str()
        .and_then(|v| v.parse().ok())
        .ok_or(Failure::Other)?;
    let language = task["speech_language"].as_str().unwrap_or("");
    let prompt = task["prompt"].as_str().unwrap_or("");
    if !media_catalog::language(language)
        || prompt.trim().is_empty()
        || prompt.chars().count() > 18000
    {
        return Err(shown("Text oder Sprache ist für die Vertonung ungültig."));
    }
    let (binary, models) = media_catalog::voice();
    let mut paths = vec![];
    for (path, expected) in models {
        let path = std::path::absolute(path).map_err(other)?;
        let pinned = path.clone();
        if !tokio::task::spawn_blocking(move || has_digest(&pinned, expected))
            .await
            .map_err(other)??
        {
            return Err(shown(
                "Das Sprachmodell ist beschädigt. Bitte erneut einrichten.",
            ));
        }
        paths.push(path);
    }
    let slot = turn(db, 86249006, guard).await?;
    let directory = scratch("voice-jobs", id)?;
    let started = Instant::now();
    let (threads, chunk_budget) = synthesis_budget(processors());
    // A speaker change starts a new synthesis input, even if both turns fit on one line.
    let mut parts = Vec::new();
    if let Some(turns) = spoken_turns {
        // Synthetic reference speech, generated with eSpeak NG en+m3 and en+f3.
        let voices: [&[u8]; 2] = [
            include_bytes!("podcast/host-a.wav"),
            include_bytes!("podcast/host-b.wav"),
        ];
        let paths = [
            directory.0.join("host-a.wav"),
            directory.0.join("host-b.wav"),
        ];
        for (path, voice) in paths.iter().zip(voices) {
            tokio::fs::write(path, voice).await.map_err(other)?;
        }
        for (index, turn) in turns.iter().enumerate() {
            let voice = text(&paths[index % 2])?.to_owned();
            parts.extend(
                chunks(turn)
                    .into_iter()
                    .map(|part| (part, Some(voice.clone()))),
            );
        }
    } else {
        parts.extend(split(prompt).into_iter().map(|part| (part, None)));
    }
    // Whoever waits for a speech task hears each part as soon as it is ready (`audio::part`);
    // the parts go with this folder, the whole file stays the task's result.
    let heard = task["kind"] == "speech";
    if heard {
        tokio::fs::write(directory.0.join("parts"), parts.len().to_string())
            .await
            .map_err(other)?;
    }
    let mut samples: Vec<u8> = vec![];
    for (index, (part, voice)) in parts.iter().enumerate() {
        guard.check().await?;
        guard
            .progress(&format!("Vertonung · {}/{}", index + 1, parts.len()))
            .await?;
        tokio::fs::write(directory.0.join("text.txt"), part)
            .await
            .map_err(other)?;
        let log = std::fs::File::create(directory.0.join("engine.log")).map_err(other)?;
        let chunk = Instant::now();
        let [weights, projector] = paths.as_slice() else {
            return Err(Failure::Other);
        };
        let (root, program) = (text(&directory.0)?, text(binary.as_ref())?);
        let (weights, projector) = (text(weights)?, text(projector)?);
        let mut argv = serde_json::json!([
            program,
            "-m",
            weights,
            "-mm",
            projector,
            "-f",
            text(&directory.0.join("text.txt"))?,
            "--tts-lang",
            language,
            "-t",
            threads.to_string(),
            "-c",
            "2048",
            "-n",
            "256",
            "-ngl",
            "0",
            "--no-mmproj-offload",
            "--seed",
            "123",
            "-o",
            text(&directory.0.join("audio.wav"))?
        ]);
        if let Some(path) = voice {
            argv.as_array_mut().expect("argument array").extend([
                serde_json::json!("--tts-speaker-file"),
                serde_json::json!(path),
            ]);
        }
        engine(
            serde_json::json!({
                "root": root, "binary": program, "argv": argv,
                "env": {"HOME": root, "LANG": "C.UTF-8", "OMP_NUM_THREADS": threads.to_string()},
                "parent": std::process::id(),
                "chdir": true,
                "limits": {"memory": 7u64 << 30, "file": 4u64 << 20, "cpu": SYNTHESIS_CPU_SECONDS},
                "scope": {"read_only": [weights, projector]},
            }),
            log.into(),
            guard,
            || {
                (chunk.elapsed() > chunk_budget || started.elapsed() > Duration::from_secs(1800))
                    .then_some("Die Vertonung hat das Zeitlimit erreicht.")
            },
            "Die lokale Vertonung ist fehlgeschlagen. Prüfe den Serverspeicher.",
        )
        .await?;
        // The engine reports success even at its generation cap; a cut-off part is no result.
        let log = tokio::fs::read(directory.0.join("engine.log"))
            .await
            .map_err(other)?;
        if generated(&String::from_utf8_lossy(&log)).is_none_or(|frames| frames >= 256) {
            return Err(shown(
                "Die Stimme konnte einen Abschnitt nicht vollständig lesen. Bitte den Text kürzen.",
            ));
        }
        let raw = tokio::fs::read(directory.0.join("audio.wav"))
            .await
            .map_err(other)?;
        let audio = wav(&raw).ok_or(Failure::Other)?;
        if (audio.channels, audio.width, audio.rate) != (1, 2, 24000) {
            return Err(shown("Ungültiges Audioergebnis."));
        }
        if !(1..=24000 * 21).contains(&audio.frames) {
            return Err(shown("Ungültige Audiolänge."));
        }
        let written = if samples.is_empty() {
            0
        } else {
            44 + samples.len()
        };
        if audio.data.len() as u64 != audio.frames * 2 || written + audio.data.len() > LIMIT {
            return Err(shown(
                "Das Audioergebnis überschreitet die sichere Dateigröße.",
            ));
        }
        if heard {
            let ready = directory.0.join(format!("part-{}.wav", index + 1));
            // Complete before it has its name: the reader never sees half a part.
            tokio::fs::write(ready.with_extension("tmp"), pcm(&audio.data, 24000))
                .await
                .map_err(other)?;
            tokio::fs::rename(ready.with_extension("tmp"), ready)
                .await
                .map_err(other)?;
        }
        samples.extend(audio.data);
    }
    guard.check().await?;
    drop(slot);
    Ok(pcm(&samples, 24000))
}

/// The first `generated N frames` the engine logged.
fn generated(log: &str) -> Option<u64> {
    log.match_indices("generated ").find_map(|(at, marker)| {
        let rest = &log[at + marker.len()..];
        let digits = rest.find(|c: char| !c.is_ascii_digit())?;
        rest[digits..]
            .starts_with(" frames")
            .then(|| rest[..digits].parse().ok())
            .flatten()
    })
}

/// Mono 16-bit PCM in its canonical 44-byte frame.
pub(crate) fn pcm(samples: &[u8], rate: u32) -> Vec<u8> {
    let mut out = Vec::with_capacity(44 + samples.len());
    out.extend(b"RIFF");
    out.extend((36 + samples.len() as u32).to_le_bytes());
    out.extend(b"WAVEfmt ");
    out.extend(16u32.to_le_bytes());
    out.extend(1u16.to_le_bytes());
    out.extend(1u16.to_le_bytes());
    out.extend(rate.to_le_bytes());
    out.extend((rate * 2).to_le_bytes());
    out.extend(2u16.to_le_bytes());
    out.extend(16u16.to_le_bytes());
    out.extend(b"data");
    out.extend((samples.len() as u32).to_le_bytes());
    out.extend(samples);
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_recognition_may_take_what_its_length_and_this_computer_need() {
        let seconds = |length: u64, pace| patience(length * 16000, pace).as_secs();
        // Never timed: each window of 30 s gets the floor.
        assert_eq!(seconds(2, 0), 300);
        assert_eq!(seconds(90, 0), 900);
        assert_eq!(seconds(330, 0), 3300);
        // A computer that once took 20 s for a window is no reason for less; one that took 200 s gets more.
        assert_eq!(seconds(90, 20_000), 900);
        assert_eq!(seconds(90, 200_000), 2400);
    }

    #[test]
    fn the_cpu_limit_never_ends_a_recognition_before_its_bound_in_time() {
        for threads in 1..=4 {
            for length in [2, 90, 330] {
                let timeout = patience(length * 16000, 0).as_secs();
                assert!(
                    recognizer_cpu(threads, timeout) > threads * timeout,
                    "{threads} threads, {timeout} s"
                );
            }
        }
    }

    #[test]
    fn speech_says_in_plain_words_that_the_memory_does_not_reach() {
        assert_eq!(
            memory_refusal("4294967296\n"),
            Some(
                "Die Sprachausgabe geht auf diesem Server noch nicht: Lumen darf hier weniger als die nötigen 6 GB Arbeitsspeicher nutzen."
            )
        );
        assert_eq!(memory_refusal("6442450944\n"), None);
        assert_eq!(memory_refusal("max\n"), None);
    }

    #[test]
    fn a_long_recording_is_cut_where_it_is_quiet_and_nothing_of_it_is_lost() {
        let second = 16000 * 2;
        // Loud all through, quiet for half a second at 27 s and at 55 s.
        let mut samples = [0, 0x40].repeat(70 * 16000);
        for at in [27, 55] {
            samples[at * second..at * second + second / 2].fill(0);
        }
        let cut = pieces(&samples);
        assert_eq!(cut.concat(), samples);
        // In the first tenth of a second that is quiet all through: 27.05 s, then 55.1 s, and the rest.
        let lengths: Vec<usize> = cut.iter().map(|piece| piece.len()).collect();
        assert_eq!(lengths, [865_600, 897_600, 476_800]);
        assert_eq!(pieces(&samples[..30 * second]).len(), 1);
    }

    #[test]
    fn voice_budget_respects_cpu_quota_and_stays_bounded() {
        assert_eq!(synthesis_budget(0), (1, Duration::from_secs(600)));
        assert_eq!(synthesis_budget(2), (2, Duration::from_secs(300)));
        assert_eq!(synthesis_budget(64), (4, Duration::from_secs(150)));
    }
    use serde_json::json;

    #[test]
    fn wav_round_trip_and_rejections() {
        assert_eq!(wav_duration(&pcm(&[0; 48000], 24000)), Some(1.0));
        assert!(wav_duration(&pcm(&[0, 0], 0)).is_none());
        let audio = wav(&pcm(&[1, 0, 2, 0], 16000)).unwrap();
        assert_eq!(
            (
                audio.channels,
                audio.width,
                audio.rate,
                audio.frames,
                audio.data
            ),
            (1, 2, 16000, 2, vec![1, 0, 2, 0])
        );
        // A cut-off file keeps its declared length and shows fewer samples.
        let mut cut = pcm(&[1, 0, 2, 0], 16000);
        cut.truncate(46);
        assert!(wav_duration(&cut).is_none());
        let audio = wav(&cut).unwrap();
        assert_eq!((audio.frames, audio.data.len()), (2, 2));
        let mut compressed = pcm(&[0, 0], 16000);
        compressed[20] = 85;
        assert!(wav(&compressed).is_none());
        assert!(wav(b"RIFF\0\0\0\0WAVE").is_none() && wav(b"not audio").is_none());
        // Other chunks before the samples are skipped, odd ones with their padding byte.
        let mut listed = pcm(&[3, 0], 24000);
        listed.splice(36..36, *b"LIST\x03\0\0\0abc\0");
        assert_eq!(wav(&listed).unwrap().data, vec![3, 0]);
    }

    #[test]
    fn a_short_recording_gets_a_short_window() {
        let samples = |seconds: u64| seconds * 16000;
        // Never under the floor, then the recording and the silence behind it in whole blocks of 64.
        assert_eq!(window(1), Some(896));
        assert_eq!(window(samples(16)), Some(896));
        assert_eq!(window(samples(20)), Some(1088));
        assert_eq!(window(samples(28)), Some(1472));
        // A recording that needs (nearly) the whole 30 s is left as it was.
        assert_eq!(window(samples(29)), None);
        assert_eq!(window(samples(900)), None);
    }

    #[test]
    fn transcripts_are_ordered_bounded_and_stamped() {
        let data = json!({"transcription":[
            {"offsets":{"from":0,"to":1500},"text":" Hallo "},
            {"offsets":{"from":61000,"to":62000},"text":"Welt"}]});
        let parts = segments(&data, 900).unwrap();
        assert_eq!(written(&parts, true), "[00:00] Hallo\n\n[01:01] Welt");
        assert_eq!(written(&parts, false), "Hallo\n\nWelt");
        assert!(segments(&json!({}), 900).unwrap().is_empty());
        assert_eq!(mark(6_000_000), "[100:00] ");
        for bad in [
            json!({"transcription":[{"offsets":{"from":5,"to":4},"text":"x"}]}),
            json!({"transcription":[{"offsets":{"from":0,"to":900001},"text":"x"}]}),
            json!({"transcription":[{"offsets":{"from":0.0,"to":1},"text":"x"}]}),
            json!({"transcription":[{"offsets":{"from":0,"to":1},"text":1}]}),
            json!({"transcription":{}}),
            json!([]),
        ] {
            assert!(segments(&bad, 900).is_none(), "{bad}");
        }
    }

    #[test]
    fn text_is_read_sentence_by_sentence() {
        // Dates, times, numbers, ordinals and abbreviations end no sentence.
        let text = "Guten Abend. Heute, am 30.11., hast du z. B. Dr. Weber um 9.30 Uhr gesehen. \
            Die Rechnung Nr. 4711 über 1.250,50 Euro ist bezahlt; Frist ist der 15. Dezember.\n\
            Morgens ca. 2 Grad (evtl. Nebel)! Kommt J. S. Bach? „Ja.“ Bis morgen …";
        assert_eq!(
            sentences(text),
            [
                "Guten Abend.",
                "Heute, am 30.11., hast du z. B. Dr. Weber um 9.30 Uhr gesehen.",
                "Die Rechnung Nr. 4711 über 1.250,50 Euro ist bezahlt; Frist ist der 15. Dezember.",
                "Morgens ca. 2 Grad (evtl. Nebel)!",
                "Kommt J. S. Bach?",
                "„Ja.“",
                "Bis morgen …",
            ]
        );
        // A line ends a sentence; a full stop before a lower-case word does not.
        assert_eq!(
            sentences("Erste Zeile\nzweite. dritte"),
            ["Erste Zeile", "zweite. dritte"]
        );
        assert!(sentences(" \n ").is_empty());
        // The first sentence alone, then whole sentences up to 100 characters, in order.
        assert_eq!(
            split(text),
            [
                "Guten Abend.",
                "Heute, am 30.11., hast du z. B. Dr. Weber um 9.30 Uhr gesehen.",
                "Die Rechnung Nr. 4711 über 1.250,50 Euro ist bezahlt; Frist ist der 15. Dezember.",
                "Morgens ca. 2 Grad (evtl. Nebel)! Kommt J. S. Bach? „Ja.“ Bis morgen …",
            ]
        );
        // A sentence beyond the bound is cut after a clause, not inside „15. Dezember“.
        assert_eq!(
            split(
                "Hallo. Im Posteingang liegen vier neue Nachrichten, davon eine wichtige vom Finanzamt mit Frist bis zum 15. Dezember."
            ),
            [
                "Hallo.",
                "Im Posteingang liegen vier neue Nachrichten,",
                "davon eine wichtige vom Finanzamt mit Frist bis zum 15. Dezember.",
            ]
        );
        // Without a clause that fits, or with only a scrap before it, it is wrapped as before.
        for long in [
            ["wort"; 30].join(" ") + ".",
            format!("Ja, {}", ["wort"; 30].join(" ")),
        ] {
            assert_eq!(split(&long), chunks(&long));
            assert_eq!(split(&long).len(), 2);
        }
    }

    #[test]
    fn text_is_wrapped_like_textwrap() {
        assert_eq!(chunks("  Hallo\tWelt \n"), vec!["  Hallo Welt"]);
        assert_eq!(chunks("a\tb"), vec!["a       b"]);
        let long = "a".repeat(150);
        assert_eq!(chunks(&long), vec!["a".repeat(100), "a".repeat(50)]);
        let words = ["wort"; 30].join(" ");
        let lines = chunks(&words);
        assert_eq!(lines, vec![["wort"; 20].join(" "), ["wort"; 10].join(" ")]);
        assert_eq!(
            chunks(&format!("kurz {long}")),
            vec![format!("kurz {}", "a".repeat(95)), "a".repeat(55)]
        );
        assert!(chunks(" \n ").is_empty());
        // Random inputs with tabs, line breaks, long runs and non-ASCII spaces, wrapped by
        // Python's own textwrap.
        let cases: Vec<(String, Vec<String>)> =
            serde_json::from_str(include_str!("taskexec_audio_wrap.json")).unwrap();
        for (text, expected) in cases {
            assert_eq!(chunks(&text), expected, "{text:?}");
        }
        assert_eq!(
            generated("x generated 12 frames\ngenerated 256 frames"),
            Some(12)
        );
        assert_eq!(generated("generated frames"), None);
    }
}
