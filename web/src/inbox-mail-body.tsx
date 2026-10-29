import { createElement, useMemo, type ReactNode } from "react";
import { tr } from "./i18n";

type Image = { src: string; alt: string };
const tags = new Set("a abbr b blockquote br caption center code dd div dl dt em figcaption figure h1 h2 h3 h4 h5 h6 hr i li ol p pre s small span strong sub sup table tbody td tfoot th thead tr u ul".split(" "));
const blocked = new Set("applet audio base button embed form head iframe input link math meta noscript object script select style svg template textarea title video".split(" "));

function link(value: string | null): string | undefined {
  try {
    const url = new URL(value || "");
    if (["https:", "http:", "mailto:"].includes(url.protocol) && !url.username && !url.password) return url.href;
  } catch { /* Relative and malformed destinations are not mail links. */ }
}

export function InboxMailBody({ html, text, images, message, showImages }: { html?: string; text?: string; images: Image[]; message: string; showImages: boolean }) {
  const content = useMemo(() => {
    if (!html) return text;
    // Template contents remain inert; only these newly created React elements enter the page.
    const template = document.createElement("template");
    template.innerHTML = html;
    let remaining = 5000;
    function render(node: Node, key: string, depth: number): ReactNode {
      if (--remaining < 0 || depth > 40) throw Error("Mail layout too complex");
      if (node.nodeType === Node.TEXT_NODE) return node.textContent;
      if (!(node instanceof HTMLElement)) return null;
      const tag = node.localName;
      if (blocked.has(tag) || node.hidden || node.style.display === "none" || node.style.visibility === "hidden") return null;
      if (tag === "img") {
        const source = link(node.getAttribute("src"));
        const index = images.findIndex(img => link(img.src) === source && !!source);
        const alt = node.getAttribute("alt") || "";
        if (index < 0 || !showImages) return alt ? <span key={key} className="li-mail-image-alt">{alt}</span> : null;
        return <img key={key} src={"/api/inbox/messages/" + encodeURIComponent(message) + "/images/" + index} alt={alt} loading="lazy" referrerPolicy="no-referrer" />;
      }
      const children = Array.from(node.childNodes, (child, index) => render(child, key + "." + index, depth + 1));
      if (!tags.has(tag)) return children;
      if (tag === "br" || tag === "hr") return createElement(tag, { key });
      if (tag === "a") {
        const href = link(node.getAttribute("href"));
        return href ? <a key={key} href={href} target="_blank" rel="noopener noreferrer">{children}</a> : children;
      }
      const props: { key: string; colSpan?: number; rowSpan?: number } = { key };
      if (tag === "td" || tag === "th") {
        for (const name of ["colSpan", "rowSpan"] as const) {
          const value = Number(node.getAttribute(name));
          if (Number.isInteger(value) && value > 0 && value <= 20) props[name] = value;
        }
      }
      return createElement(tag === "center" ? "div" : tag, props, children);
    }
    try { return Array.from(template.content.childNodes, (node, index) => render(node, String(index), 0)); }
    catch { return text; }
  }, [html, text, images, message, showImages]);
  return <div className={"li-mail-document" + (typeof content === "string" ? " li-mail-plain" : "")} aria-label={tr("Nachrichteninhalt")}>{content}</div>;
}
