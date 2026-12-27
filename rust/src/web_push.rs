//! Web Push: a browser she switched on is one more recipient of her Mitteilungen, beside her phones
//! (`push_background`). A message is encrypted for that browser alone (RFC 8291) and the server proves itself with its
//! own key pair (RFC 8292). The address of a subscription comes from the browser, so it is a stranger's input the
//! server calls: public HTTPS only, resolved and pinned for each send, no redirect followed. Nothing goes to a
//! browser's maker before she switched it on in that browser.
use crate::held::Watched as _;
use crate::{
    access::{Database, Scope, digest, session_hash},
    api::{ApiError, invalid},
    code_content_preferences::browser,
};
use axum::{
    Json,
    extract::{Request, State},
    http::{HeaderMap, Method, StatusCode, header},
};
use base64::{Engine, engine::general_purpose::URL_SAFE_NO_PAD};
use ring::{
    aead, agreement, hmac,
    rand::{SecureRandom, SystemRandom},
    signature::{ECDSA_P256_SHA256_FIXED_SIGNING, EcdsaKeyPair},
};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    collections::HashMap,
    sync::{Mutex, PoisonError},
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
use tokio::sync::Semaphore;

const ADDRESS: ApiError = ApiError(
    StatusCode::BAD_REQUEST,
    "Diese Adresse für Mitteilungen ist nicht erlaubt.",
);
const UNREACHABLE: ApiError = ApiError(
    StatusCode::BAD_GATEWAY,
    "Der Server erreicht den Push-Dienst deines Browsers nicht. Versuche es später erneut.",
);
const REFUSED: ApiError = ApiError(
    StatusCode::BAD_GATEWAY,
    "Der Push-Dienst deines Browsers hat die Mitteilung nicht angenommen.",
);

/// A browser's subscription as `PushSubscription.toJSON` gives it.
#[derive(Deserialize, Serialize)]
pub(crate) struct Subscription {
    endpoint: String,
    p256dh: String,
    auth: String,
    /// Lumen on the Home Screen of an iPhone, by what it said of itself when it was switched on. The push host does
    /// not tell: Safari on a Mac has the same.
    #[serde(default)]
    pub(crate) iphone: bool,
}

/// Its parts, checked.
struct Parts {
    address: reqwest::Url,
    public: Vec<u8>,
    auth: Vec<u8>,
}

impl Subscription {
    fn parts(&self) -> Option<Parts> {
        // HTTPS on port 443, no user and no password. The address itself is sent to as the browser gave it.
        crate::mail_html::image_url(&self.endpoint)?;
        let address = reqwest::Url::parse(&self.endpoint).ok()?;
        let host = address.host_str()?.trim_matches(['[', ']']);
        if host
            .parse::<std::net::IpAddr>()
            .is_ok_and(|ip| !crate::inbox_images::public(ip))
        {
            return None;
        }
        let public = URL_SAFE_NO_PAD.decode(&self.p256dh).ok()?;
        let auth = URL_SAFE_NO_PAD.decode(&self.auth).ok()?;
        (public.len() == 65 && public[0] == 4 && auth.len() == 16).then_some(Parts {
            address,
            public,
            auth,
        })
    }

    /// The push service of this browser.
    pub(crate) fn host(&self) -> Option<String> {
        self.parts()?.address.host_str().map(str::to_owned)
    }

    /// What stands for the browser: one address belongs to one person.
    pub(crate) fn address(&self) -> String {
        digest(&self.endpoint)
    }

    /// Safari withdraws the permission where a push shows nothing: there every message is shown.
    pub(crate) fn apple(&self) -> bool {
        self.parts().is_some_and(|p| {
            p.address
                .host_str()
                .is_some_and(|h| h.ends_with(".push.apple.com"))
        })
    }

    fn sealed(&self) -> Result<String, ApiError> {
        crate::file_storage::encrypt_config(&serde_json::to_vec(self).map_err(|_| invalid())?)
    }

    pub(crate) fn opened(cipher: &str) -> Option<Self> {
        serde_json::from_slice(&crate::file_storage::decrypt_secret(cipher).ok()?).ok()
    }
}

fn mac(key: &[u8], data: &[u8]) -> hmac::Tag {
    hmac::sign(&hmac::Key::new(hmac::HMAC_SHA256, key), data)
}

/// RFC 8291 from the shared ECDH secret on: one record of `aes128gcm`, with the sender's public key in its header.
fn seal(
    shared: &[u8],
    auth: &[u8],
    receiver: &[u8],
    sender: &[u8],
    salt: &[u8; 16],
    plain: &[u8],
) -> Option<Vec<u8>> {
    let info = [b"WebPush: info\0".as_slice(), receiver, sender, &[1]].concat();
    let input = mac(mac(auth, shared).as_ref(), &info);
    let random = mac(salt, input.as_ref());
    let key = mac(random.as_ref(), b"Content-Encoding: aes128gcm\0\x01");
    let nonce = mac(random.as_ref(), b"Content-Encoding: nonce\0\x01");
    let key = aead::LessSafeKey::new(
        aead::UnboundKey::new(&aead::AES_128_GCM, &key.as_ref()[..16]).ok()?,
    );
    // 2: the last (and only) record.
    let mut record = [plain, &[2]].concat();
    key.seal_in_place_append_tag(
        aead::Nonce::try_assume_unique_for_key(&nonce.as_ref()[..12]).ok()?,
        aead::Aad::empty(),
        &mut record,
    )
    .ok()?;
    let mut body = salt.to_vec();
    body.extend(4096_u32.to_be_bytes());
    body.push(u8::try_from(sender.len()).ok()?);
    body.extend(sender);
    body.extend(record);
    Some(body)
}

fn encrypt(receiver: &[u8], auth: &[u8], plain: &[u8]) -> Option<Vec<u8>> {
    let random = SystemRandom::new();
    let private = agreement::EphemeralPrivateKey::generate(&agreement::ECDH_P256, &random).ok()?;
    let sender = private.compute_public_key().ok()?;
    let mut salt = [0; 16];
    random.fill(&mut salt).ok()?;
    agreement::agree_ephemeral(
        private,
        &agreement::UnparsedPublicKey::new(&agreement::ECDH_P256, receiver),
        |shared| seal(shared, auth, receiver, sender.as_ref(), &salt, plain),
    )
    .ok()?
}

/// The `Authorization` of RFC 8292 for one push service (`audience`).
fn proof(
    key: &EcdsaKeyPair,
    public: &str,
    audience: &str,
    expires: u64,
    subject: &str,
) -> Option<String> {
    let header = URL_SAFE_NO_PAD.encode(r#"{"typ":"JWT","alg":"ES256"}"#);
    let claims = URL_SAFE_NO_PAD
        .encode(serde_json::to_vec(&json!({"aud":audience,"exp":expires,"sub":subject})).ok()?);
    let input = format!("{header}.{claims}");
    let signature = key.sign(&SystemRandom::new(), input.as_bytes()).ok()?;
    Some(format!(
        "vapid t={input}.{}, k={public}",
        URL_SAFE_NO_PAD.encode(signature.as_ref())
    ))
}

/// The server's key pair, and the proofs it made: one per push service, used for two of its twelve hours (Apple takes
/// a new one at most once an hour, and none valid for more than a day).
pub(crate) struct Vapid {
    key: EcdsaKeyPair,
    public: String,
    subject: String,
    proofs: Mutex<HashMap<String, (String, Instant)>>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) enum Outcome {
    Accepted,
    /// The push service no longer knows the subscription: it is deleted.
    Gone,
    /// Nothing is deleted for it: an error of ours must not throw every subscription away.
    Refused,
    Later,
}

impl Vapid {
    pub(crate) async fn load(db: &Database) -> Result<Self, ApiError> {
        let (public, private) = db.web_push_key().await?;
        let key = EcdsaKeyPair::from_pkcs8(
            &ECDSA_P256_SHA256_FIXED_SIGNING,
            &private,
            &SystemRandom::new(),
        )
        .map_err(|_| UNREACHABLE)?;
        Ok(Self {
            key,
            public,
            subject: db.origin().trim_end_matches('/').to_owned(),
            proofs: Mutex::default(),
        })
    }

    fn authorization(&self, audience: String) -> Option<String> {
        const REUSE: Duration = Duration::from_secs(7200);
        let mut proofs = self.proofs.lock().unwrap_or_else(PoisonError::into_inner);
        // The addresses are what browsers send: the list stays short whatever they send.
        if proofs.len() > 64 {
            proofs.clear();
        }
        if let Some((proof, made)) = proofs.get(&audience)
            && made.elapsed() < REUSE
        {
            return Some(proof.clone());
        }
        let now = SystemTime::now().duration_since(UNIX_EPOCH).ok()?.as_secs();
        let made = proof(
            &self.key,
            &self.public,
            &audience,
            now + 43_200,
            &self.subject,
        )?;
        proofs.insert(audience, (made.clone(), Instant::now()));
        Some(made)
    }

    /// One message to one browser: kept by its push service for `ttl` seconds, replaced there by a newer one of the
    /// same `topic`.
    pub(crate) async fn send(
        &self,
        subscription: &Subscription,
        service: &Service,
        message: &Value,
        ttl: i64,
        topic: &str,
        seconds: u64,
    ) -> Outcome {
        // No address, key or answer of a push service is ever formatted into a log.
        let Some(parts) = subscription.parts() else {
            return Outcome::Refused;
        };
        let audience = parts.address.origin().ascii_serialization();
        let (Some(body), Some(authorization)) = (
            serde_json::to_vec(message)
                .ok()
                .and_then(|plain| encrypt(&parts.public, &parts.auth, &padded(plain))),
            self.authorization(audience),
        ) else {
            return Outcome::Refused;
        };
        // The push service sees the name a message is replaced under. Made with the browser's own secret it is no
        // running number of this server, and another one in her next browser.
        let topic = mac(&parts.auth, format!("topic\0{topic}").as_bytes());
        let topic = URL_SAFE_NO_PAD.encode(&topic.as_ref()[..24]);
        let Ok(response) = service
            .client
            .post(service.address.clone())
            .timeout(Duration::from_secs(seconds))
            .header("authorization", authorization)
            .header("content-encoding", "aes128gcm")
            .header("content-type", "application/octet-stream")
            .header("ttl", ttl.max(0))
            .header("urgency", "high")
            .header("topic", topic)
            .body(body)
            .watched()
            .send()
            .await
        else {
            return Outcome::Later;
        };
        match response.status().as_u16() {
            200..=299 => Outcome::Accepted,
            404 | 410 => Outcome::Gone,
            429 | 500..=599 => Outcome::Later,
            status => {
                eprintln!("lumen.push.web.refused status={status}");
                Outcome::Refused
            }
        }
    }
}

/// The next size of 1024: the length of a message says nothing about the name in it. JSON may end in spaces; the one
/// byte left free is the record's delimiter (`seal`).
fn padded(mut plain: Vec<u8>) -> Vec<u8> {
    plain.resize((plain.len() + 1).next_multiple_of(1024) - 1, b' ');
    plain
}

/// A push service that may be called now: its name resolved to public addresses only, one of them pinned.
pub(crate) struct Service {
    address: reqwest::Url,
    client: reqwest::Client,
}

/// How long a connection to a push service is used before its name is looked up anew.
const KEPT: Duration = Duration::from_secs(300);

/// One push service (a host): how many messages may be on their way to it at once, and the client that takes them,
/// pinned to the address that was checked.
pub(crate) struct Gate {
    pub(crate) free: Semaphore,
    client: Mutex<Option<(reqwest::Client, Instant)>>,
}

impl Gate {
    pub(crate) fn new(at_once: usize) -> Self {
        Self {
            free: Semaphore::new(at_once),
            client: Mutex::default(),
        }
    }

    fn client(&self) -> std::sync::MutexGuard<'_, Option<(reqwest::Client, Instant)>> {
        self.client.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Whether there is a connection worth keeping.
    pub(crate) fn kept(&self) -> bool {
        self.client()
            .as_ref()
            .is_some_and(|(_, made)| made.elapsed() < KEPT)
    }

    /// After a message that did not get through: the next one looks the name up again.
    pub(crate) fn forget(&self) {
        *self.client() = None;
    }

    pub(crate) async fn service(&self, subscription: &Subscription) -> Option<Service> {
        let address = subscription.parts()?.address;
        let kept = self
            .client()
            .as_ref()
            .filter(|(_, made)| made.elapsed() < KEPT)
            .map(|(client, _)| client.clone());
        let _ = rustls::crypto::ring::default_provider().install_default();
        let builder = || {
            reqwest::Client::builder()
                .no_proxy()
                .retry(reqwest::retry::never())
                .redirect(reqwest::redirect::Policy::none())
                .connect_timeout(Duration::from_secs(3))
        };
        // The tests' stand-in for the push services (debug builds): nothing leaves the machine.
        #[cfg(debug_assertions)]
        if let Ok(stand_in) = std::env::var("LUMEN_TEST_WEB_PUSH") {
            let path = format!(
                "{stand_in}/{}{}{}",
                address.host_str()?,
                address.path(),
                address.query().map(|q| format!("?{q}")).unwrap_or_default()
            );
            let client = match kept {
                Some(client) => client,
                None => {
                    let client = builder().build().ok()?;
                    *self.client() = Some((client.clone(), Instant::now()));
                    client
                }
            };
            return Some(Service {
                address: reqwest::Url::parse(&path).ok()?,
                client,
            });
        }
        let client = match kept {
            Some(client) => client,
            None => {
                let pinned = crate::inbox_images::resolve(&address).await.ok()?;
                let client = builder()
                    .https_only(true)
                    .resolve(address.host_str()?, pinned)
                    .build()
                    .ok()?;
                *self.client() = Some((client.clone(), Instant::now()));
                client
            }
        };
        Some(Service { address, client })
    }
}

/// The server's public key for `pushManager.subscribe`, whether this browser is switched on, and whether any of hers.
pub(crate) async fn status(
    State(db): State<Database>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    let mut tx = db.begin(&headers, &Method::GET, Scope::Profile).await?;
    browser(&tx)?;
    // Row security keeps „any“ to her own: any browser of hers, also one she no longer has in front of her.
    let (enabled, any): (bool, bool) = sqlx::query_as(
        "SELECT coalesce(bool_or(session_hash=$1),false),count(*)>0 FROM web_push_subscriptions",
    )
    .bind(session_hash(&headers)?)
    .fetch_one(tx.connection())
    .await?;
    tx.commit().await?;
    let (key, _) = db.web_push_key().await?;
    Ok(Json(json!({"key":key,"enabled":enabled,"any":any})))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Registration {
    endpoint: String,
    p256dh: String,
    auth: String,
    /// A page that loads keeps what she switched on; only her click switches on.
    #[serde(default)]
    renew: bool,
}

/// Switching on (her click): one real message goes out first, and only a browser whose push service takes it is kept.
/// Renewing (a page load): what is already hers, of this address or of this session, moves to the session she has now;
/// else the address is forgotten and the answer says off.
pub(crate) async fn register(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, slot) =
        crate::notes::input(&db, request, 4096, Some(Scope::Profile), "notifications").await?;
    // One of the two slots of the whole server: it was for reading the request, not for asking a push service.
    drop(slot);
    let body: Registration = serde_json::from_value(value).map_err(|_| invalid())?;
    let subscription = Subscription {
        endpoint: body.endpoint,
        p256dh: body.p256dh,
        auth: body.auth,
        iphone: headers
            .get(header::USER_AGENT)
            .and_then(|value| value.to_str().ok())
            .is_some_and(|agent| agent.contains("iPhone")),
    };
    subscription.parts().ok_or(ADDRESS)?;
    let mut tx = db.begin(&headers, &Method::PUT, Scope::Profile).await?;
    browser(&tx)?;
    let english = crate::english::chosen(&mut tx).await?;
    tx.commit().await?;
    if !body.renew {
        probe(&db, &subscription, english).await?;
    }
    // Still signed in, after what the push service may have taken.
    let mut tx = db.begin(&headers, &Method::PUT, Scope::Profile).await?;
    let (session, address) = (session_hash(&headers)?, subscription.address());
    sqlx::query("SELECT pg_advisory_xact_lock(hashtextextended($1,0))")
        .bind(format!("web-push:{address}"))
        .execute(tx.connection())
        .await?;
    sqlx::query("SELECT lumen_web_push_forget($1)")
        .bind(&address)
        .execute(tx.connection())
        .await?;
    let hers =
        sqlx::query("DELETE FROM web_push_subscriptions WHERE session_hash=$1 OR endpoint_hash=$2")
            .bind(&session)
            .bind(&address)
            .execute(tx.connection())
            .await?
            .rows_affected();
    let enabled = !body.renew || hers > 0;
    if enabled {
        sqlx::query("INSERT INTO web_push_subscriptions(session_hash,user_id,endpoint_hash,subscription_cipher) VALUES($1,$2,$3,$4)")
            .bind(&session)
            .bind(tx.session.id)
            .bind(&address)
            .bind(subscription.sealed()?)
            .execute(tx.connection())
            .await?;
    }
    tx.commit().await?;
    Ok(Json(json!({"enabled":enabled})))
}

/// The message of switching on: it shows that the whole way works, or why not.
async fn probe(db: &Database, subscription: &Subscription, english: bool) -> Result<(), ApiError> {
    let vapid = Vapid::load(db).await?;
    let service = Gate::new(1)
        .service(subscription)
        .await
        .ok_or(UNREACHABLE)?;
    let message = json!({
        "title": crate::english::say(english, "Lumen: Mitteilungen sind eingeschaltet"),
        "tag": "lumen-on",
        "url": "/?app=settings&section=notifications",
        "always": true,
    });
    match vapid
        .send(subscription, &service, &message, 60, "lumen-on", 10)
        .await
    {
        Outcome::Accepted => Ok(()),
        Outcome::Gone | Outcome::Refused => Err(REFUSED),
        Outcome::Later => Err(UNREACHABLE),
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Off {
    #[serde(default)]
    all: bool,
    /// The address of the browser that asks: also a subscription of an earlier session of hers.
    endpoint: Option<String>,
}

pub(crate) async fn unregister(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, _slot) =
        crate::notes::input(&db, request, 4096, Some(Scope::Profile), "notifications").await?;
    let body: Off = serde_json::from_value(value).map_err(|_| invalid())?;
    let mut tx = db.begin(&headers, &Method::DELETE, Scope::Profile).await?;
    browser(&tx)?;
    // Row security keeps this to her own, also „all“.
    sqlx::query(
        "DELETE FROM web_push_subscriptions WHERE $1 OR session_hash=$2 OR endpoint_hash=$3",
    )
    .bind(body.all)
    .bind(session_hash(&headers)?)
    .bind(body.endpoint.as_deref().map(digest))
    .execute(tx.connection())
    .await?;
    tx.commit().await?;
    Ok(Json(json!({"enabled":false})))
}

#[cfg(test)]
mod tests;
