//! Create, inspect, and unpack ZIP archives.
mod create;
use std::collections::BTreeSet;
use std::error::Error;
use std::fs::{DirBuilder, File, OpenOptions};
use std::io::{self, Read};
use std::os::unix::fs::{DirBuilderExt, MetadataExt, OpenOptionsExt};
use std::path::Path;
use zip::{CompressionMethod, ZipArchive};

const MAX_ENTRIES: usize = 10_000;
const MAX_NAME_BYTES: usize = 1024 * 1024;
const MAX_NAME_LEN: usize = 4096;
const MAX_DEPTH: usize = 64;
const MAX_FILE: u64 = 200 * 1024 * 1024;
const MAX_TOTAL: u64 = 512 * 1024 * 1024;
type Result<T> = std::result::Result<T, Box<dyn Error>>;

fn safe_component(name: &str) -> bool {
    !name.is_empty()
        && name != "."
        && name != ".."
        && name.len() <= 255
        && !name.contains('\\')
        && !name.chars().any(char::is_control)
}

fn stamp(file: &File) -> Result<String> {
    let m = file.metadata()?;
    Ok(format!(
        "{}-{}-{}-{}-{}",
        m.dev(),
        m.ino(),
        m.len(),
        m.ctime(),
        m.ctime_nsec()
    ))
}

pub fn run(args: &[String]) -> Result<()> {
    if let [op, output, sources @ ..] = args
        && op == "create"
    {
        return create::run(Path::new(output), sources).map_err(|error| {
            if error.to_string().starts_with("[zip-") {
                error
            } else {
                format!("[zip-io] {error}").into()
            }
        });
    }
    let (op, path) = match args {
        [op, path] if op == "list" => (op, path),
        [op, path, _, _, _, ..] if op == "extract" => (op, path),
        _ => {
            return Err(
                "Expected zip create NEW-FILE INPUT..., zip list FILE or zip extract FILE STAMP NEW-DIRECTORY INDEX...".into(),
            );
        }
    };
    let input = File::open(path)?;
    let original = stamp(&input)?;
    if !input.metadata()?.is_file() || input.metadata()?.len() > MAX_TOTAL {
        return Err("ZIP input exceeds the file limit".into());
    }
    if op == "extract" && original != args[2] {
        return Err("ZIP changed since it was opened".into());
    }
    let mut zip = ZipArchive::new(&input)?;
    if zip.len() > MAX_ENTRIES || zip.has_duplicate_names() {
        return Err("ZIP has too many entries or ambiguous names".into());
    }
    let mut rows = Vec::with_capacity(zip.len());
    let mut name_bytes = 0;
    for index in 0..zip.len() {
        let e = zip.by_index_data(index)?;
        let name = e.name()?.trim_end_matches('/').to_string();
        name_bytes += name.len();
        if name_bytes > MAX_NAME_BYTES
            || name.len() > MAX_NAME_LEN
            || name.split('/').count() > MAX_DEPTH
        {
            return Err("ZIP directory exceeds the preview limit".into());
        }
        let valid = name.split('/').all(safe_component)
            && matches!(
                e.unix_mode().unwrap_or(0) & 0o170000,
                0 | 0o040000 | 0o100000
            )
            && !e.is_symlink()
            && e.enclosed_name().is_some();
        if !valid {
            return Err("ZIP contains an unsafe path or special file".into());
        }
        let readable = !e.encrypted()
            && e.size() <= MAX_FILE
            && matches!(
                e.compression(),
                CompressionMethod::Stored | CompressionMethod::Deflated
            );
        rows.push((name, e.is_dir(), e.size(), readable));
    }
    if op == "list" {
        let members = rows
            .iter()
            .map(|(name, dir, size, ok)| format!("[{},{dir},{size},{ok}]", super::json(name)))
            .collect::<Vec<_>>();
        println!(
            "{{\"stamp\":{},\"entries\":[{}]}}",
            super::json(&original),
            members.join(",")
        );
        return Ok(());
    }
    let chosen = args[4..]
        .iter()
        .map(|s| s.parse::<usize>())
        .collect::<std::result::Result<BTreeSet<_>, _>>()?;
    let mut total = 0;
    for &i in &chosen {
        let (_, _, size, readable) = rows.get(i).ok_or("Unknown ZIP member")?;
        if !readable || *size > MAX_TOTAL - total {
            return Err("Selection exceeds limits or cannot be decoded".into());
        }
        total += size;
    }
    let dest = Path::new(&args[3]);
    DirBuilder::new().mode(0o700).create(dest)?;
    // This tree starts empty. Only directories and create_new regular files are permitted.
    for i in chosen {
        let (name, dir, size, _) = &rows[i];
        let target = dest.join(name);
        if *dir {
            std::fs::create_dir_all(target)?;
            continue;
        }
        std::fs::create_dir_all(target.parent().ok_or("Invalid ZIP path")?)?;
        let mut out = OpenOptions::new()
            .write(true)
            .create_new(true)
            .mode(0o600)
            .open(&target)?;
        let mut member = zip.by_index(i)?.take(*size + 1);
        if io::copy(&mut member, &mut out)? != *size {
            return Err("ZIP member size mismatch".into());
        }
    }
    if original != stamp(&input)? {
        return Err("ZIP changed during reading".into());
    }
    Ok(())
}
