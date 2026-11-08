//! Text and public image references only; this parser never loads remote content.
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
    text: String,
    images: Vec<Value>,
    hidden: bool,
}
struct Sink(RefCell<Content>);
impl TokenSink for Sink {
    type Handle = ();
    fn process_token(&self, token: Token, _: u64) -> TokenSinkResult<()> {
        let mut content = self.0.borrow_mut();
        match token {
            Token::TagToken(tag) => {
                let name = tag.name.as_ref();
                if matches!(name, "script" | "style") {
                    content.hidden = tag.kind == TagKind::StartTag;
                    if content.hidden {
                        return TokenSinkResult::RawData(if name == "script" {
                            RawKind::ScriptData
                        } else {
                            RawKind::Rawtext
                        });
                    }
                } else if tag.kind == TagKind::StartTag {
                    if matches!(name, "br" | "p" | "div" | "li") {
                        content.text.push('\n');
                    }
                    if name == "img" && !content.hidden && content.images.len() < 20 {
                        let attr = |key: &str| {
                            tag.attrs
                                .iter()
                                .find(|a| a.name.local.as_ref() == key)
                                .map(|a| a.value.as_ref())
                                .unwrap_or("")
                        };
                        if let Some(src) = image_url(attr("src")) {
                            content.images.push(json!({"src":src,"alt":attr("alt").chars().take(500).collect::<String>()}));
                        }
                    }
                }
            }
            Token::CharacterTokens(text) if !content.hidden => content.text.push_str(&text),
            _ => {}
        }
        TokenSinkResult::Continue
    }
}

pub(crate) fn image_url(raw: &str) -> Option<String> {
    if raw.chars().count() > 2048 || raw.chars().any(|c| c < '!' || c == '\u{7f}') {
        return None;
    }
    let mut url = reqwest::Url::parse(raw).ok()?;
    // Reject even empty user-info and backslashes before the URL parser normalizes them.
    let authority = raw.split_once("://")?.1.split(['/', '?', '#']).next()?;
    if url.scheme() != "https"
        || !url.has_host()
        || authority.contains('@')
        || raw.contains('\\')
        || url.port().is_some_and(|p| p != 443)
    {
        return None;
    }
    url.set_fragment(None);
    let host = url.host_str()?;
    let rest = raw
        .split_once("://")?
        .1
        .strip_prefix(authority)?
        .split('#')
        .next()?;
    let (path, query) = rest
        .split_once('?')
        .map_or((rest, None), |(p, q)| (p, Some(q)));
    let quote = |value: &str, query: bool| {
        value
            .as_bytes()
            .iter()
            .map(|b| {
                if b.is_ascii_alphanumeric()
                    || b"/%:@!$&'()*+,;=-._~".contains(b)
                    || (query && *b == b'?')
                {
                    (*b as char).to_string()
                } else {
                    format!("%{b:02X}")
                }
            })
            .collect::<String>()
    };
    let mut result = format!(
        "https://{host}{}",
        quote(if path.is_empty() { "/" } else { path }, false)
    );
    if let Some(query) = query.filter(|q| !q.is_empty()) {
        result.push('?');
        result.push_str(&quote(query, true));
    }
    (result.len() <= 2048).then_some(result)
}

pub(crate) fn extract(html: &str) -> (String, Vec<Value>) {
    let input = BufferQueue::default();
    input.push_back(StrTendril::from_slice(html));
    let tokenizer = Tokenizer::new(Sink(RefCell::new(Content::default())), Default::default());
    let _ = tokenizer.feed(&input);
    tokenizer.end();
    let result = tokenizer.sink.0.into_inner();
    (result.text, result.images)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn hidden_text_entities_and_images() {
        let (text, images) = extract(
            "<script>bad<img src='https://bad.test/a'></script><style>x</style><p>Hi &amp; bye<br>Yes<img src='https://good.test/a#frag' alt='A &amp; B'><img src='https://@bad.test/a'><img src='http://bad.test/a'>",
        );
        assert_eq!(text, "\nHi & bye\nYes");
        assert_eq!(
            images,
            json!([{"src":"https://good.test/a","alt":"A & B"}])
                .as_array()
                .unwrap()
                .clone()
        );
    }
    #[test]
    fn links_keep_original_path_and_encode_unicode() {
        assert_eq!(
            image_url("https://EXAMPLE.test:443/a/../ä?x=ö#part").as_deref(),
            Some("https://example.test/a/../%C3%A4?x=%C3%B6")
        );
    }
}
