//! Tags are derived from Markdown; draft edits retain every unrelated source byte.
use crate::{
    access::{Database, Scope},
    api::{ApiError, invalid},
};
use axum::{
    Json,
    extract::{Request, State},
    http::{Method, StatusCode},
};
use lumen_memory::unicode;
use saphyr_parser::{Event, Parser, ScalarStyle};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{
    collections::{BTreeMap, BTreeSet},
    ops::Range,
};

type DraftResult<T> = Result<T, &'static str>;
const PROPERTIES: &str = "Ungültige Notizeigenschaften.";
const ANCHOR: &str = "Verankerte Tags zuerst in unabhängige Werte umwandeln.";

pub(crate) fn identity(value: &str) -> DraftResult<String> {
    let value = unicode::tag_fold(
        value
            .trim_matches(unicode::whitespace)
            .trim_start_matches('#'),
    );
    if value.is_empty()
        || !value
            .chars()
            .all(|c| unicode::word(c) || matches!(c, '/' | '-'))
        || !value.chars().any(|c| !unicode::digit(c) && c != '/')
        || value.split('/').any(str::is_empty)
    {
        return Err("Ungültiger Tag.");
    }
    Ok(value)
}

pub(crate) struct Front {
    pub(crate) yaml: Range<usize>,
    pub(crate) end: usize,
}
pub(crate) fn front(text: &str) -> Option<Front> {
    let start = if text.starts_with("---\r\n") {
        5
    } else if text.starts_with("---\n") {
        4
    } else {
        return None;
    };
    for (offset, _) in text[start..].match_indices('\n') {
        let newline = start + offset;
        let line_start = newline + 1;
        let end = text[line_start..]
            .find('\n')
            .map(|n| line_start + n + 1)
            .unwrap_or(text.len());
        let line = &text[line_start..end];
        let content = if let Some(v) = line.strip_suffix('\n') {
            v.strip_suffix('\r').unwrap_or(v)
        } else {
            line
        };
        if (content.starts_with("---") || content.starts_with("..."))
            && content[3..].chars().all(|c| matches!(c, ' ' | '\t'))
        {
            return Some(Front {
                yaml: start..if text.as_bytes().get(newline.wrapping_sub(1)) == Some(&b'\r') {
                    newline - 1
                } else {
                    newline
                },
                end,
            });
        }
    }
    None
}

enum Kind {
    Scalar(String, bool),
    Sequence(Vec<usize>),
    Mapping(Vec<usize>),
}
struct Node {
    kind: Kind,
    source: Range<usize>,
    block: bool,
}
struct Metadata {
    nodes: Vec<Node>,
    pair: Option<(usize, usize)>,
    flow: bool,
}

fn metadata(text: &str) -> DraftResult<Metadata> {
    if text.chars().count() > 65536 {
        return Err("Notizeigenschaften sind zu groß.");
    }
    let offsets: Vec<_> = text
        .char_indices()
        .map(|(i, _)| i)
        .chain([text.len()])
        .collect();
    let mut nodes: Vec<Node> = Vec::new();
    let mut stack: Vec<usize> = Vec::new();
    let mut anchors = BTreeMap::new();
    let mut anchor_names = BTreeSet::new();
    let mut root = None;
    let mut documents = 0;
    for event in Parser::new_from_str(text) {
        let (event, span) = event.map_err(|_| PROPERTIES)?;
        let source = *offsets.get(span.start.index()).ok_or(PROPERTIES)?
            ..*offsets.get(span.end.index()).ok_or(PROPERTIES)?;
        let mut anchor = 0;
        let mut container = false;
        let node = match event {
            Event::DocumentStart(_) => {
                documents += 1;
                if documents > 1 {
                    return Err(PROPERTIES);
                }
                continue;
            }
            Event::MappingEnd | Event::SequenceEnd => {
                let id = stack.pop().ok_or(PROPERTIES)?;
                nodes[id].source.end = source.end;
                continue;
            }
            Event::Alias(id) => Some(*anchors.get(&id).ok_or(PROPERTIES)?),
            Event::Scalar(value, style, id, tag) => {
                anchor = id;
                let null = tag
                    .as_ref()
                    .map(|v| format!("{}{}", v.handle, v.suffix).ends_with(":null"))
                    .unwrap_or(
                        style == ScalarStyle::Plain
                            && matches!(value.as_ref(), "" | "~" | "null" | "Null" | "NULL"),
                    );
                nodes.push(Node {
                    kind: Kind::Scalar(value.into_owned(), null),
                    source,
                    block: matches!(style, ScalarStyle::Literal | ScalarStyle::Folded),
                });
                Some(nodes.len() - 1)
            }
            Event::SequenceStart(id, _) | Event::MappingStart(id, _) => {
                anchor = id;
                container = true;
                let kind = if matches!(event, Event::SequenceStart(..)) {
                    Kind::Sequence(Vec::new())
                } else {
                    Kind::Mapping(Vec::new())
                };
                nodes.push(Node {
                    kind,
                    source,
                    block: false,
                });
                Some(nodes.len() - 1)
            }
            _ => None,
        };
        if let Some(id) = node {
            if let Some(parent) = stack.last() {
                match &mut nodes[*parent].kind {
                    Kind::Sequence(children) | Kind::Mapping(children) => children.push(id),
                    _ => return Err(PROPERTIES),
                }
            } else if root.replace(id).is_some() {
                return Err(PROPERTIES);
            }
            if anchor > 0 {
                let mut header = &text[nodes[id].source.start..];
                if header.starts_with("!<") {
                    header = &header[header.find('>').ok_or(PROPERTIES)? + 1..];
                } else if header.starts_with('!') {
                    header = header.trim_start_matches(|c: char| !c.is_ascii_whitespace());
                }
                let header = header
                    .trim_start_matches([' ', '\t', '\r', '\n'])
                    .strip_prefix('&')
                    .ok_or(PROPERTIES)?;
                let length = header
                    .find(|c: char| {
                        c.is_ascii_whitespace() || matches!(c, ',' | '[' | ']' | '{' | '}')
                    })
                    .unwrap_or(header.len());
                let name = &header[..length];
                if name.is_empty()
                    || !name
                        .bytes()
                        .all(|c| c.is_ascii_alphanumeric() || matches!(c, b'_' | b'-'))
                    || !anchor_names.insert(name)
                {
                    return Err(PROPERTIES);
                }
                anchors.insert(anchor, id);
            }
            if container {
                stack.push(id);
            }
        }
    }
    let Some(root) = root else {
        return Ok(Metadata {
            nodes,
            pair: None,
            flow: false,
        });
    };
    let children = match &nodes[root].kind {
        Kind::Mapping(children) => children,
        Kind::Scalar(value, true) if value.is_empty() && nodes[root].source.is_empty() => {
            return Ok(Metadata {
                nodes,
                pair: None,
                flow: false,
            });
        }
        _ => return Err("Notizeigenschaften benötigen benannte Felder."),
    };
    let mut pair = None;
    for child in children.as_chunks::<2>().0 {
        if matches!(&nodes[child[0]].kind,Kind::Scalar(value,_) if value=="tags")
            && pair.replace((child[0], child[1])).is_some()
        {
            return Err("Das Tags-Feld ist mehrfach vorhanden.");
        }
    }
    let flow = text.as_bytes().get(nodes[root].source.start) == Some(&b'{');
    // The parser's block-scalar span starts at its indicator (`|` or `>`); an edit replaces the value from the colon on.
    if let Some((key, value)) = pair
        && nodes[value].block
        && nodes[value].source.start >= nodes[key].source.end
    {
        let mut start = nodes[key].source.end;
        for colon in [true, false] {
            loop {
                start += text[start..].len()
                    - text[start..]
                        .trim_start_matches([' ', '\t', '\r', '\n'])
                        .len();
                if text.as_bytes().get(start) != Some(&b'#') {
                    break;
                }
                start += text[start..].find('\n').ok_or(PROPERTIES)? + 1;
            }
            if colon {
                if text.as_bytes().get(start) != Some(&b':') {
                    return Err(PROPERTIES);
                }
                start += 1;
            }
        }
        nodes[value].source.start = start;
    }
    Ok(Metadata { nodes, pair, flow })
}

fn yaml_tags(meta: &Metadata) -> DraftResult<Vec<String>> {
    let Some((_, value)) = meta.pair else {
        return Ok(Vec::new());
    };
    let sequence = matches!(&meta.nodes[value].kind, Kind::Sequence(_));
    let ids = if let Kind::Sequence(ids) = &meta.nodes[value].kind {
        ids.clone()
    } else {
        vec![value]
    };
    let mut values = Vec::new();
    for id in ids {
        let Kind::Scalar(value, null) = &meta.nodes[id].kind else {
            return Err("Tags müssen Text oder eine Liste aus Text sein.");
        };
        if *null {
            continue;
        }
        if sequence {
            values.push(value.clone());
        } else {
            values.extend(value.split(',').map(str::to_owned));
        }
    }
    Ok(values)
}

pub(crate) fn mask(text: &str) -> String {
    let mut chars = text.as_bytes().to_vec();
    if let Some(front) = front(text) {
        chars[..front.end].fill(b' ');
    }
    let mut offset = 0;
    let mut fence: Option<(char, usize)> = None;
    for line in text.split_inclusive(|c| {
        matches!(
            c,
            '\n' | '\r' | '\u{b}' | '\u{c}' | '\u{1c}'
                ..='\u{1e}' | '\u{85}' | '\u{2028}' | '\u{2029}'
        )
    }) {
        let spaces = line.bytes().take_while(|c| *c == b' ').count();
        let content = &line[spaces.min(line.len())..];
        let first = content.chars().next();
        let count = first
            .map(|c| content.chars().take_while(|v| *v == c).count())
            .unwrap_or(0);
        let marker =
            spaces <= 3 && first.is_some_and(|c| matches!(c, '\u{60}' | '~')) && count >= 3;
        let was_fenced = fence.is_some();
        if marker {
            let ch = first.expect("marker");
            match fence {
                None => fence = Some((ch, count)),
                Some((opening, size))
                    if opening == ch
                        && count >= size
                        && content[count..]
                            .trim_matches(unicode::whitespace)
                            .is_empty() =>
                {
                    fence = None
                }
                _ => {}
            }
        }
        if was_fenced || marker {
            chars[offset..offset + line.len()].fill(b' ');
        }
        offset += line.len();
    }
    // A suffix maximum implements the existing greedy backreference without regex backtracking.
    let mut runs: Vec<Range<usize>> = Vec::new();
    let mut i = 0;
    let mut link_boundary: Option<(usize, bool)> = None;
    while i < chars.len() {
        if chars[i] == 0x60 {
            let start = i;
            while i < chars.len() && chars[i] == 0x60 {
                i += 1;
            }
            runs.push(start..i);
        } else {
            i += 1;
        }
    }
    let mut suffix = vec![0; runs.len() + 1];
    for i in (0..runs.len()).rev() {
        suffix[i] = suffix[i + 1].max(runs[i].len());
    }
    let mut i = 0;
    while i < chars.len() {
        let end = if chars[i] == 0x60 {
            let run = runs.partition_point(|r| r.end <= i);
            let size = runs[run].end - i;
            let length = size.min(suffix[run + 1].max(size / 2));
            if length == 0 {
                None
            } else if size - length >= length {
                Some(i + 2 * length)
            } else {
                runs[run + 1..]
                    .iter()
                    .find(|r| r.len() >= length)
                    .map(|r| r.start + length)
            }
        } else if chars[i..].starts_with(b"](") {
            if link_boundary.is_none_or(|(end, _)| end < i + 2) {
                let end = chars[i + 2..]
                    .iter()
                    .position(|c| matches!(c, b')' | b'\n'))
                    .map(|n| i + 2 + n)
                    .unwrap_or(chars.len());
                link_boundary = Some((end, chars.get(end) == Some(&b')')));
            }
            link_boundary
                .filter(|(_, closing)| *closing)
                .map(|(end, _)| end + 1)
        } else {
            None
        };
        if let Some(end) = end {
            chars[i..end].fill(b' ');
            i = end;
        } else {
            i += 1;
        }
    }
    String::from_utf8(chars).expect("only complete Unicode spans are masked")
}

fn tokens(text: &str) -> Vec<(Range<usize>, String)> {
    let masked = mask(text);
    let mut result = Vec::new();
    let mut previous = None;
    let mut chars = masked.char_indices().peekable();
    while let Some((start, ch)) = chars.next() {
        if ch == '#' && previous.is_none_or(|c| !unicode::word(c) && !matches!(c, '/' | '#' | '\\'))
        {
            let mut end = start + 1;
            while let Some(&(index, c)) = chars.peek() {
                if !unicode::word(c) && !matches!(c, '/' | '-') {
                    break;
                }
                end = index + c.len_utf8();
                previous = Some(c);
                chars.next();
            }
            if end > start + 1 {
                result.push((start..end, masked[start + 1..end].to_owned()));
                continue;
            }
        }
        previous = Some(ch);
    }
    result
}

pub(crate) fn tags(text: &str) -> Vec<String> {
    let mut values: Vec<_> = tokens(text).into_iter().map(|(_, v)| v).collect();
    if let Some(front) = front(text)
        && let Ok(meta) = metadata(&text[front.yaml])
        && let Ok(more) = yaml_tags(&meta)
    {
        values.extend(more);
    }
    values
        .into_iter()
        .filter_map(|v| identity(&v).ok())
        .collect::<BTreeSet<_>>()
        .into_iter()
        .take(100)
        .collect()
}
fn array(values: &BTreeSet<String>) -> String {
    format!(
        "[{}]",
        values
            .iter()
            .map(|v| serde_json::to_string(v).expect("string"))
            .collect::<Vec<_>>()
            .join(", ")
    )
}
fn tag_range(
    text: &str,
    front: &Front,
    meta: &Metadata,
    key: usize,
    value: usize,
) -> DraftResult<Range<usize>> {
    let key = &meta.nodes[key].source;
    let value = &meta.nodes[value].source;
    if value.start < key.end
        || text[front.yaml.start + key.end..(front.yaml.start + value.start + 1).min(text.len())]
            .contains('&')
    {
        return Err(ANCHOR);
    }
    Ok(front.yaml.start + value.start..front.yaml.start + value.end)
}
fn add(text: &str, tag: &str) -> DraftResult<String> {
    let tag = identity(tag)?;
    let current = tags(text);
    if current.contains(&tag) {
        return Ok(text.to_owned());
    }
    if current.len() >= 100 {
        return Err("Maximal 100 Tags pro Notiz.");
    }
    let Some(front) = front(text) else {
        if text.starts_with("---\n") {
            return Err(PROPERTIES);
        }
        return Ok(format!(
            "---\ntags: {}\n---\n{text}",
            array(&BTreeSet::from([tag]))
        ));
    };
    let meta = metadata(&text[front.yaml.clone()])?;
    if let Some((key, value)) = meta.pair {
        let changed = yaml_tags(&meta)?
            .iter()
            .map(|v| identity(v))
            .chain([Ok(tag)])
            .collect::<DraftResult<BTreeSet<_>>>()?;
        let range = tag_range(text, &front, &meta, key, value)?;
        let suffix = if text[range.clone()].ends_with('\n') {
            "\n"
        } else {
            ""
        };
        let padding = if text[..range.start].ends_with(':') {
            " "
        } else {
            ""
        };
        Ok(format!(
            "{}{padding}{}{suffix}{}",
            &text[..range.start],
            array(&changed),
            &text[range.end..]
        ))
    } else {
        if meta.flow {
            return Err("Tags in kompakten Notizeigenschaften zuerst im Quelltext anlegen.");
        }
        Ok(format!(
            "{}tags: {}\n{}",
            &text[..front.yaml.start],
            array(&BTreeSet::from([tag])),
            &text[front.yaml.start..]
        ))
    }
}
fn remove(text: &str, tag: &str) -> DraftResult<String> {
    let old = identity(tag)?;
    let mut edits: Vec<(Range<usize>, String)> = Vec::new();
    if let Some(front) = front(text) {
        let meta = metadata(&text[front.yaml.clone()])?;
        if let Some((key, value)) = meta.pair {
            let range = tag_range(text, &front, &meta, key, value)?;
            let current = yaml_tags(&meta)?
                .iter()
                .map(|v| identity(v))
                .collect::<DraftResult<BTreeSet<_>>>()?;
            let changed = current
                .iter()
                .filter(|v| **v != old)
                .cloned()
                .collect::<BTreeSet<_>>();
            if changed != current {
                let suffix = if text[range.clone()].ends_with('\n') {
                    "\n"
                } else {
                    ""
                };
                edits.push((range, format!("{}{suffix}", array(&changed))));
            }
        }
    }
    for (range, value) in tokens(text) {
        if identity(&value).is_ok_and(|v| v == old) {
            edits.push((range, String::new()));
        }
    }
    edits.sort_unstable_by_key(|(r, _)| r.start);
    let mut result = String::with_capacity(text.len());
    let mut offset = 0;
    for (range, value) in edits {
        result.push_str(&text[offset..range.start]);
        result.push_str(&value);
        offset = range.end;
    }
    result.push_str(&text[offset..]);
    Ok(result)
}

pub(crate) fn search_terms(query: &str) -> DraftResult<(String, Vec<String>)> {
    let mut words = Vec::new();
    let mut selected = Vec::new();
    for word in query.split(unicode::whitespace).filter(|v| !v.is_empty()) {
        if word.starts_with('#') && word.len() > 1 {
            selected.push(identity(word)?);
        } else {
            words.push(word);
        }
    }
    Ok((
        if selected.is_empty() {
            query.to_owned()
        } else {
            words.join(" ")
        },
        selected,
    ))
}
pub(crate) fn matches_tags(values: &[String], selected: &[String]) -> bool {
    selected.iter().all(|wanted| {
        values.iter().any(|tag| {
            tag == wanted
                || tag
                    .strip_prefix(wanted)
                    .is_some_and(|suffix| suffix.starts_with('/'))
        })
    })
}

#[derive(Deserialize)]
struct Draft {
    body: String,
    #[serde(default)]
    tag: String,
    action: String,
}
pub(crate) async fn draft(
    State(db): State<Database>,
    request: Request,
) -> Result<Json<Value>, ApiError> {
    let (headers, value, slot) = crate::notes::browser_input(&db, request).await?;
    let draft: Draft = serde_json::from_value(value).map_err(|_| invalid())?;
    if draft.body.chars().count() > 200000
        || draft.tag.chars().count() > 200
        || !matches!(draft.action.as_str(), "list" | "add" | "remove")
    {
        return Err(invalid());
    }
    let result = tokio::task::spawn_blocking(move || {
        let _slot = slot;
        let text = match draft.action.as_str() {
            "add" => add(&draft.body, &draft.tag)?,
            "remove" => remove(&draft.body, &draft.tag)?,
            _ => draft.body,
        };
        if text.chars().count() > 200000 {
            return Err("Die Notiz ist zu groß.");
        }
        let values = tags(&text);
        Ok(json!({"body":text,"tags":values}))
    })
    .await
    .map_err(|_| {
        ApiError(
            StatusCode::INTERNAL_SERVER_ERROR,
            "Notiz konnte nicht verarbeitet werden.",
        )
    })?
    .map_err(|message| ApiError(StatusCode::UNPROCESSABLE_ENTITY, message))?;
    db.begin(&headers, &Method::POST, Scope::Area("notes"))
        .await?
        .commit()
        .await?;
    Ok(Json(result))
}
