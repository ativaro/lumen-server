//! The LiveKit server this installation runs itself: sound, picture and screen of a meeting go through it. Lumen
//! knows its two addresses and one key pair, writes the access tokens it accepts, calls its room service and checks
//! the proof on what it reports back. These are LiveKit's own formats (JWT with HS256, Twirp with JSON); nothing of
//! its cloud or its agents is used.
//!
//! The operator's own server is named by all four of `LUMEN_LIVEKIT_URL` (what browsers connect to, `wss://…`),
//! `LUMEN_LIVEKIT_API` (how this server reaches it, `http://…:7880`), `LUMEN_LIVEKIT_KEY` and
//! `LUMEN_LIVEKIT_SECRET` (at least 32 characters, as LiveKit wants). With none of them the installation's own
//! service counts (`lumen-meet` in deploy/container/compose.yaml): Lumen makes its secret once
//! (`LUMEN_MEET_KEY_FILE`), browsers reach it under Lumen's own address, and there are meetings once the update
//! service has started it and noted its two ports (`LUMEN_MEET_NOTE`, updater/src/meetings.rs).

use crate::held::Watched as _;
use base64::{
    Engine,
    engine::general_purpose::{STANDARD, URL_SAFE_NO_PAD},
};
use ring::hmac;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::{io::Write, os::unix::fs::DirBuilderExt, path::Path, time::Duration};
use tokio::time::{Instant, timeout_at};
use uuid::Uuid;

/// A token only opens the door: LiveKit checks it when someone connects and renews it itself while they are in.
const OPENS: i64 = 600;
const HEAD: &str = r#"{"alg":"HS256","typ":"JWT"}"#;

pub(crate) struct LiveKit {
    pub(crate) url: String,
    api: String,
    key: String,
    secret: String,
    /// The ports for sound and picture of the installation's own service; unknown of the operator's.
    pub(crate) ports: Option<[u16; 2]>,
}

/// Why a room call did not happen.
#[derive(Debug)]
pub(crate) enum Missed {
    /// No such room, or nobody of that name in it.
    NotThere,
    /// LiveKit did not answer or refused.
    Unreachable,
}

pub(crate) fn load() -> Option<LiveKit> {
    let own = ["URL", "API", "KEY", "SECRET"].map(|name| {
        std::env::var(format!("LUMEN_LIVEKIT_{name}"))
            .ok()
            .filter(|value| !value.is_empty())
    });
    if own.iter().all(Option::is_none) {
        return bundled(
            Path::new(&std::env::var_os("LUMEN_MEET_KEY_FILE")?),
            Path::new(&std::env::var_os("LUMEN_MEET_NOTE")?),
            &std::env::var("LUMEN_ORIGIN").ok()?,
        );
    }
    let [url, api, key, secret] = own;
    let starts = |value: Option<String>, starts: [&str; 2]| {
        value.filter(|value| {
            starts
                .iter()
                .any(|start| value.len() > start.len() && value.starts_with(start))
        })
    };
    Some(LiveKit {
        url: starts(url, ["wss://", "ws://"])?,
        api: starts(api, ["https://", "http://"])?
            .trim_end_matches('/')
            .to_owned(),
        key: key?,
        secret: secret.filter(|secret| secret.len() >= 32)?,
        ports: None,
    })
}

/// The installation's own service: the key file is `name: secret`, as LiveKit reads it.
fn bundled(key: &Path, note: &Path, origin: &str) -> Option<LiveKit> {
    let note: Value = serde_json::from_slice(&std::fs::read(note).ok()?).ok()?;
    let port = |name: &str| {
        note[name]
            .as_u64()
            .and_then(|port| u16::try_from(port).ok())
            .filter(|port| *port > 0)
    };
    let ports = [port("tcp")?, port("udp")?];
    let text = std::fs::read_to_string(key).ok()?;
    let (name, secret) = text.trim_end().split_once(": ")?;
    let origin = origin.trim_end_matches('/');
    Some(LiveKit {
        url: origin
            .strip_prefix("https://")
            .map(|host| format!("wss://{host}"))
            .or_else(|| {
                origin
                    .strip_prefix("http://")
                    .map(|host| format!("ws://{host}"))
            })?,
        api: "http://lumen-meet:7880".to_owned(),
        key: name.to_owned(),
        secret: (secret.len() >= 32).then(|| secret.to_owned())?,
        ports: Some(ports),
    })
}

/// Makes the secret of the installation's own service once, before the first request; the service reads the
/// same file. It stays with the data: guest links are signed with it. Without it there are only no meetings.
pub fn prepare_at_start() {
    let Some(path) = std::env::var_os("LUMEN_MEET_KEY_FILE") else {
        return;
    };
    if let Err(error) = make_key(Path::new(&path)) {
        eprintln!(
            "lumen-backend warning: the key of the meeting service could not be made: {error}"
        );
    }
}

fn make_key(path: &Path) -> std::io::Result<()> {
    if path.symlink_metadata().is_ok() {
        return Ok(());
    }
    let folder = path.parent().ok_or(std::io::ErrorKind::InvalidInput)?;
    std::fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(folder)?;
    let mut bytes = [0u8; 32];
    ring::rand::SecureRandom::fill(&ring::rand::SystemRandom::new(), &mut bytes)
        .map_err(|_| std::io::ErrorKind::Other)?;
    let secret: String = bytes.iter().map(|byte| format!("{byte:02x}")).collect();
    // Only its owner may read it (LiveKit insists), and it appears whole or not at all.
    let mut file = tempfile::NamedTempFile::new_in(folder)?;
    writeln!(file, "lumen: {secret}")?;
    file.as_file().sync_all()?;
    match file.persist_noclobber(path) {
        Err(error) if error.error.kind() != std::io::ErrorKind::AlreadyExists => Err(error.error),
        _ => Ok(()),
    }
}

/// The room of a meeting; a room is never used by a second one.
pub(crate) fn room(meeting: Uuid) -> String {
    format!("lumen-{}", meeting.simple())
}

pub(crate) fn meeting_of(room: &str) -> Option<Uuid> {
    room.strip_prefix("lumen-")?.parse().ok()
}

/// Only rooms in use need a head count, regardless of how many meetings are scheduled.
/// Check against the room service each time, including from the separate update probe.
pub(crate) async fn conversations() -> Vec<Uuid> {
    let Some(live) = load() else { return vec![] };
    let deadline = Instant::now() + Duration::from_secs(5);
    let Some(answer) = live
        .list("ListRooms", json!({}), json!({"roomList": true}), deadline)
        .await
    else {
        return vec![];
    };
    let rooms = answer["rooms"]
        .as_array()
        .into_iter()
        .flatten()
        .filter_map(|room| room["name"].as_str())
        .map(|name| live.conversation(name, deadline));
    futures_util::future::join_all(rooms)
        .await
        .into_iter()
        .flatten()
        .collect()
}

fn now() -> i64 {
    jiff::Timestamp::now().as_second()
}

impl LiveKit {
    pub(crate) async fn for_request(
        mut self,
        db: &crate::access::Database,
        headers: &axum::http::HeaderMap,
    ) -> Result<Self, crate::api::ApiError> {
        if self.ports.is_some() {
            self.url = db.request_address(headers).await?.replacen("http", "ws", 1);
        }
        Ok(self)
    }

    fn mac(&self) -> hmac::Key {
        hmac::Key::new(hmac::HMAC_SHA256, self.secret.as_bytes())
    }

    fn sign(&self, claims: &Value) -> String {
        let signed = format!(
            "{}.{}",
            URL_SAFE_NO_PAD.encode(HEAD),
            URL_SAFE_NO_PAD.encode(claims.to_string())
        );
        let tag = hmac::sign(&self.mac(), signed.as_bytes());
        format!("{signed}.{}", URL_SAFE_NO_PAD.encode(tag))
    }

    fn token(&self, identity: &str, name: &str, video: Value) -> String {
        let now = now();
        self.sign(&json!({"iss": self.key, "sub": identity, "name": name, "nbf": now, "exp": now + OPENS, "video": video}))
    }

    /// What lets one person into one room: hear, see, speak, show and send small signals (raise a hand).
    pub(crate) fn pass(&self, meeting: Uuid, identity: &str, name: &str) -> String {
        self.token(
            identity,
            name,
            json!({"room": room(meeting), "roomJoin": true, "canPublish": true, "canSubscribe": true, "canPublishData": true}),
        )
    }

    // Another first line than a guest link, so neither passes for the other.
    fn speak_text(meeting: Uuid, who: &str) -> String {
        format!("lumen-speak\n{meeting}\n{who}")
    }

    /// What lets whoever was let into a meeting hand in what they say there: their identity and name, signed.
    pub(crate) fn speak_ticket(&self, meeting: Uuid, identity: &str, name: &str) -> String {
        let who = URL_SAFE_NO_PAD.encode(json!([identity, name]).to_string());
        let tag = hmac::sign(&self.mac(), Self::speak_text(meeting, &who).as_bytes());
        format!("{who}.{}", URL_SAFE_NO_PAD.encode(tag))
    }

    /// Identity and name of a ticket for this meeting.
    pub(crate) fn speaker(&self, ticket: &str, meeting: Uuid) -> Option<(String, String)> {
        let (who, tag) = ticket.split_once('.')?;
        let tag = URL_SAFE_NO_PAD.decode(tag).ok()?;
        hmac::verify(&self.mac(), Self::speak_text(meeting, who).as_bytes(), &tag).ok()?;
        serde_json::from_slice(&URL_SAFE_NO_PAD.decode(who).ok()?).ok()
    }

    // A first line of its own again: neither a link nor a ticket passes for a receipt.
    fn taken_text(meeting: Uuid, identity: &str, what: &str) -> String {
        format!("lumen-taken\n{meeting}\n{identity}\n{what}")
    }

    /// The server's word that it took a sentence: when it was said and which sound it was (`mark`). The page keeps it
    /// with the sound until the line stands, so that a server that has started anew still knows the sentence.
    pub(crate) fn receipt(&self, meeting: Uuid, identity: &str, said: i64, sound: &str) -> String {
        let what = format!("{said}.{sound}");
        let text = Self::taken_text(meeting, identity, &what);
        let tag = hmac::sign(&self.mac(), text.as_bytes());
        format!("{what}.{}", URL_SAFE_NO_PAD.encode(tag))
    }

    /// When the sentence of a receipt was said, and the mark of its sound.
    pub(crate) fn receipted(
        &self,
        receipt: &str,
        meeting: Uuid,
        identity: &str,
    ) -> Option<(i64, String)> {
        let (what, tag) = receipt.rsplit_once('.')?;
        let tag = URL_SAFE_NO_PAD.decode(tag).ok()?;
        let text = Self::taken_text(meeting, identity, what);
        hmac::verify(&self.mac(), text.as_bytes(), &tag).ok()?;
        let (said, sound) = what.split_once('.')?;
        Some((said.parse().ok()?, sound.to_owned()))
    }

    /// A call of LiveKit's room service for the room of one meeting.
    pub(crate) async fn call(
        &self,
        method: &str,
        meeting: Uuid,
        mut body: Value,
    ) -> Result<(), Missed> {
        let room = room(meeting);
        // DeleteRoom asks for the right to create rooms, the others for the right to run this one.
        body["room"] = json!(room);
        self.request(
            method,
            body,
            json!({"room": room, "roomAdmin": true, "roomCreate": true}),
        )
        .await
        .map(|_| ())
    }

    async fn request(
        &self,
        method: &str,
        body: Value,
        grant: Value,
    ) -> Result<reqwest::Response, Missed> {
        let token = self.token("lumen", "", grant);
        let answer = reqwest::Client::builder()
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .timeout(Duration::from_secs(5))
            .build()
            .map_err(|_| Missed::Unreachable)?
            .post(format!("{}/twirp/livekit.RoomService/{method}", self.api))
            .bearer_auth(token)
            .header("content-type", "application/json")
            .body(body.to_string())
            .watched()
            .send()
            .await
            .map_err(|_| Missed::Unreachable)?;
        match answer.status().as_u16() {
            200 => Ok(answer),
            404 => Err(Missed::NotThere),
            status => {
                eprintln!("lumen-backend warning: LiveKit answered {method} with {status}");
                Err(Missed::Unreachable)
            }
        }
    }

    // The room list and all rosters share one deadline. A failed roster never
    // discards the answers for other rooms or holds a repair update indefinitely.
    async fn list(
        &self,
        method: &str,
        body: Value,
        grant: Value,
        deadline: Instant,
    ) -> Option<Value> {
        for left in (1..=3).rev() {
            let now = Instant::now();
            if now >= deadline {
                break;
            }
            let attempt = self.list_once(method, body.clone(), grant.clone());
            match timeout_at(now + (deadline - now) / left, attempt).await {
                Ok(Ok(answer)) => return Some(answer),
                Ok(Err(Missed::NotThere)) => return None,
                _ => (),
            }
        }
        eprintln!("lumen-backend warning: could not check active meetings ({method})");
        None
    }

    async fn list_once(&self, method: &str, body: Value, grant: Value) -> Result<Value, Missed> {
        let answer = self.request(method, body, grant).await?;
        let bytes = answer.bytes().await.map_err(|_| Missed::Unreachable)?;
        serde_json::from_slice(&bytes).map_err(|_| Missed::Unreachable)
    }

    /// Who is in a meeting's room now, coming in too; nobody where LiveKit does not say within two seconds.
    pub(crate) async fn present(&self, meeting: Uuid) -> Vec<String> {
        let room = room(meeting);
        let answer = self
            .list(
                "ListParticipants",
                json!({"room": room}),
                json!({"room": room, "roomAdmin": true}),
                Instant::now() + Duration::from_secs(2),
            )
            .await;
        let people = answer
            .as_ref()
            .and_then(|answer| answer["participants"].as_array());
        people
            .into_iter()
            .flatten()
            .filter_map(|person| person["identity"].as_str().map(str::to_owned))
            .collect()
    }

    /// A pass, an open window or even a participant still joining is not a conversation.
    async fn conversation(&self, room: &str, deadline: Instant) -> Option<Uuid> {
        let meeting = meeting_of(room)?;
        let answer = self
            .list(
                "ListParticipants",
                json!({"room": room}),
                json!({"room": room, "roomAdmin": true}),
                deadline,
            )
            .await?;
        let mut people = answer["participants"]
            .as_array()?
            .iter()
            .filter_map(|person| {
                if person["state"] != "ACTIVE" && person["state"] != 2 {
                    return None;
                }
                let id = person["identity"].as_str()?;
                Uuid::parse_str(id.strip_prefix("guest:").unwrap_or(id)).ok()?;
                Some(id)
            });
        let first = people.next()?;
        people.any(|id| id != first).then_some(meeting)
    }

    /// The claims of a token signed with this key pair, run out or not; nothing for any other text.
    fn claims(&self, token: &str) -> Option<Value> {
        let (signed, tag) = token.rsplit_once('.')?;
        let tag = URL_SAFE_NO_PAD.decode(tag).ok()?;
        hmac::verify(&self.mac(), signed.as_bytes(), &tag).ok()?;
        let claims = URL_SAFE_NO_PAD.decode(signed.split_once('.')?.1).ok()?;
        serde_json::from_slice(&claims).ok()
    }

    /// The guests (`guest:…`) whose pass for a room stands anywhere in `asked`, a request's address and
    /// `Authorization`: whatever LiveKit would read it from.
    pub(crate) fn guests_in(&self, asked: &str) -> Vec<Uuid> {
        asked
            .split(|c: char| !(c.is_ascii_alphanumeric() || matches!(c, '-' | '_' | '.')))
            .filter_map(|word| {
                self.claims(word)?["sub"]
                    .as_str()?
                    .strip_prefix("guest:")?
                    .parse()
                    .ok()
            })
            .collect()
    }

    /// Whether `body` is what LiveKit sent: its `Authorization` is a token of this key pair that names the body's hash.
    pub(crate) fn proven(&self, authorization: &str, body: &[u8]) -> bool {
        self.claims(authorization).is_some_and(|claims| {
            claims["iss"] == self.key.as_str()
                && claims["exp"].as_i64().is_some_and(|end| end > now())
                && claims["sha256"] == STANDARD.encode(Sha256::digest(body))
        })
    }

    // The line break keeps this apart from what is signed in a token, which never holds one.
    fn guest_text(meeting: Uuid, link: i32) -> String {
        format!("lumen-guest\n{meeting}\n{link}")
    }

    /// The part of a guest link that opens the meeting: its id and a proof nobody can make without the secret. A new
    /// link number makes every earlier one worthless.
    pub(crate) fn guest_key(&self, meeting: Uuid, link: i32) -> String {
        let tag = hmac::sign(&self.mac(), Self::guest_text(meeting, link).as_bytes());
        format!("{}.{}", meeting.simple(), URL_SAFE_NO_PAD.encode(tag))
    }

    pub(crate) fn guest_key_fits(&self, key: &str, meeting: Uuid, link: i32) -> bool {
        key.split_once('.')
            .and_then(|(_, tag)| URL_SAFE_NO_PAD.decode(tag).ok())
            .is_some_and(|tag| {
                hmac::verify(
                    &self.mac(),
                    Self::guest_text(meeting, link).as_bytes(),
                    &tag,
                )
                .is_ok()
            })
    }
}

/// What tells one recording of speech from another, for its receipt.
pub(crate) fn mark(sound: &[u8]) -> String {
    URL_SAFE_NO_PAD.encode(Sha256::digest(sound))
}

/// Which meeting a guest link claims to open; only `guest_key_fits` says whether it does.
pub(crate) fn claimed(key: &str) -> Option<Uuid> {
    key.split_once('.')?.0.parse().ok()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn livekit() -> LiveKit {
        LiveKit {
            url: "ws://localhost".into(),
            api: "http://localhost".into(),
            key: "key".into(),
            secret: "a-secret-of-at-least-thirty-two-characters".into(),
            ports: None,
        }
    }

    #[test]
    fn the_bundled_service_needs_no_setting_only_its_key_and_the_note_of_its_ports() {
        use std::os::unix::fs::PermissionsExt;
        let folder = tempfile::tempdir().unwrap();
        let key = folder.path().join("meetings/key");
        let note = folder.path().join("meetings.json");
        let load = || bundled(&key, &note, "https://lumen.example:8443");
        make_key(&key).unwrap();
        let first = std::fs::read_to_string(&key).unwrap();
        // The service refuses a key file that others may read, and it stays what it was.
        assert_eq!(key.metadata().unwrap().permissions().mode() & 0o777, 0o600);
        make_key(&key).unwrap();
        assert_eq!(std::fs::read_to_string(&key).unwrap(), first);
        // Nothing runs before the update service has noted it.
        assert!(load().is_none());
        std::fs::write(&note, r#"{"tcp":7891,"udp":7892,"address":"192.0.2.7"}"#).unwrap();
        let live = load().unwrap();
        assert_eq!(live.url, "wss://lumen.example:8443");
        assert_eq!(live.api, "http://lumen-meet:7880");
        assert_eq!(live.ports, Some([7891, 7892]));
        assert_eq!(format!("{}: {}\n", live.key, live.secret), first);
        assert!(live.secret.len() >= 32);
        assert_eq!(
            bundled(&key, &note, "http://localhost:18080").unwrap().url,
            "ws://localhost:18080"
        );
        std::fs::write(&note, r#"{"tcp":0,"udp":70000}"#).unwrap();
        assert!(load().is_none());
    }

    #[test]
    fn a_guest_link_opens_its_meeting_and_no_other_link_number() {
        let live = livekit();
        let [one, two] = [1, 2].map(Uuid::from_u128);
        let key = live.guest_key(one, 1);
        assert_eq!(claimed(&key), Some(one));
        assert!(live.guest_key_fits(&key, one, 1));
        assert!(!live.guest_key_fits(&key, one, 2) && !live.guest_key_fits(&key, two, 1));
        // The proof of one meeting under another meeting's id.
        let moved = format!("{}.{}", two.simple(), key.split_once('.').unwrap().1);
        assert!(!live.guest_key_fits(&moved, two, 1));
        for no in ["", ".", "abc", "abc.def", &one.simple().to_string()] {
            assert!(!live.guest_key_fits(no, one, 1), "{no}");
        }
    }

    #[test]
    fn a_ticket_says_who_speaks_in_its_meeting_and_nowhere_else() {
        let live = livekit();
        let [one, two] = [1, 2].map(Uuid::from_u128);
        let ticket = live.speak_ticket(one, "guest:1", "Jonas");
        assert_eq!(
            live.speaker(&ticket, one),
            Some(("guest:1".into(), "Jonas".into()))
        );
        assert_eq!(live.speaker(&ticket, two), None);
        // Another name under the same proof.
        let other = live.speak_ticket(one, "guest:1", "Anna");
        let forged = format!(
            "{}.{}",
            other.split_once('.').unwrap().0,
            ticket.split_once('.').unwrap().1
        );
        assert_eq!(live.speaker(&forged, one), None);
        assert_eq!(live.speaker(&live.guest_key(one, 1), one), None);
    }

    #[test]
    fn a_receipt_holds_for_its_speaker_its_meeting_and_its_time() {
        let live = livekit();
        let [one, two] = [1, 2].map(Uuid::from_u128);
        let receipt = live.receipt(one, "guest:1", 1234, &mark(b"sound"));
        assert_eq!(
            live.receipted(&receipt, one, "guest:1"),
            Some((1234, mark(b"sound")))
        );
        assert_eq!(live.receipted(&receipt, two, "guest:1"), None);
        assert_eq!(live.receipted(&receipt, one, "guest:2"), None);
        assert_eq!(
            live.receipted(&receipt.replacen("1234", "1235", 1), one, "guest:1"),
            None
        );
        // A ticket is no receipt.
        let ticket = live.speak_ticket(one, "guest:1", "Jonas");
        assert_eq!(live.receipted(&ticket, one, "guest:1"), None);
    }

    #[test]
    fn only_a_report_of_this_key_pair_about_exactly_this_body_counts() {
        let live = livekit();
        let body = br#"{"event":"room_finished"}"#;
        let claims = |iss: &str, exp: i64, body: &[u8]| json!({"iss": iss, "exp": exp, "sha256": STANDARD.encode(Sha256::digest(body))});
        let good = live.sign(&claims("key", now() + 60, body));
        assert!(live.proven(&good, body));
        assert!(!live.proven(&good, b"{}"));
        assert!(!live.proven(&live.sign(&claims("other", now() + 60, body)), body));
        assert!(!live.proven(&live.sign(&claims("key", now() - 1, body)), body));
        let other = LiveKit {
            secret: "another-secret-of-at-least-thirty-two-chars".into(),
            ..livekit()
        };
        assert!(!live.proven(&other.sign(&claims("key", now() + 60, body)), body));
        assert!(!live.proven("", body) && !live.proven("a.b.c", body));
    }
}
