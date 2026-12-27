// What a message says, read the way people write in a chat. Web addresses are links, and the address shown is the one
// that is opened. `code`, ``` blocks ```, **strong**, *emphasis*, _emphasis_ and lines that begin with "- " are marked.
// Everything else stays as it was typed (line breaks too); of what is marked only the marks go, and the name after the
// opening ``` of a block. What does not close is no mark.
export type Span = string | { code: string } | { link: string; href: string } | { strong: Span[] } | { em: Span[] };
export type Block = { text: Span[] } | { code: string } | { list: Span[][] };

const word = "\\p{L}\\p{N}_";
const token = new RegExp([
  "`([^`\\n]+)`",
  `((?:https?://|(?<![${word}@./-])www\\.[${word}-]+\\.)[^\\s<>"]+)`,
  "\\*\\*(?=\\S)([^\\n]*?\\S)\\*\\*",
  `(?<![${word}*])\\*(?=[^\\s*])([^*\\n]*[^\\s*])\\*(?![${word}*])`,
  `(?<![${word}])_(?=[^\\s_])([^_\\n]*[^\\s_])_(?![${word}])`,
].join("|"), "gu");
const closers: Record<string, string> = { ")": "(", "]": "[", "}": "{" };

/** How much of a web address ends before the sentence around it does: not the full stop, nor a bracket it never opened. */
function cut(address: string) {
  const open: Record<string, number> = { "(": 0, "[": 0, "{": 0, ")": 0, "]": 0, "}": 0 };
  for (const mark of address) if (mark in open) open[mark]++;
  let end = address.length;
  while (end > 0) {
    const last = address[end - 1], opener = closers[last];
    if (".,;:!?'\"*_".includes(last) || (opener && open[opener] < open[last])) { end--; if (opener) open[last]--; } else break;
  }
  return end;
}

export function spans(text: string): Span[] {
  const out: Span[] = [];
  let from = 0;
  const add = (part: Span) => {
    if (typeof part === "string" && typeof out.at(-1) === "string") out[out.length - 1] += part;
    else if (part !== "") out.push(part);
  };
  for (const found of text.matchAll(token)) {
    add(text.slice(from, found.index));
    from = found.index + found[0].length;
    const [, code, address, strong, emphasis, underscore] = found;
    if (code !== undefined) add({ code });
    else if (address !== undefined) {
      const end = cut(address);
      add({ link: address.slice(0, end), href: (address.startsWith("www.") ? "https://" : "") + address.slice(0, end) });
      add(address.slice(end));
    } else if (strong !== undefined) add({ strong: spans(strong) });
    else add({ em: spans(emphasis ?? underscore) });
  }
  add(text.slice(from));
  return out;
}

const fence = (line: string) => line.trim() === "```";
const bullet = /^\s{0,3}[-*•][ \t]+(?=\S)/;

export function blocks(text: string): Block[] {
  const lines = text.split("\n"), out: Block[] = [], lead: string[] = [];
  const end = () => {
    while (lead.length && !lead[0].trim()) lead.shift();
    while (lead.length && !lead.at(-1)!.trim()) lead.pop();
    if (lead.length) out.push({ text: spans(lead.join("\n")) });
    lead.length = 0;
  };
  for (let at = 0; at < lines.length; at++) {
    const line = lines[at], close = line.trimStart().startsWith("```") ? lines.findIndex((row, index) => index > at && fence(row)) : -1;
    if (close > at) {
      end();
      out.push({ code: lines.slice(at + 1, close).join("\n") });
      at = close;
    } else if (bullet.test(line)) {
      end();
      const items: Span[][] = [];
      for (; at < lines.length && bullet.test(lines[at]); at++) items.push(spans(lines[at].replace(bullet, "")));
      at--;
      out.push({ list: items });
    } else lead.push(line);
  }
  end();
  return out;
}

const flat = (parts: Span[]): string => parts.map(part => typeof part === "string" ? part
  : "code" in part ? part.code : "link" in part ? part.link : "strong" in part ? flat(part.strong) : flat(part.em)).join("");
/** The words without their marks, for a quote, a pinned line or a label. */
export const plain = (text: string) => !text ? "" : blocks(text).map(block =>
  "text" in block ? flat(block.text) : "code" in block ? block.code : block.list.map(item => "• " + flat(item)).join("\n")).join("\n");
/** What a message says, as `lumen_chat_words` reads it on the server: what was written and what is heard in its recording. */
export const wordsOf = (message: { text: string; said?: { text?: string } | null }) => [message.text, message.said?.text].filter(Boolean).join("\n");
