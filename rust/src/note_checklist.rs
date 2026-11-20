//! Checklist items of a note: one reading for the list counter, the open-items view and ticking.
use serde_json::{Value, json};

/// The byte offset of the state character of a Markdown task item on `line`.
fn item(line: &str) -> Option<usize> {
    let mut rest = line.trim_start_matches([' ', '\t']);
    while let Some(quoted) = rest.strip_prefix('>') {
        rest = quoted.trim_start_matches([' ', '\t']);
    }
    let digits = rest.bytes().take_while(u8::is_ascii_digit).count();
    rest = match rest.as_bytes().get(digits) {
        Some(b'.' | b')') if (1..=9).contains(&digits) => &rest[digits + 1..],
        Some(b'-' | b'*' | b'+') if digits == 0 => &rest[1..],
        _ => return None,
    };
    let spaced = rest.trim_start_matches([' ', '\t']);
    if spaced.len() == rest.len() {
        return None;
    }
    let bytes = spaced.as_bytes();
    if bytes.len() < 3
        || bytes[0] != b'['
        || !matches!(bytes[1], b' ' | b'x' | b'X')
        || bytes[2] != b']'
        || bytes
            .get(3)
            .is_some_and(|next| !matches!(next, b' ' | b'\t' | b'\r'))
    {
        return None;
    }
    Some(line.len() - spaced.len() + 1)
}

/// Every task item with text, as (line index, state offset in `text`, done, item text).
/// Front matter, fenced code, inline code and link targets are not items; boxes without
/// text (as templates leave them) do not count.
fn items(text: &str) -> Vec<(usize, usize, bool, &str)> {
    // The mask blanks those spans, line ends included, and keeps every byte offset: lines are
    // counted in the note itself and each line's range is then read from the mask.
    let masked = crate::note_tags::mask(text);
    let mut start = 0;
    let mut found = Vec::new();
    for (index, line) in text.split('\n').enumerate() {
        let end = start + line.len();
        if let Some(state) = item(&masked[start..end]) {
            let label = line[state + 2..].trim();
            if !label.is_empty() {
                found.push((index, start + state, line.as_bytes()[state] != b' ', label));
            }
        }
        start = end + 1;
    }
    found
}

/// `{done,total,open:[{line,text}]}` for a note body.
pub(crate) fn summary(text: &str) -> Value {
    let items = items(text);
    let open: Vec<Value> = items
        .iter()
        .filter(|item| !item.2)
        .map(|item| json!({"line":item.0,"text":item.3}))
        .collect();
    json!({"done":items.len()-open.len(),"total":items.len(),"open":open})
}

/// The body with the task item on `line` ticked or unticked; `None` when that line is no item.
pub(crate) fn set(text: &str, line: usize, done: bool) -> Option<String> {
    let (_, state, _, _) = items(text).into_iter().find(|item| item.0 == line)?;
    let mut body = text.to_owned();
    body.replace_range(state..state + 1, if done { "x" } else { " " });
    Some(body)
}

#[cfg(test)]
mod tests {
    use super::*;

    const NOTE: &str = "---\ntags: [a]\n---\n# 2026-10-21\n\n## Heute wichtig\n\n- [ ] Einkauf planen\n- [x] Sicherung prüfen\n- [ ] \n  1. [ ] Unterpunkt mit `- [ ] Code`\n> * [X] Zitat\n\n```\n- [ ] im Codeblock\n```\n- [ ](https://example.org)\n-[ ] kein Punkt\n- [ ]ohne Abstand\n";

    #[test]
    fn counts_items_with_text_outside_code_and_front_matter() {
        assert_eq!(
            summary(NOTE),
            json!({"done":2,"total":4,"open":[
                {"line":7,"text":"Einkauf planen"},
                {"line":10,"text":"Unterpunkt mit `- [ ] Code`"}]})
        );
        assert_eq!(summary(""), json!({"done":0,"total":0,"open":[]}));
    }

    #[test]
    fn ticks_exactly_one_line_and_refuses_other_lines() {
        let ticked = set(NOTE, 7, true).expect("open item");
        assert_eq!(ticked.replace("- [x] Einkauf", "- [ ] Einkauf"), NOTE);
        assert_eq!(set(&ticked, 7, false).as_deref(), Some(NOTE));
        assert_eq!(
            set(NOTE, 11, false).expect("quoted item").lines().nth(11),
            Some("> * [ ] Zitat")
        );
        for line in [0, 3, 9, 14, 16, 17, 18, 99] {
            assert_eq!(set(NOTE, line, true), None, "line {line}");
        }
    }
}
