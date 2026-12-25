//! Optional services in the same signed cohort, Compose project and restic snapshot.
//! Only the backend knows how to authenticate to a mailbox.
use crate::{bridge_versions::Bridges, model::Release, runtime::Runtime};
use anyhow::{Context, Result, ensure};
use serde_json::Value;
use std::{collections::BTreeMap, fs, path::Path};

const LABEL: &str = "org.lumen.bridge";
const ROLES: [&str; 2] = ["proton_mail", "proton_dav"];
pub(crate) type Services = BTreeMap<String, String>;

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
    ensure!(
        ROLES.iter().all(|r| managed.values().any(|v| v == r)),
        "Bridge-Dienste unvollständig."
    );
    Ok(managed)
}

impl Runtime {
    pub(crate) fn bridge_contract(old: Option<&Release>, next: &Release) -> Result<()> {
        ensure!(
            Bridges::permits(old.and_then(|a| a.bridges.as_ref()), next.bridges.as_ref()),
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
    pub(crate) async fn check_bridges(
        &self,
        release: &Release,
        expected: &Services,
    ) -> Result<String> {
        for (name, role) in expected {
            let ids = self.compose(&["ps", "-q", name]).await?;
            let mut iter = ids.split_whitespace();
            let id = iter.next().context("Bridge nicht gestartet.")?;
            ensure!(
                iter.next().is_none() && id.bytes().all(|c| c.is_ascii_hexdigit()),
                "Die Bridge-Version ist nicht eindeutig."
            );
            let actual = self
                .docker(&[
                    "inspect",
                    "--format",
                    r#"[{{json .Config.Image}},{{json .State.Health.Status}},{{json .Mounts}}]"#,
                    id,
                ])
                .await?;
            let actual: Value = serde_json::from_str(&actual)?;
            ensure!(
                actual[0] == release.images[role] && actual[1] == "healthy",
                "Laufende Bridge stimmt nicht mit der geprüften Version überein."
            );
            let storage = self.root.join("bridges").join(name);
            let mut mounts = actual[2]
                .as_array()
                .context("Bridge-Speicher unbekannt.")?
                .iter()
                .filter(|m| m["RW"] == true && m["Type"] != "tmpfs");
            let state = mounts.next().context("Bridge-Daten fehlen.")?;
            ensure!(
                mounts.next().is_none()
                    && state["Type"] == "bind"
                    && state["Source"].as_str() == storage.to_str(),
                "Laufende Bridge verwendet anderen Speicher."
            );
        }
        let result = self
            .compose(&[
                "exec",
                "-T",
                "api",
                "/usr/local/bin/lumen-backend",
                "update-probe",
                "bridges",
            ])
            .await
            .context("Bridge-Prüfung fehlgeschlagen. Mail, Kalender und Kontakte prüfen.")?;
        let proof = result.trim();
        ensure!(
            proof.len() == 64 && proof.bytes().all(|c| c.is_ascii_hexdigit()),
            "Bridge-Prüfbeleg fehlt."
        );
        Ok(proof.into())
    }
    pub(crate) async fn confirm_bridges(
        &self,
        release: Option<&Release>,
        before: Option<&str>,
    ) -> Result<()> {
        if let Some(r) = release.filter(|r| r.bridges.is_some()) {
            let services = self.bridge_services(&self.root, r).await?;
            let after = self.check_bridges(r, &services).await?;
            ensure!(
                Some(after.as_str()) == before,
                "Die Zuordnung der Bridge-Konten hat sich geändert."
            );
        } else {
            ensure!(before.is_none(), "Die Bridge-Version fehlt.")
        }
        Ok(())
    }
    /// A snapshot restore overlays files. Move the unsuccessful state aside
    /// so new files never survive in an older service's directory.
    pub(crate) fn quarantine_bridges(&self) -> Result<()> {
        let dir = self.root.join("bridges");
        match fs::symlink_metadata(&dir) {
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(()),
            Ok(meta) => ensure!(
                meta.is_dir() && !meta.is_symlink(),
                "Ungültiger Bridge-Speicher."
            ),
            Err(e) => return Err(e.into()),
        }
        let saved = self.home.join(format!(
            "bridges.failed-{}",
            chrono::Utc::now()
                .timestamp_nanos_opt()
                .context("Keine Uhrzeit.")?
        ));
        ensure!(!saved.exists(), "Sicherungsziel belegt.");
        fs::rename(dir, saved)?;
        Ok(())
    }
}
