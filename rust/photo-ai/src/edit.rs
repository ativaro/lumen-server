//! `lumen-photo-ai edit <dir> <models>`: the editing models on the raster `edit-source.png`; Real-ESRGAN
//! runs with the steps and numbers of the retired `server/photo_edit_inference.py`.
//! - `cutout`: BiRefNet_lite's mask of the picture at 1024 x 1024, stretched back (`mask.png`) and,
//!   multiplied with the picture's own alpha, made its alpha.
//! - `upscale` (scale 2 or 4) and `restore` (scale 1): Real-ESRGAN's compact network, whose weights
//!   are `strength` times the general checkpoint plus the rest of the denoising one, over tiles of
//!   128 pixels with a halo of 36; it enlarges four times, smaller scales are reduced from that.
//!
//! The result is `variant.png`; the JSON line names the model files and checkpoints the pixels derive from.
use crate::{
    model,
    pillow::{self, Filter, Picture},
};
use ort::session::Session;
use serde_json::{Value, json};
use std::{fs::File, io::BufReader, path::Path};

/// BiRefNet_lite as its authors' ONNX file (MIT), pinned to the upstream bytes
/// (`deploy/fetch_photo_edit_models.py` fetches it). The image build derives the file that runs,
/// `CUTOUT_EXPORT`, from it (`deploy/convert_photo_edit.py`): the same weights, with each deformable
/// convolution as the one ONNX operator instead of about 120 nodes.
const CUTOUT: (&str, &str) = (
    "birefnet-lite-source.onnx",
    "5600024376f572a557870a5eb0afb1e5961636bef4e1e22132025467d0f03333",
);
const CUTOUT_EXPORT: &str = "birefnet-lite.onnx";
/// The Real-ESRGAN checkpoints (`deploy/fetch_photo_edit_models.py`). The image build exports them
/// to ONNX (`deploy/convert_photo_edit.py`); name and checksum stay the models' identity.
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
/// The one size of the cutout network's input and output.
const SIDE: usize = 1024;
const TILE: usize = 128;
/// The network's 34 convolutions see 34 pixels around a tile.
const HALO: usize = 36;

/// `edit.json` is written by the image build: the exports are not pinned upstream, so their checksum
/// is the one recorded there, bound to the pinned sources.
fn manifest(models: &Path) -> Result<Value, String> {
    let manifest: Value = serde_json::from_slice(
        &std::fs::read(models.join("edit.json")).map_err(|_| "Missing model edit.json")?,
    )
    .map_err(|_| "Invalid edit.json")?;
    if manifest["sources"] != json!({CUTOUT.0: CUTOUT.1, STRONG.0: STRONG.1, MILD.0: MILD.1}) {
        return Err("edit.json belongs to other model files".into());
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

/// The cutout network's input as its preprocessor config says: the picture squeezed to 1024 x 1024
/// (bilinear), colours in 0..1 less the ImageNet mean over its deviation, one plane per colour.
fn planes(image: &Picture) -> Vec<f32> {
    const MEAN: [f32; 3] = [0.485, 0.456, 0.406];
    const DEVIATION: [f32; 3] = [0.229, 0.224, 0.225];
    let small = pillow::resize(image, SIDE, SIDE, Filter::Bilinear);
    let mut planes = vec![0f32; 3 * SIDE * SIDE];
    for (index, pixel) in small.data.as_chunks::<3>().0.iter().enumerate() {
        for channel in 0..3 {
            planes[channel * SIDE * SIDE + index] =
                (f32::from(pixel[channel]) / 255.0 - MEAN[channel]) / DEVIATION[channel];
        }
    }
    planes
}

/// BiRefNet_lite's output before the sigmoid: 1024 rows of 1024 values.
fn salience(session: &mut Session, image: &Picture) -> Result<Vec<f32>, String> {
    let (shape, values) = model::run(
        session,
        &[("input_image", &[1, 3, SIDE, SIDE], &planes(image))],
    )?;
    if shape != [1, 1, SIDE as i64, SIDE as i64] {
        return Err("Invalid mask".into());
    }
    Ok(values)
}

/// The sigmoid of the output as 0..255.
fn probabilities(values: &[f32]) -> Vec<u8> {
    values
        .iter()
        .map(|value| (255.0 / (1.0 + (-value).exp())).round_ties_even() as u8)
        .collect()
}

/// The mask in the picture's size: the sigmoid of the output, stretched with Lanczos.
fn mask(session: &mut Session, image: &Picture) -> Result<Picture, String> {
    let small = Picture {
        width: SIDE,
        height: SIDE,
        channels: 1,
        data: probabilities(&salience(session, image)?),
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
    let (image, alpha) = source(&directory.join("edit-source.png"))?;
    let manifest = manifest(models)?;
    let (result, used) = if operation == "cutout" {
        let mut mask = mask(&mut session(models, &manifest, CUTOUT_EXPORT)?, &image)?;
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

/// What ONNX Runtime 1.30 computes with the authors' BiRefNet_lite file for `pillow::pattern(1024, 1024)`:
/// the outputs (before the sigmoid) at every 128th row and column from the 64th, recorded once with the
/// unchanged library in Python with NumPy. The rewritten file the image build derives must give the same. They differ by 1e-4 at most between thread counts and optimisation
/// levels and are identical in ONNX Runtime 1.31; the check allows 1e-2 for other processors, a wrong
/// network or library is off by far more.
#[rustfmt::skip]
const CUTOUT_REFERENCE: [f32; 64] = [
    -12.4794, -12.6107, -12.0341, -12.4550, -12.1775, -12.3446, -11.8385, -12.1898,
    -13.1950, -12.4166, -13.0642, -12.4564, -12.9917, -12.2233, -12.8555, -12.1964,
    -12.2428, -13.1768, -12.3104, -13.0090, -12.5129, -12.6737, -12.4152, -12.3758,
    -12.8948, -12.5615, -12.9583, -12.5336, -12.5899, -12.3741, -12.8230, -12.2645,
    -11.9911, -12.7545, -12.4421, -12.8569, -12.5183, -12.6923, -12.4223, -12.3415,
    -12.9742, -12.9045, -12.8261, -12.7563, -12.5914, -12.5793, -12.7422, -12.4915,
    -12.4719, -12.8359, -12.6456, -12.7028, -12.6739, -12.7577, -12.4816, -12.6274,
    -12.9157, -12.7769, -12.7125, -12.7026, -12.6666, -12.5605, -12.3631, -12.4633,
];

/// The exports must give the values PyTorch gave the image build for the same inputs, and the
/// cutout network the values recorded above.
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
        &mut session(models, &manifest, CUTOUT_EXPORT)?,
        &pillow::pattern(SIDE, SIDE),
    )?;
    let sampled = (0..8)
        .flat_map(|row| (0..8).map(move |column| (64 + row * 128) * SIDE + 64 + column * 128))
        .map(|index| values[index])
        .collect();
    let cutout = distance(sampled, CUTOUT_REFERENCE.to_vec());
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
        (Some(cutout), Some(upscale)) if cutout <= 1e-2 && upscale <= 1e-4 => {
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
    fn the_cutout_network_gets_normalised_planes_and_gives_a_sigmoid_mask() {
        let white = Picture {
            width: 3,
            height: 2,
            channels: 3,
            data: vec![255; 18],
        };
        let planes = planes(&white);
        assert_eq!(planes.len(), 3 * SIDE * SIDE);
        // One plane per colour, each with its own mean and deviation.
        for (channel, (mean, deviation)) in [(0.485, 0.229), (0.456, 0.224), (0.406, 0.225)]
            .into_iter()
            .enumerate()
        {
            let expected = (1.0 - mean) / deviation;
            for index in [0, SIDE * SIDE - 1] {
                assert!((planes[channel * SIDE * SIDE + index] - expected).abs() < 1e-5);
            }
        }
        // 0 is one half, 1.0986 (the logit of 0.75) three quarters, the tails saturate.
        assert_eq!(
            probabilities(&[0.0, 1.098_612_3, 100.0, -100.0, f32::MIN]),
            [128, 191, 255, 0, 0]
        );
    }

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
