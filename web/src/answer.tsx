import { createElement, useEffect, useRef, useState, type ComponentProps } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import type { Root, RootContent } from "mdast";
import { tr } from "./i18n";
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
const components: Components = {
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
    disallowedElements={["img"]} skipHtml components={headings > 1 ? headingsFrom(headings) : components}>{text}</ReactMarkdown></div>;
}
