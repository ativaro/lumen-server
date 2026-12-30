//! `lumen-photo-ai analysis <dir> <models>`: faces and categories of `<dir>/analysis-source.png`
//! (the raster step's upright sRGB picture) as one JSON line on standard output:
//! `{"faces": [{"box": [x, y, w, h], "embedding": [128 numbers]}], "categories": [{"category", "confidence"}], "vector": [768 numbers]}`.
//! `lumen-photo-ai stream <dir> <models>`: one fresh raster per input line, one task per process.
//! A receipt followed by " vector" asks for just the image vector, without face detection.
//! `lumen-photo-ai text <dir> <models>`: ready, then one receipt and JSON string per input line.
//! `lumen-photo-ai shrink <source> <models>`: build the compact text model and table.
//! `lumen-photo-ai edit <dir> <models>`: the editing models on `<dir>/edit-source.png` (`edit.rs`).
//! `lumen-photo-ai check <models>`: the numeric self-check of the models in that folder, run by the
//! image build.
//!
//! `LUMEN_ONNX_RUNTIME` names the ONNX Runtime library, and `ORT_DISABLE_TELEMETRY=1` must be set:
//! the 1.30 library otherwise writes a device identifier and an upload queue below HOME. lumen-backend
//! starts the program behind `isolate`: offline, the job folder writable, models and library
//! read-only, bounded memory and time.
#![deny(unsafe_code)]
mod edit;
mod faces;
mod model;
mod pillow;
mod shrink;
mod siglip;
mod table;
mod text;

use model::verified;
use pillow::Picture;
use serde_json::{Value, json};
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
/// The raster step's bound.
const PIXELS: u64 = 8_000_000;

/// 8-bit RGB of the PNG, as Pillow's `convert('RGB')`: alpha is dropped, grey repeated.
fn picture(path: &Path) -> Result<Picture, String> {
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
    Ok(Picture {
        width: width as usize,
        height: height as usize,
        channels: 3,
        data,
    })
}

fn verify_faces(models: &Path) -> Result<(), String> {
    verified(models, LANDMARKS)?;
    verified(models, FACE_MODEL)?;
    Ok(())
}

fn analysis(
    image: &Picture,
    models: &Path,
    classifier: &mut siglip::Classifier,
) -> Result<Value, String> {
    let (width, height) = (image.width as i64, image.height as i64);
    let found = faces::detect(image, &models.join(LANDMARKS.0), &models.join(FACE_MODEL.0))?;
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
    let (categories, vector) = classifier.predict(image)?;
    Ok(json!({"faces": faces, "categories": categories, "vector":vector}))
}

fn raster(directory: &Path) -> Result<Picture, String> {
    Ok(pillow::thumbnail(
        picture(&directory.join("analysis-source.png"))?,
        1600,
    ))
}

/// A receipt ties every reply to exactly the raster the worker just put in place.
/// EOF, a broken picture or a model error ends this task's process.
fn stream(directory: &Path, models: &Path) -> Result<(), String> {
    use std::io::{self, Write};
    let mut classifier = siglip::Classifier::load(models)?;
    let mut faces_verified = false;
    for request in io::stdin().lines() {
        let receipt = request.map_err(|e| e.to_string())?;
        let image = raster(directory)?;
        let (receipt, result) = if let Some(id) = receipt.strip_suffix(" vector") {
            (id, json!({"vector": classifier.vector(&image)?}))
        } else {
            if !faces_verified {
                verify_faces(models)?;
                faces_verified = true;
            }
            (receipt.as_str(), analysis(&image, models, &mut classifier)?)
        };
        println!("{receipt} {result}");
        io::stdout().flush().map_err(|e| e.to_string())?;
    }
    Ok(())
}

/// Compare the packaged models with their reference outputs.
fn check(models: &Path) -> Result<Value, String> {
    if models.join("edit.json").exists() {
        return edit::check(models);
    }
    if models.join(text::MODEL.0).exists() {
        return text::check(models);
    }
    siglip::check(models)
}

fn main() {
    let arguments: Vec<String> = std::env::args().skip(1).collect();
    let arguments: Vec<&str> = arguments.iter().map(String::as_str).collect();
    let result = match arguments[..] {
        ["shrink", source, models] => shrink::run(Path::new(source), Path::new(models))
            .map(|()| json!({"model": text::MODEL.0})),
        ["text", _, models] => match text::stream(Path::new(models)) {
            Ok(()) => return,
            Err(error) => Err(error),
        },
        ["prepare", models] => siglip::prepare(Path::new(models)),
        ["analysis", directory, models] => {
            let models = Path::new(models);
            verify_faces(models).and_then(|()| {
                let mut classifier = siglip::Classifier::load(models)?;
                analysis(&raster(Path::new(directory))?, models, &mut classifier)
            })
        }
        ["stream", directory, models] => match stream(Path::new(directory), Path::new(models)) {
            Ok(()) => return,
            Err(error) => Err(error),
        },
        ["edit", directory, models] => edit::run(Path::new(directory), Path::new(models)),
        ["check", models] => check(Path::new(models)),
        _ => Err(
            "Usage: lumen-photo-ai analysis|stream|text|edit DIR MODELS | check MODELS | \
             prepare MODELS | shrink SOURCE MODELS"
                .into(),
        ),
    };
    match result {
        Ok(value) => println!("{value}"),
        Err(message) => {
            eprintln!("{message}");
            std::process::exit(1);
        }
    }
}
