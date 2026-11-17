//! `lumen-photo-ai edit <dir> <models>`: the editing models on the raster `edit-source.png`, with the
//! steps and numbers of the retired `server/photo_edit_inference.py`.
//! - `cutout`: U²-Net's mask of the picture at 320 x 320, stretched back (`mask.png`) and, multiplied
//!   with the picture's own alpha, made its alpha.
//! - `upscale` (scale 2 or 4) and `restore` (scale 1): Real-ESRGAN's compact network, whose weights
//!   are `strength` times the general checkpoint plus the rest of the denoising one, over tiles of
//!   128 pixels with a halo of 36; it enlarges four times, smaller scales are reduced from that.
//!
//! The result is `variant.png`; the JSON line names the checkpoints the pixels derive from.
use crate::{
    model,
    pillow::{self, Filter, Picture},
};
use ort::session::Session;
use serde_json::{Value, json};
use std::{fs::File, io::BufReader, path::Path};

/// The upstream checkpoints (`deploy/fetch_photo_edit_models.py`). The image build exports them
/// to ONNX (`deploy/convert_photo_edit.py`); name and checksum stay the models' identity.
const CUTOUT: (&str, &str) = (
    "u2net.pth",
    "10025a17f49cd3208afc342b589890e402ee63123d6f2d289a4a0903695cce58",
);
const STRONG: (&str, &str) = (
    "realesr-general-x4v3.pth",
    "8dc7edb9ac80ccdc30c3a5dca6616509367f05fbc184ad95b731f05bece96292",
);
const MILD: (&str, &str) = (
    "realesr-general-wdn-x4v3.pth",
    "1641f8c4464b9f097c9fdda5589273713f67cf59f3d909e0bd688f0cee269dca",
);
/// The raster step's bound and the largest result.
const INPUT: usize = 8_000_000;
const OUTPUT: usize = 40_000_000;
const SIDE: usize = 320;
const TILE: usize = 128;
/// The network's 34 convolutions see 34 pixels around a tile.
const HALO: usize = 36;

/// `edit.json` is written by the image build: the exports are not pinned upstream, so their
/// checksums are the ones recorded there, bound to the pinned checkpoints.
fn manifest(models: &Path) -> Result<Value, String> {
    let manifest: Value = serde_json::from_slice(
        &std::fs::read(models.join("edit.json")).map_err(|_| "Missing model edit.json")?,
    )
    .map_err(|_| "Invalid edit.json")?;
    if manifest["sources"] != json!({CUTOUT.0: CUTOUT.1, STRONG.0: STRONG.1, MILD.0: MILD.1}) {
        return Err("edit.json belongs to other checkpoints".into());
    }
    Ok(manifest)
}

fn session(models: &Path, manifest: &Value, name: &str) -> Result<Session, String> {
    let expected = manifest["exports"][name]
        .as_str()
        .ok_or("Invalid edit.json")?;
    model::session(&model::verified(models, (name, expected))?)
}

/// What the raster step writes for editing: 8-bit RGB or RGBA without colour chunks, at most
/// 8 megapixels. The colours and, if present, the alpha.
fn source(path: &Path) -> Result<(Picture, Option<Picture>), String> {
    fn failed<E>(_: E) -> String {
        "Invalid model input".into()
    }
    let mut reader = png::Decoder::new(BufReader::new(File::open(path).map_err(failed)?))
        .read_info()
        .map_err(failed)?;
    let info = reader.info();
    let (width, height) = (info.width as usize, info.height as usize);
    let channels = match info.color_type {
        png::ColorType::Rgb => 3,
        png::ColorType::Rgba => 4,
        _ => return Err("Unqualified model input".into()),
    };
    if info.bit_depth != png::BitDepth::Eight
        || info.interlaced
        || info.trns.is_some()
        || info.icc_profile.is_some()
        || info.gama_chunk.is_some()
        || info.chrm_chunk.is_some()
        || width * height > INPUT
    {
        return Err("Unqualified model input".into());
    }
    let mut data = vec![0; width * height * channels];
    reader.next_frame(&mut data).map_err(failed)?;
    let plane = |from: usize, count: usize| Picture {
        width,
        height,
        channels: count,
        data: data
            .chunks_exact(channels)
            .flat_map(|pixel| &pixel[from..from + count])
            .copied()
            .collect(),
    };
    Ok((plane(0, 3), (channels == 4).then(|| plane(3, 1))))
}

fn save(path: &Path, picture: &Picture) -> Result<(), String> {
    (|| -> Result<(), png::EncodingError> {
        let file = std::io::BufWriter::new(File::create_new(path)?);
        let mut encoder = png::Encoder::new(file, picture.width as u32, picture.height as u32);
        encoder.set_color(match picture.channels {
            1 => png::ColorType::Grayscale,
            3 => png::ColorType::Rgb,
            _ => png::ColorType::Rgba,
        });
        encoder.write_header()?.write_image_data(&picture.data)
    })()
    .map_err(|e| e.to_string())
}

/// The colours with `alpha` as fourth value.
fn with_alpha(colours: &Picture, alpha: &Picture) -> Picture {
    Picture {
        channels: 4,
        data: colours
            .data
            .as_chunks::<3>()
            .0
            .iter()
            .zip(&alpha.data)
            .flat_map(|(pixel, alpha)| [pixel[0], pixel[1], pixel[2], *alpha])
            .collect(),
        ..*colours
    }
}

/// U²-Net's first output for the picture squeezed to 320 x 320: 320 rows of 320 values.
fn salience(session: &mut Session, image: &Picture) -> Result<Vec<f32>, String> {
    const MEAN: [f32; 3] = [0.485, 0.456, 0.406];
    const DEVIATION: [f32; 3] = [0.229, 0.224, 0.225];
    let small = pillow::resize(image, SIDE, SIDE, Filter::Bilinear);
    let peak = f32::from(small.data.iter().copied().max().unwrap_or(0).max(1));
    let mut planes = vec![0f32; 3 * SIDE * SIDE];
    for (index, pixel) in small.data.as_chunks::<3>().0.iter().enumerate() {
        for channel in 0..3 {
            planes[channel * SIDE * SIDE + index] =
                (f32::from(pixel[channel]) / peak - MEAN[channel]) / DEVIATION[channel];
        }
    }
    let (shape, values) = model::run(session, &[("pixels", &[1, 3, SIDE, SIDE], &planes)])?;
    if shape != [1, 1, SIDE as i64, SIDE as i64] {
        return Err("Invalid mask".into());
    }
    Ok(values)
}

/// The mask in the picture's size: the output spread over 0..255, stretched with Lanczos.
fn mask(session: &mut Session, image: &Picture) -> Result<Picture, String> {
    let values = salience(session, image)?;
    let low = values.iter().copied().fold(f32::INFINITY, f32::min);
    let high = values.iter().copied().fold(f32::NEG_INFINITY, f32::max);
    let span = (high - low).max(1e-8);
    let small = Picture {
        width: SIDE,
        height: SIDE,
        channels: 1,
        data: values
            .iter()
            .map(|value| ((value - low) / span * 255.0).round_ties_even() as u8)
            .collect(),
    };
    Ok(pillow::resize(
        &small,
        image.width,
        image.height,
        Filter::Lanczos,
    ))
}

/// The network's output for one patch of `width` x `height` colour planes in 0..1: three planes of
/// four times the size. `strong` and `mild` weigh the two checkpoints.
fn enlarged(
    session: &mut Session,
    planes: &[f32],
    (width, height): (usize, usize),
    (strong, mild): (f32, f32),
) -> Result<Vec<f32>, String> {
    let (shape, values) = model::run(
        session,
        &[
            ("pixels", &[1, 3, height, width], planes),
            ("strong", &[], &[strong]),
            ("mild", &[], &[mild]),
        ],
    )?;
    if shape != [1, 3, 4 * height as i64, 4 * width as i64] {
        return Err("Invalid tile".into());
    }
    Ok(values)
}

/// The two weights as Python made them: the strength and its complement in double precision,
/// each then single.
fn weights(strength: f64) -> (f32, f32) {
    (strength as f32, (1.0 - strength) as f32)
}

/// The picture `scale` times as large, tile by tile.
fn upscale(
    session: &mut Session,
    image: &Picture,
    scale: usize,
    strength: f64,
) -> Result<Picture, String> {
    let (width, height) = (image.width, image.height);
    let mut result = vec![0u8; width * scale * height * scale * 3];
    for y in (0..height).step_by(TILE) {
        for x in (0..width).step_by(TILE) {
            let (right, bottom) = ((x + TILE).min(width), (y + TILE).min(height));
            let (left, top) = (x.saturating_sub(HALO), y.saturating_sub(HALO));
            let (across, down) = (
                (right + HALO).min(width) - left,
                (bottom + HALO).min(height) - top,
            );
            let mut planes = vec![0f32; 3 * across * down];
            for row in 0..down {
                for column in 0..across {
                    let pixel = ((top + row) * width + left + column) * 3;
                    for channel in 0..3 {
                        planes[(channel * down + row) * across + column] =
                            f32::from(image.data[pixel + channel]) / 255.0;
                    }
                }
            }
            let values = enlarged(session, &planes, (across, down), weights(strength))?;
            let (wide, tall) = (4 * across, 4 * down);
            let mut tile = Picture {
                width: wide,
                height: tall,
                channels: 3,
                data: vec![0; wide * tall * 3],
            };
            for (index, value) in tile.data.iter_mut().enumerate() {
                let plane = values[(index % 3) * wide * tall + index / 3];
                *value = (plane.clamp(0.0, 1.0) * 255.0).round_ties_even() as u8;
            }
            if scale != 4 {
                tile = pillow::resize(&tile, across * scale, down * scale, Filter::Lanczos);
            }
            // The tile without its halo, at its place.
            let line = (right - x) * scale * 3;
            for row in 0..(bottom - y) * scale {
                let from = (((y - top) * scale + row) * tile.width + (x - left) * scale) * 3;
                let to = ((y * scale + row) * width * scale + x * scale) * 3;
                result[to..to + line].copy_from_slice(&tile.data[from..from + line]);
            }
        }
    }
    Ok(Picture {
        width: width * scale,
        height: height * scale,
        channels: 3,
        data: result,
    })
}

pub fn run(directory: &Path, models: &Path) -> Result<Value, String> {
    let recipe: Value = serde_json::from_slice(
        &std::fs::read(directory.join("recipe.json")).map_err(|_| "Missing recipe")?,
    )
    .map_err(|_| "Invalid recipe")?;
    let operation = recipe["operation"].as_str().unwrap_or("");
    if !matches!(operation, "cutout" | "upscale" | "restore") {
        return Err("Unknown operation".into());
    }
    let manifest = manifest(models)?;
    let (image, alpha) = source(&directory.join("edit-source.png"))?;
    let (result, used) = if operation == "cutout" {
        let mut mask = mask(&mut session(models, &manifest, "u2net.onnx")?, &image)?;
        save(&directory.join("mask.png"), &mask)?;
        if let Some(alpha) = &alpha {
            for (value, alpha) in mask.data.iter_mut().zip(&alpha.data) {
                *value = (f32::from(*value) * f32::from(*alpha) / 255.0).round_ties_even() as u8;
            }
        }
        (with_alpha(&image, &mask), json!({CUTOUT.0: CUTOUT.1}))
    } else {
        let number = |key: &str, default: Value| recipe.get(key).cloned().unwrap_or(default);
        let scale = match operation {
            "upscale" => number("scale", json!(2)).as_u64().unwrap_or(0) as usize,
            _ => 1,
        };
        let strength = number("strength", json!(0.5)).as_f64().unwrap_or(-1.0);
        if !matches!(scale, 1 | 2 | 4)
            || !(0.0..=1.0).contains(&strength)
            || image.width * image.height * scale * scale > OUTPUT
        {
            return Err("Output exceeds 40 MP or invalid model parameters".into());
        }
        let mut network = session(models, &manifest, "realesr.onnx")?;
        let mut result = upscale(&mut network, &image, scale, strength)?;
        if let Some(alpha) = &alpha {
            let alpha = pillow::resize(alpha, result.width, result.height, Filter::Lanczos);
            result = with_alpha(&result, &alpha);
        }
        (result, json!({STRONG.0: STRONG.1, MILD.0: MILD.1}))
    };
    save(&directory.join("variant.png"), &result)?;
    Ok(
        json!({"operation": operation, "models": used, "width": result.width, "height": result.height}),
    )
}

/// The exports must give the values PyTorch gave the image build for the same inputs.
pub fn check(models: &Path) -> Result<Value, String> {
    let manifest = manifest(models)?;
    let reference = |key: &str| -> Result<Vec<f32>, String> {
        serde_json::from_value(manifest[key].clone()).map_err(|_| "Invalid edit.json".to_string())
    };
    let distance = |ours: Vec<f32>, theirs: Vec<f32>| {
        (ours.len() == theirs.len()).then(|| {
            let gaps = ours.iter().zip(&theirs).map(|(a, b)| (a - b).abs());
            gaps.fold(0f32, f32::max)
        })
    };
    let values = salience(
        &mut session(models, &manifest, "u2net.onnx")?,
        &pillow::pattern(SIDE, SIDE),
    )?;
    // Every eighth row and column.
    let sampled = (0..SIDE / 8)
        .flat_map(|row| (0..SIDE / 8).map(move |column| row * 8 * SIDE + column * 8))
        .map(|index| values[index])
        .collect();
    let cutout = distance(sampled, reference("mask")?);
    let tile = pillow::pattern(12, 9);
    let mut planes = vec![0f32; tile.data.len()];
    for (index, value) in tile.data.iter().enumerate() {
        planes[(index % 3) * 12 * 9 + index / 3] = f32::from(*value) / 255.0;
    }
    let strength = manifest["strength"].as_f64().ok_or("Invalid edit.json")?;
    let values = enlarged(
        &mut session(models, &manifest, "realesr.onnx")?,
        &planes,
        (12, 9),
        weights(strength),
    )?;
    let upscale = distance(values, reference("enlarged")?);
    match (cutout, upscale) {
        (Some(cutout), Some(upscale)) if cutout <= 1e-4 && upscale <= 1e-4 => {
            Ok(json!({"cutout_difference": cutout, "upscale_difference": upscale}))
        }
        differences => Err(format!(
            "Editing models differ from their reference: {differences:?}"
        )),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_raster_steps_png_is_a_model_input() {
        let folder = std::env::temp_dir().join(format!("lumen-photo-ai-{}", std::process::id()));
        std::fs::create_dir_all(&folder).unwrap();
        let path = folder.join("edit-source.png");
        let written = |colour, depth, gamma: bool, samples: usize| {
            let _ = std::fs::remove_file(&path);
            let mut encoder = png::Encoder::new(File::create_new(&path).unwrap(), 2, 1);
            encoder.set_color(colour);
            encoder.set_depth(depth);
            if gamma {
                encoder.set_source_gamma(png::ScaledFloat::new(0.45455));
            }
            let pixels: Vec<u8> = (0..samples as u8 * 2).collect();
            encoder
                .write_header()
                .unwrap()
                .write_image_data(&pixels)
                .unwrap();
            source(&path)
        };
        let eight = png::BitDepth::Eight;
        let (colours, alpha) = written(png::ColorType::Rgb, eight, false, 3).unwrap();
        assert_eq!(
            (colours.data, alpha.is_none()),
            (vec![0, 1, 2, 3, 4, 5], true)
        );
        let (colours, alpha) = written(png::ColorType::Rgba, eight, false, 4).unwrap();
        assert_eq!(colours.data, [0, 1, 2, 4, 5, 6]);
        assert_eq!(alpha.unwrap().data, [3, 7]);
        // Grey, sixteen bits and a named transfer curve are not what the raster step writes.
        assert!(written(png::ColorType::Grayscale, eight, false, 1).is_err());
        assert!(written(png::ColorType::Rgb, png::BitDepth::Sixteen, false, 6).is_err());
        assert!(written(png::ColorType::Rgb, eight, true, 3).is_err());
        std::fs::remove_dir_all(folder).unwrap();
    }
}
