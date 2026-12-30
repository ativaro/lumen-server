use crate::bridge_versions::Bridges;
use anyhow::{Result, bail, ensure};
use base64::{Engine, prelude::BASE64_STANDARD};
use ring::signature::{ED25519, UnparsedPublicKey};
use serde::{Deserialize, Serialize};
use std::{
    collections::BTreeMap,
    fs,
    io::Write,
    os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt, chown},
    path::Path,
};

/// The images every version has. A version's settings may add services with images of their own.
pub const ROLES: [&str; 5] = ["api", "web", "code_runtime", "db", "rest"];
pub type Images = BTreeMap<String, String>;

/// A role names the variable `LUMEN_<ROLE>_IMAGE` of `images.env`.
fn role_name(role: &str) -> bool {
    !role.is_empty()
        && role
            .bytes()
            .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'_')
}

#[derive(Clone, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Envelope {
    pub payload: String,
    pub signature: String,
}

#[derive(Clone, Serialize, Deserialize, Debug, PartialEq)]
#[serde(deny_unknown_fields)]
pub struct Release {
    pub format: u32,
    pub sequence: u64,
    pub version: String,
    pub revision: String,
    pub expires: i64,
    pub schema: u32,
    pub notes: String,
    pub images: Images,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub bridges: Option<Bridges>,
}

/// The digest an image is pinned to.
pub fn digest_of(image: &str) -> Option<&str> {
    image.split_once("@sha256:").map(|(_, digest)| digest)
}

pub fn digest_image(image: &str) -> bool {
    let Some((repository, digest)) = image.split_once("@sha256:") else {
        return false;
    };
    !repository.is_empty()
        && !repository.starts_with('-')
        && repository
            .bytes()
            .all(|c| c.is_ascii_alphanumeric() || b"./:_-".contains(&c))
        && digest.len() == 64
        && digest
            .bytes()
            .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())
}

pub fn verify(envelope: &Envelope, key: &[u8], registry: &str, now: i64) -> Result<Release> {
    ensure!(
        envelope.payload.len() <= 48_000 && envelope.signature.len() <= 100,
        "Metadaten sind zu groß."
    );
    let payload = BASE64_STANDARD.decode(&envelope.payload)?;
    let signature = BASE64_STANDARD.decode(&envelope.signature)?;
    UnparsedPublicKey::new(&ED25519, key)
        .verify(&payload, &signature)
        .map_err(|_| anyhow::anyhow!("Die Signatur ist ungültig."))?;
    let release: Release = serde_json::from_slice(&payload)?;
    ensure!(
        release.format == 2 && release.sequence > 0 && release.schema > 0,
        "Unbekanntes Releaseformat."
    );
    ensure!(
        release.expires > now,
        "Die Veröffentlichung ist abgelaufen."
    );
    ensure!(
        !release.version.is_empty() && release.version.len() <= 80 && release.notes.len() <= 8192,
        "Ungültige Versionsbeschreibung."
    );
    ensure!(
        release.revision.len() == 40 && release.revision.bytes().all(|c| c.is_ascii_hexdigit()),
        "Ungültige Quellrevision."
    );
    ensure!(
        ROLES.iter().all(|r| release.images.contains_key(*r))
            && release.images.keys().all(|r| role_name(r)),
        "Unvollständige Image-Gruppe."
    );
    ensure!(
        release.bridges.as_ref().is_none_or(Bridges::valid)
            && ["proton_mail", "proton_dav"]
                .iter()
                .all(|role| release.images.contains_key(*role) == release.bridges.is_some())
            && (release.bridges.is_none()
                || release.images.get("proton_mail") != release.images.get("proton_dav")),
        "Ungültiger Versionsvertrag der Bridge-Dienste."
    );
    for (role, image) in &release.images {
        ensure!(
            digest_image(image),
            "Ein Image ist nicht unveränderlich adressiert."
        );
        if !["db", "rest"].contains(&role.as_str()) {
            ensure!(
                image.starts_with(&format!("{registry}/")),
                "Ein Lumen-Image liegt außerhalb der eingerichteten Registry."
            );
        }
    }
    Ok(release)
}

#[derive(Clone, Serialize, Deserialize, PartialEq, Debug, Default)]
#[serde(rename_all = "snake_case")]
pub enum Mode {
    #[default]
    Notify,
    Download,
    Automatic,
}

#[derive(Clone, Serialize, Deserialize)]
pub struct Recovery {
    pub images: Images,
    /// The `compose.yaml` that ran with these images. In a cluster: the pod templates of the workloads the switch
    /// changes, as they were, in JSON by object.
    pub settings: String,
    pub current: Option<Release>,
    pub snapshot: Option<String>,
    pub changed: bool,
    #[serde(default)]
    pub target_sequence: u64,
    /// The backup is back: a later attempt goes on from there instead of bringing it back once more.
    #[serde(default)]
    pub restored: bool,
    /// Whether the first attempt found a switch that a restart had cut off; it decides what the page says at the end.
    #[serde(default)]
    pub interrupted: Option<bool>,
    /// In a cluster: the images the switch changes, and the name of its copy of the database.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub swaps: Vec<crate::cluster::Swap>,
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub booking: String,
}

/// Unknown fields are skipped: an update service that took over and failed may have written some.
#[derive(Clone, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct State {
    pub plan: Option<crate::update_window::Window>,
    /// The previous confirmation is part of the next offer, even after cancellation.
    pub offer_nonce: String,
    /// The booking, or else the last one, is the daily one. Older Docker services only ever persisted manual bookings.
    pub automatic_plan: bool,
    /// A start chosen on the clock, as opposed to "Install now".
    #[serde(default = "wait_for_existing_booking")]
    pub timed_plan: bool,
    pub last_plan: Option<crate::update_window::Window>,
    pub outcome: String,
    pub phase: String,
    pub message: String,
    pub current: Option<Release>,
    // Signing evidence must survive a newer offer and a reversal.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub installed_text: Option<Envelope>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub previous_text: Option<Envelope>,
    pub candidate: Option<Envelope>,
    pub invalid_offer: bool,
    pub downloaded: Option<u64>,
    pub previous: Option<Release>,
    pub highest_sequence: u64,
    pub held_sequence: Option<u64>,
    /// The held version was left by the administrator's own way back, not by a failure.
    pub held_by_choice: bool,
    pub checked_at: Option<i64>,
    pub mode: Mode,
    pub hour: u8,
    pub zone: Option<String>,
    pub attempted_day: String,
    pub recovery: Option<Recovery>,
    pub snapshot: Option<String>,
    /// Why the last update did not happen, for the page.
    pub reason: Option<crate::update_window::Reason>,
    /// The new image of the update service, while it still has to take over.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub renewal: Option<String>,
    /// The exact Deployment image to put back, independent of the running pod.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub renewal_from: Option<String>,
    /// Exact value of the service's claim, kept until its conditional removal.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cluster_claim: Option<String>,
    /// The sum of each signed text this installation took, by its version number.
    pub texts: BTreeMap<u64, String>,
}

// An older service already stopped backups on immediate confirmation. Protect any remaining booking.
fn wait_for_existing_booking() -> bool {
    true
}

impl State {
    pub fn clear_renewal(&mut self) {
        self.renewal = None;
        self.renewal_from = None;
    }

    // Only one signed text ever counts for a sequence, including installed
    // releases which are no longer candidates.
    pub fn checked_sum(&self, release: &Release, envelope: &Envelope) -> Result<String> {
        let sum = text_sum(envelope)?;
        let same = if let Some(previous) = self.texts.get(&release.sequence) {
            previous == &sum
        } else {
            release.sequence != self.highest_sequence
                || self
                    .candidate
                    .as_ref()
                    .is_none_or(|old| old.payload == envelope.payload)
        };
        ensure!(
            same,
            "Dieselbe Versionsnummer wurde nachträglich verändert."
        );
        Ok(sum)
    }

    /// End one booking, including the decision whether to try this release again.
    pub fn end_plan(&mut self, outcome: &str) {
        if let Some(plan) = self.plan.take() {
            self.last_plan = Some(plan);
        }
        if let Some(plan) = &self.last_plan {
            self.offer_nonce.clone_from(&plan.id);
        }
        if outcome == "failed"
            && let Some(sequence) = self.downloaded
        {
            self.hold(sequence, false);
        }
        self.outcome = outcome.into();
    }

    // A return from an older release must not lift a hold on a newer one.
    pub fn hold(&mut self, sequence: u64, by_choice: bool) {
        if self.held_sequence.is_none_or(|held| held <= sequence) {
            self.held_sequence = Some(sequence);
            self.held_by_choice = by_choice;
        }
    }

    /// Until the way back or the opening finishes, a restart still has work on the installation.
    pub fn switch_pending(&self) -> bool {
        self.recovery.is_some() || matches!(self.phase.as_str(), "opening" | "opening_failed")
    }
}

/// The sum that shows two places hold the same signed text: SHA-256 of the signed bytes.
pub fn text_sum(envelope: &Envelope) -> Result<String> {
    let bytes = BASE64_STANDARD.decode(&envelope.payload)?;
    Ok(ring::digest::digest(&ring::digest::SHA256, &bytes)
        .as_ref()
        .iter()
        .map(|byte| format!("{byte:02x}"))
        .collect())
}

pub fn atomic(path: &Path, data: &[u8]) -> Result<()> {
    replace(path, data, 0o600)
}

#[cfg(test)]
thread_local! {
    pub static FAIL_DIRECTORY_SYNC: std::cell::Cell<bool> = const { std::cell::Cell::new(false) };
}

/// Replaces a file in one step: it is the old one or the new one, never a part of either. The owner stays.
pub fn replace(path: &Path, data: &[u8], mode: u32) -> Result<()> {
    publish(path, data, mode)?;
    sync_parent(path)
}

// An error here always means the previous file is still in place.
pub fn publish(path: &Path, data: &[u8], mode: u32) -> Result<()> {
    let owner = match fs::symlink_metadata(path) {
        Ok(info) => {
            ensure!(
                info.is_file(),
                "Das Konfigurationsziel ist keine reguläre Datei."
            );
            Some((info.uid(), info.gid()))
        }
        Err(error) if error.kind() == std::io::ErrorKind::NotFound => None,
        Err(error) => return Err(error.into()),
    };
    let temporary = path.with_extension("new");
    let mut file = fs::OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(true)
        .mode(0o600)
        .open(&temporary)?;
    file.set_permissions(fs::Permissions::from_mode(mode))?;
    file.write_all(data)?;
    if let Some((uid, gid)) = owner {
        chown(&temporary, Some(uid), Some(gid))?;
    }
    file.sync_all()?;
    fs::rename(temporary, path)?;
    Ok(())
}

pub fn sync_parent(path: &Path) -> Result<()> {
    #[cfg(test)]
    if FAIL_DIRECTORY_SYNC.replace(false) {
        bail!("simulated directory sync error");
    }
    fs::File::open(path.parent().unwrap())?.sync_all()?;
    Ok(())
}

pub fn read_images(path: &Path) -> Result<Images> {
    let mut images = Images::new();
    for line in fs::read_to_string(path)?.lines() {
        let Some((name, value)) = line.split_once('=') else {
            bail!("Ungültige Image-Konfiguration.")
        };
        let role = name
            .strip_prefix("LUMEN_")
            .and_then(|v| v.strip_suffix("_IMAGE"))
            .unwrap_or("")
            .to_lowercase();
        ensure!(
            role_name(&role) && !images.contains_key(&role),
            "Unbekanntes oder doppeltes Image."
        );
        ensure!(
            !value.is_empty()
                && value
                    .bytes()
                    .all(|c| c.is_ascii_alphanumeric() || b"./:@_-".contains(&c)),
            "Ungültiger Image-Verweis."
        );
        images.insert(role, value.to_owned());
    }
    ensure!(
        ROLES.iter().all(|r| images.contains_key(*r)),
        "Unvollständige Image-Konfiguration."
    );
    Ok(images)
}

pub fn write_images(path: &Path, images: &Images) -> Result<()> {
    let text = images
        .iter()
        .map(|(role, image)| format!("LUMEN_{}_IMAGE={}\n", role.to_uppercase(), image))
        .collect::<String>();
    atomic(path, text.as_bytes())
}

#[cfg(test)]
mod tests {
    use super::*;
    use ring::{
        rand::SystemRandom,
        signature::{Ed25519KeyPair, KeyPair},
    };

    #[test]
    fn atomic_configuration_preserves_owner_and_private_mode() {
        let folder =
            std::env::temp_dir().join(format!("lumen-update-atomic-{}", std::process::id()));
        fs::create_dir(&folder).unwrap();
        let target = folder.join("images.env");
        fs::write(&target, b"before").unwrap();
        // The image build runs as root and exercises a real installer-owned file.
        let _ = chown(&target, Some(1000), Some(1000));
        let original = fs::metadata(&target).unwrap();
        atomic(&target, b"after").unwrap();
        let saved = fs::metadata(&target).unwrap();
        assert_eq!((saved.uid(), saved.gid()), (original.uid(), original.gid()));
        assert_eq!(saved.mode() & 0o777, 0o600);
        assert_eq!(fs::read(&target).unwrap(), b"after");
        fs::remove_dir_all(folder).unwrap();
    }

    #[test]
    fn signed_cohort_and_trust_boundaries() {
        let key = Ed25519KeyPair::from_pkcs8(
            Ed25519KeyPair::generate_pkcs8(&SystemRandom::new())
                .unwrap()
                .as_ref(),
        )
        .unwrap();
        let mut release = Release {
            bridges: None,
            format: 2,
            sequence: 1,
            version: "1.0".into(),
            revision: "a".repeat(40),
            expires: 2000,
            schema: 1,
            notes: "Notes".into(),
            images: ROLES
                .into_iter()
                .map(|r| {
                    (
                        r.to_owned(),
                        format!("images.example.test/lumen/{r}@sha256:{}", "b".repeat(64)),
                    )
                })
                .collect(),
        };
        let sign = |r: &Release| {
            let bytes = serde_json::to_vec(r).unwrap();
            Envelope {
                payload: BASE64_STANDARD.encode(&bytes),
                signature: BASE64_STANDARD.encode(key.sign(&bytes).as_ref()),
            }
        };
        let mut incomplete = release.clone();
        incomplete
            .images
            .insert("proton_mail".into(), release.images["web"].clone());
        assert!(
            verify(
                &sign(&incomplete),
                key.public_key().as_ref(),
                "images.example.test/lumen",
                1000
            )
            .is_err(),
            "partial Bridge must be rejected"
        );

        let mut paired = incomplete;
        paired.images.insert(
            "proton_dav".into(),
            format!("images.example.test/lumen/dav@sha256:{}", "b".repeat(64)),
        );
        let component = crate::bridge_versions::Component {
            version: "1.4".into(),
            storage: 1,
            protocol: 1,
        };
        paired.bridges = Some(Bridges {
            proton_mail: component.clone(),
            proton_dav: component,
        });
        assert!(
            verify(
                &sign(&paired),
                key.public_key().as_ref(),
                "images.example.test/lumen",
                1000
            )
            .is_ok()
        );
        paired.bridges.as_mut().unwrap().proton_mail.protocol = 5;
        assert!(
            verify(
                &sign(&paired),
                key.public_key().as_ref(),
                "images.example.test/lumen",
                1000
            )
            .is_err()
        );
        let env = sign(&release);
        assert!(
            verify(
                &env,
                key.public_key().as_ref(),
                "images.example.test/lumen",
                1000
            )
            .is_ok()
        );
        assert!(verify(&env, &[0; 32], "images.example.test/lumen", 1000).is_err());
        assert!(verify(&env, key.public_key().as_ref(), "evil.test", 1000).is_err());
        assert!(
            verify(
                &env,
                key.public_key().as_ref(),
                "images.example.test/lumen",
                2000
            )
            .is_err()
        );
        release
            .images
            .insert("api".into(), "images.example.test/lumen/api:latest".into());
        assert!(
            verify(
                &sign(&release),
                key.public_key().as_ref(),
                "images.example.test/lumen",
                1000
            )
            .is_err()
        );
        release.images.remove("db");
        assert!(
            verify(
                &sign(&release),
                key.public_key().as_ref(),
                "images.example.test/lumen",
                1000
            )
            .is_err()
        );
    }

    #[test]
    fn a_version_may_add_images_for_services_of_its_own() {
        let key = Ed25519KeyPair::from_pkcs8(
            Ed25519KeyPair::generate_pkcs8(&SystemRandom::new())
                .unwrap()
                .as_ref(),
        )
        .unwrap();
        let image = |name: &str| format!("registry.test/lumen/{name}@sha256:{}", "b".repeat(64));
        let accepted = |role: &str, value: String| {
            let mut images: Images = ROLES.into_iter().map(|r| (r.into(), image(r))).collect();
            images.insert(role.into(), value);
            let bytes = serde_json::to_vec(&Release {
                bridges: None,
                format: 2,
                sequence: 1,
                version: "1".into(),
                revision: "a".repeat(40),
                expires: 2000,
                schema: 1,
                notes: String::new(),
                images,
            })
            .unwrap();
            let envelope = Envelope {
                payload: BASE64_STANDARD.encode(&bytes),
                signature: BASE64_STANDARD.encode(key.sign(&bytes).as_ref()),
            };
            verify(
                &envelope,
                key.public_key().as_ref(),
                "registry.test/lumen",
                1000,
            )
        };
        let release = accepted("meet_2", image("meet")).unwrap();
        // Like the Lumen images it comes from the configured registry, by digest.
        assert!(
            accepted(
                "meet_2",
                "other.test/meet@sha256:".to_owned() + &"b".repeat(64)
            )
            .is_err()
        );
        assert!(accepted("meet_2", "registry.test/lumen/meet:latest".into()).is_err());
        // The role becomes a variable name in images.env.
        for role in ["", "Meet", "a=b", "a\nb"] {
            assert!(accepted(role, image("meet")).is_err(), "{role}");
        }
        let folder =
            std::env::temp_dir().join(format!("lumen-update-roles-{}", std::process::id()));
        fs::create_dir(&folder).unwrap();
        let file = folder.join("images.env");
        write_images(&file, &release.images).unwrap();
        assert!(
            fs::read_to_string(&file)
                .unwrap()
                .contains(&format!("LUMEN_MEET_2_IMAGE={}\n", image("meet")))
        );
        assert_eq!(read_images(&file).unwrap(), release.images);
        fs::remove_dir_all(folder).unwrap();
    }
}
