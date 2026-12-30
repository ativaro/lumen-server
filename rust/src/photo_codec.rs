//! Internal worker command. Every step is a child behind `isolate` with its own budgets: the
//! image's codec programs, the raster step and the photo models (`lumen-photo-ai`).
use rustix::process::{Signal, getppid, set_parent_process_death_signal};
use serde_json::{Value, json};
use std::{
    env,
    fs::{File, OpenOptions},
    io::{self, Read, Write},
    path::{Path, PathBuf},
    process::Stdio,
    time::Duration,
};
use tokio::{process::Command, time::timeout};

const CONFIG: i32 = 125;
fn program(name: &str) -> Result<PathBuf, i32> {
    let path = PathBuf::from(env::var_os(name).ok_or(CONFIG)?);
    path.is_absolute().then_some(path).ok_or(CONFIG)
}
fn report(path: &Path, max: u64) -> Result<std::io::Take<File>, i32> {
    let fd = rustix::fs::open(
        path,
        rustix::fs::OFlags::RDONLY | rustix::fs::OFlags::NOFOLLOW | rustix::fs::OFlags::NONBLOCK,
        rustix::fs::Mode::empty(),
    )
    .map_err(|_| 15)?;
    let file = File::from(fd);
    let meta = file.metadata().map_err(|_| 15)?;
    if !meta.is_file() || meta.len() > max {
        return Err(15);
    }
    Ok(file.take(max + 1))
}
/// ffprobe prints numbers as text.
fn number(value: &Value) -> Option<f64> {
    value
        .as_f64()
        .or_else(|| value.as_str()?.trim().parse().ok())
}
pub(crate) const ANALYSIS_LIMITS: [u64; 2] = [1 << 20, 150];

fn command(
    launcher: &str,
    dir: &str,
    argv: &[&str],
    mut env: Value,
    read_only: &[&str],
    limits: [u64; 3],
) -> Command {
    env["HOME"] = json!(dir);
    env["LANG"] = json!("C.UTF-8");
    let request = lumen_isolate::arguments(&json!({
        "root": dir,"binary": argv[0],"argv": argv,"env": env,
        "parent": std::process::id(),"chdir": true,
        "limits": {"memory": limits[0], "file": limits[1], "cpu": limits[2]},
        "scope": {"read_only": read_only},
    }));
    let mut child = Command::new(launcher);
    child.args(request).env_clear();
    child
}

pub(crate) fn model_command(
    launcher: &str,
    dir: &str,
    mode: &str,
    [ai, models, runtime]: [&str; 3],
    limits: [u64; 2],
) -> Command {
    command(
        launcher,
        dir,
        &[ai, mode, dir, models],
        json!({"LUMEN_ONNX_RUNTIME": runtime, "ORT_DISABLE_TELEMETRY": "1"}),
        &[models, runtime],
        [6 << 30, limits[0], limits[1]],
    )
}
struct Job<'a> {
    root: &'a Path,
    dir: &'a str,
    kind: &'a str,
    mime: &'a str,
    launcher: &'a str,
}
impl Job<'_> {
    fn stage(&self, stage: &str) -> Result<(), i32> {
        println!("{stage}");
        io::stdout().flush().map_err(|_| CONFIG)
    }
    /// Launch only through the same isolated command, including a long-lived model.
    async fn native(
        &self,
        output: &str,
        argv: &[&str],
        env: Value,
        limits: [u64; 3],
        seconds: u64,
        error: i32,
    ) -> Result<(), i32> {
        self.isolated(
            output,
            command(self.launcher, self.dir, argv, env, &[], limits),
            seconds,
            error,
        )
        .await
    }
    async fn isolated(
        &self,
        output: &str,
        mut command: Command,
        seconds: u64,
        error: i32,
    ) -> Result<(), i32> {
        let log = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(self.root.join(output))
            .map_err(|_| CONFIG)?;
        let mut child = command
            .stdin(Stdio::null())
            .stdout(log)
            .stderr(Stdio::null())
            .kill_on_drop(true)
            .spawn()
            .map_err(|_| error)?;
        match timeout(Duration::from_secs(seconds), child.wait()).await {
            Ok(Ok(status)) if status.success() => Ok(()),
            Ok(_) => Err(error),
            Err(_) => {
                let _ = child.kill().await;
                Err(124)
            }
        }
    }
    /// `lumen-photo-ai <command> <dir> <models>`: the models folder `variable` names and the ONNX
    /// Runtime library are all it reads beside the job folder. `limits` as for `isolated`, with
    /// 6 GiB of address space.
    async fn models(
        &self,
        output: &str,
        command: &str,
        variable: &str,
        limits: [u64; 2],
        seconds: u64,
        error: i32,
    ) -> Result<(), i32> {
        let paths = [
            program("LUMEN_PHOTO_AI_BIN")?,
            program(variable)?,
            program("LUMEN_ONNX_RUNTIME")?,
        ];
        let [ai, models, runtime] = paths.each_ref().map(|path| path.to_str());
        let (ai, models, runtime) = (
            ai.ok_or(CONFIG)?,
            models.ok_or(CONFIG)?,
            runtime.ok_or(CONFIG)?,
        );
        self.isolated(
            output,
            model_command(
                self.launcher,
                self.dir,
                command,
                [ai, models, runtime],
                limits,
            ),
            seconds,
            error,
        )
        .await
    }
    /// The raster step (`photo_raster`): working raster or WebP delivery. Its codec programs
    /// write full pixels into the job folder before the bounded raster exists.
    async fn raster(&self, output: &str, mode: &str, error: i32) -> Result<(), i32> {
        self.native(
            output,
            &[self.launcher, "photo-raster", self.dir, self.mime, mode],
            json!({"TMPDIR": self.dir, "OMP_NUM_THREADS": "2"}),
            [2 << 30, 512 << 20, 60],
            90,
            error,
        )
        .await
    }
    /// Offline, bounded video decoding; only a poster, an MP4 and their description leave it.
    async fn video(&self) -> Result<(), i32> {
        let path = |name: &str| format!("{}/{name}", self.dir);
        let original = path("original");
        // Closed demuxer/protocol lists prevent playlists and external references.
        let source = [
            "-protocol_whitelist",
            "file",
            "-format_whitelist",
            "mov,matroska,webm,avi",
            "-threads",
            "2",
            "-i",
            &original,
        ];
        let limits = [2 << 30, 128 << 20, 900];
        let probe = [
            &["/usr/bin/ffprobe", "-v", "error"],
            &source[..],
            &[
                "-select_streams",
                "v:0",
                "-show_entries",
                "stream=width,height,codec_name:stream_tags=rotate:stream_side_data=rotation:format=duration",
                "-of",
                "json",
            ],
        ]
        .concat();
        self.native("probe.json", &probe, json!({}), limits, 30, 10)
            .await?;
        let listing = report(&self.root.join("probe.json"), 16384).map_err(|_| 10)?;
        let listing: Value = serde_json::from_reader(listing).map_err(|_| 10)?;
        let stream = &listing["streams"][0];
        let (Some(mut width), Some(mut height)) =
            (stream["width"].as_u64(), stream["height"].as_u64())
        else {
            return Err(10);
        };
        let duration = match &listing["format"]["duration"] {
            Value::Null => 0.0,
            value => number(value).ok_or(10)?,
        };
        if width.min(height) == 0 || !duration.is_finite() || duration < 0.0 {
            return Err(10);
        }
        let mut rotation = match &stream["tags"]["rotate"] {
            Value::Null => Some(0.0),
            value => number(value),
        };
        for side in stream["side_data_list"].as_array().into_iter().flatten() {
            if !side["rotation"].is_null() {
                rotation = number(&side["rotation"]);
            }
        }
        let rotation = rotation.filter(|turn| turn.is_finite()).ok_or(10)?;
        if (rotation.round_ties_even() as i64).rem_euclid(180) == 90 {
            (width, height) = (height, width);
        }
        let common = [
            &[
                "/usr/bin/ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-filter_threads",
                "2",
            ],
            &source[..],
            &[
                "-map",
                "0:v:0",
                "-map_metadata",
                "-1",
                "-map_chapters",
                "-1",
                "-sn",
                "-dn",
            ],
        ]
        .concat();
        let (seek, poster, playback) = (
            (duration / 10.0).min(1.0).to_string(),
            path("preview-source.png"),
            path("playback.mp4"),
        );
        let still = [
            &common[..],
            &[
                "-ss",
                &seek,
                "-frames:v",
                "1",
                "-vf",
                "scale=w='max(1,min(iw*sar,min(2048,2048*dar)))':h='max(1,ow/dar)',setsar=1",
                "-threads",
                "2",
                &poster,
            ],
        ]
        .concat();
        self.native("poster.log", &still, json!({}), limits, 60, 10)
            .await?;
        let film = [
            &common[..],
            &[
                "-map",
                "0:a:0?",
                "-vf",
                "scale=w='max(2,trunc(min(iw*sar,min(1920,1080*dar))/2)*2)':h='max(2,trunc(ow/dar/2)*2)',setsar=1",
                "-c:v",
                "libx264",
                "-threads",
                "2",
                "-preset",
                "veryfast",
                "-crf",
                "23",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-b:a",
                "128k",
                "-movflags",
                "+faststart",
                &playback,
            ],
        ]
        .concat();
        self.native("playback.log", &film, json!({}), limits, 840, 10)
            .await?;
        let codec: String = stream["codec_name"]
            .as_str()
            .unwrap_or("")
            .chars()
            .take(64)
            .collect();
        let metadata = format!(
            r#"{{"width": {width}, "height": {height}, "format": "video", "duration_ms": {}, "video_codec": {}}}"#,
            (duration * 1000.0).round_ties_even() as u64,
            Value::from(codec)
        );
        std::fs::write(self.root.join("preview-source.json"), metadata).map_err(|_| 10)
    }
    // A broken tag must never cost the photo its preview. Keep the child report
    // separate from the renderer, including for formats it never sees (RAW, video).
    async fn metadata(&self) -> Value {
        let key = "capture.json";
        if self.raster(key, "metadata", 10).await.is_ok()
            && let Ok(input) = report(&self.root.join(key), 16384)
            && let Ok(Value::Object(fields)) = serde_json::from_reader(input)
        {
            return Value::Object(fields);
        }
        json!({})
    }

    async fn recognize(&self, source: &str, threads: &str) -> Result<(), i32> {
        // Offline Tesseract with bounded CPU and memory.
        let ocr = program("LUMEN_PHOTO_OCR_BIN")?;
        self.stage("ocr")?;
        // Named by the worker, for the person who asked.
        let languages = env::var("LUMEN_OCR_LANGUAGES").map_err(|_| CONFIG)?;
        self.native(
            "text.txt",
            &[
                ocr.to_str().ok_or(CONFIG)?,
                &format!("{}/{source}", self.dir),
                "stdout",
                "-l",
                &languages,
                "--psm",
                "3",
            ],
            json!({"OMP_THREAD_LIMIT": threads}),
            [1 << 30, 1 << 20, 120],
            150,
            14,
        )
        .await?;
        Ok(())
    }

    async fn work(&self) -> Result<(), i32> {
        if self.kind == "metadata" {
            println!("result:{}", self.metadata().await);
            return Ok(());
        }
        let media = program("LUMEN_PHOTO_BIN")?;
        let dir = self.dir;
        if matches!(self.kind, "analysis" | "enhanced") {
            // The photo models need their program, library and folder; nothing starts without them.
            program("LUMEN_PHOTO_AI_BIN")?;
            program("LUMEN_ONNX_RUNTIME")?;
            program(match self.kind {
                "analysis" => "LUMEN_PHOTO_MODELS",
                _ => "LUMEN_PHOTO_EDIT_MODELS",
            })?;
        }
        if matches!(self.kind, "analysis" | "analysis-source" | "words") {
            // Faces (dlib) and categories (SigLIP 2 image encoder on ONNX Runtime) of the raster.
            self.stage("analysis_source")?;
            self.raster("decode.log", "analysis", 16).await?;
            if self.kind == "words" {
                self.recognize("analysis-source.png", "1").await?;
                let mut text = String::new();
                report(&self.root.join("text.txt"), 1 << 20)?
                    .read_to_string(&mut text)
                    .map_err(|_| 14)?;
                let words = text.trim().chars().take(20_000).collect::<String>();
                println!("result:{}", json!({"words":words}));
                return Ok(());
            }
            if self.kind == "analysis-source" {
                println!("result:{{}}");
                return Ok(());
            }
            self.stage("analysis")?;
            let limits = ANALYSIS_LIMITS;
            self.models(
                "result.json",
                "analysis",
                "LUMEN_PHOTO_MODELS",
                limits,
                180,
                16,
            )
            .await?;
            let data: serde_json::Value =
                serde_json::from_reader(report(&self.root.join("result.json"), 512 * 1024)?)
                    .map_err(|_| 16)?;
            println!("result:{data}");
            return Ok(());
        }
        let mut delivered = false;
        if matches!(self.kind, "edit" | "enhanced") {
            self.stage("edit_source")?;
            self.raster("decode.log", "edit", 10).await?;
        } else {
            self.stage("preview_source")?;
            if self.mime.starts_with("video/") {
                self.video().await?;
            } else if self.kind == "preview"
                && matches!(self.mime, "image/jpeg" | "image/heic" | "image/heif")
            {
                self.raster("display.json", "display", 10).await?;
                delivered = std::fs::metadata(self.root.join("display.json"))
                    .map_err(|_| 15)?
                    .len()
                    > 0;
            } else {
                self.raster("decode.log", "preview", 10).await?;
            }
        }
        if self.kind == "enhanced" {
            // Cutout (BiRefNet_lite) or upscale/restore (Real-ESRGAN) of the raster: `variant.png`.
            self.stage("model")?;
            let limits = [64 << 20, 900];
            self.models(
                "model.json",
                "edit",
                "LUMEN_PHOTO_EDIT_MODELS",
                limits,
                900,
                11,
            )
            .await?;
            std::fs::rename(
                self.root.join("recipe.json"),
                self.root.join("applied-recipe.json"),
            )
            .map_err(|_| CONFIG)?;
        }
        if self.kind == "ocr" {
            File::create_new(self.root.join("ocr.request")).map_err(|_| CONFIG)?;
        }
        // Offline renderer, restricted to this job folder and its fixed binary.
        let media = media.to_str().ok_or(CONFIG)?;
        let source = if self.kind == "enhanced" {
            "variant.png"
        } else {
            "original"
        };
        let megabytes: u64 = if matches!(self.kind, "edit" | "ocr") {
            64
        } else {
            8
        };
        self.stage("render")?;
        let render = if delivered {
            Ok(())
        } else {
            self.native(
                "metadata.json",
                &[media, &format!("{dir}/{source}"), dir],
                json!({"GOMAXPROCS": "2", "GOMEMLIMIT": "512MiB"}),
                [2 << 30, megabytes << 20, 60],
                90,
                12,
            )
            .await
        };
        if render == Err(124) {
            return Err(124);
        }
        let file = report(
            &self.root.join(if delivered {
                "display.json"
            } else {
                "metadata.json"
            }),
            16384,
        )?;
        let parsed = serde_json::from_reader(file);
        let mut v: serde_json::Value = match (parsed, render) {
            (Ok(value), _) => value,
            (Err(_), Err(12)) => serde_json::Value::Null,
            _ => return Err(15),
        };
        if let Err(code) = render {
            if code == 12 {
                println!(
                    "result:{}",
                    serde_json::json!({"error":v["error"].as_str()})
                );
            }
            return Err(code);
        }
        if !matches!(
            v["format"].as_str(),
            Some(
                "jpeg"
                    | "png"
                    | "gif"
                    | "bmp"
                    | "tiff"
                    | "webp"
                    | "heif"
                    | "avif"
                    | "jxl"
                    | "raw"
                    | "video"
            )
        ) || !["width", "height"]
            .iter()
            .all(|k| v[k].as_u64().is_some_and(|n| n > 0))
        {
            return Err(15);
        }
        let capture = self.metadata().await;
        for key in [
            "captured_local",
            "captured_utc",
            "latitude",
            "longitude",
            "make",
            "model",
        ] {
            if let Some(value) = capture.get(key) {
                v[key] = value.clone();
            } else if let Some(fields) = v.as_object_mut() {
                fields.remove(key);
            }
        }
        println!("result:{v}");
        self.stage("delivery")?;
        if !delivered {
            self.raster("delivery.log", "delivery", 13).await?;
        }
        if self.kind == "ocr" {
            self.recognize("ocr.png", "2").await?;
        }
        Ok(())
    }
}
pub async fn run(args: &[String]) -> Result<(), i32> {
    let [dir, expected, kind, mime] = args else {
        return Err(CONFIG);
    };
    set_parent_process_death_signal(Some(Signal::KILL)).map_err(|_| CONFIG)?;
    let actual = getppid().ok_or(CONFIG)?.as_raw_nonzero().get();
    if expected.parse::<i32>().map_err(|_| CONFIG)? != actual {
        return Err(CONFIG);
    }
    let root = Path::new(dir);
    if !root.is_absolute()
        || !matches!(
            kind.as_str(),
            "preview"
                | "edit"
                | "enhanced"
                | "ocr"
                | "analysis"
                | "analysis-source"
                | "words"
                | "metadata"
        )
        || !super::photo_catalog::FORMATS.iter().any(|v| v.1 == mime)
            && !super::photo_catalog::ALIASES.iter().any(|v| v.0 == mime)
        || !std::fs::symlink_metadata(root.join("original")).is_ok_and(|m| m.is_file())
    {
        return Err(CONFIG);
    }
    let launcher = env::current_exe().map_err(|_| CONFIG)?;
    Job {
        root,
        dir,
        kind,
        mime,
        launcher: launcher.to_str().ok_or(CONFIG)?,
    }
    .work()
    .await
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn report_reader_remains_bounded_if_the_file_grows() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("result.json");
        std::fs::write(&path, b"{}").unwrap();
        let mut input = report(&path, 8).unwrap();
        let mut writer = OpenOptions::new().append(true).open(path).unwrap();
        writer.write_all(&[b' '; 128]).unwrap();
        let mut bytes = Vec::new();
        input.read_to_end(&mut bytes).unwrap();
        assert_eq!(bytes.len(), 9);
    }
}
