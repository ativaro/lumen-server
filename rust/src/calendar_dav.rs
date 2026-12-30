//! Bounded CalDAV discovery and expanded events over pinned, verified HTTPS.
use crate::api::ApiError;
use crate::held::Watched as _;
use axum::http::StatusCode;
use base64::Engine;
use futures_util::StreamExt;
use quick_xml::{NsReader, events::Event, name::ResolveResult};
use serde_json::{Value, json};
use std::time::Duration;

const DAV: &str = "DAV:";
const CAL: &str = "urn:ietf:params:xml:ns:caldav";
const LIMIT: usize = 4 * 1024 * 1024;
pub(crate) mod contacts;
mod write;
fn invalid() -> ApiError {
    ApiError(
        StatusCode::BAD_GATEWAY,
        "Der Kalender hat keine gültige, begrenzte Antwort geliefert.",
    )
}
fn xml_text(value: &str) -> Result<(), ApiError> {
    if value
        .chars()
        .any(|c| c < ' ' && !matches!(c, '\t' | '\n' | '\r'))
    {
        return Err(invalid());
    }
    Ok(())
}

#[derive(Default)]
struct Xml {
    ns: String,
    name: String,
    text: String,
    children: Vec<Xml>,
}
impl Xml {
    fn is(&self, ns: &str, name: &str) -> bool {
        self.ns == ns && self.name == name
    }
    fn child(&self, ns: &str, name: &str) -> Option<&Self> {
        self.children.iter().find(|v| v.is(ns, name))
    }
    fn text(&self, ns: &str, name: &str) -> &str {
        self.child(ns, name).map(|v| v.text.as_str()).unwrap_or("")
    }
    fn has(&self, ns: &str, name: &str) -> bool {
        self.is(ns, name) || self.children.iter().any(|v| v.has(ns, name))
    }
}
fn xml(raw: &[u8]) -> Result<Xml, ApiError> {
    if raw.len() > LIMIT {
        return Err(invalid());
    }
    let mut reader = NsReader::from_reader(raw);
    reader.config_mut().expand_empty_elements = true;
    let (mut stack, mut root, mut count) = (Vec::<Xml>::new(), None, 0);
    loop {
        let (ns, event) = reader.read_resolved_event().map_err(|_| invalid())?;
        match event {
            Event::Start(tag) => {
                count += 1;
                if count > 20000 || stack.len() >= 32 {
                    return Err(invalid());
                }
                let ns = match ns {
                    ResolveResult::Bound(v) => std::str::from_utf8(v.as_ref())
                        .map_err(|_| invalid())?
                        .to_owned(),
                    ResolveResult::Unbound => String::new(),
                    _ => return Err(invalid()),
                };
                stack.push(Xml {
                    ns,
                    name: std::str::from_utf8(tag.local_name().as_ref())
                        .map_err(|_| invalid())?
                        .into(),
                    ..Default::default()
                });
            }
            Event::Text(text) => {
                let value = text.decode().map_err(|_| invalid())?;
                xml_text(&value)?;
                if let Some(node) = stack.last_mut() {
                    node.text.push_str(&value);
                } else if !value.trim().is_empty() {
                    return Err(invalid());
                }
            }
            Event::CData(text) => {
                let value = text.decode().map_err(|_| invalid())?;
                xml_text(&value)?;
                stack.last_mut().ok_or_else(invalid)?.text.push_str(&value);
            }
            Event::GeneralRef(value) => {
                let text = if let Some(c) = value.resolve_char_ref().map_err(|_| invalid())? {
                    c.to_string()
                } else {
                    match value.decode().map_err(|_| invalid())?.as_ref() {
                        "amp" => "&",
                        "lt" => "<",
                        "gt" => ">",
                        "quot" => "\"",
                        "apos" => "'",
                        _ => return Err(invalid()),
                    }
                    .to_owned()
                };
                xml_text(&text)?;
                stack.last_mut().ok_or_else(invalid)?.text.push_str(&text);
            }
            Event::End(_) => {
                let node = stack.pop().ok_or_else(invalid)?;
                if let Some(parent) = stack.last_mut() {
                    parent.children.push(node);
                } else if root.replace(node).is_some() {
                    return Err(invalid());
                }
            }
            Event::DocType(_) => return Err(invalid()),
            Event::Eof => break,
            Event::Decl(_) | Event::Comment(_) | Event::PI(_) => {}
            _ => return Err(invalid()),
        }
    }
    if !stack.is_empty() {
        return Err(invalid());
    }
    let root = root.ok_or_else(invalid)?;
    if !root.is(DAV, "multistatus") {
        return Err(invalid());
    }
    Ok(root)
}

pub(crate) struct Client {
    base: reqwest::Url,
    http: reqwest::Client,
    authorization: String,
    /// The local Proton bridge: it refuses a password too while it is signed out or starting.
    bridge: bool,
}
fn origin(target: &Value) -> Result<String, ApiError> {
    let host = target["host"].as_str().ok_or_else(invalid)?;
    let port = target["port"]
        .as_u64()
        .filter(|n| *n > 0 && *n <= 65535)
        .ok_or_else(invalid)?;
    let host = if host.contains(':') {
        format!("[{host}]")
    } else {
        host.to_owned()
    };
    Ok(format!("https://{host}:{port}"))
}
pub(crate) fn resource_path(target: &Value, value: &str) -> Result<String, ApiError> {
    let base = reqwest::Url::parse(&format!("{}/", origin(target)?)).map_err(|_| invalid())?;
    checked_path(&base, value)
}
fn checked_path(base: &reqwest::Url, value: &str) -> Result<String, ApiError> {
    if value.is_empty() || value.len() > 2000 {
        return Err(invalid());
    }
    let decoded = percent_encoding::percent_decode_str(value)
        .decode_utf8()
        .map_err(|_| invalid())?;
    if decoded
        .chars()
        .any(|c| c < ' ' || c == '\u{7f}' || c == '\\')
        || decoded.split('/').any(|p| p == "." || p == "..")
    {
        return Err(invalid());
    }
    let url = base.join(value).map_err(|_| invalid())?;
    if url.origin() != base.origin()
        || url.query().is_some()
        || url.fragment().is_some()
        || !url.username().is_empty()
        || url.password().is_some()
    {
        return Err(invalid());
    }
    Ok(url.path().to_owned())
}
impl Client {
    pub async fn new(target: &Value, cfg: &Value) -> Result<Self, ApiError> {
        let host = target["host"].as_str().ok_or_else(invalid)?;
        let origin = origin(target)?;
        let (base, addresses) =
            crate::service_config::target(&format!("{origin}/"), &origin, false).await?;
        let username = cfg["username"]
            .as_str()
            .filter(|s| !s.is_empty() && s.len() <= 1200 && !s.contains(':'))
            .ok_or_else(invalid)?;
        let password = cfg["password"]
            .as_str()
            .filter(|s| !s.is_empty() && s.len() <= 16000)
            .ok_or_else(invalid)?;
        if username
            .chars()
            .chain(password.chars())
            .any(|c| matches!(c, '\r' | '\n' | '\0'))
        {
            return Err(invalid());
        }
        let mut builder = reqwest::Client::builder();
        let slot = crate::inbox_bridge::pool::host(host)?;
        let bridge = slot.is_some();
        if let Some(slot) = slot {
            builder = slot.client(builder)?;
        }
        let http = builder
            .no_proxy()
            .redirect(reqwest::redirect::Policy::none())
            .retry(reqwest::retry::never())
            .http1_only()
            .connect_timeout(Duration::from_secs(10))
            .timeout(Duration::from_secs(30))
            .resolve_to_addrs(host.trim_matches(['[', ']']), &addresses)
            .build()
            .map_err(|_| invalid())?;
        Ok(Self {
            bridge,
            base,
            http,
            authorization: format!(
                "Basic {}",
                base64::engine::general_purpose::STANDARD.encode(format!("{username}:{password}"))
            ),
        })
    }
    fn path(&self, value: &str) -> Result<String, ApiError> {
        checked_path(&self.base, value)
    }
    async fn properties(
        &self,
        path: &str,
        names: &str,
        depth: &str,
        report: Option<&str>,
    ) -> Result<Vec<(String, Xml)>, ApiError> {
        let path = self.path(path)?;
        let body=report.map(str::to_owned).unwrap_or_else(||format!("<d:propfind xmlns:d=\"DAV:\" xmlns:c=\"urn:ietf:params:xml:ns:caldav\"><d:prop>{names}</d:prop></d:propfind>"));
        let method = if report.is_some() {
            "REPORT"
        } else {
            "PROPFIND"
        };
        let response = self
            .http
            .request(
                reqwest::Method::from_bytes(method.as_bytes()).map_err(|_| invalid())?,
                self.base.join(&path).map_err(|_| invalid())?,
            )
            .header("authorization", &self.authorization)
            .header("depth", depth)
            .header("content-type", "application/xml; charset=utf-8")
            .header("accept", "application/xml, text/calendar")
            .body(body)
            .watched()
            .send()
            .await
            .map_err(|_| crate::calendar_provider::away())?;
        if response.status() == 401 && !self.bridge {
            return Err(crate::account_sign_in::ENDED);
        }
        if response.status() == 429 || response.status().is_server_error() {
            return Err(crate::calendar_provider::away());
        }
        if response.status() != 207 || response.content_length().is_some_and(|n| n > LIMIT as u64) {
            return Err(invalid());
        }
        let mut bytes = Vec::new();
        let mut stream = response.bytes_stream();
        while let Some(chunk) = stream.next().await {
            let chunk = chunk.map_err(|_| invalid())?;
            if bytes.len() + chunk.len() > LIMIT {
                return Err(invalid());
            }
            bytes.extend_from_slice(&chunk);
        }
        let root = xml(&bytes)?;
        let mut rows = vec![];
        for response in root.children.into_iter().filter(|v| v.is(DAV, "response")) {
            let path = self.path(response.text(DAV, "href").trim())?;
            let previous = rows.len();
            for mut propstat in response
                .children
                .into_iter()
                .filter(|v| v.is(DAV, "propstat"))
            {
                if propstat.text(DAV, "status").split_whitespace().nth(1) != Some("200") {
                    continue;
                }
                if let Some(index) = propstat.children.iter().position(|v| v.is(DAV, "prop")) {
                    rows.push((path.clone(), propstat.children.remove(index)));
                }
                if rows.len() > 1000 {
                    return Err(invalid());
                }
            }
            if report.is_some() && rows.len() == previous {
                return Err(invalid());
            }
        }
        Ok(rows)
    }
    async fn discover(
        &self,
        path: &str,
        namespace: &str,
        home_name: &str,
        kind: &str,
    ) -> Result<Vec<(String, Xml)>, ApiError> {
        let home_prop = format!("<h:{home_name} xmlns:h=\"{namespace}\"/>");
        let names = format!(
            "<d:current-user-principal/>{home_prop}<d:resourcetype/><d:displayname/><d:current-user-privilege-set/>"
        );
        let rows = self.properties(path, &names, "0", None).await?;
        if rows.iter().any(|(_, v)| {
            v.child(DAV, "resourcetype")
                .is_some_and(|v| v.has(namespace, kind))
        }) {
            return Ok(rows);
        }
        let mut home = rows.iter().find_map(|(_, v)| {
            v.child(namespace, home_name)
                .map(|v| v.text(DAV, "href").to_owned())
        });
        if home.is_none() {
            let principal = rows
                .iter()
                .find_map(|(_, v)| {
                    v.child(DAV, "current-user-principal")
                        .map(|v| v.text(DAV, "href"))
                })
                .ok_or_else(invalid)?;
            let rows = self.properties(principal, &home_prop, "0", None).await?;
            home = rows.iter().find_map(|(_, v)| {
                v.child(namespace, home_name)
                    .map(|v| v.text(DAV, "href").to_owned())
            });
        }
        self.properties(
            &home.ok_or_else(invalid)?,
            "<d:resourcetype/><d:displayname/><d:current-user-privilege-set/>",
            "1",
            None,
        )
        .await
    }
    pub async fn collections(&self, path: &str) -> Result<Vec<Value>, ApiError> {
        Ok(calendars(
            &self
                .discover(path, CAL, "calendar-home-set", "calendar")
                .await?,
        ))
    }
    pub async fn events(
        &self,
        root: &str,
        path: &str,
        start: jiff::civil::Date,
        end: jiff::civil::Date,
    ) -> Result<Vec<Value>, ApiError> {
        let path = self.path(path)?;
        if !self
            .collections(root)
            .await?
            .iter()
            .any(|v| v["path"] == path)
        {
            return Err(ApiError(
                StatusCode::NOT_FOUND,
                "Dieser Kalender ist nicht mehr verfügbar.",
            ));
        }
        let begin = format!("{}T000000Z", start.to_string().replace('-', ""));
        let finish = format!("{}T000000Z", end.to_string().replace('-', ""));
        let report = format!(
            "<c:calendar-query xmlns:d=\"DAV:\" xmlns:c=\"urn:ietf:params:xml:ns:caldav\"><d:prop><d:getetag/><c:calendar-data><c:expand start=\"{begin}\" end=\"{finish}\"/></c:calendar-data></d:prop><c:filter><c:comp-filter name=\"VCALENDAR\"><c:comp-filter name=\"VEVENT\"><c:time-range start=\"{begin}\" end=\"{finish}\"/></c:comp-filter></c:comp-filter></c:filter></c:calendar-query>"
        );
        let mut result = vec![];
        for (resource, prop) in self.properties(&path, "", "1", Some(&report)).await? {
            if !resource.starts_with(&format!("{}/", path.trim_end_matches('/'))) {
                return Err(invalid());
            }
            let data = prop.text(CAL, "calendar-data");
            if data.is_empty() {
                continue;
            }
            for mut event in crate::calendar_ical::events(data)? {
                event["path"] = json!(resource);
                event["etag"] = json!(
                    prop.text(DAV, "getetag")
                        .chars()
                        .take(500)
                        .collect::<String>()
                );
                result.push(event);
                if result.len() > 500 {
                    return Err(ApiError(
                        StatusCode::PAYLOAD_TOO_LARGE,
                        "Zu viele Termine. Bitte einen kürzeren Zeitraum wählen.",
                    ));
                }
            }
        }
        result.sort_by(|a, b| a["start"].as_str().cmp(&b["start"].as_str()));
        Ok(result)
    }
}
fn calendars(rows: &[(String, Xml)]) -> Vec<Value> {
    rows.iter().filter(|(_,v)|v.child(DAV,"resourcetype").is_some_and(|v|v.has(CAL,"calendar"))).take(100).map(|(path,v)|json!({"path":path,"name":v.child(DAV,"displayname").map(|v|v.text.chars().take(200).collect::<String>()).unwrap_or_else(||"Calendar".into()),"writable":v.child(DAV,"current-user-privilege-set").map(|v|v.has(DAV,"all")||v.has(DAV,"write"))})).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn namespace_and_entity_parsing() {
        let parsed=xml(b"<x:multistatus xmlns:x='DAV:'><x:response><x:href>/A&amp;B</x:href></x:response></x:multistatus>").map_err(|e|e.0).unwrap();
        assert_eq!(
            parsed.child(DAV, "response").unwrap().text(DAV, "href"),
            "/A&B"
        );
        for raw in [
            b"<!DOCTYPE x><x/>".as_slice(),
            b"<multistatus/>",
            b"<x:multistatus xmlns:x='DAV:'>&unknown;</x:multistatus>",
            b"<x:multistatus xmlns:x='DAV:'>&#1;</x:multistatus>",
        ] {
            assert!(xml(raw).is_err());
        }
    }
}
