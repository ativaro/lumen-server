//! Runs only in the isolated photo-raster child. Metadata failure must not prevent decoding pixels.
use super::{CONVERT, tool};
use crate::photo_capture::{WALL, valid};
use jiff::{
    Timestamp,
    civil::{Date, DateTime, Time},
    tz::TimeZone,
};
use nom_exif::{EntryValue, ExifTag as E, Metadata, TrackInfoTag as T};
use serde_json::{Value, json};
use std::path::Path;

fn wall(value: &EntryValue) -> Option<String> {
    let local = value.as_datetime()?.into_naive().format(WALL).to_string();
    sensible(DateTime::strptime(WALL, &local).ok()?)
}

fn sensible(time: DateTime) -> Option<String> {
    let day = Timestamp::now().to_zoned_datetime(TimeZone::UTC).date();
    valid(time, day.tomorrow().ok()?).then(|| time.strftime(WALL).to_string())
}

/// Some programs write 2019-08-04 10:00, or the day alone. nom-exif passes over such a tag in silence, so the
/// text is read once more and understood as migration 505 did for the photos that were already there.
fn loose(root: &Path, path: &Path) -> Option<String> {
    let both = "%[EXIF:DateTimeOriginal]\n%[EXIF:DateTimeDigitized]";
    let text = tool(
        root,
        &[CONVERT, "-ping", path.to_str()?, "-format", both, "info:-"],
    )
    .ok()?;
    std::str::from_utf8(&text).ok()?.lines().find_map(|text| {
        let day = text.get(..10)?.replace(':', "-");
        let date = Date::strptime("%F", &day).ok()?;
        let time = text.get(10..).filter(|rest| rest.starts_with([' ', 'T']));
        let time = time.and_then(|rest| {
            [("%H:%M:%S", 1..9), ("%H:%M", 1..6)]
                .into_iter()
                .find_map(|(format, part)| Time::strptime(format, rest.get(part)?).ok())
        });
        (date.to_string() == day)
            .then(|| sensible(date.to_datetime(time.unwrap_or_default())))
            .flatten()
    })
}

fn raw(root: &Path, path: &Path, out: &mut Value) -> Option<()> {
    let listing = tool(root, &["/usr/bin/raw-identify", "-v", path.to_str()?]).ok()?;
    for line in std::str::from_utf8(&listing).ok()?.lines() {
        if let Some(text) = line.strip_prefix("Timestamp:")
            && let Ok(time) = DateTime::strptime("%a %b %e %T %Y", text.trim())
        {
            out["captured_local"] = json!(time.strftime(WALL).to_string());
        }
        if let Some(camera) = line.strip_prefix("Camera:") {
            let camera = camera.split(" ID:").next()?.trim();
            if let Some((make, model)) = camera.split_once(' ') {
                out["make"] = json!(make);
                out["model"] = json!(model);
            } else {
                out["model"] = json!(camera);
            }
        }
    }
    Some(())
}

use std::fs::File;
use std::io::{Read, Seek, SeekFrom};
use std::ops::Range;

/// One ISO base media box, bounded by the enclosing box.
fn next_box(file: &mut File, scope: Range<u64>) -> Option<([u8; 4], Range<u64>)> {
    let pos = scope.start;
    if scope.end.checked_sub(pos)? < 8 {
        return None;
    }
    file.seek(SeekFrom::Start(pos)).ok()?;
    let mut header = [0; 8];
    file.read_exact(&mut header).ok()?;
    let size = u32::from_be_bytes(header[..4].try_into().ok()?);
    let (start, end) = match size {
        0 => (pos + 8, scope.end),
        1 => {
            let mut large = [0; 8];
            file.read_exact(&mut large).ok()?;
            (
                pos.checked_add(16)?,
                pos.checked_add(u64::from_be_bytes(large))?,
            )
        }
        n => (pos + 8, pos.checked_add(n.into())?),
    };
    if end < start || end > scope.end {
        return None;
    }
    Some((header[4..].try_into().ok()?, start..end))
}

fn find(file: &mut File, mut scope: Range<u64>, kind: &[u8; 4]) -> Option<Range<u64>> {
    while scope.end.checked_sub(scope.start)? >= 8 {
        let (name, body) = next_box(file, scope.clone())?;
        if &name == kind {
            return Some(body);
        }
        scope.start = body.end;
    }
    None
}

/// The server image's HEIC reader decodes the pixels but may drop the ICC profile.
/// Use only colour properties associated with the primary item, never a thumbnail.
pub(super) fn heif_profile(path: &Path) -> Option<Option<Vec<u8>>> {
    fn number(input: &mut impl Read, bytes: usize) -> Option<u32> {
        let mut word = [0; 4];
        input.read_exact(&mut word[4 - bytes..]).ok()?;
        Some(u32::from_be_bytes(word))
    }
    let mut file = File::open(path).ok()?;
    let size = file.metadata().ok()?.len();
    let meta = find(&mut file, 0..size, b"meta")?;
    let children = meta.start.checked_add(4)?..meta.end;
    let primary = find(&mut file, children.clone(), b"pitm")?;
    file.seek(SeekFrom::Start(primary.start)).ok()?;
    let mut item = (&mut file).take(primary.end - primary.start);
    let version = number(&mut item, 4)? >> 24;
    let id = number(&mut item, if version == 0 { 2 } else { 4 })?;
    let props = find(&mut file, children, b"iprp")?;
    let mut boxes = find(&mut file, props.clone(), b"ipco")?;
    let index = find(&mut file, props, b"ipma")?;
    file.seek(SeekFrom::Start(index.start)).ok()?;
    let mut entries = (&mut file).take(index.end - index.start);
    let flags = number(&mut entries, 4)?;
    let wide = flags & 1 != 0;
    let mut indices = Vec::new();
    for _ in 0..number(&mut entries, 4)? {
        let key = number(&mut entries, if flags >> 24 == 0 { 2 } else { 4 })?;
        for _ in 0..number(&mut entries, 1)? {
            let property = if wide {
                number(&mut entries, 2)? & 0x7fff
            } else {
                number(&mut entries, 1)? & 0x7f
            };
            if key == id {
                indices.push(property);
            }
        }
        if key == id {
            break;
        }
    }
    for i in 1..=*indices.iter().max()? {
        let (kind, body) = next_box(&mut file, boxes.clone())?;
        boxes.start = body.end;
        if &kind != b"colr" || !indices.contains(&i) {
            continue;
        }
        let mut data = (&mut file).take(body.end - body.start);
        let mut tag = [0; 4];
        data.read_exact(&mut tag).ok()?;
        if matches!(&tag, b"prof" | b"rICC") {
            let mut profile = Vec::new();
            data.read_to_end(&mut profile).ok()?;
            return Some(Some(profile));
        }
    }
    Some(None)
}

/// nom-exif reads QuickTime keys directly under moov/meta. ISO writers also
/// put the same meta box (with version/flags) inside moov/udta. Present just
/// that metadata to the same reader, without mvhd's fallback UTC clock. This
/// also distinguishes an explicit +00:00 local offset from a UTC-only movie.
fn quicktime(path: &Path) -> Option<nom_exif::TrackInfo> {
    let mut file = File::open(path).ok()?;
    let len = file.metadata().ok()?.len();
    let movie = find(&mut file, 0..len, b"moov")?;
    let mut meta = find(&mut file, movie.clone(), b"meta").or_else(|| {
        let udta = find(&mut file, movie, b"udta")?;
        find(&mut file, udta, b"meta")
    })?;
    file.seek(SeekFrom::Start(meta.start)).ok()?;
    let mut flags = [0; 4];
    file.read_exact(&mut flags).ok()?;
    if flags == [0; 4] {
        meta.start += 4;
    }
    let length = u32::try_from(meta.end.checked_sub(meta.start)?).ok()?;
    let mut bytes = b"\0\0\0\x14ftypqt  \0\0\0\0qt  ".to_vec();
    bytes.extend(length.checked_add(16)?.to_be_bytes());
    bytes.extend(b"moov");
    bytes.extend((length + 8).to_be_bytes());
    bytes.extend(b"meta");
    file.seek(SeekFrom::Start(meta.start)).ok()?;
    file.take(length.into()).read_to_end(&mut bytes).ok()?;
    nom_exif::MediaParser::new()
        .parse_track(nom_exif::MediaSource::from_memory(bytes).ok()?)
        .ok()
}

pub(super) fn read(root: &Path, mime: &str) -> Value {
    let path = root.join("original");
    let mut out = json!({});
    let metadata = nom_exif::read_metadata(&path);
    let local_track = if matches!(mime, "video/mp4" | "video/quicktime") {
        quicktime(&path)
    } else {
        None
    };
    let (make, model, gps) = match &metadata {
        Ok(Metadata::Exif(exif)) => {
            if let Some(time) = [E::DateTimeOriginal, E::CreateDate]
                .into_iter()
                .find_map(|tag| wall(exif.get(tag)?))
                .or_else(|| loose(root, &path))
            {
                out["captured_local"] = json!(time);
            }
            (exif.get(E::Make), exif.get(E::Model), exif.gps_info())
        }
        Ok(Metadata::Track(track)) => {
            let tag = |key| {
                local_track
                    .as_ref()
                    .and_then(|info| info.get(key))
                    .or_else(|| track.get(key))
            };
            if let Some(value) = tag(T::CreateDate)
                && let Some(local) = wall(value)
            {
                if let EntryValue::DateTime(dt) = value
                    && dt.offset().local_minus_utc() == 0
                    && local_track
                        .as_ref()
                        .and_then(|info| info.get(T::CreateDate))
                        .is_none()
                {
                    out["captured_utc"] = json!(dt.format("%Y-%m-%dT%H:%M:%SZ").to_string());
                } else {
                    out["captured_local"] = json!(local);
                }
            }
            (
                tag(T::Make),
                tag(T::Model),
                local_track
                    .as_ref()
                    .and_then(|info| info.gps_info())
                    .or_else(|| track.gps_info()),
            )
        }
        Err(_) => (None, None, None),
    };
    if mime.starts_with("image/x-") && out["captured_local"].is_null() {
        raw(root, &path, &mut out);
    }
    for (key, value) in [("make", make), ("model", model)] {
        if let Some(text) = value.and_then(EntryValue::as_str).map(str::trim)
            && !text.is_empty()
            && text.len() <= 256
            && !text.contains('\0')
        {
            out[key] = json!(text);
        }
    }
    if let Some(gps) = gps
        && let (Some(lat), Some(lon)) = (gps.latitude_decimal(), gps.longitude_decimal())
        && lat.abs() <= 90.
        && lon.abs() <= 180.
    {
        out["latitude"] = json!(lat);
        out["longitude"] = json!(lon);
    }
    out
}
