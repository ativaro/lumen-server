//! `lumen-document create <file.xlsx|.ods>`: a new spreadsheet from one JSON object on standard input.
//!
//! The package is built in one pass and written beside the target. The reader of `blocks` must find
//! every cell there; only then does the file get its name, which never replaces a file.

use std::collections::{BTreeMap, BTreeSet, HashMap, HashSet};
use std::fs::{self, File, OpenOptions};
use std::io::{Cursor, ErrorKind, Read, Write};
use std::path::Path;
use std::process::ExitCode;

use zip::write::SimpleFileOptions;
use zip::{CompressionMethod, ZipWriter};

use crate::blocks;
use crate::cells::{MOST_COLUMNS, MOST_ROWS, Value, escaped, formula, name_of, ods_paragraph};
use crate::json::{self, Json};
use crate::office::{self, Pack, moment};
use crate::replace::Temporary;

const USAGE: &str = "usage: lumen-document create <file.xlsx|.ods> < table.json   (format and example: create --help)";

/// The line that starts with `{"sheets"` is run by the tests.
const HELP: &str = r#"usage: lumen-document create <file.xlsx|.ods> < table.json

A new spreadsheet from one JSON object on standard input. An existing file is never overwritten.

{"sheets":[{"name":"Rechnungen","header":true,"columns":["text","date","EUR"],"rows":[["Nummer","Datum","Betrag"],["R-1",{"date":"2026-01-31"},1234.5],["Summe",null,{"formula":"SUM(C2:C2)"}]]}]}

rows: every row of the sheet, from row 1; "header": true sets row 1 bold (a date there stays plain).
cell: a string is text (also "=A1" and "12"), a number, true or false, null (empty), {"date":"JJJJ-MM-TT"} or
  {"formula":"...","result":...}.
columns (optional, one per column): "text", "integer", "decimal" (2 places), "percent" (0.19 shows 19.00 %),
  "date", a currency code such as "EUR", or null. A date is still written as {"date":...}.
formula: .xlsx as in Excel, SUM(C2:C4), commas between arguments; .ods as `blocks` shows it, of:=SUM([.C2:.C4]).
  A cell shows one value: array arithmetic like SUM((A1:A3>1)*B1:B3) gives an error, and UNIQUE, SORT or
  FILTER show only their first result. Use SUMPRODUCT, SUMIFS, COUNTIFS.
result (optional): the formula's value as you computed it. It is stored as given and not checked; LibreOffice,
  `blocks` and previews show it as it is. Give none unless a reader without a spreadsheet program needs one:
  without it the value is computed when a spreadsheet program opens the file.
Then read with `blocks` and change with `replace <file> --cell`."#;

const MOST_INPUT: u64 = 16 * 1024 * 1024;
/// How many formula cells and doubtful texts the receipt names.
const MOST_NAMED: usize = 20;

const MAIN: &str = "http://schemas.openxmlformats.org/spreadsheetml/2006/main";
const LINKS: &str = "http://schemas.openxmlformats.org/officeDocument/2006/relationships";
const PACKAGE: &str = "http://schemas.openxmlformats.org/package/2006";
const KIND: &str = "application/vnd.openxmlformats-officedocument.spreadsheetml";
const ODS: &str = "application/vnd.oasis.opendocument.spreadsheet";

type Outcome<T> = Result<T, String>;

enum Scalar {
    Text(String),
    Number(f64),
    Bool(bool),
    /// Days since 1970-01-01.
    Date(i64),
}

struct Cell {
    /// The value, or with a formula its given result.
    value: Option<Scalar>,
    /// As the file stores it.
    formula: Option<String>,
}

impl Cell {
    fn empty(&self) -> bool {
        self.value.is_none() && self.formula.is_none()
    }
}

struct Sheet {
    name: String,
    header: bool,
    /// Per column its format; "" for none.
    columns: Vec<String>,
    rows: Vec<Vec<Cell>>,
}

impl Sheet {
    /// The format a cell is written with: a date is always one, and the header row is bold.
    fn style(&self, row: usize, column: usize, cell: &Cell) -> &str {
        if matches!(cell.value, Some(Scalar::Date(_))) {
            "date"
        } else if self.header && row == 0 {
            "head"
        } else {
            self.columns.get(column).map_or("", String::as_str)
        }
    }

    /// Column widths in characters, by the longest content as it is shown.
    fn widths(&self) -> Vec<usize> {
        let columns = self.rows.iter().map(Vec::len).max().unwrap_or(0);
        let mut widths = vec![8; columns.max(self.columns.len())];
        for (row, line) in self.rows.iter().enumerate() {
            for (column, cell) in line.iter().enumerate() {
                let style = self.style(row, column, cell);
                let length = match &cell.value {
                    Some(Scalar::Text(text)) => {
                        let longest = text.split('\n').map(|l| l.chars().count()).max();
                        longest.unwrap_or(0) + usize::from(style == "head")
                    }
                    Some(Scalar::Number(number)) => {
                        let shown = match style {
                            "integer" => format!("{number:.0}"),
                            "decimal" => format!("{number:.2}"),
                            "percent" => format!("{:.2} %", number * 100.0),
                            "" | "head" | "date" => number.to_string(),
                            code => format!("{number:.2} {code}"),
                        };
                        // Space for thousands separators.
                        shown.len() + shown.len() / 4
                    }
                    Some(Scalar::Bool(_)) => 6,
                    Some(Scalar::Date(_)) => 10,
                    // What a formula will say is not known.
                    None if cell.formula.is_some() => 14,
                    None => 0,
                };
                widths[column] = widths[column].max((length + 2).min(60));
            }
        }
        widths
    }
}

fn place(row: usize, column: usize, odf: bool) -> String {
    if odf {
        format!("R{}C{}", row + 1, column + 1)
    } else {
        name_of(row as u32 + 1, column as u32 + 1)
    }
}

// ---- what was asked ----

/// The object's entries. An unknown key is refused, so that no value is lost by a slip.
fn object<'a>(value: &'a Json, known: &[&str]) -> Outcome<&'a BTreeMap<String, Json>> {
    let Json::Object(entries) = value else {
        return Err("Hier gehört ein Objekt {...} hin.".into());
    };
    match entries.keys().find(|key| !known.contains(&key.as_str())) {
        Some(key) => Err(format!(
            "Unbekannter Schlüssel „{key}“; erlaubt: {}.",
            known.join(", ")
        )),
        None => Ok(entries),
    }
}

/// Days since 1970-01-01 of a civil date (Howard Hinnant's algorithm).
fn days(year: i64, month: i64, day: i64) -> i64 {
    let year = year - i64::from(month <= 2);
    let (era, of_era) = (year.div_euclid(400), year.rem_euclid(400));
    let of_year = (153 * ((month + 9) % 12) + 2) / 5 + day - 1;
    era * 146_097 + of_era * 365 + of_era / 4 - of_era / 100 + of_year - 719_468
}

fn date(text: &str, odf: bool) -> Outcome<i64> {
    let wrong = || format!("Kein Datum: „{text}“; erwartet JJJJ-MM-TT.");
    let shaped = text.len() == 10
        && text.bytes().enumerate().all(|(at, b)| match at {
            4 | 7 => b == b'-',
            _ => b.is_ascii_digit(),
        });
    if !shaped {
        return Err(wrong());
    }
    let number = |from, to| text[from..to].parse::<u32>().map_err(|_| wrong());
    let (year, month, day) = (number(0, 4)?, number(5, 7)?, number(8, 10)?);
    let since = days(year.into(), month.into(), day.into());
    // For 30 February `moment` gives another day back.
    if moment(0, since as f64) != Some((year.into(), month, day, 0, 0)) {
        return Err(wrong());
    }
    if !odf && since < days(1900, 3, 1) {
        return Err("Vor dem 01.03.1900 zählt Excel anders; in .xlsx als Text angeben.".into());
    }
    Ok(since)
}

/// A value without a formula; an empty text is no value.
fn scalar(value: &Json, odf: bool) -> Outcome<Option<Scalar>> {
    Ok(match value {
        Json::Null => None,
        Json::Bool(flag) => Some(Scalar::Bool(*flag)),
        Json::Number(_) => Some(Scalar::Number(
            value.number().ok_or("Die Zahl ist zu groß.")?,
        )),
        Json::Text(text) => match Value::parse("--text", text)? {
            Value::Text(text) if !text.trim().is_empty() => Some(Scalar::Text(text)),
            _ => None,
        },
        Json::Object(_) => {
            let given = object(value, &["date"])?;
            let text = given.get("date").and_then(Json::text);
            let text = text.ok_or("Ein Objekt braucht „date“ (ein Text) oder „formula“.")?;
            Some(Scalar::Date(date(text, odf)?))
        }
        Json::List(_) => return Err("Eine Zelle ist keine Liste.".into()),
    })
}

fn cell(value: &Json, odf: bool) -> Outcome<Cell> {
    if matches!(value, Json::Object(_)) {
        object(value, &["date", "formula", "result"])?;
    }
    let Some(given) = value.get("formula") else {
        if value.get("result").is_some() {
            return Err("„result“ gehört zu „formula“.".into());
        }
        let value = scalar(value, odf)?;
        return Ok(Cell {
            value,
            formula: None,
        });
    };
    if value.get("date").is_some() {
        return Err("Eine Zelle hat „date“ oder „formula“, nicht beides.".into());
    }
    let text = given.text().ok_or("„formula“ ist ein Text.")?;
    Value::parse("--formula", text)?;
    let result = value.get("result").map(|result| scalar(result, odf));
    Ok(Cell {
        value: result.transpose()?.flatten(),
        formula: Some(formula(text, odf)?),
    })
}

fn column(value: &Json) -> Outcome<String> {
    let name = match value {
        Json::Null => return Ok(String::new()),
        _ => value.text().unwrap_or("?"),
    };
    let currency = name.len() == 3 && name.bytes().all(|b| b.is_ascii_uppercase());
    match name {
        "text" => Ok(String::new()),
        "integer" | "decimal" | "percent" | "date" => Ok(name.into()),
        _ if currency => Ok(name.into()),
        _ => Err(format!(
            "Unbekanntes Spaltenformat „{name}“; erlaubt: text, integer, decimal, percent, date oder ein Währungskürzel wie EUR."
        )),
    }
}

fn sheet(value: &Json, number: usize, odf: bool) -> Outcome<Sheet> {
    let at = |error: String| format!("Blatt {number}: {error}");
    let given = object(value, &["name", "header", "columns", "rows"]).map_err(at)?;
    let name = given.get("name").and_then(Json::text);
    let name = name.ok_or_else(|| at("„name“ fehlt.".into()))?;
    // The rules of Excel, so that the file can also be saved as one.
    let forbidden = |c: char| "[]:*?/\\".contains(c) || c.is_control();
    if !(1..=31).contains(&name.chars().count())
        || name.chars().any(forbidden)
        || name.starts_with('\'')
        || name.ends_with('\'')
    {
        return Err(at(format!(
            "Ungültiger Blattname „{name}“: 1 bis 31 Zeichen, ohne [ ] : * ? / \\ und ohne ' am Anfang oder Ende."
        )));
    }
    let header = match given.get("header") {
        None => false,
        Some(Json::Bool(flag)) => *flag,
        Some(_) => return Err(at("„header“ ist true oder false.".into())),
    };
    let columns = match given.get("columns") {
        None => Vec::new(),
        Some(list) => (list
            .list()
            .ok_or_else(|| at("„columns“ ist eine Liste.".into()))?)
        .iter()
        .map(column)
        .collect::<Outcome<Vec<_>>>()
        .map_err(at)?,
    };
    let rows = given.get("rows").and_then(Json::list);
    let rows = rows.ok_or_else(|| at("„rows“ ist eine Liste von Zeilen.".into()))?;
    let too_large = || at("Das Blatt ist größer als eine Tabelle sein kann.".into());
    if rows.len() > MOST_ROWS as usize || columns.len() > MOST_COLUMNS as usize {
        return Err(too_large());
    }
    let line = |(row, line): (usize, &Json)| {
        let line = line
            .list()
            .ok_or_else(|| format!("{name}: Zeile {} ist keine Liste.", row + 1))?;
        if line.len() > MOST_COLUMNS as usize {
            return Err(too_large());
        }
        let cells = line.iter().enumerate().map(|(column, value)| {
            cell(value, odf).map_err(|e| format!("{name}!{}: {e}", place(row, column, odf)))
        });
        cells.collect::<Outcome<Vec<_>>>()
    };
    Ok(Sheet {
        name: name.into(),
        header,
        columns,
        rows: rows.iter().enumerate().map(line).collect::<Outcome<_>>()?,
    })
}

fn request(data: &[u8], odf: bool) -> Outcome<Vec<Sheet>> {
    let root = json::parse(data).ok_or("Die Eingabe ist kein gültiges JSON.")?;
    let sheets = object(&root, &["sheets"])?
        .get("sheets")
        .and_then(Json::list)
        .filter(|sheets| !sheets.is_empty())
        .ok_or("Es braucht mindestens ein Blatt: {\"sheets\":[...]}.")?;
    let sheets = sheets.iter().enumerate();
    let sheets: Vec<Sheet> = sheets
        .map(|(at, value)| sheet(value, at + 1, odf))
        .collect::<Outcome<_>>()?;
    let mut names = HashSet::new();
    if let Some(double) = sheets.iter().find(|s| !names.insert(s.name.to_lowercase())) {
        return Err(format!(
            "Der Blattname „{}“ ist doppelt (Groß- und Kleinschreibung zählt nicht).",
            double.name
        ));
    }
    Ok(sheets)
}

// ---- xlsx ----

fn xlsx_sheet(sheet: &Sheet, formats: &[&str]) -> String {
    // 0 is the plain style, 1 the header, then the column formats.
    let index = |style: &str| match style {
        "" => 0,
        "head" => 1,
        style => 2 + formats.iter().position(|f| *f == style).unwrap_or(0),
    };
    let widths = sheet.widths();
    let last = place(sheet.rows.len().max(1) - 1, widths.len().max(1) - 1, false);
    let mut out = format!("<worksheet xmlns=\"{MAIN}\"><dimension ref=\"A1:{last}\"/>");
    if !widths.is_empty() {
        out.push_str("<cols>");
        for (column, width) in widths.iter().enumerate() {
            let at = column + 1;
            out.push_str(&format!("<col min=\"{at}\" max=\"{at}\" width=\"{width}\""));
            // Cells added later take the column's format.
            let style = index(sheet.columns.get(column).map_or("", String::as_str));
            if style > 0 {
                out.push_str(&format!(" style=\"{style}\""));
            }
            out.push_str(" customWidth=\"1\"/>");
        }
        out.push_str("</cols>");
    }
    out.push_str("<sheetData>");
    for (row, line) in sheet.rows.iter().enumerate() {
        out.push_str(&format!("<row r=\"{}\">", row + 1));
        for (column, cell) in line.iter().enumerate().filter(|(_, c)| !c.empty()) {
            let (kind, body) = match &cell.value {
                None => ("", String::new()),
                Some(Scalar::Text(text)) if cell.formula.is_none() => (
                    "inlineStr",
                    format!("<is><t xml:space=\"preserve\">{}</t></is>", escaped(text)),
                ),
                Some(Scalar::Text(text)) => ("str", format!("<v>{}</v>", escaped(text))),
                Some(Scalar::Number(number)) => ("", format!("<v>{number}</v>")),
                Some(Scalar::Bool(flag)) => ("b", format!("<v>{}</v>", u8::from(*flag))),
                // Excel counts from 30 December 1899.
                Some(Scalar::Date(since)) => ("", format!("<v>{}</v>", since + 25_569)),
            };
            out.push_str(&format!("<c r=\"{}\"", place(row, column, false)));
            let style = index(sheet.style(row, column, cell));
            if style > 0 {
                out.push_str(&format!(" s=\"{style}\""));
            }
            if !kind.is_empty() {
                out.push_str(&format!(" t=\"{kind}\""));
            }
            out.push('>');
            if let Some(formula) = &cell.formula {
                out.push_str(&format!("<f>{}</f>", escaped(formula)));
            }
            out.push_str(&body);
            out.push_str("</c>");
        }
        out.push_str("</row>");
    }
    out.push_str("</sheetData></worksheet>");
    out
}

fn xlsx_styles(formats: &[&str]) -> String {
    let mut codes = vec!["<numFmt numFmtId=\"164\" formatCode=\"dd.mm.yyyy\"/>".to_string()];
    let mut styles = String::new();
    for format in formats {
        let number = match *format {
            "integer" => 1,
            "decimal" => 4,
            "percent" => 10,
            "date" => 164,
            currency => {
                let number = 164 + codes.len();
                codes.push(format!(
                    "<numFmt numFmtId=\"{number}\" formatCode=\"#,##0.00 &quot;{currency}&quot;\"/>"
                ));
                number
            }
        };
        styles.push_str(&format!(
            "<xf numFmtId=\"{number}\" fontId=\"0\" fillId=\"0\" borderId=\"0\" xfId=\"0\" applyNumberFormat=\"1\"/>"
        ));
    }
    let font = "<sz val=\"11\"/><name val=\"Calibri\"/>";
    let plain = "fontId=\"0\" fillId=\"0\" borderId=\"0\"";
    format!(
        "<styleSheet xmlns=\"{MAIN}\"><numFmts count=\"{}\">{}</numFmts>\
         <fonts count=\"2\"><font>{font}</font><font><b/>{font}</font></fonts>\
         <fills count=\"3\"><fill><patternFill patternType=\"none\"/></fill><fill><patternFill patternType=\"gray125\"/></fill>\
         <fill><patternFill patternType=\"solid\"><fgColor rgb=\"FFD9D9D9\"/><bgColor indexed=\"64\"/></patternFill></fill></fills>\
         <borders count=\"1\"><border><left/><right/><top/><bottom/><diagonal/></border></borders>\
         <cellStyleXfs count=\"1\"><xf numFmtId=\"0\" {plain}/></cellStyleXfs>\
         <cellXfs count=\"{}\"><xf numFmtId=\"0\" {plain} xfId=\"0\"/>\
         <xf numFmtId=\"0\" fontId=\"1\" fillId=\"2\" borderId=\"0\" xfId=\"0\" applyFont=\"1\" applyFill=\"1\"/>{styles}</cellXfs>\
         <cellStyles count=\"1\"><cellStyle name=\"Normal\" xfId=\"0\" builtinId=\"0\"/></cellStyles></styleSheet>",
        codes.len(),
        codes.concat(),
        formats.len() + 2
    )
}

fn xlsx(sheets: &[Sheet], formats: &[&str], formulas: bool) -> Vec<(String, String)> {
    let mut types = format!(
        "<Types xmlns=\"{PACKAGE}/content-types\">\
         <Default Extension=\"rels\" ContentType=\"application/vnd.openxmlformats-package.relationships+xml\"/>\
         <Default Extension=\"xml\" ContentType=\"application/xml\"/>\
         <Override PartName=\"/xl/workbook.xml\" ContentType=\"{KIND}.sheet.main+xml\"/>\
         <Override PartName=\"/xl/styles.xml\" ContentType=\"{KIND}.styles+xml\"/>"
    );
    let link = |id: usize, kind: &str, target: &str| {
        format!("<Relationship Id=\"rId{id}\" Type=\"{LINKS}/{kind}\" Target=\"{target}\"/>")
    };
    let (mut names, mut links, mut parts) = (String::new(), String::new(), Vec::new());
    for (number, sheet) in (1..).zip(sheets) {
        let file = format!("worksheets/sheet{number}.xml");
        types.push_str(&format!(
            "<Override PartName=\"/xl/{file}\" ContentType=\"{KIND}.worksheet+xml\"/>"
        ));
        names.push_str(&format!(
            "<sheet name=\"{}\" sheetId=\"{number}\" r:id=\"rId{number}\"/>",
            escaped(&sheet.name)
        ));
        links.push_str(&link(number, "worksheet", &file));
        parts.push((format!("xl/{file}"), xlsx_sheet(sheet, formats)));
    }
    types.push_str("</Types>");
    links.push_str(&link(sheets.len() + 1, "styles", "styles.xml"));
    // Also with given results: they are not checked here.
    let calculate = if formulas {
        "<calcPr fullCalcOnLoad=\"1\"/>"
    } else {
        ""
    };
    let relations = |links: &str| {
        format!("<Relationships xmlns=\"{PACKAGE}/relationships\">{links}</Relationships>")
    };
    let mut all = vec![
        ("[Content_Types].xml".into(), types),
        (
            "_rels/.rels".into(),
            relations(&link(1, "officeDocument", "xl/workbook.xml")),
        ),
        (
            "xl/workbook.xml".into(),
            format!(
                "<workbook xmlns=\"{MAIN}\" xmlns:r=\"{LINKS}\"><sheets>{names}</sheets>{calculate}</workbook>"
            ),
        ),
        ("xl/_rels/workbook.xml.rels".into(), relations(&links)),
        ("xl/styles.xml".into(), xlsx_styles(formats)),
    ];
    all.append(&mut parts);
    all
}

// ---- ods ----

fn ods_cell(cell: &Cell, style: &str) -> Outcome<String> {
    let mut out = String::from("<table:table-cell");
    if !style.is_empty() {
        out.push_str(&format!(" table:style-name=\"{style}\""));
    }
    if let Some(formula) = &cell.formula {
        out.push_str(&format!(" table:formula=\"{}\"", escaped(formula)));
    }
    let mut typed = |kind: &str, value: &str| {
        out.push_str(&format!(" office:value-type=\"{kind}\"{value}"));
    };
    let text = match &cell.value {
        None => String::new(),
        Some(Scalar::Text(text)) => {
            typed("string", "");
            let lines = text.split('\n').map(|line| ods_paragraph(line, "text"));
            lines.collect::<Outcome<String>>()?
        }
        Some(Scalar::Number(number)) => {
            let value = format!(" office:value=\"{number}\"");
            match style {
                "percent" => typed("percentage", &value),
                "" | "head" | "integer" | "decimal" | "date" => typed("float", &value),
                currency => typed(
                    "currency",
                    &format!(" office:currency=\"{currency}\"{value}"),
                ),
            }
            format!("<text:p>{number}</text:p>")
        }
        Some(Scalar::Bool(flag)) => {
            typed("boolean", &format!(" office:boolean-value=\"{flag}\""));
            format!("<text:p>{}</text:p>", flag.to_string().to_uppercase())
        }
        Some(Scalar::Date(since)) => {
            let (year, month, day, ..) = moment(0, *since as f64).ok_or("Kein Datum.")?;
            let value = format!(" office:date-value=\"{year:04}-{month:02}-{day:02}\"");
            typed("date", &value);
            format!("<text:p>{day:02}.{month:02}.{year:04}</text:p>")
        }
    };
    if text.is_empty() {
        out.push_str("/>");
    } else {
        out.push_str(&format!(">{text}</table:table-cell>"));
    }
    Ok(out)
}

/// The cell style of a column format and the data style it shows its numbers with.
fn ods_style(format: &str) -> String {
    let number = "number:min-integer-digits=\"1\"";
    let places = format!("number:decimal-places=\"2\" number:min-decimal-places=\"2\" {number}");
    let (kind, inner) = match format {
        "integer" => (
            "number-style",
            format!("<number:number number:decimal-places=\"0\" {number}/>"),
        ),
        "decimal" => (
            "number-style",
            format!("<number:number {places} number:grouping=\"true\"/>"),
        ),
        "percent" => (
            "percentage-style",
            format!("<number:number {places}/><number:text>%</number:text>"),
        ),
        "date" => (
            "date-style",
            "<number:day number:style=\"long\"/><number:text>.</number:text>\
             <number:month number:style=\"long\"/><number:text>.</number:text>\
             <number:year number:style=\"long\"/>"
                .to_string(),
        ),
        currency => (
            "currency-style",
            format!(
                "<number:number {places} number:grouping=\"true\"/><number:text> </number:text>\
                 <number:currency-symbol>{currency}</number:currency-symbol>"
            ),
        ),
    };
    format!(
        "<number:{kind} style:name=\"N{format}\">{inner}</number:{kind}>\
         <style:style style:name=\"{format}\" style:family=\"table-cell\" style:data-style-name=\"N{format}\"/>"
    )
}

fn ods(sheets: &[Sheet], formats: &[&str]) -> Outcome<Vec<(String, String)>> {
    let mut styles: String = formats.iter().map(|format| ods_style(format)).collect();
    styles.push_str(
        "<style:style style:name=\"head\" style:family=\"table-cell\">\
         <style:table-cell-properties fo:background-color=\"#d9d9d9\"/>\
         <style:text-properties fo:font-weight=\"bold\"/></style:style>",
    );
    let (mut tables, mut widest) = (String::new(), BTreeSet::new());
    for sheet in sheets {
        tables.push_str(&format!(
            "<table:table table:name=\"{}\">",
            escaped(&sheet.name)
        ));
        let widths = sheet.widths();
        for (column, width) in widths.iter().enumerate() {
            widest.insert(*width);
            tables.push_str(&format!(
                "<table:table-column table:style-name=\"co{width}\""
            ));
            if let Some(format) = sheet.columns.get(column).filter(|f| !f.is_empty()) {
                tables.push_str(&format!(" table:default-cell-style-name=\"{format}\""));
            }
            tables.push_str("/>");
        }
        if widths.is_empty() {
            tables.push_str("<table:table-column/>");
        }
        // A sheet needs a row, also to be changed later.
        for row in 0..sheet.rows.len().max(1) {
            tables.push_str("<table:table-row>");
            let line = sheet.rows.get(row).map_or(&[][..], Vec::as_slice);
            let used = line.iter().rposition(|c| !c.empty()).map_or(0, |at| at + 1);
            for (column, cell) in line[..used].iter().enumerate() {
                tables.push_str(&if cell.empty() {
                    "<table:table-cell/>".to_string()
                } else {
                    ods_cell(cell, sheet.style(row, column, cell))?
                });
            }
            if used == 0 {
                tables.push_str("<table:table-cell/>");
            }
            tables.push_str("</table:table-row>");
        }
        tables.push_str("</table:table>");
    }
    for width in widest {
        styles.push_str(&format!(
            "<style:style style:name=\"co{width}\" style:family=\"table-column\">\
             <style:table-column-properties style:column-width=\"{:.1}cm\"/></style:style>",
            width as f64 * 0.2
        ));
    }
    let spaces: String = [
        ("office", "office:1.0"),
        ("table", "table:1.0"),
        ("text", "text:1.0"),
        ("style", "style:1.0"),
        ("number", "datastyle:1.0"),
        ("fo", "xsl-fo-compatible:1.0"),
        ("of", "of:1.2"),
    ]
    .iter()
    .map(|(prefix, name)| {
        format!(" xmlns:{prefix}=\"urn:oasis:names:tc:opendocument:xmlns:{name}\"")
    })
    .collect();
    let content = format!(
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?><office:document-content{spaces} office:version=\"1.3\">\
         <office:automatic-styles>{styles}</office:automatic-styles>\
         <office:body><office:spreadsheet>{tables}</office:spreadsheet></office:body></office:document-content>"
    );
    let manifest = format!(
        "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\
         <manifest:manifest xmlns:manifest=\"urn:oasis:names:tc:opendocument:xmlns:manifest:1.0\" manifest:version=\"1.3\">\
         <manifest:file-entry manifest:full-path=\"/\" manifest:version=\"1.3\" manifest:media-type=\"{ODS}\"/>\
         <manifest:file-entry manifest:full-path=\"content.xml\" manifest:media-type=\"text/xml\"/></manifest:manifest>"
    );
    Ok(vec![
        ("mimetype".into(), ODS.into()),
        ("content.xml".into(), content),
        ("META-INF/manifest.xml".into(), manifest),
    ])
}

// ---- writing ----

fn package(parts: &[(String, String)]) -> Outcome<Vec<u8>> {
    let failed = |e: String| format!("Die Datei konnte nicht gebaut werden: {e}");
    let mut writer = ZipWriter::new(Cursor::new(Vec::new()));
    for (name, content) in parts {
        // An OpenDocument package says what it is in its first entry, uncompressed.
        let method = if name == "mimetype" {
            CompressionMethod::Stored
        } else {
            CompressionMethod::Deflated
        };
        writer
            .start_file(
                name.as_str(),
                SimpleFileOptions::default().compression_method(method),
            )
            .map_err(|e| failed(e.to_string()))?;
        writer
            .write_all(content.as_bytes())
            .map_err(|e| failed(e.to_string()))?;
    }
    let done = writer.finish().map_err(|e| failed(e.to_string()))?;
    Ok(done.into_inner())
}

/// The lines `blocks` reads in the written file, one for each of `places` and in their order.
fn read_back(path: &Path, kind: &str, places: &[String]) -> Outcome<Vec<String>> {
    let broken = |what: String| format!("Die geschriebene Datei ist nicht in Ordnung ({what}).");
    office::read(path, &HashMap::new()).map_err(broken)?;
    let file = File::open(path).map_err(|e| broken(e.to_string()))?;
    let pack = Pack::from_file(file, &HashMap::new()).map_err(broken)?;
    let mut found = Vec::new();
    blocks::office(&pack, kind, &mut |line, _| {
        found.push(line);
        Ok(())
    })
    .map_err(|e| broken(e.detail))?;
    let same =
        found.len() == places.len() && found.iter().zip(places).all(|(l, p)| l.starts_with(p));
    if !same {
        return Err(broken(format!(
            "{} von {} Zellen gelesen",
            found.len(),
            places.len()
        )));
    }
    Ok(found)
}

/// Writes the package beside `path`, reads it there and only then gives it the name.
fn publish(path: &Path, data: &[u8], kind: &str, places: &[String]) -> Outcome<Vec<String>> {
    let folder = path
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .unwrap_or(Path::new("."));
    let staged = folder.join(format!(".lumen-create-{}.{kind}", std::process::id()));
    // The default rights of a new file.
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(&staged)
        .map_err(|e| format!("Im Ordner kann nichts angelegt werden: {e}"))?;
    let _temporary = Temporary {
        path: staged.clone(),
        kept: false,
    };
    file.write_all(data)
        .and_then(|()| file.sync_all())
        .map_err(|e| format!("Die Datei konnte nicht geschrieben werden: {e}"))?;
    let found = read_back(&staged, kind, places)?;
    // `create_new` fails if the name is taken, where the rename alone would replace the file. A hard link
    // would do both in one step, but FAT and exFAT (USB sticks) have none.
    OpenOptions::new()
        .write(true)
        .create_new(true)
        .open(path)
        .map_err(|e| match e.kind() {
            ErrorKind::AlreadyExists => {
                "Die Datei ist schon vorhanden und wird nicht überschrieben.".to_string()
            }
            _ => format!("Die Datei konnte nicht angelegt werden: {e}"),
        })?;
    if let Err(e) = fs::rename(&staged, path) {
        let _ = fs::remove_file(path);
        return Err(format!("Die Datei konnte nicht angelegt werden: {e}"));
    }
    if let Ok(directory) = File::open(folder) {
        let _ = directory.sync_all();
    }
    Ok(found)
}

/// Creates the file and returns the lines of the receipt.
fn create(file: &str, kind: &str) -> Outcome<Vec<String>> {
    let mut data = Vec::new();
    std::io::stdin()
        .take(MOST_INPUT + 1)
        .read_to_end(&mut data)
        .map_err(|e| format!("Die Eingabe ist nicht lesbar: {e}"))?;
    if data.len() as u64 > MOST_INPUT {
        return Err("Die Eingabe ist größer als 16 MiB.".into());
    }
    let odf = kind == "ods";
    let sheets = request(&data, odf)?;

    let mut formats = BTreeSet::new();
    let (mut places, mut given, mut missing) = (Vec::new(), 0, 0);
    for sheet in &sheets {
        formats.extend(sheet.columns.iter().map(String::as_str));
        for (row, line) in sheet.rows.iter().enumerate() {
            for (column, cell) in line.iter().enumerate().filter(|(_, c)| !c.empty()) {
                if matches!(cell.value, Some(Scalar::Date(_))) {
                    formats.insert("date");
                }
                if cell.formula.is_some() {
                    given += usize::from(cell.value.is_some());
                    missing += usize::from(cell.value.is_none());
                }
                places.push(format!("{}!{}: ", sheet.name, place(row, column, odf)));
            }
        }
    }
    formats.remove("");
    let formats: Vec<&str> = formats.into_iter().collect();
    let parts = if odf {
        ods(&sheets, &formats)?
    } else {
        xlsx(&sheets, &formats, given + missing > 0)
    };
    let found = publish(Path::new(file), &package(&parts)?, kind, &places)?;
    Ok(receipt(file, &sheets, &found, odf, (given, missing)))
}

fn receipt(
    file: &str,
    sheets: &[Sheet],
    found: &[String],
    odf: bool,
    (given, missing): (usize, usize),
) -> Vec<String> {
    let (mut out, mut at, mut named) = (Vec::new(), 0, 0);
    for sheet in sheets {
        let mut counts = [0; 5];
        let (mut formulas, mut doubtful) = (Vec::new(), Vec::new());
        for (row, line) in sheet.rows.iter().enumerate() {
            for (column, cell) in line.iter().enumerate().filter(|(_, c)| !c.empty()) {
                let kind = match (&cell.formula, &cell.value) {
                    (Some(_), _) => 4,
                    (None, Some(Scalar::Number(_))) => 1,
                    (None, Some(Scalar::Bool(_))) => 2,
                    (None, Some(Scalar::Date(_))) => 3,
                    (None, _) => 0,
                };
                counts[kind] += 1;
                let address = place(row, column, odf);
                // The line of this cell, without its place.
                let read = found[at]
                    .split_once(&format!("{address}: "))
                    .map_or("", |(_, read)| read.trim_end_matches('\n'));
                at += 1;
                if kind == 4 && named < MOST_NAMED {
                    named += 1;
                    formulas.push(format!("{file}: {}!{address}: danach={read:?}", sheet.name));
                }
                // "4.123,45" in a column of amounts is most likely meant as a number.
                let formatted = !(sheet.header && row == 0)
                    && sheet.columns.get(column).is_some_and(|f| !f.is_empty());
                if let (0, true, Some(Scalar::Text(text))) = (kind, formatted, &cell.value)
                    && text.bytes().any(|b| b.is_ascii_digit())
                {
                    doubtful.push(address);
                }
            }
        }
        let total: usize = counts.iter().sum();
        let kinds: Vec<String> = ["Text", "Zahl", "Wahrheitswert", "Datum", "Formel"]
            .iter()
            .zip(counts)
            .filter(|(_, count)| *count > 0)
            .map(|(kind, count)| format!("{kind}={count}"))
            .collect();
        let widths = sheet.widths().len().max(1);
        let range = format!(
            "{}:{}",
            place(0, 0, odf),
            place(sheet.rows.len().max(1) - 1, widths - 1, odf)
        );
        out.push(format!(
            "{file}: {}: Bereich={range} geschrieben={total} danach={total} ({})",
            sheet.name,
            kinds.join(" ")
        ));
        out.append(&mut formulas);
        if !doubtful.is_empty() {
            let more = doubtful.len().saturating_sub(MOST_NAMED);
            doubtful.truncate(MOST_NAMED);
            let more = match more {
                0 => String::new(),
                more => format!(" und {more} weitere"),
            };
            out.push(format!(
                "{file}: Hinweis: {}: Text mit Ziffern in Spalte mit Zahlen- oder Datumsformat: {}{more}; als Text zählt er in Summen nicht mit.",
                sheet.name,
                doubtful.join(", ")
            ));
        }
    }
    if given + missing > 0 {
        let later = match missing {
            0 => "",
            _ => "; fehlende Ergebnisse entstehen erst beim Öffnen in einem Tabellenprogramm",
        };
        out.push(format!(
            "{file}: Formelergebnisse übernommen={given} (nicht nachgerechnet) ohne={missing}{later}."
        ));
    }
    out.push(format!(
        "Summe: Dateien=1 angelegt=1 Blätter={} Zellen={at} Fehler=0",
        sheets.len()
    ));
    out
}

/// `create <file.xlsx|.ods>` with the table as JSON on standard input; arguments after `create`.
pub fn command(args: &[String]) -> ExitCode {
    let file = match args {
        [help] if help == "--help" => {
            println!("{HELP}");
            return ExitCode::SUCCESS;
        }
        [file] if !file.starts_with('-') => file,
        _ => {
            eprintln!("{USAGE}");
            return ExitCode::from(2);
        }
    };
    let extension = Path::new(file).extension().and_then(|e| e.to_str());
    let kind = match extension.map(str::to_ascii_lowercase).as_deref() {
        Some("xlsx") => "xlsx",
        Some("ods") => "ods",
        _ => {
            eprintln!("Angelegt werden nur .xlsx und .ods.\n{USAGE}");
            return ExitCode::from(2);
        }
    };
    match create(file, kind) {
        Ok(lines) => {
            println!("{}", lines.join("\n"));
            ExitCode::SUCCESS
        }
        Err(message) => {
            println!("{file}: Fehler: {message} (keine Datei angelegt)");
            println!("Summe: Dateien=1 angelegt=0 Fehler=1");
            ExitCode::FAILURE
        }
    }
}
