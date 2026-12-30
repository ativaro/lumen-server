//! `lumen-document replace <file>... --cell <Blatt!B2> (--text|--number|--formula) <value>`: cells of
//! `.xlsx` and `.ods` files, named as `blocks` names them (`Blatt!B2`, `Blatt!R2C2`).
//!
//! A cell keeps its style and only the XML of the cells and rows concerned is rewritten. Nothing here
//! computes a formula, and which formulas depend on a cell is not worked out (names, `INDIRECT` and
//! table references hide it), so after a change no saved result of any formula stays in the file: the
//! program that opens it computes them anew. Writing and checking the file is `replace.rs`.
//!
// every change parses the sheet again, which keeps overlapping changes in split and new rows
// simple; one pass per sheet if hundreds of cells in large sheets ever get slow.
use std::collections::{BTreeMap, HashMap};
use std::fs::File;
use std::path::Path;

use roxmltree::{Attribute, Node};

use crate::blocks::{shared_strings, sheet_cell, table_cell};
use crate::office::{Pack, R, all, child, is, parse};
use crate::replace::{
    self, Edit, Flavor, Opened, apply, escape_into, raw_replacement, read_part, tag_end,
};

const S: &str = "http://schemas.openxmlformats.org/spreadsheetml/2006/main";
const TABLE: &str = "urn:oasis:names:tc:opendocument:xmlns:table:1.0";
const OFFICE: &str = "urn:oasis:names:tc:opendocument:xmlns:office:1.0";
const TEXT: &str = "urn:oasis:names:tc:opendocument:xmlns:text:1.0";
const CALCEXT: &str = "urn:org:documentfoundation:names:experimental:calc:xmlns:calcext:1.0";
const OF: &str = "urn:oasis:names:tc:opendocument:xmlns:of:1.2";
pub(crate) const MOST_ROWS: u32 = 1_048_576;
pub(crate) const MOST_COLUMNS: u32 = 16_384;
const CHAIN: &str = "xl/calcChain.xml";

pub const HELP: &str = "Cells (.xlsx, .ods): --cell Blatt!B2 (or Blatt!R2C2, as the reading command `blocks` names them), each followed by one of\n--text <text> (an empty text empties the cell), --number <1234.5> (a dot, no thousands separator) or --formula <formula>.\nFormulas in .xlsx as in Excel: SUM(B2:B4), 'Blatt 2'!A1, commas between arguments. In .ods as `blocks` shows them: of:=SUM([.B2:.B4];[$Blatt.A1]).\nPrints per cell vorher and danach. In .ods vorher can read 120.00 EUR and danach 200: the cell keeps its format.\nA change drops every saved formula result: they are computed when a spreadsheet program opens the file.\n--count-only changes nothing and prints what the cells hold. All cells of a file are changed, or none.";

type Outcome<T> = Result<T, String>;

// ---- what was asked ----

#[derive(PartialEq)]
pub struct Address {
    sheet: String,
    row: u32,
    column: u32,
}

pub enum Value {
    Text(String),
    Number(String),
    Formula(String),
}

pub struct Cell {
    /// The address as it was written, for the result.
    pub named: String,
    pub at: Address,
    /// None only when the cells are just looked at.
    pub value: Option<Value>,
}

/// What one file said: per cell what it held and, unless only looked at, what it holds now.
pub struct Report {
    pub cells: Vec<(String, Option<String>)>,
    /// Saved formula results taken out; None when the file has no formula.
    pub dropped: Option<usize>,
    pub pivot: bool,
}

fn digits(text: &str) -> Option<u32> {
    let plain = !text.is_empty() && text.bytes().all(|b| b.is_ascii_digit());
    plain.then(|| text.parse().ok()).flatten()
}

fn inside(row: u32, column: u32) -> Option<(u32, u32)> {
    ((1..=MOST_ROWS).contains(&row) && (1..=MOST_COLUMNS).contains(&column))
        .then_some((row, column))
}

/// `B2` or `$B$2` as row and column.
fn a1(text: &str) -> Option<(u32, u32)> {
    let text = text.replace('$', "");
    let letters = text.bytes().take_while(u8::is_ascii_alphabetic).count();
    if !(1..=3).contains(&letters) {
        return None;
    }
    let column = text[..letters].bytes().fold(0u32, |sum, letter| {
        sum * 26 + u32::from(letter.to_ascii_uppercase() - b'A' + 1)
    });
    inside(digits(&text[letters..])?, column)
}

/// `R2C3` as row and column.
fn r1c1(text: &str) -> Option<(u32, u32)> {
    let (row, column) = text.strip_prefix(['R', 'r'])?.split_once(['C', 'c'])?;
    inside(digits(row)?, digits(column)?)
}

/// `Blatt!B2`, `Blatt!R2C2` or `'Mein Blatt'!B2`.
pub fn address(given: &str) -> Option<Address> {
    let (sheet, cell) = given.rsplit_once('!')?;
    let sheet = sheet
        .strip_prefix('\'')
        .and_then(|s| s.strip_suffix('\''))
        .map_or_else(|| sheet.to_string(), |s| s.replace("''", "'"));
    let (row, column) = r1c1(cell).or_else(|| a1(cell))?;
    (!sheet.is_empty()).then_some(Address { sheet, row, column })
}

impl Value {
    /// The value of `--text`, `--number` or `--formula`; the type is never guessed.
    pub fn parse(flag: &str, given: &str) -> Outcome<Value> {
        let illegal = |c: char| {
            (c.is_control() && !matches!(c, '\n' | '\t')) || matches!(c, '\u{fffe}' | '\u{ffff}')
        };
        match flag {
            "--number" => {
                let plain = given
                    .bytes()
                    .all(|b| b.is_ascii_digit() || b"+-.eE".contains(&b));
                match given.parse::<f64>() {
                    Ok(number) if plain && number.is_finite() => {
                        Ok(Value::Number(number.to_string()))
                    }
                    _ => Err(format!(
                        "Keine Zahl: {given}. Erwartet z. B. 1234.5 (Punkt, ohne Tausendertrennzeichen)."
                    )),
                }
            }
            "--formula" => {
                let body = given.strip_prefix("of:").unwrap_or(given);
                let empty = body.strip_prefix('=').unwrap_or(body).trim().is_empty();
                if empty || given.chars().any(|c| c.is_control() || illegal(c)) {
                    Err("Die Formel ist leer oder enthält Steuerzeichen.".into())
                } else {
                    Ok(Value::Formula(given.to_string()))
                }
            }
            _ => {
                let text = given.replace("\r\n", "\n");
                if text.chars().any(illegal) || text.chars().count() > 32_767 {
                    Err("Der Text enthält Steuerzeichen oder ist länger als eine Zelle fasst (32767 Zeichen).".into())
                } else {
                    Ok(Value::Text(text))
                }
            }
        }
    }
}

/// The formula as the file of this kind stores it. Only what would make the file unreadable or the
/// formula certainly wrong is refused: open quotes or brackets and the notation of the other kind.
pub(crate) fn formula(given: &str, odf: bool) -> Outcome<String> {
    let text = given.strip_prefix("of:").unwrap_or(given);
    let text = text.strip_prefix('=').unwrap_or(text);
    let open_end = "Die Formel ist unvollständig: Klammern oder Anführungszeichen schließen nicht.";
    let example = if odf {
        "In .ods steht eine Formel so, wie der Lesebefehl sie zeigt, z. B. of:=SUM([.B2:.B4];[$Blatt.A1])."
    } else {
        "Das ist die Schreibweise von .ods; in .xlsx z. B. SUM(B2:B4) oder 'Blatt 2'!A1."
    };
    // `plain` is the formula without what is quoted or in square brackets.
    let (mut open, mut quote, mut plain, mut last) = (Vec::new(), None, String::new(), ' ');
    let (mut other_notation, mut semicolon) = (!odf && given.starts_with("of:"), false);
    for c in text.chars() {
        if let Some(end) = quote {
            if c == end {
                quote = None;
            }
            continue;
        }
        let bracketed = open.contains(&']') || open.contains(&'}');
        match c {
            '"' | '\'' => quote = Some(c),
            '(' => open.push(')'),
            '[' => open.push(']'),
            '{' => open.push('}'),
            ')' | ']' | '}' if open.pop() != Some(c) => return Err(open_end.into()),
            ',' if odf && !bracketed => other_notation = true,
            ';' if !odf && !bracketed => semicolon = true,
            '.' if !odf && last == '[' => other_notation = true,
            _ => {}
        }
        if !open.contains(&']') {
            plain.push(c);
        }
        last = c;
    }
    if quote.is_some() || !open.is_empty() {
        return Err(open_end.into());
    }
    // In OpenFormula every cell stands in square brackets; a word followed by `(` is a function.
    let word = |c: char| c.is_alphanumeric() || matches!(c, '_' | '.' | '$');
    let mut rest = plain.as_str();
    while odf && let Some(start) = rest.find(word) {
        let tail = &rest[start..];
        let end = tail.find(|c| !word(c)).unwrap_or(tail.len());
        other_notation |= !tail[end..].starts_with('(') && a1(&tail[..end]).is_some();
        rest = &tail[end..];
    }
    if other_notation {
        return Err(example.into());
    } else if semicolon {
        return Err("In .xlsx trennt ein Komma die Argumente, z. B. SUM(B2,B4).".into());
    }
    let text = prefixed(text, odf)?;
    Ok(if odf { format!("of:={text}") } else { text })
}

pub(crate) fn escaped(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    for c in text.chars() {
        match c {
            '"' => out.push_str("&quot;"),
            c => escape_into(&mut out, c),
        }
    }
    out
}

// ---- functions newer than the file formats ----

/// Names that stand in an `.xlsx` with the prefix `_xlfn.` (FILTER and SORT have their own). The list is
/// XlsxWriter's without the complex-number functions (`IMCOT` and its like), which LibreOffice knows only bare.
const NEWER_XLSX: &str = "\
    ACOT ACOTH AGGREGATE ANCHORARRAY ARABIC ARRAYTOTEXT BASE BETA.DIST BETA.INV BINOM.DIST BINOM.DIST.RANGE \
    BINOM.INV BITAND BITLSHIFT BITOR BITRSHIFT BITXOR BYCOL BYROW CEILING.MATH CEILING.PRECISE CHISQ.DIST \
    CHISQ.DIST.RT CHISQ.INV CHISQ.INV.RT CHISQ.TEST CHOOSECOLS CHOOSEROWS COMBINA CONCAT CONFIDENCE.NORM \
    CONFIDENCE.T COT COTH COVARIANCE.P COVARIANCE.S CSC CSCH DAYS DECIMAL DROP ERF.PRECISE ERFC.PRECISE EXPAND \
    EXPON.DIST F.DIST F.DIST.RT F.INV F.INV.RT F.TEST FILTERXML FLOOR.MATH FLOOR.PRECISE FORECAST.ETS \
    FORECAST.ETS.CONFINT FORECAST.ETS.SEASONALITY FORECAST.ETS.STAT FORECAST.LINEAR FORMULATEXT GAMMA GAMMA.DIST \
    GAMMA.INV GAMMALN.PRECISE GAUSS HSTACK HYPGEOM.DIST IFNA IFS IMAGE ISFORMULA ISOMITTED ISOWEEKNUM \
    LOGNORM.DIST LOGNORM.INV MAKEARRAY MAP MAXIFS MINIFS MODE.MULT MODE.SNGL MUNIT NEGBINOM.DIST NORM.DIST \
    NORM.INV NORM.S.DIST NORM.S.INV NUMBERVALUE PDURATION PERCENTILE.EXC PERCENTILE.INC PERCENTRANK.EXC \
    PERCENTRANK.INC PERMUTATIONA PHI POISSON.DIST QUARTILE.EXC QUARTILE.INC QUERYSTRING RANDARRAY RANK.AVG \
    RANK.EQ REDUCE RRI SCAN SEC SECH SEQUENCE SHEET SHEETS SINGLE SKEW.P SORTBY STDEV.P STDEV.S SWITCH T.DIST \
    T.DIST.2T T.DIST.RT T.INV T.INV.2T T.TEST TAKE TEXTAFTER TEXTBEFORE TEXTJOIN TEXTSPLIT TOCOL TOROW UNICHAR \
    UNICODE UNIQUE VALUETOTEXT VAR.P VAR.S VSTACK WEBSERVICE WEIBULL.DIST WRAPCOLS WRAPROWS XLOOKUP XMATCH XOR \
    Z.TEST";
/// Names of that list that LibreOffice knows in an `.ods` only with the prefix `COM.MICROSOFT.`; each was
/// tried both ways.
const NEWER_ODS: &str = "\
    AGGREGATE BETA.DIST BETA.INV BINOM.DIST BINOM.INV CEILING.MATH CEILING.PRECISE CHISQ.DIST CHISQ.DIST.RT \
    CHISQ.INV CHISQ.INV.RT CHISQ.TEST CHOOSECOLS CHOOSEROWS CONCAT CONFIDENCE.NORM CONFIDENCE.T COVARIANCE.P \
    COVARIANCE.S DROP ERF.PRECISE ERFC.PRECISE EXPAND EXPON.DIST F.DIST F.DIST.RT F.INV F.INV.RT F.TEST \
    FILTERXML FLOOR.MATH FLOOR.PRECISE FORECAST.ETS FORECAST.ETS.CONFINT FORECAST.ETS.SEASONALITY \
    FORECAST.ETS.STAT FORECAST.LINEAR GAMMA.DIST GAMMA.INV GAMMALN.PRECISE HSTACK HYPGEOM.DIST IFS LOGNORM.DIST \
    LOGNORM.INV MAXIFS MINIFS MODE.MULT MODE.SNGL NEGBINOM.DIST NORM.DIST NORM.INV NORM.S.DIST NORM.S.INV \
    PERCENTILE.EXC PERCENTILE.INC PERCENTRANK.EXC PERCENTRANK.INC POISSON.DIST QUARTILE.EXC QUARTILE.INC \
    RANDARRAY RANK.AVG RANK.EQ SEQUENCE SORTBY STDEV.P STDEV.S SWITCH T.DIST T.DIST.2T T.DIST.RT T.INV T.INV.2T \
    T.TEST TAKE TEXTAFTER TEXTBEFORE TEXTJOIN TEXTSPLIT TOCOL TOROW UNIQUE VAR.P VAR.S VSTACK WEBSERVICE \
    WEIBULL.DIST WRAPCOLS WRAPROWS XLOOKUP XMATCH Z.TEST FILTER SORT";
/// The formula with the prefix each newer function needs; a program shows `#NAME?` without it.
/// Text in quotes and in square brackets is left alone, and so is a name that has a prefix already.
fn prefixed(text: &str, odf: bool) -> Outcome<String> {
    let mut out = String::with_capacity(text.len());
    let (mut name, mut quote, mut brackets) = (None, None, 0u32);
    for c in text.chars() {
        let free = quote.is_none() && brackets == 0;
        if free && (c.is_alphanumeric() || matches!(c, '_' | '.')) {
            name.get_or_insert(out.len());
        } else {
            if let Some(start) = name.take()
                && c == '('
            {
                let function = out[start..].to_ascii_uppercase();
                let list = if odf { NEWER_ODS } else { NEWER_XLSX };
                // Their variables need a prefix of their own.
                if !odf && matches!(function.as_str(), "LET" | "LAMBDA") {
                    return Err(
                        "LET und LAMBDA kann dieses Werkzeug in .xlsx nicht richtig speichern."
                            .into(),
                    );
                }
                let prefix = match function.as_str() {
                    "FILTER" | "SORT" if !odf => Some("_xlfn._xlws."),
                    f if list.split_whitespace().any(|newer| newer == f) => {
                        Some(if odf { "COM.MICROSOFT." } else { "_xlfn." })
                    }
                    _ => None,
                };
                if let Some(prefix) = prefix {
                    out.truncate(start);
                    out.push_str(prefix);
                    out.push_str(&function);
                }
            }
            match (quote, c) {
                (Some(end), c) if c == end => quote = None,
                (Some(_), _) => {}
                (None, '"' | '\'') => quote = Some(c),
                (None, '[') => brackets += 1,
                (None, ']') => brackets = brackets.saturating_sub(1),
                _ => {}
            }
        }
        out.push(c);
    }
    Ok(out)
}

// ---- ranges and XML changes ----

#[derive(Clone, Copy)]
struct Area {
    top: u32,
    left: u32,
    bottom: u32,
    right: u32,
}

impl Area {
    fn holds(&self, row: u32, column: u32) -> bool {
        (self.top..=self.bottom).contains(&row) && (self.left..=self.right).contains(&column)
    }

    fn name(&self) -> String {
        let (from, to) = (
            name_of(self.top, self.left),
            name_of(self.bottom, self.right),
        );
        if from == to {
            from
        } else {
            format!("{from}:{to}")
        }
    }
}

fn area(text: &str) -> Option<Area> {
    let (from, to) = text.split_once(':').unwrap_or((text, text));
    let ((top, left), (bottom, right)) = (a1(from)?, a1(to)?);
    Some(Area {
        top,
        left,
        bottom,
        right,
    })
}

pub(crate) fn name_of(row: u32, mut column: u32) -> String {
    let mut letters = Vec::new();
    while column > 0 {
        letters.push(b'A' + ((column - 1) % 26) as u8);
        column = (column - 1) / 26;
    }
    letters.reverse();
    format!("{}{row}", String::from_utf8_lossy(&letters))
}

/// The element's name as the file writes it, prefix included.
fn qname<'a>(src: &'a str, node: Node) -> &'a str {
    let rest = &src[node.range().start + 1..];
    let end = rest.find(|c: char| c.is_ascii_whitespace() || c == '/' || c == '>');
    &rest[..end.unwrap_or(0)]
}

/// The element's prefix with its colon, or nothing.
fn prefix<'a>(src: &'a str, node: Node) -> &'a str {
    let name = qname(src, node);
    name.find(':').map_or("", |at| &name[..=at])
}

/// The change that puts `content` into `parent`, in front of `next` or at its end.
fn insert(src: &str, parent: Node, next: Option<Node>, content: String) -> Edit {
    let range = parent.range();
    match next {
        Some(next) => (next.range().start..next.range().start, content),
        None if src[range.clone()].ends_with("/>") => (
            range.end - 2..range.end,
            format!(">{content}</{}>", qname(src, parent)),
        ),
        None => {
            let at = range.start + src[range.clone()].rfind("</").unwrap_or(0);
            (at..at, content)
        }
    }
}

fn attribute_in<'a, 'i>(
    node: Node<'a, 'i>,
    space: Option<&str>,
    name: &str,
) -> Option<Attribute<'a, 'i>> {
    node.attributes()
        .find(|a| a.namespace() == space && a.name() == name)
}

/// The change that takes an attribute out, with the space in front of it.
fn unset(src: &str, attribute: Attribute) -> Edit {
    let range = attribute.range();
    (
        src[..range.start].trim_end().len()..range.end,
        String::new(),
    )
}

// ---- the package ----

struct Part {
    bom: bool,
    was: String,
    now: String,
}

struct Book {
    odf: bool,
    opened: Opened,
    /// The parts read so far.
    parts: BTreeMap<String, Part>,
    removed: Vec<&'static str>,
    /// Of an `.xlsx`: name and part of every sheet, the shared strings and the relationships.
    sheets: Vec<(String, String)>,
    strings: Vec<String>,
    pack: Pack,
    /// A formula went with what a cell held.
    unchained: bool,
}

impl Book {
    fn load(path: &Path, flavor: Flavor) -> Outcome<Book> {
        let opened = replace::open(path, flavor)?;
        let file = File::open(path).map_err(|_| "Die Datei ist nicht lesbar.")?;
        let mut book = Book {
            odf: flavor == Flavor::Open,
            opened,
            parts: BTreeMap::new(),
            removed: Vec::new(),
            sheets: Vec::new(),
            strings: Vec::new(),
            pack: Pack::from_file(file, &HashMap::new())?,
            unchained: false,
        };
        if book.odf {
            book.read_in("content.xml")?;
            return Ok(book);
        }
        let links = book.pack.relations("xl/workbook.xml")?;
        let workbook = parse(book.read_in("xl/workbook.xml")?)?;
        let sheets = all(workbook.root_element(), S, "sheet")
            .filter_map(|sheet| {
                let part = links.get(sheet.attribute((R, "id"))?)?;
                Some((sheet.attribute("name")?.to_string(), part.clone()))
            })
            .collect();
        drop(workbook);
        book.sheets = sheets;
        if book.has("xl/sharedStrings.xml") {
            let strings = shared_strings(&parse(book.read_in("xl/sharedStrings.xml")?)?);
            book.strings = strings;
        }
        Ok(book)
    }

    fn has(&self, name: &str) -> bool {
        self.opened.names.iter().any(|n| n == name)
    }

    /// A part as it stands now, read from the package the first time.
    fn read_in(&mut self, name: &str) -> Outcome<&str> {
        if !self.parts.contains_key(name) {
            if !self.has(name) {
                return Err(format!("Office-Datei unvollständig: {name}"));
            }
            let (bom, was) = read_part(&mut self.opened.archive, name)?;
            let now = was.clone();
            self.parts.insert(name.to_string(), Part { bom, was, now });
        }
        Ok(&self.parts[name].now)
    }

    fn put(&mut self, name: &str, now: String) {
        if let Some(part) = self.parts.get_mut(name) {
            part.now = now;
        }
    }

    fn sheet_part(&self, sheet: &str) -> Outcome<String> {
        let found = self.sheets.iter().find(|(name, _)| name == sheet);
        found
            .map(|(_, part)| part.clone())
            .ok_or_else(|| no_sheet(sheet, self.sheets.iter().map(|(name, _)| name.as_str())))
    }

    /// What the cells hold, written as `blocks` writes it; every sheet is parsed once.
    fn read(&mut self, cells: &[Cell]) -> Outcome<Vec<String>> {
        let named = |cell: &Cell, error: String| format!("{}: {error}", cell.named);
        if self.odf {
            let document = parse(self.read_in("content.xml")?)?;
            let held = |cell: &Cell| ods_held(&document, &cell.at).map_err(|e| named(cell, e));
            return cells.iter().map(held).collect();
        }
        let mut parts = Vec::new();
        for cell in cells {
            let part = self
                .sheet_part(&cell.at.sheet)
                .map_err(|e| named(cell, e))?;
            self.read_in(&part)?;
            parts.push(part);
        }
        let mut sheets = HashMap::new();
        for part in &parts {
            if !sheets.contains_key(part) {
                let document = parse(&self.parts[part].now)?;
                sheets.insert(part.clone(), document);
            }
        }
        let held = |(cell, part): (&Cell, &String)| {
            let wanted = Some((cell.at.row, cell.at.column));
            let found = all(sheets[part].root_element(), S, "c")
                .find(|c| c.attribute("r").and_then(a1) == wanted);
            let held = found.map_or(Ok(String::new()), |c| sheet_cell(c, &self.strings));
            held.map_err(|e| named(cell, e))
        };
        cells.iter().zip(&parts).map(held).collect()
    }

    fn set(&mut self, at: &Address, value: &Value) -> Outcome<()> {
        if self.odf {
            let src = self.read_in("content.xml")?.to_string();
            let new = ods_set(src, at, value)?;
            self.put("content.xml", new);
            return Ok(());
        }
        let part = self.sheet_part(&at.sheet)?;
        let locked = self.table_edges(&part)?;
        let src = self.read_in(&part)?;
        let (new, had_formula) = xlsx_set(src, at, value, &locked)?;
        self.unchained |= had_formula && !matches!(value, Value::Formula(_));
        self.put(&part, new);
        Ok(())
    }

    /// Header and totals rows of the sheet's tables: their cells must say what the table says.
    fn table_edges(&mut self, sheet: &str) -> Outcome<Vec<(Area, String)>> {
        let mut edges = Vec::new();
        let mut tables: Vec<String> = self
            .pack
            .relations(sheet)?
            .into_values()
            .filter(|part| part.starts_with("xl/tables/"))
            .collect();
        tables.sort();
        for part in tables {
            let document = parse(self.read_in(&part)?)?;
            let table = document.root_element();
            let Some(whole) = table.attribute("ref").and_then(area) else {
                continue;
            };
            let name = table.attribute("displayName").or(table.attribute("name"));
            let name = name.unwrap_or("?").to_string();
            let count = |attribute, default| {
                table
                    .attribute(attribute)
                    .and_then(digits)
                    .unwrap_or(default)
            };
            let (head, foot) = (count("headerRowCount", 1), count("totalsRowCount", 0));
            if head > 0 {
                let bottom = whole.top + head - 1;
                edges.push((Area { bottom, ..whole }, name.clone()));
            }
            if foot > 0 {
                let top = whole.bottom.saturating_sub(foot - 1);
                edges.push((Area { top, ..whole }, name));
            }
        }
        Ok(edges)
    }

    /// Takes out every saved formula result and asks for a new calculation; the number taken out,
    /// or None when there is no formula.
    fn forget(&mut self) -> Outcome<Option<usize>> {
        if self.odf {
            let src = self.read_in("content.xml")?.to_string();
            let (new, dropped, formulas) = ods_forget(src)?;
            self.put("content.xml", new);
            return Ok(formulas.then_some(dropped));
        }
        let (mut dropped, mut formulas) = (0, false);
        let parts: Vec<String> = self.sheets.iter().map(|(_, part)| part.clone()).collect();
        for part in parts {
            let (new, gone, found) = xlsx_forget(self.read_in(&part)?)?;
            self.put(&part, new);
            dropped += gone;
            formulas |= found;
        }
        if formulas {
            let new = recalculate(self.read_in("xl/workbook.xml")?)?;
            self.put("xl/workbook.xml", new);
        }
        // The calculation chain names formula cells; it is only a cache and is rebuilt when missing.
        if self.unchained && self.has(CHAIN) {
            self.removed.push(CHAIN);
            let links = self.pack.relations("xl/workbook.xml")?;
            self.cut("xl/_rels/workbook.xml.rels", |item| {
                let id = item.attribute("Id");
                id.and_then(|id| links.get(id))
                    .is_some_and(|to| to == CHAIN)
            })?;
            self.cut("[Content_Types].xml", |item| {
                item.attribute("PartName") == Some("/xl/calcChain.xml")
            })?;
        }
        Ok(formulas.then_some(dropped))
    }

    /// Takes the matching children of the part's root element out.
    fn cut(&mut self, part: &str, gone: impl Fn(&Node) -> bool) -> Outcome<()> {
        let src = self.read_in(part)?;
        let document = parse(src)?;
        let edits = document
            .root_element()
            .children()
            .filter(|item| item.is_element() && gone(item))
            .map(|item| (item.range(), String::new()))
            .collect();
        let new = apply(src, edits)?;
        self.put(part, new);
        Ok(())
    }

    fn changed(&self) -> HashMap<String, Vec<u8>> {
        self.parts
            .iter()
            .filter(|(_, part)| part.now != part.was)
            .map(|(name, part)| {
                let bom = if part.bom { "\u{feff}" } else { "" };
                (name.clone(), format!("{bom}{}", part.now).into_bytes())
            })
            .collect()
    }

    fn pivot(&mut self) -> Outcome<bool> {
        Ok(if self.odf {
            let document = parse(self.read_in("content.xml")?)?;
            all(document.root_element(), TABLE, "data-pilot-table")
                .next()
                .is_some()
        } else {
            self.opened
                .names
                .iter()
                .any(|n| n.starts_with("xl/pivotTables/"))
        })
    }
}

fn no_sheet<'a>(sheet: &str, names: impl Iterator<Item = &'a str>) -> String {
    let names: Vec<&str> = names.collect();
    format!(
        "Das Blatt „{sheet}“ gibt es nicht; vorhanden: {}.",
        names.join(", ")
    )
}

/// One file: with `count_only` only what the cells hold; otherwise all cells are set, the copy is
/// checked and renamed over the file, and the cells are read again from what was written.
pub fn process(path: &Path, cells: &[Cell], count_only: bool) -> Outcome<Report> {
    let kind = path.extension().map(|e| e.to_string_lossy().to_lowercase());
    let flavor = match kind.as_deref() {
        Some("xlsx") => Flavor::Word,
        Some("ods") => Flavor::Open,
        _ => return Err("Nicht unterstützt: --cell ändert nur .xlsx- und .ods-Dateien; Für Text in .docx, .odt und Textdateien gibt es --search/--replace.".into()),
    };
    let first = replace::stamp_of(path)?;
    let mut book = Book::load(path, flavor)?;
    if !count_only
        && let Some(why) = replace::refusal(&mut book.opened.archive, flavor, &book.opened.names)?
    {
        return Err(format!("{why} Eine Änderung würde sie beschädigen."));
    }
    let before = book.read(cells)?;
    if count_only {
        return Ok(Report {
            cells: before.into_iter().map(|held| (held, None)).collect(),
            dropped: None,
            pivot: false,
        });
    }
    for cell in cells {
        let value = cell.value.as_ref().ok_or("Ein Wert fehlt.")?;
        book.set(&cell.at, value)
            .map_err(|e| format!("{}: {e}", cell.named))?;
    }
    let dropped = book.forget()?;
    let pivot = book.pivot()?;
    let (changed, removed) = (book.changed(), book.removed.clone());
    let after = replace::save(path, &mut book.opened, first, &changed, &removed, |copy| {
        Book::load(copy, flavor)?.read(cells)
    })?;
    Ok(Report {
        cells: before
            .into_iter()
            .zip(after.into_iter().map(Some))
            .collect(),
        dropped,
        pivot,
    })
}

// ---- xlsx ----

/// The sheet with this cell set, and whether a formula went with what the cell held.
fn xlsx_set(
    src: &str,
    at: &Address,
    value: &Value,
    locked: &[(Area, String)],
) -> Outcome<(String, bool)> {
    let (row, column) = (at.row, at.column);
    let document = parse(src)?;
    let root = document.root_element();
    let data = child(root, S, "sheetData").ok_or("Das Blatt hat keine Zellen.")?;

    for merge in all(root, S, "mergeCell") {
        if let Some(merged) = merge.attribute("ref").and_then(area)
            && merged.holds(row, column)
            && (merged.top, merged.left) != (row, column)
        {
            return Err(format!(
                "Die Zelle gehört zu den verbundenen Zellen {}; ihr Inhalt steht in {}.",
                merged.name(),
                name_of(merged.top, merged.left)
            ));
        }
    }
    for formula in all(data, S, "f") {
        if matches!(formula.attribute("t"), Some("array" | "dataTable"))
            && let Some(matrix) = formula.attribute("ref").and_then(area)
            && matrix.holds(row, column)
        {
            return Err(format!(
                "Die Zelle gehört zur Matrixformel oder Datentabelle {}; sie wird nicht einzeln geändert.",
                matrix.name()
            ));
        }
    }
    if let Some((_, table)) = locked.iter().find(|(edge, _)| edge.holds(row, column)) {
        return Err(format!(
            "Die Zelle ist Überschrift oder Ergebniszeile der Excel-Tabelle „{table}“; sie wird nicht geändert."
        ));
    }

    let (mut line, mut next_line) = (None, None);
    for node in data.children().filter(|n| is(*n, S, "row")) {
        let number = node.attribute("r").and_then(digits);
        let number = number.ok_or("Eine Zeile ohne Nummer; so wird das Blatt nicht geändert.")?;
        if number >= row {
            if number == row {
                line = Some(node);
            } else {
                next_line = Some(node);
            }
            break;
        }
    }
    let (mut old, mut next) = (None, None);
    for node in line
        .iter()
        .flat_map(|l| l.children().filter(|n| is(*n, S, "c")))
    {
        let found = node.attribute("r").and_then(a1);
        let (_, found) =
            found.ok_or("Eine Zelle ohne Adresse; so wird das Blatt nicht geändert.")?;
        if found >= column {
            if found == column {
                old = Some(node);
            } else {
                next = Some(node);
            }
            break;
        }
    }
    let had = old.and_then(|cell| child(cell, S, "f"));
    if let Some(master) = had
        && master.attribute("t") == Some("shared")
        && master.attribute("ref").is_some()
        && all(data, S, "f").any(|other| {
            other != master
                && other.attribute("t") == Some("shared")
                && other.attribute("si") == master.attribute("si")
        })
    {
        return Err(
            "Die Zelle trägt die gemeinsame Formel weiterer Zellen; sie wird nicht geändert."
                .into(),
        );
    }

    // An existing cell keeps its style; a new one takes that of its row or else of its column.
    let style = match old {
        Some(cell) => cell.attribute("s"),
        None => line
            .filter(|l| matches!(l.attribute("customFormat"), Some("1" | "true")))
            .and_then(|l| l.attribute("s"))
            .or_else(|| {
                all(root, S, "col")
                    .find(|c| {
                        let side = |name| c.attribute(name).and_then(digits).unwrap_or(0);
                        (side("min")..=side("max")).contains(&column)
                    })
                    .and_then(|c| c.attribute("style"))
            }),
    };
    let p = prefix(src, data);
    let mut cell = format!("<{p}c r=\"{}\"", name_of(row, column));
    if let Some(style) = style {
        cell.push_str(&format!(" s=\"{}\"", escaped(style)));
    }
    let mut body = match value {
        Value::Text(text) if text.is_empty() => String::new(),
        Value::Text(text) => {
            cell.push_str(" t=\"inlineStr\"");
            format!(
                "<{p}is><{p}t xml:space=\"preserve\">{}</{p}t></{p}is>",
                escaped(text)
            )
        }
        Value::Number(number) => format!("<{p}v>{number}</{p}v>"),
        Value::Formula(given) => format!("<{p}f>{}</{p}f>", escaped(&formula(given, false)?)),
    };
    for other in old.iter().flat_map(|c| c.children()) {
        if other.is_element() && !["f", "v", "is"].iter().any(|n| is(other, S, n)) {
            body.push_str(&src[other.range()]);
        }
    }
    if body.is_empty() {
        cell.push_str("/>");
    } else {
        cell.push_str(&format!(">{body}</{p}c>"));
    }

    let mut edits = Vec::new();
    match (line, old) {
        (_, Some(old)) => edits.push((old.range(), cell)),
        (Some(line), None) => {
            edits.push(insert(src, line, next, cell));
            // `spans` is an optional hint that would now be wrong.
            edits.extend(attribute_in(line, None, "spans").map(|a| unset(src, a)));
        }
        (None, None) => {
            let line = format!("<{p}row r=\"{row}\">{cell}</{p}row>");
            edits.push(insert(src, data, next_line, line));
        }
    }
    if old.is_none()
        && let Some(used) = child(root, S, "dimension").and_then(|d| attribute_in(d, None, "ref"))
        && let Some(was) = area(used.value())
        && !was.holds(row, column)
    {
        let now = Area {
            top: was.top.min(row),
            left: was.left.min(column),
            bottom: was.bottom.max(row),
            right: was.right.max(column),
        };
        edits.push((used.range_value(), now.name()));
    }
    Ok((apply(src, edits)?, had.is_some()))
}

/// The sheet without any saved formula result, how many there were, and whether it has a formula.
fn xlsx_forget(src: &str) -> Outcome<(String, usize, bool)> {
    let document = parse(src)?;
    let root = document.root_element();
    // The other cells of a matrix formula or data table hold results without a formula of their own.
    let matrices: Vec<Area> = all(root, S, "f")
        .filter(|f| matches!(f.attribute("t"), Some("array" | "dataTable")))
        .filter_map(|f| f.attribute("ref").and_then(area))
        .collect();
    let (mut edits, mut dropped, mut formulas) = (Vec::new(), 0, false);
    for cell in all(root, S, "c") {
        let own = child(cell, S, "f").is_some();
        formulas |= own;
        let spilled = || {
            let at = cell.attribute("r").and_then(a1);
            at.is_some_and(|(row, column)| matrices.iter().any(|m| m.holds(row, column)))
        };
        if !own && !spilled() {
            continue;
        }
        let saved: Vec<Node> = cell
            .children()
            .filter(|n| is(*n, S, "v") || is(*n, S, "is"))
            .collect();
        if saved.is_empty() {
            continue;
        }
        dropped += 1;
        edits.extend(saved.iter().map(|n| (n.range(), String::new())));
        edits.extend(attribute_in(cell, None, "t").map(|a| unset(src, a)));
    }
    Ok((apply(src, edits)?, dropped, formulas))
}

/// The workbook with the request to calculate everything when it is opened.
fn recalculate(src: &str) -> Outcome<String> {
    let document = parse(src)?;
    let root = document.root_element();
    let edit = match child(root, S, "calcPr") {
        Some(settings) => match attribute_in(settings, None, "fullCalcOnLoad") {
            Some(flag) => (flag.range_value(), "1".to_string()),
            None => {
                let end = tag_end(src, settings.range().start).ok_or("XML nicht lesbar.")?;
                let at = if src[..end].ends_with('/') {
                    end - 1
                } else {
                    end
                };
                (at..at, " fullCalcOnLoad=\"1\"".to_string())
            }
        },
        // The schema fixes the order: behind the sheets and what may follow them.
        None => {
            let before = [
                "sheets",
                "functionGroups",
                "externalReferences",
                "definedNames",
            ];
            let last = root
                .children()
                .rfind(|n| before.iter().any(|name| is(*n, S, name)))
                .ok_or("Die Arbeitsmappe nennt keine Blätter.")?;
            let p = prefix(src, root);
            let end = last.range().end;
            (end..end, format!("<{p}calcPr fullCalcOnLoad=\"1\"/>"))
        }
    };
    apply(src, vec![edit])
}

// ---- ods ----

/// A row or cell, where it starts (counted from 1) and for how many it stands.
type Placed<'a, 'i> = (Node<'a, 'i>, u32, u32);

fn placed<'a, 'i>(
    nodes: impl IntoIterator<Item = Node<'a, 'i>>,
    repeat: &str,
    most: u32,
) -> Outcome<Vec<Placed<'a, 'i>>> {
    let mut at = 1u32;
    let place = |node: Node<'a, 'i>| {
        let count = node
            .attribute((TABLE, repeat))
            .map_or(Some(1), |value| digits(value.trim()))
            .filter(|count| (1..=most).contains(count))
            .ok_or("Ungültige Wiederholung in der Tabelle.")?;
        let first = at;
        at = at.saturating_add(count);
        Ok((node, first, count))
    };
    nodes.into_iter().map(place).collect()
}

fn row_nodes<'a, 'i>(node: Node<'a, 'i>, found: &mut Vec<Node<'a, 'i>>) {
    for part in node.children() {
        if is(part, TABLE, "table-row") {
            found.push(part);
        } else if ["table-header-rows", "table-rows", "table-row-group"]
            .iter()
            .any(|name| is(part, TABLE, name))
        {
            row_nodes(part, found);
        }
    }
}

/// The rows of a sheet, also those in header and grouped rows, not those of tables inside cells.
fn lines<'a, 'i>(table: Node<'a, 'i>) -> Outcome<Vec<Placed<'a, 'i>>> {
    let mut rows = Vec::new();
    row_nodes(table, &mut rows);
    placed(rows, "number-rows-repeated", MOST_ROWS)
}

fn cells_of<'a, 'i>(row: Node<'a, 'i>) -> Outcome<Vec<Placed<'a, 'i>>> {
    let cells = row
        .children()
        .filter(|n| is(*n, TABLE, "table-cell") || is(*n, TABLE, "covered-table-cell"));
    placed(cells, "number-columns-repeated", MOST_COLUMNS)
}

fn ods_sheets<'a, 'i>(document: &'a roxmltree::Document<'i>) -> impl Iterator<Item = Node<'a, 'i>> {
    all(document.root_element(), OFFICE, "spreadsheet")
        .flat_map(|sheets| sheets.children().filter(|n| is(*n, TABLE, "table")))
}

fn ods_sheet<'a, 'i>(document: &'a roxmltree::Document<'i>, sheet: &str) -> Outcome<Node<'a, 'i>> {
    ods_sheets(document)
        .find(|table| table.attribute((TABLE, "name")) == Some(sheet))
        .ok_or_else(|| {
            no_sheet(
                sheet,
                ods_sheets(document).filter_map(|t| t.attribute((TABLE, "name"))),
            )
        })
}

/// The ranges that cells with these two size attributes span: merged cells or matrix formulas.
fn spans(table: Node, columns: &str, rows: &str) -> Outcome<Vec<Area>> {
    let mut found = Vec::new();
    for (row, top, _) in lines(table)? {
        for (cell, left, _) in cells_of(row)? {
            let size = |name| {
                let value = cell.attribute((TABLE, name)).and_then(digits);
                value.unwrap_or(1).clamp(1, MOST_ROWS)
            };
            let (wide, high) = (size(columns), size(rows));
            if wide > 1 || high > 1 {
                found.push(Area {
                    top,
                    left,
                    bottom: top + high - 1,
                    right: left + wide - 1,
                });
            }
        }
    }
    Ok(found)
}

fn matrices(table: Node) -> Outcome<Vec<Area>> {
    spans(
        table,
        "number-matrix-columns-spanned",
        "number-matrix-rows-spanned",
    )
}

/// The change that turns a repeated row or cell into what is before, the one wanted and the rest.
fn split(src: &str, node: Node, repeat: &str, before: u32, after: u32) -> Outcome<Edit> {
    let range = node.range();
    let value = attribute_in(node, Some(TABLE), repeat).ok_or("Wiederholung ohne Angabe.")?;
    let value = value.range_value();
    let copy = |count: u32| {
        let (head, tail) = (&src[range.start..value.start], &src[value.end..range.end]);
        format!("{head}{count}{tail}")
    };
    let mut out = String::new();
    if before > 0 {
        out.push_str(&copy(before));
    }
    out.push_str(&copy(1));
    if after > 0 {
        out.push_str(&copy(after));
    }
    Ok((range, out))
}

/// Where a cell is, or the next change needed before it is an element of its own.
enum Place<'a, 'i> {
    Change(Edit),
    Alone(Node<'a, 'i>),
}

fn ods_place<'a, 'i>(
    src: &str,
    table: Node<'a, 'i>,
    row: u32,
    column: u32,
) -> Outcome<Place<'a, 'i>> {
    let p = prefix(src, table);
    if p.is_empty() {
        return Err("Die Tabelle hat keinen Namensraum-Präfix; sie wird nicht geändert.".into());
    }
    let lines = lines(table)?;
    let Some(&(line, first, count)) = lines.iter().find(|(_, first, count)| row < first + count)
    else {
        let length = lines
            .last()
            .map_or(0, |(_, first, count)| first + count - 1);
        let empty = format!("<{p}table-cell/></{p}table-row>");
        let mut new = String::new();
        if row - 1 > length {
            let gap = row - 1 - length;
            new = format!("<{p}table-row {p}number-rows-repeated=\"{gap}\">{empty}");
        }
        new.push_str(&format!("<{p}table-row>{empty}"));
        let last = table
            .children()
            .rfind(|n| {
                [
                    "table-row",
                    "table-header-rows",
                    "table-rows",
                    "table-row-group",
                ]
                .iter()
                .any(|name| is(*n, TABLE, name))
            })
            .ok_or("Das Blatt hat keine Zeilen.")?;
        let end = last.range().end;
        return Ok(Place::Change((end..end, new)));
    };
    if count > 1 {
        let (before, after) = (row - first, first + count - 1 - row);
        return split(src, line, "number-rows-repeated", before, after).map(Place::Change);
    }
    let cells = cells_of(line)?;
    let Some(&(cell, first, count)) = cells
        .iter()
        .find(|(_, first, count)| column < first + count)
    else {
        let width = cells
            .last()
            .map_or(0, |(_, first, count)| first + count - 1);
        let mut new = String::new();
        if column - 1 > width {
            let gap = column - 1 - width;
            new = format!("<{p}table-cell {p}number-columns-repeated=\"{gap}\"/>");
        }
        new.push_str(&format!("<{p}table-cell/>"));
        return Ok(Place::Change(insert(src, line, None, new)));
    };
    if count > 1 {
        let (before, after) = (column - first, first + count - 1 - column);
        return split(src, cell, "number-columns-repeated", before, after).map(Place::Change);
    }
    Ok(Place::Alone(cell))
}

/// Splits and pads until the cell is an element of its own.
fn ods_single(mut src: String, sheet: &str, row: u32, column: u32) -> Outcome<String> {
    loop {
        let edit = {
            let document = parse(&src)?;
            match ods_place(&src, ods_sheet(&document, sheet)?, row, column)? {
                Place::Change(edit) => edit,
                Place::Alone(_) => break,
            }
        };
        src = apply(&src, vec![edit])?;
    }
    Ok(src)
}

/// Why this cell of the sheet may not be set on its own.
fn ods_refusal(table: Node, row: u32, column: u32) -> Outcome<()> {
    for merged in spans(table, "number-columns-spanned", "number-rows-spanned")? {
        if merged.holds(row, column) && (merged.top, merged.left) != (row, column) {
            return Err(format!(
                "Die Zelle gehört zu den verbundenen Zellen {}; ihr Inhalt steht in {}.",
                merged.name(),
                name_of(merged.top, merged.left)
            ));
        }
    }
    if let Some(matrix) = matrices(table)?.iter().find(|m| m.holds(row, column)) {
        return Err(format!(
            "Die Zelle gehört zur Matrixformel {}; sie wird nicht einzeln geändert.",
            matrix.name()
        ));
    }
    Ok(())
}

fn ods_set(mut src: String, at: &Address, value: &Value) -> Outcome<String> {
    let (row, column) = (at.row, at.column);
    let mut checked = false;
    loop {
        let edit = {
            let document = parse(&src)?;
            let table = ods_sheet(&document, &at.sheet)?;
            // On the sheet as it was, before anything is split.
            if !checked {
                ods_refusal(table, row, column)?;
                checked = true;
            }
            match ods_place(&src, table, row, column)? {
                Place::Change(edit) => edit,
                Place::Alone(cell) => {
                    let mut edits = vec![(cell.range(), ods_cell(&src, cell, value)?)];
                    // The `of:` of a formula is a namespace prefix; undeclared, it is not read.
                    let root = document.root_element();
                    if matches!(value, Value::Formula(_))
                        && root.lookup_namespace_uri(Some("of")).is_none()
                    {
                        let at = root.range().start + 1 + qname(&src, root).len();
                        edits.push((at..at, format!(" xmlns:of=\"{OF}\"")));
                    }
                    return apply(&src, edits);
                }
            }
        };
        src = apply(&src, vec![edit])?;
    }
}

/// What an `.ods` cell holds; empty when the sheet does not reach that far.
fn ods_held(document: &roxmltree::Document, at: &Address) -> Outcome<String> {
    for (row, first, count) in lines(ods_sheet(document, &at.sheet)?)? {
        if at.row < first + count {
            let cells = cells_of(row)?;
            let found = cells
                .iter()
                .find(|(_, first, count)| at.column < first + count);
            return Ok(found.map_or(String::new(), |(cell, ..)| table_cell(*cell)));
        }
    }
    Ok(String::new())
}

/// One line of a cell. ODF drops spaces at the ends and collapses runs: those are `text:s`.
pub(crate) fn ods_paragraph(line: &str, p: &str) -> Outcome<String> {
    let spaces = |count: usize| match count {
        0 => String::new(),
        1 => format!("<{p}:s/>"),
        more => format!("<{p}:s {p}:c=\"{more}\"/>"),
    };
    let inner = line.trim_matches(' ');
    let lead = line.len() - line.trim_start_matches(' ').len();
    let trail = line.len() - lead - inner.len();
    let pieces: Outcome<Vec<String>> = inner
        .split('\t')
        .map(|piece| raw_replacement(piece, Flavor::Open, Some(p)))
        .collect();
    Ok(format!(
        "<{p}:p>{}{}{}</{p}:p>",
        spaces(lead),
        pieces?.join(&format!("<{p}:tab/>")),
        spaces(trail)
    ))
}

/// The attributes that say what a cell's saved value is.
fn value_attributes<'a, 'i>(cell: Node<'a, 'i>) -> impl Iterator<Item = Attribute<'a, 'i>> {
    cell.attributes().filter(|a| match a.namespace() {
        Some(OFFICE) => matches!(
            a.name(),
            "value-type"
                | "value"
                | "date-value"
                | "time-value"
                | "boolean-value"
                | "string-value"
                | "currency"
        ),
        Some(CALCEXT) => a.name() == "value-type",
        _ => false,
    })
}

/// The text a cell shows, without its note, pictures and shapes.
fn shown(node: &Node) -> bool {
    node.tag_name().namespace() == Some(TEXT) || is(*node, TABLE, "table")
}

/// The cell with its new content and everything else it had: style, note, pictures, size.
fn ods_cell(src: &str, cell: Node, value: &Value) -> Outcome<String> {
    let need = |space| {
        cell.lookup_prefix(space)
            .filter(|p| !p.is_empty())
            .ok_or("Ein Namensraum der Tabelle hat kein Präfix.")
    };
    let (office, table) = (need(OFFICE)?, need(TABLE)?);
    let calcext = cell.lookup_prefix(CALCEXT);
    // A number leaves a percentage or an amount of money what it was.
    let kept = cell.attribute((OFFICE, "value-type")).filter(|kind| {
        matches!(value, Value::Number(_)) && ["percentage", "currency"].contains(kind)
    });

    let start = cell.range().start;
    let close = tag_end(src, start).ok_or("XML nicht lesbar.")?;
    let tag = src[start..close].trim_end_matches('/');
    let gone = value_attributes(cell)
        .filter(|a| !(a.name() == "currency" && kept == Some("currency")))
        .chain(attribute_in(cell, Some(TABLE), "formula"))
        .chain(attribute_in(cell, Some(TABLE), "number-columns-repeated"))
        .map(|a| {
            let (range, text) = unset(src, a);
            (range.start - start..range.end - start, text)
        })
        .collect();
    let mut new = apply(tag, gone)?;
    // The type of the value, `value` with it where there is one, and LibreOffice's copy of the type.
    let typed = |kind: &str, value: String| {
        let copy = calcext.map(|c| format!(" {c}:value-type=\"{kind}\""));
        format!(
            " {office}:value-type=\"{kind}\"{value}{}",
            copy.unwrap_or_default()
        )
    };
    let text = match value {
        Value::Text(text) if text.is_empty() => String::new(),
        Value::Text(text) => {
            new.push_str(&typed("string", String::new()));
            let p = need(TEXT)?;
            let lines: Outcome<String> = text.split('\n').map(|l| ods_paragraph(l, p)).collect();
            lines?
        }
        Value::Number(number) => {
            let amount = format!(" {office}:value=\"{number}\"");
            new.push_str(&typed(kept.unwrap_or("float"), amount));
            let p = need(TEXT)?;
            format!("<{p}:p>{number}</{p}:p>")
        }
        Value::Formula(given) => {
            let stored = escaped(&formula(given, true)?);
            new.push_str(&format!(" {table}:formula=\"{stored}\""));
            String::new()
        }
    };

    let (mut body, mut placed) = (String::new(), false);
    for part in cell.children().filter(Node::is_element) {
        if !shown(&part) {
            body.push_str(&src[part.range()]);
        } else if !placed {
            body.push_str(&text);
            placed = true;
        }
    }
    if !placed {
        body.push_str(&text);
    }
    if body.is_empty() {
        new.push_str("/>");
    } else {
        new.push_str(&format!(">{body}</{}>", qname(src, cell)));
    }
    Ok(new)
}

/// A cell that holds a matrix result, has no formula of its own and shares its element with others.
fn shared_result(src: &str) -> Outcome<Option<(String, u32, u32)>> {
    let document = parse(src)?;
    for table in ods_sheets(&document) {
        let matrices = matrices(table)?;
        if matrices.is_empty() {
            continue;
        }
        for (line, top, high) in lines(table)? {
            for (cell, left, wide) in cells_of(line)? {
                if (high == 1 && wide == 1)
                    || cell.attribute((TABLE, "formula")).is_some()
                    || cell.attribute((OFFICE, "value-type")).is_none()
                {
                    continue;
                }
                let hit = matrices.iter().find(|m| {
                    m.top < top + high && top <= m.bottom && m.left < left + wide && left <= m.right
                });
                if let Some(matrix) = hit {
                    let name = table.attribute((TABLE, "name")).unwrap_or("").to_string();
                    return Ok(Some((name, top.max(matrix.top), left.max(matrix.left))));
                }
            }
        }
    }
    Ok(None)
}

/// The sheets without any saved formula result, how many there were, and whether there is a formula.
fn ods_forget(mut src: String) -> Outcome<(String, usize, bool)> {
    while let Some((sheet, row, column)) = shared_result(&src)? {
        src = ods_single(src, &sheet, row, column)?;
    }
    let document = parse(&src)?;
    let (mut edits, mut dropped, mut formulas) = (Vec::new(), 0, false);
    for table in ods_sheets(&document) {
        let matrices = matrices(table)?;
        for (line, row, _) in lines(table)? {
            for (cell, column, _) in cells_of(line)? {
                let own = cell.attribute((TABLE, "formula")).is_some();
                formulas |= own;
                if !own && !matrices.iter().any(|m| m.holds(row, column)) {
                    continue;
                }
                let before = edits.len();
                edits.extend(value_attributes(cell).map(|a| unset(&src, a)));
                edits.extend(
                    cell.children()
                        .filter(|n| n.is_element() && shown(n))
                        .map(|n| (n.range(), String::new())),
                );
                dropped += usize::from(edits.len() > before);
            }
        }
    }
    let new = apply(&src, edits)?;
    Ok((new, dropped, formulas))
}
