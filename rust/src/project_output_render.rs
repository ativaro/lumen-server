//! Deterministic exports from validated project documents. No model HTML, script or paths.
use crate::project_output_data::{Citation, Mindmap, Output, Section, Slide};
use serde::Serialize;
use std::{
    collections::HashSet,
    io::{Cursor, Write},
};

#[derive(Clone, Copy, Debug)]
pub(crate) enum FileKind {
    Markdown,
    Json,
    Svg,
    Pptx,
    Wav,
    Mp4,
}
impl FileKind {
    pub(crate) fn extension(self) -> &'static str {
        match self {
            Self::Markdown => "md",
            Self::Json => "json",
            Self::Svg => "svg",
            Self::Pptx => "pptx",
            Self::Wav => "wav",
            Self::Mp4 => "mp4",
        }
    }
    pub(crate) fn mime(self) -> &'static str {
        match self {
            Self::Markdown => "text/markdown",
            Self::Json => "application/json",
            Self::Svg => "image/svg+xml",
            Self::Pptx => {
                "application/vnd.openxmlformats-officedocument.presentationml.presentation"
            }
            Self::Wav => "audio/wav",
            Self::Mp4 => "video/mp4",
        }
    }
    pub(crate) fn limit(self) -> usize {
        (match self {
            Self::Mp4 => 128,
            Self::Wav => 64,
            _ => 4,
        }) * 1024
            * 1024
    }
}
pub(crate) struct Artifact {
    pub bytes: Vec<u8>,
    pub kind: FileKind,
}
pub(crate) fn escape(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
        .replace('\'', "&apos;")
}
fn refs(s: &[usize]) -> String {
    s.iter()
        .map(|i| format!("[{i}]"))
        .collect::<Vec<_>>()
        .join(" ")
}
fn cite(c: &Citation) -> String {
    let r = c.reference();
    if let Some(url) = r["url"].as_str() {
        return format!("{} · {url}", r["title"].as_str().unwrap_or(""));
    }
    format!(
        "{} · {} · {} · v{}",
        r["title"].as_str().unwrap_or(""),
        r["kind"].as_str().unwrap_or(""),
        r["id"].as_str().unwrap_or(""),
        r["revision"]
    )
}
pub(crate) fn markdown(out: &Output, english: bool) -> String {
    let label = |text| crate::english::say(english, text);
    let (title, summary, citations) = out.header();
    let mut text = format!("# {title}\n\n{summary}\n");
    let mut section = |s: &Section| {
        text.push_str(&format!(
            "\n## {}\n\n{} {}\n",
            s.heading,
            s.text,
            refs(&s.sources)
        ));
    };
    match out {
        Output::Summary(v) | Output::Research(v) => {
            for s in &v.content.sections {
                section(s);
            }
        }
        Output::Report(v) => {
            for s in &v.content.sections {
                section(s);
            }
            for fact in &v.content.facts {
                text.push_str(&format!(
                    "\n- **{}** {} [{}]\n",
                    fact.label, fact.quote, fact.source
                ));
            }
        }
        Output::Debate(v) | Output::DebateAudio(v) | Output::Audio(v) | Output::Podcast(v) => {
            for s in &v.content.sections {
                section(s);
            }
        }
        Output::Infographic(v) => {
            for s in &v.content.blocks {
                section(s);
            }
        }
        Output::Explainer(v) => {
            for n in &v.content.diagram.nodes {
                text.push_str(&format!(
                    "\n## {}\n\n{} {}\n",
                    n.title,
                    n.text,
                    refs(&n.sources)
                ));
                if let Some(d) = v.content.details.iter().find(|d| d.node == n.id) {
                    text.push_str(&format!(
                        "\n{}\n\n{}\n\n{} [{}]\n",
                        d.term, d.example, d.quote, d.source
                    ));
                }
            }
        }
        Output::Mindmap(v) => {
            for n in &v.content.nodes {
                text.push_str(&format!(
                    "\n## {}\n\n{} {}\n",
                    n.title,
                    n.text,
                    refs(&n.sources)
                ));
            }
        }
        Output::Comparison(v) | Output::Table(v) => {
            let cell = |s: &str| s.replace('|', "\\|").replace('\n', " ");
            text.push_str(&format!(
                "\n| {} | {} |\n| {} | --- |\n",
                v.content
                    .columns
                    .iter()
                    .map(|s| cell(s))
                    .collect::<Vec<_>>()
                    .join(" | "),
                label("Quellen"),
                vec!["---"; v.content.columns.len()].join(" | ")
            ));
            for r in &v.content.rows {
                text.push_str(&format!(
                    "| {} | {} |\n",
                    r.cells
                        .iter()
                        .map(|s| cell(s))
                        .collect::<Vec<_>>()
                        .join(" | "),
                    refs(&r.sources)
                ));
            }
        }
        Output::Flashcards(v) => {
            for (i, c) in v.content.cards.iter().enumerate() {
                text.push_str(&format!(
                    "\n## {}. {}\n\n{} {}\n",
                    i + 1,
                    c.question,
                    c.answer,
                    refs(&c.sources)
                ));
            }
        }
        Output::Quiz(v) => {
            for (i, q) in v.content.questions.iter().enumerate() {
                text.push_str(&format!("\n## {}. {}\n\n", i + 1, q.question));
                for (n, o) in q.options.iter().enumerate() {
                    text.push_str(&format!("{}. {o}\n", n + 1));
                }
                text.push_str(&format!(
                    "\n{}: {}. {}\n\n{} {}\n",
                    label("Antwort"),
                    q.correct + 1,
                    q.options[q.correct],
                    q.explanation,
                    refs(&q.sources)
                ));
            }
        }
        Output::Slides(v) => {
            for s in &v.content.slides {
                slide_text(&mut text, s);
            }
        }
        Output::Living(v) | Output::Gaps(v) | Output::ActionPlan(v) => {
            for f in &v.content.findings {
                text.push_str(&format!(
                    "\n## {}\n\n{} {}\n\n{}\n",
                    f.title,
                    f.evidence,
                    refs(&f.sources),
                    f.next
                ));
            }
        }
        Output::Decision(v) => {
            for opt in &v.content.options {
                text.push_str(&format!(
                    "\n## {} {}\n\n{}\n\n{}\n",
                    opt.title,
                    refs(&opt.sources),
                    opt.benefit,
                    opt.drawback
                ));
                for ((c, reason), score) in
                    v.content.criteria.iter().zip(&opt.reasons).zip(&opt.scores)
                {
                    text.push_str(&format!(
                        "\n- {} ({}): {} · {}\n",
                        c.title,
                        c.weight,
                        score.map_or_else(|| label("offen"), |s| s.to_string()),
                        reason
                    ));
                }
            }
        }
        Output::Scenario(v) => {
            text.push_str(&v.content.explanation);
            for b in &v.content.basis {
                text.push_str(&format!("\n> {} [{}]\n", b.quote, b.source));
            }
            for p in &v.content.parameters {
                text.push_str(&format!(
                    "\n- {}: {} {} ({}–{}). {} {}\n",
                    p.title,
                    p.base,
                    p.unit,
                    p.min,
                    p.max,
                    p.assumption,
                    refs(&p.sources)
                ));
            }
            let base = v
                .content
                .parameters
                .iter()
                .map(|p| p.base)
                .collect::<Vec<_>>();
            if let Some(result) = v.content.calculate(&base) {
                let formula = v
                    .content
                    .terms
                    .iter()
                    .map(|term| {
                        std::iter::once(term.coefficient.to_string())
                            .chain(
                                term.factors
                                    .iter()
                                    .map(|i| v.content.parameters[*i - 1].title.clone()),
                            )
                            .collect::<Vec<_>>()
                            .join(" × ")
                    })
                    .collect::<Vec<_>>()
                    .join(" + ");
                text.push_str(&format!("\n{}\n", formula));
                text.push_str(&format!(
                    "\n{}: {} {}\n",
                    label("Ergebnis"),
                    result["value"],
                    v.content.unit
                ));
            }
        }
        Output::Video(v) => {
            for s in &v.content.scenes {
                slide_text(&mut text, s);
            }
        }
    }
    text.push_str(&format!("\n## {}\n", label("Quellen")));
    for (i, c) in citations.iter().enumerate() {
        text.push_str(&format!("\n{}. {}\n", i + 1, cite(c)));
    }
    text
}
fn slide_text(text: &mut String, s: &Slide) {
    text.push_str(&format!("\n## {}\n\n", s.title));
    for b in &s.bullets {
        text.push_str(&format!("- {b}\n"));
    }
    text.push_str(&format!("\n{} {}\n", s.narration, refs(&s.sources)));
}

/// Fixed-width export typography makes wrap/height independent of the viewer's fonts.
pub(crate) fn wrap(s: &str, columns: usize) -> Vec<String> {
    let mut lines = Vec::new();
    for paragraph in s.lines() {
        let mut line = String::new();
        let mut width = 0;
        for ch in paragraph.chars() {
            let w = if ch as u32 >= 0x2e80 { 2 } else { 1 };
            if width + w > columns && !line.is_empty() {
                lines.push(std::mem::take(&mut line));
                width = 0;
            }
            line.push(ch);
            width += w;
        }
        lines.push(line);
    }
    if lines.is_empty() {
        lines.push(String::new());
    }
    lines
}
#[derive(Serialize)]
pub(crate) struct BoxNode {
    pub id: String,
    pub parent: Option<String>,
    pub x: u32,
    pub y: u32,
    pub width: u32,
    pub height: u32,
    pub lines: Vec<String>,
    pub sources: Vec<usize>,
    pub hidden: usize,
}
#[derive(Serialize)]
pub(crate) struct MapLayout {
    pub width: u32,
    pub height: u32,
    pub nodes: Vec<BoxNode>,
}
pub(crate) fn layout(
    map: &Mindmap,
    collapsed: &HashSet<String>,
) -> Result<MapLayout, &'static str> {
    if collapsed.len() > 80
        || collapsed
            .iter()
            .any(|id| !map.nodes.iter().any(|n| &n.id == id))
    {
        return Err("Unbekannter Mindmap-Zweig.");
    }
    fn height(map: &Mindmap, id: &str, collapsed: &HashSet<String>) -> u32 {
        let node = map.nodes.iter().find(|n| n.id == id).unwrap();
        let own = wrap(&node.title, 25).len() as u32 * 22 + 56;
        let children: Vec<_> = map
            .nodes
            .iter()
            .filter(|n| n.parent.as_deref() == Some(id))
            .collect();
        if collapsed.contains(id) || children.is_empty() {
            own
        } else {
            own.max(
                children
                    .iter()
                    .map(|n| height(map, &n.id, collapsed))
                    .sum::<u32>()
                    + 24 * (children.len() as u32 - 1),
            )
        }
    }
    fn place(
        map: &Mindmap,
        id: &str,
        depth: u32,
        top: u32,
        collapsed: &HashSet<String>,
        nodes: &mut Vec<BoxNode>,
    ) {
        let n = map.nodes.iter().find(|n| n.id == id).unwrap();
        let lines = wrap(&n.title, 25);
        let own = lines.len() as u32 * 22 + 56;
        let total = height(map, id, collapsed);
        let children: Vec<_> = map
            .nodes
            .iter()
            .filter(|n| n.parent.as_deref() == Some(id))
            .collect();
        nodes.push(BoxNode {
            id: n.id.clone(),
            parent: n.parent.clone(),
            x: 32 + depth * 320,
            y: top + (total - own) / 2,
            width: 260,
            height: own,
            lines,
            sources: n.sources.clone(),
            hidden: if collapsed.contains(id) {
                children.len()
            } else {
                0
            },
        });
        if !collapsed.contains(id) {
            let sum = children
                .iter()
                .map(|n| height(map, &n.id, collapsed))
                .sum::<u32>()
                + 24 * children.len().saturating_sub(1) as u32;
            let mut y = top + (total - sum) / 2;
            for child in children {
                place(map, &child.id, depth + 1, y, collapsed, nodes);
                y += height(map, &child.id, collapsed) + 24;
            }
        }
    }
    let root = map
        .nodes
        .iter()
        .find(|n| n.parent.is_none())
        .ok_or("Mindmap ohne Zentrum.")?;
    let mut nodes = vec![];
    place(map, &root.id, 0, 32, collapsed, &mut nodes);
    Ok(MapLayout {
        width: nodes
            .iter()
            .map(|n| n.x + n.width + 32)
            .max()
            .unwrap_or(320),
        height: height(map, &root.id, collapsed) + 64,
        nodes,
    })
}
fn svg_start(width: u32, height: u32, title: &str) -> String {
    format!(
        r##"<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}" role="img"><title>{}</title><rect width="100%" height="100%" fill="#f6f7f5"/><g font-family="monospace" fill="#202627">"##,
        escape(title)
    )
}
fn svg_text(out: &mut String, x: u32, y: u32, size: u32, lines: &[String]) {
    for (i, line) in lines.iter().enumerate() {
        out.push_str(&format!(
            "<text x=\"{x}\" y=\"{}\" font-size=\"{size}\">{}</text>",
            y + i as u32 * (size + 8),
            escape(line)
        ));
    }
}
fn source_footer(out: &mut String, citations: &[Citation], width: usize, start: u32) -> u32 {
    let mut y = start;
    for (i, c) in citations.iter().enumerate() {
        let lines = wrap(&format!("[{}] {}", i + 1, cite(c)), width);
        svg_text(out, 40, y, 12, &lines);
        y += lines.len() as u32 * 20 + 10;
    }
    y
}
pub(crate) fn mindmap_svg(out: &Output) -> Result<Vec<u8>, &'static str> {
    let Output::Mindmap(v) = out else {
        return Err("Keine Mindmap.");
    };
    let map = layout(&v.content, &HashSet::new())?;
    let footer: u32 = v
        .citations
        .iter()
        .enumerate()
        .map(|(i, c)| {
            wrap(
                &format!("[{}] {}", i + 1, cite(c)),
                (map.width / 8).saturating_sub(10) as usize,
            )
            .len() as u32
                * 20
                + 10
        })
        .sum();
    let mut svg = svg_start(map.width, map.height + footer + 100, &v.title);
    for n in &map.nodes {
        if let Some(p) = map.nodes.iter().find(|p| Some(&p.id) == n.parent.as_ref()) {
            let (x1, y1, x2, y2) = (p.x + p.width, p.y + p.height / 2, n.x, n.y + n.height / 2);
            svg.push_str(&format!(r##"<path d="M{x1},{y1} C{},{} {},{} {x2},{y2}" fill="none" stroke="#68968d" stroke-width="2"/>"##,x1+30,y1,x2-30,y2));
        }
    }
    for n in &map.nodes {
        svg.push_str(&format!(r##"<rect x="{}" y="{}" width="{}" height="{}" rx="12" fill="white" stroke="#68968d"/>"##,n.x,n.y,n.width,n.height));
        svg_text(&mut svg, n.x + 16, n.y + 30, 15, &n.lines);
        svg_text(
            &mut svg,
            n.x + 16,
            n.y + n.height - 12,
            12,
            &[refs(&n.sources)],
        );
    }
    source_footer(
        &mut svg,
        &v.citations,
        (map.width / 8).saturating_sub(10) as usize,
        map.height + 26,
    );
    svg.push_str("</g></svg>");
    Ok(svg.into_bytes())
}
pub(crate) fn infographic_svg(out: &Output) -> Result<Vec<u8>, &'static str> {
    let Output::Infographic(v) = out else {
        return Err("Keine Infografik.");
    };
    let title = wrap(&v.title, 60);
    let summary = wrap(&v.summary, 88);
    let mut y = 64 + title.len() as u32 * 34 + summary.len() as u32 * 26 + 30;
    let mut body = String::new();
    svg_text(&mut body, 40, 52, 26, &title);
    svg_text(&mut body, 40, 64 + title.len() as u32 * 34, 18, &summary);
    for (i, s) in v.content.blocks.iter().enumerate() {
        let heading = wrap(&format!("{:02} · {}", i + 1, s.heading), 78);
        let text = wrap(&s.text, 92);
        let h = heading.len() as u32 * 28 + text.len() as u32 * 24 + 84;
        body.push_str(&format!(r##"<rect x="24" y="{y}" width="952" height="{h}" rx="12" fill="white" stroke="#c7d7d2"/>"##));
        svg_text(&mut body, 44, y + 36, 20, &heading);
        svg_text(&mut body, 44, y + 48 + heading.len() as u32 * 28, 16, &text);
        svg_text(&mut body, 44, y + h - 18, 12, &[refs(&s.sources)]);
        y += h + 20;
    }
    y = source_footer(&mut body, &v.citations, 112, y + 20);
    if y > 30000 {
        return Err("Die Infografik ist zu umfangreich. Bitte kürzer erstellen.");
    }
    let mut svg = svg_start(1000, y + 32, &v.title);
    svg.push_str(&body);
    svg.push_str("</g></svg>");
    Ok(svg.into_bytes())
}
pub(crate) fn slide_svg(slide: &Slide, index: usize, total: usize) -> Vec<u8> {
    let mut out = svg_start(1280, 720, &slide.title);
    svg_text(&mut out, 64, 60, 28, &wrap(&slide.title, 65));
    let mut y = 190;
    for b in &slide.bullets {
        let lines = wrap(&format!("• {b}"), 96);
        svg_text(&mut out, 64, y, 18, &lines);
        y += lines.len() as u32 * 26 + 14;
    }
    svg_text(
        &mut out,
        64,
        680,
        14,
        &[format!(
            "{} · {}/{}",
            refs(&slide.sources),
            index + 1,
            total
        )],
    );
    out.push_str("</g></svg>");
    out.into_bytes()
}

// OOXML has one closed relationship graph; user strings are text nodes only.
pub(crate) fn presentation(
    slides: &[Slide],
    citations: &[Citation],
) -> Result<Vec<u8>, &'static str> {
    const A: &str = "http://schemas.openxmlformats.org/drawingml/2006/main";
    const P: &str = "http://schemas.openxmlformats.org/presentationml/2006/main";
    const R: &str = "http://schemas.openxmlformats.org/officeDocument/2006/relationships";
    let mut zip = zip::ZipWriter::new(Cursor::new(Vec::new()));
    let mut put = |path: &str, data: String| -> Result<(), &'static str> {
        zip.start_file(
            path,
            zip::write::SimpleFileOptions::default()
                .compression_method(zip::CompressionMethod::Stored),
        )
        .map_err(|_| "Präsentationsdatei konnte nicht angelegt werden.")?;
        zip.write_all(data.as_bytes())
            .map_err(|_| "Präsentationsdatei konnte nicht geschrieben werden.")
    };
    let rels = |items: &[(&str, &str, String)]| {
        format!(
            "<Relationships xmlns=\"http://schemas.openxmlformats.org/package/2006/relationships\">{}</Relationships>",
            items
                .iter()
                .map(|(id, kind, target)| format!(
                    "<Relationship Id=\"{id}\" Type=\"{R}/{kind}\" Target=\"{target}\"/>"
                ))
                .collect::<String>()
        )
    };
    put(
        "_rels/.rels",
        rels(&[("rId1", "officeDocument", "ppt/presentation.xml".into())]),
    )?;
    let types = [
        ("/ppt/presentation.xml", "presentation.main"),
        ("/ppt/slideMasters/slideMaster1.xml", "slideMaster"),
        ("/ppt/slideLayouts/slideLayout1.xml", "slideLayout"),
        ("/ppt/presProps.xml", "presProps"),
    ];
    let mut ct = String::from(
        "<Types xmlns=\"http://schemas.openxmlformats.org/package/2006/content-types\"><Default Extension=\"rels\" ContentType=\"application/vnd.openxmlformats-package.relationships+xml\"/><Default Extension=\"xml\" ContentType=\"application/xml\"/><Override PartName=\"/ppt/theme/theme1.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.theme+xml\"/>",
    );
    for (path, kind) in types {
        ct.push_str(&format!("<Override PartName=\"{path}\" ContentType=\"application/vnd.openxmlformats-officedocument.presentationml.{kind}+xml\"/>"));
    }
    let mut slide_ids = String::new();
    let mut pr = vec![
        (
            "rMaster".to_string(),
            "slideMaster",
            "slideMasters/slideMaster1.xml".to_string(),
        ),
        ("rProps".into(), "presProps", "presProps.xml".into()),
    ];
    let group = "<p:nvGrpSpPr><p:cNvPr id=\"1\" name=\"\"/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm><a:off x=\"0\" y=\"0\"/><a:ext cx=\"0\" cy=\"0\"/><a:chOff x=\"0\" y=\"0\"/><a:chExt cx=\"0\" cy=\"0\"/></a:xfrm></p:grpSpPr>";
    let shape = |id: u32, x: u32, y: u32, w: u32, h: u32, size: u32, text: &str| {
        format!("<p:sp><p:nvSpPr><p:cNvPr id=\"{id}\" name=\"Text {id}\"/><p:cNvSpPr txBox=\"1\"/><p:nvPr/></p:nvSpPr><p:spPr><a:xfrm><a:off x=\"{}\" y=\"{}\"/><a:ext cx=\"{}\" cy=\"{}\"/></a:xfrm><a:prstGeom prst=\"rect\"><a:avLst/></a:prstGeom><a:noFill/></p:spPr><p:txBody><a:bodyPr wrap=\"square\"><a:normAutofit/></a:bodyPr><a:lstStyle/>{}</p:txBody></p:sp>",x*9525,y*9525,w*9525,h*9525,text.lines().map(|line|format!("<a:p><a:r><a:rPr sz=\"{size}\"><a:solidFill><a:srgbClr val=\"202627\"/></a:solidFill><a:latin typeface=\"Liberation Sans\"/></a:rPr><a:t>{}</a:t></a:r></a:p>",escape(line))).collect::<String>())
    };
    for (i, s) in slides.iter().enumerate() {
        let n = i + 1;
        let rid = format!("rSlide{n}");
        slide_ids.push_str(&format!("<p:sldId id=\"{}\" r:id=\"{rid}\"/>", 255 + n));
        pr.push((rid, "slide", format!("slides/slide{n}.xml")));
        ct.push_str(&format!("<Override PartName=\"/ppt/slides/slide{n}.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.presentationml.slide+xml\"/><Override PartName=\"/ppt/notesSlides/notesSlide{n}.xml\" ContentType=\"application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml\"/>"));
        let title = shape(2, 64, 32, 1152, 128, 2800, &s.title);
        let bullets = shape(
            3,
            64,
            180,
            1152,
            440,
            2000,
            &s.bullets
                .iter()
                .map(|b| format!("• {b}"))
                .collect::<Vec<_>>()
                .join("\n"),
        );
        let footer = shape(
            4,
            64,
            648,
            1152,
            40,
            1200,
            &format!("{} · {n}/{}", refs(&s.sources), slides.len()),
        );
        put(
            &format!("ppt/slides/slide{n}.xml"),
            format!(
                "<p:sld xmlns:a=\"{A}\" xmlns:p=\"{P}\" xmlns:r=\"{R}\"><p:cSld><p:bg><p:bgPr><a:solidFill><a:srgbClr val=\"F6F7F5\"/></a:solidFill><a:effectLst/></p:bgPr></p:bg><p:spTree>{group}{title}{bullets}{footer}</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sld>"
            ),
        )?;
        put(
            &format!("ppt/slides/_rels/slide{n}.xml.rels"),
            rels(&[
                (
                    "rLayout",
                    "slideLayout",
                    "../slideLayouts/slideLayout1.xml".into(),
                ),
                (
                    "rNotes",
                    "notesSlide",
                    format!("../notesSlides/notesSlide{n}.xml"),
                ),
            ]),
        )?;
        let notes = format!(
            "{}\n\n{}",
            s.narration,
            s.sources
                .iter()
                .map(|i| format!("[{i}] {}", cite(&citations[*i - 1])))
                .collect::<Vec<_>>()
                .join("\n")
        );
        put(
            &format!("ppt/notesSlides/notesSlide{n}.xml"),
            format!(
                "<p:notes xmlns:a=\"{A}\" xmlns:p=\"{P}\"><p:cSld><p:spTree>{group}{}</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:notes>",
                shape(2, 40, 40, 1200, 640, 1400, &notes)
            ),
        )?;
        put(
            &format!("ppt/notesSlides/_rels/notesSlide{n}.xml.rels"),
            rels(&[("rSlide", "slide", format!("../slides/slide{n}.xml"))]),
        )?;
    }
    ct.push_str("</Types>");
    put("[Content_Types].xml", ct)?;
    put(
        "ppt/presentation.xml",
        format!(
            "<p:presentation xmlns:a=\"{A}\" xmlns:p=\"{P}\" xmlns:r=\"{R}\"><p:sldMasterIdLst><p:sldMasterId id=\"2147483648\" r:id=\"rMaster\"/></p:sldMasterIdLst><p:sldIdLst>{slide_ids}</p:sldIdLst><p:sldSz cx=\"12192000\" cy=\"6858000\" type=\"screen16x9\"/><p:notesSz cx=\"6858000\" cy=\"9144000\"/></p:presentation>"
        ),
    )?;
    put(
        "ppt/_rels/presentation.xml.rels",
        rels(
            &pr.iter()
                .map(|(id, kind, target)| (id.as_str(), *kind, target.clone()))
                .collect::<Vec<_>>(),
        ),
    )?;
    put(
        "ppt/presProps.xml",
        format!("<p:presentationPr xmlns:p=\"{P}\"/>"),
    )?;
    put(
        "ppt/slideMasters/slideMaster1.xml",
        format!(
            "<p:sldMaster xmlns:a=\"{A}\" xmlns:p=\"{P}\" xmlns:r=\"{R}\"><p:cSld><p:spTree>{group}</p:spTree></p:cSld><p:clrMap accent1=\"accent1\" accent2=\"accent2\" accent3=\"accent3\" accent4=\"accent4\" accent5=\"accent5\" accent6=\"accent6\" bg1=\"lt1\" bg2=\"lt2\" folHlink=\"folHlink\" hlink=\"hlink\" tx1=\"dk1\" tx2=\"dk2\"/><p:sldLayoutIdLst><p:sldLayoutId id=\"2147483649\" r:id=\"rLayout\"/></p:sldLayoutIdLst></p:sldMaster>"
        ),
    )?;
    put(
        "ppt/slideMasters/_rels/slideMaster1.xml.rels",
        rels(&[
            (
                "rLayout",
                "slideLayout",
                "../slideLayouts/slideLayout1.xml".into(),
            ),
            ("rTheme", "theme", "../theme/theme1.xml".into()),
        ]),
    )?;
    put(
        "ppt/slideLayouts/slideLayout1.xml",
        format!(
            "<p:sldLayout xmlns:a=\"{A}\" xmlns:p=\"{P}\" type=\"blank\" preserve=\"1\"><p:cSld name=\"Panorama\"><p:spTree>{group}</p:spTree></p:cSld><p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>"
        ),
    )?;
    put(
        "ppt/slideLayouts/_rels/slideLayout1.xml.rels",
        rels(&[(
            "rMaster",
            "slideMaster",
            "../slideMasters/slideMaster1.xml".into(),
        )]),
    )?;
    let colors = [
        ("dk1", "202627"),
        ("lt1", "FFFFFF"),
        ("dk2", "43524F"),
        ("lt2", "F6F7F5"),
        ("accent1", "68968D"),
        ("accent2", "648BA5"),
        ("accent3", "AC805A"),
        ("accent4", "8A7DA9"),
        ("accent5", "A7777C"),
        ("accent6", "829763"),
        ("hlink", "286A80"),
        ("folHlink", "735A8C"),
    ]
    .iter()
    .map(|(n, c)| format!("<a:{n}><a:srgbClr val=\"{c}\"/></a:{n}>"))
    .collect::<String>();
    put("ppt/theme/theme1.xml",format!("<a:theme xmlns:a=\"{A}\" name=\"Panorama\"><a:themeElements><a:clrScheme name=\"Panorama\">{colors}</a:clrScheme><a:fontScheme name=\"Panorama\"><a:majorFont><a:latin typeface=\"Liberation Sans\"/><a:ea typeface=\"\"/><a:cs typeface=\"\"/></a:majorFont><a:minorFont><a:latin typeface=\"Liberation Sans\"/><a:ea typeface=\"\"/><a:cs typeface=\"\"/></a:minorFont></a:fontScheme><a:fmtScheme name=\"Panorama\"><a:fillStyleLst><a:solidFill><a:schemeClr val=\"phClr\"/></a:solidFill><a:solidFill><a:schemeClr val=\"phClr\"/></a:solidFill><a:solidFill><a:schemeClr val=\"phClr\"/></a:solidFill></a:fillStyleLst><a:lnStyleLst>{}</a:lnStyleLst><a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle><a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst><a:bgFillStyleLst><a:solidFill><a:schemeClr val=\"phClr\"/></a:solidFill><a:solidFill><a:schemeClr val=\"phClr\"/></a:solidFill><a:solidFill><a:schemeClr val=\"phClr\"/></a:solidFill></a:bgFillStyleLst></a:fmtScheme></a:themeElements></a:theme>",(0..3).map(|_|"<a:ln w=\"9525\"><a:solidFill><a:schemeClr val=\"phClr\"/></a:solidFill><a:prstDash val=\"solid\"/></a:ln>").collect::<String>()))?;
    zip.finish()
        .map(|c| c.into_inner())
        .map_err(|_| "Präsentationsdatei konnte nicht abgeschlossen werden.")
}

pub(crate) fn artifact(out: &Output, english: bool) -> Result<Artifact, &'static str> {
    let (bytes, kind) = match out {
        Output::Mindmap(_) => (mindmap_svg(out)?, FileKind::Svg),
        Output::Infographic(_) => (infographic_svg(out)?, FileKind::Svg),
        Output::Slides(v) => (
            presentation(&v.content.slides, &v.citations)?,
            FileKind::Pptx,
        ),
        Output::Flashcards(_) | Output::Quiz(_) => (
            serde_json::to_vec_pretty(out)
                .map_err(|_| "Ergebnis konnte nicht gespeichert werden.")?,
            FileKind::Json,
        ),
        Output::Audio(_) | Output::Podcast(_) | Output::DebateAudio(_) | Output::Video(_) => {
            return Err("Dieses Ergebnis muss vor dem Speichern vertont werden.");
        }
        _ => (markdown(out, english).into_bytes(), FileKind::Markdown),
    };
    Ok(Artifact { bytes, kind })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::project_output_data::{Node, Payload};
    fn map() -> Output {
        Output::Mindmap(Payload {
            title: "A < B & C".into(),
            summary: "Belegt".into(),
            citations: vec![Citation::Note(crate::project_output_data::Source {
                id: uuid::Uuid::nil(),
                revision: 1,
                title: "Quelle".into(),
            })],
            content: Mindmap {
                nodes: vec![
                    Node {
                        id: "root".into(),
                        parent: None,
                        title: "Zentrum".into(),
                        text: "Details".into(),
                        sources: vec![1],
                    },
                    Node {
                        id: "a".into(),
                        parent: Some("root".into()),
                        title: "Langer Text".repeat(10),
                        text: "Details".into(),
                        sources: vec![1],
                    },
                    Node {
                        id: "b".into(),
                        parent: Some("root".into()),
                        title: "短い文章".into(),
                        text: "Details".into(),
                        sources: vec![1],
                    },
                ],
            },
        })
    }
    #[test]
    fn layout_has_no_overlaps_and_collapses_subtrees() {
        let Output::Mindmap(m) = map() else {
            unreachable!()
        };
        let l = layout(&m.content, &HashSet::new()).unwrap();
        assert_eq!(l.nodes.len(), 3);
        for (a, x) in l.nodes.iter().enumerate() {
            for y in &l.nodes[a + 1..] {
                assert!(
                    x.x + x.width <= y.x
                        || y.x + y.width <= x.x
                        || x.y + x.height <= y.y
                        || y.y + y.height <= x.y
                );
            }
        }
        assert_eq!(
            layout(&m.content, &HashSet::from(["root".into()]))
                .unwrap()
                .nodes
                .len(),
            1
        );
        assert!(layout(&m.content, &HashSet::from(["unknown".into()])).is_err());
        let svg = String::from_utf8(mindmap_svg(&map()).unwrap()).unwrap();
        assert!(svg.contains("A &lt; B &amp; C"));
        assert!(!svg.contains("<script"));
    }
    #[test]
    fn pptx_is_a_complete_closed_package() {
        let output = presentation(
            &[Slide {
                title: "A < B".into(),
                bullets: vec!["Beleg".into()],
                narration: "Erklärung".into(),
                sources: vec![1],
            }],
            map().header().2,
        )
        .unwrap();
        let mut zip = zip::ZipArchive::new(Cursor::new(output)).unwrap();
        assert!(zip.by_name("ppt/slides/slide1.xml").is_ok());
        assert!(zip.by_name("ppt/slideMasters/slideMaster1.xml").is_ok());
        assert!(zip.by_name("ppt/notesSlides/notesSlide1.xml").is_ok());
        for i in 0..zip.len() {
            let mut file = zip.by_index(i).unwrap();
            let mut s = String::new();
            std::io::Read::read_to_string(&mut file, &mut s).unwrap();
            assert!(!s.contains("TargetMode=\"External\""));
        }
    }
}
