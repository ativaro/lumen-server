//! The words of a PDF page with their positions: fonts, the text operators of the content
//! stream, forms, layers and replacement text. Drawing operators are passed over here and belong to the renderer.
use std::cell::RefCell;
use std::collections::HashMap;
use std::rc::Rc;

use crate::pdf::{Dict, Document, Error, Outcome, Stream, Syntax, Value, integer, text_string};

fn bad<T>(text: &str) -> Outcome<T> {
    Err(Error::Pdf(text.into()))
}

fn unsupported<T>(text: impl Into<String>) -> Outcome<T> {
    Err(Error::Unsupported(text.into()))
}

/// Operands of a drawing or text operator: finite numbers of a sane size, and as many as expected.
pub(crate) fn numbers(values: &[Value], count: Option<usize>) -> Outcome<Vec<f64>> {
    let read: Option<Vec<f64>> = values
        .iter()
        .map(|value| value.number().filter(|n| n.is_finite() && n.abs() <= 1e8))
        .collect();
    match read {
        Some(read) if count.is_none_or(|count| count == read.len()) => Ok(read),
        _ => bad("Ungültige PDF-Grafikoperanden."),
    }
}

/// An affine map in Qt's convention: `x' = m11 x + m21 y + dx`, and `a.then(b)` applies `a` first.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Matrix {
    pub(crate) m11: f64,
    pub(crate) m12: f64,
    pub(crate) m21: f64,
    pub(crate) m22: f64,
    pub(crate) dx: f64,
    pub(crate) dy: f64,
}

impl Matrix {
    pub(crate) const IDENTITY: Matrix = Matrix {
        m11: 1.0,
        m12: 0.0,
        m21: 0.0,
        m22: 1.0,
        dx: 0.0,
        dy: 0.0,
    };

    pub(crate) fn new(v: &[f64]) -> Matrix {
        Matrix {
            m11: v[0],
            m12: v[1],
            m21: v[2],
            m22: v[3],
            dx: v[4],
            dy: v[5],
        }
    }

    pub(crate) fn then(self, o: Matrix) -> Matrix {
        Matrix {
            m11: self.m11 * o.m11 + self.m12 * o.m21,
            m12: self.m11 * o.m12 + self.m12 * o.m22,
            m21: self.m21 * o.m11 + self.m22 * o.m21,
            m22: self.m21 * o.m12 + self.m22 * o.m22,
            dx: self.dx * o.m11 + self.dy * o.m21 + o.dx,
            dy: self.dx * o.m12 + self.dy * o.m22 + o.dy,
        }
    }

    pub(crate) fn inverted(self) -> Matrix {
        let determinant = self.m11 * self.m22 - self.m12 * self.m21;
        if determinant == 0.0 {
            return Matrix::IDENTITY;
        }
        let inverse = 1.0 / determinant;
        Matrix {
            m11: self.m22 * inverse,
            m12: -self.m12 * inverse,
            m21: -self.m21 * inverse,
            m22: self.m11 * inverse,
            dx: (self.m21 * self.dy - self.m22 * self.dx) * inverse,
            dy: (self.m12 * self.dx - self.m11 * self.dy) * inverse,
        }
    }

    /// A rotation by degrees, exact for the quarter turns.
    pub(crate) fn rotation(degrees: f64) -> Matrix {
        let (sine, cosine) = if degrees == 0.0 {
            (0.0, 1.0)
        } else if degrees == 90.0 || degrees == -270.0 {
            (1.0, 0.0)
        } else if degrees == 270.0 || degrees == -90.0 {
            (-1.0, 0.0)
        } else if degrees == 180.0 || degrees == -180.0 {
            (0.0, -1.0)
        } else {
            degrees.to_radians().sin_cos()
        };
        Matrix {
            m11: cosine,
            m12: sine,
            m21: -sine,
            m22: cosine,
            dx: 0.0,
            dy: 0.0,
        }
    }

    pub(crate) fn map(self, x: f64, y: f64) -> (f64, f64) {
        (
            self.m11 * x + self.m21 * y + self.dx,
            self.m12 * x + self.m22 * y + self.dy,
        )
    }

    pub(crate) fn map_rect(self, r: Rect) -> Rect {
        if self.m12 == 0.0 && self.m21 == 0.0 {
            let (mut x, mut w) = (self.m11 * r.x + self.dx, self.m11 * r.w);
            let (mut y, mut h) = (self.m22 * r.y + self.dy, self.m22 * r.h);
            if w < 0.0 {
                w = -w;
                x -= w;
            }
            if h < 0.0 {
                h = -h;
                y -= h;
            }
            return Rect { x, y, w, h };
        }
        let corners = [
            self.map(r.x, r.y),
            self.map(r.x + r.w, r.y),
            self.map(r.x + r.w, r.y + r.h),
            self.map(r.x, r.y + r.h),
        ];
        let (left, right) = corners.iter().fold((f64::MAX, f64::MIN), |(low, high), p| {
            (low.min(p.0), high.max(p.0))
        });
        let (top, bottom) = corners.iter().fold((f64::MAX, f64::MIN), |(low, high), p| {
            (low.min(p.1), high.max(p.1))
        });
        Rect {
            x: left,
            y: top,
            w: right - left,
            h: bottom - top,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Rect {
    pub(crate) x: f64,
    pub(crate) y: f64,
    pub(crate) w: f64,
    pub(crate) h: f64,
}

impl Rect {
    pub(crate) fn right(self) -> f64 {
        self.x + self.w
    }
    pub(crate) fn bottom(self) -> f64 {
        self.y + self.h
    }
    /// The smallest rectangle around both; a rectangle without any size does not count.
    pub(crate) fn united(self, o: Rect) -> Rect {
        if self.w == 0.0 && self.h == 0.0 {
            return o;
        }
        if o.w == 0.0 && o.h == 0.0 {
            return self;
        }
        let span = |start: f64, size: f64| {
            if size < 0.0 {
                (start + size, start)
            } else {
                (start, start + size)
            }
        };
        let ((l1, r1), (l2, r2)) = (span(self.x, self.w), span(o.x, o.w));
        let ((t1, b1), (t2, b2)) = (span(self.y, self.h), span(o.y, o.h));
        Rect {
            x: l1.min(l2),
            y: t1.min(t2),
            w: r1.max(r2) - l1.min(l2),
            h: b1.max(b2) - t1.min(t2),
        }
    }
    pub(crate) fn intersected(self, o: Rect) -> Rect {
        let (left, right) = (self.x.max(o.x), self.right().min(o.right()));
        let (top, bottom) = (self.y.max(o.y), self.bottom().min(o.bottom()));
        if left >= right || top >= bottom {
            Rect {
                x: 0.0,
                y: 0.0,
                w: 0.0,
                h: 0.0,
            }
        } else {
            Rect {
                x: left,
                y: top,
                w: right - left,
                h: bottom - top,
            }
        }
    }
}

/// A PDF rectangle with a positive size.
pub(crate) fn rectangle(value: &Value) -> Outcome<Rect> {
    read_rect(value, false)
}

/// Annotation rectangles can give either pair of opposite corners.
pub(crate) fn widget_rectangle(value: &Value) -> Outcome<Rect> {
    read_rect(value, true)
}

fn read_rect(value: &Value, unordered: bool) -> Outcome<Rect> {
    let Some(corners) = value.array() else {
        return bad("Ungültiges PDF-Rechteck.");
    };
    let mut c = numbers(corners, Some(4))?;
    if unordered {
        if c[0] > c[2] {
            c.swap(0, 2);
        }
        if c[1] > c[3] {
            c.swap(1, 3);
        }
    }
    if c[2] <= c[0] || c[3] <= c[1] {
        return bad("Leeres PDF-Rechteck.");
    }
    Ok(Rect {
        x: c[0],
        y: c[1],
        w: c[2] - c[0],
        h: c[3] - c[1],
    })
}

/// Python's `round(value, places)`: the nearest decimal, ties to even on the exact binary value.
fn rounded(value: f64, places: usize) -> f64 {
    format!("{value:.places$}").parse().unwrap_or(value)
}

/// Python's `str.isspace` for one character.
fn blank(c: char) -> bool {
    c.is_whitespace() || ('\u{1c}'..='\u{1f}').contains(&c)
}

fn all_blank(text: &str) -> bool {
    !text.is_empty() && text.chars().all(blank)
}

fn stripped_empty(text: &str) -> bool {
    text.chars().all(blank)
}

pub(crate) const WINDOWS: &str = "€\u{0}‚ƒ„…†‡ˆ‰Š‹Œ\u{0}Ž\u{0}\u{0}‘’“”•–—˜™š›œ\u{0}žŸ";
const MACINTOSH: &str = "ÄÅÇÉÑÖÜáàâäãåçéèêëíìîïñóòôöõúùûü†°¢£§•¶ß®©™´¨≠ÆØ∞±≤≥¥µ∂∑∏π∫ªºΩæø¿¡¬√ƒ≈∆«»…\u{a0}ÀÃÕŒœ–—“”‘’÷◊ÿŸ⁄€‹›ﬁﬂ‡·‚„‰ÂÊÁËÈÍÎÏÌÓÔ\u{f8ff}ÒÚÛÙıˆ˜¯˘˙˚¸˝˛ˇ";

/// StandardEncoding from code 0xA1 to 0xFB; the codes without a character are zero.
const STANDARD: &str = "¡¢£⁄¥ƒ§¤'“«‹›ﬁﬂ\u{0}–†‡·\u{0}¶•‚„”»…‰\u{0}¿\u{0}`´ˆ˜¯˘˙¨\u{0}˚¸\u{0}˝˛ˇ—\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}Æ\u{0}ª\u{0}\u{0}\u{0}\u{0}ŁØŒº\u{0}\u{0}\u{0}\u{0}\u{0}æ\u{0}\u{0}\u{0}ı\u{0}\u{0}łøœß";

/// The Symbol font's own encoding from code 0x20, its glyph names read by the Adobe Glyph List.
const SYMBOL: &str = "\u{20}!∀#∃%&∋()∗+,−./0123456789:;<=>?≅ΑΒΧ∆ΕΦΓΗΙϑΚΛΜΝΟΠΘΡΣΤΥςΩΞΨΖ[∴]⊥_\u{f8e5}αβχδεφγηιϕκλµνοπθρστυϖωξψζ{|}∼\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}€ϒ′≤⁄∞ƒ♣♦♥♠↔←↑→↓°±″≥×∝∂•÷≠≡≈…\u{f8e6}\u{f8e7}↵ℵℑℜ℘⊗⊕∅∩∪⊃⊇⊄⊂⊆∈∉∠∇\u{f6da}\u{f6d9}\u{f6db}∏√⋅¬∧∨⇔⇐⇑⇒⇓◊〈\u{f8e8}\u{f8e9}\u{f8ea}∑\u{f8eb}\u{f8ec}\u{f8ed}\u{f8ee}\u{f8ef}\u{f8f0}\u{f8f1}\u{f8f2}\u{f8f3}\u{f8f4}\u{0}〉∫⌠\u{f8f5}⌡\u{f8f6}\u{f8f7}\u{f8f8}\u{f8f9}\u{f8fa}\u{f8fb}\u{f8fc}\u{f8fd}\u{f8fe}\u{0}";

/// The ZapfDingbats font's own encoding from code 0x20, as Unicode names its ornaments.
const DINGBATS: &str = "\u{20}✁✂✃✄☎✆✇✈✉☛☞✌✍✎✏✐✑✒✓✔✕✖✗✘✙✚✛✜✝✞✟✠✡✢✣✤✥✦✧★✩✪✫✬✭✮✯✰✱✲✳✴✵✶✷✸✹✺✻✼✽✾✿❀❁❂❃❄❅❆❇❈❉❊❋●❍■❏❐❑❒▲▼◆❖◗❘❙❚❛❜❝❞\u{0}❨❩❪❫❬❭❮❯❰❱❲❳❴❵\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}\u{0}❡❢❣❤❥❦❧♣♦♥♠①②③④⑤⑥⑦⑧⑨⑩❶❷❸❹❺❻❼❽❾❿➀➁➂➃➄➅➆➇➈➉➊➋➌➍➎➏➐➑➒➓➔→↔↕➘➙➚➛➜➝➞➟➠➡➢➣➤➥➦➧➨➩➪➫➬➭➮➯\u{0}➱➲➳➴➵➶➷➸➹➺➻➼➽➾\u{0}";

/// Glyph names of the Latin characters of the PDF encodings, from the Adobe Glyph List (BSD-3-Clause).
const GLYPH_LIST: &[(char, &str)] = &[
    ('\u{20}', "space"),
    ('\u{21}', "exclam"),
    ('\u{22}', "quotedbl"),
    ('\u{23}', "numbersign"),
    ('\u{24}', "dollar"),
    ('\u{25}', "percent"),
    ('\u{26}', "ampersand"),
    ('\u{27}', "quotesingle"),
    ('\u{28}', "parenleft"),
    ('\u{29}', "parenright"),
    ('\u{2a}', "asterisk"),
    ('\u{2b}', "plus"),
    ('\u{2c}', "comma"),
    ('\u{2d}', "hyphen"),
    ('\u{2e}', "period"),
    ('\u{2f}', "slash"),
    ('\u{30}', "zero"),
    ('\u{31}', "one"),
    ('\u{32}', "two"),
    ('\u{33}', "three"),
    ('\u{34}', "four"),
    ('\u{35}', "five"),
    ('\u{36}', "six"),
    ('\u{37}', "seven"),
    ('\u{38}', "eight"),
    ('\u{39}', "nine"),
    ('\u{3a}', "colon"),
    ('\u{3b}', "semicolon"),
    ('\u{3c}', "less"),
    ('\u{3d}', "equal"),
    ('\u{3e}', "greater"),
    ('\u{3f}', "question"),
    ('\u{40}', "at"),
    ('\u{41}', "A"),
    ('\u{42}', "B"),
    ('\u{43}', "C"),
    ('\u{44}', "D"),
    ('\u{45}', "E"),
    ('\u{46}', "F"),
    ('\u{47}', "G"),
    ('\u{48}', "H"),
    ('\u{49}', "I"),
    ('\u{4a}', "J"),
    ('\u{4b}', "K"),
    ('\u{4c}', "L"),
    ('\u{4d}', "M"),
    ('\u{4e}', "N"),
    ('\u{4f}', "O"),
    ('\u{50}', "P"),
    ('\u{51}', "Q"),
    ('\u{52}', "R"),
    ('\u{53}', "S"),
    ('\u{54}', "T"),
    ('\u{55}', "U"),
    ('\u{56}', "V"),
    ('\u{57}', "W"),
    ('\u{58}', "X"),
    ('\u{59}', "Y"),
    ('\u{5a}', "Z"),
    ('\u{5b}', "bracketleft"),
    ('\u{5c}', "backslash"),
    ('\u{5d}', "bracketright"),
    ('\u{5e}', "asciicircum"),
    ('\u{5f}', "underscore"),
    ('\u{60}', "grave"),
    ('\u{61}', "a"),
    ('\u{62}', "b"),
    ('\u{63}', "c"),
    ('\u{64}', "d"),
    ('\u{65}', "e"),
    ('\u{66}', "f"),
    ('\u{67}', "g"),
    ('\u{68}', "h"),
    ('\u{69}', "i"),
    ('\u{6a}', "j"),
    ('\u{6b}', "k"),
    ('\u{6c}', "l"),
    ('\u{6d}', "m"),
    ('\u{6e}', "n"),
    ('\u{6f}', "o"),
    ('\u{70}', "p"),
    ('\u{71}', "q"),
    ('\u{72}', "r"),
    ('\u{73}', "s"),
    ('\u{74}', "t"),
    ('\u{75}', "u"),
    ('\u{76}', "v"),
    ('\u{77}', "w"),
    ('\u{78}', "x"),
    ('\u{79}', "y"),
    ('\u{7a}', "z"),
    ('\u{7b}', "braceleft"),
    ('\u{7c}', "bar"),
    ('\u{7d}', "braceright"),
    ('\u{7e}', "asciitilde"),
    ('\u{a0}', "space"),
    ('\u{a1}', "exclamdown"),
    ('\u{a2}', "cent"),
    ('\u{a3}', "sterling"),
    ('\u{a4}', "currency"),
    ('\u{a5}', "yen"),
    ('\u{a6}', "brokenbar"),
    ('\u{a7}', "section"),
    ('\u{a8}', "dieresis"),
    ('\u{a9}', "copyright"),
    ('\u{aa}', "ordfeminine"),
    ('\u{ab}', "guillemotleft"),
    ('\u{ac}', "logicalnot"),
    ('\u{ad}', "hyphen"),
    ('\u{ae}', "registered"),
    ('\u{af}', "macron"),
    ('\u{b0}', "degree"),
    ('\u{b1}', "plusminus"),
    ('\u{b2}', "twosuperior"),
    ('\u{b3}', "threesuperior"),
    ('\u{b4}', "acute"),
    ('\u{b5}', "mu"),
    ('\u{b6}', "paragraph"),
    ('\u{b7}', "periodcentered"),
    ('\u{b8}', "cedilla"),
    ('\u{b9}', "onesuperior"),
    ('\u{ba}', "ordmasculine"),
    ('\u{bb}', "guillemotright"),
    ('\u{bc}', "onequarter"),
    ('\u{bd}', "onehalf"),
    ('\u{be}', "threequarters"),
    ('\u{bf}', "questiondown"),
    ('\u{c0}', "Agrave"),
    ('\u{c1}', "Aacute"),
    ('\u{c2}', "Acircumflex"),
    ('\u{c3}', "Atilde"),
    ('\u{c4}', "Adieresis"),
    ('\u{c5}', "Aring"),
    ('\u{c6}', "AE"),
    ('\u{c7}', "Ccedilla"),
    ('\u{c8}', "Egrave"),
    ('\u{c9}', "Eacute"),
    ('\u{ca}', "Ecircumflex"),
    ('\u{cb}', "Edieresis"),
    ('\u{cc}', "Igrave"),
    ('\u{cd}', "Iacute"),
    ('\u{ce}', "Icircumflex"),
    ('\u{cf}', "Idieresis"),
    ('\u{d0}', "Eth"),
    ('\u{d1}', "Ntilde"),
    ('\u{d2}', "Ograve"),
    ('\u{d3}', "Oacute"),
    ('\u{d4}', "Ocircumflex"),
    ('\u{d5}', "Otilde"),
    ('\u{d6}', "Odieresis"),
    ('\u{d7}', "multiply"),
    ('\u{d8}', "Oslash"),
    ('\u{d9}', "Ugrave"),
    ('\u{da}', "Uacute"),
    ('\u{db}', "Ucircumflex"),
    ('\u{dc}', "Udieresis"),
    ('\u{dd}', "Yacute"),
    ('\u{de}', "Thorn"),
    ('\u{df}', "germandbls"),
    ('\u{e0}', "agrave"),
    ('\u{e1}', "aacute"),
    ('\u{e2}', "acircumflex"),
    ('\u{e3}', "atilde"),
    ('\u{e4}', "adieresis"),
    ('\u{e5}', "aring"),
    ('\u{e6}', "ae"),
    ('\u{e7}', "ccedilla"),
    ('\u{e8}', "egrave"),
    ('\u{e9}', "eacute"),
    ('\u{ea}', "ecircumflex"),
    ('\u{eb}', "edieresis"),
    ('\u{ec}', "igrave"),
    ('\u{ed}', "iacute"),
    ('\u{ee}', "icircumflex"),
    ('\u{ef}', "idieresis"),
    ('\u{f0}', "eth"),
    ('\u{f1}', "ntilde"),
    ('\u{f2}', "ograve"),
    ('\u{f3}', "oacute"),
    ('\u{f4}', "ocircumflex"),
    ('\u{f5}', "otilde"),
    ('\u{f6}', "odieresis"),
    ('\u{f7}', "divide"),
    ('\u{f8}', "oslash"),
    ('\u{f9}', "ugrave"),
    ('\u{fa}', "uacute"),
    ('\u{fb}', "ucircumflex"),
    ('\u{fc}', "udieresis"),
    ('\u{fd}', "yacute"),
    ('\u{fe}', "thorn"),
    ('\u{ff}', "ydieresis"),
    ('\u{131}', "dotlessi"),
    ('\u{141}', "Lslash"),
    ('\u{142}', "lslash"),
    ('\u{152}', "OE"),
    ('\u{153}', "oe"),
    ('\u{160}', "Scaron"),
    ('\u{161}', "scaron"),
    ('\u{178}', "Ydieresis"),
    ('\u{17d}', "Zcaron"),
    ('\u{17e}', "zcaron"),
    ('\u{192}', "florin"),
    ('\u{2c6}', "circumflex"),
    ('\u{2c7}', "caron"),
    ('\u{2d8}', "breve"),
    ('\u{2d9}', "dotaccent"),
    ('\u{2da}', "ring"),
    ('\u{2db}', "ogonek"),
    ('\u{2dc}', "tilde"),
    ('\u{2dd}', "hungarumlaut"),
    ('\u{3a9}', "Omega"),
    ('\u{3c0}', "pi"),
    ('\u{2013}', "endash"),
    ('\u{2014}', "emdash"),
    ('\u{2018}', "quoteleft"),
    ('\u{2019}', "quoteright"),
    ('\u{201a}', "quotesinglbase"),
    ('\u{201c}', "quotedblleft"),
    ('\u{201d}', "quotedblright"),
    ('\u{201e}', "quotedblbase"),
    ('\u{2020}', "dagger"),
    ('\u{2021}', "daggerdbl"),
    ('\u{2022}', "bullet"),
    ('\u{2026}', "ellipsis"),
    ('\u{2030}', "perthousand"),
    ('\u{2039}', "guilsinglleft"),
    ('\u{203a}', "guilsinglright"),
    ('\u{2044}', "fraction"),
    ('\u{20ac}', "Euro"),
    ('\u{2122}', "trademark"),
    ('\u{2202}', "partialdiff"),
    ('\u{2206}', "Delta"),
    ('\u{220f}', "product"),
    ('\u{2211}', "summation"),
    ('\u{221a}', "radical"),
    ('\u{221e}', "infinity"),
    ('\u{222b}', "integral"),
    ('\u{2248}', "approxequal"),
    ('\u{2260}', "notequal"),
    ('\u{2264}', "lessequal"),
    ('\u{2265}', "greaterequal"),
    ('\u{25ca}', "lozenge"),
    ('\u{fb00}', "ff"),
    ('\u{fb01}', "fi"),
    ('\u{fb02}', "fl"),
    ('\u{fb03}', "ffi"),
    ('\u{fb04}', "ffl"),
];

/// The text of a glyph name as the Adobe Glyph List specification reads it: a suffix after a period
/// is dropped, the parts between underscores are names of the list, `uniXXXX` or `uXXXXXX`. A part
/// without a character reads as U+FFFD, so that a page of unknown glyphs is seen as unreliable.
pub(crate) fn glyph_text(name: &str) -> String {
    let hexadecimal =
        |digits: &str| !digits.is_empty() && digits.bytes().all(|b| b.is_ascii_hexdigit());
    let part = |part: &str| -> String {
        if let Some(entry) = GLYPH_LIST.iter().find(|entry| entry.1 == part) {
            return entry.0.to_string();
        }
        if let Some(digits) = part
            .strip_prefix("uni")
            .filter(|digits| digits.len() % 4 == 0 && hexadecimal(digits))
        {
            let units: Vec<u16> = (0..digits.len() / 4)
                .filter_map(|i| u16::from_str_radix(&digits[i * 4..i * 4 + 4], 16).ok())
                .collect();
            if let Ok(text) = char::decode_utf16(units).collect::<Result<String, _>>() {
                return text;
            }
        }
        part.strip_prefix('u')
            .filter(|digits| (4..=6).contains(&digits.len()) && hexadecimal(digits))
            .and_then(|digits| u32::from_str_radix(digits, 16).ok())
            .and_then(char::from_u32)
            .unwrap_or('\u{FFFD}')
            .to_string()
    };
    let known = name.split('.').next().unwrap_or("");
    known
        .split('_')
        .filter(|p| !p.is_empty())
        .map(part)
        .collect()
}

/// The ToUnicode map of a font: character code to text. A map or an entry that cannot be read is
/// left out; the font's encoding then says what its codes mean.
fn unicode_map(document: &Document, reference: Option<&Value>) -> HashMap<Vec<u8>, String> {
    let mut result = HashMap::new();
    let _ = read_unicode_map(document, reference, &mut result);
    result
}

fn read_unicode_map(
    document: &Document,
    reference: Option<&Value>,
    result: &mut HashMap<Vec<u8>, String>,
) -> Outcome<()> {
    let Some(reference) = reference.filter(|value| !matches!(value, Value::Null)) else {
        return Ok(());
    };
    let Value::Stream(stream) = document.resolve(reference)? else {
        return unsupported("Benannte Unicode-CMaps noch nicht unterstützt.");
    };
    let data = document.decode(&stream)?;
    let mut syntax = Syntax::new(&data, 0);
    let mut values = Vec::new();
    loop {
        syntax.skip();
        if syntax.pos == data.len() {
            break;
        }
        values.push(syntax.value()?);
        if values.len() > 200_000 {
            return bad("PDF-Unicode-CMap zu groß.");
        }
    }
    let mut expanded = 0usize;
    let mut add = |code: &[u8], text: &Value, expanded: &mut usize| -> Outcome<()> {
        let Value::Text(text) = text else {
            return Ok(());
        };
        if !(1..=4).contains(&code.len()) || text.len() % 2 != 0 {
            return Ok(());
        }
        *expanded += text.len();
        if text.len() > 256 || *expanded > 1024 * 1024 {
            return bad("PDF-Unicode-Expansionsbudget überschritten.");
        }
        let units = text
            .as_chunks::<2>()
            .0
            .iter()
            .map(|pair| u16::from_be_bytes(*pair));
        let decoded = char::decode_utf16(units).map(|c| c.unwrap_or('\u{FFFD}'));
        result.insert(code.to_vec(), decoded.collect());
        Ok(())
    };
    for (index, value) in values.iter().enumerate() {
        let Value::Operator(operator) = value else {
            continue;
        };
        let ranges = &**operator == "beginbfrange";
        if !ranges && &**operator != "beginbfchar" {
            continue;
        }
        let count = integer(
            index
                .checked_sub(1)
                .map(|i| &values[i])
                .unwrap_or(&Value::Null),
            0,
            65536,
        )?;
        let width = if ranges { 3 } else { 2 };
        let mut pos = index + 1;
        for _ in 0..count {
            let operands = values.get(pos..pos + width).unwrap_or(&[]);
            pos += width;
            let (Some(Value::Text(first)), true) = (operands.first(), operands.len() == width)
            else {
                return bad("Ungültige PDF-Unicode-Zuordnung.");
            };
            if !ranges {
                add(first, &operands[1], &mut expanded)?;
                continue;
            }
            let Value::Text(last) = &operands[1] else {
                return bad("Ungültiger PDF-Unicode-Bereich.");
            };
            if first.len() != last.len() || !(1..=4).contains(&first.len()) {
                return bad("Ungültiger PDF-Unicode-Bereich.");
            }
            let number = |bytes: &[u8]| {
                bytes
                    .iter()
                    .fold(0i64, |sum, byte| sum << 8 | i64::from(*byte))
            };
            let (a, b) = (number(first), number(last));
            if !(0..=65536).contains(&(b - a)) {
                return bad("PDF-Unicode-Bereich zu groß.");
            }
            let code = |n: i64| n.to_be_bytes()[8 - first.len()..].to_vec();
            match &operands[2] {
                Value::Array(targets) => {
                    if targets.len() as i64 != b - a + 1 {
                        return bad("Unvollständiger PDF-Unicode-Bereich.");
                    }
                    for (n, target) in (a..=b).zip(targets.iter()) {
                        add(&code(n), target, &mut expanded)?;
                    }
                }
                Value::Text(target) => {
                    if target.is_empty()
                        || target.len() > 256
                        || expanded + (b - a + 1) as usize * target.len() > 1024 * 1024
                    {
                        return bad("PDF-Unicode-Expansionsbudget überschritten.");
                    }
                    let mut current = (**target).clone();
                    for n in a..=b {
                        add(
                            &code(n),
                            &Value::Text(Rc::new(current.clone())),
                            &mut expanded,
                        )?;
                        // The next target is one more, as one big number.
                        let mut carried = true;
                        for byte in current.iter_mut().rev() {
                            (*byte, carried) = byte.overflowing_add(u8::from(carried));
                            if !carried {
                                break;
                            }
                        }
                        if carried && n < b {
                            return bad("PDF-Unicode-Bereich läuft über.");
                        }
                    }
                }
                _ => return bad("Ungültiges PDF-Unicode-Ziel."),
            }
        }
    }
    Ok(())
}

/// Character codes of a symbolic TrueType font: its (3,0) or (1,0) cmap, formats 0, 4 and 6.
fn symbol_cmap(table: &[u8]) -> Option<(u16, HashMap<u32, u16>)> {
    let short = |at: usize| {
        table
            .get(at..at + 2)
            .map(|b| u16::from_be_bytes([b[0], b[1]]))
    };
    let long = |at: usize| {
        table
            .get(at..at + 4)
            .map(|b| u32::from_be_bytes([b[0], b[1], b[2], b[3]]) as usize)
    };
    let count = short(2)? as usize;
    let mut found: HashMap<u16, usize> = HashMap::new();
    for index in 0..count.min(32) {
        let (platform, encoding, offset) = (
            short(4 + index * 8)?,
            short(6 + index * 8)?,
            long(8 + index * 8)?,
        );
        if (platform, encoding) == (3, 0) || (platform, encoding) == (1, 0) {
            found.insert(platform, offset);
        }
    }
    let platform = if found.contains_key(&3) { 3 } else { 1 };
    let offset = *found.get(&platform)?;
    let mut codes = HashMap::new();
    match short(offset)? {
        0 => {
            for (code, gid) in table
                .get(offset + 6..offset + 262)
                .unwrap_or(table.get(offset + 6..)?)
                .iter()
                .enumerate()
            {
                if *gid != 0 {
                    codes.insert(code as u32, u16::from(*gid));
                }
            }
        }
        6 => {
            let (first, number) = (short(offset + 6)? as u32, short(offset + 8)? as usize);
            for index in 0..number {
                let gid = short(offset + 10 + index * 2)?;
                if gid != 0 {
                    codes.insert(first + index as u32, gid);
                }
            }
        }
        4 => {
            let segments = short(offset + 6)? as usize / 2;
            let base = offset + 14;
            let (starts, deltas, ranges) = (
                base + 2 + segments * 2,
                base + 2 + segments * 4,
                base + 2 + segments * 6,
            );
            for index in 0..segments {
                let (start, end) = (
                    short(starts + index * 2)? as u32,
                    short(base + index * 2)? as u32,
                );
                if start > end || codes.len() > 65536 {
                    continue;
                }
                let (shift, delta) = (
                    short(ranges + index * 2)? as usize,
                    short(deltas + index * 2)?,
                );
                for code in start..=end {
                    if code == 0xFFFF {
                        continue;
                    }
                    let mut gid = if shift == 0 {
                        code as u16
                    } else {
                        short(ranges + index * 2 + shift + (code - start) as usize * 2)?
                    };
                    if gid != 0 || shift == 0 {
                        gid = gid.wrapping_add(delta);
                    }
                    if gid != 0 {
                        codes.insert(code, gid);
                    }
                }
            }
        }
        _ => return None,
    }
    Some((platform, codes))
}

pub(crate) enum Program {
    /// TrueType or OpenType data.
    Open(Vec<u8>),
    /// A bare CFF table, as PDF embeds Type 1C fonts.
    Compact(Vec<u8>),
    /// A Type 1 font program.
    Classic(crate::type1::Font),
    /// No program: a Type 3 font draws its glyphs with procedures of the PDF itself.
    Drawn,
}

impl Program {
    /// The glyph for a text piece, 0 when the font has none.
    fn glyph(&self, text: &str) -> u16 {
        let Some(first) = text.chars().next() else {
            return 0;
        };
        match self {
            Program::Open(data) => {
                let Ok(face) = ttf_parser::Face::parse(data, 0) else {
                    return 0;
                };
                if let Some(found) = face.glyph_index(first) {
                    return found.0;
                }
                // A font with only a Macintosh or symbol table is still asked by character, as FreeType does:
                // through the character's Mac Roman code, or its code in the symbol range.
                let Some((platform, codes)) = face
                    .raw_face()
                    .table(ttf_parser::Tag::from_bytes(b"cmap"))
                    .and_then(symbol_cmap)
                else {
                    return 0;
                };
                let code = first as u32;
                let found = if platform == 1 {
                    let roman = if code < 0x80 {
                        Some(code)
                    } else {
                        MACINTOSH
                            .chars()
                            .position(|c| c == first)
                            .map(|at| at as u32 + 0x80)
                    };
                    roman.and_then(|roman| codes.get(&roman))
                } else {
                    codes
                        .get(&code)
                        .or_else(|| codes.get(&(0xF000 + code)).filter(|_| code < 0x100))
                };
                found.copied().unwrap_or(0)
            }
            // A Type 1 font has no Unicode table either; the glyph list names the character.
            Program::Classic(font) => {
                let named = GLYPH_LIST
                    .iter()
                    .find(|entry| entry.0 == first)
                    .map_or(0, |entry| font.glyph(entry.1));
                if named != 0 {
                    return named;
                }
                // A symbol font has its own names; its built-in encoding says which glyph a code selects.
                u8::try_from(first as u32)
                    .ok()
                    .and_then(|code| font.encoding.get(&code))
                    .map_or(0, |name| font.glyph(name))
            }
            // A bare CFF font has no Unicode table; its glyphs are found by their names in the Adobe glyph list.
            Program::Compact(data) => {
                let Some(table) = ttf_parser::cff::Table::parse(data) else {
                    return 0;
                };
                let name = GLYPH_LIST
                    .iter()
                    .find(|entry| entry.0 == first)
                    .map(|entry| entry.1);
                name.and_then(|name| table.glyph_index_by_name(name))
                    .map(|g| g.0)
                    .unwrap_or(0)
            }
            Program::Drawn => 0,
        }
    }

    /// Draws a glyph's outline in font units and returns the units per em; None when there is no outline.
    pub(crate) fn outline(
        &self,
        gid: u16,
        builder: &mut dyn ttf_parser::OutlineBuilder,
    ) -> Option<f64> {
        match self {
            Program::Open(data) => {
                let face = ttf_parser::Face::parse(data, 0).ok()?;
                face.outline_glyph(ttf_parser::GlyphId(gid), builder)?;
                Some(f64::from(face.units_per_em()))
            }
            Program::Compact(data) => {
                ttf_parser::cff::Table::parse(data)?
                    .outline(ttf_parser::GlyphId(gid), builder)
                    .ok()?;
                Some(1000.0)
            }
            Program::Classic(font) => font.outline(gid, builder).map(|_| 1000.0),
            Program::Drawn => None,
        }
    }

    /// Advance of a glyph in thousandths of the font size.
    fn advance(&self, gid: u16) -> f64 {
        match self {
            Program::Open(data) => ttf_parser::Face::parse(data, 0)
                .ok()
                .and_then(|face| {
                    Some(
                        f64::from(face.glyph_hor_advance(ttf_parser::GlyphId(gid))?) * 1000.0
                            / f64::from(face.units_per_em()),
                    )
                })
                .unwrap_or(0.0),
            Program::Compact(data) => ttf_parser::cff::Table::parse(data)
                .and_then(|table| table.glyph_width(ttf_parser::GlyphId(gid)))
                .map(f64::from)
                .unwrap_or(0.0),
            Program::Classic(font) => font.advance(gid),
            Program::Drawn => 0.0,
        }
    }

    /// Ascent and descent in thousandths of the font size; the descent is negative.
    fn vertical(&self) -> (f64, f64) {
        match self {
            Program::Open(data) => match ttf_parser::Face::parse(data, 0) {
                Ok(face) => (
                    f64::from(face.ascender()) * 1000.0 / f64::from(face.units_per_em()),
                    f64::from(face.descender()) * 1000.0 / f64::from(face.units_per_em()),
                ),
                Err(_) => (750.0, -250.0),
            },
            Program::Compact(_) | Program::Drawn => (750.0, -250.0),
            Program::Classic(font) => font
                .vertical
                .map_or((750.0, -250.0), |(low, high)| (high, low)),
        }
    }

    /// The glyph a code selects in the font program's own encoding, and its name.
    fn encoded(&self, code: u8) -> Option<(u16, String)> {
        match self {
            Program::Open(_) | Program::Drawn => None,
            Program::Compact(data) => {
                let table = ttf_parser::cff::Table::parse(data)?;
                let gid = table.glyph_index(code).filter(|gid| gid.0 != 0)?;
                Some((gid.0, table.glyph_name(gid).unwrap_or("").to_string()))
            }
            Program::Classic(font) => {
                let name = font.encoding.get(&code)?;
                Some((font.glyph(name), name.clone()))
            }
        }
    }

    /// The first character each glyph stands for in the font's Unicode tables.
    fn characters(&self) -> HashMap<u16, char> {
        let mut found = HashMap::new();
        let Program::Open(data) = self else {
            return found;
        };
        let Ok(face) = ttf_parser::Face::parse(data, 0) else {
            return found;
        };
        let tables = face
            .tables()
            .cmap
            .into_iter()
            .flat_map(|cmap| cmap.subtables);
        for table in tables.filter(|table| table.is_unicode()) {
            table.codepoints(|code| {
                if let (Some(gid), Some(c)) = (table.glyph_index(code), char::from_u32(code)) {
                    found.entry(gid.0).or_insert(c);
                }
            });
        }
        found
    }

    /// Every glyph name with its glyph, and for every name the first character the font shows with it.
    fn names(&self) -> (HashMap<String, u16>, HashMap<String, String>) {
        let (mut glyphs, mut texts) = (HashMap::new(), HashMap::new());
        match self {
            Program::Open(data) => {
                let Ok(face) = ttf_parser::Face::parse(data, 0) else {
                    return (glyphs, texts);
                };
                for gid in 0..face.number_of_glyphs() {
                    if let Some(name) = face.glyph_name(ttf_parser::GlyphId(gid)) {
                        glyphs.insert(name.to_string(), gid);
                    }
                }
                for code in (32..65536u32).filter_map(char::from_u32) {
                    if let Some(name) = face
                        .glyph_index(code)
                        .filter(|gid| gid.0 != 0)
                        .and_then(|gid| face.glyph_name(gid))
                    {
                        texts
                            .entry(name.to_string())
                            .or_insert_with(|| code.to_string());
                    }
                }
            }
            Program::Classic(font) => {
                for (gid, name) in font.names.iter().enumerate() {
                    glyphs.insert(name.clone(), gid as u16);
                    if let Some(entry) = GLYPH_LIST.iter().find(|entry| entry.1 == name) {
                        texts
                            .entry(name.clone())
                            .or_insert_with(|| entry.0.to_string());
                    }
                }
            }
            Program::Compact(data) => {
                let Some(table) = ttf_parser::cff::Table::parse(data) else {
                    return (glyphs, texts);
                };
                for gid in 0..table.number_of_glyphs() {
                    if let Some(name) = table.glyph_name(ttf_parser::GlyphId(gid)) {
                        glyphs.insert(name.to_string(), gid);
                    }
                }
            }
            Program::Drawn => {}
        }
        (glyphs, texts)
    }
}

/// The metric-compatible Liberation font for a font the file does not carry.
fn substitute(family: &str, bold: bool, italic: bool) -> Outcome<Vec<u8>> {
    let style = match (bold, italic) {
        (false, false) => "Regular",
        (true, false) => "Bold",
        (false, true) => "Italic",
        (true, true) => "BoldItalic",
    };
    font_file(&format!(
        "Liberation{}-{style}.ttf",
        family.trim_start_matches("Liberation ").replace(' ', "")
    ))
    .ok_or(Error::Pdf(
        "Systemschrift für PDF fehlt. Installiere das Paket ttf-liberation.".into(),
    ))
}

/// An installed font file by its file name, searched in the usual font folders.
pub(crate) fn font_file(wanted: &str) -> Option<Vec<u8>> {
    let mut folders: Vec<std::path::PathBuf> =
        vec!["/usr/share/fonts".into(), "/usr/local/share/fonts".into()];
    if let Some(home) = std::env::var_os("HOME") {
        folders.push(std::path::Path::new(&home).join(".local/share/fonts"));
        folders.push(std::path::Path::new(&home).join(".fonts"));
    }
    let mut depth = 0;
    while !folders.is_empty() && depth < 5 {
        let mut deeper = Vec::new();
        for folder in &folders {
            for entry in std::fs::read_dir(folder).into_iter().flatten().flatten() {
                let path = entry.path();
                if path.file_name().is_some_and(|name| name == wanted) {
                    return std::fs::read(path).ok();
                }
                if path.is_dir() {
                    deeper.push(path);
                }
            }
        }
        folders = deeper;
        depth += 1;
    }
    None
}

pub struct Font {
    pub(crate) composite: bool,
    pub(crate) bold: bool,
    pub(crate) italic: bool,
    widths: HashMap<u32, f64>,
    default_width: Option<Value>,
    differences: HashMap<u32, String>,
    symbols: Option<(u16, HashMap<u32, u16>)>,
    mapping: HashMap<Vec<u8>, String>,
    encoding: String,
    /// None for the identity map of a composite font.
    gidmap: Option<Vec<u8>>,
    pub(crate) program: Program,
    glyph_names: HashMap<String, u16>,
    name_text: HashMap<String, String>,
    /// No base encoding is named: the font program's own encoding says what a code selects.
    builtin: bool,
    /// The characters of a standard symbol font that is not embedded, from code 0x20.
    own: Option<&'static str>,
    /// A Type 3 font: its glyph space in text space, its glyph procedures by name and their resources.
    pub(crate) drawn: Option<(Matrix, Rc<Dict>, Option<Rc<Dict>>)>,
    /// Glyph to character through the font's own tables, for a composite font without a full ToUnicode map.
    reverse: std::cell::OnceCell<HashMap<u16, char>>,
    ascent: f64,
    descent: f64,
}

pub(crate) struct Glyph {
    pub(crate) cid: u32,
    pub(crate) gid: u16,
    pub(crate) text: String,
    pub(crate) width: f64,
}

impl Font {
    pub(crate) fn new(document: &Document, attrs: &Rc<Dict>) -> Outcome<Font> {
        let get = |dict: &Dict, key: &str| dict.get(key).cloned().unwrap_or(Value::Null);
        let subtype = attrs.get("Subtype").and_then(Value::name).unwrap_or("");
        if !matches!(
            subtype,
            "Type0" | "Type1" | "MMType1" | "TrueType" | "Type3"
        ) {
            return unsupported(format!(
                "PDF-Schrifttyp noch nicht unterstützt: {}",
                if subtype.is_empty() { "None" } else { subtype }
            ));
        }
        let composite = subtype == "Type0";
        let mapping = unicode_map(document, attrs.get("ToUnicode"));
        let base = attrs
            .get("BaseFont")
            .and_then(Value::name)
            .unwrap_or("")
            .to_string();
        let lower = base.to_lowercase();
        let (bold, italic) = (
            lower.contains("bold"),
            lower.contains("italic") || lower.contains("oblique"),
        );
        let (mut widths, mut default_width, mut gidmap) = (HashMap::new(), None, None);
        let mut inner = attrs.clone();
        if composite {
            if attrs.get("Encoding").and_then(Value::name) != Some("Identity-H") {
                return unsupported("PDF-CID-Schrift benötigt derzeit Identity-H.");
            }
            let descendants = document.resolve(&get(attrs, "DescendantFonts"))?;
            let Some(descendant) = descendants.array().filter(|list| list.len() == 1) else {
                return bad("Ungültige PDF-CID-Schrift.");
            };
            let Value::Dict(descendant) = document.resolve(&descendant[0])? else {
                return bad("Ungültige PDF-CID-Schrift.");
            };
            inner = descendant;
            default_width = Some(inner.get("DW").cloned().unwrap_or(Value::Int(1000)));
            let entries = match inner.get("W") {
                None => Rc::new(Vec::new()),
                Some(value) => document
                    .resolve(value)?
                    .array()
                    .cloned()
                    .ok_or(Error::Pdf("Ungültige PDF-Schriftbreiten.".into()))?,
            };
            let mut pos = 0;
            let next = |pos: &mut usize| -> Outcome<Value> {
                *pos += 1;
                entries
                    .get(*pos - 1)
                    .cloned()
                    .ok_or(Error::Pdf("Ungültige PDF-Schriftbreiten.".into()))
            };
            while pos < entries.len() {
                let start = integer(&next(&mut pos)?, 0, 65535)?;
                let group = document.resolve(&next(&mut pos)?)?;
                if let Some(list) = group.array() {
                    let list = numbers(list, None)?;
                    if start as usize + list.len() > 65536 {
                        return bad("PDF-Schriftbreiten außerhalb des Bereichs.");
                    }
                    widths.extend(
                        list.iter()
                            .enumerate()
                            .map(|(i, width)| (start as u32 + i as u32, *width)),
                    );
                } else {
                    let end = integer(&group, start, 65535)?;
                    let width = numbers(&[next(&mut pos)?], None)?[0];
                    widths.extend((start..=end).map(|cid| (cid as u32, width)));
                }
            }
            match document.resolve(
                inner
                    .get("CIDToGIDMap")
                    .unwrap_or(&Value::Name("Identity".into())),
            )? {
                Value::Stream(stream) => gidmap = Some(document.decode(&stream)?),
                Value::Name(name) if &*name == "Identity" => {}
                _ => return unsupported("PDF-CID-Zuordnung noch nicht unterstützt."),
            }
        } else {
            let entries = match attrs.get("Widths") {
                None => Rc::new(Vec::new()),
                Some(value) => document
                    .resolve(value)?
                    .array()
                    .cloned()
                    .ok_or(Error::Pdf("Ungültige PDF-Schriftbreiten.".into()))?,
            };
            let list = numbers(&entries, None)?;
            let first = integer(attrs.get("FirstChar").unwrap_or(&Value::Int(0)), 0, 255)? as usize;
            if first + list.len() > 256 {
                return bad("PDF-Schriftbreiten außerhalb des Bereichs.");
            }
            widths.extend(
                list.iter()
                    .enumerate()
                    .map(|(i, width)| ((first + i) as u32, *width)),
            );
        }
        let descriptor = match inner.get("FontDescriptor") {
            None => Rc::new(Dict::new()),
            Some(value) => document
                .resolve(value)?
                .dict()
                .cloned()
                .ok_or(Error::Pdf("Ungültiger PDF-Schriftdeskriptor.".into()))?,
        };
        let truthy = |key: &str| {
            descriptor
                .get(key)
                .filter(|value| !matches!(value, Value::Null))
        };
        let file = truthy("FontFile2")
            .or_else(|| truthy("FontFile3"))
            .or_else(|| truthy("FontFile"));
        let mut symbols = None;
        let mut drawn = None;
        let program = if subtype == "Type3" {
            let matrix = match document.resolve(&get(attrs, "FontMatrix"))?.array() {
                Some(values) => Matrix::new(&numbers(values, Some(6))?),
                None => return bad("Ungültige PDF-Schriftmatrix."),
            };
            let Value::Dict(procedures) = document.resolve(&get(attrs, "CharProcs"))? else {
                return bad("PDF-Schrift ohne Zeichenprozeduren.");
            };
            let resources = match document.resolve(&get(attrs, "Resources"))? {
                Value::Dict(resources) => Some(resources),
                _ => None,
            };
            // Widths count in glyph space; everything else here counts thousandths of the font size.
            for width in widths.values_mut() {
                *width *= matrix.m11 * 1000.0;
            }
            drawn = Some((matrix, procedures, resources));
            Program::Drawn
        } else if let Some(file) = file {
            let Value::Stream(stream) = document.resolve(file)? else {
                return bad("PDF-Schriftdatei fehlt.");
            };
            let data = document.decode(&stream)?;
            if ttf_parser::Face::parse(&data, 0).is_ok() {
                if subtype == "TrueType" && !attrs.contains_key("Encoding") {
                    // A symbolic TrueType font without an encoding selects glyphs through its own cmap, not by character name.
                    symbols = ttf_parser::Face::parse(&data, 0).ok().and_then(|face| {
                        face.raw_face()
                            .table(ttf_parser::Tag::from_bytes(b"cmap"))
                            .and_then(symbol_cmap)
                    });
                }
                Program::Open(data)
            } else if ttf_parser::cff::Table::parse(&data).is_some() {
                Program::Compact(data)
            } else if let Some(font) = crate::type1::Font::parse(
                &data,
                match stream.attrs.get("Length1") {
                    Some(Value::Int(length)) if *length > 0 => Some(*length as usize),
                    _ => None,
                },
            ) {
                Program::Classic(font)
            } else {
                return unsupported("Eingebettetes PDF-Schriftformat wird noch nicht unterstützt.");
            }
        } else {
            let name = base.rsplit('+').next().unwrap_or("");
            if composite {
                return unsupported(format!(
                    "Nicht eingebettete PDF-CID-Schrift noch nicht verfügbar: {name}"
                ));
            }
            // A font the file does not carry is replaced by the metric-compatible Liberation family of the same
            // kind; the widths still come from the PDF, so the layout stays where the author put it.
            let flags = match descriptor.get("Flags") {
                Some(Value::Int(flags)) => *flags,
                _ => 0,
            };
            let name = name.to_lowercase();
            let has = |parts: &[&str]| parts.iter().any(|part| name.contains(part));
            let family = if flags & 1 != 0 || has(&["courier", "mono", "consol"]) {
                "Liberation Mono"
            } else if flags & 2 != 0
                || has(&[
                    "times", "serif", "georgia", "garamond", "cambria", "palatino",
                ]) && !name.contains("sans")
            {
                "Liberation Serif"
            } else {
                "Liberation Sans"
            };
            Program::Open(substitute(family, bold, italic)?)
        };
        let (own_ascent, own_descent) = program.vertical();
        let metric = |key: &str, own: f64| -> Outcome<f64> {
            match descriptor.get(key) {
                None => Ok(own),
                Some(value) => Ok(numbers(std::slice::from_ref(value), None)?[0]),
            }
        };
        let (ascent, descent) = (
            metric("Ascent", own_ascent)?,
            metric("Descent", own_descent)?,
        );
        let mut differences = HashMap::new();
        let mut builtin = !attrs.contains_key("Encoding");
        let mut encoding = document.resolve(
            attrs
                .get("Encoding")
                .unwrap_or(&Value::Name("StandardEncoding".into())),
        )?;
        if let Value::Dict(details) = &encoding {
            let listed = match details.get("Differences") {
                None => Rc::new(Vec::new()),
                Some(value) => document
                    .resolve(value)?
                    .array()
                    .cloned()
                    .ok_or(Error::Pdf("Ungültige PDF-Schriftkodierung.".into()))?,
            };
            let mut cursor = 0;
            for value in listed.iter() {
                match value {
                    Value::Int(_) => cursor = integer(value, 0, 255)?,
                    Value::Name(name) => {
                        differences.insert(
                            integer(&Value::Int(cursor), 0, 255)? as u32,
                            name.to_string(),
                        );
                        cursor += 1;
                    }
                    _ => return bad("Ungültige PDF-Zeichenkodierung."),
                }
            }
            builtin = !details.contains_key("BaseEncoding");
            encoding = details
                .get("BaseEncoding")
                .cloned()
                .unwrap_or(Value::Name("StandardEncoding".into()));
        }
        let encoding = encoding.name().unwrap_or("").to_string();
        if !composite
            && !matches!(
                encoding.as_str(),
                "WinAnsiEncoding" | "MacRomanEncoding" | "StandardEncoding"
            )
        {
            return unsupported(format!(
                "PDF-Schriftkodierung noch nicht unterstützt: {encoding}"
            ));
        }
        let (glyph_names, name_text) = if differences.is_empty() && !builtin {
            (HashMap::new(), HashMap::new())
        } else {
            program.names()
        };
        Ok(Font {
            bold,
            italic,
            composite,
            widths,
            default_width,
            differences,
            symbols,
            mapping,
            encoding,
            gidmap,
            program,
            glyph_names,
            name_text,
            builtin,
            own: match (file.is_none() && builtin, base.rsplit('+').next()) {
                (true, Some("Symbol")) => Some(SYMBOL),
                (true, Some("ZapfDingbats")) => Some(DINGBATS),
                _ => None,
            },
            drawn,
            reverse: std::cell::OnceCell::new(),
            ascent,
            descent,
        })
    }

    /// The glyph and the text of a glyph name. The text is the ToUnicode entry if there is one, else
    /// what the font or the glyph list say; the glyph is found by its name, else by its character.
    fn named(&self, name: &str, text: Option<String>) -> (u16, Option<String>) {
        let text = text
            .or_else(|| self.name_text.get(name).cloned())
            .unwrap_or_else(|| glyph_text(name));
        let found = self.glyph_names.get(name).copied();
        (
            found.unwrap_or_else(|| self.program.glyph(&text)),
            Some(text),
        )
    }

    /// The procedure that draws a character of a Type 3 font.
    pub(crate) fn procedure(&self, document: &Document, cid: u32) -> Outcome<Option<Rc<Stream>>> {
        let (Some((_, procedures, _)), Some(name)) = (&self.drawn, self.differences.get(&cid))
        else {
            return Ok(None);
        };
        match procedures.get(name) {
            Some(value) => match document.resolve(value)? {
                Value::Stream(stream) => Ok(Some(stream)),
                _ => Ok(None),
            },
            None => Ok(None),
        }
    }

    pub(crate) fn glyphs(&self, data: &[u8]) -> Outcome<Vec<Glyph>> {
        let size = if self.composite { 2 } else { 1 };
        if !data.len().is_multiple_of(size) {
            return bad("Ungültige PDF-Textzeichenfolge.");
        }
        let mut result = Vec::with_capacity(data.len() / size);
        for code in data.chunks(size) {
            let cid = code
                .iter()
                .fold(0u32, |sum, byte| sum << 8 | u32::from(*byte));
            let mut text = self.mapping.get(code).cloned();
            let gid;
            if self.composite {
                gid = match &self.gidmap {
                    None => cid as u16,
                    Some(map) => map
                        .get(cid as usize * 2..cid as usize * 2 + 2)
                        .map(|pair| u16::from_be_bytes([pair[0], pair[1]]))
                        .unwrap_or(0),
                };
                if text.is_none() {
                    let reverse = self.reverse.get_or_init(|| self.program.characters());
                    text = reverse.get(&gid).map(char::to_string);
                }
            } else if let Some(name) = self.differences.get(&cid) {
                (gid, text) = self.named(name, text);
            } else if let Some(symbol) = self.symbols.as_ref().and_then(|(platform, codes)| {
                let tries: &[u32] = if *platform == 3 {
                    &[0, 0xF000, 0xF100, 0xF200]
                } else {
                    &[0]
                };
                tries
                    .iter()
                    .find_map(|offset| codes.get(&(offset + cid)).copied())
            }) {
                gid = symbol;
                if text.is_none() && (32..=126).contains(&cid) {
                    text = char::from_u32(cid).map(String::from);
                }
            } else if let Some((found, name)) = self
                .builtin
                .then(|| self.program.encoded(cid as u8))
                .flatten()
            {
                // The font program's own encoding names the glyph.
                gid = found;
                if text.is_none() {
                    text = Some(glyph_text(&name));
                }
            } else {
                let visible = match self.encoding.as_str() {
                    _ if self.own.is_some() => match cid {
                        32..=255 => self.own.and_then(|own| own.chars().nth(cid as usize - 32)),
                        _ => None,
                    },
                    "StandardEncoding" => match cid {
                        39 => Some('’'),
                        96 => Some('‘'),
                        32..=126 => char::from_u32(cid),
                        0xA1..=0xFB => STANDARD.chars().nth(cid as usize - 0xA1),
                        _ => None,
                    },
                    // The codes Windows leaves unused show a bullet (PDF Reference, appendix D).
                    "WinAnsiEncoding" => match cid {
                        0x80..=0x9f => WINDOWS.chars().nth(cid as usize - 0x80),
                        other => char::from_u32(other),
                    }
                    .map(|found| if found == '\0' { '•' } else { found }),
                    _ => match cid {
                        0x80..=0xff => MACINTOSH.chars().nth(cid as usize - 0x80),
                        other => char::from_u32(other),
                    },
                }
                .filter(|found| *found != '\0')
                .map(String::from);
                // A code the encoding leaves empty selects no glyph and no text.
                gid = visible.as_ref().map_or(0, |v| self.program.glyph(v));
                if text.is_none() {
                    text = Some(visible.unwrap_or_default());
                }
            }
            // A code nothing gives a character for reads as U+FFFD; a glyph the font lacks is drawn as
            // its `.notdef`.
            let text = text.unwrap_or_else(|| "\u{FFFD}".to_string());
            let width = match self.widths.get(&cid) {
                Some(width) => *width,
                None => match &self.default_width {
                    Some(width) => numbers(std::slice::from_ref(width), None)?[0],
                    None => self.program.advance(gid),
                },
            };
            result.push(Glyph {
                cid,
                gid,
                text,
                width,
            });
        }
        Ok(result)
    }
}

/// The page's map from PDF units to page pixels, its visible box in PDF units and its size in pixels.
pub(crate) fn geometry(document: &Document, attrs: &Dict) -> Outcome<(Matrix, Rect, f64, f64)> {
    let rotation = match attrs.get("Rotate") {
        None | Some(Value::Null) => 0,
        Some(Value::Int(turn)) if turn % 90 == 0 => turn.rem_euclid(360),
        Some(value)
            if !value.number().is_some_and(|n| n != 0.0)
                && !matches!(value, Value::Real(_) | Value::Int(_)) =>
        {
            0
        }
        Some(Value::Real(turn)) if *turn == 0.0 => 0,
        _ => return bad("Ungültige PDF-Seitendrehung."),
    };
    let unit = match attrs.get("UserUnit") {
        None => 1.0,
        Some(value) => numbers(&[document.resolve(value)?], None)?[0],
    };
    if !(unit > 0.0 && unit <= 75000.0) {
        return bad("Ungültige PDF-Seiteneinheit.");
    }
    let media = rectangle(attrs.get("MediaBox").unwrap_or(&Value::Null))?;
    let crop = match attrs.get("CropBox") {
        Some(value)
            if value.array().is_some_and(|a| !a.is_empty())
                || !matches!(value, Value::Null | Value::Array(_)) =>
        {
            rectangle(value)?
        }
        _ => media,
    };
    let area = media.intersected(crop);
    if area.w <= 0.0 || area.h <= 0.0 {
        return bad("Leerer PDF-Seitenausschnitt.");
    }
    let (x, y, w, h) = (area.x, area.y, area.w, area.h);
    let turned = match rotation {
        90 => Matrix::new(&[0.0, 1.0, 1.0, 0.0, -y, -x]),
        180 => Matrix::new(&[-1.0, 0.0, 0.0, 1.0, x + w, -y]),
        270 => Matrix::new(&[0.0, -1.0, -1.0, 0.0, y + h, x + w]),
        _ => Matrix::new(&[1.0, 0.0, 0.0, -1.0, -x, y + h]),
    };
    let transform = turned.then(Matrix::new(&[unit, 0.0, 0.0, unit, 0.0, 0.0]));
    let (width, height) = if rotation % 180 != 0 {
        (h * unit, w * unit)
    } else {
        (w * unit, h * unit)
    };
    Ok((transform, area, width, height))
}

/// A word: left, top, right, bottom in page pixels, its text and its line.
#[derive(Debug, Clone, PartialEq)]
pub struct Word {
    pub left: f64,
    pub top: f64,
    pub right: f64,
    pub bottom: f64,
    pub text: String,
    pub line: usize,
}

/// The words as text: one line per line of the page, its words separated by a space.
pub fn text(words: &[Word]) -> String {
    let mut lines: Vec<(usize, Vec<&str>)> = Vec::new();
    for word in words {
        match lines.iter_mut().find(|line| line.0 == word.line) {
            Some(line) => line.1.push(&word.text),
            None => lines.push((word.line, vec![&word.text])),
        }
    }
    lines
        .iter()
        .map(|line| line.1.join(" "))
        .collect::<Vec<_>>()
        .join("\n")
}

struct Character {
    letter: String,
    angle: f64,
    area: Rect,
    /// The height of the line the glyph is written on.
    base: f64,
}

/// One text-showing operation: its text, its box in the page turned upright by `angle` (top-left origin at the
/// MediaBox top), the size the reader sees, the fill colour and the font's style.
#[derive(Debug, Clone)]
pub struct Span {
    pub text: String,
    pub rect: Rect,
    pub size: f64,
    pub colour: u32,
    pub bold: bool,
    pub italic: bool,
    pub angle: f64,
}

#[derive(Clone)]
struct State {
    /// Only tracked while spans are collected.
    fill: [f64; 3],
    fill_space: Option<crate::render::Space>,
    ctm: Matrix,
    font: Option<Rc<Font>>,
    size: f64,
    charspace: f64,
    wordspace: f64,
    scale: f64,
    leading: f64,
    rise: f64,
    // Printed layers include invisible OCR text. Widget appearances only count painted text.
    painted: Option<bool>,
}

impl State {
    fn start(collecting: bool) -> Self {
        State {
            fill: [0.0; 3],
            fill_space: collecting.then_some(crate::render::Space::Gray),
            ctm: Matrix::IDENTITY,
            font: None,
            size: 0.0,
            charspace: 0.0,
            wordspace: 0.0,
            scale: 1.0,
            leading: 0.0,
            rise: 0.0,
            painted: None,
        }
    }
}

pub(crate) const MAX_CHARACTERS: usize = 500_000;

pub struct Page<'d> {
    document: &'d Document,
    pub(crate) index: usize,
    pub width: f64,
    pub height: f64,
    pub(crate) area: Rect,
    pub(crate) transform: Matrix,
    hidden_layers: Vec<Rc<Dict>>,
    pub(crate) hidden: usize,
    fonts: RefCell<HashMap<usize, Rc<Font>>>,
    characters: Vec<Character>,
    operations: usize,
    character_units: usize,
    /// Collected only by `Page::spans`.
    collecting: bool,
    spans: Vec<Span>,
    images: usize,
    /// The summed area of the boxes around the images, in page pixels.
    image_area: f64,
}

const KNOWN: &[&str] = &[
    "b", "b*", "B", "B*", "BX", "c", "cs", "CS", "d", "EX", "f", "f*", "F", "g", "G", "gs", "h",
    "i", "j", "J", "k", "K", "l", "m", "M", "MP", "DP", "n", "re", "rg", "RG", "ri", "s", "S",
    "sc", "SC", "scn", "SCN", "sh", "v", "w", "W", "W*", "y", "BI", "d0", "d1",
];

/// The inline image whose `ID` operator has just been read: its attributes under their long names
/// and its data, which end before `EI`.
pub(crate) fn inline_image(syntax: &mut Syntax, pairs: &[Value]) -> Outcome<Stream> {
    let mut attrs = Dict::new();
    for pair in pairs.chunks(2) {
        let [Value::Name(key), value] = pair else {
            return bad("Ungültiges eingebettetes PDF-Bild.");
        };
        let key = match &**key {
            "BPC" => "BitsPerComponent",
            "CS" => "ColorSpace",
            "D" => "Decode",
            "DP" => "DecodeParms",
            "F" => "Filter",
            "H" => "Height",
            "IM" => "ImageMask",
            "I" => "Interpolate",
            "L" => "Length",
            "W" => "Width",
            other => other,
        };
        attrs.insert(key.to_string(), value.clone());
    }
    let data = syntax.data;
    let blank = |at: usize| data.get(at).is_none_or(|b| b" \t\r\n\x0c\0".contains(b));
    // One white-space character follows `ID`.
    let start = match data.get(syntax.pos..) {
        Some([b'\r', b'\n', ..]) => syntax.pos + 2,
        _ => (syntax.pos + 1).min(data.len()),
    };
    let ends = |at: usize| data.get(at..at + 2) == Some(b"EI") && blank(at + 2);
    let whole = |key: &str| match attrs.get(key) {
        Some(Value::Int(value)) if *value >= 0 => Some(*value as usize),
        _ => None,
    };
    // Unfiltered data has the length its size says; anything else ends where `EI` stands alone.
    let samples = match attrs.get("ColorSpace").and_then(Value::name) {
        _ if matches!(attrs.get("ImageMask"), Some(Value::Bool(true))) => Some(1),
        Some("DeviceGray" | "G") => Some(1),
        Some("DeviceRGB" | "RGB") => Some(3),
        Some("DeviceCMYK" | "CMYK") => Some(4),
        _ => None,
    };
    let bits = match attrs.get("ImageMask") {
        Some(Value::Bool(true)) => Some(1),
        _ => whole("BitsPerComponent"),
    };
    let plain = match (whole("Width"), whole("Height"), bits, samples) {
        (Some(width), Some(height), Some(bits), Some(samples)) if !attrs.contains_key("Filter") => {
            width
                .checked_mul(bits * samples)
                .and_then(|row| row.div_ceil(8).checked_mul(height))
        }
        _ => None,
    };
    let length = whole("Length").or(plain).filter(|length| {
        let mut end = start.saturating_add(*length);
        while end < data.len() && blank(end) {
            end += 1;
        }
        ends(end)
    });
    let end = match length {
        Some(length) => start + length,
        None => (start..data.len())
            .find(|at| blank(at - 1) && ends(*at))
            .ok_or(Error::Pdf("Eingebettetes PDF-Bild ohne Ende.".into()))?,
    };
    let after = (end..data.len()).find(|at| ends(*at)).unwrap_or(end) + 2;
    syntax.pos = after.min(data.len());
    Ok(Stream {
        attrs,
        raw: data[start..end].to_vec(),
    })
}

impl<'d> Page<'d> {
    /// The page's geometry and layer visibility, before any content is read.
    pub(crate) fn prepare(document: &'d Document, index: usize) -> Outcome<Page<'d>> {
        let Some(attrs) = document.pages.get(index) else {
            return bad("Ungültige PDF-Ganzzahl oder überschrittenes Limit.");
        };
        let (transform, area, width, height) = geometry(document, attrs)?;
        let mut page = Page {
            document,
            index,
            width,
            height,
            area,
            transform,
            hidden_layers: Vec::new(),
            hidden: 0,
            fonts: RefCell::new(HashMap::new()),
            characters: Vec::new(),
            operations: 0,
            character_units: 0,
            collecting: false,
            spans: Vec::new(),
            images: 0,
            image_area: 0.0,
        };
        page.hidden_layers = page.layers()?;
        Ok(page)
    }

    /// Reads the page's text. Drawing is not checked here.
    pub fn words(document: &'d Document, index: usize) -> Outcome<(f64, f64, Vec<Word>)> {
        let (width, height, words, _) = Page::words_and_images(document, index)?;
        Ok((width, height, words))
    }

    /// The same, and the summed area of the upright boxes around the page's images, in the units of
    /// its width and height.
    pub fn words_and_images(
        document: &'d Document,
        index: usize,
    ) -> Outcome<(f64, f64, Vec<Word>, f64)> {
        let mut page = Page::prepare(document, index)?;
        let attrs = &document.pages[index];
        let (width, height) = (page.width, page.height);
        let resources = match document.resolve(attrs.get("Resources").unwrap_or(&Value::Null))? {
            Value::Dict(resources) => resources,
            _ => Rc::new(Dict::new()),
        };
        let content = document.contents(index)?;
        page.interpret(
            &content,
            &resources,
            &mut Vec::new(),
            0,
            State::start(page.collecting),
        )?;
        let words = page.build()?;
        Ok((width, height, words, page.image_area))
    }

    /// One normal widget appearance. Reuse fonts and the operation and character budgets
    /// across the page's widgets, but never let a broken stream affect the next widget.
    pub(crate) fn appearance(
        &mut self,
        stream: &Rc<Stream>,
        resources: &Rc<Dict>,
    ) -> Outcome<String> {
        self.characters.clear();
        self.hidden = 0;
        let mut state = State::start(false);
        state.painted = Some(true);
        self.form(stream, resources, &mut Vec::new(), 0, &state)?;
        // These words are already in line order. Field values occupy a single output line.
        let words = self.build()?;
        Ok(words
            .iter()
            .map(|w| w.text.as_str())
            .collect::<Vec<_>>()
            .join(" "))
    }

    /// The page's text-showing operations with their style, and how many images it draws.
    pub fn spans(document: &'d Document, index: usize) -> Outcome<(Vec<Span>, usize)> {
        let mut page = Page::prepare(document, index)?;
        page.collecting = true;
        let attrs = &document.pages[index];
        let resources = match document.resolve(attrs.get("Resources").unwrap_or(&Value::Null))? {
            Value::Dict(resources) => resources,
            _ => Rc::new(Dict::new()),
        };
        let content = document.contents(index)?;
        page.interpret(
            &content,
            &resources,
            &mut Vec::new(),
            0,
            State::start(page.collecting),
        )?;
        Ok((page.spans, page.images))
    }

    /// The top of the MediaBox, which the upright span boxes count from.
    fn media_top(&self) -> Outcome<f64> {
        let corners = self.document.resolve(
            self.document.pages[self.index]
                .get("MediaBox")
                .unwrap_or(&Value::Null),
        )?;
        Ok(corners
            .array()
            .and_then(|c| numbers(c, Some(4)).ok())
            .map_or(self.area.bottom(), |c| c[3]))
    }

    /// Layer groups that the document's default configuration switches off.
    fn layers(&self) -> Outcome<Vec<Rc<Dict>>> {
        let resolve = |value: Option<&Value>| self.document.resolve(value.unwrap_or(&Value::Null));
        let properties = resolve(self.document.catalog.get("OCProperties"))?;
        if matches!(properties, Value::Null) {
            return Ok(Vec::new());
        }
        let invalid = || Error::Pdf("Ungültige PDF-Ebenen.".into());
        let properties = properties.dict().ok_or_else(invalid)?;
        let config = match properties.get("D") {
            None => Rc::new(Dict::new()),
            Some(value) => resolve(Some(value))?.dict().cloned().ok_or_else(invalid)?,
        };
        let listed = |holder: &Dict, key: &str| -> Outcome<Vec<Value>> {
            let entries = match holder.get(key) {
                None => return Ok(Vec::new()),
                Some(value) => resolve(Some(value))?,
            };
            let entries = match &entries {
                Value::Array(entries) if entries.len() <= 10000 => entries.clone(),
                Value::Null => return Ok(Vec::new()),
                _ => return Err(invalid()),
            };
            entries
                .iter()
                .map(|entry| self.document.resolve(entry))
                .collect()
        };
        let groups = match properties.get("OCGs") {
            None => Vec::new(),
            Some(_) => listed(properties, "OCGs").map_err(|_| invalid())?,
        };
        let mut off = listed(&config, "OFF")?;
        if config.get("BaseState").and_then(Value::name) == Some("OFF") {
            let on = listed(&config, "ON")?;
            let same = |a: &Value, b: &Value| matches!((a, b), (Value::Dict(a), Value::Dict(b)) if Rc::ptr_eq(a, b));
            off = groups
                .into_iter()
                .filter(|group| !on.iter().any(|shown| same(group, shown)))
                .collect();
        }
        Ok(off
            .iter()
            .filter_map(|group| group.dict().cloned())
            .collect())
    }

    /// Whether content tagged with this layer group or membership dictionary is shown.
    pub(crate) fn visible(&self, reference: Option<&Value>) -> Outcome<bool> {
        let value = self.document.resolve(reference.unwrap_or(&Value::Null))?;
        let dict = match &value {
            Value::Null => return Ok(true),
            Value::Dict(dict) => dict,
            _ => return bad("Ungültige PDF-Ebenenzuordnung."),
        };
        let off = |group: &Rc<Dict>| {
            self.hidden_layers
                .iter()
                .any(|hidden| Rc::ptr_eq(hidden, group))
        };
        if dict.get("Type").and_then(Value::name) != Some("OCMD") {
            return Ok(!off(dict));
        }
        if dict.contains_key("VE") {
            return unsupported("PDF-Ebenenausdruck noch nicht unterstützt.");
        }
        let members = match dict.get("OCGs") {
            None => Vec::new(),
            Some(value) => match self.document.resolve(value)? {
                Value::Array(members) => members.iter().take(10000).cloned().collect(),
                other => vec![other],
            },
        };
        let mut states = Vec::new();
        for member in members {
            match self.document.resolve(&member)? {
                Value::Null => {}
                Value::Dict(group) => states.push(!off(&group)),
                _ => states.push(true),
            }
        }
        if states.is_empty() {
            return Ok(true);
        }
        Ok(match dict.get("P").and_then(Value::name) {
            Some("AllOn") => states.iter().all(|s| *s),
            Some("AnyOff") => !states.iter().all(|s| *s),
            Some("AllOff") => !states.iter().any(|s| *s),
            _ => states.iter().any(|s| *s),
        })
    }

    pub(crate) fn resource(&self, resources: &Dict, category: &str, name: &str) -> Outcome<Value> {
        let missing = || Error::Pdf(format!("PDF-Ressource fehlt: {name}"));
        let dictionary = match resources.get(category) {
            None => return Err(missing()),
            Some(value) => self.document.resolve(value)?,
        };
        let entry = dictionary
            .dict()
            .and_then(|dictionary| dictionary.get(name))
            .ok_or_else(missing)?;
        self.document.resolve(entry)
    }

    pub(crate) fn font(&self, resources: &Dict, name: &str) -> Outcome<Rc<Font>> {
        let Value::Dict(attrs) = self.resource(resources, "Font", name)? else {
            return bad("PDF-Schrift fehlt.");
        };
        let key = Rc::as_ptr(&attrs) as usize;
        if let Some(font) = self.fonts.borrow().get(&key) {
            return Ok(font.clone());
        }
        if self.fonts.borrow().len() >= 64 {
            return bad("Zu viele PDF-Schriften auf einer Seite.");
        }
        let font = Rc::new(Font::new(self.document, &attrs)?);
        self.fonts.borrow_mut().insert(key, font.clone());
        Ok(font)
    }

    fn show(
        &mut self,
        data: &[u8],
        state: &State,
        matrix: &mut Matrix,
        in_text: bool,
    ) -> Outcome<()> {
        let Some(font) = state.font.clone().filter(|_| in_text && state.size > 0.0) else {
            return bad("PDF-Text ohne Schrift oder Textobjekt.");
        };
        let normal = Matrix::new(&[1.0, 0.0, 0.0, -1.0, -self.area.x, self.area.bottom()]);
        let to_normal = self.transform.inverted().then(normal);
        let painter = state.ctm.then(self.transform);
        let baseline = matrix.then(painter).then(to_normal);
        let angle = rounded(
            (baseline.m12 * state.scale)
                .atan2(baseline.m11 * state.scale)
                .to_degrees(),
            6,
        );
        let straight = Matrix::rotation(-angle);
        let to_layout = if self.collecting {
            self.transform
                .inverted()
                .then(Matrix::new(&[1.0, 0.0, 0.0, -1.0, 0.0, self.media_top()?]))
                .then(straight)
        } else {
            Matrix::IDENTITY
        };
        let (mut layout, mut letters): (Option<Rect>, String) = (None, String::new());
        for glyph in font.glyphs(data)? {
            let advance = (glyph.width / 1000.0 * state.size
                + state.charspace
                + if glyph.cid == 32 && !font.composite {
                    state.wordspace
                } else {
                    0.0
                })
                * state.scale;
            let text_transform = Matrix::new(&[
                state.size / 1000.0 * state.scale,
                0.0,
                0.0,
                -state.size / 1000.0,
                0.0,
                state.rise,
            ])
            .then(*matrix);
            let glyph_transform = text_transform.then(painter);
            let rect = Rect {
                x: 0.0,
                y: -font.ascent,
                w: glyph.width.max(1.0),
                h: font.ascent - font.descent,
            };
            self.character_units += glyph.text.chars().count();
            if self.character_units > MAX_CHARACTERS {
                return bad("Zu viele PDF-Textzeichen auf einer Seite.");
            }
            if self.collecting {
                let placed = glyph_transform.then(to_layout).map_rect(rect);
                layout = Some(layout.map_or(placed, |sum| sum.united(placed)));
                if self.hidden == 0 {
                    letters.push_str(&glyph.text);
                }
            }
            if self.hidden == 0 && state.painted != Some(false) {
                let upright = glyph_transform.then(to_normal).then(straight);
                let mut area = upright.map_rect(rect);
                // A slanted glyph leans over its neighbours; along the line it is only as wide as its
                // advance, which is what tells words apart.
                if upright.m21.abs() > 0.01 * upright.m22.abs() {
                    let (start, end) = (upright.map(0.0, 0.0).0, upright.map(rect.w, 0.0).0);
                    (area.x, area.w) = (start.min(end), (end - start).abs());
                }
                self.characters.push(Character {
                    letter: glyph.text,
                    angle,
                    area,
                    base: upright.map(0.0, 0.0).1,
                });
            }
            *matrix = Matrix::new(&[1.0, 0.0, 0.0, 1.0, advance, 0.0]).then(*matrix);
        }
        if let (Some(rect), false) = (layout, letters.is_empty()) {
            let [r, g, b] = state
                .fill
                .map(|v| (v.clamp(0.0, 1.0) * 255.0).round() as u32);
            self.spans.push(Span {
                text: letters,
                rect,
                size: state.size * baseline.m21.hypot(baseline.m22),
                colour: r << 16 | g << 8 | b,
                bold: font.bold,
                italic: font.italic,
                angle,
            });
        }
        Ok(())
    }

    /// The fill colour after a colour operator, None where it cannot be worked out.
    fn colour(
        &self,
        operator: &str,
        a: &[Value],
        state: &State,
        resources: &Dict,
    ) -> Option<(Option<crate::render::Space>, [f64; 3])> {
        use crate::render::Space;
        let given = |space: Space| {
            let colour = space.rgb(self.document, &numbers(a, None).ok()?).ok()?;
            Some((Some(space), colour))
        };
        match operator {
            "g" => given(Space::Gray),
            "rg" => given(Space::Rgb),
            "k" => given(Space::Cmyk),
            "cs" => {
                let name = a.first()?.name()?;
                if name == "Pattern" {
                    return Some((None, [0.0; 3]));
                }
                let definition = match name {
                    "DeviceGray" | "DeviceRGB" | "DeviceCMYK" => a[0].clone(),
                    other => self.resource(resources, "ColorSpace", other).ok()?,
                };
                let space = Space::parse(self.document, &definition, resources, 0).ok()?;
                let colour = space.rgb(self.document, &space.initial()).ok()?;
                Some((Some(space), colour))
            }
            _ => match &state.fill_space {
                Some(space) => {
                    let values = numbers(a, Some(space.components())).ok()?;
                    Some((Some(space.clone()), space.rgb(self.document, &values).ok()?))
                }
                None => None,
            },
        }
    }

    /// Counts an image, which fills the unit square of the current matrix.
    fn image(&mut self, state: &State) {
        self.images += 1;
        let seen = state.ctm.then(self.transform).map_rect(Rect {
            x: 0.0,
            y: 0.0,
            w: 1.0,
            h: 1.0,
        });
        self.image_area += seen.w * seen.h;
    }

    fn form(
        &mut self,
        stream: &Rc<Stream>,
        resources: &Rc<Dict>,
        forms: &mut Vec<usize>,
        depth: usize,
        state: &State,
    ) -> Outcome<()> {
        let identity = Rc::as_ptr(stream) as usize;
        if forms.contains(&identity) {
            return bad("Zyklische PDF-Form.");
        }
        let corners = match stream.attrs.get("BBox") {
            Some(value) => self.document.resolve(value)?.array().cloned(),
            None => None,
        };
        let Some(corners) = corners else {
            return bad("Ungültiges PDF-Rechteck.");
        };
        let corners = numbers(&corners, Some(4))?;
        if corners[0] == corners[2] || corners[1] == corners[3] {
            return Ok(()); // a form without area shows nothing
        }
        let matrix = match stream.attrs.get("Matrix") {
            None => Matrix::IDENTITY,
            Some(value) => match self.document.resolve(value)?.array() {
                Some(values) => Matrix::new(&numbers(values, Some(6))?),
                None => return bad("Ungültige PDF-Grafikoperanden."),
            },
        };
        let own = match stream.attrs.get("Resources") {
            None => resources.clone(),
            Some(value) => match self.document.resolve(value)? {
                Value::Dict(own) => own,
                _ => Rc::new(Dict::new()),
            },
        };
        let mut inner = state.clone();
        inner.ctm = matrix.then(state.ctm);
        let data = self.document.decode(stream)?;
        forms.push(identity);
        let result = self.interpret(&data, &own, forms, depth + 1, inner);
        forms.pop();
        result
    }

    fn interpret(
        &mut self,
        data: &[u8],
        resources: &Rc<Dict>,
        forms: &mut Vec<usize>,
        depth: usize,
        mut state: State,
    ) -> Outcome<()> {
        if depth > 32 {
            return bad("PDF-Formen zu tief verschachtelt.");
        }
        let mut syntax = Syntax::new(data, 0);
        let (mut operands, mut stack): (Vec<Value>, Vec<State>) = (Vec::new(), Vec::new());
        // Marked spans: whether the span is hidden, its replacement text and where its characters begin.
        let mut marks: Vec<(bool, Option<String>, usize)> = Vec::new();
        let (mut in_text, mut matrix, mut line) = (false, Matrix::IDENTITY, Matrix::IDENTITY);
        loop {
            syntax.skip();
            if syntax.pos == data.len() {
                break;
            }
            let value = syntax.value()?;
            let Value::Operator(operator) = &value else {
                operands.push(value);
                if operands.len() > 100_000 {
                    return bad("Zu viele PDF-Operanden.");
                }
                continue;
            };
            let a = std::mem::take(&mut operands);
            self.operations += 1;
            if self.operations > 1_000_000 {
                return bad("PDF-Grafikbudget überschritten.");
            }
            match &**operator {
                "q" => {
                    numbers(&a, Some(0))?;
                    stack.push(state.clone());
                    if stack.len() > 64 {
                        return bad("PDF-Grafikstack zu tief.");
                    }
                }
                "Q" => {
                    numbers(&a, Some(0))?;
                    let Some(saved) = stack.pop() else {
                        return bad("PDF-Grafikstack ist leer.");
                    };
                    state = saved;
                }
                "cm" => state.ctm = Matrix::new(&numbers(&a, Some(6))?).then(state.ctm),
                "BT" => {
                    numbers(&a, Some(0))?;
                    if in_text {
                        return bad("Verschachteltes PDF-Textobjekt.");
                    }
                    (in_text, matrix, line) = (true, Matrix::IDENTITY, Matrix::IDENTITY);
                }
                "ET" => {
                    numbers(&a, Some(0))?;
                    if !in_text {
                        return bad("PDF-Textende ohne Beginn.");
                    }
                    in_text = false;
                }
                "Tf" => {
                    let (Some(Value::Name(name)), 2) = (a.first(), a.len()) else {
                        return bad("Ungültige PDF-Schriftauswahl.");
                    };
                    state.size = numbers(&a[1..], None)?[0];
                    state.font = Some(self.font(resources, name)?);
                }
                "Tc" | "Tw" | "Tz" | "TL" | "Ts" => {
                    let value = numbers(&a, Some(1))?[0];
                    match &**operator {
                        "Tc" => state.charspace = value,
                        "Tw" => state.wordspace = value,
                        "Tz" => state.scale = value / 100.0,
                        "TL" => state.leading = value,
                        _ => state.rise = value,
                    }
                }
                "Tr" => {
                    if a.len() != 1 {
                        return bad("Ungültiger PDF-Textmodus.");
                    }
                    let mode = integer(&a[0], 0, 7)?;
                    if let Some(painted) = &mut state.painted {
                        *painted = mode != 3;
                    }
                    if mode >= 4 {
                        return unsupported("PDF-Text-Clipping noch nicht unterstützt.");
                    }
                }
                "Tm" => {
                    matrix = Matrix::new(&numbers(&a, Some(6))?);
                    line = matrix;
                }
                "Td" | "TD" => {
                    let move_by = numbers(&a, Some(2))?;
                    if &**operator == "TD" {
                        state.leading = -move_by[1];
                    }
                    line = Matrix::new(&[1.0, 0.0, 0.0, 1.0, move_by[0], move_by[1]]).then(line);
                    matrix = line;
                }
                "T*" => {
                    numbers(&a, Some(0))?;
                    line = Matrix::new(&[1.0, 0.0, 0.0, 1.0, 0.0, -state.leading]).then(line);
                    matrix = line;
                }
                "Tj" | "TJ" | "'" | "\"" => {
                    let mut a = a;
                    if &**operator == "'" || &**operator == "\"" {
                        if &**operator == "\"" {
                            if a.len() != 3 {
                                return bad("Ungültiger PDF-Textoperator.");
                            }
                            let spacing = numbers(&a[..2], None)?;
                            (state.wordspace, state.charspace) = (spacing[0], spacing[1]);
                            a.drain(..2);
                        }
                        line = Matrix::new(&[1.0, 0.0, 0.0, 1.0, 0.0, -state.leading]).then(line);
                        matrix = line;
                    }
                    if a.len() != 1 {
                        return bad("Ungültiger PDF-Textoperator.");
                    }
                    let spaced = &**operator == "TJ";
                    let chunks: Vec<Value> = match &a[0] {
                        Value::Array(chunks) if spaced => (**chunks).clone(),
                        _ => a,
                    };
                    for chunk in &chunks {
                        match chunk {
                            Value::Text(text) => self.show(text, &state, &mut matrix, in_text)?,
                            Value::Int(_) | Value::Real(_) if spaced => {
                                let shift = numbers(std::slice::from_ref(chunk), None)?[0];
                                matrix = Matrix::new(&[
                                    1.0,
                                    0.0,
                                    0.0,
                                    1.0,
                                    -shift / 1000.0 * state.size * state.scale,
                                    0.0,
                                ])
                                .then(matrix);
                            }
                            _ => return bad("Ungültiger PDF-Textoperator."),
                        }
                    }
                }
                "g" | "rg" | "k" | "cs" | "sc" | "scn" if self.collecting => {
                    // Best effort: a colour this reader cannot work out keeps the previous one.
                    if let Some((space, colour)) = self.colour(operator, &a, &state, resources) {
                        (state.fill_space, state.fill) = (space, colour);
                    }
                }
                "Do" => {
                    let (Some(Value::Name(name)), 1) = (a.first(), a.len()) else {
                        return bad("Ungültiges PDF-XObject.");
                    };
                    let Value::Stream(object) = self.resource(resources, "XObject", name)? else {
                        return bad("PDF-XObject ist kein Stream.");
                    };
                    if !self.visible(object.attrs.get("OC"))? {
                        continue;
                    }
                    match object.attrs.get("Subtype").and_then(Value::name) {
                        Some("Image") => self.image(&state),
                        Some("Form") => self.form(&object, resources, forms, depth, &state)?,
                        _ => return unsupported("PDF-XObject-Typ noch nicht unterstützt."),
                    }
                }
                "ID" => {
                    inline_image(&mut syntax, &a)?;
                    self.image(&state);
                }
                // A marked span can sit on a hidden layer, or carry the text to read in place of its glyphs.
                "BMC" => marks.push((false, None, 0)),
                "BDC" => {
                    if a.len() != 2 {
                        return bad("Ungültige PDF-Inhaltsmarkierung.");
                    }
                    let properties = match &a[1] {
                        Value::Name(name) => self.resource(resources, "Properties", name)?,
                        other => other.clone(),
                    };
                    let Some(properties) = properties.dict().filter(|_| marks.len() < 64) else {
                        return bad("Ungültige PDF-Inhaltsmarkierung.");
                    };
                    let hide = a[0].name() == Some("OC")
                        && !self.visible(Some(&Value::Dict(properties.clone())))?;
                    let actual = match properties.get("ActualText") {
                        None => Value::Null,
                        Some(value) => self.document.resolve(value)?,
                    };
                    let actual = match &actual {
                        Value::Null => None,
                        Value::Text(_) => Some(
                            text_string(&actual)
                                .chars()
                                .filter(|c| !format_mark(*c))
                                .collect::<String>(),
                        ),
                        _ => return bad("Ungültiger PDF-Markierungstext."),
                    };
                    self.hidden += usize::from(hide);
                    marks.push((hide, actual, self.characters.len()));
                }
                "EMC" => {
                    if let Some((hide, actual, start)) = marks.pop() {
                        self.hidden -= usize::from(hide);
                        if let (Some(actual), true) = (actual, self.characters.len() > start) {
                            let span = self.characters.split_off(start);
                            if !stripped_empty(&actual) {
                                let area = span[1..].iter().fold(span[0].area, |sum, character| {
                                    sum.united(character.area)
                                });
                                self.characters.push(Character {
                                    letter: actual,
                                    angle: span[0].angle,
                                    area,
                                    base: span[0].base,
                                });
                            }
                        }
                    }
                }
                other if KNOWN.contains(&other) => {}
                other => {
                    return unsupported(format!(
                        "PDF-Grafikoperator noch nicht unterstützt: {other}"
                    ));
                }
            }
        }
        if !operands.is_empty() || in_text {
            return bad("Unvollständiger PDF-Grafikstream.");
        }
        self.hidden -= marks.iter().filter(|mark| mark.0).count();
        Ok(())
    }

    fn build(&self) -> Outcome<Vec<Word>> {
        struct Draft {
            rect: Rect,
            base: f64,
            text: String,
            angle: f64,
        }
        let mut drafts: Vec<Draft> = Vec::new();
        let (mut text, mut rect): (String, Option<Rect>) = (String::new(), None);
        let mut base = 0.0;
        let (mut previous, mut last_angle): (Option<Rect>, f64) = (None, 0.0);
        let normal = Matrix::new(&[1.0, 0.0, 0.0, -1.0, -self.area.x, self.area.bottom()]);
        let to_display = self.transform.inverted().then(normal).inverted();
        for character in &self.characters {
            if character.letter.chars().any(right_to_left) {
                return unsupported(
                    "Rechts-nach-links-PDF-Text wird noch nicht zuverlässig gelesen.",
                );
            }
            let bounds = character.area;
            // Many writers position words without drawing a space; a tenth of the line height separates them, kerning
            // stays below it. The pen may also jump back, so the space counts on either side of the glyph before.
            let gap = previous.is_some_and(|previous| {
                let apart = (bounds.x - previous.right()).max(previous.x - bounds.right());
                character.angle != last_angle
                    || (bounds.y - previous.y).abs() > f64::max(2.0, bounds.h * 0.4)
                    || apart > f64::max(1.0, bounds.h * 0.1)
            });
            let space = all_blank(&character.letter);
            if (space || gap) && !text.is_empty() {
                drafts.push(Draft {
                    rect: rect.take().unwrap_or(bounds),
                    base,
                    text: std::mem::take(&mut text),
                    angle: last_angle,
                });
            }
            if !space {
                if text.is_empty() {
                    base = character.base;
                }
                text.push_str(&character.letter);
                rect = Some(rect.map_or(bounds, |rect| rect.united(bounds)));
            }
            previous = Some(bounds);
            last_angle = character.angle;
        }
        if !text.is_empty() {
            drafts.push(Draft {
                rect: rect.unwrap_or(Rect {
                    x: 0.0,
                    y: 0.0,
                    w: 0.0,
                    h: 0.0,
                }),
                base,
                text,
                angle: last_angle,
            });
        }
        // Stable geometric order is local to this backend.
        drafts.sort_by(|a, b| {
            a.angle
                .total_cmp(&b.angle)
                .then(rounded(a.rect.y, 1).total_cmp(&rounded(b.rect.y, 1)))
                .then(a.rect.x.total_cmp(&b.rect.x))
        });
        let mut words = Vec::with_capacity(drafts.len());
        let mut lines: Vec<Vec<Draft>> = Vec::new();
        let mut last: Option<(f64, f64)> = None;
        // The base line of the smallest word of the line and that word's height: words of one line share it,
        // whatever their size. A large first letter does not move it to a line further down.
        let mut base = (0.0, 0.0);
        for draft in drafts {
            let fresh = last.is_none_or(|(y, angle)| {
                draft.angle != angle
                    || ((draft.rect.y - y).abs() > f64::max(2.0, draft.rect.h * 0.4)
                        && (draft.base - base.0).abs() > f64::max(1.0, draft.rect.h * 0.1))
            });
            if fresh {
                last = Some((draft.rect.y, draft.angle));
                lines.push(Vec::new());
            }
            if fresh || draft.rect.h < base.1 {
                base = (draft.base, draft.rect.h);
            }
            if let Some(line) = lines.last_mut() {
                line.push(draft);
            }
        }
        for (line, mut drafts) in lines.into_iter().enumerate() {
            // Fonts of different heights stand at different heights; a line still reads from its left.
            drafts.sort_by(|a, b| a.rect.x.total_cmp(&b.rect.x));
            for draft in drafts {
                let mapped = Matrix::rotation(draft.angle)
                    .then(to_display)
                    .map_rect(draft.rect);
                words.push(Word {
                    left: mapped.x,
                    top: mapped.y,
                    right: mapped.right(),
                    bottom: mapped.bottom(),
                    text: draft.text,
                    line,
                });
            }
        }
        Ok(words)
    }
}

/// Unicode format characters (category Cf), which a replacement text may consist of.
pub(crate) fn format_mark(c: char) -> bool {
    matches!(c as u32, 0xAD | 0x600..=0x605 | 0x61C | 0x6DD | 0x70F | 0x8E2 | 0x180E | 0x200B..=0x200F | 0x202A..=0x202E | 0x2060..=0x2064 | 0x2066..=0x206F | 0xFEFF | 0xFFF9..=0xFFFB | 0xE0001 | 0xE0020..=0xE007F)
}

/// strong right-to-left characters by block, not the full Unicode bidi table. Such text is
/// refused; a missed block would be read in visual order instead.
pub(crate) fn right_to_left(c: char) -> bool {
    matches!(c as u32, 0x590..=0x5FF | 0x608 | 0x60B | 0x60D | 0x61B..=0x64A | 0x66D..=0x66F | 0x671..=0x6D5 | 0x6E5..=0x6E6 | 0x6EE..=0x6EF | 0x6FA..=0x8FF | 0x200F | 0x202B | 0x202E | 0x2067 | 0xFB1D..=0xFD3D | 0xFD50..=0xFDFC | 0xFE70..=0xFEFC | 0x10800..=0x10FFF | 0x1E800..=0x1EFFF)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_missing_substitute_font_names_the_package_to_install() {
        let Err(Error::Pdf(words)) = substitute("Liberation Nirgends", false, false) else {
            panic!("a font that is not installed must be an error of the file");
        };
        assert!(words.contains("ttf-liberation"), "{words}");
    }

    #[test]
    fn glyph_names_read_by_the_glyph_list_rules() {
        // The expected texts are those of fontTools.agl.toUnicode, except U+FFFD for unknown names.
        for (name, text) in [
            ("ff", "ﬀ"),
            ("ffi", "ﬃ"),
            ("ffl", "ﬄ"),
            ("f_f_i", "ffi"),
            ("germandbls", "ß"),
            ("Lslash", "Ł"),
            ("a.sc", "a"),
            ("uni00E4", "ä"),
            ("uni0041030A", "A\u{30a}"),
            ("u1F600", "😀"),
            ("A_uni0308.alt", "A\u{308}"),
            (".notdef", ""),
            ("circlecopyrt", "\u{FFFD}"),
            ("info-circle", "\u{FFFD}"),
            ("g123", "\u{FFFD}"),
            ("o_info-circle", "o\u{FFFD}"),
        ] {
            assert_eq!(glyph_text(name), text, "{name}");
        }
    }

    #[test]
    fn unknown_glyphs_broken_maps_and_inline_images_do_not_refuse_a_page() {
        // A Type 3 font needs no font file: its glyphs are drawn by the square of object 6.
        let widths = "500 ".repeat(33);
        let font = format!(
            "<< /Type /Font /Subtype /Type3 /FontBBox [0 0 500 500] /FontMatrix [0.001 0 0 0.001 0 0] \
             /CharProcs << /ff 6 0 R /circlecopyrt 6 0 R /germandbls 6 0 R /a 6 0 R >> \
             /Encoding << /Type /Encoding /Differences [65 /ff /circlecopyrt /germandbls 97 /a] >> \
             /FirstChar 65 /LastChar 97 /Widths [{widths}] /ToUnicode 7 0 R >>"
        );
        // One entry is not UTF-16 and is left out; code 0xFB is no difference and reads by StandardEncoding.
        let map = "1 beginbfchar <61> <00E4> endbfchar 1 beginbfchar <42> <1d400> endbfchar";
        let content = "BT /F1 10 Tf 10 50 Td (ABC) Tj 20 0 Td (a\\373) Tj ET \
                       q 20 0 0 20 100 60 cm BI /W 1 /H 1 /BPC 8 /CS /G ID A EI Q \
                       BT /F1 10 Tf 10 20 Td (A) Tj ET";
        let glyph = "500 0 d0 0 0 500 500 re f";
        let stream =
            |data: &str| format!("<< /Length {} >>\nstream\n{data}\nendstream", data.len());
        let document = Document::new(crate::pdf::assemble(&[
            "<< /Type /Catalog /Pages 2 0 R >>".to_string(),
            "<< /Type /Pages /Count 1 /Kids [3 0 R] >>".to_string(),
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 100] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>".to_string(),
            font,
            stream(content),
            stream(glyph),
            stream(map),
        ]))
        .unwrap();
        let (_, _, words, pictures) = Page::words_and_images(&document, 0).unwrap();
        assert_eq!(text(&words), "ﬀ\u{FFFD}ß äß\nﬀ");
        assert_eq!(pictures, 400.0);
        // The page is drawn as well: the first glyph is a square of five points above its base line.
        let picture = crate::render::render(&document, 0, 1.0).unwrap();
        let dark = |x: u32, y: u32| picture.pixel(x, y).is_some_and(|pixel| pixel.red() < 128);
        assert!(dark(12, 47) && !dark(12, 40) && dark(110, 30));
    }

    #[test]
    fn a_line_reads_from_its_left_across_fonts_and_slanted_words_stay_apart() {
        let font = |metrics: &str| {
            format!(
                "<< /Type /Font /Subtype /Type3 /FontBBox [0 0 500 500] /FontMatrix [0.001 0 0 0.001 0 0] \
                 /CharProcs << /ff 7 0 R /germandbls 7 0 R >> /Encoding << /Differences [65 /ff /germandbls] >> \
                 /FirstChar 65 /LastChar 66 /Widths [500 500] {metrics} >>"
            )
        };
        // The second font stands higher than the first; the last line is slanted by its text matrix.
        let content = "BT /F1 10 Tf 10 50 Td (A) Tj /F2 10 Tf 10 0 Td (B) Tj /F1 10 Tf 10 0 Td (A) Tj ET \
                       BT /F1 10 Tf 1 0 0.5 1 10 20 Tm (A) Tj 7 0 Td (A) Tj ET";
        let stream =
            |data: &str| format!("<< /Length {} >>\nstream\n{data}\nendstream", data.len());
        let document = Document::new(crate::pdf::assemble(&[
            "<< /Type /Catalog /Pages 2 0 R >>".to_string(),
            "<< /Type /Pages /Count 1 /Kids [3 0 R] >>".to_string(),
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 200 100] /Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> /Contents 6 0 R >>".to_string(),
            font(""),
            font("/FontDescriptor << /Type /FontDescriptor /FontName /T /Flags 4 /Ascent 900 /Descent -100 >>"),
            stream(content),
            stream("500 0 d0 0 0 500 500 re f"),
        ]))
        .unwrap();
        let (_, _, words) = Page::words(&document, 0).unwrap();
        assert_eq!(text(&words), "ﬀ ß ﬀ\nﬀ ﬀ");
    }

    /// The words of a 600 by 800 page drawn with a font whose glyphs need no font file: A reads "ff" and B "ß".
    fn read(content: &str) -> String {
        let stream =
            |data: &str| format!("<< /Length {} >>\nstream\n{data}\nendstream", data.len());
        let document = Document::new(crate::pdf::assemble(&[
            "<< /Type /Catalog /Pages 2 0 R >>".to_string(),
            "<< /Type /Pages /Count 1 /Kids [3 0 R] >>".to_string(),
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>".to_string(),
            "<< /Type /Font /Subtype /Type3 /FontBBox [0 0 500 500] /FontMatrix [0.001 0 0 0.001 0 0] \
             /CharProcs << /ff 6 0 R /germandbls 6 0 R >> /Encoding << /Differences [65 /ff /germandbls] >> \
             /FirstChar 65 /LastChar 66 /Widths [500 500] >>".to_string(),
            stream(content),
            stream("500 0 d0 0 0 500 500 re f"),
        ]))
        .unwrap();
        text(&Page::words(&document, 0).unwrap().2)
    }

    #[test]
    fn a_jump_to_the_left_starts_a_new_word_and_overprinting_does_not() {
        // A sum on the right, then a note on the left of the same line; below, glyphs kerned back onto each other.
        let content = "BT /F1 10 Tf 100 60 Td (A) Tj -80 0 Td (B) Tj ET \
                       BT /F1 10 Tf 20 30 Td [(A) 300 (B) 500 (A)] TJ ET";
        assert_eq!(read(content), "\u{df} \u{fb00}\n\u{fb00}\u{df}\u{fb00}");
    }

    /// One word per position, written in this order: `ff` left of x = 190, `ß` from there on.
    fn placed(words: &[(u32, u32)]) -> String {
        let shown: String = words
            .iter()
            .map(|&(x, y)| {
                let glyph = if x < 190 { "A" } else { "B" };
                format!("BT /F1 10 Tf {x} {y} Td ({glyph}) Tj ET ")
            })
            .collect();
        read(&shown)
    }

    #[test]
    fn words_are_read_row_by_row_whatever_order_they_were_written_in() {
        // Two columns of three words a line, close together, written one column after the other as some tables
        // are, and last a value added into the first line.
        let side = |x: u32| {
            (0..3).flat_map(move |line| (0..3).map(move |word| (x + 60 * word, 300 - 6 * line)))
        };
        let mut page: Vec<(u32, u32)> = side(40).chain(side(190)).collect();
        page.push((370, 300));
        let row = "\u{fb00} \u{fb00} \u{fb00} \u{df} \u{df} \u{df}";
        assert_eq!(placed(&page), format!("{row} \u{df}\n{row}\n{row}"));
    }

    #[test]
    fn large_and_small_words_on_one_base_line_are_one_line() {
        let content = "BT /F1 6 Tf 20 100 Td (A) Tj /F1 28 Tf 20 0 Td (B) Tj /F1 6 Tf 30 0 Td (A) Tj ET \
                       BT /F1 10 Tf 20 70 Td (A) Tj 20 3 Td (B) Tj ET";
        assert_eq!(read(content), "\u{fb00} \u{df} \u{fb00}\n\u{fb00} \u{df}");
        // A large first letter stands on the base line of the second line and stays on the first.
        for lower in ["94", "93.8"] {
            let content = format!(
                "BT /F1 22 Tf 10 {lower} Td (B) Tj ET BT /F1 10 Tf 30 100 Td (A) Tj 0 -6 Td (A) Tj ET"
            );
            assert_eq!(read(&content), "\u{df} \u{fb00}\n\u{fb00}", "{lower}");
        }
    }

    #[test]
    fn matrices_follow_qt() {
        let turned = Matrix::new(&[1.0, 0.0, 0.0, -1.0, -10.0, 500.0]);
        assert_eq!(turned.map(20.0, 100.0), (10.0, 400.0));
        assert_eq!(turned.then(turned.inverted()).map(3.0, 4.0), (3.0, 4.0));
        let quarter = Matrix::rotation(90.0);
        assert_eq!(quarter.map(1.0, 0.0), (0.0, 1.0));
        let rect = Matrix::new(&[2.0, 0.0, 0.0, -2.0, 0.0, 10.0]).map_rect(Rect {
            x: 1.0,
            y: 1.0,
            w: 2.0,
            h: 3.0,
        });
        assert_eq!(
            rect,
            Rect {
                x: 2.0,
                y: 2.0,
                w: 4.0,
                h: 6.0
            }
        );
        assert_eq!(
            quarter.map_rect(Rect {
                x: 0.0,
                y: 0.0,
                w: 2.0,
                h: 1.0
            }),
            Rect {
                x: -1.0,
                y: 0.0,
                w: 1.0,
                h: 2.0
            }
        );
        assert_eq!(rounded(2.25, 1), 2.2);
        assert_eq!(rounded(0.35, 1), 0.3);
    }

    #[test]
    fn rectangles_unite_and_intersect() {
        let a = Rect {
            x: 0.0,
            y: 0.0,
            w: 2.0,
            h: 2.0,
        };
        let b = Rect {
            x: 1.0,
            y: 1.0,
            w: 3.0,
            h: 1.0,
        };
        assert_eq!(
            a.united(b),
            Rect {
                x: 0.0,
                y: 0.0,
                w: 4.0,
                h: 2.0
            }
        );
        assert_eq!(
            a.intersected(b),
            Rect {
                x: 1.0,
                y: 1.0,
                w: 1.0,
                h: 1.0
            }
        );
        assert_eq!(
            a.united(Rect {
                x: 9.0,
                y: 9.0,
                w: 0.0,
                h: 0.0
            }),
            a
        );
    }

    #[test]
    fn symbolic_fonts_name_glyphs_by_code() {
        let mut byte = vec![
            0, 0, 0, 1, 0, 1, 0, 0, 0, 0, 0, 12, 0, 0, 1, 6, 0, 0, 0, 5, 6,
        ];
        byte.resize(12 + 6 + 256, 0);
        assert_eq!(
            symbol_cmap(&byte),
            Some((1, HashMap::from([(1, 5), (2, 6)])))
        );
        let mut segments = vec![0, 0, 0, 1, 0, 3, 0, 0, 0, 0, 0, 12];
        for value in [
            4u16,
            32,
            0,
            4,
            4,
            1,
            0,
            0xF002,
            0xFFFF,
            0,
            0xF001,
            0xFFFF,
            3u16.wrapping_sub(0xF001),
            1,
            0,
            0,
        ] {
            segments.extend_from_slice(&value.to_be_bytes());
        }
        assert_eq!(
            symbol_cmap(&segments),
            Some((3, HashMap::from([(0xF001, 3), (0xF002, 4)])))
        );
        assert_eq!(symbol_cmap(&[0, 0, 0, 1, 0, 3]), None);
    }

    #[test]
    fn code_pages_match_their_tables() {
        assert_eq!(WINDOWS.chars().count(), 32);
        assert_eq!(MACINTOSH.chars().count(), 128);
        assert_eq!(WINDOWS.chars().nth(0x93 - 0x80), Some('“'));
        assert_eq!(MACINTOSH.chars().nth(0xDB - 0x80), Some('€'));
        assert!(
            right_to_left('א')
                && right_to_left('ب')
                && !right_to_left('a')
                && format_mark('\u{200b}')
        );
    }
}
