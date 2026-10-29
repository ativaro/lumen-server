import { createElement, isValidElement, useMemo, type ReactNode } from "react";
import { tr } from "./i18n";
import { PhotoThumbnailCache } from "./photo-thumbnail-cache";
import { InboxImage } from "./inbox-image";

type Image = { src: string; alt: string };
const tags = new Set("a abbr b blockquote br caption center code dd div dl dt em figcaption figure h1 h2 h3 h4 h5 h6 hr i li ol p pre s small span strong sub sup table tbody td tfoot th thead tr u ul".split(" "));
const blocked = new Set("applet audio base button embed form head iframe input link math meta noscript object script select style svg template textarea title video".split(" "));
const invisible = /[\s\u034f\u200b-\u200f\u2060-\u206f\ufeff]/g;
function hasContent(value: ReactNode): boolean {
  if (typeof value === "string") return !!value.replace(invisible, "");
  if (Array.isArray(value)) return value.some(hasContent);
  if (isValidElement<{ children?: ReactNode }>(value)) return value.type === "img" || value.type === InboxImage || value.type === "hr" || hasContent(value.props.children);
  return false;
}

function link(value: string | null): string | undefined {
  try {
    const url = new URL(value || "");
    if (["https:", "http:", "mailto:"].includes(url.protocol) && !url.username && !url.password) return url.href;
  } catch { /* Relative and malformed destinations are not mail links. */ }
}

export function InboxMailBody({ html, text, images, message, showImages, cache }: { html?: string; text?: string; images: Image[]; message: string; showImages: boolean; cache: PhotoThumbnailCache }) {
  const content = useMemo(() => {
    if (!html) return text;
    // Template contents remain inert; only these newly created React elements enter the page.
    const template = document.createElement("template");
    template.innerHTML = html;
    let remaining = 5000;
    function render(node: Node, key: string, depth: number): ReactNode {
      if (--remaining < 0 || depth > 40) throw Error("Mail layout too complex");
      if (node.nodeType === Node.TEXT_NODE) return /[\u034f\u200b-\u200f\u2060-\u206f\ufeff]/.test(node.textContent || "") && !hasContent(node.textContent) ? null : node.textContent;
      if (!(node instanceof HTMLElement)) return null;
      const tag = node.localName;
      // Parse visibility without applying untrusted inline styles to the document.
      const style = document.createElement("span").style;
      style.cssText = node.getAttribute("style") || "";
      if (blocked.has(tag) || node.hidden || node.getAttribute("aria-hidden") === "true" || style.display === "none" || style.visibility === "hidden" || style.opacity === "0" || (parseFloat(style.maxHeight) === 0 && style.overflow === "hidden")) return null;
      if (tag === "img") {
        const source = link(node.getAttribute("src"));
        const index = images.findIndex(img => link(img.src) === source && !!source);
        const alt = node.getAttribute("alt") || "";
        const dimension = (name: string) => { const value = node.getAttribute(name) || style.getPropertyValue(name); return /^\d+(px)?$/.test(value) && parseInt(value) > 0 && parseInt(value) <= 2048 ? parseInt(value) : undefined; };
        const width = dimension("width"), height = dimension("height");
        if (!alt && width !== undefined && height !== undefined && width <= 2 && height <= 2) return null;
        if (index < 0 || !showImages) return alt ? <span key={key} className="li-mail-image-alt">{alt}</span> : null;
        return <InboxImage key={key} source={"/api/inbox/messages/" + encodeURIComponent(message) + "/images/" + index} alt={alt} width={width} height={height} cache={cache} />;
      }
      const children = Array.from(node.childNodes, (child, index) => render(child, key + "." + index, depth + 1));
      if (!tags.has(tag)) return children;
      if (tag === "br" || tag === "hr") return createElement(tag, { key });
      if (!hasContent(children) && tag !== "td" && tag !== "th") return null;
      const table = tag === "table" ? node : node.closest("table");
      const layout = table && (table.getAttribute("role") === "presentation" || table.getAttribute("role") === "none" || (table.getAttribute("cellpadding") === "0" && table.getAttribute("border") === "0" && !table.querySelector("th,caption")));
      if (layout && ["table", "tbody", "thead", "tfoot", "tr", "td", "th"].includes(tag)) return <div key={key} className="li-mail-layout">{children}</div>;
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
  }, [html, text, images, message, showImages, cache]);
  return <div className={"li-mail-document" + (typeof content === "string" ? " li-mail-plain" : "")} aria-label={tr("Nachrichteninhalt")}>{content}</div>;
}
