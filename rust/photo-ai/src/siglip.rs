//! SigLIP 2 B/16-224 compares each image with the ten fixed category prompts.
use crate::{
    model,
    pillow::{self, Filter, Picture},
};
use ort::{
    session::{Session, SessionInputValue},
    value::TensorRef,
};
use serde_json::{Value, json};
use std::path::Path;

const SIDE: usize = 224;
pub const WIDTH: usize = 768;
const VISION: (&str, &str) = (
    "siglip2-vision.onnx",
    "c0573e3f4140c3a7c4e9cc5912bd6b26a033b46a6a8e8af26cbea262b163bcad",
);
pub const TEXT: (&str, &str) = (
    "text_model.onnx",
    "baf12d941beabafafb14f7b4adb38dc15be18681b964a84410ec53d9d65e6293",
);
pub const TOKENIZER: (&str, &str) = (
    "tokenizer.json",
    "cb9140fae3ac5122c972d37adf83e1248471a38147ad76f8215c8872c6fd8322",
);

fn categories() -> Vec<(String, String)> {
    serde_json::from_str(include_str!("categories.json")).expect("categories.json")
}

pub fn cosine(a: &[f32], b: &[f32]) -> f32 {
    a.iter().zip(b).map(|(a, b)| a * b).sum()
}

pub fn pooled(
    session: &mut Session,
    name: &str,
    input: SessionInputValue<'_>,
) -> Result<Vec<f32>, String> {
    let outputs = session
        .run(vec![(name, input)])
        .map_err(|e| e.to_string())?;
    let (shape, data) = outputs
        .get("pooler_output")
        .ok_or("Missing pooled features")?
        .try_extract_tensor::<f32>()
        .map_err(|e| e.to_string())?;
    let norm = cosine(data, data).sqrt();
    if **shape != [1, WIDTH as i64] || !norm.is_finite() || norm == 0.0 {
        return Err("Invalid pooled features".into());
    }
    Ok(data.iter().map(|x| x / norm).collect())
}

/// Run only when preparing the fixed model state. The pinned tokenizer adds EOS
/// and right-pads to 64 tokens exactly as the text encoder was trained.
pub fn prepare(models: &Path) -> Result<Value, String> {
    let tokenizer = tokenizers::Tokenizer::from_bytes(model::verified(models, TOKENIZER)?)
        .map_err(|e| e.to_string())?;
    let mut session = model::session(&model::verified(models, TEXT)?)?;
    let prompts = categories();
    let mut text = Vec::new();
    for (_, prompt) in &prompts {
        let encoded = tokenizer
            .encode(prompt.as_str(), true)
            .map_err(|e| e.to_string())?;
        let ids: Vec<i64> = encoded.get_ids().iter().copied().map(i64::from).collect();
        let tensor =
            TensorRef::from_array_view(([1, 64], ids.as_slice())).map_err(|e| e.to_string())?;
        text.push(pooled(&mut session, "input_ids", tensor.into())?);
    }
    Ok(json!({"categories":prompts,"text":text}))
}

fn pixels(image: &Picture) -> Vec<f32> {
    let square = pillow::resize(image, SIDE, SIDE, Filter::Bilinear);
    let mut planes = vec![0.0; 3 * SIDE * SIDE];
    for (i, pixel) in square.data.as_chunks::<3>().0.iter().enumerate() {
        for c in 0..3 {
            planes[c * SIDE * SIDE + i] = (f32::from(pixel[c]) / 255.0 - 0.5) / 0.5;
        }
    }
    planes
}

pub struct Classifier {
    vision: Session,
    keys: Vec<String>,
    text: Vec<Vec<f32>>,
}

impl Classifier {
    pub fn load(models: &Path) -> Result<Self, String> {
        let bytes = model::verified(
            models,
            (
                "siglip2.json",
                "59ff92e66cde0bb2081808f0c9e08689c90f2cf6c68a5832ba2eced807818b6e",
            ),
        )?;
        let mut manifest: Value =
            serde_json::from_slice(&bytes).map_err(|_| "Invalid siglip2.json")?;
        let prompts = categories();
        let text: Vec<Vec<f32>> = serde_json::from_value(
            manifest
                .get_mut("text")
                .ok_or("Missing text features")?
                .take(),
        )
        .map_err(|_| "Invalid text features")?;
        if manifest["categories"] != json!(prompts)
            || text.len() != prompts.len()
            || !text
                .iter()
                .all(|row| row.len() == WIDTH && (cosine(row, row) - 1.0).abs() < 1e-3)
        {
            return Err("Invalid category features in siglip2.json".into());
        }
        let vision = model::session(&model::verified(models, VISION)?)?;
        Ok(Self {
            vision,
            keys: prompts.into_iter().map(|(key, _)| key).collect(),
            text,
        })
    }

    pub fn vector(&mut self, image: &Picture) -> Result<Vec<f32>, String> {
        let planes = pixels(image);
        let input = TensorRef::from_array_view(([1, 3, SIDE, SIDE], planes.as_slice()))
            .map_err(|e| e.to_string())?;
        pooled(&mut self.vision, "pixel_values", input.into())
    }

    fn scores(&self, features: &[f32]) -> Vec<f32> {
        self.text.iter().map(|row| cosine(features, row)).collect()
    }

    pub fn predict(&mut self, image: &Picture) -> Result<(Vec<Value>, Vec<f32>), String> {
        let vector = self.vector(image)?;
        let scores = self.scores(&vector);
        let mut ranked: Vec<_> = self.keys.iter().zip(scores).collect();
        ranked.sort_by(|a, b| b.1.total_cmp(&a.1));
        let categories = ranked
            .into_iter()
            .take(3)
            .enumerate()
            .filter(|(rank, (_, score))| *score >= if *rank == 0 { 0.058 } else { 0.08 })
            .map(|(_, (key, score))| {
                let confidence = (f64::from(score.clamp(0.0, 1.0)) * 10000.0).round() / 10000.0;
                json!({"category":key,"confidence":confidence})
            })
            .collect();
        Ok((categories, vector))
    }
}

/// Pooled, normalized cosines for the pattern, calculated independently with the
/// pinned ONNX files, Hugging Face tokenizer and NumPy. Checks both encoders' data.
pub fn check(models: &Path) -> Result<Value, String> {
    let mut classifier = Classifier::load(models)?;
    let features = classifier.vector(&pillow::pattern(SIDE, SIDE))?;
    let scores = classifier.scores(&features);
    let reference = [
        0.03426727, 0.03440085, 0.02682312, 0.03314731, 0.01276351, 0.00577823, 0.03298898,
        0.0158864, 0.00330767, 0.07484473,
    ];
    let error = scores
        .iter()
        .zip(reference)
        .map(|(a, b)| (a - b).abs())
        .fold(0.0, f32::max);
    if scores.len() != reference.len() || error > 0.0001 {
        return Err(format!("Category scores differ from reference by {error}"));
    }
    Ok(json!({"max_score_error":error}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rectangular_image_uses_the_models_resize_and_three_normalized_planes() {
        let image = pillow::pattern(397, 149);
        let planes = pixels(&image);
        // Pillow RGB resize((224,224), BILINEAR) on the same non-square pattern.
        for (x, y, rgb) in [
            (0, 0, [7u8, 38, 69]),
            (124, 55, [44, 75, 106]),
            (223, 223, [33, 64, 95]),
        ] {
            for (channel, value) in rgb.into_iter().enumerate() {
                let expected = (f32::from(value) / 255.0 - 0.5) / 0.5;
                assert_eq!(planes[channel * SIDE * SIDE + y * SIDE + x], expected);
            }
        }
    }
}
