//! encoder: the memory search's sentence encoder (paraphrase-multilingual-MiniLM-L12-v2, int8 ONNX).
//! The implementation is the crate shared with the desktop (`shared/sentence-encoder`); this module
//! names the bundle's files, verifies their checksums and bounds the thread count
//! (`LUMEN_MEMORY_THREADS`). Vectors equal the retired Python encoder's bit for bit.
use sha2::{Digest, Sha256};
use std::path::Path;

pub(crate) use lumen_sentence_encoder::{DIMENSIONS, Encoder};
pub(crate) const RUNTIME: &str = "runtime/libonnxruntime.so.1.30.0";
/// Bundle files and their SHA-256; the library is the one from the pinned onnxruntime 1.30.0 wheel.
pub(crate) const FILES: [(&str, &str); 3] = [
    (
        "model/model.onnx",
        "98a01d88b7de996cdea58c32ca71208c09968d143798814b2ea09d3439dc334f",
    ),
    (
        "model/tokenizer.json",
        "2c3387be76557bd40970cec13153b3bbf80407865484b209e655e5e4729076b8",
    ),
    (
        RUNTIME,
        "c902c70b3003c0e99fada202f37478c515ae9bba7944c2b2abd0017bae0c82ed",
    ),
];

fn failed<E: std::fmt::Display>(error: E) -> String {
    error.to_string()
}

pub(crate) fn sha256(path: &Path) -> Result<String, String> {
    use std::io::Read;
    let mut file = std::fs::File::open(path).map_err(failed)?;
    let (mut digest, mut block) = (Sha256::new(), vec![0; 1 << 20]);
    loop {
        match file.read(&mut block).map_err(failed)? {
            0 => break,
            size => digest.update(&block[..size]),
        }
    }
    Ok(digest
        .finalize()
        .iter()
        .map(|b| format!("{b:02x}"))
        .collect())
}

/// `LUMEN_MEMORY_THREADS`: ONNX Runtime threads for one fragment (default 1, at most 8).
pub(crate) fn threads() -> usize {
    std::env::var("LUMEN_MEMORY_THREADS")
        .ok()
        .and_then(|v| v.parse().ok())
        .unwrap_or(1usize)
        .clamp(1, 8)
}

/// The bundle's encoder, after every file matched its checksum.
pub(crate) fn load(home: &Path, threads: usize) -> Result<Encoder, String> {
    for (name, expected) in FILES {
        if sha256(&home.join(name))? != expected {
            return Err(format!("Memory model checksum mismatch: {name}"));
        }
    }
    Encoder::load(
        &home.join("model/model.onnx"),
        &home.join("model/tokenizer.json"),
        &home.join(RUNTIME),
        threads,
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Fixed German/English/emoji/long/empty texts against vectors of the retired Python encoder.
    /// Runs with `LUMEN_TEST_MEMORY_HOME` pointing at a bundle (model/ and runtime/).
    #[test]
    fn vectors_match_the_python_reference() {
        let Some(home) = std::env::var_os("LUMEN_TEST_MEMORY_HOME").filter(|h| !h.is_empty())
        else {
            return;
        };
        let fixture: serde_json::Value =
            serde_json::from_str(include_str!("../tests/fixtures/memory_encoder.json")).unwrap();
        let started = std::time::Instant::now();
        let mut encoder = load(Path::new(&home), threads()).unwrap();
        let loaded = started.elapsed();
        let mut worst = 0f32;
        let mut windows = 0;
        for (text, expected) in fixture["texts"]
            .as_array()
            .unwrap()
            .iter()
            .zip(fixture["expected"].as_array().unwrap())
        {
            let text = text.as_str().unwrap();
            let vectors = encoder.encode(text, 0).unwrap();
            let reference = expected["vectors"].as_array().unwrap();
            assert_eq!(vectors.len(), reference.len(), "{text:?}");
            for (vector, reference) in vectors.iter().zip(reference) {
                let bytes = base64::Engine::decode(
                    &base64::engine::general_purpose::STANDARD,
                    reference.as_str().unwrap(),
                )
                .unwrap();
                for (value, chunk) in vector.iter().zip(bytes.as_chunks::<4>().0) {
                    let reference = f32::from_le_bytes(*chunk);
                    worst = worst.max((value - reference).abs());
                }
                windows += 1;
            }
            for (position, reference) in expected["excerpts"].as_array().unwrap().iter().enumerate()
            {
                assert_eq!(
                    encoder.excerpt(text, position).unwrap(),
                    reference.as_str().unwrap()
                );
            }
        }
        // Warm pass for the latency record (compare `warm_seconds` of the Python reference run).
        let texts = fixture["texts"].as_array().unwrap();
        let started = std::time::Instant::now();
        for text in texts {
            encoder.encode(text.as_str().unwrap(), 0).unwrap();
        }
        let warm = started.elapsed();
        let peak = std::fs::read_to_string("/proc/self/status").unwrap_or_default();
        let peak = peak.lines().find(|l| l.starts_with("VmHWM")).unwrap_or("");
        eprintln!(
            "memory encoder: {windows} windows, max deviation {worst:e}, load {loaded:?}, warm pass {warm:?} ({:?} per text, {:?} per window), {peak}",
            warm / texts.len() as u32,
            warm / windows
        );
        assert!(worst <= 1e-6, "max deviation {worst:e}");
    }
}
