//! Shared pinned model metadata; readiness does not download or execute weights.
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    path::{Path, PathBuf},
    sync::LazyLock,
};

#[derive(Deserialize)]
struct Catalog {
    speech: Speech,
    speakers: Speakers,
    voice: Voice,
}
/// The speaker embedding that tells the speakers of one recording apart (`speakers.rs`).
#[derive(Deserialize)]
struct Speakers {
    model_url: String,
    filename: String,
    model_size: u64,
    model_hash: String,
}
#[derive(Deserialize)]
struct Speech {
    version: String,
    model_url: String,
    filename: String,
    model_size: u64,
    model_hash: String,
}
#[derive(Deserialize)]
struct Voice {
    version: String,
    base_url: String,
    models: Vec<(String, u64, String)>,
    languages: Vec<String>,
}
static CATALOG: LazyLock<Catalog> = LazyLock::new(|| {
    // Debug builds only: tests pin tiny synthetic models instead of the real weights.
    #[cfg(debug_assertions)]
    if let Some(catalog) = std::env::var_os("LUMEN_TEST_MEDIA_MODELS")
        .and_then(|path| std::fs::read_to_string(path).ok())
        .and_then(|raw| serde_json::from_str(&raw).ok())
    {
        return catalog;
    }
    serde_json::from_str(include_str!("../../server/media_models.json"))
        .expect("checked built-in media catalog")
});

fn root(directory: &str) -> PathBuf {
    std::env::var_os("LUMEN_DATA")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(".runtime/data"))
        .join(directory)
}
fn file(path: &Path, size: u64) -> bool {
    path.metadata()
        .is_ok_and(|m| m.is_file() && m.len() == size)
}
fn program(variable: &str, default: &str) -> PathBuf {
    std::env::var_os(variable)
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(default))
}
/// The image carries each speech program twice (deploy/Dockerfile): the build for AVX2, FMA, F16C and BMI2, and next to
/// it `-sse42`, which needs none of them.
fn fitting(path: &str) -> String {
    #[cfg(target_arch = "x86_64")]
    if !(is_x86_feature_detected!("avx2")
        && is_x86_feature_detected!("fma")
        && is_x86_feature_detected!("f16c")
        && is_x86_feature_detected!("bmi2"))
    {
        return format!("{path}-sse42");
    }
    path.to_owned()
}
fn recognizer() -> PathBuf {
    program("LUMEN_WHISPER_BIN", &fitting("/usr/local/bin/whisper-cli"))
}
fn speaker() -> PathBuf {
    program("LUMEN_TTS_BIN", &fitting("/usr/local/bin/llama-tts"))
}
/// The scratch root of running recognitions or renderings, next to the model folders.
pub(crate) fn jobs(directory: &str) -> PathBuf {
    root(directory)
}
/// The pinned recognizer: program, model and the model's expected digest.
pub(crate) fn speech() -> (PathBuf, PathBuf, &'static str) {
    (
        recognizer(),
        root("speech-models").join(&CATALOG.speech.filename),
        &CATALOG.speech.model_hash,
    )
}
/// The pinned voice: program and each model file with its expected digest.
pub(crate) fn voice() -> (PathBuf, Vec<(PathBuf, &'static str)>) {
    (
        speaker(),
        CATALOG
            .voice
            .models
            .iter()
            .map(|(name, _, hash)| (root("voice-models").join(name), hash.as_str()))
            .collect(),
    )
}

/// One pinned model file to install: destination, address, exact size and digest.
pub(crate) struct Download {
    pub path: PathBuf,
    pub url: String,
    pub size: u64,
    pub hash: &'static str,
}
pub(crate) fn speech_download() -> Download {
    Download {
        path: root("speech-models").join(&CATALOG.speech.filename),
        url: CATALOG.speech.model_url.clone(),
        size: CATALOG.speech.model_size,
        hash: &CATALOG.speech.model_hash,
    }
}
pub(crate) fn voice_downloads() -> Vec<Download> {
    CATALOG
        .voice
        .models
        .iter()
        .map(|(name, size, hash)| Download {
            path: root("voice-models").join(name),
            url: format!("{}{name}", CATALOG.voice.base_url),
            size: *size,
            hash,
        })
        .collect()
}

/// The installed speaker model and its expected digest; `None` until it is installed.
pub(crate) fn speakers() -> Option<(PathBuf, &'static str)> {
    let path = root("speech-models").join(&CATALOG.speakers.filename);
    file(&path, CATALOG.speakers.model_size).then_some((path, CATALOG.speakers.model_hash.as_str()))
}
pub(crate) fn speakers_download() -> Download {
    Download {
        path: root("speech-models").join(&CATALOG.speakers.filename),
        url: CATALOG.speakers.model_url.clone(),
        size: CATALOG.speakers.model_size,
        hash: &CATALOG.speakers.model_hash,
    }
}
/// The image's ONNX Runtime library, the one the photo models use.
pub(crate) fn onnx_runtime() -> PathBuf {
    program(
        "LUMEN_ONNX_RUNTIME",
        "/opt/onnxruntime/libonnxruntime.so.1.30.0",
    )
}

pub(crate) fn speech_ready() -> bool {
    recognizer().is_file()
        && file(
            &root("speech-models").join(&CATALOG.speech.filename),
            CATALOG.speech.model_size,
        )
}
pub(crate) fn language(value: &str) -> bool {
    CATALOG.voice.languages.iter().any(|l| l == value)
}
fn voice_files_ready() -> bool {
    speaker().is_file()
        && CATALOG
            .voice
            .models
            .iter()
            .all(|(name, size, _)| file(&root("voice-models").join(name), *size))
}
/// What speech needs of the worker, and the one sentence where it may use less.
pub(crate) const VOICE_MEMORY: u64 = 6 << 30;
pub(crate) const VOICE_MEMORY_SHORT: &str = "Die Sprachausgabe geht auf diesem Server noch nicht: Lumen darf hier weniger als die nötigen 6 GB Arbeitsspeicher nutzen.";

/// A size as Compose writes it („4g“, „6144m“, „4GiB“, bytes); „0“ sets no limit.
fn size(text: &str) -> Option<u64> {
    let text = text.trim().to_ascii_lowercase();
    let text = text.strip_suffix('b').unwrap_or(&text);
    let text = text.strip_suffix('i').unwrap_or(text);
    let unit = text
        .find(|c: char| "kmgt".contains(c))
        .unwrap_or(text.len());
    let power = match &text[unit..] {
        "" => 0,
        "k" => 1,
        "m" => 2,
        "g" => 3,
        "t" => 4,
        _ => return None,
    };
    let number: f64 = text[..unit].trim().parse().ok()?;
    Some((number * 1024_f64.powi(power)) as u64).filter(|bytes| *bytes > 0)
}

fn host_large_enough() -> bool {
    std::fs::read_to_string("/proc/meminfo")
        .ok()
        .and_then(|text| {
            text.lines().find_map(|line| {
                line.strip_prefix("MemTotal:")?
                    .split_whitespace()
                    .next()?
                    .parse::<u64>()
                    .ok()
            })
        })
        .is_some_and(|kb| kb >= 8 * 1024 * 1024)
}

/// Why this server cannot speak, said to whoever asks; `None`: it can, once the voice is there. The host needs 8 GB,
/// and the limit of the worker (`LUMEN_WORKER_MEMORY` of the Compose file) must leave it what speech needs. Where no
/// limit is named (the chart), the worker asks its control group (`taskexec_audio`).
pub(crate) fn voice_lacks() -> Option<&'static str> {
    if !host_large_enough() {
        return Some("Die lokale Sprachausgabe benötigt mindestens 8 GB Server-RAM.");
    }
    std::env::var("LUMEN_WORKER_MEMORY")
        .ok()
        .and_then(|limit| size(&limit))
        .is_some_and(|bytes| bytes < VOICE_MEMORY)
        .then_some(VOICE_MEMORY_SHORT)
}
pub(crate) fn voice_ready() -> bool {
    voice_files_ready() && voice_lacks().is_none()
}
pub(crate) fn speech_status() -> Value {
    json!({
        "ready": speech_ready(),
        "engine": format!("whisper.cpp {}", CATALOG.speech.version),
        "model": "small-q5_1",
        "download_bytes": CATALOG.speech.model_size,
        "local": true,
        "speakers": speakers().is_some(),
        "speakers_bytes": CATALOG.speakers.model_size,
    })
}
pub(crate) fn voice_status() -> Value {
    let lacks = voice_lacks();
    json!({
        "ready": voice_files_ready(),
        "resources": lacks.is_none(),
        "lacks": lacks,
        // Where the administration finds the limit, where the limit is the reason.
        "setting": (lacks == Some(VOICE_MEMORY_SHORT)).then_some("LUMEN_WORKER_MEMORY"),
        "engine": format!("llama.cpp {}", CATALOG.voice.version),
        "download_bytes": CATALOG.voice.models.iter().map(|(_, size, _)| size).sum::<u64>(),
        "languages": CATALOG.voice.languages,
        "local": true,
    })
}

#[cfg(test)]
mod tests {
    /// Against the kernel's own list of the processor, on every computer the tests run on.
    #[test]
    fn speech_programs_fit_the_processor() {
        let processor = std::fs::read_to_string("/proc/cpuinfo").unwrap();
        let ending = if ["avx2", "fma", "f16c", "bmi2"]
            .iter()
            .all(|flag| processor.split_whitespace().any(|word| word == *flag))
        {
            ""
        } else {
            "-sse42"
        };
        for (program, name) in [
            (super::speech().0, "whisper-cli"),
            (super::voice().0, "llama-tts"),
        ] {
            let expected = format!("/usr/local/bin/{name}{ending}");
            assert_eq!(program, std::path::Path::new(&expected));
        }
    }

    #[test]
    fn a_memory_limit_is_read_as_compose_writes_it() {
        let size = super::size;
        for four in ["4g", "4G", "4gb", "4GiB", "4096m", "4294967296", " 4 g "] {
            assert_eq!(size(four), Some(4 << 30), "{four}");
        }
        assert_eq!(size("1.5g"), Some(3 << 29));
        for none in ["", "0", "much", "4x"] {
            assert_eq!(size(none), None, "{none}");
        }
    }
}
