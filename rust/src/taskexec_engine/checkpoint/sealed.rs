//! Immutable encrypted files. A successful write is not a committed reference.
//! The trusted caller supplies a private directory outside all engine profiles.
use crate::file_storage::{decrypt_secret, encrypt_config};
use lumen_engine::SessionSnapshot;
use std::{
    fs::File,
    io::{self, Read, Write},
    path::{Path, PathBuf},
};
use uuid::Uuid;
use zeroize::Zeroizing;

const MAX: u64 = 180 * 1024 * 1024;
#[derive(Clone, Copy)]
pub(crate) struct Version<'a> {
    pub account: Uuid,
    pub owner: Uuid,
    pub project: Option<Uuid>,
    pub policy: [u8; 32],
    pub task: Uuid,
    pub generation: i32,
    pub write: Uuid,
    pub session: &'a str,
}

fn damaged() -> io::Error {
    io::Error::from(io::ErrorKind::InvalidData)
}

impl Version<'_> {
    pub fn path(&self, dir: &Path) -> PathBuf {
        dir.join(self.write.to_string())
    }
    fn binding(&self) -> io::Result<Vec<u8>> {
        if self.generation < 1
            || self.session.is_empty()
            || self.session.len() > 256
            || [self.account, self.owner, self.task, self.write]
                .iter()
                .any(Uuid::is_nil)
        {
            return Err(damaged());
        }
        let mut bytes = b"lumen-session-v1\0".to_vec();
        for id in [self.account, self.owner, self.task, self.write] {
            bytes.extend_from_slice(id.as_bytes());
        }
        bytes.extend_from_slice(&self.policy);
        if let Some(project) = self.project {
            bytes.extend_from_slice(project.as_bytes());
        }
        bytes.extend_from_slice(&self.generation.to_be_bytes());
        bytes.extend_from_slice(&(self.session.len() as u32).to_be_bytes());
        bytes.extend_from_slice(self.session.as_bytes());
        Ok(bytes)
    }
    pub fn stage(&self, dir: &Path, snapshot: &SessionSnapshot) -> io::Result<usize> {
        self.stage_bound(dir, snapshot, &[])
    }

    // A project edge is visible to the server before it decodes the snapshot.
    // Authenticate that same edge inside the ciphertext before trusting it.
    pub fn stage_bound(
        &self,
        dir: &Path,
        snapshot: &SessionSnapshot,
        edge: &[u8],
    ) -> io::Result<usize> {
        if snapshot.info()["id"] != self.session {
            return Err(damaged());
        }
        let mut plain = Zeroizing::new(snapshot.encode().map_err(|_| damaged())?);
        plain.extend_from_slice(&self.binding()?);
        plain.extend_from_slice(edge);
        let sealed = encrypt_config(&plain).map_err(|_| damaged())?;
        drop(plain);
        if sealed.len() as u64 > MAX {
            return Err(damaged());
        }
        let mut temp = tempfile::NamedTempFile::new_in(dir)?;
        temp.as_file_mut().write_all(edge)?;
        temp.as_file_mut().write_all(sealed.as_bytes())?;
        temp.as_file().sync_all()?;
        temp.persist_noclobber(self.path(dir))
            .map_err(|e| e.error)?;
        File::open(dir)?.sync_all()?;
        Ok(sealed.len())
    }
    pub fn read(&self, dir: &Path) -> io::Result<SessionSnapshot> {
        self.read_bound(dir, &mut [])
    }

    pub fn read_bound(&self, dir: &Path, edge: &mut [u8]) -> io::Result<SessionSnapshot> {
        use rustix::fs::{Mode, OFlags, open};
        let file = File::from(open(
            self.path(dir),
            OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::NONBLOCK | OFlags::CLOEXEC,
            Mode::empty(),
        )?);
        let meta = file.metadata()?;
        if !meta.is_file() {
            return Err(damaged());
        }
        self.read_stream(file, meta.len(), edge)
    }

    pub(crate) fn read_stream(
        &self,
        mut file: impl Read,
        length: u64,
        edge: &mut [u8],
    ) -> io::Result<SessionSnapshot> {
        let mut binding = self.binding()?;
        if length > MAX + edge.len() as u64 || length <= edge.len() as u64 {
            return Err(damaged());
        }
        file.read_exact(edge)?;
        binding.extend_from_slice(edge);
        let mut text = String::with_capacity(length as usize - edge.len());
        file.take(MAX + 1).read_to_string(&mut text)?;
        if (text.len() + edge.len()) as u64 != length {
            return Err(damaged());
        }
        let plain = decrypt_secret(&text).map_err(|_| damaged())?;
        drop(text);
        let payload = plain.strip_suffix(binding.as_slice()).ok_or_else(damaged)?;
        SessionSnapshot::decode(self.session, payload).map_err(|_| damaged())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn predecessor_is_authenticated_and_cannot_replace_a_plain_checkpoint() {
        if std::env::var_os("LUMEN_TEST_SEALED_CHILD").is_none() {
            let root = tempfile::tempdir().unwrap();
            let result = std::process::Command::new(std::env::current_exe().unwrap())
                .args([
                    "--exact",
                    &format!(
                        "{}::predecessor_is_authenticated_and_cannot_replace_a_plain_checkpoint",
                        module_path!().split_once("::").unwrap().1
                    ),
                ])
                .env_clear()
                .env("LUMEN_TEST_SEALED_CHILD", root.path())
                .env("LUMEN_SECRET_KEY", Uuid::new_v4().simple().to_string())
                .status()
                .unwrap();
            assert!(result.success());
            assert_eq!(root.path().read_dir().unwrap().count(), 2);
            return;
        }
        let dir = PathBuf::from(std::env::var_os("LUMEN_TEST_SEALED_CHILD").unwrap());
        let session = "ses_Synthetic";
        let snapshot = SessionSnapshot::decode(session, br#"{"info":{"id":"ses_Synthetic","agent":"lumen-code","projectID":"project","location":{"directory":"/synthetic"},"model":{"id":"fixture","providerID":"test"},"permissions":[]},"messages":[]}"#).unwrap();
        let plain = Version {
            account: Uuid::new_v4(),
            owner: Uuid::new_v4(),
            task: Uuid::new_v4(),
            write: Uuid::new_v4(),
            project: None,
            policy: [7; 32],
            session,
            generation: 1,
        };
        let linked = Version {
            write: Uuid::new_v4(),
            ..plain
        };
        let previous = Uuid::new_v4();
        plain.stage(&dir, &snapshot).unwrap();
        linked
            .stage_bound(&dir, &snapshot, previous.as_bytes())
            .unwrap();
        let mut edge = [0; 16];
        assert!(plain.read(&dir).is_ok());
        assert!(plain.read_bound(&dir, &mut edge).is_err());
        assert!(linked.read(&dir).is_err());
        assert!(linked.read_bound(&dir, &mut edge).is_ok());
        assert_eq!(&edge, previous.as_bytes());
        let mut file = std::fs::OpenOptions::new()
            .write(true)
            .open(linked.path(&dir))
            .unwrap();
        file.write_all(Uuid::nil().as_bytes()).unwrap();
        assert!(linked.read_bound(&dir, &mut edge).is_err());
        file.set_len(1).unwrap();
        assert!(linked.read_bound(&dir, &mut edge).is_err());
    }
}
