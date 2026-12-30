//! Complete MCP JSON/SSE frames are checked before any bytes leave the relay. The checks live in the
//! engine crate shared with the desktop (`lumen_engine::frames`); here they answer with `ApiError`.
use crate::api::ApiError;
use base64::{Engine, engine::general_purpose::STANDARD};
use serde_json::Value;

pub(crate) use lumen_engine::frames::{LIMIT, reflected, text};

// the shared engine bounds a frame at `LIMIT` and is pinned to a Desktop revision, so the larger frames
// of an app's call are cut and checked here. A limit parameter in the engine replaces `Large` and `large`.
/// The frames of an event stream, each at most `LIMIT`, or `max` for a larger exchange (`within`).
pub(crate) enum Events {
    Shared(lumen_engine::frames::Events),
    Large(Large),
}
#[derive(Default)]
pub(crate) struct Large {
    max: usize,
    line: Vec<u8>,
    lines: Vec<Vec<u8>>,
    size: usize,
    cr: bool,
}
impl Default for Events {
    fn default() -> Self {
        Self::Shared(Default::default())
    }
}
impl Events {
    pub(crate) fn within(max: usize) -> Self {
        if max <= LIMIT {
            return Self::default();
        }
        Self::Large(Large {
            max,
            ..Default::default()
        })
    }
    pub(crate) fn push(
        &mut self,
        bytes: &[u8],
        ended: bool,
    ) -> Result<Vec<Vec<Vec<u8>>>, ApiError> {
        match self {
            Self::Shared(events) => Ok(events.push(bytes, ended)?),
            Self::Large(events) => events.push(bytes, ended),
        }
    }
}
impl Large {
    fn push(&mut self, bytes: &[u8], ended: bool) -> Result<Vec<Vec<Vec<u8>>>, ApiError> {
        let mut frames = Vec::new();
        for &byte in bytes {
            // „\r\n“ is one end of a line, as are „\n“ and „\r“ alone.
            if std::mem::replace(&mut self.cr, byte == b'\r') && byte == b'\n' {
                continue;
            }
            if byte == b'\r' || byte == b'\n' {
                if self.line.is_empty() {
                    frames.push(std::mem::take(&mut self.lines));
                    self.size = 0;
                } else {
                    self.lines.push(std::mem::take(&mut self.line));
                }
            } else {
                self.line.push(byte);
            }
            self.size += 1;
            if self.size > self.max {
                return Err(rejected());
            }
        }
        if ended && !(self.line.is_empty() && self.lines.is_empty()) {
            return Err(rejected());
        }
        Ok(frames)
    }
}

fn rejected() -> ApiError {
    crate::mcp_client::unavailable()
}

/// A tool's name as the header `Mcp-Name` repeats it (protocol 2026-07-28): unchanged, and only what a header cannot
/// hold as `sentinel`.
pub(crate) fn mirrored(name: &str) -> String {
    let plain = name.bytes().all(|b| (32..127).contains(&b))
        && name.trim() == name
        && !(name.starts_with("=?base64?") && name.ends_with("?="));
    if plain {
        name.to_owned()
    } else {
        sentinel(name)
    }
}
pub(crate) fn sentinel(name: &str) -> String {
    format!("=?base64?{}?=", STANDARD.encode(name))
}

pub(crate) fn json(raw: &[u8]) -> Result<Value, ApiError> {
    Ok(lumen_engine::frames::json(raw)?)
}

pub(crate) fn inspect(raw: &[u8], known: &[String]) -> Result<Value, ApiError> {
    Ok(lumen_engine::frames::inspect(raw, known)?)
}

/// As `json`, for an exchange that may hold `max` bytes. Above `LIMIT` Lumen alone reads the bytes, with the one
/// parser that also uses them.
pub(crate) fn json_within(raw: &[u8], max: usize) -> Result<Value, ApiError> {
    if raw.len() <= LIMIT {
        return json(raw);
    }
    if raw.len() > max {
        return Err(rejected());
    }
    serde_json::from_slice(raw).map_err(|_| rejected())
}

/// As `inspect`, for an exchange that may hold `max` bytes.
pub(crate) fn inspect_within(raw: &[u8], known: &[String], max: usize) -> Result<Value, ApiError> {
    if raw.len() <= LIMIT {
        return inspect(raw, known);
    }
    let value = json_within(raw, max)?;
    if reflected(raw, known) || reflected(value.to_string().as_bytes(), known) {
        return Err(rejected());
    }
    Ok(value)
}

pub(crate) fn event<F>(
    lines: Vec<Vec<u8>>,
    known: &[String],
    alias: F,
) -> Result<(Vec<u8>, Option<Value>), ApiError>
where
    F: FnMut(&str) -> Result<String, ApiError>,
{
    if lines.iter().map(|line| line.len() + 1).sum::<usize>() <= LIMIT {
        return lumen_engine::frames::event(lines, known, alias);
    }
    large(lines, known)
}

/// A frame above `LIMIT`, which only `Events::within` lets through: an answer, so it keeps no id to resume at.
fn large(lines: Vec<Vec<u8>>, known: &[String]) -> Result<(Vec<u8>, Option<Value>), ApiError> {
    let (mut data, mut output) = (Vec::new(), Vec::new());
    for line in &lines {
        if line.starts_with(b"event:") && line.ends_with(b"endpoint") {
            return Err(rejected());
        }
        if let Some(value) = line.strip_prefix(b"data:") {
            data.push(value.strip_prefix(b" ").unwrap_or(value));
        }
        if !line.starts_with(b"id:") {
            output.extend_from_slice(line);
            output.push(b'\n');
        }
    }
    if reflected(&output, known) {
        return Err(rejected());
    }
    output.push(b'\n');
    let value = inspect_within(&data.join(&b'\n'), known, usize::MAX)?;
    Ok((output, Some(value)))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn a_tools_name_goes_into_the_header_as_the_protocol_has_it() {
        for plain in ["search_threads", "a.b/c-d", "two words"] {
            assert_eq!(mirrored(plain), plain);
        }
        // The examples of the specification.
        for (name, value) in [
            ("Hello, 世界", "=?base64?SGVsbG8sIOS4lueVjA==?="),
            (" padded ", "=?base64?IHBhZGRlZCA=?="),
            ("=?base64?literal?=", "=?base64?PT9iYXNlNjQ/bGl0ZXJhbD89?="),
        ] {
            assert_eq!(mirrored(name), value);
        }
    }
    #[test]
    fn larger_frames_keep_every_line_end_and_their_own_bound() {
        for end in ["\n", "\r\n", "\r"] {
            let long = "a".repeat(LIMIT);
            let input = [
                "id: upstream",
                "event: message",
                &format!("data: {{\"result\":\"{long}\"}}"),
                "",
                "",
            ]
            .join(end);
            let mut events = Events::within(2 * LIMIT);
            let mut frames = Vec::new();
            // Cut anywhere, also between the two bytes of a line end.
            for chunk in input.as_bytes().chunks(7) {
                frames.extend(
                    events
                        .push(chunk, false)
                        .unwrap_or_else(|_| panic!("frame")),
                );
            }
            assert!(events.push(&[], true).is_ok());
            assert_eq!(frames.len(), 1);
            let (raw, value) = event(frames.remove(0), &[], |_| Ok("alias".into()))
                .unwrap_or_else(|_| panic!("event"));
            assert!(raw.starts_with(b"event: message\ndata: ") && raw.ends_with(b"\n\n"));
            assert_eq!(value.map(|v| v["result"] == long.as_str()), Some(true));
        }
        assert!(
            Events::within(2 * LIMIT)
                .push(&vec![b'a'; 2 * LIMIT + 1], false)
                .is_err()
        );
        assert!(
            Events::default()
                .push(&vec![b'a'; LIMIT + 1], false)
                .is_err()
        );
        let secret = vec!["server-only".to_owned()];
        let body = format!("{{\"a\":\"server-only{}\"}}", "a".repeat(LIMIT));
        assert!(inspect_within(body.as_bytes(), &secret, 2 * LIMIT).is_err());
        assert!(inspect_within(body.as_bytes(), &[], 2 * LIMIT).is_ok());
        assert!(inspect_within(body.as_bytes(), &[], LIMIT).is_err());
    }
}
