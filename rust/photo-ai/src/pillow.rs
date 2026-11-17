//! The two Pillow operations the retired Python analysis applied to its picture, for 8-bit RGB with
//! the same pixels: `Image.thumbnail(size)` (bicubic, integer reduction first when the picture is
//! more than twice as large as needed) and `Image.resize(size, BICUBIC)`. Stored face embeddings
//! and category scores were computed from exactly these pixels.

pub struct Rgb {
    pub width: usize,
    pub height: usize,
    /// Rows of RGB pixels.
    pub data: Vec<u8>,
}

/// Keys cubic with a = -0.5, Pillow's BICUBIC; its support is two input pixels.
fn bicubic(x: f64) -> f64 {
    const A: f64 = -0.5;
    let x = x.abs();
    if x < 1.0 {
        ((A + 2.0) * x - (A + 3.0)) * x * x + 1.0
    } else if x < 2.0 {
        (((x - 5.0) * x + 8.0) * x - 4.0) * A
    } else {
        0.0
    }
}

const PRECISION: u32 = 22;

/// For every output position: the first input position and the weights in 22-bit fixed point.
fn weights(input: usize, from: f64, to: f64, output: usize) -> Vec<(usize, Vec<i32>)> {
    let scale = (to - from) / output as f64;
    let filter = scale.max(1.0);
    let support = 2.0 * filter;
    (0..output)
        .map(|index| {
            let center = from + (index as f64 + 0.5) * scale;
            let first = ((center - support + 0.5) as i64).max(0) as usize;
            let last = ((center + support + 0.5) as i64).min(input as i64) as usize;
            let raw: Vec<f64> = (first..last)
                .map(|x| bicubic((x as f64 - center + 0.5) * (1.0 / filter)))
                .collect();
            let total: f64 = raw.iter().sum();
            let fixed = raw
                .iter()
                .map(|weight| {
                    let weight = if total == 0.0 {
                        *weight
                    } else {
                        weight / total
                    };
                    let scaled = weight * f64::from(1u32 << PRECISION);
                    (if weight < 0.0 {
                        scaled - 0.5
                    } else {
                        scaled + 0.5
                    }) as i32
                })
                .collect();
            (first, fixed)
        })
        .collect()
}

/// One output value per channel: the weighted input values `step` apart, rounded and clipped.
fn blend(source: &[u8], start: usize, step: usize, kernel: &[i32], out: &mut [u8; 3]) {
    for (channel, value) in out.iter_mut().enumerate() {
        let mut sum = 1i32 << (PRECISION - 1);
        for (tap, weight) in kernel.iter().enumerate() {
            sum += i32::from(source[start + tap * step + channel]) * weight;
        }
        *value = (sum >> PRECISION).clamp(0, 255) as u8;
    }
}

/// `Image.resize((width, height), BICUBIC, box=(0, 0, right, bottom))`.
fn resample(image: &Rgb, width: usize, height: usize, right: f64, bottom: f64) -> Rgb {
    let rows = |source: &Rgb| -> Rgb {
        if width == source.width && right == source.width as f64 {
            return Rgb {
                data: source.data.clone(),
                ..*source
            };
        }
        let taps = weights(source.width, 0.0, right, width);
        let mut data = vec![0u8; width * source.height * 3];
        for (row, line) in data.chunks_exact_mut(width * 3).enumerate() {
            for ((first, kernel), pixel) in taps.iter().zip(line.as_chunks_mut::<3>().0) {
                blend(
                    &source.data,
                    (row * source.width + first) * 3,
                    3,
                    kernel,
                    pixel,
                );
            }
        }
        Rgb {
            width,
            height: source.height,
            data,
        }
    };
    let columns = |source: &Rgb| -> Rgb {
        if height == source.height && bottom == source.height as f64 {
            return Rgb {
                data: source.data.clone(),
                ..*source
            };
        }
        let (across, taps) = (source.width, weights(source.height, 0.0, bottom, height));
        let mut data = vec![0u8; across * height * 3];
        for ((first, kernel), line) in taps.iter().zip(data.chunks_exact_mut(across * 3)) {
            for (column, pixel) in line.as_chunks_mut::<3>().0.iter_mut().enumerate() {
                blend(
                    &source.data,
                    (first * across + column) * 3,
                    across * 3,
                    kernel,
                    pixel,
                );
            }
        }
        Rgb {
            width: across,
            height,
            data,
        }
    };
    // Each pass rounds to 8 bit, so their order shows in the pixels. Pillow (13.0.0) takes the
    // columns first when the height shrinks by more than twice the amount the width does.
    let (lost_height, lost_width) = (
        image.height as i64 - height as i64,
        image.width as i64 - width as i64,
    );
    if lost_height > 0 && lost_height > lost_width * 2 {
        rows(&columns(image))
    } else {
        columns(&rows(image))
    }
}

pub fn resize(image: &Rgb, width: usize, height: usize) -> Rgb {
    resample(
        image,
        width,
        height,
        image.width as f64,
        image.height as f64,
    )
}

/// `Image.reduce((fx, fy))`: averages of whole blocks; blocks at the right and lower edge are smaller.
fn reduce(image: &Rgb, fx: usize, fy: usize) -> Rgb {
    let (width, height) = (image.width.div_ceil(fx), image.height.div_ceil(fy));
    let mut data = vec![0u8; width * height * 3];
    for y in 0..height {
        let rows = y * fy..((y + 1) * fy).min(image.height);
        for x in 0..width {
            let columns = x * fx..((x + 1) * fx).min(image.width);
            let count = (rows.len() * columns.len()) as u32;
            // Pillow divides by multiplying with a single-precision reciprocal.
            let multiplier = (4294967296.0f32 / (256 * count) as f32) as u32;
            for channel in 0..3 {
                let mut sum = count / 2;
                for row in rows.clone() {
                    for column in columns.clone() {
                        sum += u32::from(image.data[(row * image.width + column) * 3 + channel]);
                    }
                }
                data[(y * width + x) * 3 + channel] = ((sum * multiplier) >> 24) as u8;
            }
        }
    }
    Rgb {
        width,
        height,
        data,
    }
}

/// `Image.thumbnail((limit, limit))`: unchanged when it already fits.
pub fn thumbnail(image: Rgb, limit: usize) -> Rgb {
    let (w, h) = (image.width, image.height);
    if limit >= w && limit >= h {
        return image;
    }
    let (side, aspect) = (limit as f64, w as f64 / h as f64);
    // Of the two whole sizes around the exact one, the one closer to the aspect ratio; ties go down.
    let nearest = |exact: f64, error: &dyn Fn(f64) -> f64| {
        let (low, high) = (exact.floor(), exact.ceil());
        (if error(high) < error(low) { high } else { low }).max(1.0) as usize
    };
    let (width, height) = if 1.0 >= aspect {
        (
            nearest(side * aspect, &|n| (aspect - n / side).abs()),
            limit,
        )
    } else {
        let error = |n: f64| {
            if n == 0.0 {
                0.0
            } else {
                (aspect - side / n).abs()
            }
        };
        (limit, nearest(side / aspect, &error))
    };
    let fx = ((w as f64 / width as f64 / 2.0) as usize).max(1);
    let fy = ((h as f64 / height as f64 / 2.0) as usize).max(1);
    if fx == 1 && fy == 1 {
        return resize(&image, width, height);
    }
    // The reduced picture's box is passed on in single precision, as Pillow's C interface does.
    let edge = |size: usize, factor: usize| f64::from((size as f64 / factor as f64) as f32);
    resample(
        &reduce(&image, fx, fy),
        width,
        height,
        edge(w, fx),
        edge(h, fy),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use sha2::{Digest, Sha256};

    /// Noise that drives the cubic's negative lobes into clipping.
    fn noise(width: usize, height: usize) -> Rgb {
        let data = (0..width * height * 3)
            .map(|index| {
                let (x, y, c) = (
                    (index / 3 % width) as u64,
                    (index / 3 / width) as u64,
                    (index % 3) as u64,
                );
                (((x * 73856093) ^ (y * 19349663) ^ (c * 83492791)) % 251) as u8
            })
            .collect();
        Rgb {
            width,
            height,
            data,
        }
    }

    fn hash(image: &Rgb) -> String {
        Sha256::digest(&image.data)
            .iter()
            .map(|byte| format!("{byte:02x}"))
            .collect()
    }

    /// Hashes of Pillow 13.0.0 for the same noise: `Image.thumbnail((1600, 1600))`, then
    /// torchvision's `Resize(224, BICUBIC)` and `CenterCrop(224)`.
    #[test]
    fn the_pixels_are_pillows() {
        for (w, h, size, thumb, crop) in [
            // Rows first.
            (
                2400,
                1700,
                (1600, 1133),
                "d9bc673c4e3c4093c4ec3738c8121fa65ad901d3ffc08d6c89eea53cfc3355e5",
                "907308162896bb332a5f84ed210e59f2300b32f423d20e95a74316f7d989334d",
            ),
            // Reduced by 2 with a narrower last column, then columns first.
            (
                1000,
                7003,
                (228, 1600),
                "6e1ce9bd10bdc70134ddc1909d18a0584f1ef32818ddbb7e9b2536ca577cf182",
                "b6ec62418d1b98df325480594a1ac1e21b004aaa1326a76f2173c30a1bf7a6c4",
            ),
            // Reduced by 3.
            (
                11000,
                700,
                (1600, 102),
                "0ee556fcb6d7231981cd27606b36904aac5096c910ad7210c700fc721a9bdd47",
                "f3312398a92497cf6d2df94069197fa6c2ae61df6b6af5eebbd88e4cc4527956",
            ),
            // Already small enough: only the crop resamples.
            (
                640,
                480,
                (640, 480),
                "9a1f29d451f4540cfcf031763ff3e03fb9d51db20ba5b898e6e9052ebd0c6aab",
                "8a3c5baf6f05ae5378e2e2ec45692dea7e62d72b81d84f4bdf3b91dde9ad19d0",
            ),
        ] {
            let image = thumbnail(noise(w, h), 1600);
            assert_eq!((image.width, image.height), size);
            assert_eq!(hash(&image), thumb, "thumbnail of {w}x{h}");
            assert_eq!(hash(&crate::clip::crop(&image)), crop, "crop of {w}x{h}");
        }
    }
}
