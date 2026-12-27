import { createContext, createElement, useContext, useEffect, useRef, useState, type ComponentProps } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import type { Root, RootContent } from "mdast";
import { tr } from "./i18n";
import { isDesktopPresentation, readAppRoute } from "./app-routes";
import { openPage } from "./chat-links";
import "./answer.css";

function plain(node: RootContent): string {
  return "value" in node ? String(node.value) : "children" in node ? node.children.map(n => plain(n as RootContent)).join("") : "";
}
// Labels are data from the Markdown AST, never interpreted model HTML.
function tableLabels() {
  return (tree: Root) => {
    const visit = (node: Root | RootContent) => {
      if (node.type === "table") {
        const labels = node.children[0]?.children.map(plain) || [];
        node.children.slice(1).forEach(row => row.children.forEach((cell, i) => {
          cell.data = { ...cell.data, hProperties: { "data-label": labels[i] || "" } };
        }));
      }
      if ("children" in node) node.children.forEach(n => visit(n as RootContent));
    };
    visit(tree);
  };
}
function Check({ checked = false }: ComponentProps<"input">) {
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => {
    const text = input.current?.closest("li")?.textContent?.trim();
    if (text) input.current?.setAttribute("aria-label", text);
  });
  const [choice, setChoice] = useState<boolean | null>(null);
  return <input ref={input} type="checkbox" aria-label={tr("Checklistenpunkt abhaken")}
    checked={choice ?? checked} onChange={e => setChoice(e.target.checked)} />;
}
function List({ children, className }: ComponentProps<"ul">) {
  const list = useRef<HTMLUListElement>(null);
  const [count, setCount] = useState("");
  const taskList = className?.includes("contains-task-list");
  const recount = () => {
    const inputs = [...(list.current?.querySelectorAll<HTMLInputElement>('input[type="checkbox"]') || [])];
    setCount(`${inputs.filter(i => i.checked).length} / ${inputs.length}`);
  };
  useEffect(recount, [children]);
  if (!taskList) return <ul className={className}>{children}</ul>;
  return <section className="answer-card answer-checklist" aria-label={tr("Checkliste")}>
    <header><strong>{tr("Checkliste")}</strong><span aria-live="polite">{count}</span></header>
    <ul ref={list} className={className} onChange={recount}>{children}</ul>
    <small>{tr("Abhaken führt keine Aktion aus.")}</small>
  </section>;
}
// A link to a message of a chat, a mail, an inbox task or an appointment (the read tools give Lumen these as its
// sources) opens there, in the app. A window of Lumen Desktop holds one app: another one's thing opens in the browser,
// like the cards in Chat (`chat-links`).
function Link({ href, title, children }: ComponentProps<"a">) {
  const route = /^\/\?app=(chat|inbox)&/.test(href ?? "") ? readAppRoute(new URL(href!, location.origin)) : null;
  if (!route?.jump) return <a href={href} title={title}>{children}</a>;
  if (route.page !== "chat" && isDesktopPresentation()) return <a href={href} title={title} target="_blank" rel="noopener noreferrer">{children}</a>;
  const number = String(children), numbered = /^\d+$/.test(number);
  return <a href={href} title={title} className={numbered ? "answer-source" : undefined}
    aria-label={numbered ? tr("Beleg {0} zeigen").replace("{0}", number) : undefined}
    onClick={event => {
      if (event.button || event.ctrlKey || event.metaKey || event.shiftKey) return;
      event.preventDefault();
      openPage(route.page, route.jump);
    }}>{children}</a>;
}
// Only a preview of this Lumen is loaded as a picture: loading any other address would tell its server who reads the
// answer, and whatever stands in the address. Everything else is a link. The tools hand out both addresses
// (`drive::pictures`); tapping the picture opens the file.
const PICTURE = /^\/api\/(files|photos)\/([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})\/(?:content(?:\?preview=true)?|preview)$/;
const Linked = createContext(false);
function Picture({ src, alt }: ComponentProps<"img">) {
  const linked = useContext(Linked);
  const [failed, setFailed] = useState<string>();
  const address = typeof src === "string" ? src : "";
  const [, store, id] = PICTURE.exec(address) ?? [];
  const shown = store === "files" ? `/api/files/${id}/content?preview=true` : store === "photos" ? `/api/photos/${id}/preview` : "";
  const open = store === "files" ? `/?app=reader&file=${id}` : store === "photos" ? `/?app=photos&photo=${id}` : address;
  // Ours, but this view may not load it (a window of Lumen Desktop, a guest, a file that is gone) and it has no words:
  // the name linked below it (`drive::pictures`) says it all.
  if (shown && failed === shown && !alt && !linked) return null;
  // Not ours, or not hers to see: its words, as a link where it has one and is not inside one already.
  if (!shown || failed === shown) return linked || !open ? <>{alt || tr("Bild")}</> : <a href={open}>{alt || tr("Bild")}</a>;
  const image = <img src={shown} alt={alt ?? ""} loading="lazy" onError={() => setFailed(shown)} />;
  return linked ? image : <a href={open} aria-label={alt || tr("Bild")}>{image}</a>;
}
const components: Components = {
  a: ({ href, title, children }) => <Linked.Provider value><Link href={href} title={title}>{children}</Link></Linked.Provider>,
  img: ({ src, alt }) => <Picture src={src} alt={alt} />,
  ul: List,
  input: Check,
  table: ({ children }) => <section className="answer-card answer-table" aria-label={tr("Ergebnistabelle")}>
    <header><strong>{tr("Übersicht")}</strong></header>
    <div className="table-scroll" tabIndex={0} role="region" aria-label={tr("Ergebnistabelle")}><table>{children}</table></div>
  </section>,
  blockquote: ({ children }) => <blockquote className="answer-card answer-quote">{children}</blockquote>,
};
// Where the page has headings of its own, the headings of an answer start below them: `# x` is level `headings`.
const below = new Map<number, Components>();
function headingsFrom(first: number): Components {
  if (!below.has(first)) below.set(first, { ...components, ...Object.fromEntries([1, 2, 3, 4, 5, 6].map(level => [`h${level}`,
    ({ children }: ComponentProps<"h1">) => createElement(`h${Math.min(6, level + first - 1)}`, null, children)])) });
  return below.get(first)!;
}
export function Answer({ text, headings = 1 }: { text: string; headings?: number }) {
  return <div className="answer answer-cards"><ReactMarkdown remarkPlugins={[remarkGfm, tableLabels]}
    skipHtml components={headings > 1 ? headingsFrom(headings) : components}>{text}</ReactMarkdown></div>;
}
