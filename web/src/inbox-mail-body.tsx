import { useEffect, useRef, useState } from "react";
import { quotedTail } from "./mail-quotes";
import { tr } from "./i18n";
import { PhotoThumbnailCache } from "./photo-thumbnail-cache";

type Image = { src: string; alt: string };
const tags = new Set("a abbr address article b blockquote br caption center code dd div dl dt em figcaption figure font h1 h2 h3 h4 h5 h6 hr header footer i img li main nav ol p pre section s small span strong style sub sup table tbody td tfoot th thead tr u ul".split(" "));
const blocked = new Set("applet audio base button embed form iframe input link math meta noscript object script select svg template textarea title video".split(" "));
const attributes = new Set("style class id title align valign width height bgcolor border cellpadding cellspacing colspan rowspan color face size dir lang".split(" "));
// Stands where an image is not shown: keeps the image's place and reads as one calm block, never letter by letter.
function placeholder(doc: Document, alt: string, node: Element) {
  const box = doc.createElement("span"), raw = node.getAttribute("width") || "", width = Number(raw), height = Number(node.getAttribute("height"));
  box.className = "lumen-ph";
  if (width > 0) box.style.width = width + "px"; else if (/^\d+%$/.test(raw)) box.style.width = raw;
  if (width > 0 && height > 0) box.style.aspectRatio = width + " / " + height; else if (height > 0) box.style.height = height + "px";
  if (!alt) box.setAttribute("aria-hidden", "true");
  else { box.setAttribute("role", "img"); box.setAttribute("aria-label", alt); if (!(width > 0 && width < 48) && !(height > 0 && height < 20)) box.textContent = alt; }
  return box;
}
function link(value: string | null): string | undefined {
  try {
    const url = new URL(value || "");
    if (["https:", "http:", "mailto:"].includes(url.protocol) && !url.username && !url.password) return url.href;
  } catch { /* Relative and malformed destinations are not mail links. */ }
}

export function InboxMailBody({ html, text, images, message, showImages, cache, collapseQuotes=false }: { html?: string; text?: string; images: Image[]; message: string; showImages: boolean; cache: PhotoThumbnailCache;collapseQuotes?:boolean }) {
  const frame = useRef<HTMLIFrameElement>(null);
  const [loaded, setLoaded] = useState(0), [height, setHeight] = useState(180);
  useEffect(() => {
    const element = frame.current, candidate = element?.contentDocument;
    if (!html || !loaded || !element || !candidate?.body) return;
    const doc = candidate;
    const controller = new AbortController(), urls: string[] = [];
    const template = document.createElement("template");
    template.innerHTML = html;
    let remaining = 30000;
    function sanitize(parent: ParentNode, depth: number) {
      if (depth > 60) throw Error("Mail layout too complex");
      for (const node of Array.from(parent.childNodes)) {
        if (--remaining < 0) throw Error("Mail layout too complex");
        if (node.nodeType === Node.COMMENT_NODE) { node.remove(); continue; }
        if (!(node instanceof HTMLElement)) { if (node.nodeType === Node.ELEMENT_NODE) node.remove(); continue; }
        const tag = node.localName;
        if (blocked.has(tag)) { node.remove(); continue; }
        if (!tags.has(tag)) { sanitize(node, depth + 1); node.replaceWith(...node.childNodes); continue; }
        const source = tag === "img" ? link(node.getAttribute("src")) : undefined;
        const href = tag === "a" ? link(node.getAttribute("href")) : undefined;
        const alt = node.getAttribute("alt") || "";
        for (const attr of Array.from(node.attributes)) if (!attributes.has(attr.name)) node.removeAttribute(attr.name);
        if (tag === "a" && href) { node.setAttribute("href", href); node.setAttribute("target", "_blank"); node.setAttribute("rel", "noopener noreferrer"); }
        if (tag === "img") {
          const index = images.findIndex(image => source && link(image.src) === source);
          const width = Number(node.getAttribute("width")), height = Number(node.getAttribute("height"));
          if (!alt && width > 0 && height > 0 && width <= 2 && height <= 2) { node.remove(); continue; }
          if (!showImages || index < 0) { node.replaceWith(placeholder(doc, alt, node)); continue; }
          node.setAttribute("alt", alt); node.setAttribute("data-lumen-image", String(index));
          node.style.maxWidth = "100%"; node.style.height = "auto";
        }
        sanitize(node, depth + 1);
      }
    }
    try { sanitize(template.content, 0); }
    catch { doc.body.textContent = text || tr("Diese Nachricht konnte nicht dargestellt werden."); return; }
    const base = doc.createElement("style");
    base.textContent = "html{color-scheme:light;background:#fff;overflow:hidden}*{box-sizing:border-box}body{margin:0;color:#222;font:14px Arial,sans-serif;overflow-wrap:anywhere}table{max-width:100%}img{max-width:100%}img[data-lumen-image]:not([src]){visibility:hidden}.lumen-ph{display:inline-flex;flex-direction:column;align-items:center;justify-content:center;gap:6px;box-sizing:border-box;max-width:100%;padding:4px 8px;overflow:hidden;vertical-align:middle;border-radius:3px;background:#f1efe9;color:#6a665c;font:12px/16px Arial,sans-serif;text-align:center;overflow-wrap:normal;word-break:normal}.lumen-ph[aria-hidden]{padding:0;background:none}.lumen-ph button{font:12px/16px Arial,sans-serif;padding:4px 10px;white-space:nowrap;cursor:pointer;color:#222;background:#fff;border:1px solid #c9c6bf;border-radius:4px}details.li-quoted{margin:16px 0;color:#555}details.li-quoted>summary{cursor:pointer;min-height:32px}";
    doc.body.replaceChildren(base, doc.importNode(template.content, true));
    if(collapseQuotes){for(const block of Array.from(doc.body.querySelectorAll('blockquote'))){
      if(block.parentElement?.closest('blockquote'))continue;
      const rest=doc.body.cloneNode(true) as HTMLElement;for(const quote of rest.querySelectorAll('blockquote,style'))quote.remove();
      if(!rest.textContent?.trim())continue;
      const details=doc.createElement('details'),summary=doc.createElement('summary');summary.textContent=tr('Zitierten Text anzeigen');details.className='li-quoted';
      block.replaceWith(details);details.append(summary,block);
    }}
    // The mail uses the reading column. One built for a fixed width (most newsletters: a centred 600px table) is
    // enlarged until it fills the column, at most 1.5 times; one without reads at its own size up to a comfortable
    // line length; one wider than the column shrinks to fit, as before.
    let available = 0, scale = 1;
    function fit() {
      const body = doc.body;
      body.style.zoom = "1"; body.style.maxWidth = "";
      if (body.scrollWidth > available + 1) return available / body.scrollWidth;
      // Where the text really sits: the blocks that hold it. Text that spans the column means "no fixed width".
      let left = Infinity, right = -Infinity, seen = 0;
      const texts = doc.createTreeWalker(body, NodeFilter.SHOW_TEXT);
      for (let node = texts.nextNode(); node && seen < 400; node = texts.nextNode()) {
        // Newsletters open with a hidden preview line and invisible filler; neither says where the mail sits.
        if (!node.nodeValue?.replace(/[\s\u00ad\u034f\u200b-\u200f\u2060\ufeff]/g, "") || !node.parentElement) continue;
        let block: Element = node.parentElement, shown = true;
        for (let at: Element | null = block; at && at !== body && shown; at = at.parentElement) { const style = getComputedStyle(at); shown = style.opacity !== "0" && style.visibility !== "hidden"; }
        if (!shown) continue;
        while (block !== body && block.parentElement && getComputedStyle(block).display.startsWith("inline")) block = block.parentElement;
        let box = block.getBoundingClientRect();
        if (block === body) { const range = doc.createRange(); range.selectNodeContents(node); box = range.getBoundingClientRect(); }
        if (!box.width || !box.height) continue;
        seen++; left = Math.min(left, box.left); right = Math.max(right, box.right);
      }
      if (!seen || right - left >= available * .85) { if (available > 820) body.style.maxWidth = "820px"; return 1; }
      // The narrowest layout the mail can take without being cut is what must still fit after enlarging.
      body.style.width = "1px"; const least = body.scrollWidth; body.style.width = "";
      return Math.max(1, Math.min(1.5, available / Math.max(right - left + 32, least)));
    }
    const resize = () => {
      if (available !== element.clientWidth) { available = element.clientWidth; scale = fit(); doc.body.style.zoom = String(scale); }
      else if (scale <= 1) {
        const late = Math.min(1, available / Math.max(1, doc.body.scrollWidth));
        if (Math.abs(scale - late) > .001) { scale = late; doc.body.style.zoom = String(scale); }
      }
      const next = Math.min(100000, Math.max(100, Math.ceil(doc.body.getBoundingClientRect().height)));
      setHeight(old => old === next ? old : next);
    };
    const size = new ResizeObserver(resize); size.observe(doc.body); resize();
    const requests = new Set<HTMLImageElement>();
    async function load(img: HTMLImageElement) {
      if (requests.has(img)) return; requests.add(img);
      const source = "/api/inbox/messages/" + encodeURIComponent(message) + "/images/" + img.dataset.lumenImage;
      const failed = () => {
        if (controller.signal.aborted) return;
        cache.remove(source);
        const box = placeholder(doc, "", img), narrow = Number(img.getAttribute("width")) > 0 && Number(img.getAttribute("width")) < 180;
        box.removeAttribute("aria-hidden");
        const retry = doc.createElement("button"); retry.type = "button"; retry.title = tr("Bild nicht verfügbar – erneut laden"); retry.setAttribute("aria-label", retry.title);
        retry.textContent = narrow ? "↻" : tr("Erneut laden");
        retry.onclick = () => { box.replaceWith(img); requests.delete(img); void load(img); };
        if (!narrow) { const note = doc.createElement("span"); note.textContent = tr("Bild nicht verfügbar"); box.append(note); }
        box.append(retry); img.replaceWith(box); resize();
      };
      try {
        const blob = cache.read(source) || await cache.load(source, controller.signal);
        if (controller.signal.aborted) return;
        const url = URL.createObjectURL(blob); urls.push(url); img.onload = resize; img.onerror = failed; img.src = url;
      } catch (error) {
        if ([401, 403].includes((error as { status?: number }).status || 0)) cache.clear();
        failed();
      }
    }
    const observer = new IntersectionObserver(entries => { for (const entry of entries) if (entry.isIntersecting) { observer.unobserve(entry.target); void load(entry.target as HTMLImageElement); } }, { rootMargin: "300px" });
    for (const img of doc.querySelectorAll<HTMLImageElement>("img[data-lumen-image]")) observer.observe(img);
    return () => { controller.abort(); observer.disconnect(); size.disconnect(); for (const url of urls) URL.revokeObjectURL(url); };
  }, [html, text, images, message, showImages, cache, loaded, collapseQuotes]);
  const quoted=collapseQuotes?quotedTail(text||""):{main:text,quote:""};
  return html ? <iframe ref={frame} className="li-mail-frame" title={tr("Nachrichteninhalt")} src="/inbox-message.html" sandbox="allow-same-origin allow-popups allow-popups-to-escape-sandbox" referrerPolicy="no-referrer" height={height} onLoad={() => setLoaded(value => value + 1)} />
    : <div className="li-mail-document li-mail-plain" aria-label={tr("Nachrichteninhalt")}>{quoted.main}{quoted.quote&&<details className="li-quoted"><summary>{tr("Zitierten Text anzeigen")}</summary><div>{quoted.quote}</div></details>}</div>;
}
