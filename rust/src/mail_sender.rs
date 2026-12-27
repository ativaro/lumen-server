//! Whether the sender of a mail is checked: Lumen verifies the DKIM signature (RFC 6376, RFC 8463) of the
//! original it fetched itself and asks the DNS itself. An `Authentication-Results` line is never read: anyone can
//! write one. No original, no fitting signature, a silent DNS or an error means „nicht geprüft“, never „geprüft“.
//!
//! Two statements. `sender`: the From address comes from a signature of its own domain. `whole` asks more, and only
//! acting on a mail without asking needs it: every header Lumen passes on is signed, a line about its parts stands
//! once and names no file unless signed, the signed To or Cc names this mailbox, and it is neither an automatic answer nor mail of a list (both sign text somebody else wrote).

use crate::{
    access::Database,
    api::ApiError,
    mail_folders::{Principal, Read},
};
use axum::{
    Json,
    extract::{Path, State},
    http::HeaderMap,
};
use base64::Engine;
use futures_util::future::join_all;
use mail_parser::MessageParser;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use sqlx::types::Json as SqlJson;
use std::{
    collections::{HashMap, HashSet},
    net::SocketAddr,
    time::Duration,
};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    net::TcpStream,
};
use uuid::Uuid;

/// The key in a call's `source_revisions` naming the senders of checked mails that make up all it delivered.
pub(crate) const MARK: &str = "mail:checked";

/// The headers Lumen passes on to a reader (`mail_headers`, without the three message identities).
const PASSED: [&str; 6] = ["from", "subject", "date", "to", "cc", "reply-to"];

/// One header field as it stands in the mail: `Name: value` with its folding, without the last line end.
struct Field<'a> {
    name: String,
    raw: &'a str,
}

struct Signature<'a> {
    field: &'a str,
    tags: HashMap<String, String>,
    /// Where the public key stands.
    record: String,
}

/// The header fields and the body. `None` for anything a second reader could take apart differently.
fn split(raw: &[u8]) -> Option<(Vec<Field<'_>>, &[u8])> {
    let end = raw.windows(4).position(|four| four == b"\r\n\r\n")?;
    let (head, body) = (std::str::from_utf8(&raw[..end]).ok()?, &raw[end + 4..]);
    let mut fields: Vec<(usize, usize)> = Vec::new();
    let mut at = 0;
    for line in head.split("\r\n") {
        if line.contains(['\r', '\n', '\0']) {
            return None;
        }
        if line.starts_with([' ', '\t']) {
            fields.last_mut()?.1 = at + line.len();
        } else {
            fields.push((at, at + line.len()));
        }
        at += line.len() + 2;
    }
    let fields = fields
        .into_iter()
        .map(|(from, to)| {
            let raw = &head[from..to];
            let name = raw.split_once(':')?.0.trim_end_matches([' ', '\t']);
            (!name.is_empty() && name.bytes().all(|b| (33..127).contains(&b))).then(|| Field {
                name: name.to_ascii_lowercase(),
                raw,
            })
        })
        .collect::<Option<Vec<_>>>()?;
    Some((fields, body))
}

/// A tag list `a=b; c=d`, each tag once.
fn tags(value: &str) -> Option<HashMap<String, String>> {
    let mut found = HashMap::new();
    for part in value.split(';') {
        if part.trim().is_empty() {
            continue;
        }
        let (name, value) = part.split_once('=')?;
        if found
            .insert(name.trim().to_owned(), value.trim().to_owned())
            .is_some()
        {
            return None;
        }
    }
    Some(found)
}

fn base64(value: &str) -> Option<Vec<u8>> {
    let packed: String = value.chars().filter(|c| !c.is_ascii_whitespace()).collect();
    base64::engine::general_purpose::STANDARD
        .decode(packed)
        .ok()
}

/// A domain or selector as it may stand in a DNS question.
fn labels(name: &str) -> bool {
    name.len() <= 253
        && name.split('.').all(|label| {
            (1..=63).contains(&label.len())
                && label
                    .bytes()
                    .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
        })
}

/// Runs of spaces and tabs become one space.
fn squeezed(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for c in text.chars() {
        let c = if c == '\t' { ' ' } else { c };
        if c != ' ' || !out.ends_with(' ') {
            out.push(c);
        }
    }
    out
}

/// A header field in the form the signature was made over (`relaxed` or `simple`), without its line end.
fn header(raw: &str, relaxed: bool) -> String {
    if !relaxed {
        return raw.to_owned();
    }
    let (name, value) = raw.split_once(':').unwrap_or((raw, ""));
    format!(
        "{}:{}",
        name.trim_end_matches([' ', '\t']).to_ascii_lowercase(),
        squeezed(&value.replace("\r\n", "")).trim_matches(' ')
    )
}

/// SHA-256 of the body in its canonical form.
fn body_hash(body: &[u8], relaxed: bool) -> Vec<u8> {
    let mut hash = Sha256::new();
    // Empty lines are held back: at the end of the body they are not part of it.
    let (mut empty, mut any) = (0usize, false);
    let mut rest = body;
    while !rest.is_empty() {
        let (line, after) = match rest.windows(2).position(|two| two == b"\r\n") {
            Some(end) => (&rest[..end], &rest[end + 2..]),
            None => (rest, &rest[rest.len()..]),
        };
        rest = after;
        let squeezed;
        let line = if relaxed {
            let mut out: Vec<u8> = Vec::with_capacity(line.len());
            for &byte in line {
                let byte = if byte == b'\t' { b' ' } else { byte };
                if byte != b' ' || out.last() != Some(&b' ') {
                    out.push(byte);
                }
            }
            if out.last() == Some(&b' ') {
                out.pop();
            }
            squeezed = out;
            &squeezed[..]
        } else {
            line
        };
        if line.is_empty() {
            empty += 1;
            continue;
        }
        for _ in 0..empty {
            hash.update(b"\r\n");
        }
        (empty, any) = (0, true);
        hash.update(line);
        hash.update(b"\r\n");
    }
    if !any && !relaxed {
        hash.update(b"\r\n");
    }
    hash.finalize().to_vec()
}

/// Whether a signature of `domain` speaks for the sender's domain: itself or a parent of it. There is no list of
/// public suffixes here, so a signature of a subdomain does not speak for the domain above it.
fn aligned(sender: &str, domain: &str) -> bool {
    domain.contains('.')
        && (sender == domain
            || sender
                .strip_suffix(domain)
                .is_some_and(|before| before.ends_with('.')))
}

/// The signatures that could make this sender checked, at most five.
fn signatures<'a>(fields: &[Field<'a>], sender: &str, arrived: i64) -> Vec<Signature<'a>> {
    let from = sender.rsplit_once('@').map_or("", |(_, domain)| domain);
    fields
        .iter()
        .filter(|field| field.name == "dkim-signature")
        .filter_map(|field| {
            let tags = tags(&field.raw.split_once(':')?.1.replace("\r\n", ""))?;
            let tag = |name: &str| tags.get(name).map(String::as_str);
            let domain = tag("d")?.to_ascii_lowercase();
            let selector = tag("s")?;
            let signed: Vec<String> = tag("h")?
                .split(':')
                .map(|name| name.trim().to_ascii_lowercase())
                .collect();
            // From is signed, and Subject and Date where the mail has them.
            let covered = ["from", "subject", "date"].iter().all(|name| {
                !fields.iter().any(|field| field.name == *name)
                    || signed.iter().any(|signed| signed == name)
            });
            let identity = tag("i").is_none_or(|identity| {
                identity.rsplit_once('@').is_some_and(|(_, at)| {
                    at.eq_ignore_ascii_case(&domain) || aligned(&at.to_ascii_lowercase(), &domain)
                })
            });
            // It had not expired when the mail arrived; an old mail sent in again later has.
            let lasting = tag("x").is_none_or(|x| x.parse::<i64>().is_ok_and(|x| x >= arrived));
            let sound = tag("v") == Some("1")
                && matches!(tag("a"), Some("rsa-sha256" | "ed25519-sha256"))
                // A signature over only the beginning of the body leaves room for more text.
                && tag("l").is_none()
                && covered
                && identity
                && lasting
                && aligned(from, &domain)
                && labels(&domain)
                && labels(selector);
            let record = format!("{selector}._domainkey.{domain}");
            sound.then_some(Signature {
                field: field.raw,
                record,
                tags,
            })
        })
        .take(5)
        .collect()
}

/// One DER value: its tag, its contents and what follows.
fn der(input: &[u8]) -> Option<(u8, &[u8], &[u8])> {
    let (&tag, rest) = input.split_first()?;
    let (&first, rest) = rest.split_first()?;
    let (length, rest) = if first < 128 {
        (usize::from(first), rest)
    } else {
        let count = usize::from(first & 127);
        if !(1..=2).contains(&count) || rest.len() < count {
            return None;
        }
        let length = rest[..count]
            .iter()
            .fold(0, |sum, byte| sum * 256 + usize::from(*byte));
        (length, &rest[count..])
    };
    (rest.len() >= length).then(|| (tag, &rest[..length], &rest[length..]))
}

/// The RSA key inside a `p=`: published as SubjectPublicKeyInfo, seldom as the bare key.
fn rsa_key(published: &[u8]) -> Option<&[u8]> {
    let (0x30, inside, _) = der(published)? else {
        return None;
    };
    match der(inside)? {
        (0x02, ..) => Some(published),
        (0x30, _, rest) => match der(rest)? {
            (0x03, bits, _) => bits.strip_prefix(&[0]),
            _ => None,
        },
        _ => None,
    }
}

/// Whether the signature holds for this mail with the key this record publishes.
fn holds(fields: &[Field<'_>], body: &[u8], signature: &Signature<'_>, record: &str) -> bool {
    let tag = |name: &str| signature.tags.get(name).map(String::as_str);
    let Some(key) = tags(record) else {
        return false;
    };
    let algorithm = tag("a").unwrap_or_default();
    let kind = key.get("k").map_or("rsa", String::as_str);
    let listed = |name: &str, wanted: &[&str]| {
        key.get(name)
            .is_none_or(|value| value.split(':').any(|item| wanted.contains(&item.trim())))
    };
    let flags: Vec<&str> = key
        .get("t")
        .map_or(vec![], |value| value.split(':').map(str::trim).collect());
    if key.get("v").is_some_and(|v| v != "DKIM1")
        || !algorithm.starts_with(kind)
        || !listed("h", &["sha256"])
        || !listed("s", &["*", "email"])
        // Testing: to be treated as if there were no signature.
        || flags.contains(&"y")
        // Strict: the identity is of the signing domain itself.
        || flags.contains(&"s")
            && tag("i").is_some_and(|i| {
                !i.rsplit_once('@').is_some_and(|(_, at)| Some(at.to_ascii_lowercase()) == tag("d").map(str::to_ascii_lowercase))
            })
    {
        return false;
    }
    let (Some(published), Some(signed_body), Some(signed)) = (
        key.get("p").and_then(|p| base64(p)),
        tag("bh").and_then(base64),
        tag("b").and_then(base64),
    ) else {
        return false;
    };
    let (head, rest) = tag("c").map_or(("simple", "simple"), |c| {
        c.split_once('/').unwrap_or((c, "simple"))
    });
    let known = |form: &str| matches!(form, "simple" | "relaxed");
    if !known(head) || !known(rest) || body_hash(body, rest == "relaxed") != signed_body {
        return false;
    }
    // The signed fields, each name taken from the bottom of the header upwards, then the signature without `b=`.
    let relaxed = head == "relaxed";
    let mut used = HashMap::<String, usize>::new();
    let mut data = String::new();
    for name in tag("h").unwrap_or_default().split(':') {
        let name = name.trim().to_ascii_lowercase();
        let taken = used.entry(name.clone()).or_default();
        if let Some(field) = fields
            .iter()
            .rev()
            .filter(|field| field.name == name)
            .nth(*taken)
        {
            data.push_str(&header(field.raw, relaxed));
            data.push_str("\r\n");
        }
        *taken += 1;
    }
    let Some((name, value)) = signature.field.split_once(':') else {
        return false;
    };
    let without = value
        .split(';')
        .map(|part| match part.split_once('=') {
            Some((tag, _)) if tag.trim() == "b" => &part[..=tag.len()],
            _ => part,
        })
        .collect::<Vec<_>>()
        .join(";");
    data.push_str(&header(&format!("{name}:{without}"), relaxed));
    use ring::signature::{
        ED25519, RSA_PKCS1_1024_8192_SHA256_FOR_LEGACY_USE_ONLY, UnparsedPublicKey,
    };
    match algorithm {
        "rsa-sha256" => rsa_key(&published).is_some_and(|key| {
            UnparsedPublicKey::new(&RSA_PKCS1_1024_8192_SHA256_FOR_LEGACY_USE_ONLY, key)
                .verify(data.as_bytes(), &signed)
                .is_ok()
        }),
        "ed25519-sha256" => UnparsedPublicKey::new(&ED25519, &published)
            .verify(&Sha256::digest(data.as_bytes()), &signed)
            .is_ok(),
        _ => false,
    }
}

/// The one address of the one From line, lower-cased.
fn sender(fields: &[Field<'_>], message: &mail_parser::Message<'_>) -> Option<String> {
    let lines = |name: &str| fields.iter().filter(|field| field.name == name).count();
    if lines("from") != 1 || lines("subject") > 1 || lines("date") > 1 {
        return None;
    }
    let from = message.from().filter(|from| !from.has_groups())?;
    let mut all = from.mailboxes();
    let (one, None) = (all.next()?, all.next()) else {
        return None;
    };
    let address = one.address()?.to_ascii_lowercase();
    crate::inbox_identity::address(&address).ok()?;
    Some(address)
}

/// What `whole` asks of a mail whose sender this signature vouches for.
fn whole(
    fields: &[Field<'_>],
    message: &mail_parser::Message<'_>,
    signature: &Signature<'_>,
    own: &[String],
) -> bool {
    let signed = signature
        .tags
        .get("h")
        .map(String::as_str)
        .unwrap_or_default();
    let signs = |name: &str| {
        signed
            .split(':')
            .any(|signed| signed.trim().eq_ignore_ascii_case(name))
    };
    let covered = PASSED.iter().all(|name| {
        let lines = fields.iter().filter(|field| field.name == *name).count();
        lines == 0 || lines == 1 && signs(name)
    });
    // The lines that say how the body is read and what its parts are called: not every sender signs them, so one can
    // be added or swapped on the way. Each stands once, and an unsigned one names no file.
    let parts = [
        "content-type",
        "content-transfer-encoding",
        "content-disposition",
    ]
    .iter()
    .all(|name| {
        let mut lines = fields.iter().filter(|field| field.name == *name);
        match (lines.next(), lines.next()) {
            (None, _) => true,
            (Some(line), None) => signs(name) || !line.raw.to_ascii_lowercase().contains("name"),
            _ => false,
        }
    });
    let automatic = fields.iter().any(|field| {
        field.name == "list-id"
            || field.name == "auto-submitted"
                && !field
                    .raw
                    .split_once(':')
                    .is_some_and(|(_, value)| value.trim().eq_ignore_ascii_case("no"))
    });
    let written_here = [message.to(), message.cc()]
        .into_iter()
        .flatten()
        .flat_map(|list| list.mailboxes())
        .filter_map(|one| one.address())
        .any(|address| own.iter().any(|mine| mine.eq_ignore_ascii_case(address)));
    covered && parts && !automatic && written_here
}

/// The verdict with the key records already looked up (`None`: the DNS did not say).
fn judge(
    raw: &[u8],
    arrived: i64,
    own: &[String],
    records: &HashMap<String, Option<Vec<String>>>,
) -> Value {
    let unchecked = json!({"sender":null});
    let Some((fields, body)) = split(raw) else {
        return unchecked;
    };
    let head = &raw[..raw.len() - body.len()];
    let Some(message) = MessageParser::new().parse_headers(head) else {
        return unchecked;
    };
    let Some(sender) = sender(&fields, &message) else {
        return unchecked;
    };
    let (mut checked, mut silent) = (false, false);
    for signature in signatures(&fields, &sender, arrived) {
        match records.get(&signature.record) {
            Some(Some(texts)) => {
                if texts
                    .iter()
                    .any(|record| holds(&fields, body, &signature, record))
                {
                    checked = true;
                    if whole(&fields, &message, &signature, own) {
                        return json!({"sender":sender,"whole":true});
                    }
                }
            }
            _ => silent = true,
        }
    }
    match (checked, silent) {
        (true, _) => json!({"sender":sender,"whole":false}),
        // Nothing can be said; it is asked again next time.
        (false, true) => Value::Null,
        (false, false) => unchecked,
    }
}

/// `{"sender":address,"whole":bool}`, `{"sender":null}` where it is not checked, or `null` while the DNS is silent.
/// `arrived`: when the mailbox got the mail; `own`: its addresses.
pub(crate) async fn check(raw: &[u8], arrived: Option<i64>, own: &[String]) -> Value {
    let arrived = arrived.unwrap_or_else(|| jiff::Timestamp::now().as_second());
    let mut names = HashSet::new();
    if let Some((fields, body)) = split(raw)
        && let Some(message) = MessageParser::new().parse_headers(&raw[..raw.len() - body.len()])
        && let Some(sender) = sender(&fields, &message)
    {
        names.extend(
            signatures(&fields, &sender, arrived)
                .into_iter()
                .map(|signature| signature.record),
        );
    }
    // Asked at once: names whose server never answers cost one wait, not one each.
    let records = join_all(names.into_iter().map(|name| async move {
        let found = tokio::time::timeout(Duration::from_secs(5), texts(&name))
            .await
            .ok()
            .flatten();
        (name, found)
    }))
    .await
    .into_iter()
    .collect();
    judge(raw, arrived, own, &records)
}

/// What is known about the sender of the mail with this reference: what `check` says, with `"provider":true`
/// where no original exists. `None` while nothing can be said (the mailbox is busy, the DNS is silent).
pub(crate) async fn of(
    db: &Database,
    principal: Principal<'_>,
    id: Uuid,
) -> Result<Option<Value>, ApiError> {
    let tx = principal.begin(db).await?;
    let (mut tx, id) = crate::mail_google::successor(db, principal, tx, id).await?;
    let row = crate::inbox_messages::reference(&mut tx, id, false).await?;
    tx.commit().await?;
    if row["sender_check"].is_object() {
        return Ok(Some(row["sender_check"].clone()));
    }
    let (account, page) = crate::inbox_messages::page(&row)?;
    let (mut tx, _, found) =
        crate::mail_folders::request_as(db, principal, account, Read::Original(page)).await?;
    // A mail does not change: what was found once stands, also after the key left the DNS.
    if found.is_object() && found.get("provider").is_none() {
        sqlx::query("UPDATE inbox_message_states SET sender_check=$2 WHERE id=$1")
            .bind(id)
            .bind(SqlJson(&found))
            .execute(tx.connection())
            .await?;
    }
    tx.commit().await?;
    Ok((!found.is_null()).then_some(found))
}

/// `GET /api/inbox/messages/{id}/sender`: the quiet line under an opened mail. Empty while nothing can be said.
pub(crate) async fn read(
    State(db): State<Database>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    Ok(Json(
        of(&db, Principal::Inbox(&headers), id)
            .await?
            .unwrap_or_else(|| json!({})),
    ))
}

/// The name server this machine asks.
fn resolver() -> Option<SocketAddr> {
    #[cfg(debug_assertions)]
    if let Some(test) = std::env::var_os("LUMEN_TEST_DNS") {
        return test.to_str()?.parse().ok();
    }
    std::fs::read_to_string("/etc/resolv.conf")
        .ok()?
        .lines()
        .filter_map(|line| line.strip_prefix("nameserver"))
        .find_map(|rest| rest.trim().parse::<std::net::IpAddr>().ok())
        .map(|address| SocketAddr::new(address, 53))
}

/// The TXT records of a name, asked over TCP so that a long key arrives whole. `Some` with none: the name has no
/// such record. `None`: the DNS did not say.
async fn texts(name: &str) -> Option<Vec<String>> {
    use ring::rand::SecureRandom;
    let mut id = [0u8; 2];
    ring::rand::SystemRandom::new().fill(&mut id).ok()?;
    let mut question = Vec::new();
    for label in name.split('.') {
        question.push(u8::try_from(label.len()).ok()?);
        question.extend_from_slice(label.as_bytes());
    }
    question.extend_from_slice(&[0, 0, 16, 0, 1]);
    let mut query = vec![id[0], id[1], 1, 0, 0, 1, 0, 0, 0, 0, 0, 0];
    query.extend_from_slice(&question);
    let mut stream = TcpStream::connect(resolver()?).await.ok()?;
    let mut framed = u16::try_from(query.len()).ok()?.to_be_bytes().to_vec();
    framed.extend(query);
    stream.write_all(&framed).await.ok()?;
    let length = stream.read_u16().await.ok()?;
    let mut answer = vec![0; usize::from(length)];
    stream.read_exact(&mut answer).await.ok()?;
    records(&answer, id, &question)
}

/// The TXT records in a DNS answer to this question.
fn records(answer: &[u8], id: [u8; 2], question: &[u8]) -> Option<Vec<String>> {
    let number = |at: usize| Some(u16::from_be_bytes([*answer.get(at)?, *answer.get(at + 1)?]));
    let asked = answer.get(12..12 + question.len())?;
    if answer.get(..2)? != id
        || answer.get(2)? & 0x80 == 0
        || number(4)? != 1
        || !asked.eq_ignore_ascii_case(question)
    {
        return None;
    }
    match answer.get(3)? & 0x0f {
        0 => {}
        3 => return Some(vec![]),
        _ => return None,
    }
    let mut at = 12 + question.len();
    let mut found = Vec::new();
    for _ in 0..number(6)? {
        // The name of the record: labels, ended by zero or by a pointer.
        loop {
            let length = *answer.get(at)?;
            if length & 0xc0 == 0xc0 {
                at += 2;
                break;
            }
            at += 1 + usize::from(length);
            if length == 0 {
                break;
            }
        }
        let (kind, length) = (number(at)?, usize::from(number(at + 8)?));
        let mut data = answer.get(at + 10..at + 10 + length)?;
        at += 10 + length;
        if kind != 16 {
            continue;
        }
        let mut text = Vec::new();
        while let Some((&size, rest)) = data.split_first() {
            text.extend_from_slice(rest.get(..usize::from(size))?);
            data = &rest[usize::from(size)..];
        }
        found.push(String::from_utf8_lossy(&text).into_owned());
    }
    Some(found)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// The example message and keys of RFC 8463, appendix A: signed by others than this code.
    const RFC: &str = "DKIM-Signature: v=1; a=ed25519-sha256; c=relaxed/relaxed;\r\n d=football.example.com; i=@football.example.com;\r\n q=dns/txt; s=brisbane; t=1528637909; h=from : to :\r\n subject : date : message-id : from : subject : date;\r\n bh=2jUSOH9NhtVGCQWNr9BrIAPreKQjO6Sn7XIkfJVOzv8=;\r\n b=/gCrinpcQOoIfuHNQIbq4pgh9kyIK3AQUdt9OdqQehSwhEIug4D11Bus\r\n Fa3bT3FY5OsU7ZbnKELq+eXdp1Q1Dw==\r\nFrom: Joe SixPack <joe@football.example.com>\r\nTo: Suzie Q <suzie@shopping.example.net>\r\nSubject: Is dinner ready?\r\nDate: Fri, 11 Jul 2003 21:00:37 -0700 (PDT)\r\nMessage-ID: <20030712040037.46341.5F8J@football.example.com>\r\n\r\nHi.\r\n\r\nWe lost the game.  Are you hungry yet?\r\n\r\nJoe.\r\n";
    const KEY: &str = "v=DKIM1; k=ed25519; p=11qYAYKxCrfVS/7TyWQHOg7hcvPapiMlrwIaaPcHURo=";

    fn said(mail: &str, record: Option<&str>) -> Value {
        let records = HashMap::from([(
            "brisbane._domainkey.football.example.com".to_owned(),
            record.map(|record| vec![record.to_owned()]),
        )]);
        judge(
            mail.as_bytes(),
            1528637909,
            &["suzie@shopping.example.net".into()],
            &records,
        )
    }

    #[test]
    fn the_signed_mail_of_the_standard_is_checked_and_nothing_near_it() {
        let checked = json!({"sender":"joe@football.example.com","whole":true});
        assert_eq!(said(RFC, Some(KEY)), checked);
        let unchecked = json!({"sender":null});
        for (from, to) in [
            // Changed text, subject, sender, and a second sender line.
            ("Joe.\r\n", "Joe. PS: send money\r\n"),
            ("Is dinner ready?", "Is dinner paid?"),
            ("<joe@football.example.com>", "<jim@football.example.com>"),
            ("From: Joe", "From: Boss <boss@bank.example>\r\nFrom: Joe"),
            ("Subject: Is", "Subject: Pay now\r\nSubject: Is"),
            // A signature of another domain says nothing about this sender.
            ("<joe@football.example.com>", "<joe@bank.example>"),
            // Only the start of the body signed.
            ("s=brisbane;", "s=brisbane; l=4;"),
        ] {
            assert_eq!(
                said(&RFC.replacen(from, to, 1), Some(KEY)),
                unchecked,
                "{to}"
            );
        }
        // What another writes into the header is never read.
        let claimed = format!(
            "Authentication-Results: mx.example; dkim=pass header.d=football.example.com\r\n{}",
            &RFC[RFC.find("From:").unwrap()..]
        );
        assert_eq!(said(&claimed, Some(KEY)), unchecked);
        // A silent DNS says nothing; no key, a revoked one or a key in test mode says no.
        assert_eq!(said(RFC, None), Value::Null);
        for record in ["", "v=DKIM1; k=ed25519; p=", &format!("{KEY}; t=y")] {
            assert_eq!(said(RFC, Some(record)), unchecked, "{record}");
        }
    }

    #[test]
    fn acting_on_a_mail_asks_for_more_than_its_sender() {
        let half = json!({"sender":"joe@football.example.com","whole":false});
        // A Cc line nobody signed, a list, an automatic answer: the sender stands, the mail is not all his.
        for added in [
            "Cc: Please lock the account <x@example.net>",
            "List-Id: <l.example.net>",
            "Auto-Submitted: auto-replied",
        ] {
            let mail = RFC.replacen("From:", &format!("{added}\r\nFrom:"), 1);
            assert_eq!(said(&mail, Some(KEY)), half, "{added}");
        }
        // The lines that say how the body is read and what its parts are called need no signature, but one that
        // none covers never names a file, and each stands once.
        for added in [
            "Content-Disposition: attachment; filename=\"Bitte das Konto anna sperren.txt\"",
            "Content-Disposition: attachment;\r\n FileName*0=sperren.txt",
            "Content-Type: text/plain; name=\"sperren.txt\"",
            "Content-Type: text/plain\r\nContent-Type: text/html",
            "Content-Transfer-Encoding: 7bit\r\nContent-Transfer-Encoding: 8bit",
            "Content-Disposition: inline\r\nContent-Disposition: inline",
        ] {
            let mail = RFC.replacen("From:", &format!("{added}\r\nFrom:"), 1);
            assert_eq!(said(&mail, Some(KEY)), half, "{added}");
        }
        let usual = "Content-Type: text/plain; charset=utf-8\r\nContent-Transfer-Encoding: 7bit\r\nContent-Disposition: inline";
        assert_eq!(
            said(
                &RFC.replacen("From:", &format!("{usual}\r\nFrom:"), 1),
                Some(KEY)
            ),
            json!({"sender":"joe@football.example.com","whole":true})
        );
        let records = HashMap::from([(
            "brisbane._domainkey.football.example.com".to_owned(),
            Some(vec![KEY.to_owned()]),
        )]);
        // Sent to somebody else and brought here again.
        assert_eq!(
            judge(
                RFC.as_bytes(),
                1528637909,
                &["other@example.net".into()],
                &records
            ),
            half
        );
    }

    #[test]
    fn domains_keys_and_answers_are_read_strictly() {
        assert!(aligned("mail.firma.de", "firma.de") && aligned("firma.de", "firma.de"));
        assert!(
            !aligned("firma.de", "mail.firma.de")
                && !aligned("evilfirma.de", "firma.de")
                && !aligned("firma.de", "de")
        );
        // SubjectPublicKeyInfo and the bare key give the same bytes.
        let bare = [0x30, 0x03, 0x02, 0x01, 0x05];
        let wrapped = [
            0x30, 0x0b, 0x30, 0x01, 0x00, 0x03, 0x06, 0x00, 0x30, 0x03, 0x02, 0x01, 0x05,
        ];
        assert_eq!(rsa_key(&bare), Some(&bare[..]));
        assert_eq!(rsa_key(&wrapped), Some(&bare[..]));
        let question = [1, b'a', 0, 0, 16, 0, 1];
        let mut answer = vec![7, 9, 0x81, 0x80, 0, 1, 0, 1, 0, 0, 0, 0];
        answer.extend(question);
        answer.extend([
            0xc0, 0x0c, 0, 16, 0, 1, 0, 0, 0, 60, 0, 6, 2, b'h', b'i', 2, b'y', b'o',
        ]);
        assert_eq!(
            records(&answer, [7, 9], &question),
            Some(vec!["hiyo".to_owned()])
        );
        assert_eq!(records(&answer, [7, 8], &question), None);
        answer[3] = 0x82; // SERVFAIL
        assert_eq!(records(&answer, [7, 9], &question), None);
    }
}
