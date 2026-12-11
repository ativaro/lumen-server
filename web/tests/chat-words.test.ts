// node --experimental-strip-types tests/chat-words.test.ts
import assert from "node:assert/strict";
import { blocks, plain, spans, type Block, type Span } from "../src/chat-words.ts";

const only = (text: string) => { const found = blocks(text); assert.equal(found.length, 1, text); return found[0]; };

// What is not marked stays exactly as typed, line breaks too, in one block.
for (const text of ["Hallo Anna", "Zeile eins\nZeile zwei", "5 * 3 * 2 = 30", "snake_case_name und a*b*c", "100% sicher _ nein", "<b>kein html</b> &amp; so",
  "1. Linsen\n2. Zwiebeln", "-5 Grad, --- und ***", "ein ` einzelner Backtick", "**nicht zu", "* ", "~~so~~"]) {
  assert.deepEqual(only(text), { text: [text] }, "unchanged: " + text);
}

// Web addresses: the shown one is the opened one; the sentence around it is not part of it.
assert.deepEqual(spans("Siehe https://example.org/a_b?x=1&y=2."), ["Siehe ", { link: "https://example.org/a_b?x=1&y=2", href: "https://example.org/a_b?x=1&y=2" }, "."]);
assert.deepEqual(spans("(https://example.org/a_(b)).)"), ["(", { link: "https://example.org/a_(b)", href: "https://example.org/a_(b)" }, ").)"]);
assert.deepEqual(spans("www.example.org/karte, danke"), [{ link: "www.example.org/karte", href: "https://www.example.org/karte" }, ", danke"]);
assert.deepEqual(spans("Wirklich?! http://a.test/x!"), ["Wirklich?! ", { link: "http://a.test/x", href: "http://a.test/x" }, "!"]);
assert.deepEqual(spans("mail@www.example.org und wwwx.de und www.de"), ["mail@www.example.org und wwwx.de und www.de"], "no link out of an address, a name or a bare www");
assert.deepEqual(spans("<https://example.org>"), ["<", { link: "https://example.org", href: "https://example.org" }, ">"]);
for (const bad of ["javascript:alert(1)", "data:text/html,x", "ftp://example.org/x", "file:///etc/passwd", "//example.org", "[x](javascript:alert(1))"]) {
  const links = JSON.stringify(spans(bad)).match(/"href"/g);
  assert.equal(links, null, "no link: " + bad);
}
assert.deepEqual(spans("**https://example.org/a_b**"), [{ strong: [{ link: "https://example.org/a_b", href: "https://example.org/a_b" }] }], "underscores of an address are not emphasis");

// Marks.
assert.deepEqual(spans("das ist **wichtig** und *so* und _so_ und `docker ps`"),
  ["das ist ", { strong: ["wichtig"] }, " und ", { em: ["so"] }, " und ", { em: ["so"] }, " und ", { code: "docker ps" }]);
assert.deepEqual(spans("**fett und _schief_**"), [{ strong: ["fett und ", { em: ["schief"] }] }], "marks inside marks");
assert.deepEqual(spans("**fett *offen und `offen"), ["**fett *offen und `offen"], "an unclosed mark stays");
assert.deepEqual(spans("`**kein fett** https://example.org`"), [{ code: "**kein fett** https://example.org" }], "code is taken as it is");
assert.deepEqual(spans("2*3*4 und a_b_c und * x * und ** y **"), ["2*3*4 und a_b_c und * x * und ** y **"], "marks need a word next to them");
assert.deepEqual(spans("(*so*) und _so_, und “_so_”"), ["(", { em: ["so"] }, ") und ", { em: ["so"] }, ", und “", { em: ["so"] }, "”"]);

// Blocks: code, lists, text; blank lines around a block are not kept.
assert.deepEqual(blocks("Befehl:\n```\nls -la\n  cd /tmp\n```\nund fertig"), [{ text: ["Befehl:"] }, { code: "ls -la\n  cd /tmp" }, { text: ["und fertig"] }] satisfies Block[]);
assert.deepEqual(blocks("```bash\n**kein fett**\n```"), [{ code: "**kein fett**" }], "the name of the language does not show, the block is not read");
assert.deepEqual(blocks("```\nnie geschlossen\nrest"), [{ text: ["```\nnie geschlossen\nrest"] }], "a block that does not close is text");
assert.deepEqual(blocks("Einkauf:\n- Linsen\n- *Sellerie* nicht vergessen\n\n* Brot\nDanke"),
  [{ text: ["Einkauf:"] }, { list: [["Linsen"], [{ em: ["Sellerie"] }, " nicht vergessen"]] }, { list: [["Brot"]] }, { text: ["Danke"] }] satisfies Block[]);
assert.deepEqual(blocks("\n\n  eingerückt\n\n\nzwei\n\n"), [{ text: ["  eingerückt\n\n\nzwei"] }], "inside a block nothing moves");
assert.deepEqual(blocks("- ja\n- \n-nein"), [{ list: [["ja"]] }, { text: ["- \n-nein"] }], "a list needs words after the dash");
assert.deepEqual(blocks(""), []);

// A quote or a pinned line shows the words without marks.
assert.equal(plain(""), "", "a message without words");
assert.equal(plain(undefined as unknown as string), "", "a hit that came without words");
assert.equal(plain("**Wichtig:** siehe `x` und https://example.org/a.\n- eins\n```\ncode\n```"), "Wichtig: siehe x und https://example.org/a.\n• eins\ncode");

// Whatever is written: no letter or digit is lost (the name of a block's language is the one thing that goes), every link is
// http or https, and the same text always reads the same.
const flat = (parts: Span[]): string => parts.map(part => typeof part === "string" ? part : "code" in part ? part.code : "link" in part ? part.link : "strong" in part ? flat(part.strong) : flat(part.em)).join("");
const alnum = (text: string) => [...text.matchAll(/[\p{L}\p{N}]/gu)].map(found => found[0]).sort().join("");
const links = (parts: Span[]): string[] => parts.flatMap(part => typeof part === "string" || "code" in part ? [] : "link" in part ? [part.href] : links("strong" in part ? part.strong : part.em));
const alphabet = ["a", "B", "7", "ä", " ", " ", "\n", "\n", "*", "*", "_", "`", "`", "-", "•", ".", ",", "(", ")", "]", "[", "<", "!", "https://x.y/", "www.", "e.de", "```", "**", "@", "~"];
let seed = 20261209, checked = 0;
const next = () => (seed = (seed * 1664525 + 1013904223) >>> 0) / 2 ** 32;
for (let round = 0; round < 4000; round++) {
  const text = Array.from({ length: 1 + Math.floor(next() * 24) }, () => alphabet[Math.floor(next() * alphabet.length)]).join("");
  const read = blocks(text);
  assert.deepEqual(blocks(text), read, "same text, same reading: " + JSON.stringify(text));
  const shown = read.map(block => "text" in block ? flat(block.text) : "code" in block ? block.code : block.list.map(flat).join("")).join("");
  // Only the opening line of a block may lose something: the name of its language.
  if (!/```[^\n`]*[\p{L}\p{N}]/u.test(text)) { checked++; assert.equal(alnum(shown), alnum(text), "nothing lost: " + JSON.stringify(text)); }
  for (const block of read) for (const href of "text" in block ? links(block.text) : "list" in block ? block.list.flatMap(links) : [])
    assert.match(href, /^https?:\/\//, "only http and https: " + JSON.stringify(text));
}

// The longest message (8000 characters) of the worst kinds reads at once: nothing here grows with the square of the text.
for (const text of ["**a ".repeat(2000), "*a ".repeat(2600), "`a ".repeat(2600), "```\n".repeat(2000), "- a\n".repeat(2000), "**a *b _c ".repeat(800),
  "https://x.y/" + ")".repeat(7900), "https://a.b ".repeat(660), "_a".repeat(4000), "*".repeat(8000)]) {
  const start = performance.now();
  blocks(text);
  assert.ok(performance.now() - start < 100, "reads at once: " + JSON.stringify(text.slice(0, 20)));
}

console.log(`Chat words: links, marks, code, lists, plain text, and 4000 random messages (${checked} with nothing lost) passed.`);
