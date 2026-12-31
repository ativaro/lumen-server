//! taskexec: photo previews, text recognition, edits, analysis and imports of a task. The
//! isolated codec (`photo-codec`), the import (`photo-import`) and the publisher
//! (`photo-publish`) keep their own processes; this body owns consent while they run, the
//! private scratch, every output limit and the cleanup of anything left unpublished.
use crate::{
    access::Database,
    file_upload::Owner,
    photo_catalog::CATEGORIES,
    photo_producer::Part,
    taskexec_engine::{Failure, Guard},
    tool_dispatch::isolated_mode,
};
use serde_json::{Value, json};
use std::{
    path::{Path, PathBuf},
    process::Stdio,
    time::{Duration, Instant},
};
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use uuid::Uuid;

fn shown(text: &str) -> Failure {
    Failure::Shown(text.to_owned())
}
fn other<E>(_: E) -> Failure {
    Failure::Other
}
fn id(value: &Value) -> Result<Uuid, Failure> {
    value
        .as_str()
        .and_then(|text| text.parse().ok())
        .ok_or(Failure::Other)
}

/// What one run needs to keep proving while the codec works.
pub(crate) struct Photo<'a, G> {
    pub db: &'a Database,
    pub task: &'a Value,
    pub actor: Uuid,
    pub owner: &'a Owner,
    pub guard: &'a G,
}

/// The selected file is still a current photo of this owner inside the photo library.
async fn original(
    db: &Database,
    actor: Uuid,
    owner: &Owner,
    file: Uuid,
) -> Result<(Value, crate::file_storage::Location), Failure> {
    let mut tx = db.mcp_actor(actor).await?;
    let row = crate::photo_catalog::original(&mut tx, file)
        .await
        .map_err(other)?;
    if crate::photo_publish::owner(&row).map_err(other)?.sql() != owner.sql() {
        return Err(Failure::Other);
    }
    let location = tx.file_storage(file).await?;
    tx.commit().await?;
    Ok((row, location))
}

fn scratch(task: Uuid) -> Result<tempfile::TempDir, Failure> {
    tempfile::Builder::new()
        .prefix(&format!("{task}-"))
        .tempdir_in(crate::photo_import_job::root().map_err(other)?)
        .map_err(other)
}

fn program(variable: &str, default: &str) -> Result<PathBuf, Failure> {
    std::path::absolute(std::env::var_os(variable).unwrap_or_else(|| default.into())).map_err(other)
}

/// A regular file of bounded size, never a link the codec may have left behind.
fn output(directory: &Path, name: &str, limit: u64) -> Option<Vec<u8>> {
    let path = directory.join(name);
    let meta = std::fs::symlink_metadata(&path).ok()?;
    (meta.is_file() && meta.len() <= limit)
        .then(|| std::fs::read(path).ok())
        .flatten()
}

/// Exactly one background task and one owner. The model never sees the
/// originals or the raster decoder's scratch, only a finished PNG at a time.
pub(crate) struct Analysis {
    _group: crate::taskexec_audio::Group,
    _child: tokio::process::Child,
    input: tokio::process::ChildStdin,
    replies: BufReader<tokio::process::ChildStdout>,
    directory: tempfile::TempDir,
}

const ANALYSIS_ERROR: &str =
    "Die lokale Fotoanalyse ist fehlgeschlagen. Prüfe Modelle und Serverspeicher.";

impl Analysis {
    fn start(task: Uuid) -> Result<Self, Failure> {
        let directory = scratch(task)?;
        let launcher = std::env::current_exe().map_err(other)?;
        let ai = program("LUMEN_PHOTO_AI_BIN", "/usr/local/bin/lumen-photo-ai")?;
        let models = program("LUMEN_PHOTO_MODELS", "/opt/photo-models")?;
        let runtime = program(
            "LUMEN_ONNX_RUNTIME",
            "/opt/onnxruntime/libonnxruntime.so.1.30.0",
        )?;
        let mut child = crate::photo_codec::model_command(
            launcher.to_str().ok_or(Failure::Other)?,
            directory.path().to_str().ok_or(Failure::Other)?,
            "stream",
            [
                ai.to_str().ok_or(Failure::Other)?,
                models.to_str().ok_or(Failure::Other)?,
                runtime.to_str().ok_or(Failure::Other)?,
            ],
            crate::photo_codec::ANALYSIS_LIMITS,
        )
        .env("LUMEN_PHOTO_BACKGROUND", "19")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .process_group(0)
        .kill_on_drop(true)
        .spawn()
        .map_err(|_| shown(ANALYSIS_ERROR))?;
        Ok(Self {
            _group: crate::taskexec_audio::Group::of(&child),
            input: child.stdin.take().ok_or(Failure::Other)?,
            replies: BufReader::new(child.stdout.take().ok_or(Failure::Other)?),
            _child: child,
            directory,
        })
    }

    async fn infer(&mut self, work: &Path, vector_only: bool) -> Result<Value, Failure> {
        let failed = || shown(ANALYSIS_ERROR);
        let name = "analysis-source.png";
        let path = work.join(name);
        if !std::fs::symlink_metadata(&path).is_ok_and(|m| m.is_file() && m.len() <= 512 << 20) {
            return Err(failed());
        }
        std::fs::rename(path, self.directory.path().join(name)).map_err(|_| failed())?;
        let receipt = Uuid::new_v4();
        let suffix = if vector_only { " vector" } else { "" };
        self.input
            .write_all(format!("{receipt}{suffix}\n").as_bytes())
            .await
            .map_err(|_| failed())?;
        let mut line = Vec::new();
        let limit = 512 * 1024;
        (&mut self.replies)
            .take(limit + 1)
            .read_until(b'\n', &mut line)
            .await
            .map_err(|_| failed())?;
        if line.len() as u64 > limit || !line.ends_with(b"\n") {
            return Err(failed());
        }
        let raw = line
            .strip_prefix(format!("{receipt} ").as_bytes())
            .ok_or_else(failed)?;
        serde_json::from_slice(raw).map_err(|_| failed())
    }
}

impl<G: Guard> Photo<'_, G> {
    fn file(&self) -> Result<Uuid, Failure> {
        id(&self.task["media_file"])
    }

    /// The verified original as a private file of this run.
    async fn copy(&self, directory: &Path) -> Result<Value, Failure> {
        let (row, location) = original(self.db, self.actor, self.owner, self.file()?).await?;
        Self::store_input(directory, row, location).await
    }

    async fn store_input(
        directory: &Path,
        row: Value,
        location: crate::file_storage::Location,
    ) -> Result<Value, Failure> {
        let stored = crate::file_storage::Object::open(location)
            .await
            .map_err(other)?;
        let file = std::fs::OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(directory.join("original"))
            .map_err(other)?;
        crate::file_copy::verified(stored, &row, Some(file), true)
            .await
            .map_err(other)?;
        Ok(row)
    }

    /// One isolated codec run; `12` is its "prepared, but not displayable" outcome.
    async fn codec(
        &self,
        row: &Value,
        directory: &Path,
        mode: &str,
    ) -> Result<(i32, Value), Failure> {
        let mime = row["mime"].as_str().ok_or(Failure::Other)?;
        // The photo button reads in the languages of the person who pressed it.
        let mut tx = self.db.mcp_actor(self.actor).await?;
        let languages = crate::text_languages::of_person(&mut tx)
            .await
            .map_err(other)?;
        tx.commit().await?;
        let mut command = tokio::process::Command::new(std::env::current_exe().map_err(other)?);
        command.env_clear();
        if self.task["photo_background"] == true {
            // Somebody may be looking at the empty tile: beside a transcription on two cores a preview takes 2 s
            // with 5 and 40 s with 19.
            command.env("LUMEN_PHOTO_BACKGROUND", "5");
        }
        let mut child = command
            .arg("photo-codec")
            .arg(directory)
            .arg(std::process::id().to_string())
            .arg(mode)
            .arg(mime)
            .env(
                "LUMEN_PHOTO_AI_BIN",
                program("LUMEN_PHOTO_AI_BIN", "/usr/local/bin/lumen-photo-ai")?,
            )
            .env(
                "LUMEN_ONNX_RUNTIME",
                program(
                    "LUMEN_ONNX_RUNTIME",
                    "/opt/onnxruntime/libonnxruntime.so.1.30.0",
                )?,
            )
            .env(
                "LUMEN_PHOTO_BIN",
                program("LUMEN_PHOTO_BIN", "/usr/local/bin/lumen-media")?,
            )
            .env(
                "LUMEN_PHOTO_MODELS",
                program("LUMEN_PHOTO_MODELS", "/opt/photo-models")?,
            )
            .env(
                "LUMEN_PHOTO_EDIT_MODELS",
                program("LUMEN_PHOTO_EDIT_MODELS", "/opt/photo-edit-models")?,
            )
            .env("LUMEN_OCR_LANGUAGES", languages.as_str())
            .env(
                "LUMEN_PHOTO_OCR_BIN",
                std::env::var_os("LUMEN_PHOTO_OCR_BIN")
                    .unwrap_or_else(|| "/usr/bin/tesseract".into()),
            )
            .stdin(Stdio::null())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .process_group(0)
            .kill_on_drop(true)
            .spawn()
            .map_err(|_| shown("Die sichere Fotoverarbeitung ist nicht verfügbar."))?;
        // Everything the codec started ends with this scope, protected or not.
        let _group = crate::taskexec_audio::Group::of(&child);
        let invalid = || shown("Die Bildverarbeitung lieferte ungültige Metadaten.");
        let analysis = matches!(mode, "analysis" | "analysis-source" | "words");
        let limit = if analysis { 1024 * 1024 } else { 32768 };
        let budget = if analysis {
            180
        } else {
            180 + if mime.starts_with("video/") { 900 } else { 90 }
        } + match mode {
            "enhanced" => 900,
            "ocr" | "words" => 150,
            _ => 0,
        };
        // Debug builds only: tests shorten the deadline instead of waiting minutes.
        #[cfg(debug_assertions)]
        let budget = std::env::var("LUMEN_TEST_PHOTO_BUDGET")
            .ok()
            .and_then(|seconds| seconds.parse().ok())
            .unwrap_or(budget);
        let began = Instant::now();
        let mut lines = tokio::io::BufReader::new(child.stdout.take().ok_or(Failure::Other)?);
        let mut report = None;
        loop {
            let mut line = Vec::new();
            {
                // The cap bounds memory even for an unterminated line.
                let mut bounded = (&mut lines).take(limit as u64 + 1);
                let read = bounded.read_until(b'\n', &mut line);
                tokio::pin!(read);
                loop {
                    // Withdrawn consent or a moved photo ends the codec with this scope.
                    self.guard.check().await?;
                    original(self.db, self.actor, self.owner, self.file()?).await?;
                    if began.elapsed() > Duration::from_secs(budget + 5) {
                        return Err(shown("Die Bildverarbeitung hat das Zeitlimit erreicht."));
                    }
                    if let Ok(read) =
                        tokio::time::timeout(Duration::from_millis(200), &mut read).await
                    {
                        read.map_err(other)?;
                        break;
                    }
                }
            }
            if line.is_empty() {
                break;
            }
            if line.len() > limit || !line.ends_with(b"\n") {
                return Err(invalid());
            }
            if let Some(raw) = line.strip_prefix(b"result:") {
                if report.is_some() {
                    return Err(invalid());
                }
                report = Some(serde_json::from_slice::<Value>(raw).map_err(other)?);
                continue;
            }
            let stage = match std::str::from_utf8(&line).map_err(other)?.trim() {
                "edit_source" => "Bildbearbeitung wird farbtreu und speicherschonend vorbereitet …",
                "preview_source" => "Vorschau wird speicherschonend vorbereitet …",
                "model" => "Bild wird mit lokalen Modellen bearbeitet …",
                "ocr" => "Text wird lokal erkannt …",
                _ => continue,
            };
            self.guard.progress(stage).await?;
        }
        let status = tokio::time::timeout(Duration::from_secs(3), child.wait())
            .await
            .map_err(other)?
            .map_err(other)?;
        self.guard.check().await?;
        let code = status.code().unwrap_or(-1);
        if !matches!(code, 0 | 12) {
            return Err(shown(match code {
                10 if matches!(mode, "edit" | "enhanced") => {
                    "Das Bild konnte nicht für die Bearbeitung vorbereitet werden. Das Original bleibt erhalten."
                }
                10 => {
                    "Die Bildvorschau konnte nicht erstellt werden. Prüfe Bildformat, Arbeitsspeicher und Verarbeitungszeit. Das Original bleibt erhalten."
                }
                11 => {
                    "Die lokale KI-Bearbeitung ist fehlgeschlagen. Eingabe höchstens 8 MP, Ausgabe höchstens 40 MP; prüfe Modelle und Serverspeicher."
                }
                13 => {
                    "Die Bildvorschau konnte nicht für die Anzeige aufbereitet werden. Das Original bleibt erhalten."
                }
                14 => "Die Texterkennung ist fehlgeschlagen. Prüfe Bild und lokale Sprachdaten.",
                16 => ANALYSIS_ERROR,
                15 => "Die Bildverarbeitung lieferte ungültige Metadaten.",
                124 => "Die Bildverarbeitung hat das Zeitlimit erreicht.",
                _ => "Die sichere Fotoverarbeitung ist nicht verfügbar.",
            }));
        }
        match report {
            Some(report) if report.is_object() => Ok((code, report)),
            _ => Err(invalid()),
        }
    }

    /// Preview, text recognition or an edit: validated outputs, ready for the publisher in
    /// `directory`, and the publisher's fields besides the directory.
    async fn process(&self, directory: &Path) -> Result<Value, Failure> {
        let task = self.task;
        original(self.db, self.actor, self.owner, self.file()?).await?;
        self.guard.check().await?;
        self.guard
            .progress("Foto wird auf deinem Server verarbeitet …")
            .await?;
        let work = scratch(id(&task["id"])?)?;
        let row = self.copy(work.path()).await?;
        let recipe = task.get("photo_recipe").filter(|recipe| !recipe.is_null());
        if let Some(recipe) = recipe {
            let raw = crate::file_upload::python_ascii(&crate::file_upload::python_json(recipe));
            std::fs::write(work.path().join("recipe.json"), raw).map_err(other)?;
        }
        let operation = recipe.and_then(|recipe| recipe["operation"].as_str());
        let enhanced = crate::photo_recipe::loads_model(operation);
        let mode = if task["kind"] == "photo_ocr" {
            "ocr"
        } else if enhanced {
            "enhanced"
        } else if recipe.is_some() {
            "edit"
        } else {
            "preview"
        };
        let (code, mut data) = self.codec(&row, work.path(), mode).await?;
        if code != 0 {
            return Err(shown(match data["error"].as_str() {
                Some("color_profile") => {
                    "Dieses Foto enthält ein Farbprofil oder mehr als 8 Bit Farbtiefe. Diese Bearbeitung ist noch nicht freigegeben; das Original bleibt unverändert."
                }
                Some("invalid_recipe") => {
                    "Die gewählte Bearbeitung ist ungültig oder überschreitet die Grenze für Ausschnitt oder Pinselarbeit."
                }
                Some("resource_budget") => {
                    "Für diese Bearbeitung reicht der verfügbare Arbeitsspeicher nicht aus. Das Original bleibt erhalten."
                }
                _ => {
                    "Das Bild konnte nicht verarbeitet werden. Prüfe JPEG/PNG-Datei und Serverspeicher."
                }
            }));
        }
        let keep = |name: &str, content: &[u8]| {
            std::fs::write(directory.join(name), content).map_err(other)
        };
        for kind in ["thumbnail.webp", "preview.webp"] {
            let image = output(work.path(), kind, 8 * 1024 * 1024)
                .filter(|image| {
                    image.get(..4) == Some(b"RIFF") && image.get(8..12) == Some(b"WEBP")
                })
                .ok_or_else(|| shown("Die erzeugte Bildvorschau ist ungültig."))?;
            keep(kind, &image)?;
        }
        let mut publish = json!({"playback":false,"text":null,"models":null});
        if row["mime"]
            .as_str()
            .is_some_and(|mime| mime.starts_with("video/"))
        {
            let report: Value = serde_json::from_slice(
                &std::fs::read(work.path().join("preview-source.json")).map_err(other)?,
            )
            .map_err(other)?;
            for key in ["duration_ms", "video_codec"] {
                data[key] = report.get(key).ok_or(Failure::Other)?.clone();
            }
            let playback = output(work.path(), "playback.mp4", 128 * 1024 * 1024)
                .filter(|video| !video.is_empty())
                .ok_or_else(|| shown("Die Videowiedergabe konnte nicht vorbereitet werden. Das Original bleibt erhalten."))?;
            if playback.get(4..8) != Some(b"ftyp") {
                return Err(shown("Die erzeugte Videodatei ist ungültig."));
            }
            keep("playback.mp4", &playback)?;
            publish["playback"] = json!(true);
        }
        if enhanced {
            let report: Value = output(work.path(), "model.json", 16384)
                .ok_or_else(|| shown("Ungültiger Modellbericht."))
                .and_then(|raw| serde_json::from_slice(&raw).map_err(other))?;
            let expected = if operation == Some("cutout") {
                json!({"birefnet-lite-source.onnx":"5600024376f572a557870a5eb0afb1e5961636bef4e1e22132025467d0f03333"})
            } else {
                json!({"realesr-general-x4v3.pth":"8dc7edb9ac80ccdc30c3a5dca6616509367f05fbc184ad95b731f05bece96292",
                    "realesr-general-wdn-x4v3.pth":"1641f8c4464b9f097c9fdda5589273713f67cf59f3d909e0bd688f0cee269dca"})
            };
            if report["models"] != expected
                || report["width"] != data["width"]
                || report["height"] != data["height"]
            {
                return Err(shown(
                    "Modellbericht und Bildvariante stimmen nicht überein.",
                ));
            }
            publish["models"] = expected;
        }
        if recipe.is_some() {
            let variant = output(work.path(), "variant.png", 64 * 1024 * 1024)
                .filter(|image| !image.is_empty())
                .ok_or_else(|| {
                    shown("Die Bildvariante überschreitet die Ausgabegrenze von 64 MiB.")
                })?;
            if !variant.starts_with(b"\x89PNG\r\n\x1a\n") {
                return Err(shown("Die Bildvariante ist ungültig."));
            }
            keep("variant.png", &variant)?;
        }
        if task["kind"] == "photo_ocr" {
            let failed = || {
                shown("Die Texterkennung ist fehlgeschlagen. Prüfe Bild und lokale Sprachdaten.")
            };
            let text =
                String::from_utf8(output(work.path(), "text.txt", 1024 * 1024).ok_or_else(failed)?)
                    .map_err(other)?;
            let text = text.trim();
            if text.chars().count() > 160000 {
                return Err(shown(
                    "Der erkannte Text überschreitet die Grenze von 160.000 Zeichen.",
                ));
            }
            publish["text"] = json!(text);
        }
        publish["metadata"] = data;
        Ok(publish)
    }

    /// Resolve the missing part again on restart. A backfill reads only a stored preview.
    async fn analyse(
        &self,
        stream: &mut Option<Analysis>,
        previewed: bool,
    ) -> Result<Option<Value>, Failure> {
        let file = self.file()?;
        original(self.db, self.actor, self.owner, file).await?;
        let mut tx = self.db.mcp_actor(self.actor).await?;
        let known: Option<(bool, bool)> = sqlx::query_as(
            "SELECT vector IS NULL, words IS NULL FROM photo_analysis WHERE file_id=$1",
        )
        .bind(file)
        .fetch_optional(tx.connection())
        .await?;
        tx.commit().await?;
        let part = match known {
            None => Part::Analysis,
            Some((true, _)) => Part::Vector,
            Some((false, true)) => Part::Words,
            Some((false, false)) => return Ok(None),
        };
        if part.backfill() && !previewed {
            return Err(Failure::Other);
        }
        self.guard.check().await?;
        self.guard
            .progress(match part {
                Part::Vector => "Foto wird für die Suche vorbereitet …",
                Part::Words => "Text wird lokal erkannt …",
                _ => "Personen und Motive werden lokal erkannt …",
            })
            .await?;
        let work = scratch(id(&self.task["id"])?)?;
        let row = if previewed {
            let mut tx = self.db.mcp_actor(self.actor).await?;
            let variant =
                crate::photo_media::snapshot(&mut tx, &[file], "preview", self.db.origin())
                    .await
                    .map_err(other)?
                    .remove(&file)
                    .ok_or(Failure::Other)?;
            if crate::photo_publish::owner(&variant.row)
                .map_err(other)?
                .sql()
                != self.owner.sql()
            {
                return Err(Failure::Other);
            }
            let location = tx.file_storage(variant.id).await?;
            tx.commit().await?;
            Self::store_input(work.path(), variant.row, location).await?
        } else {
            self.copy(work.path()).await?
        };
        if part == Part::Words {
            let data = self.codec(&row, work.path(), "words").await?.1;
            if !data["words"].is_string() {
                return Err(Failure::Other);
            }
            return Ok(Some(data));
        }
        let result = if self.task["photo_background"] == true || part == Part::Vector {
            let began = Instant::now();
            self.codec(&row, work.path(), "analysis-source").await?;
            if stream.is_none() {
                *stream = Some(Analysis::start(id(&self.task["id"])?)?);
            }
            let inference = stream
                .as_mut()
                .ok_or(Failure::Other)?
                .infer(work.path(), part == Part::Vector);
            tokio::pin!(inference);
            loop {
                self.guard.check().await?;
                original(self.db, self.actor, self.owner, file).await?;
                if began.elapsed() > Duration::from_secs(180) {
                    return Err(shown("Die Bildverarbeitung hat das Zeitlimit erreicht."));
                }
                if let Ok(value) =
                    tokio::time::timeout(Duration::from_millis(200), &mut inference).await
                {
                    break value?;
                }
            }
        } else {
            self.codec(&row, work.path(), "analysis").await?.1
        };
        if part == Part::Vector {
            crate::photo_vector::image(&result["vector"]).ok_or_else(|| shown(ANALYSIS_ERROR))?;
            return Ok(Some(json!({"vector":result["vector"]})));
        }
        validate(&result).map_err(shown)?;
        Ok(Some(result))
    }

    /// Run the task to its publication. The publisher settles the task itself.
    pub(crate) async fn run(
        &self,
        permissions: Option<i32>,
        began: Instant,
        stream: &mut Option<Analysis>,
    ) -> Result<Option<Uuid>, Failure> {
        let task = self.task;
        let identity = id(&task["id"])?;
        let directory = scratch(identity)?;
        let mut publish = json!({"metadata":null});
        let mut analysis = None;
        match task["kind"].as_str() {
            Some("photo_import") => {
                self.guard.check().await?;
                self.guard.progress("Fotoimport wird vorbereitet …").await?;
                let job = json!({"parent":std::process::id(),"task":identity,"generation":task["generation"]});
                // An import has no deadline of its own; its lease and consent bound it.
                let env = [(
                    "LUMEN_PHOTO_BIN",
                    program("LUMEN_PHOTO_BIN", "/usr/local/bin/lumen-media")?.into(),
                )];
                let result = isolated_mode("photo-import", &job, 7 * 24 * 3600, &env)
                    .await
                    .map_err(other)?;
                self.guard.check().await?;
                let summary = result.as_object().filter(|fields| fields.len() == 1);
                match summary.and_then(|fields| fields.get("summary")) {
                    Some(Value::String(_)) => {}
                    // It gave its photo place to who waits for one and takes its turn again.
                    Some(Value::Null) => {
                        let generation = task["generation"].as_i64().ok_or(Failure::Other)?;
                        // Leftovers carry this run's keys: they go before the task counts on.
                        let _ = cleanup(self.db, identity).await;
                        crate::taskexec_audio::queue_again(
                            self.db, self.actor, self.owner, identity, generation,
                        )
                        .await?;
                        return Ok(None);
                    }
                    _ => return Err(shown("Ungültiges Ergebnis des Fotoimports.")),
                }
            }
            Some("photo_analyze") => {
                let mut tx = self.db.mcp_actor(self.actor).await?;
                let previewed: bool =
                    sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM photos WHERE file_id=$1)")
                        .bind(self.file()?)
                        .fetch_one(tx.connection())
                        .await?;
                tx.commit().await?;
                if !previewed {
                    publish = self.process(directory.path()).await?;
                }
                analysis = self.analyse(stream, previewed).await?;
            }
            _ => publish = self.process(directory.path()).await?,
        }
        self.guard.check().await?;
        publish["parent"] = json!(std::process::id());
        publish["task"] = json!(identity);
        publish["generation"] = task["generation"].clone();
        publish["directory"] = json!(directory.path());
        publish["analysis"] = json!(analysis);
        publish["import_file"] = Value::Null;
        publish["permissions_revision"] = json!(permissions);
        // Give the clock a turn at least once per lease interval.
        let walking = task["photo_background"] == true
            && began.elapsed() < Duration::from_secs(60)
            && !crate::server_updates::hold_photos().await
            && self
                .db
                .photo_lanes(
                    Some((identity, task["kind"] == "photo_analyze")),
                    Instant::now(),
                )
                .await
                .unwrap_or(0)
                > 0;
        if walking {
            publish["continue_from"] = json!(self.file()?);
        }
        let result = isolated_mode("photo-publish", &publish, 260, &[])
            .await
            .map_err(|error| shown(error.1))?;
        if walking && result.get("next").is_some() {
            return id(&result["next"]).map(Some);
        }
        if result != json!({"completed":true}) {
            return Err(shown("Ungültiges Ergebnis der Fotoveröffentlichung."));
        }
        Ok(None)
    }
}

/// The shape of an analysis; the codec's numbers are never trusted as they come.
fn validate(data: &Value) -> Result<(), &'static str> {
    let (Some(faces), Some(categories)) = (data["faces"].as_array(), data["categories"].as_array())
    else {
        return Err("Ungültiges Analyseergebnis.");
    };
    if faces.len() > 100
        || categories.len() > 10
        || crate::photo_vector::image(&data["vector"]).is_none()
    {
        return Err("Ungültiges Analyseergebnis.");
    }
    for face in faces {
        for (key, length) in [("box", 4), ("embedding", 128)] {
            let numbers = face[key].as_array().filter(|values| {
                values.len() == length
                    && values
                        .iter()
                        .all(|v| v.as_f64().is_some_and(f64::is_finite))
            });
            if numbers.is_none() {
                return Err("Ungültiges Gesichtsergebnis.");
            }
        }
        let side = |index: usize| face["box"][index].as_f64().unwrap_or(f64::NAN);
        let (x, y, w, h) = (side(0), side(1), side(2), side(3));
        if x.min(y) < 0.0 || w.min(h) <= 0.0 || x + w > 1.001 || y + h > 1.001 {
            return Err("Ungültiger Gesichtsausschnitt.");
        }
    }
    let mut seen = std::collections::HashSet::new();
    if !categories
        .iter()
        .all(|c| seen.insert(c["category"].to_string()))
    {
        return Err("Doppelte Motive.");
    }
    for category in categories {
        let known = category["category"]
            .as_str()
            .is_some_and(|name| CATEGORIES.contains(&name));
        if !known
            || !category["confidence"]
                .as_f64()
                .is_some_and(|c| (0.0..=1.0).contains(&c))
        {
            return Err("Ungültiges Motiv.");
        }
    }
    Ok(())
}

/// A background analysis runs only while its library still wants it.
pub(crate) async fn background(
    tx: &mut crate::access::RequestTransaction,
    task: &Value,
    owner: &Owner,
) -> Result<(), Failure> {
    if task["kind"] != "photo_analyze" || task["photo_background"] != true {
        return Ok(());
    }
    let wanted: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM photo_libraries WHERE data_owner=$1::text::lumen_data_owner AND enabled AND auto_analysis FOR SHARE)")
        .bind(owner.sql())
        .fetch_one(tx.connection())
        .await?;
    if wanted {
        Ok(())
    } else {
        Err(shown(
            "Die automatische Fotoanalyse wurde für diese Bibliothek deaktiviert.",
        ))
    }
}

/// Remove what a finished or interrupted photo task left unpublished: its scratch and only
/// its own stored objects, never a guess at other orphans.
pub(crate) async fn cleanup(db: &Database, task: Uuid) -> Result<(), crate::api::ApiError> {
    if let Ok(root) = crate::photo_import_job::root()
        && let Ok(entries) = std::fs::read_dir(root)
    {
        for entry in entries.flatten() {
            let owned = entry
                .file_name()
                .to_str()
                .is_some_and(|name| name.starts_with(&format!("{task}-")));
            if owned && entry.file_type().is_ok_and(|kind| kind.is_dir()) {
                let _ = std::fs::remove_dir_all(entry.path());
            }
        }
    }
    let mut tx = db.worker_transaction().await?;
    let row: Option<(String, i32, Option<Uuid>, Option<Uuid>)> =
        sqlx::query_as("SELECT kind,generation,photo_import_id,CASE WHEN photo_background THEN media_file END FROM tasks WHERE id=$1")
            .bind(task)
            .fetch_optional(&mut *tx)
            .await?;
    let Some((kind, generation, import, background)) = row else {
        return Ok(());
    };
    let previews = |owner: Uuid| {
        ["thumbnail", "preview", "playback"].map(|part| {
            Uuid::new_v5(&owner, format!("photos:{generation}:{part}").as_bytes()).to_string()
        })
    };
    let mut keys = previews(task).to_vec();
    if let Some(source) = background {
        keys.extend(previews(Uuid::new_v5(&task, source.as_bytes())));
    }
    if kind == "photo_edit" {
        keys.push(
            Uuid::new_v5(&task, format!("photo-variant:{generation}").as_bytes()).to_string(),
        );
    }
    if kind == "photo_import" {
        let items: Vec<(i32, Option<Uuid>)> =
            sqlx::query_as("SELECT position,file_id FROM photo_import_items WHERE import_id=$1 AND (part IS NULL OR file_id IS NOT NULL)")
                .bind(import)
                .fetch_all(&mut *tx)
                .await?;
        for (position, file) in items {
            keys.push(
                Uuid::new_v5(&task, format!("import:{generation}:{position}").as_bytes())
                    .to_string(),
            );
            if let Some(file) = file {
                keys.extend(previews(Uuid::new_v5(&task, file.to_string().as_bytes())));
            }
        }
    }
    sqlx::query("INSERT INTO storage_gc(target_id,key) SELECT o.target_id,o.key FROM storage_objects o WHERE o.key=ANY($1) AND NOT EXISTS(SELECT 1 FROM files f WHERE f.storage_target=o.target_id AND coalesce(f.storage_key,f.id::text)=o.key) ON CONFLICT DO NOTHING")
        .bind(&keys)
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(())
}

/// A cancel may commit before its worker dies: once a finished photo task's lease has run
/// out it can no longer publish, and its leftovers go.
pub(crate) async fn cleanup_finished(db: &Database) -> Result<(), crate::api::ApiError> {
    let mut tx = db.worker_transaction().await?;
    let rows: Vec<Uuid> = sqlx::query_scalar("SELECT id FROM tasks WHERE kind IN ('photo_process','photo_analyze','photo_import','photo_edit','photo_ocr') AND state IN ('completed','cancelled','failed','interrupted') AND lease_until<now() ORDER BY lease_until FOR UPDATE SKIP LOCKED LIMIT 100")
        .fetch_all(&mut *tx)
        .await?;
    for task in &rows {
        cleanup(db, *task).await?;
    }
    sqlx::query("UPDATE tasks SET lease_until=NULL WHERE id=ANY($1)")
        .bind(&rows)
        .execute(&mut *tx)
        .await?;
    tx.commit().await?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn analysis_results_are_bounded_and_well_formed() {
        let face = json!({"box":[0.1,0.1,0.2,0.2],"embedding":vec![0.5; 128]});
        let mut vector = vec![0.; 768];
        vector[0] = 1.;
        let good = json!({"vector":vector,"faces":[face],"categories":[{"category":"pet","confidence":0.9}]});
        assert!(validate(&good).is_ok());
        let with = |patch: fn(&mut Value)| {
            let mut value = good.clone();
            patch(&mut value);
            validate(&value)
        };
        assert!(with(|v| v["vector"] = json!(vec![0.; 768])).is_err());
        assert!(with(|v| v["vector"] = json!(vec![1.; 767])).is_err());
        assert_eq!(
            with(|v| v["faces"] = json!("x")),
            Err("Ungültiges Analyseergebnis.")
        );
        assert_eq!(
            with(|v| v["faces"][0]["embedding"] = json!([1])),
            Err("Ungültiges Gesichtsergebnis.")
        );
        assert_eq!(
            with(|v| v["faces"][0]["box"] = json!([0.9, 0.1, 0.2, 0.2])),
            Err("Ungültiger Gesichtsausschnitt.")
        );
        assert_eq!(
            with(|v| v["categories"] =
                json!([{"category":"pet","confidence":1},{"category":"pet","confidence":0}])),
            Err("Doppelte Motive.")
        );
        assert_eq!(
            with(|v| v["categories"][0]["category"] = json!("unknown")),
            Err("Ungültiges Motiv.")
        );
        assert_eq!(
            with(|v| v["categories"][0]["confidence"] = json!(1.5)),
            Err("Ungültiges Motiv.")
        );
    }
}
