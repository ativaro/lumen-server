//! `lumen-document replace <file>... --search <text> --replace <text> [--count-only] [--whole-paragraph]`
//! changes text in plain text, `.docx` and `.odt` files and says in its result what it found, changed and finds now.
//! `--cell` changes cells of `.xlsx` and `.ods` files (`cells.rs`); both write their files here.
//!
//! The search runs over the text of a paragraph as a person reads it, not over the XML: a search that
//! Word or LibreOffice has split over several runs or spans is found, a tab or a run of spaces counts as
//! one character each, a line break is never crossed. A hit takes the formatting of its first run; the
//! other runs lose only the hit's characters. Only the XML parts that hold the document's text change, and
//! only at the text nodes of the paragraphs that were hit; every other entry of the archive is copied
//! byte for byte. The result is written beside the file, read again, and only then renamed over it.
use std::collections::HashMap;
use std::fs::{self, File, OpenOptions};
use std::io::{Read, Write};
use std::ops::Range;
use std::os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::process::ExitCode;

use roxmltree::{Document, Node};
use zip::write::SimpleFileOptions;
use zip::{ZipArchive, ZipWriter};

use crate::cells::{self, Cell, Value};
use crate::office::{DRAW, OFFICE, Pack, REFUSED, SVG, TEXT, W, is as named, odf, word_parts};

const XML: &str = "http://www.w3.org/XML/1998/namespace";

type Outcome<T> = Result<T, String>;
pub(crate) type Edit = (Range<usize>, String);

pub const USAGE: &str = "usage: lumen-document replace <file>... --search <text> --replace <text> [--count-only] [--whole-paragraph]
       lumen-document replace <file>... --cell <Blatt!Zelle> (--text|--number|--formula) <value> [--cell ...] [--count-only]";

#[derive(Clone, Copy, PartialEq)]
pub(crate) enum Flavor {
    /// `.docx`, and `.xlsx` for the archive: Office Open XML.
    Word,
    /// `.odt`, and `.ods` for the archive: OpenDocument.
    Open,
}

pub struct Request {
    pub search: String,
    pub replacement: String,
    /// A hit is the whole paragraph, apart from the spaces around it.
    pub whole_paragraph: bool,
}

/// What one file said: hits before, hits changed and hits found again in the written file.
#[derive(Debug, Default, PartialEq)]
pub struct Report {
    pub before: usize,
    pub replaced: usize,
    pub after: usize,
}

// ---- the text of a paragraph ----

/// Where some of a paragraph's characters live in the XML.
enum Host {
    /// A text node. `tag` is the change that makes a `w:t` keep the spaces at its ends.
    Text {
        range: Range<usize>,
        units: Range<usize>,
        tag: Option<(Range<usize>, &'static str)>,
    },
    /// A tab, a line break or a `text:s`: one character each, or `text:c` of them.
    Element {
        range: Range<usize>,
        units: Range<usize>,
        count: Option<Range<usize>>,
    },
}

#[derive(Default)]
struct Paragraph {
    hosts: Vec<Host>,
    chars: Vec<char>,
    host_of: Vec<usize>,
}

fn is_paragraph(node: Node, flavor: Flavor) -> bool {
    match flavor {
        Flavor::Word => named(node, W, "p"),
        Flavor::Open => named(node, TEXT, "p") || named(node, TEXT, "h"),
    }
}

/// The byte of the `>` that ends the start tag of the element at `from`.
pub(crate) fn tag_end(src: &str, from: usize) -> Option<usize> {
    let mut quote = None;
    for (at, byte) in src.bytes().enumerate().skip(from) {
        match (quote, byte) {
            (None, b'"' | b'\'') => quote = Some(byte),
            (Some(open), _) if open == byte => quote = None,
            (None, b'>') => return Some(at),
            _ => {}
        }
    }
    None
}

impl Paragraph {
    fn push_host(
        &mut self,
        make: impl FnOnce(Range<usize>) -> Host,
        chars: impl Iterator<Item = char>,
    ) {
        let at = self.hosts.len();
        let start = self.chars.len();
        for c in chars {
            self.chars.push(c);
            self.host_of.push(at);
        }
        self.hosts.push(make(start..self.chars.len()));
    }

    fn element(&mut self, node: Node, c: char, count: usize, attribute: Option<Range<usize>>) {
        let range = node.range();
        self.push_host(
            |units| Host::Element {
                range,
                units,
                count: attribute,
            },
            std::iter::repeat_n(c, count),
        );
    }

    /// The characters of everything below `node` that belongs to this paragraph and not to one
    /// inside it (a text box, a footnote) or to something that is not text (a comment, a picture).
    fn walk(&mut self, node: Node, flavor: Flavor, src: &str) {
        for child in node.children() {
            if child.is_text() {
                let in_word_text = flavor == Flavor::Word && named(node, W, "t");
                if flavor == Flavor::Open || in_word_text {
                    let tag = if in_word_text && node.attribute((XML, "space")) != Some("preserve")
                    {
                        let own = node
                            .attributes()
                            .find(|a| a.namespace() == Some(XML) && a.name() == "space");
                        match own {
                            Some(a) => Some((a.range_value(), "preserve")),
                            None => tag_end(src, node.range().start)
                                .map(|at| (at..at, " xml:space=\"preserve\"")),
                        }
                    } else {
                        None
                    };
                    let text = child.text().unwrap_or("");
                    let range = child.range();
                    self.push_host(|units| Host::Text { range, units, tag }, text.chars());
                }
            } else if child.is_element() {
                match flavor {
                    Flavor::Word => self.word(child, node, flavor, src),
                    Flavor::Open => self.open(child, flavor, src),
                }
            }
        }
    }

    fn word(&mut self, child: Node, parent: Node, flavor: Flavor, src: &str) {
        if child.tag_name().namespace() != Some(W) {
            return self.walk(child, flavor, src);
        }
        match child.tag_name().name() {
            "p" | "pPr" | "rPr" | "delText" | "instrText" => {}
            "tab" if named(parent, W, "r") => self.element(child, '\t', 1, None),
            "br" | "cr" if named(parent, W, "r") => self.element(child, '\n', 1, None),
            _ => self.walk(child, flavor, src),
        }
    }

    fn open(&mut self, child: Node, flavor: Flavor, src: &str) {
        let space = child.tag_name().namespace();
        if space == Some(DRAW) || space == Some(SVG) || named(child, OFFICE, "annotation") {
            return;
        }
        if space != Some(TEXT) {
            return self.walk(child, flavor, src);
        }
        match child.tag_name().name() {
            "p" | "h" | "note" => {}
            "tab" => self.element(child, '\t', 1, None),
            "line-break" => self.element(child, '\n', 1, None),
            "s" => {
                let attribute = child
                    .attributes()
                    .find(|a| a.namespace() == Some(TEXT) && a.name() == "c");
                self.element(
                    child,
                    ' ',
                    odf::spaces(child),
                    attribute.map(|a| a.range_value()),
                );
            }
            _ => self.walk(child, flavor, src),
        }
    }

    /// The hits as ranges of characters, from the left, without overlap.
    fn find(&self, request: &Request) -> Vec<Range<usize>> {
        let text: String = self.chars.iter().collect();
        let mut at = Vec::with_capacity(text.len() + 1);
        for (index, c) in self.chars.iter().enumerate() {
            at.extend(std::iter::repeat_n(index, c.len_utf8()));
        }
        at.push(self.chars.len());
        if request.whole_paragraph {
            let trimmed = text.trim();
            let lead = text.len() - text.trim_start().len();
            return if trimmed == request.search {
                std::iter::once(at[lead]..at[lead + trimmed.len()]).collect()
            } else {
                Vec::new()
            };
        }
        text.match_indices(request.search.as_str())
            .map(|(start, found)| at[start]..at[start + found.len()])
            .collect()
    }

    /// The changes to the XML that put `raw` (the replacement as XML) in place of each hit: at its
    /// first character, which must be a character of a text node, so that it has the run's formatting.
    fn edits(
        &self,
        hits: &[Range<usize>],
        request: &Request,
        raw: &str,
        src: &str,
    ) -> Outcome<Vec<Edit>> {
        let mut removed = vec![false; self.chars.len()];
        let mut anchor = vec![false; self.chars.len()];
        for hit in hits {
            if !matches!(self.hosts[self.host_of[hit.start]], Host::Text { .. }) {
                return Err("Ein Treffer beginnt mit einem Tabulator- oder Leerzeichen-Element; die Suche muss mit einem Textzeichen beginnen.".into());
            }
            anchor[hit.start] = true;
            removed[hit.clone()].fill(true);
        }
        let mut edits = Vec::new();
        for host in &self.hosts {
            match host {
                Host::Text { range, units, tag } => {
                    if !units.clone().any(|u| removed[u] || anchor[u]) {
                        continue;
                    }
                    if src.get(range.clone()).is_none_or(|s| s.contains('<')) {
                        return Err(
                            "Ein Textknoten ist nicht ein einfacher Text; er wird nicht geändert."
                                .into(),
                        );
                    }
                    let (mut xml, mut shown) = (String::new(), String::new());
                    for unit in units.clone() {
                        if anchor[unit] {
                            xml.push_str(raw);
                            shown.push_str(&request.replacement);
                        }
                        if !removed[unit] {
                            escape_into(&mut xml, self.chars[unit]);
                            shown.push(self.chars[unit]);
                        }
                    }
                    let spaced = shown.starts_with(char::is_whitespace)
                        || shown.ends_with(char::is_whitespace);
                    if let (Some((at, text)), true) = (tag, spaced)
                        && !edits.iter().any(|(r, _)| r == at)
                    {
                        edits.push((at.clone(), text.to_string()));
                    }
                    edits.push((range.clone(), xml));
                }
                Host::Element {
                    range,
                    units,
                    count,
                } => {
                    let gone = units.clone().filter(|u| removed[*u]).count();
                    if gone == 0 {
                        continue;
                    }
                    match count {
                        Some(value) if gone < units.len() => {
                            edits.push((value.clone(), (units.len() - gone).to_string()));
                        }
                        _ => edits.push((range.clone(), String::new())),
                    }
                }
            }
        }
        Ok(edits)
    }
}

pub(crate) fn escape_into(out: &mut String, c: char) {
    match c {
        '&' => out.push_str("&amp;"),
        '<' => out.push_str("&lt;"),
        '>' => out.push_str("&gt;"),
        '\r' => out.push_str("&#13;"),
        c => out.push(c),
    }
}

/// The replacement as XML. In an OpenDocument paragraph a run of spaces is one space and a `text:s`.
pub(crate) fn raw_replacement(
    replacement: &str,
    flavor: Flavor,
    prefix: Option<&str>,
) -> Outcome<String> {
    let mut out = String::new();
    let mut chars = replacement.chars().peekable();
    while let Some(c) = chars.next() {
        if c == ' ' && flavor == Flavor::Open {
            let mut more = 0;
            while chars.next_if_eq(&' ').is_some() {
                more += 1;
            }
            out.push(' ');
            if more > 0 {
                let prefix = prefix.ok_or("Der Namensraum text: hat kein Präfix.")?;
                out.push_str(&format!("<{prefix}:s {prefix}:c=\"{more}\"/>"));
            }
        } else {
            escape_into(&mut out, c);
        }
    }
    Ok(out)
}

pub(crate) fn apply(src: &str, mut edits: Vec<Edit>) -> Outcome<String> {
    edits.sort_by_key(|(range, _)| (range.start, range.end));
    let (mut out, mut at) = (String::with_capacity(src.len()), 0);
    for (range, text) in &edits {
        let kept = src
            .get(at..range.start)
            .ok_or("Überlappende Änderungen im XML.")?;
        out.push_str(kept);
        out.push_str(text);
        at = range.end;
    }
    out.push_str(src.get(at..).ok_or("Änderung außerhalb des XML.")?);
    Ok(out)
}

/// The hits of one XML part and, when `request` asks for it, the part with every hit replaced.
fn analyse(
    roots: &[Node],
    src: &str,
    flavor: Flavor,
    request: &Request,
    change: bool,
) -> Outcome<(usize, Option<String>)> {
    let mut hits = 0;
    let mut edits = Vec::new();
    for node in roots
        .iter()
        .flat_map(Node::descendants)
        .filter(|n| is_paragraph(*n, flavor) && !odf::excluded(*n))
    {
        let mut paragraph = Paragraph::default();
        paragraph.walk(node, flavor, src);
        let found = paragraph.find(request);
        hits += found.len();
        if change && !found.is_empty() {
            let prefix = node.lookup_prefix(TEXT).filter(|p| !p.is_empty());
            let raw = raw_replacement(&request.replacement, flavor, prefix)?;
            edits.extend(paragraph.edits(&found, request, &raw, src)?);
        }
    }
    if !change || hits == 0 {
        return Ok((hits, None));
    }
    // CDATA is merged into its neighbouring text, whose position then no longer says where it ends.
    if src.contains("<![CDATA[") {
        return Err("CDATA im Text wird nicht unterstützt.".into());
    }
    Ok((hits, Some(apply(src, edits)?)))
}

// ---- the archive ----

fn unsafe_name(name: &str) -> bool {
    name.starts_with('/') || name.contains(['\\', '\0']) || name.split('/').any(|part| part == "..")
}

fn read_entry(archive: &mut ZipArchive<File>, name: &str) -> Outcome<Vec<u8>> {
    let unreadable = || format!("Der Teil {name} ist nicht lesbar.");
    let entry = archive.by_name(name).map_err(|_| unreadable())?;
    let size = entry.size();
    let mut data = Vec::new();
    entry
        .take(size + 1)
        .read_to_end(&mut data)
        .map_err(|_| unreadable())?;
    if data.len() as u64 != size {
        return Err(unreadable());
    }
    Ok(data)
}

/// An XML part as text. Its byte order mark is returned apart, so that it can be put back.
pub(crate) fn read_part(archive: &mut ZipArchive<File>, name: &str) -> Outcome<(bool, String)> {
    let text = String::from_utf8(read_entry(archive, name)?)
        .map_err(|_| format!("Der Teil {name} ist nicht UTF-8."))?;
    let (bom, text) = match text.strip_prefix('\u{feff}') {
        Some(rest) => (true, rest.to_string()),
        None => (false, text),
    };
    let head = text
        .get(..text.len().min(200))
        .unwrap_or("")
        .to_ascii_lowercase();
    if head.starts_with("<?xml") && head.contains("encoding=") && !head.contains("utf-8") {
        return Err(format!("Der Teil {name} ist nicht UTF-8."));
    }
    if text.to_ascii_lowercase().contains("<!doctype") {
        return Err("XML-Deklarationen in Office-Dateien werden nicht geladen.".into());
    }
    Ok((bom, text))
}

/// Why a package may not be changed, or `None`: signatures, macros and encryption would break.
pub(crate) fn refusal(
    archive: &mut ZipArchive<File>,
    flavor: Flavor,
    names: &[String],
) -> Outcome<Option<&'static str>> {
    let has = |test: &dyn Fn(&str) -> bool| names.iter().any(|n| test(n));
    Ok(match flavor {
        Flavor::Word if has(&|n| n.starts_with("_xmlsignatures/")) => {
            Some("Das Dokument ist digital signiert.")
        }
        Flavor::Word if has(&|n| n.contains("vbaProject")) => Some("Das Dokument enthält Makros."),
        Flavor::Open if has(&|n| n.starts_with("META-INF/") && n.contains("signatures.xml")) => {
            Some("Das Dokument ist digital signiert.")
        }
        Flavor::Open if has(&|n| n.starts_with("Basic/") || n.starts_with("Scripts/")) => {
            Some("Das Dokument enthält Makros.")
        }
        Flavor::Open if names.iter().any(|n| n == "META-INF/manifest.xml") => {
            let manifest = read_entry(archive, "META-INF/manifest.xml")?;
            let sealed = manifest.windows(15).any(|w| w == b"encryption-data");
            sealed.then_some("Das Dokument ist verschlüsselt.")
        }
        _ => None,
    })
}

pub(crate) struct Opened {
    pub(crate) flavor: Flavor,
    pub(crate) archive: ZipArchive<File>,
    pub(crate) names: Vec<String>,
}

#[cfg(test)]
thread_local! {
    /// Test seam: what another program does to the file while it is being read.
    static MEANWHILE: std::cell::Cell<Option<fn(&Path)>> = const { std::cell::Cell::new(None) };
}

pub(crate) fn open(path: &Path, flavor: Flavor) -> Outcome<Opened> {
    let unreadable = || "Die Datei ist nicht lesbar.".to_string();
    // The same limits as the readers: entry count, sizes, duplicates and encryption.
    Pack::from_file(File::open(path).map_err(|_| unreadable())?, &HashMap::new())?;
    let archive = ZipArchive::new(File::open(path).map_err(|_| unreadable())?)
        .map_err(|_| "Geschützte oder beschädigte Office-Datei.".to_string())?;
    // A reader takes one of two entries of a name; writing would drop the other.
    if archive.has_duplicate_names() {
        return Err(REFUSED.into());
    }
    let names: Vec<String> = archive
        .file_names()
        .map(|n| n.map(|n| n.into_owned()))
        .collect::<Result<_, _>>()
        .map_err(|_| "Geschützte oder beschädigte Office-Datei.".to_string())?;
    if let Some(bad) = names.iter().find(|n| unsafe_name(n)) {
        return Err(format!("Unsicherer Pfad im Archiv: {bad}"));
    }
    #[cfg(test)]
    if let Some(act) = MEANWHILE.take() {
        act(path);
    }
    Ok(Opened {
        flavor,
        archive,
        names,
    })
}

/// Hits in the package, and with `change` the new bytes of every part that has some.
fn scan(
    opened: &mut Opened,
    request: &Request,
    change: bool,
) -> Outcome<(usize, HashMap<String, Vec<u8>>)> {
    let flavor = opened.flavor;
    let parts = match flavor {
        Flavor::Word => word_parts(opened.names.iter()),
        Flavor::Open => vec!["content.xml"],
    };
    if parts.is_empty() || (flavor == Flavor::Word && parts[0] != "word/document.xml") {
        return Err("Office-Datei unvollständig: word/document.xml".into());
    }
    let (mut hits, mut changed) = (0, HashMap::new());
    let mut visit = |name: &str, bom: bool, src: &str, roots: &[Node]| -> Outcome<()> {
        let (found, new) =
            analyse(roots, src, flavor, request, change).map_err(|e| format!("{name}: {e}"))?;
        hits += found;
        if let Some(new) = new {
            let bytes = if bom { format!("\u{feff}{new}") } else { new };
            changed.insert(name.to_string(), bytes.into_bytes());
        }
        Ok(())
    };
    for name in parts {
        let (bom, src) = read_part(&mut opened.archive, name)?;
        let doc = Document::parse(&src).map_err(|e| format!("{name}: XML nicht lesbar: {e}"))?;
        if flavor == Flavor::Word {
            visit(name, bom, &src, &[doc.root()])?;
        } else {
            visit(name, bom, &src, &[odf::body(&doc)])?;
            if opened.names.iter().any(|n| n == "styles.xml") {
                let (bom, styles) = read_part(&mut opened.archive, "styles.xml")?;
                let xml = Document::parse(&styles)
                    .map_err(|e| format!("styles.xml: XML nicht lesbar: {e}"))?;
                let regions: Vec<_> = odf::margins(&doc, &xml, "odt")
                    .into_iter()
                    .map(|(_, n)| n)
                    .collect();
                visit("styles.xml", bom, &styles, &regions)?;
            }
        }
    }
    Ok((hits, changed))
}

pub(crate) struct Temporary {
    pub(crate) path: PathBuf,
    pub(crate) kept: bool,
}

impl Drop for Temporary {
    fn drop(&mut self) {
        if !self.kept {
            let _ = fs::remove_file(&self.path);
        }
    }
}

/// The package with these parts replaced or left out and everything else copied as it is.
fn write_copy(
    source: &mut ZipArchive<File>,
    changed: &HashMap<String, Vec<u8>>,
    removed: &[&str],
    target: &mut File,
) -> Outcome<()> {
    let failed =
        |e: zip::result::ZipError| format!("Die Kopie konnte nicht geschrieben werden: {e}");
    let mut writer = ZipWriter::new(target);
    writer
        .set_raw_comment(source.comment().into())
        .map_err(failed)?;
    for index in 0..source.len() {
        let entry = source.by_index_raw(index).map_err(failed)?;
        let name = entry.name().map_err(failed)?.into_owned();
        if removed.contains(&name.as_str()) {
            continue;
        }
        match changed.get(&name) {
            Some(bytes) => {
                let mut options =
                    SimpleFileOptions::default().compression_method(entry.compression());
                if let Some(time) = entry.last_modified() {
                    options = options.last_modified_time(time);
                }
                if let Some(mode) = entry.unix_mode() {
                    options = options.unix_permissions(mode);
                }
                writer.start_file(name, options).map_err(failed)?;
                writer
                    .write_all(bytes)
                    .map_err(|e| format!("Die Kopie konnte nicht geschrieben werden: {e}"))?;
            }
            None => writer.raw_copy_file(entry).map_err(failed)?,
        }
    }
    writer.finish().map_err(failed)?;
    Ok(())
}

/// The written package reads back: every entry decodes, the untouched ones are what they were,
/// and the reader the apps use opens it.
fn check_copy(
    original: &mut ZipArchive<File>,
    copy: &Path,
    changed: &HashMap<String, Vec<u8>>,
    removed: &[&str],
) -> Outcome<()> {
    let broken = |what: &str| {
        format!(
            "Die geschriebene Datei ist nicht in Ordnung ({what}); die Datei bleibt unverändert."
        )
    };
    let mut written = ZipArchive::new(File::open(copy).map_err(|_| broken("nicht lesbar"))?)
        .map_err(|_| broken("Archiv"))?;
    let mut kept = Vec::new();
    for index in 0..original.len() {
        let old = original
            .by_index_raw(index)
            .map_err(|_| broken("Eintrag"))?;
        if !old.name().is_ok_and(|name| removed.contains(&&*name)) {
            kept.push(index);
        }
    }
    if written.len() != kept.len() {
        return Err(broken("Zahl der Einträge"));
    }
    for (index, from) in kept.into_iter().enumerate() {
        let old = original.by_index_raw(from).map_err(|_| broken("Eintrag"))?;
        let (old_name, old_crc, old_size, old_method) = (
            old.name().map(|n| n.into_owned()),
            old.crc32(),
            old.size(),
            old.compression(),
        );
        let mut new = written.by_index(index).map_err(|_| broken("Eintrag"))?;
        let name = new
            .name()
            .map(|n| n.into_owned())
            .map_err(|_| broken("Name"))?;
        if old_name.as_deref().ok() != Some(name.as_str()) || old_method != new.compression() {
            return Err(broken("Reihenfolge oder Kompression"));
        }
        if !changed.contains_key(&name) && (old_crc != new.crc32() || old_size != new.size()) {
            return Err(broken("unveränderter Eintrag"));
        }
        // Reading to the end checks the entry's checksum.
        std::io::copy(&mut new, &mut std::io::sink()).map_err(|_| broken("Prüfsumme"))?;
    }
    crate::office::read(copy, &HashMap::new()).map_err(|e| broken(&e))?;
    Ok(())
}

pub(crate) type Stamp = (u64, u64, u64, i64, i64);

/// What the file at `path` is now. Taken before it is read, so that `save` notices whatever changed it
/// from then on. Only regular files may be replaced.
pub(crate) fn stamp_of(path: &Path) -> Outcome<Stamp> {
    let meta = fs::symlink_metadata(path)
        .map_err(|_| "Die Datei ist nicht vorhanden oder nicht lesbar.")?;
    if meta.file_type().is_symlink() {
        return Err(
            "Die Datei ist ein symbolischer Link; bitte den Pfad der Datei selbst angeben.".into(),
        );
    }
    if !meta.is_file() {
        return Err("Das ist keine gewöhnliche Datei.".into());
    }
    Ok(stamp(&meta))
}

fn stamp(meta: &fs::Metadata) -> Stamp {
    (
        meta.dev(),
        meta.ino(),
        meta.len(),
        meta.mtime(),
        meta.mtime_nsec(),
    )
}

/// Writes the package with these parts changed or left out beside the file, has `read_back` read what
/// was written, and only then renames it over the file, which must still be what `first` saw.
pub(crate) fn save<T>(
    path: &Path,
    opened: &mut Opened,
    first: Stamp,
    changed: &HashMap<String, Vec<u8>>,
    removed: &[&str],
    read_back: impl FnOnce(&Path) -> Outcome<T>,
) -> Outcome<T> {
    publish(path, first, |target, copy| {
        write_copy(&mut opened.archive, changed, removed, target)?;
        check_copy(&mut opened.archive, copy, changed, removed)?;
        read_back(copy)
    })
}

fn publish<T>(
    path: &Path,
    first: Stamp,
    prepare: impl FnOnce(&mut File, &Path) -> Outcome<T>,
) -> Outcome<T> {
    static COUNT: std::sync::atomic::AtomicUsize = std::sync::atomic::AtomicUsize::new(0);
    let folder = path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let extension = path
        .extension()
        .map(|e| e.to_string_lossy().into_owned())
        .unwrap_or_default();
    let number = COUNT.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
    let copy = folder.join(format!(
        ".lumen-replace-{}-{number}.{extension}",
        std::process::id()
    ));
    let mut target = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&copy)
        .map_err(|e| format!("Neben der Datei kann nichts geschrieben werden: {e}"))?;
    let mut temporary = Temporary {
        path: copy,
        kept: false,
    };
    let read = prepare(&mut target, &temporary.path)?;
    target
        .sync_all()
        .map_err(|e| format!("Die Kopie konnte nicht gesichert werden: {e}"))?;
    drop(target);
    let meta = fs::symlink_metadata(path).map_err(|_| "Die Datei ist nicht lesbar.")?;
    if stamp(&meta) != first {
        return Err(
            "Die Datei hat sich während der Arbeit geändert und wird nicht überschrieben.".into(),
        );
    }
    fs::set_permissions(
        &temporary.path,
        fs::Permissions::from_mode(meta.mode() & 0o7777),
    )
    .map_err(|e| format!("Die Rechte konnten nicht übernommen werden: {e}"))?;
    fs::rename(&temporary.path, path)
        .map_err(|e| format!("Die Datei konnte nicht ersetzt werden: {e}"))?;
    temporary.kept = true;
    if let Ok(directory) = File::open(folder) {
        let _ = directory.sync_all();
    }
    Ok(read)
}

/// The charset an XML or HTML file names for itself, in lower case.
fn named_charset(body: &[u8], suffix: &str) -> Option<String> {
    let text = String::from_utf8_lossy(body).to_ascii_lowercase();
    let after = match (suffix, text.strip_prefix("<?xml")) {
        ("xml" | "html" | "htm", Some(rest)) => rest.split("?>").next()?.split_once("encoding=")?.1,
        ("html" | "htm", None) => text
            .split("<meta")
            .skip(1)
            .find_map(|tag| Some(tag.split('>').next()?.split_once("charset=")?.1))?,
        _ => return None,
    };
    let name = after.trim_start_matches(['"', '\'', ' ']);
    let name = name.split(|c: char| !c.is_ascii_alphanumeric() && c != '-');
    name.map(String::from).next()
}

/// Keep every byte outside a hit. UTF-8 wins when valid. Otherwise the
/// Windows punctuation range is the only distinction from Latin-1.
fn plain(path: &Path, suffix: &str, request: &Request, count_only: bool) -> Outcome<Report> {
    let first = stamp_of(path)?;
    let bytes = fs::read(path).map_err(|e| format!("Die Datei ist nicht lesbar: {e}"))?;
    if bytes.contains(&0) || bytes.starts_with(b"\xff\xfe") || bytes.starts_with(b"\xfe\xff") {
        return Err("Erwartet wird Text in UTF-8, Windows-1252 oder ISO-8859-1.".into());
    }
    let bom = b"\xef\xbb\xbf";
    let body = bytes.strip_prefix(bom).unwrap_or(&bytes);
    // A byte order mark counts before the name in the file.
    let named = named_charset(body, suffix).filter(|_| !bytes.starts_with(bom));
    let named = named.as_deref();
    let ansi = matches!(named, Some("windows-1252" | "cp1252"));
    let latin = ansi || matches!(named, Some("iso-8859-1" | "latin1"));
    let unicode = matches!(named, Some("utf-8" | "utf8"));
    // Another named charset: only plain letters are certainly the same there.
    let plain_letters = request.search.is_ascii() && request.replacement.is_ascii();
    if named.is_some() && !latin && !unicode && !plain_letters {
        return Err("Erwartet wird Text in UTF-8, Windows-1252 oder ISO-8859-1.".into());
    }
    // A stray byte in a UTF-8 file must not turn the whole file into another charset.
    let chars = body.utf8_chunks().flat_map(|c| c.valid().chars());
    let good = chars.filter(|c| !c.is_ascii()).count();
    let bad = body
        .utf8_chunks()
        .filter(|c| !c.invalid().is_empty())
        .count();
    if bad > 0 && (bytes.starts_with(bom) || (!latin && (unicode || good >= bad))) {
        return Err("Die Datei enthält ungültiges UTF-8.".into());
    }
    let utf8 = bad == 0 && !(latin && body.is_ascii());
    let windows = !utf8 && (ansi || body.iter().any(|b| (0x80..=0x9f).contains(b)));
    let encode = |s: &str| -> Option<Vec<u8>> {
        if utf8 {
            return Some(s.as_bytes().to_vec());
        }
        s.chars()
            .map(|c| {
                u8::try_from(c).ok().or_else(|| {
                    if !windows {
                        return None;
                    }
                    crate::text::WINDOWS
                        .chars()
                        .position(|w| w == c)
                        .map(|i| 0x80 + i as u8)
                })
            })
            .collect()
    };
    let mut report = Report::default();
    let Some(needle) = encode(&request.search).filter(|s| !s.is_empty()) else {
        return Ok(report);
    };
    let scan = |data: &[u8], hit: &mut dyn FnMut(usize)| {
        let mut offset = 0;
        for line in data.split_inclusive(|b| matches!(b, b'\r' | b'\n')) {
            if request.whole_paragraph {
                let (start, trimmed) = if utf8 {
                    // A line ending cannot split a UTF-8 sequence.
                    let text = std::str::from_utf8(line).unwrap();
                    (text.len() - text.trim_start().len(), text.trim().as_bytes())
                } else {
                    let space = |b: &u8| b.is_ascii_whitespace() || *b == 0xa0;
                    let first = line.iter().take_while(|b| space(b)).count();
                    let rest = &line[first..];
                    let end = rest.len() - rest.iter().rev().take_while(|b| space(b)).count();
                    (first, &rest[..end])
                };
                if trimmed == needle {
                    hit(offset + start);
                }
            } else {
                let mut at = 0;
                while let Some(i) = line[at..].windows(needle.len()).position(|w| w == needle) {
                    at += i;
                    hit(offset + at);
                    at += needle.len();
                }
            }
            offset += line.len();
        }
    };
    scan(body, &mut |_| report.before += 1);
    if count_only || report.before == 0 {
        return Ok(report);
    }
    let replacement = encode(&request.replacement)
        .ok_or("Der neue Text passt nicht in den Zeichensatz der Datei.")?;
    let mut output = Vec::with_capacity(bytes.len());
    output.extend_from_slice(&bytes[..bytes.len() - body.len()]);
    let prefix = output.len();
    let mut end = 0;
    scan(body, &mut |at| {
        output.extend_from_slice(&body[end..at]);
        output.extend_from_slice(&replacement);
        end = at + needle.len();
    });
    output.extend_from_slice(&body[end..]);
    drop(bytes);
    publish(path, first, |target, copy| {
        target.write_all(&output).map_err(|e| e.to_string())?;
        let written = fs::read(copy).map_err(|e| e.to_string())?;
        if written != output {
            return Err("Die geschriebene Datei weicht ab.".into());
        }
        scan(&written[prefix..], &mut |_| report.after += 1);
        Ok(())
    })?;
    report.replaced = report.before;
    Ok(report)
}

/// One file: with `count_only` only the hits; otherwise the hits are replaced, the copy is checked
/// and renamed over the file, and the hits are counted again in what was written.
pub fn process(path: &Path, request: &Request, count_only: bool) -> Outcome<Report> {
    let suffix = path
        .extension()
        .unwrap_or_default()
        .to_string_lossy()
        .to_ascii_lowercase();
    let flavor = match suffix.as_str() {
        "docx" => Flavor::Word,
        "odt" => Flavor::Open,
        "txt" | "md" | "markdown" | "csv" | "tsv" | "log" | "json" | "xml" | "html" | "htm" |
        "yaml" | "yml" | "toml" | "ics" | "py" | "js" | "ts" | "css" => return plain(path, &suffix, request, count_only),
        _ => return Err("Ersetzen geht in .docx, .odt und Textdateien. Für Zellen in .xlsx und .ods gibt es --cell.".into()),
    };
    let first = stamp_of(path)?;
    let mut opened = open(path, flavor)?;
    if !count_only && let Some(why) = refusal(&mut opened.archive, opened.flavor, &opened.names)? {
        return Err(format!("{why} Eine Änderung würde sie beschädigen."));
    }
    let (before, changed) = scan(&mut opened, request, !count_only)?;
    if count_only || before == 0 {
        return Ok(Report {
            before,
            replaced: 0,
            after: if count_only { 0 } else { before },
        });
    }
    // Counted again from what was written, with the same reading.
    let after = save(path, &mut opened, first, &changed, &[], |copy| {
        Ok(scan(&mut open(copy, flavor)?, request, false)?.0)
    })?;
    Ok(Report {
        before,
        replaced: before,
        after,
    })
}

// ---- the command ----

fn usage(problem: &str) -> ExitCode {
    eprintln!("replace: {problem}\n{USAGE}");
    ExitCode::from(2)
}

/// The cell mode: every file gets the same cells, each file all of them or none.
fn change_cells(files: &[&str], wanted: &[Cell], count_only: bool) -> ExitCode {
    let (mut written, mut errors) = (0, 0);
    for file in files {
        match cells::process(Path::new(file), wanted, count_only) {
            Ok(report) => {
                for (cell, (before, after)) in wanted.iter().zip(&report.cells) {
                    let after = after
                        .as_ref()
                        .map(|a| format!(" ersetzt=1 danach={a:?}"))
                        .unwrap_or_default();
                    written += usize::from(!after.is_empty());
                    println!("{file}: {}: vorher={before:?}{after}", cell.named);
                }
                if let Some(dropped) = report.dropped {
                    println!(
                        "{file}: Formelergebnisse entfernt={dropped}; Ergebnisse von Formeln entstehen erst beim Öffnen in einem Tabellenprogramm neu."
                    );
                }
                if report.pivot {
                    println!(
                        "{file}: Hinweis: Pivot-Tabellen werden erst beim Aktualisieren im Tabellenprogramm neu berechnet."
                    );
                }
            }
            Err(message) => {
                errors += 1;
                println!("{file}: Fehler: {message} (Datei unverändert)");
            }
        }
    }
    let changed = if count_only {
        String::new()
    } else {
        format!(" ersetzt={written}")
    };
    println!(
        "Summe: Dateien={} Zellen={}{changed} Fehler={errors}",
        files.len(),
        files.len() * wanted.len()
    );
    if errors == 0 {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    }
}

/// `replace <file>... --search <text> --replace <text> [--count-only] [--whole-paragraph]` or
/// `replace <file>... --cell <Blatt!Zelle> --text|--number|--formula <value>`, arguments after `replace`.
pub fn command(args: &[String]) -> ExitCode {
    let (mut files, mut search, mut replacement) = (Vec::new(), None, None);
    let (mut count_only, mut whole_paragraph, mut flags_done) = (false, false, false);
    let mut wanted: Vec<Cell> = Vec::new();
    let mut rest = args.iter();
    while let Some(arg) = rest.next() {
        match arg.as_str() {
            _ if flags_done || !arg.starts_with("--") => files.push(arg.as_str()),
            "--" => flags_done = true,
            "--help" => {
                println!(
                    "{USAGE}\n\nText (.docx, .odt and plain text such as .txt, .md, .csv): prints per file vorher=<hits before> ersetzt=<hits replaced> danach=<hits found again in the written file>.\n--count-only changes nothing and prints vorher only. --whole-paragraph matches only a paragraph (a line in plain text) that is the search (spaces around it do not count).\nThe search is exact text over the paragraph, also over runs, tabs and spaces; no patterns.\n\n{}",
                    cells::HELP
                );
                return ExitCode::SUCCESS;
            }
            "--count-only" => count_only = true,
            "--whole-paragraph" => whole_paragraph = true,
            "--cell" => {
                let Some(value) = rest.next() else {
                    return usage("--cell braucht Blatt und Zelle, z. B. Blatt!B2.");
                };
                match cells::address(value) {
                    Some(at) if wanted.iter().any(|cell| cell.at == at) => {
                        return usage(&format!("Die Zelle {value} ist doppelt genannt."));
                    }
                    Some(at) => wanted.push(Cell {
                        named: value.clone(),
                        at,
                        value: None,
                    }),
                    None => {
                        return usage(&format!(
                            "Keine Zelle: {value}. Erwartet Blatt!B2 oder Blatt!R2C2, wie der Lesebefehl sie nennt."
                        ));
                    }
                }
            }
            "--text" | "--number" | "--formula" => {
                let Some(given) = rest.next() else {
                    return usage(&format!("{arg} braucht einen Wert."));
                };
                let Some(cell) = wanted.last_mut().filter(|cell| cell.value.is_none()) else {
                    return usage(&format!(
                        "{arg} gehört hinter ein --cell, je Zelle ein Wert."
                    ));
                };
                match Value::parse(arg, given) {
                    Ok(value) => cell.value = Some(value),
                    Err(problem) => return usage(&problem),
                }
            }
            "--search" | "--replace" => {
                let Some(value) = rest.next() else {
                    return usage(&format!("{arg} braucht einen Text."));
                };
                if arg == "--search" {
                    search = Some(value.clone())
                } else {
                    replacement = Some(value.clone())
                }
            }
            other => return usage(&format!("Unbekannte Option {other}.")),
        }
    }
    if !wanted.is_empty() {
        if search.is_some() || replacement.is_some() || whole_paragraph {
            return usage(
                "--cell geht nicht zusammen mit --search, --replace oder --whole-paragraph.",
            );
        }
        if !count_only && let Some(cell) = wanted.iter().find(|cell| cell.value.is_none()) {
            return usage(&format!(
                "Für {} fehlt --text, --number oder --formula (zum Leeren: --text \"\").",
                cell.named
            ));
        }
        if files.is_empty() {
            return usage("Keine Datei genannt.");
        }
        return change_cells(&files, &wanted, count_only);
    }
    let Some(search) = search.filter(|s| !s.is_empty()) else {
        return usage("--search fehlt oder ist leer.");
    };
    if files.is_empty() {
        return usage("Keine Datei genannt.");
    }
    let replacement = match (replacement, count_only) {
        (Some(text), _) => text,
        (None, true) => String::new(),
        (None, false) => return usage("--replace fehlt (für löschen: --replace \"\")."),
    };
    if search.chars().any(|c| c.is_control() && c != '\t') {
        return usage(
            "Der Suchtext darf keinen Zeilenumbruch und kein Steuerzeichen enthalten (ein Tabulator ist erlaubt).",
        );
    }
    if replacement
        .chars()
        .any(|c| c.is_control() || matches!(c, '\u{fffe}' | '\u{ffff}'))
    {
        return usage(
            "Der Ersatztext darf keinen Tabulator, Zeilenumbruch oder anderes Steuerzeichen enthalten.",
        );
    }
    let request = Request {
        search,
        replacement,
        whole_paragraph,
    };
    let (mut sum, mut errors, mut warnings) = (Report::default(), 0, 0);
    // The replacement holds the search: more hits afterwards are expected then.
    let grows = request.replacement.contains(&request.search);
    for file in &files {
        match process(Path::new(file), &request, count_only) {
            Ok(report) if count_only => {
                println!("{file}: vorher={}", report.before);
                sum.before += report.before;
            }
            Ok(report) => {
                let warn = report.after > 0 && !grows;
                warnings += usize::from(warn);
                println!(
                    "{file}: vorher={} ersetzt={} danach={}{}",
                    report.before,
                    report.replaced,
                    report.after,
                    if warn {
                        format!(" Warnung: nach dem Schreiben noch {} Treffer", report.after)
                    } else {
                        String::new()
                    }
                );
                sum.before += report.before;
                sum.replaced += report.replaced;
                sum.after += report.after;
            }
            Err(message) => {
                errors += 1;
                println!("{file}: Fehler: {message} (Datei unverändert)");
            }
        }
    }
    if count_only {
        println!(
            "Summe: Dateien={} vorher={} Fehler={errors}",
            files.len(),
            sum.before
        );
    } else {
        println!(
            "Summe: Dateien={} vorher={} ersetzt={} danach={} Fehler={errors} Warnungen={warnings}",
            files.len(),
            sum.before,
            sum.replaced,
            sum.after
        );
    }
    if errors + warnings == 0 {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn package(parts: &[(&str, String)]) -> Vec<u8> {
        let mut writer = ZipWriter::new(std::io::Cursor::new(Vec::new()));
        for (name, xml) in parts {
            writer
                .start_file(*name, SimpleFileOptions::default())
                .unwrap();
            writer.write_all(xml.as_bytes()).unwrap();
        }
        writer.finish().unwrap().into_inner()
    }

    fn docx(text: &str) -> Vec<u8> {
        package(&[(
            "word/document.xml",
            format!(
                "<w:document xmlns:w=\"{W}\"><w:body><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:body></w:document>"
            ),
        )])
    }

    fn xlsx(value: &str) -> Vec<u8> {
        let main = "http://schemas.openxmlformats.org/spreadsheetml/2006/main";
        let links = "http://schemas.openxmlformats.org/officeDocument/2006/relationships";
        package(&[
            (
                "xl/workbook.xml",
                format!(
                    "<workbook xmlns=\"{main}\" xmlns:r=\"{links}\"><sheets><sheet name=\"A\" r:id=\"r1\"/></sheets></workbook>"
                ),
            ),
            (
                "xl/_rels/workbook.xml.rels",
                "<Relationships><Relationship Id=\"r1\" Target=\"sheet.xml\"/></Relationships>"
                    .into(),
            ),
            (
                "xl/sheet.xml",
                format!(
                    "<worksheet xmlns=\"{main}\"><sheetData><row r=\"1\"><c r=\"A1\"><v>{value}</v></c></row></sheetData></worksheet>"
                ),
            ),
        ])
    }

    /// The other program saves as most do: a new file renamed over the old one.
    fn saved_by_another(path: &Path) {
        fs::rename(path.with_extension("newer"), path).unwrap();
    }

    #[test]
    fn a_save_by_another_program_while_the_file_is_read_is_not_overwritten() {
        let folder = std::env::temp_dir().join(format!("lumen-meanwhile-{}", std::process::id()));
        fs::create_dir_all(&folder).unwrap();
        let text = Request {
            search: "alt".into(),
            replacement: "neu".into(),
            whole_paragraph: false,
        };
        let cell = [Cell {
            named: "A!A1".into(),
            at: cells::address("A!A1").unwrap(),
            value: Some(Value::Number("2".into())),
        }];
        for (name, held, newer) in [
            ("a.docx", docx("alt"), docx("alt und neuer")),
            ("a.xlsx", xlsx("1"), xlsx("1000000")),
        ] {
            let path = folder.join(name);
            fs::write(&path, held).unwrap();
            fs::write(path.with_extension("newer"), &newer).unwrap();
            MEANWHILE.set(Some(saved_by_another));
            let told = if name == "a.docx" {
                process(&path, &text, false).err()
            } else {
                cells::process(&path, &cell, false).err()
            };
            assert!(
                told.as_deref().is_some_and(|t| t.contains("geändert")),
                "{name}: {told:?}"
            );
            assert!(fs::read(&path).unwrap() == newer, "{name}: overwritten");
            fs::remove_file(&path).unwrap();
            assert_eq!(
                fs::read_dir(&folder).unwrap().count(),
                0,
                "{name}: leftover"
            );
        }
        fs::remove_dir(&folder).unwrap();
    }
}
