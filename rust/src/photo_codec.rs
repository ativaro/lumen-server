//! Internal worker command. Native programs start behind `isolate`; the Python decoders keep their
//! own launchers with the same sandbox and budgets.
use rustix::process::{Signal, getppid, set_parent_process_death_signal};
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
struct Job<'a> {
    root: &'a Path,
    kind: &'a str,
    mime: &'a str,
    parent: String,
}
impl Job<'_> {
    async fn step(
        &self,
        stage: &'static str,
        output: &str,
        python: &Path,
        args: &[&str],
        seconds: u64,
        error: i32,
    ) -> Result<(), i32> {
        let log = OpenOptions::new()
            .write(true)
            .create_new(true)
            .open(self.root.join(output))
            .map_err(|_| CONFIG)?;
        println!("{stage}");
        io::stdout().flush().map_err(|_| CONFIG)?;
        let mut child = Command::new(python)
            .args(args)
            .env_clear()
            .env("PATH", "/usr/local/bin:/usr/bin:/bin")
            .env("HOME", self.root)
            .env("TMPDIR", self.root)
            .env("USER", "lumen")
            .env("LOGNAME", "lumen")
            .env("LANG", "C.UTF-8")
            .env("PYTHONDONTWRITEBYTECODE", "1")
            .env("OMP_NUM_THREADS", "2")
            .env("OPENBLAS_NUM_THREADS", "1")
            .env("HF_HUB_OFFLINE", "1")
            .env("TRANSFORMERS_OFFLINE", "1")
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
    async fn work(&self) -> Result<(), i32> {
        let ai = program("LUMEN_PHOTO_AI_PYTHON")?;
        let media = program("LUMEN_PHOTO_BIN")?;
        let dir = self.root.to_str().ok_or(CONFIG)?;
        let parent = self.parent.as_str();
        if self.kind == "analysis" {
            let models = program("LUMEN_PHOTO_MODELS")?;
            self.step(
                "analysis",
                "result.json",
                &ai,
                &[
                    "-m",
                    "server.photo_inference",
                    dir,
                    models.to_str().ok_or(CONFIG)?,
                    parent,
                    self.mime,
                ],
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
        let video = self.mime.starts_with("video/");
        if matches!(self.kind, "edit" | "enhanced") {
            self.step(
                "edit_source",
                "decode.log",
                &ai,
                &["-m", "server.photo_decode", dir, parent, self.mime, "edit"],
                90,
                10,
            )
            .await?;
        } else if video {
            self.step(
                "preview_source",
                "decode.log",
                &ai,
                &["-m", "server.photo_video_exec", dir, parent],
                900,
                10,
            )
            .await?;
        } else {
            self.step(
                "preview_source",
                "decode.log",
                &ai,
                &["-m", "server.photo_decode", dir, parent, self.mime],
                90,
                10,
            )
            .await?;
        }
        if self.kind == "enhanced" {
            let models = program("LUMEN_PHOTO_EDIT_MODELS")?;
            self.step(
                "model",
                "model.json",
                &ai,
                &[
                    "-m",
                    "server.photo_edit_inference",
                    dir,
                    models.to_str().ok_or(CONFIG)?,
                    parent,
                ],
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
        let launcher = env::current_exe().map_err(|_| CONFIG)?;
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
        let request = lumen_isolate::arguments(&serde_json::json!({
            "root": dir,
            "binary": media,
            "argv": [media, self.root.join(source).to_str().ok_or(CONFIG)?, dir],
            "env": {"HOME": dir, "LANG": "C.UTF-8", "GOMAXPROCS": "2", "GOMEMLIMIT": "512MiB"},
            "parent": std::process::id(),
            "chdir": true,
            "limits": {"memory": 2u64 << 30, "file": megabytes << 20, "cpu": 60},
        }));
        let render = self
            .step(
                "render",
                "metadata.json",
                &launcher,
                &[&request[0], &request[1]],
                90,
                12,
            )
            .await;
        if render == Err(124) {
            return Err(124);
        }
        let file = report(&self.root.join("metadata.json"), 16384)?;
        let parsed = serde_json::from_reader(file);
        let v: serde_json::Value = match (parsed, render) {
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
        println!("result:{v}");
        io::stdout().flush().map_err(|_| CONFIG)?;
        self.step(
            "delivery",
            "delivery.log",
            &ai,
            &[
                "-m",
                "server.photo_decode",
                dir,
                parent,
                self.mime,
                "delivery",
            ],
            90,
            13,
        )
        .await?;
        if self.kind == "ocr" {
            // Offline Tesseract with bounded CPU and memory.
            let ocr = program("LUMEN_PHOTO_OCR_BIN")?;
            let ocr = ocr.to_str().ok_or(CONFIG)?;
            let picture = self.root.join("ocr.png");
            let request = lumen_isolate::arguments(&serde_json::json!({
                "root": dir,
                "binary": ocr,
                "argv": [ocr, picture.to_str().ok_or(CONFIG)?, "stdout", "-l", "deu+eng", "--psm", "3"],
                "env": {"HOME": dir, "LANG": "C.UTF-8", "OMP_THREAD_LIMIT": "2"},
                "parent": std::process::id(),
                "chdir": true,
                "limits": {"memory": 1u64 << 30, "file": 1u64 << 20, "cpu": 120},
            }));
            self.step(
                "ocr",
                "text.txt",
                &launcher,
                &[&request[0], &request[1]],
                150,
                14,
            )
            .await?;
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
            "preview" | "edit" | "enhanced" | "ocr" | "analysis"
        )
        || !super::photo_catalog::FORMATS.iter().any(|v| v.1 == mime)
            && !super::photo_catalog::ALIASES.iter().any(|v| v.0 == mime)
        || !std::fs::symlink_metadata(root.join("original")).is_ok_and(|m| m.is_file())
    {
        return Err(CONFIG);
    }
    Job {
        root,
        kind,
        mime,
        parent: std::process::id().to_string(),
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
