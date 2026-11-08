//! Bounded MIME selection: attachments are listed, never fetched with body text.
use crate::api::ApiError;
use async_imap::imap_proto::{BodyParams, BodyStructure, ContentEncoding};
use axum::http::StatusCode;
use base64::Engine;
use mail_parser::{Charset, Encoding, HeaderForm};
use serde_json::{Value, json};

pub(crate) const TEXT_LIMIT: usize = 512 * 1024;
pub(crate) struct Part {
    pub section: Vec<u32>,
    mime: String,
    name: String,
    attachment: bool,
    encoding: ContentEncoding<'static>,
    pub size: usize,
    charset: String,
}
fn invalid() -> ApiError {
    ApiError(
        StatusCode::BAD_GATEWAY,
        "Der Mailserver hat keinen gültigen MIME-Inhalt geliefert.",
    )
}
fn parameter(params: &BodyParams<'_>, key: &str) -> Result<String, ApiError> {
    let mut header = String::from("application/octet-stream");
    for (name, value) in params.iter().flatten() {
        if !name
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || b"-_.*".contains(&b))
            || value.contains(['\r', '\n', '\0'])
        {
            return Err(invalid());
        }
        header.push_str(&format!(
            "; {name}=\"{}\"",
            value.replace('\\', "\\\\").replace('"', "\\\"")
        ));
    }
    let parsed = HeaderForm::ContentType.parse(header.as_bytes());
    Ok(parsed
        .value()
        .as_content_type()
        .and_then(|t| t.attribute(key))
        .unwrap_or("")
        .to_owned())
}
pub(crate) fn parts(root: &BodyStructure<'_>) -> Result<Vec<Part>, ApiError> {
    fn walk(
        node: &BodyStructure<'_>,
        path: Vec<u32>,
        depth: usize,
        out: &mut Vec<Part>,
    ) -> Result<(), ApiError> {
        if depth > 30 || out.len() >= 1000 {
            return Err(ApiError(
                StatusCode::UNPROCESSABLE_ENTITY,
                "Die MIME-Struktur dieser Mail ist zu komplex.",
            ));
        }
        let (common, other) = match node {
            BodyStructure::Multipart { bodies, .. } => {
                if bodies.len() > 1000 {
                    return Err(invalid());
                }
                for (i, child) in bodies.iter().enumerate() {
                    let mut p = path.clone();
                    p.push(i as u32 + 1);
                    walk(child, p, depth + 1, out)?;
                }
                return Ok(());
            }
            BodyStructure::Basic { common, other, .. }
            | BodyStructure::Text { common, other, .. }
            | BodyStructure::Message { common, other, .. } => (common, other),
        };
        let mut name = match &common.disposition {
            Some(d) => parameter(&d.params, "filename")?,
            None => String::new(),
        };
        if name.is_empty() {
            name = parameter(&common.ty.params, "name")?;
        }
        out.push(Part {
            section: if path.is_empty() { vec![1] } else { path },
            mime: format!("{}/{}", common.ty.ty, common.ty.subtype).to_ascii_lowercase(),
            attachment: !name.is_empty()
                || common
                    .disposition
                    .as_ref()
                    .is_some_and(|d| d.ty.eq_ignore_ascii_case("attachment")),
            name: name.chars().take(200).collect(),
            encoding: common_encoding(&other.transfer_encoding),
            size: other.octets as usize,
            charset: parameter(&common.ty.params, "charset")?,
        });
        Ok(())
    }
    let mut result = Vec::new();
    walk(root, Vec::new(), 0, &mut result)?;
    Ok(result)
}
fn common_encoding(value: &ContentEncoding<'_>) -> ContentEncoding<'static> {
    match value {
        ContentEncoding::SevenBit => ContentEncoding::SevenBit,
        ContentEncoding::EightBit => ContentEncoding::EightBit,
        ContentEncoding::Binary => ContentEncoding::Binary,
        ContentEncoding::Base64 => ContentEncoding::Base64,
        ContentEncoding::QuotedPrintable => ContentEncoding::QuotedPrintable,
        ContentEncoding::Other(v) => ContentEncoding::Other(v.to_string().into()),
    }
}
pub(crate) fn selected(parts: &[Part]) -> Vec<&Part> {
    ["text/plain", "text/html"]
        .into_iter()
        .filter_map(|mime| parts.iter().find(|p| !p.attachment && p.mime == mime))
        .filter(|p| p.size > 0)
        .collect()
}
pub(crate) fn section(part: &Part) -> String {
    part.section
        .iter()
        .map(u32::to_string)
        .collect::<Vec<_>>()
        .join(".")
}
fn decode(part: &Part, raw: &[u8]) -> Result<String, ApiError> {
    let bytes = match &part.encoding {
        ContentEncoding::Base64 => {
            let mut value = raw
                .iter()
                .copied()
                .filter(|b| !b.is_ascii_whitespace())
                .collect::<Vec<_>>();
            if raw.len() < part.size {
                value.truncate(value.len() / 4 * 4);
            }
            base64::engine::general_purpose::STANDARD
                .decode(value)
                .map_err(|_| invalid())?
        }
        ContentEncoding::QuotedPrintable => Encoding::QuotedPrintable.decode(raw).into_owned(),
        ContentEncoding::SevenBit | ContentEncoding::EightBit | ContentEncoding::Binary => {
            raw.to_vec()
        }
        _ => return Err(invalid()),
    };
    Ok(Charset::from_label(part.charset.as_bytes())
        .unwrap_or_default()
        .decode(&bytes)
        .into_owned())
}
pub(crate) fn render(parts: &[Part], bodies: &[Vec<u8>]) -> Result<Value, ApiError> {
    let requested = selected(parts);
    if requested.len() != bodies.len() {
        return Err(invalid());
    }
    let (mut text, mut html, mut truncated, mut images) =
        (String::new(), String::new(), false, Vec::new());
    for (part, raw) in requested.into_iter().zip(bodies) {
        if raw.len() > part.size.min(TEXT_LIMIT) {
            return Err(invalid());
        }
        let content = decode(part, raw)?;
        truncated |= raw.len() < part.size || content.chars().count() > 120000;
        if part.mime == "text/html" {
            html = content.chars().take(120000).collect();
            let (body, found) = crate::mail_html::extract(&html);
            images = found;
            if text.trim().is_empty() {
                text = body;
            }
        } else {
            text = content;
        }
    }
    truncated |= text.chars().count() > 120000;
    let attachments=parts.iter().filter(|p|p.attachment).enumerate().map(|(i,p)|json!({"id":i,"name":if p.name.is_empty(){"attachment"}else{&p.name},"size":p.size})).collect::<Vec<_>>();
    Ok(
        json!({"body":text.chars().take(120000).collect::<String>(),"body_html":html,"truncated":truncated,"external_images":images,"attachments":attachments}),
    )
}
