//! photo-raster: the working raster of one photo job. `photo_codec` starts it behind `isolate`, inside the
//! job folder that holds `original`.
//!
//! `lumen-backend photo-raster <dir> <mime> <preview|display|edit|analysis|delivery|metadata>`
//!
//! Stills decode here. HEIC/HEIF, AVIF, camera RAW and the WebP delivery use the image's programs
//! (ImageMagick, libavif's avifdec, LibRaw); each runs as a child behind its own `isolate` request,
//! bound to this process.
//! A raster has at most 8 megapixels, is upright, sRGB and 8 bit; `<mode>-source.json` names the
//! original's size and format. Sizes, orientation and bit depth follow Pillow, whose rasters the
//! renderer and the photo AI were qualified with.
use image::{
    DynamicImage, ImageDecoder, ImageFormat, ImageReader, RgbImage, imageops::FilterType,
    metadata::Orientation,
};
use moxcms::{ColorProfile, DataColorSpace, Layout, RenderingIntent, TransformOptions};
use std::{error::Error, fs::File, io::BufReader, path::Path, process::Stdio};

#[path = "photo_raster_metadata.rs"]
mod metadata;

type Failure = Box<dyn Error + Send + Sync>;

const CONVERT: &str = "/usr/bin/convert";
const AVIFDEC: &str = "/usr/bin/avifdec";

fn text(path: &Path) -> Result<&str, Failure> {
    path.to_str().ok_or("Invalid path".into())
}

/// One program of the image, restricted to the job folder like this process; returns its output.
/// Absolute paths only: a searched name would make std fork, and the sandbox denies that path's socket pair.
fn tool(root: &Path, argv: &[&str]) -> Result<Vec<u8>, Failure> {
    Ok(heard(root, argv)?.stdout)
}

/// Like `tool`, with what the program warned about.
fn heard(root: &Path, argv: &[&str]) -> Result<std::process::Output, Failure> {
    let dir = text(root)?;
    let request = lumen_isolate::arguments(&serde_json::json!({
        "root": dir,
        "binary": argv[0],
        "argv": argv,
        "env": {"HOME": dir, "TMPDIR": dir, "LANG": "C.UTF-8", "OMP_NUM_THREADS": "2"},
        "parent": std::process::id(),
        "chdir": true,
        "limits": {"memory": 2u64 << 30, "file": 512u64 << 20, "cpu": 60},
    }));
    let output = std::process::Command::new(std::env::current_exe()?)
        .args(request)
        .stdin(Stdio::null())
        .stderr(Stdio::piped())
        .output()?;
    if !output.status.success() {
        return Err(format!("{} failed", argv[0]).into());
    }
    Ok(output)
}

fn convert(root: &Path, arguments: &[&str]) -> Result<std::process::Output, Failure> {
    let limits = [
        CONVERT, "-limit", "memory", "512MiB", "-limit", "map", "0", "-limit", "disk", "0",
        "-limit", "thread", "2",
    ];
    heard(root, &[&limits, arguments].concat())
}

/// Pillow's `thumbnail`: the size of a `width`×`height` picture inside `x`×`y`; `None` keeps it.
fn fit(width: u32, height: u32, x: u32, y: u32) -> Option<(u32, u32)> {
    if x >= width && y >= height {
        return None;
    }
    let aspect = f64::from(width) / f64::from(height);
    let nearest = |number: f64, distance: &dyn Fn(f64) -> f64| {
        let (low, high) = (number.floor(), number.ceil());
        (if distance(high) < distance(low) {
            high
        } else {
            low
        })
        .max(1.0) as u32
    };
    let (x, y) = (f64::from(x), f64::from(y));
    Some(if x / y >= aspect {
        (nearest(y * aspect, &|n| (aspect - n / y).abs()), y as u32)
    } else {
        let distance = |n: f64| {
            if n == 0.0 {
                0.0
            } else {
                (aspect - x / n).abs()
            }
        };
        (x as u32, nearest(x / aspect, &distance))
    })
}

/// Eight bits per channel as Pillow reads PNG and TIFF: 16-bit greyscale by value, the other 16-bit
/// kinds by their high byte.
fn eight(image: DynamicImage) -> DynamicImage {
    use image::{GrayAlphaImage, GrayImage, RgbaImage};
    let (width, height) = (image.width(), image.height());
    let high = |values: &[u16]| values.iter().map(|v| (v >> 8) as u8).collect::<Vec<_>>();
    let made = match image {
        DynamicImage::ImageLuma16(p) => {
            let values = p.as_raw().iter().map(|v| (v / 257) as u8).collect();
            GrayImage::from_raw(width, height, values).map(DynamicImage::ImageLuma8)
        }
        DynamicImage::ImageLumaA16(p) => {
            GrayAlphaImage::from_raw(width, height, high(p.as_raw())).map(DynamicImage::ImageLumaA8)
        }
        DynamicImage::ImageRgb16(p) => {
            RgbImage::from_raw(width, height, high(p.as_raw())).map(DynamicImage::ImageRgb8)
        }
        DynamicImage::ImageRgba16(p) => {
            RgbaImage::from_raw(width, height, high(p.as_raw())).map(DynamicImage::ImageRgba8)
        }
        DynamicImage::ImageLuma8(_)
        | DynamicImage::ImageLumaA8(_)
        | DynamicImage::ImageRgb8(_)
        | DynamicImage::ImageRgba8(_) => Some(image),
        other if other.color().has_alpha() => Some(DynamicImage::ImageRgba8(other.into_rgba8())),
        other => Some(DynamicImage::ImageRgb8(other.into_rgb8())),
    };
    made.expect("the buffer keeps its pixel count")
}

/// JPEG XL, upright and in sRGB: jxl-oxide converts its own colour spaces (profiles through moxcms).
fn jxl(path: &Path) -> Result<DynamicImage, Failure> {
    use image::{GrayAlphaImage, GrayImage, RgbaImage};
    let mut picture = jxl_oxide::JxlImage::builder().open(path)?;
    picture.request_color_encoding(jxl_oxide::EnumColourEncoding::srgb(
        jxl_oxide::RenderingIntent::Perceptual,
    ));
    let render = picture.render_frame(0)?;
    let mut stream = render.stream();
    let (width, height, channels) = (stream.width(), stream.height(), stream.channels());
    let mut pixels = vec![0u8; width as usize * height as usize * channels as usize];
    stream.write_to_buffer(&mut pixels);
    match channels {
        1 => GrayImage::from_raw(width, height, pixels).map(DynamicImage::ImageLuma8),
        2 => GrayAlphaImage::from_raw(width, height, pixels).map(DynamicImage::ImageLumaA8),
        3 => RgbImage::from_raw(width, height, pixels).map(DynamicImage::ImageRgb8),
        4 => RgbaImage::from_raw(width, height, pixels).map(DynamicImage::ImageRgba8),
        _ => None,
    }
    .ok_or("Unsupported image".into())
}

/// Greyscale with alpha in a TIFF, which `image` refuses: two 8-bit samples per pixel.
struct GreyAlpha {
    width: u32,
    height: u32,
    orientation: Orientation,
    samples: Vec<u8>,
}

impl ImageDecoder for GreyAlpha {
    fn dimensions(&self) -> (u32, u32) {
        (self.width, self.height)
    }
    fn color_type(&self) -> image::ColorType {
        image::ColorType::La8
    }
    fn orientation(&mut self) -> image::ImageResult<Orientation> {
        Ok(self.orientation)
    }
    fn read_image(self, buffer: &mut [u8]) -> image::ImageResult<()> {
        buffer.copy_from_slice(&self.samples);
        Ok(())
    }
    fn read_image_boxed(self: Box<Self>, buffer: &mut [u8]) -> image::ImageResult<()> {
        (*self).read_image(buffer)
    }
}

/// What `image` leaves out of a TIFF: a profile of any size (large ones vanish there) and
/// greyscale with alpha.
fn tiff_extras(path: &Path) -> Result<(Option<Vec<u8>>, Option<GreyAlpha>), Failure> {
    use tiff::{
        ColorType,
        decoder::{Decoder, DecodingResult, Limits},
        tags::Tag,
    };
    let mut decoder =
        Decoder::new(BufReader::new(File::open(path)?))?.with_limits(Limits::unlimited());
    let profile = decoder.get_tag_u8_vec(Tag::IccProfile).ok();
    let two = ColorType::Multiband {
        bit_depth: 8,
        num_samples: 2,
    };
    // Black is zero, with one extra sample: Pillow's "LA".
    if decoder.colortype()? != two
        || decoder.find_tag_unsigned::<u16>(Tag::PhotometricInterpretation)? != Some(1)
        || decoder.find_tag(Tag::ExtraSamples)?.is_none()
    {
        return Ok((profile, None));
    }
    let (width, height) = decoder.dimensions()?;
    let orientation = decoder
        .find_tag_unsigned::<u8>(Tag::Orientation)?
        .and_then(Orientation::from_exif)
        .unwrap_or(Orientation::NoTransforms);
    match decoder.read_image()? {
        DecodingResult::U8(samples) if samples.len() == width as usize * height as usize * 2 => {
            let grey_alpha = GreyAlpha {
                width,
                height,
                orientation,
                samples,
            };
            Ok((profile, Some(grey_alpha)))
        }
        _ => Err("Unsupported image".into()),
    }
}

/// lcms, the reference, compensates the black point of a perceptual conversion into sRGB: the
/// darkest colour of the source becomes black. moxcms has no such option, so the same linear-light
/// scaling follows its transform. `black` is that darkest colour after the transform; matrix
/// profiles map it to black already and nothing changes.
fn compensate(pixels: &mut [u8], channels: usize, black: &[u8]) {
    let linear = |value: u8| {
        let v = f64::from(value) / 255.0;
        if v <= 0.04045 {
            v / 12.92
        } else {
            ((v + 0.055) / 1.055).powf(2.4)
        }
    };
    // Luminance under D50, at most L* 50 as in lcms.
    let floor = (0.2225 * linear(black[0]) + 0.7169 * linear(black[1]) + 0.0606 * linear(black[2]))
        .min(0.1842);
    if floor <= 0.0 {
        return;
    }
    let table: [u8; 256] = std::array::from_fn(|value| {
        let v = ((linear(value as u8) - floor) / (1.0 - floor)).max(0.0);
        let encoded = if v <= 0.003_130_8 {
            v * 12.92
        } else {
            1.055 * v.powf(1.0 / 2.4) - 0.055
        };
        (encoded * 255.0).round() as u8
    });
    for pixel in pixels.chunks_exact_mut(channels) {
        for value in &mut pixel[..3] {
            *value = table[usize::from(*value)];
        }
    }
}

/// A CMYK JPEG or TIFF through its profile; `image` alone only offers uncalibrated RGB for the inks.
fn inks(path: &Path, jpeg: bool, profile: &ColorProfile) -> Result<DynamicImage, Failure> {
    let mismatch = || Failure::from("The profile does not fit the picture");
    let (data, width, height) = if jpeg {
        use zune_core::{bytestream::ZCursor, colorspace::ColorSpace, options::DecoderOptions};
        let bytes = std::fs::read(path)?;
        let options = DecoderOptions::default()
            .set_strict_mode(false)
            .set_max_width(usize::MAX)
            .set_max_height(usize::MAX);
        let mut decoder = zune_jpeg::JpegDecoder::new_with_options(ZCursor::new(&bytes), options);
        decoder.decode_headers()?;
        let space = decoder.input_colorspace().ok_or_else(mismatch)?;
        let (width, height) = decoder.dimensions().ok_or_else(mismatch)?;
        if !matches!(space, ColorSpace::CMYK | ColorSpace::YCCK) {
            return Err(mismatch());
        }
        decoder.set_options(options.jpeg_set_out_colorspace(space));
        let mut data = decoder.decode()?;
        // Adobe stores the inks inverted, YCCK additionally as luma and chroma of that picture.
        for pixel in data.as_chunks_mut::<4>().0 {
            if space == ColorSpace::YCCK {
                let (y, cb, cr) = (
                    f32::from(pixel[0]),
                    f32::from(pixel[1]) - 128.0,
                    f32::from(pixel[2]) - 128.0,
                );
                pixel[0] = (y + 1.402 * cr).round().clamp(0.0, 255.0) as u8;
                pixel[1] = (y - 0.344_136 * cb - 0.714_136 * cr)
                    .round()
                    .clamp(0.0, 255.0) as u8;
                pixel[2] = (y + 1.772 * cb).round().clamp(0.0, 255.0) as u8;
            } else {
                for ink in &mut pixel[..3] {
                    *ink = 255 - *ink;
                }
            }
            pixel[3] = 255 - pixel[3];
        }
        (data, width, height)
    } else {
        use tiff::decoder::{Decoder, DecodingResult, Limits};
        let mut decoder =
            Decoder::new(BufReader::new(File::open(path)?))?.with_limits(Limits::unlimited());
        let (width, height) = decoder.dimensions()?;
        match (decoder.colortype()?, decoder.read_image()?) {
            (tiff::ColorType::CMYK(8), DecodingResult::U8(data)) => {
                (data, width as usize, height as usize)
            }
            _ => return Err(mismatch()),
        }
    };
    let (mut out, mut black) = (vec![0; width * height * 3], [0; 3]);
    let transform = profile.create_transform_8bit(
        Layout::Rgba,
        &ColorProfile::new_srgb(),
        Layout::Rgb,
        intent(),
    )?;
    transform.transform(&data, &mut out)?;
    transform.transform(&[255; 4], &mut black)?;
    compensate(&mut out, 3, &black);
    RgbImage::from_raw(width as u32, height as u32, out)
        .map(DynamicImage::ImageRgb8)
        .ok_or_else(mismatch)
}

fn intent() -> TransformOptions {
    TransformOptions {
        rendering_intent: RenderingIntent::Perceptual,
        ..Default::default()
    }
}

/// sRGB pixels, RGB or RGBA; an embedded profile is converted, alpha stays as it is.
fn srgb(image: DynamicImage, profile: Option<&ColorProfile>) -> Result<DynamicImage, Failure> {
    let alpha = image.color().has_alpha();
    let Some(profile) = profile else {
        return Ok(if alpha {
            DynamicImage::ImageRgba8(image.into_rgba8())
        } else {
            DynamicImage::ImageRgb8(image.into_rgb8())
        });
    };
    let (width, height) = (image.width(), image.height());
    // The layouts, the output channels and the source's darkest colour (opaque).
    let (from, to, channels, dark): (_, _, _, &[u8]) = match (image.color().has_color(), alpha) {
        (false, false) => (Layout::Gray, Layout::Rgb, 3, &[0]),
        (false, true) => (Layout::GrayAlpha, Layout::Rgba, 4, &[0, 255]),
        (true, false) => (Layout::Rgb, Layout::Rgb, 3, &[0, 0, 0]),
        (true, true) => (Layout::Rgba, Layout::Rgba, 4, &[0, 0, 0, 255]),
    };
    let (mut out, mut black) = (vec![0; width as usize * height as usize * channels], [0; 4]);
    let transform = profile.create_transform_8bit(from, &ColorProfile::new_srgb(), to, intent())?;
    transform.transform(image.as_bytes(), &mut out)?;
    transform.transform(dark, &mut black[..channels])?;
    compensate(&mut out, channels, &black);
    let made = if alpha {
        image::RgbaImage::from_raw(width, height, out).map(DynamicImage::ImageRgba8)
    } else {
        RgbImage::from_raw(width, height, out).map(DynamicImage::ImageRgb8)
    };
    made.ok_or("Unsupported image".into())
}

/// Editing needs known colours: an unprofiled PNG must not declare another transfer curve or other
/// primaries. Only the PNG a codec program wrote from HEIC/AVIF (`converted`) may name the sRGB
/// primaries without the sRGB chunk.
fn qualified(path: &Path, converted: bool) -> Result<(), Failure> {
    let reader = png::Decoder::new(BufReader::new(File::open(path)?)).read_info()?;
    let info = reader.info();
    if info.icc_profile.is_some() {
        return Ok(());
    }
    if info
        .gama_chunk
        .is_some_and(|gamma| !matches!(gamma.into_scaled(), 45455 | 45450))
    {
        return Err("Unqualified transfer curve".into());
    }
    if let (Some(c), None) = (info.chrm_chunk, info.srgb) {
        let primaries = [
            c.white.0, c.white.1, c.red.0, c.red.1, c.green.0, c.green.1, c.blue.0, c.blue.1,
        ]
        .map(|value| value.into_scaled());
        if !converted || primaries != [31270, 32900, 64000, 33000, 30000, 60000, 15000, 6000] {
            return Err("Unqualified color primaries".into());
        }
    }
    Ok(())
}

/// The turn an AVIF asks for with its `irot` (quarter turns anti-clockwise) and `imir` (0 mirrors
/// top-to-bottom, 1 left-to-right) properties, as avifdec lists them; libavif's own EXIF mapping.
fn avif_orientation(listing: &[u8]) -> Orientation {
    let listing = String::from_utf8_lossy(listing);
    let number = |label: &str| {
        let line = listing
            .lines()
            .find_map(|line| line.trim_start().strip_prefix(label))?;
        line.chars().find_map(|letter| letter.to_digit(10))
    };
    let exif = match (number("* irot (Rotation)"), number("* imir (Mirror)")) {
        (Some(1), None) => 8,
        (Some(1), Some(0)) => 5,
        (Some(1), Some(_)) => 7,
        (Some(2), None) => 3,
        (Some(2), Some(0)) => 2,
        (Some(2), Some(_)) => 4,
        (Some(3), None) => 6,
        (Some(3), Some(0)) => 7,
        (Some(3), Some(_)) => 5,
        (_, None) => 1,
        (_, Some(0)) => 4,
        (_, Some(_)) => 2,
    };
    Orientation::from_exif(exif).unwrap_or(Orientation::NoTransforms)
}

/// LibRaw's picture size from `raw-identify -v` ("Image size:  W x H").
fn raw_size(listing: &[u8]) -> Option<(u32, u32)> {
    let listing = String::from_utf8_lossy(listing);
    let line = listing
        .lines()
        .find_map(|line| line.strip_prefix("Image size:"))?;
    let (width, height) = line.split_once('x')?;
    Some((width.trim().parse().ok()?, height.trim().parse().ok()?))
}

/// The same horizontal and vertical comparisons as the renderer, on its 9 × 9 RGB sample.
fn comparison(sample: &[u8]) -> Result<String, Failure> {
    let rgb: &[u8; 243] = sample.try_into()?;
    let gray: [f64; 81] = std::array::from_fn(|i| {
        let [r, g, b] = rgb.as_chunks::<3>().0[i].map(f64::from);
        0.299 * r + 0.587 * g + 0.114 * b
    });
    if gray.iter().copied().fold(0., f64::max) - gray.iter().copied().fold(255., f64::min) < 24. {
        return Ok(String::new());
    }
    let mut hash = String::with_capacity(128);
    for y in 0..8 {
        for x in 0..8 {
            let i = y * 9 + x;
            for other in [i + 1, i + 9] {
                hash.push(if gray[i] > gray[other] { '1' } else { '0' });
            }
        }
    }
    Ok(hash)
}

/// One decode and one colour conversion for the WebPs and the comparison sample.
/// Only JPEG needs a decode size hint: keep the original dimensions for metadata.
fn display(root: &Path, mime: &str) -> Result<(), Failure> {
    use zune_core::{colorspace::ColorSpace, options::DecoderOptions};
    let dir = text(root)?;
    let path = root.join("original");
    let mut args = Vec::new();
    let (hint, preview, thumbnail);
    let (format, size, profile, space) = if mime == "image/jpeg" {
        let options = DecoderOptions::default()
            .set_strict_mode(false)
            .set_max_width(usize::MAX)
            .set_max_height(usize::MAX);
        let mut decoder =
            zune_jpeg::JpegDecoder::new_with_options(BufReader::new(File::open(&path)?), options);
        decoder.decode_headers()?;
        let space = match decoder.input_colorspace() {
            Some(ColorSpace::RGB | ColorSpace::YCbCr) => DataColorSpace::Rgb,
            Some(ColorSpace::Luma) => DataColorSpace::Gray,
            _ => return Err("Use the full renderer for this colour space".into()),
        };
        let (w, h) = decoder.dimensions().ok_or("Missing JPEG dimensions")?;
        let (w, h) = (u32::try_from(w)?, u32::try_from(h)?);
        let turn = decoder
            .exif()
            .and_then(|exif| Orientation::from_exif_chunk(exif));
        let turned = matches!(
            turn,
            Some(
                Orientation::Rotate90
                    | Orientation::Rotate270
                    | Orientation::Rotate90FlipH
                    | Orientation::Rotate270FlipH
            )
        );
        let (width, height) = if turned { (h, w) } else { (w, h) };
        let (x, y) = fit(width, height, 2048, 2048).unwrap_or((width, height));
        let (a, b) = fit(width, height, 320, 320).unwrap_or((width, height));
        // libjpeg never decodes below this size, which it takes as the picture is stored.
        let (stored_x, stored_y) = if turned { (y, x) } else { (x, y) };
        hint = format!("jpeg:size={stored_x}x{stored_y}");
        args.extend(["-define", hint.as_str()]);
        preview = format!("{x}x{y}!");
        thumbnail = format!("{a}x{b}!");
        ("jpeg", Some((width, height)), decoder.icc_profile(), space)
    } else {
        preview = "2048x2048>".to_owned();
        thumbnail = "320x320>".to_owned();
        (
            "heif",
            None,
            metadata::heif_profile(&path).ok_or("Unknown HEIF properties")?,
            DataColorSpace::Rgb,
        )
    };
    let input = format!(
        "{}:{dir}/original[0]",
        if format == "jpeg" { "jpeg" } else { "heic" }
    );
    args.extend([
        &input,
        "-auto-orient",
        "-format",
        "%w %h",
        "-write",
        "info:",
        // Shrink before the colours: the conversion then works on the preview's pixels, not on the photo's.
        "-filter",
        "Lanczos",
        "-resize",
        &preview,
    ]);
    let (source, target);
    if let Some(profile) = profile {
        if ColorProfile::new_from_slice(&profile)?.color_space != space {
            return Err("Mismatched colour profile".into());
        }
        source = format!("{dir}/source.icc");
        target = format!("{dir}/srgb.icc");
        std::fs::write(&source, profile)?;
        std::fs::write(&target, ColorProfile::new_srgb().encode()?)?;
        args.extend([
            "+profile",
            "icc",
            "-profile",
            &source,
            "-intent",
            "perceptual",
            "-black-point-compensation",
            "-profile",
            &target,
        ]);
    }
    let dimensions = convert(
        root,
        &[
            args.as_slice(),
            &[
                "-colorspace",
                "sRGB",
                "-strip",
                "-quality",
                "84",
                "-define",
                "webp:method=4",
                "-write",
                &format!("webp:{dir}/preview.webp"),
                "-resize",
                &thumbnail,
                "-write",
                &format!("webp:{dir}/thumbnail.webp"),
                "-resize",
                "9x9!",
                "-depth",
                "8",
                &format!("rgb:{dir}/sample.rgb"),
            ],
        ]
        .concat(),
    )?;
    // libjpeg still delivers a picture from a file that ends early, and only says so here.
    let cut = String::from_utf8_lossy(&dimensions.stderr).contains("Premature end of JPEG file");
    let (w, h) = std::str::from_utf8(&dimensions.stdout)?
        .trim()
        .split_once(' ')
        .ok_or("Missing dimensions")?;
    let (w, h) = (w.parse()?, h.parse()?);
    let (width, height) = size.unwrap_or((w, h));
    // Of two EXIF blocks ImageMagick 6 follows the first and the decoder above the last: never squash.
    if (w > h) != (width > height) {
        return Err("Use the full renderer for this orientation".into());
    }
    let sample = std::fs::read(root.join("sample.rgb"))?;
    let mut found = serde_json::json!({"width":width,"height":height,"format":format,
         "comparison_version":1, "comparison_hash":comparison(&sample)?});
    if cut {
        found["truncated"] = true.into();
    }
    println!("{found}");
    Ok(())
}

fn raster(root: &Path, mime: &str, mode: &str) -> Result<(), Failure> {
    let dir = text(root)?;
    let original = format!("{dir}/original");
    let (mut source, mut produced, mut sensor) = (original.clone(), None, None);
    let mut turn = Orientation::NoTransforms;
    if mime.starts_with("image/x-") {
        // Camera RAW: half size, camera white balance, sRGB, 8 bit; as rawpy's postprocess did.
        sensor = Some(
            raw_size(&tool(root, &["/usr/bin/raw-identify", "-v", &original])?)
                .ok_or("Unsupported image")?,
        );
        source = format!("{dir}/raw-source.tiff");
        // As rawpy did, only DNG brings its own colour matrix (`-M`: none for the others).
        let matrix: &[&str] = if mime == "image/x-adobe-dng" {
            &[]
        } else {
            &["-M"]
        };
        let (program, output) = (
            ["/usr/bin/dcraw_emu", "-h", "-w"],
            ["-o", "1", "-T", "-Z", &source, &original],
        );
        // `dcraw_emu` ends successfully even without a picture; the missing file fails below.
        tool(root, &[&program, matrix, &output].concat())?;
        produced = Some("raw");
    } else if mime == "image/avif" {
        // libavif's own program keeps alpha and the profile. Up to 0.11 it leaves the picture as
        // stored and only names the turn; later versions were not qualified for turned pictures.
        source = format!("{dir}/heif-source.png");
        turn = avif_orientation(&tool(
            root,
            &[AVIFDEC, "--jobs", "2", "-d", "8", &original, &source],
        )?);
        if turn != Orientation::NoTransforms
            && !tool(root, &[AVIFDEC, "--version"])?.starts_with(b"Version: 0.")
        {
            return Err("This avifdec is not qualified for turned pictures".into());
        }
        produced = Some("avif");
    } else if matches!(mime, "image/heic" | "image/heif") {
        source = format!("{dir}/heif-source.png");
        let (input, output) = (format!("heic:{original}[0]"), format!("png:{source}"));
        let colours: &[&str] = if mode == "edit" {
            &["-colorspace", "sRGB"]
        } else {
            &[]
        };
        convert(
            root,
            &[
                &[&input, "-auto-orient"],
                colours,
                &["-depth", "8", &output],
            ]
            .concat(),
        )?;
        produced = Some("heif");
    }
    let (width, height, format, mut image, mut profile, orientation);
    if mime == "image/jxl" {
        image = jxl(Path::new(&source))?;
        (width, height, format) = (image.width(), image.height(), "jxl");
        (profile, orientation) = (None, Orientation::NoTransforms);
    } else {
        let mut reader =
            ImageReader::new(BufReader::new(File::open(&source)?)).with_guessed_format()?;
        let kind = reader.format();
        format = match (produced, kind) {
            (Some(name), _) => name,
            (None, Some(ImageFormat::Jpeg)) => "jpeg",
            (None, Some(ImageFormat::Png)) => "png",
            (None, Some(ImageFormat::Gif)) => "gif",
            (None, Some(ImageFormat::Bmp)) => "bmp",
            (None, Some(ImageFormat::Tiff)) => "tiff",
            (None, Some(ImageFormat::WebP)) => "webp",
            _ => return Err("Unsupported image".into()),
        };
        let (embedded, grey_alpha) = match format {
            "tiff" => tiff_extras(Path::new(&source))?,
            _ => (None, None),
        };
        // The process limits bound memory; compressed size is not a pixel budget.
        reader.no_limits();
        let mut decoder: Box<dyn ImageDecoder> = match grey_alpha {
            Some(decoder) => Box::new(decoder),
            None => Box::new(reader.into_decoder()?),
        };
        (width, height) = decoder.dimensions();
        let direct = matches!(format, "jpeg" | "png");
        if mode == "preview" && direct && u64::from(width) * u64::from(height) <= 8_000_000 {
            return Ok(()); // The renderer reads such an original itself.
        }
        profile = match (format, embedded) {
            // LibRaw's TIFF names its own gamma curve; rawpy's pixels counted as sRGB.
            ("raw", _) => None,
            ("tiff", embedded) => embedded,
            _ => decoder.icc_profile()?,
        }
        .filter(|bytes| !bytes.is_empty())
        .map(|bytes| ColorProfile::new_from_slice(&bytes))
        .transpose()?;
        if mode == "edit" && profile.is_none() && kind == Some(ImageFormat::Png) {
            qualified(Path::new(&source), produced.is_some())?;
        }
        // Converted pictures arrive upright (AVIF: with its named turn); their EXIF describes the
        // stored original.
        orientation = match produced {
            Some(_) => turn,
            None => decoder.orientation()?,
        };
        let cmyk = profile
            .as_ref()
            .is_some_and(|p| p.color_space == DataColorSpace::Cmyk);
        image = match profile.take_if(|_| cmyk && matches!(format, "jpeg" | "tiff")) {
            Some(printer) => {
                drop(decoder);
                inks(Path::new(&source), format == "jpeg", &printer)?
            }
            None => eight(DynamicImage::from_decoder(decoder)?),
        };
        // A GIF without transparency is opaque RGB.
        if format == "gif"
            && image
                .as_rgba8()
                .is_some_and(|p| p.pixels().all(|p| p[3] == 255))
        {
            image = DynamicImage::ImageRgb8(image.into_rgb8());
        }
    }
    let target = if sensor.is_some() {
        fit(width, height, 2828, 2828)
    } else {
        let scale = (8_000_000.0 / (f64::from(width) * f64::from(height)))
            .powf(0.5)
            .min(1.0);
        let x = ((f64::from(width) * scale) as u32).max(1);
        let y = ((f64::from(height) * scale) as u32).max(1);
        // Pillow decodes a JPEG at 1/2, 1/4 or 1/8 while that covers the target; the final size
        // follows that intermediate picture.
        let step = match (width / x).min(height / y) {
            _ if format != "jpeg" => 1,
            8.. => 8,
            4.. => 4,
            2.. => 2,
            _ => 1,
        };
        let (w, h) = (width.div_ceil(step), height.div_ceil(step));
        Some(fit(w, h, x, y).unwrap_or((w, h))).filter(|size| *size != (width, height))
    };
    if let Some((w, h)) = target {
        image = image.resize_exact(w, h, FilterType::Lanczos3);
    }
    image.apply_orientation(orientation);
    let image = srgb(image, profile.as_ref())?;
    let (mut width, mut height) = sensor.unwrap_or((width, height));
    let turned = match sensor {
        // LibRaw turned the picture when its shape differs from the sensor's.
        Some(_) => (image.width() > image.height()) != (width > height),
        None => matches!(
            orientation,
            Orientation::Rotate90
                | Orientation::Rotate270
                | Orientation::Rotate90FlipH
                | Orientation::Rotate270FlipH
        ),
    };
    if turned {
        (width, height) = (height, width);
    }
    image.save_with_format(root.join(format!("{mode}-source.png")), ImageFormat::Png)?;
    std::fs::write(
        root.join(format!("{mode}-source.json")),
        format!(r#"{{"width": {width}, "height": {height}, "format": "{format}"}}"#),
    )?;
    Ok(())
}

fn run(arguments: &[String]) -> Result<(), Failure> {
    let [dir, mime, mode] = arguments else {
        return Err(
            "Usage: photo-raster DIR MIME preview|display|edit|analysis|delivery|metadata".into(),
        );
    };
    let root = Path::new(dir);
    let mime = crate::photo_catalog::ALIASES
        .iter()
        .find(|alias| alias.0 == mime)
        .map_or(mime.as_str(), |alias| alias.1);
    match mode.as_str() {
        "metadata" => {
            println!("{}", metadata::read(root, mime));
            Ok(())
        }
        "delivery" => {
            // The renderer's JPEGs as WebP for the browser; no freely licensed Rust encoder is lossy.
            for kind in ["thumbnail", "preview"] {
                let (input, output) = (
                    format!("jpeg:{dir}/{kind}.jpg"),
                    format!("webp:{dir}/{kind}.webp"),
                );
                convert(
                    root,
                    &[
                        &input,
                        "-quality",
                        "84",
                        "-define",
                        "webp:method=4",
                        &output,
                    ],
                )?;
            }
            Ok(())
        }
        "display" => {
            if display(root, mime).is_ok() {
                return Ok(());
            }
            // Unsupported input, profile or codec: the full renderer handles the original.
            raster(root, mime, "preview")
        }
        "preview" | "edit" | "analysis" => raster(root, mime, mode),
        _ => Err("Unsupported working raster".into()),
    }
}

pub fn main(arguments: &[String]) -> i32 {
    match run(arguments) {
        Ok(()) => 0,
        Err(error) => {
            eprintln!("{error}");
            1
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn sizes_follow_pillow_thumbnail() {
        assert_eq!(fit(640, 480, 640, 480), None);
        assert_eq!(fit(3840, 2560, 3464, 2309), Some((3463, 2309)));
        assert_eq!(fit(4000, 3000, 3265, 2449), Some((3265, 2449)));
        assert_eq!(fit(4128, 2752, 2828, 2828), Some((2828, 1885)));
        assert_eq!(fit(2752, 4128, 2828, 2828), Some((1885, 2828)));
        assert_eq!(fit(9000, 2, 2828, 2828), Some((2828, 1)));
    }

    #[test]
    fn sixteen_bits_follow_pillow() {
        let grey = image::ImageBuffer::from_raw(2, 1, vec![65535u16, 256]).unwrap();
        assert_eq!(eight(DynamicImage::ImageLuma16(grey)).as_bytes(), [255, 0]);
        let colour = image::ImageBuffer::from_raw(1, 1, vec![0x01ffu16, 0xff00, 0x8080]).unwrap();
        assert_eq!(
            eight(DynamicImage::ImageRgb16(colour)).as_bytes(),
            [1, 255, 128]
        );
    }

    #[test]
    fn the_darkest_colour_becomes_black() {
        let mut pixels = [28, 27, 27, 255, 255, 255, 0, 0, 0];
        compensate(&mut pixels, 3, &[28, 27, 27]);
        assert_eq!(pixels[..3], [2, 0, 0]);
        assert_eq!(pixels[3..], [255, 255, 255, 0, 0, 0]);
        let mut same = [1, 2, 3, 4];
        compensate(&mut same, 4, &[0, 0, 0, 255]);
        assert_eq!(same, [1, 2, 3, 4]);
    }

    #[test]
    fn avif_turns_follow_libavif() {
        let listing = |text: &str| avif_orientation(text.as_bytes());
        let both = " * Transformations:\n    * irot (Rotation)      : 1\n    * imir (Mirror)        : Mode 0 (top-to-bottom)\n";
        assert_eq!(listing(both), Orientation::Rotate90FlipH);
        assert_eq!(
            listing("    * irot (Rotation)      : 3\n"),
            Orientation::Rotate90
        );
        assert_eq!(
            listing("    * irot (Rotation)      : 1\n"),
            Orientation::Rotate270
        );
        assert_eq!(
            listing("    * imir (Mirror)        : Mode 1 (left-to-right)\n"),
            Orientation::FlipHorizontal
        );
        assert_eq!(
            listing(" * Transformations: None\n * Bit Depth      : 8\n"),
            Orientation::NoTransforms
        );
    }

    #[test]
    fn reads_the_picture_size_of_libraw() {
        let listing = b"Thumb size:  1616 x 1080\nFull size:   2816 x 1872\nImage size:  2784 x 1872\nOutput size: 2784 x 1872\n";
        assert_eq!(raw_size(listing), Some((2784, 1872)));
        assert_eq!(raw_size(b"Image size: none"), None);
    }
}
