//! Local speech setup and dictation: pinned model files are installed with their exact size and
//! digest, and a dictation is recognized from a short-lived private recording.
use crate::held::Watched as _;
use crate::{
    access::{Database, Scope},
    api::ApiError,
    media_catalog::{self, Download},
    taskexec_engine::{Failure, Guard},
};
use axum::{
    Json,
    extract::{Request, State},
    http::{HeaderMap, Method, StatusCode, header::CONTENT_TYPE},
};
use futures_util::StreamExt;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    path::{Path, PathBuf},
    time::Duration,
};
use tokio::io::AsyncWriteExt;
use uuid::Uuid;

const BUSY: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Ein Sprachmodell wird bereits installiert.",
);
const UNSAFE: ApiError = ApiError(
    StatusCode::BAD_GATEWAY,
    "Das Sprachmodell konnte nicht sicher installiert werden. Bitte erneut versuchen.",
);

/// The administrator of this setup must still be one when a model is put in place.
async fn still_admin(db: &Database, user: Uuid) -> Result<(), ApiError> {
    let mut tx = db.worker_transaction().await?;
    let valid: bool =
        sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM users WHERE id=$1 AND active AND admin)")
            .bind(user)
            .fetch_one(&mut *tx)
            .await?;
    tx.commit().await?;
    if valid {
        Ok(())
    } else {
        Err(ApiError(
            StatusCode::FORBIDDEN,
            "Diese Administration ist nicht mehr freigegeben.",
        ))
    }
}

/// A partial download; it never survives a failed or refused installation.
struct Partial(PathBuf);
impl Drop for Partial {
    fn drop(&mut self) {
        let _ = std::fs::remove_file(&self.0);
    }
}

fn hex(hash: Sha256) -> String {
    hash.finalize()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect()
}

/// Bounded and verified: at most the pinned size, within ten minutes, and only the exact digest
/// replaces the model.
async fn download(db: &Database, user: Uuid, item: &Download) -> Result<(), ApiError> {
    let parent = item.path.parent().ok_or(UNSAFE)?;
    let partial = Partial(parent.join(format!(".download-{}", Uuid::new_v4().simple())));
    let fetch = async {
        let client = reqwest::Client::builder()
            .connect_timeout(Duration::from_secs(30))
            .read_timeout(Duration::from_secs(30))
            .build()
            .map_err(|_| UNSAFE)?;
        let response = client
            .get(&item.url)
            .watched()
            .send()
            .await
            .map_err(|_| UNSAFE)?;
        if !response.status().is_success() {
            return Err(UNSAFE);
        }
        let mut file = tokio::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&partial.0)
            .await
            .map_err(|_| UNSAFE)?;
        let (mut hash, mut size) = (Sha256::new(), 0u64);
        let mut body = response.bytes_stream();
        while let Some(block) = body.next().await {
            let block = block.map_err(|_| UNSAFE)?;
            size += block.len() as u64;
            if size > item.size {
                return Err(UNSAFE);
            }
            hash.update(&block);
            file.write_all(&block).await.map_err(|_| UNSAFE)?;
        }
        file.flush().await.map_err(|_| UNSAFE)?;
        file.sync_all().await.map_err(|_| UNSAFE)?;
        if size != item.size || hex(hash) != item.hash {
            return Err(UNSAFE);
        }
        Ok(())
    };
    tokio::time::timeout(Duration::from_secs(600), fetch)
        .await
        .map_err(|_| UNSAFE)??;
    still_admin(db, user).await?;
    std::fs::rename(&partial.0, &item.path).map_err(|_| UNSAFE)?;
    Ok(())
}

fn private_folder(path: &Path) -> Result<(), ApiError> {
    use std::os::unix::fs::DirBuilderExt;
    std::fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(path)
        .map_err(|_| UNSAFE)?;
    // Partial files of an interrupted installation are never reused.
    for entry in std::fs::read_dir(path).map_err(|_| UNSAFE)?.flatten() {
        if entry
            .file_name()
            .to_str()
            .is_some_and(|name| name.starts_with(".download-"))
        {
            let _ = std::fs::remove_file(entry.path());
        }
    }
    Ok(())
}

async fn installed(item: &Download) -> bool {
    if !item
        .path
        .metadata()
        .is_ok_and(|meta| meta.is_file() && meta.len() == item.size)
    {
        return false;
    }
    let path = item.path.clone();
    tokio::task::spawn_blocking(move || crate::taskexec_audio::digest(&path))
        .await
        .ok()
        .and_then(Result::ok)
        .is_some_and(|actual| actual == item.hash)
}

/// One installation at a time per model kind; the lock lives as long as this transaction.
async fn single(
    db: &Database,
    key: i64,
) -> Result<sqlx::Transaction<'static, sqlx::Postgres>, ApiError> {
    db.worker_lock(key).await?.ok_or(BUSY)
}

async fn admin(db: &Database, headers: &HeaderMap) -> Result<Uuid, ApiError> {
    let tx = crate::backups_admin::admin(db, headers, &Method::POST).await?;
    let user = tx.session.id;
    tx.commit().await?;
    Ok(user)
}

pub async fn speech_setup(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let user = admin(&db, &headers).await?;
    let (binary, _, _) = media_catalog::speech();
    if !binary.is_file() {
        return Err(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Die Spracherkennung fehlt im Server-Image. Bitte aktualisieren.",
        ));
    }
    // The recognizer's model and the speaker model that tells the speakers of a recording apart.
    let items = [
        media_catalog::speech_download(),
        media_catalog::speakers_download(),
    ];
    let folder = items[0].path.parent().ok_or(UNSAFE)?;
    std::fs::create_dir_all(folder).map_err(|_| UNSAFE)?;
    // Not 86249003: that is the routine clock's (`access::routine_jobs`), and this one is held during the download.
    let slot = single(&db, 86249007).await?;
    private_folder(folder)?;
    for item in &items {
        if !installed(item).await {
            download(&db, user, item).await?;
        }
    }
    slot.commit().await?;
    Ok(Json(media_catalog::speech_status()))
}

pub async fn voice_setup(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let user = admin(&db, &headers).await?;
    let (binary, _) = media_catalog::voice();
    if !binary.is_file() {
        return Err(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Die Sprachausgabe fehlt im Server-Image. Bitte aktualisieren.",
        ));
    }
    let mut slot = single(&db, 86249005).await?;
    if let Some(why) = media_catalog::voice_lacks(&mut slot).await? {
        return Err(ApiError(StatusCode::CONFLICT, why));
    }
    let items = media_catalog::voice_downloads();
    let folder = items
        .first()
        .and_then(|item| item.path.parent())
        .ok_or(UNSAFE)?
        .to_owned();
    std::fs::create_dir_all(&folder).map_err(|_| UNSAFE)?;
    private_folder(&folder)?;
    for item in &items {
        if installed(item).await {
            continue;
        }
        let space = std::fs::File::open(&folder)
            .ok()
            .and_then(|dir| rustix::fs::fstatvfs(&dir).ok())
            .map(|stat| stat.f_bavail.saturating_mul(stat.f_frsize))
            .ok_or(UNSAFE)?;
        if space < item.size + 256 * 1024 * 1024 {
            return Err(ApiError(
                StatusCode::INSUFFICIENT_STORAGE,
                "Nicht genug Speicher für das Sprachmodell.",
            ));
        }
        download(&db, user, item).await?;
    }
    let lacks = media_catalog::voice_lacks(&mut slot).await?;
    slot.commit().await?;
    Ok(Json(media_catalog::voice_status(lacks)))
}

/// The session of a dictation: its expiry, logout or account loss also stops the recognition.
struct Speaker<'a> {
    db: &'a Database,
    headers: &'a HeaderMap,
    /// Why the session ended, if it did during the recognition.
    ended: std::sync::Mutex<Option<ApiError>>,
}
impl Speaker<'_> {
    async fn current(&self) -> Result<(), ApiError> {
        let tx = self
            .db
            .begin(self.headers, &Method::POST, Scope::Profile)
            .await?;
        // Dictation belongs to the signed-in browser; no device or app session was granted it.
        match tx.session.device {
            crate::access::Device::Browser => {}
            crate::access::Device::Mobile(_) => {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Dieser Bereich ist für dieses mobile Gerät nicht freigegeben.",
                ));
            }
            _ => {
                return Err(ApiError(
                    StatusCode::FORBIDDEN,
                    "Dieser Zugriff ist für die Lumen-App-Sitzung nicht freigegeben.",
                ));
            }
        }
        tx.commit().await?;
        Ok(())
    }
}
impl Guard for Speaker<'_> {
    async fn check(&self) -> Result<(), Failure> {
        self.current().await.map_err(|error| {
            if let Ok(mut ended) = self.ended.lock() {
                *ended = Some(error);
            }
            Failure::Denied
        })
    }
}

/// Speech recognitions of this process take turns in the order their recordings arrived, dictations and what is
/// said in meetings alike; the worker's recordings are not waited for. A dropped request leaves the line.
// one recognizer per API process, which is what its memory limit holds (1 GiB in Compose);
// a second place once the waiting is felt.
pub(crate) static TURN: tokio::sync::Mutex<()> = tokio::sync::Mutex::const_new(());

/// The WAV of a request of at most `seconds` of speech as `audio.wav` in a private folder that goes with its value.
pub(crate) async fn recording(
    request: Request,
    seconds: usize,
    too_long: &'static str,
) -> Result<tempfile::TempDir, ApiError> {
    const FAILED: ApiError = ApiError(
        StatusCode::UNPROCESSABLE_ENTITY,
        "Die Aufnahme konnte nicht gelesen werden. Bitte erneut versuchen.",
    );
    let kind = request
        .headers()
        .get(CONTENT_TYPE)
        .and_then(|value| value.to_str().ok())
        .and_then(|value| value.split(';').next())
        .unwrap_or("");
    if kind != "audio/wav" {
        return Err(ApiError(
            StatusCode::UNSUPPORTED_MEDIA_TYPE,
            "Bitte eine WAV-Aufnahme senden.",
        ));
    }
    let folder = tempfile::Builder::new()
        .prefix("lumen-dictation-")
        .tempdir()
        .map_err(|_| FAILED)?;
    let received = async {
        let mut file = tokio::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(folder.path().join("audio.wav"))
            .await
            .map_err(|_| FAILED)?;
        let (mut body, mut size) = (request.into_body().into_data_stream(), 0usize);
        while let Some(block) = body.next().await {
            let block = block.map_err(|_| FAILED)?;
            size += block.len();
            if size > 16000 * 2 * seconds + 4096 {
                return Err(ApiError(StatusCode::PAYLOAD_TOO_LARGE, too_long));
            }
            file.write_all(&block).await.map_err(|_| FAILED)?;
        }
        file.flush().await.map_err(|_| FAILED)
    };
    tokio::time::timeout(Duration::from_secs(30), received)
        .await
        .map_err(|_| {
            ApiError(
                StatusCode::REQUEST_TIMEOUT,
                "Die Aufnahme wurde nicht rechtzeitig übertragen.",
            )
        })??;
    Ok(folder)
}

/// Short-lived audio in a private folder, never a stored file or a model prompt.
pub async fn dictate(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    const FAILED: ApiError = ApiError(
        StatusCode::UNPROCESSABLE_ENTITY,
        "Das Diktat konnte nicht erkannt werden. Bitte erneut versuchen.",
    );
    let headers = request.headers().clone();
    let speaker = Speaker {
        db: &db,
        headers: &headers,
        ended: Default::default(),
    };
    speaker.current().await?;
    if !media_catalog::speech_ready() {
        return Err(ApiError(
            StatusCode::SERVICE_UNAVAILABLE,
            "Die lokale Spracherkennung ist noch nicht eingerichtet.",
        ));
    }
    let folder = recording(request, 90, "Ein Diktat darf höchstens 90 Sekunden dauern.").await?;
    // Of 90 s of speech; the recognizer may stamp the last words behind them, by one window of 30 s at most.
    let bounds = crate::taskexec_audio::Recognition {
        seconds: 120,
        timestamps: false,
    };
    let _turn = TURN.lock().await;
    // A dropped request drops this future: the recognizer ends with it, then its folder.
    let text = crate::taskexec_audio::recognize(folder.path(), "auto", &speaker, bounds)
        .await
        .map_err(|_| {
            let ended = speaker.ended.lock().ok().and_then(|mut ended| ended.take());
            ended.unwrap_or(FAILED)
        })?;
    speaker.current().await?;
    Ok(Json(json!({"text": text})))
}
