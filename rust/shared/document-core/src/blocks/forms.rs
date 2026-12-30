//! AcroForm values for plain-text readers. A widget locates one occurrence on a page.
//! Its field dictionary (and hence the value) may be shared with other widgets.
use std::collections::{HashMap, HashSet};
use std::rc::Rc;

use crate::pdf::{
    Dict, Document, MAX_ANNOTATIONS, MAX_DEPTH, MAX_ITEMS, Stream, Value, text_string,
};
use crate::text::{MAX_CHARACTERS, Page, widget_rectangle};

const PASSWORD: i64 = 1 << 13;
const RADIO: i64 = 1 << 15;
const PUSH_BUTTON: i64 = 1 << 16;
const COMBO: i64 = 1 << 17;
const COMB: i64 = 1 << 24;

fn single_line(value: &str) -> String {
    value
        .split(|c: char| c.is_control() || c.is_whitespace())
        .filter(|s| !s.is_empty())
        .collect::<Vec<_>>()
        .join(" ")
}

struct Field {
    chain: Vec<Rc<Dict>>,
    kind: Rc<str>,
    flags: i64,
}

// Kids can disagree with Parent. Protect descendants of password fields
// in both text and recognition, even if another path reached them first.
fn field_children(doc: &Document) -> Option<HashSet<*const Dict>> {
    let mut children = HashSet::new();
    let Ok(Value::Dict(form)) = doc.entry(&doc.catalog, "AcroForm") else {
        return Some(children);
    };
    let mut seen = HashSet::new();
    let mut pending = vec![(doc.entry(&form, "Fields").ok()?, false)];
    let mut budget = MAX_ITEMS;
    while let Some((list, protected)) = pending.pop() {
        let Value::Array(list) = list else { continue };
        budget = budget.checked_sub(list.len())?;
        for item in list.iter() {
            let Ok(Value::Dict(field)) = doc.resolve(item) else {
                continue;
            };
            let id = Rc::as_ptr(&field);
            if protected {
                children.insert(id);
            }
            let password = protected
                || matches!(doc.entry(&field, "Ff"), Ok(Value::Int(bits)) if bits & PASSWORD != 0);
            if seen.insert((id, password))
                && let Ok(Value::Array(kids)) = doc.entry(&field, "Kids")
            {
                pending.push((Value::Array(kids), password));
            }
        }
    }
    Some(children)
}

impl Field {
    fn read(doc: &Document, page: &Page, widget: Rc<Dict>) -> Option<Self> {
        let flags = match optional(doc, &widget, "F")? {
            Value::Null => 0,
            Value::Int(flags) => flags,
            _ => return None,
        };
        if flags & (1 | 2 | 32) != 0 || !page.visible(widget.get("OC")).ok()? {
            return None;
        }
        let visible = widget_rectangle(&doc.entry(&widget, "Rect").ok()?)
            .ok()?
            .intersected(page.area);
        if visible.w == 0. || visible.h == 0. {
            return None;
        }
        // Never interpret a partial chain: the password flag may be at its far end.
        let mut chain = Vec::new();
        let mut kind = None;
        let mut flags = None;
        let mut current = widget;
        loop {
            if chain.len() >= MAX_DEPTH || chain.iter().any(|d| Rc::ptr_eq(d, &current)) {
                return None;
            }
            // A widget must not unmask an inherited password value by overriding Ff.
            match optional(doc, &current, "Ff")? {
                Value::Null => (),
                Value::Int(bits) if bits & PASSWORD == 0 => {
                    flags.get_or_insert(bits);
                }
                _ => return None,
            }
            match optional(doc, &current, "FT")? {
                Value::Null => (),
                Value::Name(name) if kind.as_ref().is_none_or(|k| k == &name) => kind = Some(name),
                _ => return None,
            }
            let parent = optional(doc, &current, "Parent")?;
            chain.push(current);
            match parent {
                Value::Dict(dict) => current = dict,
                Value::Null => break,
                _ => return None,
            }
        }
        let children = doc
            .field_children
            .get_or_init(|| field_children(doc))
            .as_ref()?;
        if chain
            .iter()
            .any(|link| children.contains(&Rc::as_ptr(link)))
        {
            return None;
        }
        let kind = kind?;
        let flags = flags.unwrap_or_default();
        match kind.as_ref() {
            "Btn" | "Tx" | "Ch" | "Sig" => (),
            _ => return None,
        }
        Some(Self { chain, kind, flags })
    }

    fn get(&self, doc: &Document, key: &str) -> Value {
        inherited(doc, &self.chain, key)
    }

    fn push_button(&self) -> bool {
        self.kind.as_ref() == "Btn" && self.flags & PUSH_BUTTON != 0
    }
}

// A dangling reference normally resolves to null. In a field chain it could
// hide the parent's password flag, unlike a genuinely absent property.
fn optional(doc: &Document, dict: &Dict, key: &str) -> Option<Value> {
    match dict.get(key) {
        None | Some(Value::Null) => Some(Value::Null),
        Some(raw) => doc.resolve(raw).ok().filter(|v| !v.is_null()),
    }
}

pub(crate) fn recognise_widget(doc: &Document, page: &Page, note: &Rc<Dict>) -> bool {
    Field::read(doc, page, note.clone()).is_some()
}

fn inherited(doc: &Document, chain: &[Rc<Dict>], key: &str) -> Value {
    chain
        .iter()
        .find_map(|d| d.get(key))
        .and_then(|v| doc.resolve(v).ok())
        .unwrap_or(Value::Null)
}

// The same indirect string or array may occur in thousands of fields. Charge expanded
// input, not just the number of references in the page's Annots array.
fn string(value: &Value, budget: &mut usize) -> Option<String> {
    let size = match value {
        Value::Text(bytes) => bytes.len(),
        Value::Name(name) => name.len(),
        _ => 0,
    };
    *budget = budget.checked_sub(size + 1)?;
    Some(single_line(
        &value
            .name()
            .map(str::to_owned)
            .unwrap_or_else(|| text_string(value)),
    ))
}

fn choice(doc: &Document, field: &Field, value: &Value, budget: &mut usize) -> Option<String> {
    // A choice can store export values while showing different labels. The list appearance
    // may paint *all* the options, so it cannot tell us which of them were selected.
    let options = field.get(doc, "Opt");
    let options = options.array().map_or(&[][..], |a| a.as_slice());
    let mut names = HashMap::new();
    for option in options {
        *budget = budget.checked_sub(1)?;
        if let Ok(Value::Array(pair)) = doc.resolve(option)
            && let [key, name] = &pair[..]
        {
            names.insert(
                string(&doc.resolve(key).ok()?, budget)?,
                string(&doc.resolve(name).ok()?, budget)?,
            );
        }
    }
    let mut selected = Vec::new();
    if value.is_null()
        && let Value::Array(indices) = field.get(doc, "I")
    {
        for index in indices.iter() {
            *budget = budget.checked_sub(1)?;
            let Some(option) = index.number().and_then(|n| options.get(n as usize)) else {
                continue;
            };
            let option = doc.resolve(option).ok()?;
            let label = option.array().and_then(|a| a.get(1)).unwrap_or(&option);
            selected.push(string(&doc.resolve(label).ok()?, budget)?);
        }
    } else {
        let values = value
            .array()
            .map_or(std::slice::from_ref(value), |a| a.as_slice());
        for value in values {
            let v = string(&doc.resolve(value).ok()?, budget)?;
            if let Some(label) = names.get(&v) {
                *budget = budget.checked_sub(label.len())?;
                selected.push(label.clone());
            } else {
                selected.push(v);
            }
        }
    }
    Some(selected.join(", "))
}

// V belongs to the group. AS and the on-state names in AP/N belong to this box.
// With Opt, the state name is the zero-based position among the parent's Kids.
fn button(
    doc: &Document,
    field: &Field,
    mut name: String,
    refresh: bool,
    budget: &mut usize,
) -> Option<String> {
    let widget = &field.chain[0];
    let value = field.get(doc, "V");
    // New appearances are made from V. A missing or text V names no state: AS is all there is.
    let state = if refresh && value.name().is_some() {
        Value::Null
    } else {
        doc.entry(widget, "AS").unwrap_or(Value::Null)
    };
    let normal = doc.normal_appearance(widget).unwrap_or(Value::Null);
    let mut option = String::new();
    let mut position = None;
    if field.flags & RADIO != 0
        && let Value::Array(options) = field.get(doc, "Opt")
        && let Value::Array(kids) = field.get(doc, "Kids")
    {
        for (i, kid) in kids.iter().enumerate() {
            *budget = budget.checked_sub(1)?;
            if let Ok(Value::Dict(d)) = doc.resolve(kid)
                && Rc::ptr_eq(widget, &d)
            {
                position = Some(i.to_string());
                if let Some(v) = options.get(i) {
                    option = string(&doc.resolve(v).ok()?, budget)?;
                }
                break;
            }
        }
    }
    // A radio or one of several boxes of the same field can name its option
    // by its only on-state. Some appearances omit the Off entry.
    let grouped = matches!(field.get(doc, "Kids"), Value::Array(kids) if kids.len() > 1);
    if (field.flags & RADIO != 0 || grouped)
        && option.is_empty()
        && let Some(states) = normal.dict()
        && states.len() == 1 + usize::from(states.contains_key("Off"))
        && let Some(on) = states.keys().find(|key| *key != "Off")
    {
        *budget = budget.checked_sub(on.len() + 1)?;
        option = single_line(on);
    }
    if !option.is_empty() {
        name = if name.is_empty() {
            option.clone()
        } else {
            format!("{name} ({option})")
        };
    }
    let selected = match (state.name(), value.name()) {
        (Some(name), _) => name != "Off",
        (_, None | Some("Off")) => false,
        (_, Some(on)) => match normal.dict() {
            Some(states) => states.contains_key(on),
            None if field.flags & RADIO == 0 => true,
            None if position.is_some() => position.as_deref() == Some(on) || option == on,
            None => {
                return Some(mark(
                    &name,
                    &format!("{} (group value)", string(&value, budget)?),
                ));
            }
        },
    };
    let check = if selected { "[x]" } else { "[ ]" };
    Some(if name.is_empty() {
        check.into()
    } else {
        mark(&name, check)
    })
}

fn mark(name: &str, value: &str) -> String {
    if name.is_empty() {
        format!("[{value}]")
    } else {
        format!("[{name}: {value}]")
    }
}

// The document retains its resolved objects. On a single page all appearances
// use the same fallback resources. Cache failures too, never the stored value.
struct Appearances {
    resources: Rc<Dict>,
    refresh: bool,
    shown: HashMap<*const Stream, Option<String>>,
}

fn entry(
    doc: &Document,
    page: &mut Page,
    appearances: &mut Appearances,
    field: &Field,
    budget: &mut usize,
) -> Option<String> {
    // TU is not inherited: a group's tooltip must not replace the names of its fields.
    // Stop at the first link with its own T, which is the field a bare widget belongs to.
    let named = field.chain.iter().position(|d| {
        d.get("T")
            .and_then(|v| doc.resolve(v).ok())
            .is_some_and(|v| !text_string(&v).is_empty())
    });
    let own = &field.chain[..named.map_or(field.chain.len(), |i| i + 1)];
    let mut name = string(&inherited(doc, own, "TU"), budget)?;
    if name.is_empty() {
        name = string(&field.get(doc, "T"), budget)?;
    }
    let name = name.trim_end_matches(':').trim_end();
    if field.kind.as_ref() == "Btn" {
        return button(doc, field, name.into(), appearances.refresh, budget);
    }
    let value = field.get(doc, "V");
    let stored = match field.kind.as_ref() {
        "Ch" => choice(doc, field, &value, budget)?,
        "Sig" if value.dict().is_some() => "signed".into(),
        _ => string(&value, budget)?,
    };
    let stored = if stored.is_empty() { "empty" } else { &stored };
    if !appearances.refresh
        && (field.kind.as_ref() == "Tx" || field.flags & COMBO != 0)
        && let Ok(Value::Stream(look)) = doc.appearance(&field.chain[0])
        && let Some(shown) = appearances.shown.entry(Rc::as_ptr(&look)).or_insert_with(|| {
            page.appearance(&look, &appearances.resources).ok()
                .filter(|text| super::reliable(text)).map(|text| single_line(&text))
        }).as_deref()
        && shown != stored
        // A comb often positions every character independently.
        && !(field.flags & COMB != 0 && shown.replace(' ', "") == stored.replace(' ', ""))
    {
        return Some(mark(name, &format!("{shown} (stored: {stored})")));
    }
    Some(mark(name, stored))
}

fn widget(doc: &Document, reference: &Value) -> Option<Rc<Dict>> {
    let Value::Dict(note) = doc.resolve(reference).ok()? else {
        return None;
    };
    (doc.entry(&note, "Subtype").ok()?.name() == Some("Widget")).then_some(note)
}

fn xfa(doc: &Document) -> bool {
    doc.entry(&doc.catalog, "AcroForm").ok().is_some_and(|v| {
        v.dict()
            .and_then(|d| d.get("XFA"))
            .is_some_and(Value::truthy)
    })
}

// Only page annotations can give us field occurrences. Do not rely on a byte search
// (compressed objects), or on a non-empty Fields tree (orphan widgets and XFA).
fn has_widgets(doc: &Document) -> bool {
    let mut seen = std::collections::HashSet::new();
    doc.pages.iter().any(|page| {
        let Ok(Value::Array(list)) = doc.entry(page, "Annots") else {
            return false;
        };
        seen.insert(Rc::as_ptr(&list))
            && list
                .iter()
                .take(MAX_ANNOTATIONS)
                .any(|v| widget(doc, v).is_some())
    })
}

pub(super) fn present(doc: &Document) -> bool {
    xfa(doc) || has_widgets(doc)
}

pub(super) fn section(doc: &Document, index: usize) -> String {
    if index == 0 && xfa(doc) && !has_widgets(doc) {
        return "Lumen cannot read the fields in this XFA form.".into();
    }
    let Ok(Value::Array(list)) = doc.entry(&doc.pages[index], "Annots") else {
        return String::new();
    };
    if list.len() > MAX_ANNOTATIONS {
        return "Too many annotations to read the form fields on this page.".into();
    }
    let Ok(mut page) = Page::prepare(doc, index) else {
        return String::new();
    };
    let form = doc.entry(&doc.catalog, "AcroForm").unwrap_or(Value::Null);
    let resources = form
        .dict()
        .and_then(|f| doc.entry(f, "DR").ok())
        .filter(|v| v.dict().is_some())
        .or_else(|| doc.entry(&doc.pages[index], "Resources").ok())
        .and_then(|v| v.dict().cloned())
        .unwrap_or_default();
    let refresh = form
        .dict()
        .and_then(|f| doc.entry(f, "NeedAppearances").ok())
        .is_some_and(|v| matches!(v, Value::Bool(true)));
    let mut appearances = Appearances {
        resources,
        refresh,
        shown: HashMap::new(),
    };
    const HEADING: &str = "Form fields (names come from the PDF and may not appear on the page)";
    let mut text = String::new();
    let mut budget = MAX_ITEMS;
    let mut remaining = MAX_CHARACTERS - HEADING.len();
    for reference in list.iter() {
        let Some(field) = widget(doc, reference)
            .and_then(|widget| Field::read(doc, &page, widget))
            .filter(|field| !field.push_button())
        else {
            continue;
        };
        if text.is_empty() {
            text.push_str(HEADING);
        }
        let Some(line) = entry(doc, &mut page, &mut appearances, &field, &mut budget)
            .filter(|line| line.len() < remaining)
        else {
            const NOTICE: &str = "\nSome form fields exceed the page limit.";
            if remaining < NOTICE.len() {
                text.truncate(HEADING.len());
            }
            text.push_str(NOTICE);
            break;
        };
        remaining -= line.len() + 1;
        text.push('\n');
        text.push_str(&line);
    }
    text
}
