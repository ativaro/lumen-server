//! OpenDocument stores the text of a running header once, on the master page.
//! Follow the styles of actual paragraphs, tables and slides, never every template.
use super::{DRAW, OFFICE, STYLE, TABLE, TEXT, all, child, is};
use roxmltree::{Document, Node};
use std::collections::{HashMap, HashSet};

pub(crate) const PRESENTATION: &str = "urn:oasis:names:tc:opendocument:xmlns:presentation:1.0";

pub(crate) fn body<'a, 'i>(doc: &'a Document<'i>) -> Node<'a, 'i> {
    child(doc.root_element(), OFFICE, "body").unwrap_or_else(|| doc.root_element())
}

pub(crate) fn excluded(node: Node) -> bool {
    node.ancestors()
        .any(|a| is(a, OFFICE, "annotation") || is(a, TEXT, "tracked-changes"))
}

pub(crate) fn spaces(node: Node) -> usize {
    node.attribute((TEXT, "c"))
        .and_then(|s| s.trim().parse::<usize>().ok())
        .unwrap_or(1)
        .min(100_000)
}

pub(crate) fn margins<'a, 'i>(
    content: &Document,
    styles: &'a Document<'i>,
    format: &str,
) -> Vec<(&'static str, Node<'a, 'i>)> {
    let masters: Vec<_> = all(styles.root(), STYLE, "master-page").collect();
    let Some(first) = masters.first() else {
        return Vec::new();
    };
    let default = first.attribute((STYLE, "name"));
    let mut definitions = HashMap::new();
    for style in all(styles.root(), STYLE, "style").chain(all(content.root(), STYLE, "style")) {
        if let Some(name) = style.attribute((STYLE, "name")) {
            let key = (style.attribute((STYLE, "family")).unwrap_or(""), name);
            let master = style
                .attribute((STYLE, "master-page-name"))
                .filter(|s| !s.is_empty());
            definitions.insert(key, (master, style.attribute((STYLE, "parent-style-name"))));
        }
    }
    let mut used = HashSet::new();
    let mut resolved = HashMap::new();
    let mut chain = Vec::new();
    let next: HashMap<_, _> = masters
        .iter()
        .filter_map(|page| {
            Some((
                page.attribute((STYLE, "name"))?,
                page.attribute((STYLE, "next-style-name"))?,
            ))
        })
        .collect();
    let mut current = default;
    for node in body(content).descendants().filter(Node::is_element) {
        let (family, ns) = match format {
            "odt" if is(node, TEXT, "p") || is(node, TEXT, "h") => ("paragraph", TEXT),
            "ods" | "odt" if is(node, TABLE, "table") => ("table", TABLE),
            "odp" if is(node, DRAW, "page") => ("drawing-page", DRAW),
            _ => continue,
        };
        // A table or paragraph sets the page style as a whole. Its own cells,
        // footnotes and text boxes do not start the page after it.
        if excluded(node)
            || node
                .ancestors()
                .skip(1)
                .any(|a| is(a, TABLE, "table") || is(a, DRAW, "text-box") || is(a, TEXT, "note"))
        {
            continue;
        }
        let mut style = node.attribute((ns, "style-name"));
        // Inheritance may cross from automatic styles in content.xml to named
        // styles in styles.xml. Visit each chain only once, including cycles.
        let mut master = None;
        while let Some(name) = style {
            let key = (family, name);
            if let Some(&found) = resolved.get(&key) {
                master = found;
                break;
            }
            resolved.insert(key, None);
            let Some(&(page, parent)) = definitions
                .get(&(family, name))
                .or_else(|| definitions.get(&("", name)))
            else {
                break;
            };
            chain.push((key, page));
            style = parent;
        }
        while let Some((key, page)) = chain.pop() {
            master = page.or(master);
            resolved.insert(key, master);
        }
        // Writer keeps the current page style. Calc starts each sheet afresh.
        current = node
            .attribute((DRAW, "master-page-name"))
            .or_else(|| node.attribute((STYLE, "master-page-name")))
            .or(master)
            .or(if format == "odt" { current } else { default });
        // A successor takes over on a later page, which the file need not mark.
        let mut page = current;
        while used.insert(page) {
            page = page.and_then(|name| next.get(name).copied()).or(page);
        }
    }
    let mut result = Vec::new();
    for page in masters {
        if !used.contains(&page.attribute((STYLE, "name"))) {
            continue;
        }
        for region in page.children().filter(Node::is_element) {
            // By local name: LibreOffice keeps the first page's header in its own namespace.
            if matches!(region.attribute((STYLE, "display")), Some("false" | "0")) {
                continue;
            }
            let part = match region.tag_name().name() {
                "header" | "header-left" | "header-first" => "styles.xml/header",
                "footer" | "footer-left" | "footer-first" => "styles.xml/footer",
                _ => continue,
            };
            result.push((part, region));
        }
    }
    result
}
