//! Optional services in the same signed cohort, Compose project and restic snapshot.
//! Only the backend knows how to authenticate to a mailbox.
use crate::{
    bridge_versions::Bridges,
    model::{Images, Release, digest_of},
    runtime::Runtime,
};
use anyhow::{Context, Result, ensure};
use serde_json::Value;
use std::{collections::BTreeMap, fs, path::Path, sync::atomic::Ordering};

const LABEL: &str = "org.lumen.bridge";
const ROLES: [&str; 2] = ["proton_mail", "proton_dav"];
pub(crate) type Services = BTreeMap<String, String>;

/// Whether the new version names another Proton image than the installed one. Only then does a cluster compare the
/// running services with what the new version names.
pub(crate) fn proton_changes(installed: &Images, next: &Images) -> bool {
    ROLES
        .iter()
        .any(|role| installed.get(*role) != next.get(*role))
}

fn services(root: &Path, data: &Value, release: &Release) -> Result<Services> {
    let mut managed = Services::new();
    for (name, service) in data["services"]
        .as_object()
        .context("Compose-Dienste fehlen.")?
    {
        let Some(role) = service["labels"][LABEL].as_str() else {
            continue;
        };
        ensure!(
            ROLES.contains(&role)
                && !name.is_empty()
                && name.as_bytes()[0].is_ascii_alphanumeric()
                && name
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || b"-_.".contains(&c)),
            "Unbekannter Bridge-Dienst."
        );
        let image = release.images.get(role).context("Bridge-Abbild fehlt.")?;
        ensure!(
            service["image"] == image.as_str()
                && service.get("build").is_none()
                && service["healthcheck"].get("test").is_some()
                && service["healthcheck"]["disable"] != true,
            "Bridge-Abbild oder Bereitschaftsprüfung stimmt nicht."
        );
        let dir = root.join("bridges").join(name);
        ensure!(
            dir.is_dir() && dir.canonicalize()? == dir,
            "Bridge-Datenverzeichnis nicht sicherbar."
        );
        let mut writable = service["volumes"]
            .as_array()
            .context("Bridge-Speicher fehlt.")?
            .iter()
            .filter(|v| v["read_only"] != true && v["type"] != "tmpfs");
        let volume = writable.next().context("Bridge-Speicher fehlt.")?;
        ensure!(
            writable.next().is_none()
                && volume["type"] == "bind"
                && volume["source"].as_str() == dir.to_str(),
            "Bridge-Speicher liegt außerhalb der Sicherung."
        );
        managed.insert(name.clone(), role.to_owned());
    }
    Ok(managed)
}

impl Runtime {
    /// Whether this installation has Proton services, by the last look: `proton_services` with Docker, `seen` in a
    /// cluster. Before any look it counts as one that has them.
    pub(crate) fn has_proton(&self) -> bool {
        self.proton.load(Ordering::Relaxed)
    }
    /// Where there are no Proton services, there is no data of theirs to keep readable.
    pub(crate) fn bridge_contract(&self, old: Option<&Release>, next: &Release) -> Result<()> {
        ensure!(
            Bridges::permits(old.and_then(|a| a.bridges.as_ref()), next.bridges.as_ref())
                || !self.has_proton(),
            "Die Bridge-Dienste benötigen eine getrennte Einrichtung oder Datenmigration."
        );
        Ok(())
    }
    pub(crate) async fn bridge_services(
        &self,
        version: &Path,
        release: &Release,
    ) -> Result<Services> {
        let rendered = self
            .compose_of(version, &["config", "--format", "json"])
            .await?;
        services(&self.root, &serde_json::from_str(&rendered)?, release)
    }
    /// The Proton services in what one version renders with the operator's files, by Compose name, each with the image
    /// it runs: its digest, else its whole name. Their label says which they are, whether or not a version names them.
    pub(crate) async fn proton_of(&self, version: &Path) -> Result<Services> {
        let rendered = self
            .compose_of(version, &["config", "--format", "json"])
            .await?;
        let data: Value = serde_json::from_str(&rendered)?;
        Ok(data["services"]
            .as_object()
            .context("Compose-Dienste fehlen.")?
            .iter()
            .filter(|(_, service)| service["labels"][LABEL].is_string())
            .map(|(name, service)| {
                let image = service["image"].as_str().unwrap_or_default();
                (name.clone(), digest_of(image).unwrap_or(image).to_owned())
            })
            .collect())
    }
    /// The Proton services of the installed version with Docker; `has_proton` remembers whether there are any.
    pub(crate) async fn proton_services(&self) -> Result<Services> {
        let found = self.proton_of(&self.root).await?;
        self.proton.store(!found.is_empty(), Ordering::Relaxed);
        Ok(found)
    }

    /// A snapshot restore overlays files. Move the unsuccessful state aside
    /// so new files never survive in an older service's directory. Once for one
    /// backup: what a restore that was cut off left behind is a copy of it.
    pub(crate) fn quarantine_bridges(&self, snapshot: &str) -> Result<()> {
        let dir = self.root.join("bridges");
        match fs::symlink_metadata(&dir) {
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(()),
            Ok(meta) => ensure!(
                meta.is_dir() && !meta.is_symlink(),
                "Ungültiger Bridge-Speicher."
            ),
            Err(e) => return Err(e.into()),
        }
        let saved = self
            .home
            .join(format!("bridges.failed-{}", &snapshot[..12]));
        if saved.exists() {
            fs::remove_dir_all(dir)?;
        } else {
            fs::rename(dir, saved)?;
        }
        Ok(())
    }
}
