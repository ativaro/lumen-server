//! Preserve a forwarded original without scripts, forms, or active CSS.
use crate::mail_document::escape;
use html5ever::{
    tendril::StrTendril,
    tokenizer::{
        BufferQueue, TagKind, Token, TokenSink, TokenSinkResult, Tokenizer, states::RawKind,
    },
};
use serde_json::{Value, json};
use std::cell::RefCell;

#[derive(Default)]
struct Content {
    html: String,
    stack: Vec<String>,
    skip: Vec<String>,
    css: Option<String>,
    nodes: usize,
    invalid: bool,
}
struct Sink(RefCell<Content>);

fn void(name: &str) -> bool {
    matches!(name, "br" | "hr" | "img")
}
fn allowed(name: &str) -> bool {
    "a abbr address article b blockquote br caption center code dd div dl dt em figcaption figure font h1 h2 h3 h4 h5 h6 hr header footer i img li main nav ol p pre section s small span strong style sub sup table tbody td tfoot th thead tr u ul".split_whitespace().any(|v|v==name)
}
fn style(value: &str) -> Option<String> {
    let lower = value.to_lowercase();
    if ["@import", "expression", "behavior", "-moz-binding", "\\"]
        .iter()
        .any(|v| lower.contains(v))
        || lower
            .match_indices("url")
            .any(|(i, _)| lower[i + 3..].trim_start().starts_with('('))
    {
        return None;
    }
    Some(value.replace('<', "\\3c "))
}
fn url(value: &str, image: bool) -> bool {
    if value.chars().any(|c| c < ' ') {
        return false;
    }
    reqwest::Url::parse(value).is_ok_and(|v| {
        v.username().is_empty()
            && v.password().is_none()
            && if v.scheme() == "mailto" {
                !image
            } else {
                matches!(v.scheme(), "http" | "https") && v.has_host()
            }
    })
}
impl Content {
    fn close(&mut self, tag: &str) {
        if let Some(index) = self.skip.iter().position(|v| v == tag) {
            self.skip.truncate(index);
            return;
        }
        if !self.skip.is_empty() {
            return;
        }
        if tag == "style" {
            if let Some(css) = self.css.take().and_then(|v| style(&v)) {
                self.html.push_str(&format!("<style>{css}</style>"));
            }
        } else if self.stack.iter().any(|v| v == tag) {
            while let Some(current) = self.stack.pop() {
                self.html.push_str(&format!("</{current}>"));
                if current == tag {
                    break;
                }
            }
        }
    }
}
impl TokenSink for Sink {
    type Handle = ();
    fn process_token(&self, token: Token, _: u64) -> TokenSinkResult<()> {
        let mut out = self.0.borrow_mut();
        if out.invalid {
            return TokenSinkResult::Continue;
        }
        match token {
            Token::TagToken(tag) => {
                let name = tag.name.as_ref();
                if tag.kind == TagKind::EndTag {
                    out.close(name);
                    return TokenSinkResult::Continue;
                }
                out.nodes += 1;
                if out.nodes > 30000 || out.stack.len() + out.skip.len() > 60 {
                    out.invalid = true;
                    return TokenSinkResult::Continue;
                }
                if !out.skip.is_empty()
                    || matches!(
                        name,
                        "applet"
                            | "audio"
                            | "button"
                            | "embed"
                            | "form"
                            | "iframe"
                            | "math"
                            | "noscript"
                            | "object"
                            | "script"
                            | "select"
                            | "svg"
                            | "template"
                            | "textarea"
                            | "video"
                    )
                {
                    if !matches!(name, "br" | "hr" | "img" | "input" | "embed") {
                        out.skip.push(name.to_owned());
                    }
                    if tag.self_closing {
                        out.close(name);
                    }
                    return if name == "script" {
                        TokenSinkResult::RawData(RawKind::ScriptData)
                    } else {
                        TokenSinkResult::Continue
                    };
                }
                if !allowed(name) {
                    return TokenSinkResult::Continue;
                }
                if name == "style" {
                    out.css = Some(String::new());
                    return TokenSinkResult::RawData(RawKind::Rawtext);
                }
                let mut attributes = String::new();
                for attr in &tag.attrs {
                    let key = &*attr.name.local;
                    let value = attr.value.as_ref();
                    let safe=if "class id title align valign width height bgcolor border cellpadding cellspacing colspan rowspan color face size dir lang".split_whitespace().any(|v|v==key)
                        || key=="alt" && name=="img" || key=="href" && name=="a" && url(value,false)
                        || key=="src" && name=="img" && url(value,true) {Some(value.to_owned())}
                        else if key=="style" {style(value)} else {None};
                    if let Some(value) = safe {
                        attributes.push_str(&format!(" {key}=\"{}\"", escape(&value)));
                    }
                }
                out.html.push_str(&format!("<{name}{attributes}>"));
                if !void(name) {
                    out.stack.push(name.to_owned());
                }
                if tag.self_closing && !void(name) {
                    out.close(name);
                }
            }
            Token::CharacterTokens(value) if out.skip.is_empty() => {
                if let Some(css) = &mut out.css {
                    css.push_str(&value);
                } else {
                    out.html.push_str(&escape(&value.replace('\0', "")));
                }
            }
            _ => {}
        }
        TokenSinkResult::Continue
    }
}

fn compact_blank_lines(value: &str) -> String {
    let mut out = String::new();
    let bytes = value.as_bytes();
    let mut start = 0;
    let mut i = 0;
    while i < bytes.len() {
        if bytes[i] != b'\n' {
            i += 1;
            continue;
        }
        let mut j = i + 1;
        let mut last = i;
        let mut count = 1;
        while j < bytes.len() && matches!(bytes[j], b' ' | b'\t' | b'\n') {
            if bytes[j] == b'\n' {
                last = j;
                count += 1;
            }
            j += 1;
        }
        if count >= 3 {
            out.push_str(&value[start..i]);
            out.push_str("\n\n");
            i = last + 1;
            start = i;
        } else {
            i += 1;
        }
    }
    out.push_str(&value[start..]);
    out.trim().to_owned()
}
pub(crate) fn snapshot(source: &Value) -> Value {
    let raw = source["body_html"]
        .as_str()
        .unwrap_or("")
        .chars()
        .take(120000)
        .collect::<String>();
    let input = BufferQueue::default();
    input.push_back(StrTendril::from_slice(&raw));
    let parser = Tokenizer::new(Sink(RefCell::new(Content::default())), Default::default());
    let _ = parser.feed(&input);
    parser.end();
    let mut out = parser.sink.0.into_inner();
    while let Some(tag) = out.stack.pop() {
        out.html.push_str(&format!("</{tag}>"));
    }
    let mut result = serde_json::Map::new();
    for key in [
        "reference_id",
        "account_id",
        "subject",
        "sender",
        "to",
        "sent",
    ] {
        result.insert(key.into(), json!(source[key].as_str().unwrap_or("")));
    }
    result.insert(
        "body".into(),
        json!(compact_blank_lines(
            &source["body"].as_str().unwrap_or("").replace("\r\n", "\n")
        )),
    );
    result.insert(
        "body_html".into(),
        json!(if out.invalid { String::new() } else { out.html }),
    );
    result.insert(
        "external_images".into(),
        source
            .get("external_images")
            .cloned()
            .unwrap_or_else(|| json!([])),
    );
    result.insert(
        "truncated".into(),
        json!(source["truncated"].as_bool().unwrap_or(false)),
    );
    Value::Object(result)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn original_layout_keeps_tables_but_removes_active_content() {
        let input = json!({"body":" A\n \n\t\nB ","body_html":"<style>.body{color:red}</style><table width='600'><tr><td><p>Text</p><img src='https://example.test/a.png' onerror='bad()'><script>bad()</script><form>hidden</form></td></tr></table>"});
        let value = snapshot(&input);
        let html = value["body_html"].as_str().unwrap();
        assert!(html.contains("<table width=\"600\">") && html.contains(".body{color:red}"));
        assert!(html.contains("src=\"https://example.test/a.png\""));
        assert!(!html.contains("script") && !html.contains("bad()") && !html.contains("hidden"));
        assert_eq!(value["body"], "A\n\nB");
    }
    #[test]
    fn css_and_url_side_channels_are_removed() {
        for css in [
            "background:url(https://evil.test)",
            "@import 'https://evil.test';",
            "width:expression(x)",
            "color:\\72 ed",
        ] {
            assert!(style(css).is_none());
        }
        assert!(!url("javascript:alert(1)", false));
        assert!(!url("https://u:p@example.test", true));
        let value = snapshot(
            &json!({"body_html":"<p style='background:URL (x)'>Hi<a href='javascript:bad()'>there</a><svg><script>hidden</script></svg>!</p>"}),
        );
        assert_eq!(value["body_html"], "<p>Hi<a>there</a>!</p>");
    }
}
