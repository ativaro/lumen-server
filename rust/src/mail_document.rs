//! One sanitized source for editable HTML and its plain-text alternative.
use crate::api::{ApiError, invalid};
use html5ever::{
    tendril::StrTendril,
    tokenizer::{BufferQueue, TagKind, Token, TokenSink, TokenSinkResult, Tokenizer},
};
use std::{cell::RefCell, collections::BTreeSet};
use uuid::Uuid;

pub(crate) fn escape(value: &str) -> String {
    value
        .replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
        .replace('\'', "&#x27;")
}

#[derive(Default)]
pub(crate) struct Document {
    pub html: String,
    pub text: String,
    pub images: BTreeSet<Uuid>,
    stack: Vec<String>,
    nodes: usize,
    invalid: bool,
    english: bool,
    /// Whether the text says where each link leads (`linked`), and the open link: its target and where its words begin.
    links: bool,
    link: Option<(String, usize)>,
}
struct Sink(RefCell<Document>);

fn void(tag: &str) -> bool {
    matches!(tag, "br" | "hr" | "img")
}

impl Document {
    fn close(&mut self, tag: &str) {
        if void(tag) {
            return;
        }
        if self.stack.pop().as_deref() != Some(tag) {
            self.invalid = true;
            return;
        }
        self.html.push_str(&format!("</{tag}>"));
        if tag == "a"
            && self.links
            && let Some((href, start)) = self.link.take()
        {
            // An address that already stands as the words needs no second time.
            let words = self.text[start..].trim();
            if words != href && words != href.strip_prefix("mailto:").unwrap_or(&href) {
                self.text.push_str(&format!(" ({href})"));
            }
        }
        if matches!(
            tag,
            "p" | "img" | "blockquote" | "pre" | "h1" | "h2" | "h3" | "h4" | "h5" | "h6"
        ) {
            self.text.push_str(if self.stack.iter().any(|s| s == "li") {
                "\n"
            } else {
                "\n\n"
            });
        } else if tag == "li" && !self.text.ends_with('\n') {
            self.text.push('\n');
        }
    }
}

impl TokenSink for Sink {
    type Handle = ();
    fn process_token(&self, token: Token, _: u64) -> TokenSinkResult<()> {
        let mut doc = self.0.borrow_mut();
        if doc.invalid {
            return TokenSinkResult::Continue;
        }
        match token {
            Token::TagToken(tag) => {
                let name = tag.name.as_ref();
                if tag.kind == TagKind::EndTag {
                    doc.close(name);
                    return TokenSinkResult::Continue;
                }
                doc.nodes += 1;
                if doc.nodes > 10000
                    || !matches!(
                        name,
                        "p" | "br"
                            | "strong"
                            | "em"
                            | "u"
                            | "s"
                            | "a"
                            | "ul"
                            | "ol"
                            | "li"
                            | "img"
                            | "blockquote"
                            | "pre"
                            | "code"
                            | "h1"
                            | "h2"
                            | "h3"
                            | "h4"
                            | "h5"
                            | "h6"
                            | "hr"
                    )
                {
                    doc.invalid = true;
                    return TokenSinkResult::Continue;
                }
                let attr = |key: &str| {
                    tag.attrs
                        .iter()
                        .find(|a| &*a.name.local == key)
                        .map(|a| a.value.as_ref())
                };
                let mut attributes = String::new();
                if name == "a" {
                    let href = attr("href").unwrap_or("");
                    let valid = !href.chars().any(|c| c < ' ')
                        && reqwest::Url::parse(href).is_ok_and(|u| {
                            u.scheme() == "mailto"
                                || matches!(u.scheme(), "http" | "https") && u.has_host()
                        });
                    if !valid {
                        doc.invalid = true;
                        return TokenSinkResult::Continue;
                    }
                    attributes = format!(" href=\"{}\"", escape(href));
                    doc.link = Some((href.to_owned(), doc.text.len()));
                } else if name == "img" {
                    let src = attr("src").unwrap_or("");
                    let identity = src
                        .strip_prefix("cid:")
                        .and_then(|v| v.strip_suffix("@lumen.invalid"));
                    let id = identity
                        .and_then(|v| v.parse::<Uuid>().ok())
                        .filter(|id| Some(id.to_string()).as_deref() == identity);
                    let Some(id) = id else {
                        doc.invalid = true;
                        return TokenSinkResult::Continue;
                    };
                    let alt = attr("alt")
                        .map(str::to_owned)
                        .unwrap_or_else(|| crate::english::say(doc.english, "Bild"))
                        .chars()
                        .take(300)
                        .collect::<String>();
                    doc.images.insert(id);
                    attributes = format!(" src=\"{}\" alt=\"{}\"", escape(src), escape(&alt));
                    let label = crate::english::say(doc.english, "Bild");
                    doc.text.push_str(&format!("[{label}: {alt}]"));
                }
                doc.html.push_str(&format!("<{name}{attributes}>"));
                if void(name) {
                    doc.text.push_str(if name == "br" { "\n" } else { "\n\n" });
                } else {
                    doc.stack.push(name.to_owned());
                }
                if tag.self_closing && !void(name) {
                    doc.close(name);
                }
            }
            Token::CharacterTokens(text) => {
                doc.html.push_str(&escape(&text));
                doc.text.push_str(&text);
            }
            Token::ParseError(error) if error == "Duplicate attribute" => doc.invalid = true,
            _ => {}
        }
        TokenSinkResult::Continue
    }
}

pub(crate) fn document(raw: &str, english: bool) -> Result<Document, ApiError> {
    parse(raw, english, false)
}

/// The plain text with the target behind each link, „der Vertrag (https://…)“: how a model reads a text whose links a
/// new plain text would otherwise lose without anybody knowing. Never stored.
pub(crate) fn linked(raw: &str, english: bool) -> Result<String, ApiError> {
    parse(raw, english, true).map(|doc| doc.text)
}

fn parse(raw: &str, english: bool, links: bool) -> Result<Document, ApiError> {
    if raw.contains('\0') || raw.chars().count() > 180000 {
        return Err(invalid());
    }
    let input = BufferQueue::default();
    input.push_back(StrTendril::from_slice(raw));
    let tokenizer = Tokenizer::new(
        Sink(RefCell::new(Document {
            english,
            links,
            ..Default::default()
        })),
        Default::default(),
    );
    let _ = tokenizer.feed(&input);
    tokenizer.end();
    let mut doc = tokenizer.sink.0.into_inner();
    if doc.invalid || !doc.stack.is_empty() {
        return Err(invalid());
    }
    if doc.text.ends_with("\n\n") {
        doc.text.truncate(doc.text.len() - 2);
    }
    if doc.text.chars().count() > 60000 {
        return Err(invalid());
    }
    Ok(doc)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn image_labels_follow_the_language_but_alt_text_stays_verbatim() {
        let id = Uuid::nil();
        let html = format!(
            "<p>[Bild: eigener Text]</p><img src='cid:{id}@lumen.invalid' alt='Quellen &amp; Bild'>"
        );
        for (english, label) in [(true, "Image"), (false, "Bild")] {
            let doc = document(&html, english).unwrap_or_else(|_| panic!("valid image"));
            assert_eq!(
                doc.text,
                format!("[Bild: eigener Text]\n\n[{label}: Quellen & Bild]")
            );
            assert!(doc.html.contains("alt=\"Quellen &amp; Bild\""));
            assert_eq!(doc.images, BTreeSet::from([id]));
            let unnamed = document(&format!("<img src='cid:{id}@lumen.invalid'>"), english)
                .unwrap_or_else(|_| panic!("valid image"));
            assert_eq!(unnamed.text, format!("[{label}: {label}]"));
        }
    }

    #[test]
    fn html_and_text_share_paragraphs_lists_and_links() {
        let html = "<p>Hallo <strong>Lea</strong></p><p></p><p>Bis <em>morgen</em>.</p>";
        let doc = document(html, false).unwrap_or_else(|_| panic!("valid document"));
        assert_eq!(doc.html, html);
        assert_eq!(doc.text, "Hallo Lea\n\n\n\nBis morgen.");
        let doc=document("<ul><li><p>Punkt A</p></li><li><p>Punkt B</p></li></ul><p><a href='https://example.test/?a=1&amp;b=2'>Quelle</a></p>", false).unwrap_or_else(|_|panic!("valid list"));
        assert_eq!(doc.text, "Punkt A\nPunkt B\nQuelle");
        assert!(
            doc.html
                .contains("href=\"https://example.test/?a=1&amp;b=2\"")
        );
    }
    #[test]
    fn active_external_and_ambiguous_markup_is_rejected() {
        for html in [
            "<script>alert(1)</script>",
            "<img src='https://tracker.example.test'>",
            "<a href='javascript:alert(1)'>x</a>",
            "<p><strong>x</p></strong>",
            "<p>x",
            "<a href='mailto:a@test' href='https://b.test'>x</a>",
            "<p>\0</p>",
        ] {
            assert!(document(html, false).is_err(), "{html}");
        }
        let id = Uuid::nil();
        let doc = document(
            &format!("<img src='cid:{id}@lumen.invalid' alt='A &amp; B'>"),
            false,
        )
        .unwrap_or_else(|_| panic!("inline image"));
        assert_eq!(doc.images, BTreeSet::from([id]));
        assert_eq!(doc.text, "[Bild: A & B]");
        assert!(document(&"x".repeat(60001), false).is_err());
        assert!(document(&"<br>".repeat(10001), false).is_err());
    }
}
