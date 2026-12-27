//! Stimmen: which Stelle of a recording belongs to which speaker (Stimme 1, 2 …), within that one
//! recording. A WeSpeaker ResNet34 speaker embedding (VoxCeleb, CC BY 4.0) runs on the image's ONNX
//! Runtime in `lumen-backend speakers`, a child behind `isolate` that reads only the job folder,
//! the model and the runtime library. Its vectors never leave that process: what remains is the
//! number of the speaker in front of each Stelle. No voice print, nothing across recordings.
use crate::{
    media_catalog,
    taskexec_audio::{digest, engine, mark, text, wav},
    taskexec_engine::{Failure, Guard},
};
use std::{
    io::{Read, Seek, SeekFrom},
    path::Path,
    process::Stdio,
    time::{Duration, Instant},
};

const FAILED: &str = "Die Stimmen der Aufnahme konnten nicht unterschieden werden.";
const LATE: &str = "Das Unterscheiden der Stimmen hat das Zeitlimit erreicht.";
const RATE: usize = 16000;
/// Stellen shorter than this carry too little voice; they take their neighbour's speaker.
const SHORTEST: usize = RATE;
/// At most this much of a long Stelle is heard (its middle); enough for the voice, bounded work.
const LONGEST: usize = 10 * RATE;
/// Average cosine similarity above which two groups of Stellen are one speaker.
const SAME: f64 = 0.5;
const MOST: usize = 9;

fn other<E>(_: E) -> Failure {
    Failure::Other
}

/// The recording's text with `**Stimme N:**` after each time mark when more than one speaker
/// speaks; otherwise the text as it is. Without the installed model, or when the separation
/// fails, the text stays without speakers: the text is what was asked for.
pub(crate) async fn label(
    directory: &Path,
    guard: &impl Guard,
    text_without: String,
    parts: Vec<(u64, u64, String)>,
) -> Result<String, Failure> {
    let Some((model, expected)) = media_catalog::speakers() else {
        return Ok(text_without);
    };
    let runtime = media_catalog::onnx_runtime();
    if text_without.is_empty() || !runtime.is_file() {
        return Ok(text_without);
    }
    if parts.len() < 2 {
        return Ok(text_without);
    }
    let pinned = model.clone();
    let actual = tokio::task::spawn_blocking(move || digest(&pinned))
        .await
        .map_err(other)??;
    if actual != expected {
        crate::worker::log("speakers.model_damaged", &model.display().to_string());
        return Ok(text_without);
    }
    let spans: Vec<(u64, u64)> = parts.iter().map(|(start, end, _)| (*start, *end)).collect();
    tokio::fs::write(
        directory.join("segments.json"),
        serde_json::to_vec(&spans).map_err(other)?,
    )
    .await
    .map_err(other)?;
    guard.progress("Stimmen werden unterschieden …").await?;
    let started = Instant::now();
    // The work grows with the Stellen, and so does the time a stuck run is given up after.
    let more = parts.len() as u64;
    let (root, program, weights, library) = (
        text(directory)?,
        text(&std::env::current_exe().map_err(other)?)?,
        text(&model)?,
        text(&runtime)?,
    );
    let run = engine(
        serde_json::json!({
            "root": root,
            "binary": program,
            "argv": [program, "speakers", root, weights, library],
            // ONNX Runtime 1.30 otherwise keeps a device identifier and an upload queue in HOME.
            "env": {"HOME": root, "LANG": "C.UTF-8", "ORT_DISABLE_TELEMETRY": "1"},
            "parent": std::process::id(),
            "chdir": true,
            "limits": {"memory": 2u64 << 30, "file": 1u64 << 20, "cpu": 1200 + 2 * more},
            "scope": {"read_only": [weights, library]},
        }),
        Stdio::null(),
        guard,
        || (started.elapsed() > Duration::from_secs(600 + more)).then_some(LATE),
        FAILED,
    )
    .await;
    match run {
        Ok(()) => {}
        Err(Failure::Shown(message)) if message == FAILED || message == LATE => {
            crate::worker::log("speakers.failed", &message);
            return Ok(text_without);
        }
        Err(failure) => return Err(failure),
    }
    let output = directory.join("speakers.json");
    if !output
        .metadata()
        .is_ok_and(|meta| meta.is_file() && meta.len() <= 1 << 20)
    {
        return Ok(text_without);
    }
    let labels: Vec<u32> =
        serde_json::from_slice(&tokio::fs::read(output).await.map_err(other)?).map_err(other)?;
    guard.check().await?;
    Ok(compose(&parts, &labels).unwrap_or(text_without))
}

/// Stellen with their speaker; `None` unless at least two speakers speak. A Stelle without a
/// speaker of its own (too short) takes the one before it, the first ones the one after.
fn compose(parts: &[(u64, u64, String)], labels: &[u32]) -> Option<String> {
    if labels.len() != parts.len() {
        return None;
    }
    let mut filled = labels.to_vec();
    let mut last = 0;
    for label in filled.iter_mut() {
        if *label == 0 {
            *label = last;
        }
        last = *label;
    }
    let first = filled.iter().copied().find(|label| *label > 0)?;
    for label in filled.iter_mut().take_while(|label| **label == 0) {
        *label = first;
    }
    let mut order: Vec<u32> = vec![];
    for label in &filled {
        if !order.contains(label) {
            order.push(*label);
        }
    }
    if order.len() < 2 {
        return None;
    }
    let lines: Vec<String> = parts
        .iter()
        .zip(&filled)
        .map(|((start, _, words), label)| {
            let number = order.iter().position(|l| l == label).unwrap_or(0) + 1;
            format!("{}**Stimme {number}:** {words}", mark(*start))
        })
        .collect();
    Some(lines.join("\n\n"))
}

/// `lumen-backend speakers DIR MODEL RUNTIME`: reads `DIR/audio.wav` (mono 16 kHz 16 bit) and
/// `DIR/segments.json` (`[[from_ms, to_ms], …]`), writes `DIR/speakers.json`: per segment the
/// number of its speaker, 0 where a segment is too short to tell.
pub fn main(arguments: &[String]) -> i32 {
    match run(arguments) {
        Ok(()) => 0,
        Err(_) => 1,
    }
}

fn run(arguments: &[String]) -> Result<(), String> {
    let [directory, model, runtime] = arguments else {
        return Err("usage".into());
    };
    let directory = Path::new(directory);
    // A long recording is not read as a whole: its head here, then one Stelle at a time.
    let mut file = std::fs::File::open(directory.join("audio.wav")).map_err(|e| e.to_string())?;
    let mut head = Vec::new();
    (&mut file)
        .take(64 * 1024)
        .read_to_end(&mut head)
        .map_err(|e| e.to_string())?;
    let audio = wav(&head).ok_or("audio")?;
    if (audio.channels, audio.width, audio.rate) != (1, 2, RATE as u32) {
        return Err("audio".into());
    }
    let length = file.metadata().map_err(|e| e.to_string())?.len();
    let count = audio.frames.min(length.saturating_sub(audio.at) / 2) as usize;
    let spans: Vec<(u64, u64)> = serde_json::from_slice(
        &std::fs::read(directory.join("segments.json")).map_err(|e| e.to_string())?,
    )
    .map_err(|e| e.to_string())?;
    if spans.len() > 10000 {
        return Err("segments".into());
    }
    let mut session = session(Path::new(model), Path::new(runtime))?;
    let banks = banks();
    let mut vectors = Vec::with_capacity(spans.len());
    for (from, to) in spans {
        let (from, to) = (
            (from as usize * RATE / 1000).min(count),
            (to as usize * RATE / 1000).min(count),
        );
        vectors.push(if to.saturating_sub(from) < SHORTEST {
            None
        } else {
            let skip = (to - from).saturating_sub(LONGEST) / 2;
            let mut bytes = vec![0; (to - from - 2 * skip) * 2];
            file.seek(SeekFrom::Start(audio.at + (from + skip) as u64 * 2))
                .and_then(|_| file.read_exact(&mut bytes))
                .map_err(|e| e.to_string())?;
            let piece: Vec<f32> = bytes
                .as_chunks::<2>()
                .0
                .iter()
                .map(|pair| f32::from(i16::from_le_bytes(*pair)))
                .collect();
            Some(embed(&mut session, &fbank(&piece, &banks))?)
        });
    }
    let labels = cluster(&vectors, SAME);
    std::fs::write(
        directory.join("speakers.json"),
        serde_json::to_vec(&labels).map_err(|e| e.to_string())?,
    )
    .map_err(|e| e.to_string())
}

fn session(model: &Path, runtime: &Path) -> Result<ort::session::Session, String> {
    use ort::session::{Session, builder::GraphOptimizationLevel};
    if std::env::var_os("ORT_DISABLE_TELEMETRY").is_none_or(|value| value != "1") {
        return Err("ORT_DISABLE_TELEMETRY=1 is required".into());
    }
    let environment = ort::init_from(runtime)
        .map_err(|e| e.to_string())?
        .with_name("lumen-speakers")
        .with_telemetry(false)
        .build()
        .map_err(|e| e.to_string())?;
    (|| -> ort::Result<Session> {
        Session::builder(&environment)?
            .with_optimization_level(GraphOptimizationLevel::All)?
            .with_intra_threads(2)?
            .with_inter_threads(1)?
            .with_execution_providers([ort::ep::CPU::default().build()])?
            .commit_from_file(model)
    })()
    .map_err(|e| e.to_string())
}

/// The speaker vector of one piece, normalised to length one.
fn embed(
    session: &mut ort::session::Session,
    (features, frames): &(Vec<f32>, usize),
) -> Result<Vec<f32>, String> {
    let input = session.inputs()[0].name().to_owned();
    let tensor = ort::value::TensorRef::from_array_view(([1usize, *frames, MELS], &features[..]))
        .map_err(|e| e.to_string())?;
    let outputs = session
        .run(vec![(input, ort::session::SessionInputValue::from(tensor))])
        .map_err(|e| e.to_string())?;
    let (_, vector) = outputs[0]
        .try_extract_tensor::<f32>()
        .map_err(|e| e.to_string())?;
    let norm = vector
        .iter()
        .map(|v| f64::from(*v).powi(2))
        .sum::<f64>()
        .sqrt();
    if vector.is_empty() || !norm.is_finite() || norm == 0.0 {
        return Err("vector".into());
    }
    Ok(vector
        .iter()
        .map(|v| (f64::from(*v) / norm) as f32)
        .collect())
}

/// Average-linkage grouping of the vectors: two groups merge while their average cosine
/// similarity is at least `same`, and at most `MOST` groups remain. Speakers are numbered from 1
/// in order of their first Stelle; 0 marks a Stelle without a vector.
fn cluster(vectors: &[Option<Vec<f32>>], same: f64) -> Vec<u32> {
    let items: Vec<usize> = (0..vectors.len())
        .filter(|i| vectors[*i].is_some())
        .collect();
    let n = items.len();
    let dot = |a: usize, b: usize| -> f64 {
        let (Some(x), Some(y)) = (&vectors[items[a]], &vectors[items[b]]) else {
            return 0.0;
        };
        x.iter()
            .zip(y)
            .map(|(p, q)| f64::from(*p) * f64::from(*q))
            .sum()
    };
    // O(n³) average linkage over at most a few hundred Stellen; a heap once recordings grow.
    let mut sums: Vec<Vec<f64>> = (0..n)
        .map(|a| (0..n).map(|b| dot(a, b)).collect())
        .collect();
    let mut members: Vec<Vec<usize>> = (0..n).map(|a| vec![a]).collect();
    let mut alive: Vec<bool> = vec![true; n];
    loop {
        let live: Vec<usize> = (0..n).filter(|a| alive[*a]).collect();
        let mut best: Option<(f64, usize, usize)> = None;
        for (i, &a) in live.iter().enumerate() {
            for &b in &live[i + 1..] {
                let average = sums[a][b] / (members[a].len() * members[b].len()) as f64;
                if best.is_none_or(|(score, ..)| average > score) {
                    best = Some((average, a, b));
                }
            }
        }
        let Some((score, a, b)) = best else { break };
        if score < same && live.len() <= MOST {
            break;
        }
        let row = sums[b].clone();
        for (c, value) in row.into_iter().enumerate() {
            sums[a][c] += value;
            let merged = sums[a][c];
            sums[c][a] = merged;
        }
        let moved = std::mem::take(&mut members[b]);
        members[a].extend(moved);
        alive[b] = false;
    }
    let mut group = vec![usize::MAX; vectors.len()];
    for (index, list) in members.iter().enumerate() {
        for &item in list {
            group[items[item]] = index;
        }
    }
    let mut order: Vec<usize> = vec![];
    group
        .iter()
        .map(|&g| {
            if g == usize::MAX {
                return 0;
            }
            let position = order.iter().position(|o| *o == g).unwrap_or_else(|| {
                order.push(g);
                order.len() - 1
            });
            position as u32 + 1
        })
        .collect()
}

// Kaldi filter bank features as WeSpeaker computes them (torchaudio.compliance.kaldi.fbank with
// 80 mel bins, 25 ms frames every 10 ms, Hamming window, no dither, samples in the 16-bit range),
// then the mean of each bin over the piece is subtracted.
const MELS: usize = 80;
const FRAME: usize = 400;
const SHIFT: usize = 160;
const PADDED: usize = 512;

/// Triangular mel filters over the 257 power bins (the Nyquist bin has weight 0).
fn banks() -> Vec<Vec<(usize, f64)>> {
    let mel = |f: f64| 1127.0 * (1.0 + f / 700.0).ln();
    let (low, high) = (mel(20.0), mel(RATE as f64 / 2.0));
    let delta = (high - low) / (MELS + 1) as f64;
    (0..MELS)
        .map(|bin| {
            let (left, center) = (low + bin as f64 * delta, low + (bin + 1) as f64 * delta);
            let right = center + delta;
            (0..PADDED / 2)
                .filter_map(|k| {
                    let m = mel(k as f64 * RATE as f64 / PADDED as f64);
                    let weight = ((m - left) / (center - left)).min((right - m) / (right - center));
                    (weight > 0.0).then_some((k, weight))
                })
                .collect()
        })
        .collect()
}

fn fbank(samples: &[f32], banks: &[Vec<(usize, f64)>]) -> (Vec<f32>, usize) {
    let frames = if samples.len() < FRAME {
        0
    } else {
        1 + (samples.len() - FRAME) / SHIFT
    };
    let window: Vec<f64> = (0..FRAME)
        .map(|n| 0.54 - 0.46 * (2.0 * std::f64::consts::PI * n as f64 / (FRAME - 1) as f64).cos())
        .collect();
    let mut features = vec![0f32; frames * MELS];
    let (mut re, mut im) = (vec![0f64; PADDED], vec![0f64; PADDED]);
    for f in 0..frames {
        let frame = &samples[f * SHIFT..f * SHIFT + FRAME];
        let mean = frame.iter().map(|v| f64::from(*v)).sum::<f64>() / FRAME as f64;
        re.fill(0.0);
        im.fill(0.0);
        for n in 0..FRAME {
            let current = f64::from(frame[n]) - mean;
            let previous = f64::from(frame[n.saturating_sub(1)]) - mean;
            re[n] = (current - 0.97 * previous) * window[n];
        }
        fft(&mut re, &mut im);
        for (bin, filter) in banks.iter().enumerate() {
            let energy: f64 = filter
                .iter()
                .map(|(k, weight)| weight * (re[*k] * re[*k] + im[*k] * im[*k]))
                .sum();
            features[f * MELS + bin] = energy.max(f64::from(f32::EPSILON)).ln() as f32;
        }
    }
    for bin in 0..MELS {
        let mean = (0..frames)
            .map(|f| f64::from(features[f * MELS + bin]))
            .sum::<f64>()
            / frames.max(1) as f64;
        for f in 0..frames {
            features[f * MELS + bin] -= mean as f32;
        }
    }
    (features, frames)
}

/// In-place radix-2 FFT of a power-of-two length.
fn fft(re: &mut [f64], im: &mut [f64]) {
    let n = re.len();
    let mut j = 0;
    for i in 1..n {
        let mut bit = n >> 1;
        while j & bit != 0 {
            j ^= bit;
            bit >>= 1;
        }
        j |= bit;
        if i < j {
            re.swap(i, j);
            im.swap(i, j);
        }
    }
    let mut length = 2;
    while length <= n {
        let angle = -2.0 * std::f64::consts::PI / length as f64;
        for start in (0..n).step_by(length) {
            for k in 0..length / 2 {
                let (wr, wi) = ((angle * k as f64).cos(), (angle * k as f64).sin());
                let (a, b) = (start + k, start + k + length / 2);
                let (xr, xi) = (re[b] * wr - im[b] * wi, re[b] * wi + im[b] * wr);
                re[b] = re[a] - xr;
                im[b] = im[a] - xi;
                re[a] += xr;
                im[a] += xi;
            }
        }
        length <<= 1;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn fft_matches_the_definition() {
        let signal: Vec<f64> = (0..16).map(|i| ((i * 7 % 5) as f64) - 2.0).collect();
        let (mut re, mut im) = (signal.clone(), vec![0.0; 16]);
        fft(&mut re, &mut im);
        for k in 0..16 {
            let (mut r, mut i) = (0.0, 0.0);
            for (n, x) in signal.iter().enumerate() {
                let a = -2.0 * std::f64::consts::PI * (k * n) as f64 / 16.0;
                r += x * a.cos();
                i += x * a.sin();
            }
            assert!(
                (re[k] - r).abs() < 1e-9 && (im[k] - i).abs() < 1e-9,
                "bin {k}"
            );
        }
    }

    #[test]
    fn a_tone_lights_its_mel_band_and_each_band_is_centred() {
        let tone: Vec<f32> = (0..RATE)
            .map(|i| {
                (8000.0 * (2.0 * std::f64::consts::PI * 1000.0 * i as f64 / RATE as f64).sin())
                    as f32
            })
            .collect();
        let (features, frames) = fbank(&tone, &banks());
        assert_eq!(frames, 1 + (RATE - FRAME) / SHIFT);
        for bin in 0..MELS {
            let mean: f32 =
                (0..frames).map(|f| features[f * MELS + bin]).sum::<f32>() / frames as f32;
            assert!(mean.abs() < 1e-3, "bin {bin} keeps its mean");
        }
        // Before the mean is taken off, the band around 1 kHz carries by far the most energy.
        let banks = banks();
        let mel = |f: f64| 1127.0 * (1.0 + f / 700.0).ln();
        let delta = (mel(8000.0) - mel(20.0)) / 81.0;
        let expected = ((mel(1000.0) - mel(20.0)) / delta).round() as usize - 1;
        let k = (1000.0 * PADDED as f64 / RATE as f64).round() as usize;
        let best = (0..MELS)
            .max_by(|a, b| {
                let w = |bin: usize| {
                    banks[bin]
                        .iter()
                        .find(|(i, _)| *i == k)
                        .map_or(0.0, |(_, w)| *w)
                };
                w(*a).total_cmp(&w(*b))
            })
            .unwrap();
        assert!(best.abs_diff(expected) <= 1, "{best} vs {expected}");
    }

    #[test]
    fn vectors_group_by_similarity_and_number_by_first_stelle() {
        let v = |x: f32, y: f32| {
            let n = (x * x + y * y).sqrt();
            Some(vec![x / n, y / n])
        };
        let vectors = vec![
            v(1.0, 0.1),
            None,
            v(0.1, 1.0),
            v(0.9, 0.2),
            v(0.2, 0.9),
            None,
        ];
        assert_eq!(cluster(&vectors, SAME), vec![1, 0, 2, 1, 2, 0]);
        assert_eq!(cluster(&[v(1.0, 0.0), v(0.9, 0.1)], SAME), vec![1, 1]);
        assert_eq!(cluster(&[None, None], SAME), vec![0, 0]);
        // Never more than MOST speakers, however different.
        let many: Vec<_> = (0..12)
            .map(|i| {
                let mut e = vec![0.0f32; 12];
                e[i] = 1.0;
                Some(e)
            })
            .collect();
        assert!(
            cluster(&many, SAME)
                .iter()
                .all(|l| (1..=MOST as u32).contains(l))
        );
    }

    #[test]
    fn speakers_stand_after_the_time_mark_only_when_there_are_two() {
        let parts = vec![
            (0, 900, "Hallo".to_owned()),
            (1000, 1200, "Ja".to_owned()),
            (61000, 62000, "Weiter".to_owned()),
        ];
        assert_eq!(
            compose(&parts, &[2, 0, 1]).unwrap(),
            "[00:00] **Stimme 1:** Hallo\n\n[00:01] **Stimme 1:** Ja\n\n[01:01] **Stimme 2:** Weiter"
        );
        assert_eq!(
            compose(&parts, &[0, 3, 3]).unwrap_or_default(),
            String::new(),
            "one speaker is a dictation"
        );
        assert!(compose(&parts, &[0, 0, 0]).is_none());
        assert!(compose(&parts, &[1, 2]).is_none());
    }
}
