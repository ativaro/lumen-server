//! CardDAV uses the same endpoint, certificates and bounded multistatus reader as calendar discovery.
use super::*;
const CARD: &str = "urn:ietf:params:xml:ns:carddav";

fn failure() -> ApiError {
    ApiError(
        StatusCode::BAD_GATEWAY,
        "Das Adressbuch konnte nicht vollständig abgeglichen werden. Verbindung prüfen.",
    )
}
pub(crate) struct Book<'a> {
    client: &'a Client,
    path: String,
}
impl Client {
    pub(crate) async fn addressbook(&self, root: &str) -> Result<Book<'_>, ApiError> {
        let rows = self
            .discover(root, CARD, "addressbook-home-set", "addressbook")
            .await
            .map_err(|_| failure())?;
        let mut books = rows.into_iter().filter(|(_, v)| {
            v.child(DAV, "resourcetype")
                .is_some_and(|v| v.has(CARD, "addressbook"))
        });
        let (path, _) = books.next().ok_or_else(failure)?;
        if books.next().is_some() {
            return Err(ApiError(
                StatusCode::CONFLICT,
                "Mehrere Adressbücher gefunden. Bitte im Serverprofil ein eindeutiges Adressbuch angeben.",
            ));
        }
        Ok(Book {
            client: self,
            path: format!("{}/", path.trim_end_matches('/')),
        })
    }
}

use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::collections::HashSet;
use uuid::Uuid;
const CONFLICT: ApiError = ApiError(
    StatusCode::CONFLICT,
    "Der Kontakt wurde auch auf der anderen Seite geändert. Bitte die Stände vergleichen.",
);
const UNCERTAIN: ApiError = ApiError(
    StatusCode::BAD_GATEWAY,
    "Änderung nicht bestätigt. Vor einem weiteren Versuch das Adressbuch neu abrufen.",
);
#[derive(Default, Deserialize, Serialize, PartialEq)]
#[serde(default, deny_unknown_fields)]
pub(crate) struct Fields {
    name: String,
    email: String,
    phone: String,
    note: String,
}
pub(crate) struct Card {
    uid: String,
    path: String,
    etag: String,
    raw: String,
    fields: Fields,
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Change {
    #[serde(default)]
    pub delete: bool,
    pub id: Uuid,
    pub previous: Option<String>,
    pub value: Option<Fields>,
}
fn revision(tag: &str, raw: &str) -> String {
    base64::engine::general_purpose::URL_SAFE_NO_PAD
        .encode(Sha256::digest(format!("{tag}\0{raw}").as_bytes()))
}
fn value(line: &str) -> Result<(&str, &str), ApiError> {
    let mut quoted = false;
    for (i, c) in line.char_indices() {
        if c == '"' {
            quoted = !quoted
        }
        if c == ':' && !quoted {
            return Ok((&line[..i], &line[i + 1..]));
        }
    }
    Err(failure())
}
fn key(header: &str) -> String {
    header
        .split(';')
        .next()
        .unwrap_or_default()
        .rsplit('.')
        .next()
        .unwrap_or_default()
        .to_ascii_uppercase()
}
fn lines(raw: &str) -> Result<Vec<String>, ApiError> {
    if raw.contains('\0') || raw.len() > 102400 {
        return Err(failure());
    }
    let mut result: Vec<String> = Vec::new();
    for line in raw.lines() {
        if line.contains('\r') {
            return Err(failure());
        }
        if let Some(rest) = line.strip_prefix([' ', '\t']) {
            result.last_mut().ok_or_else(failure)?.push_str(rest)
        } else {
            result.push(line.to_string())
        }
    }
    if result
        .first()
        .is_none_or(|s| !s.eq_ignore_ascii_case("BEGIN:VCARD"))
        || result
            .last()
            .is_none_or(|s| !s.eq_ignore_ascii_case("END:VCARD"))
    {
        return Err(failure());
    }
    result.pop();
    result.remove(0);
    let mut uid = false;
    let mut version = false;
    for line in &result {
        let (header, body) = value(line)?;
        match key(header).as_str() {
            "BEGIN" | "END" => return Err(failure()),
            "VERSION" => {
                if version || !matches!(body, "4.0" | "3.0") {
                    return Err(failure());
                }
                version = true
            }
            "UID" => {
                if uid || body.trim().is_empty() {
                    return Err(failure());
                }
                uid = true
            }
            _ => {}
        }
    }
    if !uid || !version {
        return Err(failure());
    }
    Ok(result)
}
fn unescape(s: &str) -> String {
    let mut it = s.chars();
    let mut out = String::new();
    while let Some(c) = it.next() {
        if c == '\\' {
            match it.next() {
                Some('n' | 'N') => out.push('\n'),
                Some(x) => out.push(x),
                None => out.push('\\'),
            }
        } else {
            out.push(c)
        }
    }
    out
}
fn fields(raw: &str) -> Result<Fields, ApiError> {
    let mut out = Fields::default();
    let mut seen = HashSet::new();
    for line in lines(raw)? {
        let (header, s) = value(&line)?;
        let name = key(header);
        if !seen.insert(name.clone()) {
            continue;
        }
        let to = match name.as_str() {
            "FN" => &mut out.name,
            "EMAIL" => &mut out.email,
            "TEL" => &mut out.phone,
            "NOTE" => &mut out.note,
            _ => continue,
        };
        *to = unescape(s);
    }
    Ok(out)
}
fn fold(line: &str, out: &mut String) {
    let mut bytes = 0;
    for c in line.chars() {
        if bytes + c.len_utf8() > 75 {
            out.push_str("\r\n ");
            bytes = 1
        }
        out.push(c);
        bytes += c.len_utf8()
    }
    out.push_str("\r\n");
}
fn patch(original: Option<&str>, uid: &str, input: &Fields) -> Result<String, ApiError> {
    if input.name.trim().is_empty()
        || input.name.chars().count() > 200
        || input.phone.chars().count() > 100
        || input.note.chars().count() > 12000
        || input
            .name
            .chars()
            .chain(input.phone.chars())
            .any(char::is_control)
        || input.note.contains(['\r', '\0'])
    {
        return Err(crate::api::invalid());
    }
    if !input.email.is_empty() {
        crate::inbox_identity::address(&input.email)?;
    }
    let mut doc = match original {
        Some(raw) => lines(raw)?,
        None => vec!["VERSION:4.0".into(), format!("UID:{uid}")],
    };
    for (name, s) in [
        ("FN", &input.name),
        ("EMAIL", &input.email),
        ("TEL", &input.phone),
        ("NOTE", &input.note),
    ] {
        let encoded = s
            .replace('\\', "\\\\")
            .replace('\n', "\\n")
            .replace(',', "\\,")
            .replace(';', "\\;");
        if let Some(index) = doc
            .iter()
            .position(|l| value(l).is_ok_and(|(h, _)| key(h) == name))
        {
            let (header, old) = value(&doc[index])?;
            if unescape(old) == *s {
                continue;
            }
            let upper = header.to_ascii_uppercase();
            if upper.contains(";ENCODING=") || upper.contains(";CHARSET=") {
                return Err(failure());
            }
            if s.is_empty() {
                doc.remove(index);
            } else {
                doc[index] = format!("{header}:{encoded}")
            }
        } else if !s.is_empty() {
            doc.push(format!("{name}:{encoded}"))
        }
    }
    let mut out = String::from("BEGIN:VCARD\r\n");
    for line in doc {
        fold(&line, &mut out)
    }
    out.push_str("END:VCARD\r\n");
    if out.len() > 102400 {
        return Err(crate::api::invalid());
    }
    Ok(out)
}
impl Card {
    pub(crate) fn id(&self, account: Uuid) -> Uuid {
        Uuid::new_v5(&account, self.uid.as_bytes())
    }
    pub(crate) fn public(&self, account: Uuid) -> Value {
        json!({"id":self.id(account),"revision":revision(&self.etag,&self.raw),"fields":self.fields})
    }
    pub(crate) fn suggestion(&self) -> Option<Value> {
        let f = &self.fields;
        crate::inbox_identity::address(&f.email).ok()?;
        Some(
            json!({"name":f.name,"email":f.email,"phone":f.phone,"organization":"","note":"","favorite":false}),
        )
    }
}
impl Book<'_> {
    pub(crate) async fn cards(&self) -> Result<Vec<Card>, ApiError> {
        let report = r#"<a:addressbook-query xmlns:a="urn:ietf:params:xml:ns:carddav" xmlns:d="DAV:"><d:prop><d:getetag/><a:address-data/></d:prop><a:filter/></a:addressbook-query>"#;
        let rows = self
            .client
            .properties(&self.path, "", "1", Some(report))
            .await
            .map_err(|_| failure())?;
        let mut seen = HashSet::new();
        let mut paths = HashSet::new();
        let mut cards = Vec::new();
        for (path, prop) in rows {
            let suffix = path.strip_prefix(&self.path).ok_or_else(failure)?;
            let decoded = percent_encoding::percent_decode_str(suffix)
                .decode_utf8()
                .map_err(|_| failure())?;
            if decoded.is_empty()
                || decoded.contains(['/', '\\', '?', '#', '%'])
                || !paths.insert(decoded.to_string())
            {
                return Err(failure());
            }
            let etag = prop.text(DAV, "getetag").trim().to_string();
            if !etag.starts_with('"')
                || !etag.ends_with('"')
                || etag.len() < 3
                || etag[1..etag.len() - 1].contains('"')
                || etag.chars().any(char::is_control)
            {
                return Err(failure());
            }
            let raw = prop.text(CARD, "address-data").to_string();
            let fields = fields(&raw)?;
            let uid = lines(&raw)?
                .into_iter()
                .find_map(|l| {
                    let (h, v) = value(&l).ok()?;
                    (key(h) == "UID").then(|| v.to_owned())
                })
                .ok_or_else(failure)?;
            if !seen.insert(uid.clone()) {
                return Err(failure());
            }
            cards.push(Card {
                uid,
                path,
                etag,
                raw,
                fields,
            });
        }
        cards.sort_by_cached_key(|c| c.fields.name.to_lowercase());
        Ok(cards)
    }
    pub(crate) async fn save_card(
        &self,
        account: Uuid,
        current: &[Card],
        change: Change,
    ) -> Result<Vec<Card>, ApiError> {
        if change.delete != change.value.is_none() || change.delete && change.previous.is_none() {
            return Err(crate::api::invalid());
        }
        let id = change.id;
        let (uid, path, etag, original) = if let Some(rev) = &change.previous {
            let old = current
                .iter()
                .find(|c| c.id(account) == id)
                .ok_or(CONFLICT)?;
            if revision(&old.etag, &old.raw) != *rev {
                return Err(CONFLICT);
            }
            (
                old.uid.clone(),
                old.path.clone(),
                Some(&old.etag),
                Some(old.raw.as_str()),
            )
        } else {
            let uid = id.to_string();
            if change.value.is_none() || current.iter().any(|c| c.uid == uid) {
                return Err(CONFLICT);
            }
            let path = format!("{}{uid}.vcf", self.path);
            (uid, path, None, None)
        };
        let url = self
            .client
            .base
            .join(&self.client.path(&path)?)
            .map_err(|_| failure())?;
        let mut req = if let Some(fields) = &change.value {
            self.client
                .http
                .put(url)
                .header("Content-Type", "text/vcard; charset=utf-8")
                .body(patch(original, &uid, fields)?)
        } else {
            self.client.http.delete(url)
        };
        req = match etag {
            Some(tag) => req.header("If-Match", tag),
            None => req.header("If-None-Match", "*"),
        };
        let res = req
            .header("authorization", &self.client.authorization)
            .watched()
            .send()
            .await
            .map_err(|_| UNCERTAIN)?;
        match res.status().as_u16() {
            200 | 201 | 204 => {}
            409 | 412 => return Err(CONFLICT),
            _ => return Err(UNCERTAIN),
        }
        let fresh = self.cards().await.map_err(|_| UNCERTAIN)?;
        let actual = fresh.iter().find(|c| c.uid == uid);
        if actual.map(|c| &c.fields) != change.value.as_ref() {
            return Err(UNCERTAIN);
        }
        Ok(fresh)
    }
}
#[cfg(test)]
mod tests;
