//! `lumen-photo-ai analysis <dir> <models>`: faces and categories of `<dir>/analysis-source.png`
//! (the raster step's upright sRGB picture) as one JSON line on standard output:
//! `{"faces": [{"box": [x, y, w, h], "embedding": [128 numbers]}], "categories": [{"category", "confidence"}]}`.
//! `lumen-photo-ai check <models>`: the encoder's numeric self-check, run by the image build.
//!
//! `LUMEN_ONNX_RUNTIME` names the ONNX Runtime library, and `ORT_DISABLE_TELEMETRY=1` must be set:
//! the 1.30 library otherwise writes a device identifier and an upload queue below HOME. lumen-backend
//! starts the program behind `isolate`: offline, the job folder writable, models and library
//! read-only, bounded memory and time.
#![deny(unsafe_code)]
mod clip;
mod faces;
mod pillow;

use pillow::Rgb;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{fs::File, io::BufReader, path::Path};

/// dlib's models, pinned to the upstream bytes (`deploy/fetch_photo_models.py` fetches them).
const LANDMARKS: (&str, &str) = (
    "shape_predictor_5_face_landmarks.dat",
    "c4b1e9804792707d3a405c2c16a80a20269e6675021f64a41d30fffafbc41888",
);
const FACE_MODEL: (&str, &str) = (
    "dlib_face_recognition_resnet_model_v1.dat",
    "55533b28a95800a551ba546ba62fe69625c7e95a7061c338adffead08719da30",
);
/// The LAION weights `clip-image.onnx` and the text features were made from.
const CLIP_SOURCE: &str = "ac4f8c4b88af6d963118cbf40ad93176d092abbedfcb752601ae1866352656e6";
/// The raster step's bound.
const PIXELS: u64 = 8_000_000;

fn hex(bytes: &[u8]) -> String {
    Sha256::digest(bytes)
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect()
}

fn verified(models: &Path, (name, expected): (&str, &str)) -> Result<Vec<u8>, String> {
    let bytes = std::fs::read(models.join(name)).map_err(|_| format!("Missing model {name}"))?;
    if hex(&bytes) != expected {
        return Err(format!("Model checksum mismatch: {name}"));
    }
    Ok(bytes)
}

struct Categories {
    encoder: clip::Encoder,
    keys: Vec<String>,
    /// Text features of the categories' prompts.
    text: Vec<Vec<f32>>,
    /// PyTorch's image features of the self-check picture.
    probe: Vec<f32>,
}

/// `clip.json` is written by the image build (`deploy/convert_photo_clip.py`): the export is not
/// pinned upstream, so its checksum is the one recorded there, bound to the pinned weights.
fn categories(models: &Path) -> Result<Categories, String> {
    let runtime = std::env::var_os("LUMEN_ONNX_RUNTIME").ok_or("LUMEN_ONNX_RUNTIME is not set")?;
    if std::env::var_os("ORT_DISABLE_TELEMETRY").is_none_or(|value| value != "1") {
        return Err("ORT_DISABLE_TELEMETRY=1 is required".into());
    }
    let manifest: Value = serde_json::from_slice(
        &std::fs::read(models.join("clip.json")).map_err(|_| "Missing model clip.json")?,
    )
    .map_err(|_| "Invalid clip.json")?;
    let (keys, prompts): (Vec<String>, Vec<String>) = clip::categories().into_iter().unzip();
    if manifest["source_sha256"] != CLIP_SOURCE || manifest["prompts"] != json!(prompts) {
        return Err("clip.json belongs to other weights or prompts".into());
    }
    let expected = manifest["model_sha256"]
        .as_str()
        .ok_or("Invalid clip.json")?;
    let model = verified(models, ("clip-image.onnx", expected))?;
    let text = clip::vectors(&manifest["text"], keys.len())?;
    let probe = clip::vectors(&json!([manifest["probe"]]), 1)?.remove(0);
    Ok(Categories {
        encoder: clip::Encoder::load(Path::new(&runtime), &model)?,
        keys,
        text,
        probe,
    })
}

/// 8-bit RGB of the PNG, as Pillow's `convert('RGB')`: alpha is dropped, grey repeated.
fn picture(path: &Path) -> Result<Rgb, String> {
    fn failed<E>(_: E) -> String {
        "Invalid picture".into()
    }
    let mut decoder = png::Decoder::new(BufReader::new(File::open(path).map_err(failed)?));
    decoder.set_transformations(png::Transformations::normalize_to_color8());
    let mut reader = decoder.read_info().map_err(failed)?;
    let (width, height) = reader.info().size();
    if u64::from(width) * u64::from(height) > PIXELS {
        return Err("Picture too large".into());
    }
    let mut buffer = vec![0; reader.output_buffer_size().ok_or("Picture too large")?];
    let frame = reader.next_frame(&mut buffer).map_err(failed)?;
    let step = frame.color_type.samples();
    let colour = matches!(frame.color_type, png::ColorType::Rgb | png::ColorType::Rgba);
    let data = buffer[..frame.buffer_size()]
        .chunks_exact(step)
        .flat_map(|pixel| {
            if colour {
                [pixel[0], pixel[1], pixel[2]]
            } else {
                [pixel[0]; 3]
            }
        })
        .collect();
    Ok(Rgb {
        width: width as usize,
        height: height as usize,
        data,
    })
}

fn analysis(directory: &Path, models: &Path) -> Result<Value, String> {
    verified(models, LANDMARKS)?;
    verified(models, FACE_MODEL)?;
    let image = pillow::thumbnail(picture(&directory.join("analysis-source.png"))?, 1600);
    let (width, height) = (image.width as i64, image.height as i64);
    let found = faces::detect(
        &image,
        &models.join(LANDMARKS.0),
        &models.join(FACE_MODEL.0),
    )?;
    let faces: Vec<Value> = found
        .iter()
        .filter_map(|face| {
            let [left, top, right, bottom] = face.rectangle;
            let (x, y) = (left.max(0), top.max(0));
            let (right, bottom) = ((right + 1).min(width), (bottom + 1).min(height));
            let relative = |part: i64, whole: i64| part as f64 / whole as f64;
            (right > x && bottom > y).then(|| {
                json!({
                    "box": [relative(x, width), relative(y, height),
                            relative(right - x, width), relative(bottom - y, height)],
                    "embedding": face.embedding.iter().map(|v| f64::from(*v)).collect::<Vec<f64>>(),
                })
            })
        })
        .collect();
    let mut clip = categories(models)?;
    let features = clip.encoder.features(&clip::pixels(&image))?;
    let scores: Vec<f32> = clip
        .text
        .iter()
        .map(|row| clip::cosine(&features, row))
        .collect();
    Ok(json!({"faces": faces, "categories": clip::select(&clip.keys, &scores)}))
}

/// The exported encoder must give the features PyTorch gave the image build for the same picture.
fn check(models: &Path) -> Result<Value, String> {
    let mut clip = categories(models)?;
    let features = clip.encoder.features(&clip::pixels(&clip::probe()))?;
    let cosine = clip::cosine(&features, &clip.probe);
    if cosine < 0.9999 {
        return Err(format!(
            "Encoder differs from its reference: cosine {cosine}"
        ));
    }
    Ok(json!({"cosine": cosine}))
}

fn main() {
    let arguments: Vec<String> = std::env::args().skip(1).collect();
    let arguments: Vec<&str> = arguments.iter().map(String::as_str).collect();
    let result = match arguments[..] {
        ["analysis", directory, models] => analysis(Path::new(directory), Path::new(models)),
        ["check", models] => check(Path::new(models)),
        _ => Err("Usage: lumen-photo-ai analysis DIR MODELS | check MODELS".into()),
    };
    match result {
        Ok(value) => println!("{value}"),
        Err(message) => {
            eprintln!("{message}");
            std::process::exit(1);
        }
    }
}
