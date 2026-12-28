//! All Docker processes see the same data directory inode, even through
//! different bind mounts. Only definitive removal needs the exclusive side.
use std::{fs::File, path::Path};

pub(crate) fn deletion() -> Option<File> {
    let data = std::env::var_os("LUMEN_DATA").unwrap_or_else(|| ".runtime/data".into());
    deletion_at(Path::new(&data))
}

fn deletion_at(path: &Path) -> Option<File> {
    let dir = File::open(path).ok()?;
    dir.try_lock().ok()?;
    Some(dir)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn deletion_waits_for_every_reader_and_fails_closed() {
        let data = tempfile::tempdir().unwrap();
        let readers = [
            File::open(data.path()).unwrap(),
            File::open(data.path()).unwrap(),
        ];
        for file in &readers {
            file.lock_shared().unwrap();
        }
        for reader in readers {
            assert!(deletion_at(data.path()).is_none());
            drop(reader);
        }
        // A parallel fork briefly inherits the last reader until exec. Like
        // the worker, retry only once all known readers have gone away.
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(5);
        let deleting = loop {
            if let Some(lock) = deletion_at(data.path()) {
                break lock;
            }
            assert!(std::time::Instant::now() < deadline, "reader lock leaked");
            std::thread::yield_now();
        };
        assert!(File::open(data.path()).unwrap().try_lock_shared().is_err());
        drop(deleting);
        assert!(deletion_at(&data.path().join("gone")).is_none());
    }
}
