//! The Pillow operations the retired Python steps applied to their pictures, for 8-bit pictures with
//! the same pixels: `Image.resize(size, BILINEAR | BICUBIC | LANCZOS)` and `Image.thumbnail(size)`
//! (bicubic, integer reduction first when the picture is more than twice as large as needed).
//! Stored face embeddings, category scores and edited pictures were computed from exactly these pixels.

pub struct Picture {
    pub width: usize,
    pub height: usize,
    /// Values per pixel: 1 (grey, a mask), 3 (RGB) or 4 (RGBA).
    pub channels: usize,
    /// Rows of pixels.
    pub data: Vec<u8>,
}

/// The fixed picture of the models' self-checks; the image build's export scripts make the same.
pub fn pattern(width: usize, height: usize) -> Picture {
    let data = (0..width * height * 3)
        .map(|index| {
            let (pixel, channel) = (index / 3, index % 3);
            ((pixel / width * 7 + pixel % width * 13 + channel * 31) % 256) as u8
        })
        .collect();
    Picture {
        width,
        height,
        channels: 3,
        data,
    }
}

#[derive(Clone, Copy)]
pub enum Filter {
    Bilinear,
    Bicubic,
    Lanczos,
}

impl Filter {
    /// Input pixels on either side that count at scale 1.
    fn support(self) -> f64 {
        match self {
            Filter::Bilinear => 1.0,
            Filter::Bicubic => 2.0,
            Filter::Lanczos => 3.0,
        }
    }

    fn weight(self, x: f64) -> f64 {
        let sinc = |x: f64| {
            if x == 0.0 {
                1.0
            } else {
                (x * std::f64::consts::PI).sin() / (x * std::f64::consts::PI)
            }
        };
        match self {
            Filter::Bilinear => (1.0 - x.abs()).max(0.0),
            // Keys cubic with a = -0.5.
            Filter::Bicubic => {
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
            Filter::Lanczos if (-3.0..3.0).contains(&x) => sinc(x) * sinc(x / 3.0),
            Filter::Lanczos => 0.0,
        }
    }
}

const PRECISION: u32 = 22;

/// For every output position: the first input position and the weights in 22-bit fixed point.
fn weights(
    filter: Filter,
    input: usize,
    from: f64,
    to: f64,
    output: usize,
) -> Vec<(usize, Vec<i32>)> {
    let scale = (to - from) / output as f64;
    let stretch = scale.max(1.0);
    let support = filter.support() * stretch;
    (0..output)
        .map(|index| {
            let center = from + (index as f64 + 0.5) * scale;
            let first = ((center - support + 0.5) as i64).max(0) as usize;
            let last = ((center + support + 0.5) as i64).min(input as i64) as usize;
            let raw: Vec<f64> = (first..last)
                .map(|x| filter.weight((x as f64 - center + 0.5) * (1.0 / stretch)))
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
fn blend(source: &[u8], start: usize, step: usize, kernel: &[i32], out: &mut [u8]) {
    for (channel, value) in out.iter_mut().enumerate() {
        let mut sum = 1i32 << (PRECISION - 1);
        for (tap, weight) in kernel.iter().enumerate() {
            sum += i32::from(source[start + tap * step + channel]) * weight;
        }
        *value = (sum >> PRECISION).clamp(0, 255) as u8;
    }
}

/// `Image.resize((width, height), filter, box=(0, 0, right, bottom))`.
fn resample(
    image: &Picture,
    width: usize,
    height: usize,
    filter: Filter,
    (right, bottom): (f64, f64),
) -> Picture {
    let channels = image.channels;
    let rows = |source: &Picture| -> Picture {
        if width == source.width && right == source.width as f64 {
            return Picture {
                data: source.data.clone(),
                ..*source
            };
        }
        let taps = weights(filter, source.width, 0.0, right, width);
        let mut data = vec![0u8; width * source.height * channels];
        for (row, line) in data.chunks_exact_mut(width * channels).enumerate() {
            for ((first, kernel), pixel) in taps.iter().zip(line.chunks_exact_mut(channels)) {
                let start = (row * source.width + first) * channels;
                blend(&source.data, start, channels, kernel, pixel);
            }
        }
        Picture {
            width,
            data,
            ..*source
        }
    };
    let columns = |source: &Picture| -> Picture {
        if height == source.height && bottom == source.height as f64 {
            return Picture {
                data: source.data.clone(),
                ..*source
            };
        }
        let line = source.width * channels;
        let taps = weights(filter, source.height, 0.0, bottom, height);
        let mut data = vec![0u8; line * height];
        for ((first, kernel), out) in taps.iter().zip(data.chunks_exact_mut(line)) {
            for (column, pixel) in out.chunks_exact_mut(channels).enumerate() {
                let start = first * line + column * channels;
                blend(&source.data, start, line, kernel, pixel);
            }
        }
        Picture {
            height,
            data,
            ..*source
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

pub fn resize(image: &Picture, width: usize, height: usize, filter: Filter) -> Picture {
    let whole = (image.width as f64, image.height as f64);
    resample(image, width, height, filter, whole)
}

/// `Image.reduce((fx, fy))`: averages of whole blocks; blocks at the right and lower edge are smaller.
fn reduce(image: &Picture, fx: usize, fy: usize) -> Picture {
    let channels = image.channels;
    let (width, height) = (image.width.div_ceil(fx), image.height.div_ceil(fy));
    let mut data = vec![0u8; width * height * channels];
    for y in 0..height {
        let rows = y * fy..((y + 1) * fy).min(image.height);
        for x in 0..width {
            let columns = x * fx..((x + 1) * fx).min(image.width);
            let count = (rows.len() * columns.len()) as u32;
            // Pillow divides by multiplying with a single-precision reciprocal.
            let multiplier = (4294967296.0f32 / (256 * count) as f32) as u32;
            for channel in 0..channels {
                let mut sum = count / 2;
                for row in rows.clone() {
                    for column in columns.clone() {
                        let index = (row * image.width + column) * channels + channel;
                        sum += u32::from(image.data[index]);
                    }
                }
                data[(y * width + x) * channels + channel] = ((sum * multiplier) >> 24) as u8;
            }
        }
    }
    Picture {
        width,
        height,
        channels,
        data,
    }
}

/// `Image.thumbnail((limit, limit))`: unchanged when it already fits.
pub fn thumbnail(image: Picture, limit: usize) -> Picture {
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
        return resize(&image, width, height, Filter::Bicubic);
    }
    // The reduced picture's box is passed on in single precision, as Pillow's C interface does.
    let edge = |size: usize, factor: usize| f64::from((size as f64 / factor as f64) as f32);
    let within = (edge(w, fx), edge(h, fy));
    resample(
        &reduce(&image, fx, fy),
        width,
        height,
        Filter::Bicubic,
        within,
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use sha2::{Digest, Sha256};

    /// Noise that drives the cubic's negative lobes into clipping.
    fn noise(width: usize, height: usize) -> Picture {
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
        Picture {
            width,
            height,
            channels: 3,
            data,
        }
    }

    fn hash(image: &Picture) -> String {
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

    /// Hashes of Pillow 13.0.0's `resize` for the same noise, as the editing step uses it: bilinear
    /// to the cutout network's square, Lanczos for masks (one channel) and tiles.
    #[test]
    fn bilinear_and_lanczos_are_pillows() {
        use Filter::{Bilinear, Lanczos};
        for (filter, channels, from, to, expected) in [
            (
                Bilinear,
                3,
                (2449, 3265),
                (320, 320),
                "06a292ba44dd2b9908ff17b4fb50a7b9fab8a5b24fea79f0134b54a035a8c5c2",
            ),
            (
                Bilinear,
                3,
                (1, 1),
                (320, 320),
                "0abf85ed9afa37e6585a12b042d586a69eaf8234ce550057e82a77da9156b8bf",
            ),
            // Columns first.
            (
                Bilinear,
                3,
                (200, 3000),
                (320, 320),
                "887a90e7fca25cad7f17c0a2df26057d3a83b29180a59dba7f7e49d8af9437c7",
            ),
            (
                Lanczos,
                1,
                (320, 320),
                (2449, 3265),
                "caeae4c470105a1f2c1a0ab86b1ba53bf37659fe6de3225da2c9ae1ffb594bc9",
            ),
            (
                Lanczos,
                1,
                (320, 320),
                (3000, 200),
                "b786694f0136fe9d3fb056559af4f2f29c05e7a9ca30da857d499f85d13feaaf",
            ),
            (
                Lanczos,
                3,
                (656, 512),
                (164, 128),
                "9982b1f58e6986862037703c32eceab64eb6e58f6c179b231f6da89079c87583",
            ),
            (
                Lanczos,
                3,
                (148, 800),
                (37, 200),
                "3ff4b034aaa927cf5f75914251233536c4a55b6b5663a0f7a2584949bb4c05a9",
            ),
            (
                Lanczos,
                1,
                (33, 77),
                (66, 154),
                "872a1b137ecab2c360bfe647901125b198e617687f44b79bd0184f15939d544e",
            ),
            (
                Lanczos,
                1,
                (1, 1),
                (2, 2),
                "df3f619804a92fdb4057192dc43dd748ea778adc52bc498ce80524c014b81119",
            ),
        ] {
            let mut source = noise(from.0, from.1);
            if channels == 1 {
                // The red values as a grey picture.
                source = Picture {
                    channels: 1,
                    data: source.data.iter().step_by(3).copied().collect(),
                    ..source
                };
            }
            let resized = resize(&source, to.0, to.1, filter);
            assert_eq!(hash(&resized), expected, "{from:?} to {to:?}");
        }
    }
}
