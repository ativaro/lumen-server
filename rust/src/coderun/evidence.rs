//! Content receipts for actual SSH executions, independent of model claims.
use super::{Outcome, transfer};
use serde_json::{Map, Value};
use std::{
    io::Write,
    os::unix::fs::OpenOptionsExt,
    path::{Path, PathBuf},
};

/// The digest of a project's source entries; Git data and returned results are not source.
pub(crate) fn fingerprint(manifest: &transfer::Manifest) -> String {
    let source = manifest
        .iter()
        .filter(|(name, _)| {
            *name != ".git" && !name.starts_with(".git/") && !name.starts_with(".lumen-results/")
        })
        .map(|(name, value)| (name.clone(), value.clone()))
        .collect::<Map<String, Value>>();
    crate::file_upload::python_digest(&crate::file_upload::python_compact(&Value::Object(source)))
}

pub(crate) fn save(path: &Path, value: &Value) -> Outcome<()> {
    let temporary = PathBuf::from(path).with_extension("tmp");
    std::fs::OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(true)
        .mode(0o600)
        .open(&temporary)?
        .write_all(super::python(value).as_bytes())?;
    Ok(std::fs::rename(temporary, path)?)
}

/// A small JSON object from disk; anything else reads as absent.
pub(crate) fn read(path: &Path, limit: u64) -> Option<Value> {
    if std::fs::metadata(path).ok()?.len() > limit {
        return None;
    }
    serde_json::from_slice::<Value>(&std::fs::read(path).ok()?)
        .ok()
        .filter(Value::is_object)
}

pub(crate) fn current(root: &Path) -> Outcome<String> {
    Ok(fingerprint(&transfer::snapshot(
        root,
        std::io::sink(),
        true,
        None,
        true,
    )?))
}
