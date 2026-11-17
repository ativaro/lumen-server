//! Categories: the picture's CLIP ViT-B/32 image features (ONNX Runtime) against the text features
//! of the ten fixed prompts, which the image build computed with the same weights (`clip.json`).
use crate::pillow::{self, Rgb};
use ort::session::{Session, builder::GraphOptimizationLevel};
use serde_json::{Value, json};
use std::path::Path;

pub const SIDE: usize = 224;
const DIMENSIONS: usize = 512;
/// open_clip's mean and deviation for this model (OpenAI CLIP), as written there.
#[allow(clippy::excessive_precision)]
const MEAN: [f32; 3] = [0.48145466, 0.4578275, 0.40821073];
#[allow(clippy::excessive_precision)]
const DEVIATION: [f32; 3] = [0.26862954, 0.26130258, 0.27577711];

/// Category keys with their prompts, in the order of the scores. The image build reads the same file.
pub fn categories() -> Vec<(String, String)> {
    serde_json::from_str(include_str!("categories.json")).expect("categories.json")
}

/// The three best categories with a cosine score of at least 0.18; a pet that is not the best
/// one needs 0.20.
pub fn select(keys: &[String], scores: &[f32]) -> Vec<Value> {
    let mut ranked: Vec<(&String, f32)> = keys.iter().zip(scores.iter().copied()).collect();
    ranked.sort_by(|a, b| b.1.total_cmp(&a.1));
    ranked
        .iter()
        .take(3)
        .enumerate()
        .filter(|(rank, (key, score))| {
            let score = f64::from(*score);
            score >= 0.18 && !(*key == "pet" && *rank > 0 && score < 0.20)
        })
        .map(|(_, (key, score))| {
            // Four decimal places of the float32 score, rounded as Python's round().
            let confidence: f64 = format!("{:.4}", f64::from(*score)).parse().unwrap_or(0.0);
            json!({"category": key, "confidence": confidence})
        })
        .collect()
}

/// open_clip's preprocessing, first half: shorter side to 224 (bicubic), centre crop.
pub fn crop(image: &Rgb) -> Rgb {
    let (w, h) = (image.width, image.height);
    let (width, height) = if w <= h {
        (SIDE, SIDE * h / w)
    } else {
        (SIDE * w / h, SIDE)
    };
    let small = pillow::resize(image, width, height);
    // torchvision's centre crop rounds half a pixel to the even position.
    let offset = |size: usize| ((size - SIDE) as f64 / 2.0).round_ties_even() as usize;
    let (left, top) = (offset(width), offset(height));
    let data = (top..top + SIDE)
        .flat_map(|y| &small.data[(y * width + left) * 3..(y * width + left + SIDE) * 3])
        .copied()
        .collect();
    Rgb {
        width: SIDE,
        height: SIDE,
        data,
    }
}

/// Second half: the three colour planes, normalised.
pub fn pixels(image: &Rgb) -> Vec<f32> {
    let cropped = crop(image);
    let mut planes = vec![0f32; 3 * SIDE * SIDE];
    for (index, pixel) in cropped.data.as_chunks::<3>().0.iter().enumerate() {
        for channel in 0..3 {
            planes[channel * SIDE * SIDE + index] =
                (f32::from(pixel[channel]) / 255.0 - MEAN[channel]) / DEVIATION[channel];
        }
    }
    planes
}

/// The fixed picture of the encoder's self-check; `deploy/convert_photo_clip.py` builds the same.
pub fn probe() -> Rgb {
    let data = (0..SIDE * SIDE * 3)
        .map(|index| {
            let (pixel, channel) = (index / 3, index % 3);
            ((pixel / SIDE * 7 + pixel % SIDE * 13 + channel * 31) % 256) as u8
        })
        .collect();
    Rgb {
        width: SIDE,
        height: SIDE,
        data,
    }
}

fn unit(mut vector: Vec<f32>) -> Vec<f32> {
    let norm = vector.iter().map(|v| v * v).sum::<f32>().sqrt();
    vector.iter_mut().for_each(|v| *v /= norm);
    vector
}

pub fn cosine(a: &[f32], b: &[f32]) -> f32 {
    a.iter().zip(b).map(|(a, b)| a * b).sum()
}

pub struct Encoder(Session);

impl Encoder {
    /// `runtime`: the ONNX Runtime library; `model`: the verified bytes of `clip-image.onnx`.
    pub fn load(runtime: &Path, model: &[u8]) -> Result<Encoder, String> {
        let environment = ort::init_from(runtime)
            .map_err(|e| e.to_string())?
            .with_name("lumen-photo-ai")
            .with_telemetry(false)
            .build()
            .map_err(|e| e.to_string())?;
        (|| -> ort::Result<Session> {
            Session::builder(&environment)?
                .with_optimization_level(GraphOptimizationLevel::All)?
                .with_intra_threads(2)?
                .with_inter_threads(1)?
                .with_execution_providers([ort::ep::CPU::default().build()])?
                .commit_from_memory(model)
        })()
        .map(Encoder)
        .map_err(|e| e.to_string())
    }

    /// Normalised image features of preprocessed planes.
    pub fn features(&mut self, planes: &[f32]) -> Result<Vec<f32>, String> {
        let input = ort::value::TensorRef::from_array_view(([1usize, 3, SIDE, SIDE], planes))
            .map_err(|e| e.to_string())?;
        let outputs = self
            .0
            .run(ort::inputs!["pixels" => input])
            .map_err(|e| e.to_string())?;
        let (shape, features) = outputs[0]
            .try_extract_tensor::<f32>()
            .map_err(|e| e.to_string())?;
        if **shape != [1, DIMENSIONS as i64] || features.iter().any(|v| !v.is_finite()) {
            return Err("Invalid image features".into());
        }
        Ok(unit(features.to_vec()))
    }
}

/// A list of `count` unit vectors of the model's width from `clip.json`.
pub fn vectors(value: &Value, count: usize) -> Result<Vec<Vec<f32>>, String> {
    let rows: Vec<Vec<f32>> =
        serde_json::from_value(value.clone()).map_err(|_| "Invalid vectors in clip.json")?;
    let valid = |row: &Vec<f32>| row.len() == DIMENSIONS && (cosine(row, row) - 1.0).abs() < 1e-3;
    if rows.len() != count || !rows.iter().all(valid) {
        return Err("Invalid vectors in clip.json".into());
    }
    Ok(rows)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn chosen(scores: [f32; 10]) -> String {
        let keys: Vec<String> = categories().into_iter().map(|(key, _)| key).collect();
        Value::from(select(&keys, &scores)).to_string()
    }

    #[test]
    fn the_three_best_above_the_threshold_with_the_pet_rule() {
        // Expected values: `select_categories` of the retired server/photo_categories.py on the same scores.
        let mut scores = [0.0f32; 10];
        (scores[0], scores[1], scores[2], scores[3]) = (0.19, 0.25, 0.21, 0.2);
        assert_eq!(
            chosen(scores),
            r#"[{"category":"vehicle","confidence":0.25},{"category":"food","confidence":0.21},{"category":"landscape","confidence":0.2}]"#
        );
        // A pet below 0.20 counts only as the best category.
        scores = [0.0; 10];
        (scores[0], scores[1]) = (0.19, 0.3);
        assert_eq!(
            chosen(scores),
            r#"[{"category":"vehicle","confidence":0.3}]"#
        );
        scores[1] = 0.1;
        assert_eq!(chosen(scores), r#"[{"category":"pet","confidence":0.19}]"#);
        scores[0] = 0.17999;
        assert_eq!(chosen(scores), "[]");
        // Equal scores keep the order of the list; four places as Python's round().
        scores = [0.0; 10];
        (scores[8], scores[5]) = (0.234_567, 0.234_567);
        assert_eq!(
            chosen(scores),
            r#"[{"category":"wedding","confidence":0.2346},{"category":"portrait","confidence":0.2346}]"#
        );
    }

    #[test]
    fn the_prompts_are_the_ten_of_the_taxonomy() {
        let all = categories();
        assert_eq!(all.len(), 10);
        assert_eq!(all[0].0, "pet");
        assert_eq!(all[9].1, "a screenshot of a computer or phone screen");
    }
}
