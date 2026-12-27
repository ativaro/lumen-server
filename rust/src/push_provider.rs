//! APNs provider configuration. Keys stay local. A hint names at most a chat or a person, never what was written
//! (the fields: docs/notifications.md); a call (VoIP) also names who calls and in which group, because the iPhone
//! has to show that the moment it rings.
use crate::held::Watched as _;
use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD};
use ring::{
    rand::SystemRandom,
    signature::{ECDSA_P256_SHA256_FIXED_SIGNING, EcdsaKeyPair},
};
use rustls::pki_types::{PrivatePkcs8KeyDer, pem::PemObject};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{
    collections::HashMap,
    env,
    fs::OpenOptions,
    io::Read,
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::PathBuf,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
use uuid::Uuid;
use zeroize::Zeroizing;

pub(crate) struct Provider {
    key: EcdsaKeyPair,
    team: String,
    key_id: String,
    topic: String,
    host: String,
    identity: [u8; 32],
}
fn identifier(value: &str) -> bool {
    value.len() == 10
        && value
            .bytes()
            .all(|b| b.is_ascii_uppercase() || b.is_ascii_digit())
}
pub(crate) fn load() -> Option<Provider> {
    let path = PathBuf::from(env::var_os("LUMEN_APNS_KEY_FILE")?);
    let team = env::var("LUMEN_APNS_TEAM_ID").ok()?;
    let key_id = env::var("LUMEN_APNS_KEY_ID").ok()?;
    let topic = env::var("LUMEN_APNS_TOPIC").ok()?;
    let host = match env::var("LUMEN_APNS_ENVIRONMENT")
        .as_deref()
        .unwrap_or("production")
    {
        "production" => "api.push.apple.com",
        "sandbox" => "api.sandbox.push.apple.com",
        _ => return None,
    };
    if !path.is_absolute()
        || !identifier(&team)
        || !identifier(&key_id)
        || !(3..=255).contains(&topic.len())
        || !topic.as_bytes().first()?.is_ascii_alphanumeric()
        || !topic
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'-'))
    {
        return None;
    }
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(
            (rustix::fs::OFlags::NOFOLLOW
                | rustix::fs::OFlags::CLOEXEC
                | rustix::fs::OFlags::NONBLOCK)
                .bits() as i32,
        )
        .open(path.canonicalize().ok()?)
        .ok()?;
    let info = file.metadata().ok()?;
    if !info.is_file()
        || info.mode() & 0o077 != 0
        || ![0, rustix::process::geteuid().as_raw()].contains(&info.uid())
        || info.len() > 16384
    {
        return None;
    }
    let mut pem = Zeroizing::new(Vec::new());
    file.take(16385).read_to_end(&mut pem).ok()?;
    if pem.len() > 16384 {
        return None;
    }
    let der = PrivatePkcs8KeyDer::from_pem_slice(&pem).ok()?;
    let key = EcdsaKeyPair::from_pkcs8(
        &ECDSA_P256_SHA256_FIXED_SIGNING,
        der.secret_pkcs8_der(),
        &SystemRandom::new(),
    )
    .ok()?;
    let mut identity = Sha256::new();
    for value in [
        pem.as_slice(),
        team.as_bytes(),
        key_id.as_bytes(),
        topic.as_bytes(),
        host.as_bytes(),
    ] {
        identity.update((value.len() as u64).to_be_bytes());
        identity.update(value);
    }
    Some(Provider {
        key,
        team,
        key_id,
        topic,
        host: host.to_owned(),
        identity: identity.finalize().into(),
    })
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Delivery {
    Accepted,
    InvalidToken,
    Deferred,
}

/// How long a delivered call is remembered: longer than a meeting rings.
const RUNG: Duration = Duration::from_secs(60);

struct Connection {
    provider: Provider,
    client: reqwest::Client,
    jwt: Option<(Zeroizing<String>, Instant)>,
}

fn client() -> reqwest::ClientBuilder {
    reqwest::Client::builder()
        .https_only(true)
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .http2_prior_knowledge()
        .connect_timeout(Duration::from_secs(2))
        .timeout(Duration::from_secs(3))
        .pool_max_idle_per_host(1)
        .pool_idle_timeout(Duration::from_secs(60))
}

impl Connection {
    fn authorization(&mut self) -> Option<reqwest::header::HeaderValue> {
        let now = Instant::now();
        if self
            .jwt
            .as_ref()
            .is_none_or(|(_, at)| now.duration_since(*at) >= Duration::from_secs(1800))
        {
            let issued = SystemTime::now().duration_since(UNIX_EPOCH).ok()?.as_secs();
            let header = URL_SAFE_NO_PAD.encode(
                serde_json::to_vec(&json!({"alg":"ES256","kid":self.provider.key_id,"typ":"JWT"}))
                    .ok()?,
            );
            let claims = URL_SAFE_NO_PAD
                .encode(serde_json::to_vec(&json!({"iss":self.provider.team,"iat":issued})).ok()?);
            let input = format!("{header}.{claims}");
            let signature = self
                .provider
                .key
                .sign(&SystemRandom::new(), input.as_bytes())
                .ok()?;
            self.jwt = Some((
                Zeroizing::new(format!(
                    "{input}.{}",
                    URL_SAFE_NO_PAD.encode(signature.as_ref())
                )),
                now,
            ));
        }
        let mut value = reqwest::header::HeaderValue::from_str(&format!(
            "bearer {}",
            self.jwt.as_ref()?.0.as_str()
        ))
        .ok()?;
        value.set_sensitive(true);
        Some(value)
    }

    /// A hint: shown until `expiry`, a newer one of the same `collapse` replaces it.
    async fn send(
        &mut self,
        token: &str,
        payload: &Value,
        expiry: i64,
        collapse: &str,
    ) -> (Delivery, Duration) {
        self.post(token, payload, Some((expiry, collapse))).await
    }

    /// Without `hint` it is a call: PushKit's own topic, now or never, and the iPhone must ring for it.
    async fn post(
        &mut self,
        token: &str,
        payload: &Value,
        hint: Option<(i64, &str)>,
    ) -> (Delivery, Duration) {
        let collapse = hint.map_or("", |(_, collapse)| collapse);
        // No request, token, header or provider error is ever formatted into a log.
        if !(64..=200).contains(&token.len())
            || !token.len().is_multiple_of(2)
            || !token
                .bytes()
                .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
            || collapse.len() > 64
            || collapse.bytes().any(|b| b.is_ascii_control())
        {
            return (Delivery::Deferred, Duration::from_secs(900));
        }
        let Ok(body) = serde_json::to_vec(payload) else {
            return (Delivery::Deferred, Duration::from_secs(900));
        };
        if body.len() > 4096 {
            return (Delivery::Deferred, Duration::from_secs(900));
        }
        let Some(authorization) = self.authorization() else {
            return (Delivery::Deferred, Duration::from_secs(900));
        };
        let request = self
            .client
            .post(format!("https://{}/3/device/{token}", self.provider.host))
            .header(reqwest::header::AUTHORIZATION, authorization)
            .header(reqwest::header::CONTENT_TYPE, "application/json")
            .header("apns-priority", "10")
            .body(body);
        let request = match hint {
            Some((expiry, collapse)) => request
                .header("apns-topic", &self.provider.topic)
                .header("apns-push-type", "alert")
                .header("apns-expiration", expiry.to_string())
                .header("apns-collapse-id", collapse),
            None => request
                .header("apns-topic", format!("{}.voip", self.provider.topic))
                .header("apns-push-type", "voip")
                .header("apns-expiration", "0"),
        };
        let Ok(mut response) = request.watched().send().await else {
            return (Delivery::Deferred, Duration::from_secs(30));
        };
        if response.version() != reqwest::Version::HTTP_2 {
            return (Delivery::Deferred, Duration::from_secs(900));
        }
        let status = response.status().as_u16();
        if status == 200 {
            return (Delivery::Accepted, Duration::ZERO);
        }
        let mut bytes = Vec::new();
        while let Ok(Some(chunk)) = response.chunk().await {
            if bytes.len() + chunk.len() > 4096 {
                return (Delivery::Deferred, Duration::from_secs(900));
            }
            bytes.extend_from_slice(&chunk);
        }
        let reason = serde_json::from_slice::<Value>(&bytes).ok();
        classify(status, reason.as_ref().and_then(|v| v["reason"].as_str()))
    }
}

fn classify(status: u16, reason: Option<&str>) -> (Delivery, Duration) {
    if status == 410 || (status == 400 && reason == Some("BadDeviceToken")) {
        (Delivery::InvalidToken, Duration::ZERO)
    } else {
        (
            Delivery::Deferred,
            Duration::from_secs(if status == 429 {
                60
            } else if status >= 500 || status == 403 || reason == Some("DeviceTokenNotForTopic") {
                900
            } else {
                30
            }),
        )
    }
}

#[derive(Default)]
pub(crate) struct Transport {
    connection: Option<Connection>,
    retry_at: Option<Instant>,
    failures: u32,
    /// Calls that arrived, by notice and phone: a retry for another phone does not ring this one again.
    rung: HashMap<(i64, Uuid), Instant>,
    #[cfg(test)]
    test_connection: bool,
}

impl Transport {
    pub(crate) async fn send(
        &mut self,
        token: &str,
        payload: &Value,
        expiry: i64,
        collapse: &str,
    ) -> Delivery {
        if !self.connect() {
            return Delivery::Deferred;
        }
        self.connected_send(token, payload, expiry, collapse).await
    }

    /// Rings one phone for one notice. A call that fails does not hold the hints back: the caller sends one instead.
    pub(crate) async fn ring(
        &mut self,
        token: &str,
        payload: &Value,
        once: (i64, Uuid),
    ) -> Delivery {
        self.rung.retain(|_, at| at.elapsed() < RUNG);
        if self.rung.contains_key(&once) {
            return Delivery::Accepted;
        }
        if !self.connect() {
            return Delivery::Deferred;
        }
        let Some(connection) = self.connection.as_mut() else {
            return Delivery::Deferred;
        };
        let (outcome, _) = connection.post(token, payload, None).await;
        if outcome == Delivery::Accepted {
            self.rung.insert(once, Instant::now());
        }
        outcome
    }

    /// Whether there is a connection for the provider as it is configured now.
    pub(crate) fn connect(&mut self) -> bool {
        #[cfg(test)]
        if self.test_connection {
            return true;
        }
        let Some(provider) = load() else {
            self.connection = None;
            return false;
        };
        if self
            .connection
            .as_ref()
            .is_none_or(|c| c.provider.identity != provider.identity)
        {
            let Ok(client) = client().build() else {
                return false;
            };
            self.connection = Some(Connection {
                provider,
                client,
                jwt: None,
            });
            self.retry_at = None;
            self.failures = 0;
        }
        true
    }

    async fn connected_send(
        &mut self,
        token: &str,
        payload: &Value,
        expiry: i64,
        collapse: &str,
    ) -> Delivery {
        if self.retry_at.is_some_and(|at| at > Instant::now()) {
            return Delivery::Deferred;
        }
        let connection = self
            .connection
            .as_mut()
            .expect("loaded provider connection");
        let (outcome, delay) = connection.send(token, payload, expiry, collapse).await;
        if outcome == Delivery::Deferred {
            self.failures = self.failures.saturating_add(1);
            let delay = delay.max(Duration::from_secs(30 * (1_u64 << self.failures.min(5))));
            self.retry_at = Some(Instant::now() + delay.min(Duration::from_secs(900)));
        } else {
            self.failures = 0;
            self.retry_at = None;
        }
        outcome
    }
}

#[cfg(test)]
mod tests;
#[cfg(test)]
pub(crate) use tests::testing_transport;
