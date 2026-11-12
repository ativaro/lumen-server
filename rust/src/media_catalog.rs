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
    voice: Voice,
}
#[derive(Deserialize)]
struct Speech {
    version: String,
    filename: String,
    model_size: u64,
}
#[derive(Deserialize)]
struct Voice {
    version: String,
    models: Vec<(String, u64, String)>,
    languages: Vec<String>,
}
static CATALOG: LazyLock<Catalog> = LazyLock::new(|| {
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
fn binary(variable: &str, default: &str) -> bool {
    std::env::var_os(variable)
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(default))
        .is_file()
}
pub(crate) fn speech_ready() -> bool {
    binary("LUMEN_WHISPER_BIN", "/usr/local/bin/whisper-cli")
        && file(
            &root("speech-models").join(&CATALOG.speech.filename),
            CATALOG.speech.model_size,
        )
}
pub(crate) fn language(value: &str) -> bool {
    CATALOG.voice.languages.iter().any(|l| l == value)
}
fn voice_files_ready() -> bool {
    binary("LUMEN_TTS_BIN", "/usr/local/bin/llama-tts")
        && CATALOG
            .voice
            .models
            .iter()
            .all(|(name, size, _)| file(&root("voice-models").join(name), *size))
}
fn voice_resources() -> bool {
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
pub(crate) fn voice_ready() -> bool {
    voice_files_ready() && voice_resources()
}
pub(crate) fn speech_status() -> Value {
    json!({
        "ready": speech_ready(),
        "engine": format!("whisper.cpp {}", CATALOG.speech.version),
        "model": "small-q5_1",
        "download_bytes": CATALOG.speech.model_size,
        "local": true,
    })
}
pub(crate) fn voice_status() -> Value {
    json!({
        "ready": voice_files_ready(),
        "resources": voice_resources(),
        "engine": format!("llama.cpp {}", CATALOG.voice.version),
        "download_bytes": CATALOG.voice.models.iter().map(|(_, size, _)| size).sum::<u64>(),
        "languages": CATALOG.voice.languages,
        "local": true,
    })
}
