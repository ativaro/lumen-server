//! One restic protocol for an installation and for an individual mounted volume.
//! The caller owns quiescing writers, selecting the mounts and publishing the result.
use crate::runtime::{Runtime, minutes, within};
use anyhow::{Context, Result, bail, ensure};
use serde_json::Value;
use std::{fs, path::Path, time::Duration};
use tokio::process::Command;

pub(crate) fn validate_id(id: &str) -> Result<()> {
    ensure!(
        id.len() == 64 && id.bytes().all(|b| b.is_ascii_hexdigit()),
        "Ungültiger Sicherungsnachweis."
    );
    Ok(())
}

pub(crate) fn saved_id(output: &str) -> Result<String> {
    let id = output
        .lines()
        .filter_map(|line| serde_json::from_str::<Value>(line).ok())
        .find_map(|row| row["snapshot_id"].as_str().map(str::to_owned))
        .context("Sicherungsnachweis fehlt.")?;
    validate_id(&id)?;
    Ok(id)
}

pub(crate) trait Repository {
    async fn restic(&self, args: &[&str]) -> Result<String>;

    async fn save(&self, source: &Path, exclude: &[&Path]) -> Result<String> {
        self.restic(&["snapshots", "--json"]).await?;
        let mut args = vec!["backup", "--json", "--tag", "lumen-server-update"];
        for path in exclude {
            args.extend([
                "--exclude",
                path.to_str().context("Ungültiger Ausschluss.")?,
            ]);
        }
        args.push(source.to_str().context("Ungültige Quelle.")?);
        let output = self.restic(&args).await?;
        let id = saved_id(&output)?;
        self.restic(&["check", "--read-data"]).await?;
        Ok(id)
    }

    async fn restore_verified(&self, id: &str, root: &Path) -> Result<()> {
        self.restore_tree(id, root, root).await
    }

    async fn restore_tree(&self, id: &str, source: &Path, root: &Path) -> Result<()> {
        validate_id(id)?;
        let sub = source.to_str().context("Ungültiger Quellpfad.")?;
        let dir = root.to_str().context("Ungültiges Ziel.")?;
        self.restic(&[
            "restore",
            &format!("{id}:{sub}"),
            "--target",
            dir,
            "--verify",
        ])
        .await?;
        Ok(())
    }
}

impl Repository for Runtime {
    async fn restic(&self, args: &[&str]) -> Result<String> {
        self.command("restic", args).await
    }
}

// This mode has no Docker socket, installation state, network configuration or API.
// Each volume has a dedicated repository and a separately mounted password file.
struct Volume;
impl Repository for Volume {
    async fn restic(&self, args: &[&str]) -> Result<String> {
        let mut command = Command::new("/usr/local/bin/restic");
        command
            .env_clear()
            .env("HOME", "/tmp")
            .env("RESTIC_REPOSITORY", "/storage/backups")
            .env("RESTIC_PASSWORD_FILE", "/key/password")
            .args(args)
            .arg("--no-cache")
            .kill_on_drop(true);
        let limit = Duration::from_secs(60) * minutes("restic", args);
        let output = within(limit, command.output()).await?;
        ensure!(
            output.status.success(),
            "Restic konnte {} nicht abschließen.",
            args[0]
        );
        Ok(String::from_utf8(output.stdout)?)
    }
}

fn check_empty(path: &Path) -> Result<()> {
    for entry in fs::read_dir(path)? {
        let entry = entry?;
        ensure!(
            entry.file_name() == "lost+found" && entry.file_type()?.is_dir(),
            "Ziel enthält bereits Daten."
        );
    }
    Ok(())
}

pub(crate) async fn run(args: &[String]) -> Result<()> {
    let state = Path::new("/state");
    let repo = Path::new("/storage/backups");
    ensure!(
        state.is_dir()
            && Path::new("/storage").is_dir()
            && fs::metadata("/key/password")?.len() > 0,
        "Speicher oder Schlüssel fehlt."
    );
    let id = match args {
        [cmd] if cmd == "create" => {
            if !repo.try_exists()? {
                Volume.restic(&["init"]).await?;
            }
            // Never drop another writer's locks on a mounted repository.
            Volume.restic(&["unlock"]).await?;
            // The fetched engine is loaded again from its makers, whichever part of the data this volume holds.
            Volume
                .save(
                    state,
                    &[
                        &state.join("lost+found"),
                        &state.join("code-runtime/engine"),
                        &state.join("data/code-runtime/engine"),
                    ],
                )
                .await?
        }
        [cmd, id] if cmd == "restore" => {
            validate_id(id)?;
            check_empty(state)?;
            Volume.restic(&["check", "--read-data"]).await?;
            Volume.restore_verified(id, state).await?;
            id.clone()
        }
        _ => bail!("Erwartet snapshot create oder snapshot restore <ID>."),
    };
    println!("{id}");
    Ok(())
}
#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_fully_qualified_snapshots_and_empty_restore_targets() {
        for id in ["", "latest", "abc", &"g".repeat(64), &"f".repeat(65)] {
            assert!(validate_id(id).is_err());
        }
        assert!(validate_id(&"f".repeat(64)).is_ok());
        let dir = std::env::temp_dir().join(format!("lumen-snapshot-empty-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        assert!(check_empty(&dir).is_ok());
        fs::write(dir.join("keep"), b"unchanged").unwrap();
        assert!(check_empty(&dir).is_err());
        assert_eq!(fs::read(dir.join("keep")).unwrap(), b"unchanged");
        fs::remove_dir_all(dir).unwrap();
    }
}
