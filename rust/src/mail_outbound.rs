//! MIME metadata is bounded; attachment bytes are read only while sending.
use crate::{
    api::{ApiError, invalid},
    file_storage::Location,
};
use base64::{Engine, engine::general_purpose::STANDARD};
use serde_json::Value;
use std::collections::VecDeque;

pub(crate) struct Attachment {
    pub row: Value,
    pub location: Location,
}
pub(crate) enum Segment {
    Bytes(Vec<u8>),
    File(Attachment),
}
pub(crate) struct Message {
    pub size: u64,
    pub segments: VecDeque<Segment>,
}

pub(crate) fn encoded_size(size: u64) -> u64 {
    size / 57 * 78
        + if size.is_multiple_of(57) {
            0
        } else {
            (size % 57).div_ceil(3) * 4 + 2
        }
}
pub(crate) fn encoded(bytes: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(encoded_size(bytes.len() as u64) as usize);
    for line in bytes.chunks(57) {
        out.extend_from_slice(STANDARD.encode(line).as_bytes());
        out.extend_from_slice(b"\r\n");
    }
    out
}
fn words(value: &str) -> Result<String, ApiError> {
    if value.contains(['\r', '\n', '\0']) {
        return Err(invalid());
    }
    let mut parts = Vec::new();
    let mut current = String::new();
    for c in value.chars() {
        if current.len() + c.len_utf8() > 42 {
            parts.push(format!("=?UTF-8?B?{}?=", STANDARD.encode(&current)));
            current.clear();
        }
        current.push(c);
    }
    if !current.is_empty() {
        parts.push(format!("=?UTF-8?B?{}?=", STANDARD.encode(&current)));
    }
    Ok(parts.join("\r\n "))
}
fn paragraphs(value: &str) -> String {
    format!(
        "<p>{}</p>",
        crate::mail_document::escape(value)
            .replace("\n\n", "</p><p>")
            .replace('\n', "<br>")
    )
}
pub(crate) fn content(row: &Value) -> (String, Option<String>) {
    let body = row["body"].as_str().unwrap_or("");
    let html = row["details"]["body_html"].as_str();
    let original = &row["details"]["forwarded"];
    if original.as_object().is_none_or(|v| v.is_empty()) {
        return (body.into(), html.map(str::to_owned));
    }
    let mut heading = "Weitergeleitete Nachricht".to_owned();
    for (key, label) in [
        ("sender", "Von"),
        ("sent", "Datum"),
        ("subject", "Betreff"),
        ("to", "An"),
    ] {
        if let Some(value) = original[key].as_str().filter(|s| !s.is_empty()) {
            heading.push_str(&format!("\n{label}: {value}"));
        }
    }
    let text = original["body"].as_str().unwrap_or("");
    let markup = original["body_html"]
        .as_str()
        .filter(|s| !s.is_empty())
        .map(str::to_owned)
        .unwrap_or_else(|| paragraphs(text));
    (
        format!("{}\n\n{heading}\n\n{text}", body.trim_end())
            .trim_start()
            .into(),
        Some(format!(
            "{}<hr>{}<blockquote>{markup}</blockquote>",
            html.map(str::to_owned).unwrap_or_else(|| paragraphs(body)),
            paragraphs(&heading)
        )),
    )
}
impl Message {
    fn bytes(&mut self, value: impl AsRef<[u8]>) {
        let bytes = value.as_ref().to_vec();
        self.size += bytes.len() as u64;
        self.segments.push_back(Segment::Bytes(bytes));
    }
    fn boundary(&mut self, name: &str, close: bool) {
        self.bytes(format!("--{name}{}\r\n", if close { "--" } else { "" }));
    }
    fn multipart(&mut self, kind: &str, boundary: &str) {
        self.bytes(format!(
            "Content-Type: multipart/{kind}; boundary=\"{boundary}\"\r\n\r\n"
        ));
    }
    fn text(&mut self, kind: &str, value: &str) {
        self.bytes(format!("Content-Type: text/{kind}; charset=\"utf-8\"\r\nContent-Transfer-Encoding: base64\r\n\r\n"));
        let mut text = value.replace("\r\n", "\n").replace('\r', "\n");
        if !text.ends_with('\n') {
            text.push('\n');
        }
        self.bytes(encoded(text.replace('\n', "\r\n").as_bytes()));
    }
    fn attachment(&mut self, file: Attachment) -> Result<(), ApiError> {
        let row = &file.row;
        let name = row["name"]
            .as_str()
            .filter(|v| v.chars().count() <= 1024)
            .ok_or_else(invalid)?;
        let inline = row["inline_type"].as_str();
        let mime = inline
            .or_else(|| row["content_type"].as_str())
            .unwrap_or("application/octet-stream");
        if mime.contains(['\r', '\n', '\0']) {
            return Err(invalid());
        }
        self.bytes(format!(
            "Content-Type: {mime}\r\nContent-Transfer-Encoding: base64\r\nContent-Disposition: {}",
            if inline.is_some() {
                "inline"
            } else {
                "attachment"
            }
        ));
        for (i, part) in name.as_bytes().chunks(15).enumerate() {
            self.bytes(format!(
                ";\r\n filename*{i}*={}{}",
                if i == 0 { "utf-8''" } else { "" },
                percent_encoding::percent_encode(part, percent_encoding::NON_ALPHANUMERIC)
            ));
        }
        self.bytes("\r\n");
        if inline.is_some() {
            let id = crate::drive_edit::id(row, "id")?.ok_or_else(invalid)?;
            self.bytes(format!("Content-ID: <{id}@lumen.invalid>\r\n"));
        }
        self.bytes("\r\n");
        let size = row["size"]
            .as_u64()
            .filter(|v| *v <= i64::MAX as u64 / 2)
            .ok_or_else(invalid)?;
        self.size = self
            .size
            .checked_add(encoded_size(size))
            .ok_or_else(invalid)?;
        self.segments.push_back(Segment::File(file));
        Ok(())
    }
}

pub(crate) fn prepare(
    row: &Value,
    address: &str,
    files: Vec<Attachment>,
) -> Result<Message, ApiError> {
    crate::inbox_identity::address(address)?;
    let id = crate::drive_edit::id(row, "id")?.ok_or_else(invalid)?;
    let mut out = Message {
        size: 0,
        segments: VecDeque::new(),
    };
    let name = row["details"]["sender_name"].as_str().unwrap_or("");
    let from = if name.is_empty() {
        address.to_owned()
    } else {
        format!("{} <{address}>", words(name)?)
    };
    out.bytes(format!("From: {from}\r\n"));
    for (field, values) in [("To", &row["recipients"]), ("Cc", &row["details"]["cc"])] {
        let addresses = values
            .as_array()
            .map(Vec::as_slice)
            .unwrap_or_default()
            .iter()
            .map(|v| crate::inbox_identity::address(v.as_str().ok_or_else(invalid)?))
            .collect::<Result<Vec<_>, _>>()?;
        if !addresses.is_empty() {
            out.bytes(format!("{field}: {}\r\n", addresses.join(",\r\n ")));
        }
    }
    out.bytes(format!(
        "Subject: {}\r\nDate: {}\r\nMessage-ID: <{id}@lumen.invalid>\r\nMIME-Version: 1.0\r\n",
        words(row["subject"].as_str().ok_or_else(invalid)?)?,
        jiff::Timestamp::now().strftime("%a, %d %b %Y %H:%M:%S +0000")
    ));
    for (key, header) in [("in_reply_to", "In-Reply-To"), ("references", "References")] {
        if let Some(value) = row["details"][key].as_str().filter(|v| !v.is_empty()) {
            let ids = value.split_whitespace().collect::<Vec<_>>();
            if ids.len() > 20 || !ids.iter().all(|v| crate::code_mail::valid_message_id(v)) {
                return Err(invalid());
            }
            out.bytes(format!("{header}: {}\r\n", ids.join("\r\n ")));
        }
    }
    let (text, html) = content(row);
    let (inline, regular): (Vec<_>, Vec<_>) = files
        .into_iter()
        .partition(|f| f.row["inline_type"].is_string());
    let (mixed, alternative, related) = (
        format!("lumen-{id}-mixed"),
        format!("lumen-{id}-alternative"),
        format!("lumen-{id}-related"),
    );
    if !regular.is_empty() {
        out.multipart("mixed", &mixed);
        out.boundary(&mixed, false);
    }
    if let Some(html) = html {
        out.multipart("alternative", &alternative);
        out.boundary(&alternative, false);
        out.text("plain", &text);
        out.boundary(&alternative, false);
        if !inline.is_empty() {
            out.multipart("related", &related);
            out.boundary(&related, false);
        }
        out.text("html", &html);
        if !inline.is_empty() {
            for file in inline {
                out.boundary(&related, false);
                out.attachment(file)?;
            }
            out.boundary(&related, true);
        }
        out.boundary(&alternative, true);
    } else {
        if !inline.is_empty() {
            return Err(invalid());
        }
        out.text("plain", &text);
    }
    if !regular.is_empty() {
        for file in regular {
            out.boundary(&mixed, false);
            out.attachment(file)?;
        }
        out.boundary(&mixed, true);
    }
    Ok(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;
    use uuid::Uuid;
    #[test]
    fn rich_text_headers_roundtrip_without_bcc() {
        let row = json!({"id":Uuid::new_v4(),"recipients":["to@example.test"],"subject":"Grüsse 日本語","body":"Hello\n.\nEnd","details":{"sender_name":"Lümen","cc":["cc@example.test"],"bcc":["private@example.test"],"body_html":"<p>Hello</p>"}});
        let plan = prepare(&row, "sender@example.test", vec![])
            .unwrap_or_else(|_| panic!("valid message"));
        let raw = plan
            .segments
            .into_iter()
            .flat_map(|p| match p {
                Segment::Bytes(v) => v,
                Segment::File(_) => panic!("unexpected file"),
            })
            .collect::<Vec<_>>();
        assert_eq!(raw.len() as u64, plan.size);
        let message = mail_parser::MessageParser::default()
            .parse(&raw)
            .expect("MIME message");
        assert_eq!(message.subject(), Some("Grüsse 日本語"));
        assert!(message.body_text(0).unwrap().contains("Hello\r\n.\r\nEnd"));
        assert_eq!(message.body_html(0).unwrap().trim(), "<p>Hello</p>");
        assert!(!String::from_utf8_lossy(&raw).contains("private@example.test"));
        assert!(raw.split(|v| *v == b'\n').all(|v| v.len() <= 998));
    }
}
