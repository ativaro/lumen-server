import { useLayoutEffect, useRef, useState } from "react";
import { EditorContent, useEditor, type Editor } from "@tiptap/react";
import { EditorState, Plugin, PluginKey, type Transaction } from "@tiptap/pm/state";
import { Decoration, DecorationSet } from "@tiptap/pm/view";
import type { Node as PMNode } from "@tiptap/pm/model";
import { Bold, Italic, Underline, List, ListOrdered, ListTodo, Quote, Link, ExternalLink, Table, Undo2, Redo2 } from "lucide-react";
import { tr, useLanguage } from "./i18n";
import { NoteRichDocument, noteExtensions, splitNote } from "./note-rich-document";

/** Who wrote a line last, where somebody else did: shown at its paragraph. */
export type Mark = {line: string; by: string};

export function NoteEditor({value, readOnly, onChange, marks}: {
  value: string; readOnly: boolean; onChange: (text: string) => void; marks?: Mark[];
}) {
  const language = useLanguage();
  const current = useRef({value, readOnly, onChange}); current.current = {value, readOnly, onChange};
  const codec = useRef<NoteRichDocument | null>(null);
  const emitted = useRef(value);
  const [outline, setOutline] = useState(false);
  const [link, setLink] = useState<string | null>(null);
  const [error, setError] = useState("");
  const editor = useEditor({
    injectCSS: false,
    extensions: noteExtensions(),
    shouldRerenderOnTransaction: true,
    editorProps: {attributes: {class: "note-rich-text markdown", role: "textbox", "aria-multiline": "true", "aria-label": tr("Notiztext")}},
    onUpdate({editor}) {
      if (current.current.readOnly || !codec.current) return;
      const next = codec.current.save(editor.getJSON());
      emitted.current = next;
      if (next !== current.current.value) current.current.onChange(next);
    },
  });
  useLayoutEffect(() => {
    if (!editor) return;
    editor.setEditable(!readOnly, false);
    editor.view.dom.setAttribute("aria-readonly", String(readOnly));
    editor.view.dom.setAttribute("aria-label", tr("Notiztext"));
    if (readOnly) setLink(null);
  }, [editor, readOnly, language]);
  useLayoutEffect(() => {
    if (!editor || (codec.current && emitted.current === value)) return;
    const next = splitNote(value);
    if (codec.current && splitNote(emitted.current).body === next.body) {
      // Tags edit frontmatter independently; retain the cursor and undo history in the body.
      codec.current.header = next.header;
    } else {
      const document = new NoteRichDocument(editor.markdown!, tr("Eingebetteter Inhalt · unverändert erhalten"), json => editor.schema.nodeFromJSON(json).toJSON());
      const loaded = editor.schema.nodeFromJSON(document.load(value));
      // The same note in a new state (saved together with another change, or read again): only what differs changes.
      const shown = codec.current !== null;
      codec.current = document;
      if (!shown || !follow(editor, loaded)) {
        editor.view.updateState(EditorState.create({doc: loaded, plugins: editor.state.plugins}));
        editor.commands.setMeta("addToHistory", false);
      }
      setLink(null);
    }
    emitted.current = value;
  }, [editor, value]);
  useLayoutEffect(() => {
    if (!editor || !marks) return;
    if (!markKey.get(editor.state)) editor.registerPlugin(marked());
    editor.view.dispatch(editor.state.tr.setMeta(markKey, marks).setMeta("addToHistory", false));
  }, [editor, marks, value]);
  if (!editor) return <p role="status">{tr("Notiz wird geladen …")}</p>;
  const headings: {position: number; title: string; level: number}[] = [];
  editor.state.doc.forEach((node, position) => {
    if (node.type.name === "heading") headings.push({position, title: node.textContent, level: node.attrs.level});
  });
  function button(label: string, icon: React.ReactNode, action: () => unknown, active?: boolean, disabled = false) {
    return <button type="button" title={tr(label)} aria-label={tr(label)} aria-pressed={active}
      disabled={readOnly || disabled} onMouseDown={e => e.preventDefault()} onClick={() => {setError(""); action();}}>{icon}</button>;
  }
  return <div className="note-editor">
    <div className="note-format-bar" role="group" aria-label={tr("Notiz formatieren")}>
      <select aria-label={tr("Textstil")} disabled={readOnly}
        value={editor.isActive("heading") ? String(editor.getAttributes("heading").level) : "0"}
        onChange={e => {
          const level = Number(e.target.value) as 1 | 2 | 3;
          if (level) editor.chain().focus().setHeading({level}).run();
          else editor.chain().focus().setParagraph().run();
        }}>
        <option value="0">{tr("Normaler Text")}</option>
        {[1,2,3,4,5,6].map(n => <option key={n} value={n}>{tr("Überschrift")} {n}</option>)}
      </select>
      {button("Fett", <Bold size={18}/>, () => editor.chain().focus().toggleBold().run(), editor.isActive("bold"))}
      {button("Kursiv", <Italic size={18}/>, () => editor.chain().focus().toggleItalic().run(), editor.isActive("italic"))}
      {button("Unterstrichen", <Underline size={18}/>, () => editor.chain().focus().toggleUnderline().run(), editor.isActive("underline"))}
      <span className="note-toolbar-separator"/>
      {button("Liste", <List size={18}/>, () => editor.chain().focus().toggleBulletList().run(), editor.isActive("bulletList"))}
      {button("Nummerierte Liste", <ListOrdered size={18}/>, () => editor.chain().focus().toggleOrderedList().run(), editor.isActive("orderedList"))}
      {button("Aufgabe", <ListTodo size={18}/>, () => editor.chain().focus().toggleTaskList().run(), editor.isActive("taskList"))}
      {button("Zitat", <Quote size={18}/>, () => editor.chain().focus().toggleBlockquote().run(), editor.isActive("blockquote"))}
      {button("Link bearbeiten", <Link size={18}/>, () => setLink(editor.getAttributes("link").href ?? ""), editor.isActive("link"))}
      {editor.isActive("link") && <button type="button" title={tr("Link öffnen")} aria-label={tr("Link öffnen")} onMouseDown={e => e.preventDefault()} onClick={() => openLink(editor.getAttributes("link").href ?? "")}><ExternalLink size={18}/></button>}
      {button("Tabelle", <Table size={18}/>, () => editor.chain().focus().insertTable({rows: 3, cols: 2, withHeaderRow: true}).run(), undefined, editor.isActive("table"))}
      <span className="note-toolbar-separator"/>
      {button("Rückgängig", <Undo2 size={18}/>, () => editor.chain().focus().undo().run(), undefined, !editor.can().undo())}
      {button("Wiederholen", <Redo2 size={18}/>, () => editor.chain().focus().redo().run(), undefined, !editor.can().redo())}
      <button type="button" aria-pressed={outline} onClick={() => setOutline(!outline)}>{tr("Gliederung")}</button>
    </div>
    {link !== null && <form className="inline-actions note-link-form" onSubmit={e => {
      e.preventDefault(); if (readOnly) return;
      const href = link.trim();
      if (href && !/^(https?:\/\/|mailto:)/i.test(href)) {setError(tr("Bitte eine https://-Adresse oder mailto:-Adresse eingeben.")); return;}
      if (href) {
        if (editor.state.selection.empty && !editor.isActive("link")) editor.chain().focus().insertContent({type: "text", text: href, marks: [{type: "link", attrs: {href}}]}).run();
        else editor.chain().focus().extendMarkRange("link").setLink({href}).run();
      } else editor.chain().focus().extendMarkRange("link").unsetLink().run();
      setError(""); setLink(null);
    }}>
      <label>{tr("Link-Adresse")}<input autoFocus type="text" value={link} onChange={e => setLink(e.target.value)} placeholder="https://" onKeyDown={e => {if(e.key === "Escape") {setLink(null); editor.commands.focus();}}}/></label>
      <button type="submit" disabled={readOnly}>{tr("Übernehmen")}</button>
      <button type="button" onClick={() => {setLink(null); editor.commands.focus();}}>{tr("Abbrechen")}</button>
    </form>}
    {error && <p role="alert">{error}</p>}
    {editor.isActive("table") && <div className="inline-actions note-table-actions" role="group" aria-label={tr("Tabelle bearbeiten")}>
      <button type="button" disabled={readOnly} onClick={() => editor.chain().focus().addRowAfter().run()}>{tr("Zeile hinzufügen")}</button>
      <button type="button" disabled={readOnly} onClick={() => editor.chain().focus().addColumnAfter().run()}>{tr("Spalte hinzufügen")}</button>
      <button type="button" disabled={readOnly} onClick={() => editor.chain().focus().deleteRow().run()}>{tr("Zeile entfernen")}</button>
      <button type="button" disabled={readOnly} onClick={() => editor.chain().focus().deleteColumn().run()}>{tr("Spalte entfernen")}</button>
      <button type="button" disabled={readOnly} onClick={() => editor.chain().focus().deleteTable().run()}>{tr("Tabelle entfernen")}</button>
    </div>}
    {outline && <nav aria-label={tr("Gliederung")} className="note-outline">{headings.length ? headings.map(h =>
      <button type="button" key={h.position} style={{paddingInlineStart: `${h.level}em`}} onClick={() => editor.chain().focus().setTextSelection(h.position + 1).scrollIntoView().run()}>{h.title}</button>
    ) : <p className="muted">{tr("Noch keine Überschriften")}</p>}</nav>}
    <EditorContent editor={editor}/>
    <p className="muted note-writing-hint">{readOnly ? tr("Diese Notiz ist schreibgeschützt.") : tr("Direkt schreiben · Text markieren und oben formatieren")}</p>
  </div>;
}

/** Turns the shown document into `next` by changing only what differs, so the cursor stays where it was and undo
 * still takes back her own typing. False when that would not give exactly `next`. */
function follow(editor: Editor, next: PMNode): boolean {
  // Where a block stood in the stored text (`noteOrigin`) is no difference; it is taken over afterwards.
  const plain = (doc: PMNode) => doc.type.create(doc.attrs,
    doc.content.content.map(node => node.type.create({...node.attrs, noteOrigin: null}, node.content, node.marks)));
  const change = editor.state.tr;
  patch(change, 0, plain(editor.state.doc), plain(next));
  if (!plain(change.doc).eq(plain(next))) return false;
  change.doc.forEach((_node, at, index) => { change.setNodeMarkup(at, undefined, next.child(index).attrs); });
  editor.view.dispatch(change.setMeta("addToHistory", false).setMeta("preventUpdate", true));
  return true;
}

/** Turns the content of `from`, which begins at `at`, into that of `to`: blocks both have stay untouched, a changed
 * list or item is compared inside, and text only where it differs. So a change above and one below her cursor leave
 * it where it is. Done from the end, so that the positions before stay. */
function patch(change: Transaction, at: number, from: PMNode, to: PMNode) {
  if (from.inlineContent) {
    const start = from.content.findDiffStart(to.content);
    if (start === null) return;
    let {a, b} = from.content.findDiffEnd(to.content)!;
    const overlap = start - Math.min(a, b);
    if (overlap > 0) { a += overlap; b += overlap; }
    change.replace(at + start, at + a, to.slice(start, b));
    return;
  }
  const old = from.content.content, next = to.content.content;
  // The longest run of blocks both have, in order.
  const common = Array.from({length: old.length + 1}, () => new Array<number>(next.length + 1).fill(0));
  for (let i = old.length - 1; i >= 0; i--) for (let j = next.length - 1; j >= 0; j--)
    common[i][j] = old[i].eq(next[j]) ? common[i + 1][j + 1] + 1 : Math.max(common[i + 1][j], common[i][j + 1]);
  const places = [at];
  for (const node of old) places.push(places.at(-1)! + node.nodeSize);
  const differing: [number, number, number, number][] = [];
  for (let i = 0, j = 0; i < old.length || j < next.length;) {
    if (i < old.length && j < next.length && old[i].eq(next[j])) { i++; j++; continue; }
    const from = [i, j];
    while (i < old.length || j < next.length) {
      if (i < old.length && j < next.length && old[i].eq(next[j])) break;
      if (j >= next.length || i < old.length && common[i + 1][j] >= common[i][j + 1]) i++; else j++;
    }
    differing.push([from[0], i, from[1], j]);
  }
  for (const [i, iEnd, j, jEnd] of differing.reverse()) {
    if (iEnd - i === jEnd - j && old.slice(i, iEnd).every((node, k) => node.type === next[j + k].type && !node.isLeaf && !node.isAtom)) {
      for (let k = iEnd - i - 1; k >= 0; k--) {
        patch(change, places[i + k] + 1, old[i + k], next[j + k]);
        if (!old[i + k].sameMarkup(next[j + k])) change.setNodeMarkup(places[i + k], undefined, next[j + k].attrs, next[j + k].marks);
      }
    } else change.replaceWith(places[i], places[iEnd], next.slice(j, jEnd));
  }
}

const markKey = new PluginKey<Mark[]>("note-by");
/** The words of a line or a paragraph without the signs Markdown puts around them. */
const words = (text: string) => text.replace(/^\s*(?:>\s*)*(?:(?:[-*+]|\d+[.)])\s+(?:\[[ xX]\]\s+)?|#{1,6}\s+)?/, "")
  .replace(/\[([^\]]*)\]\([^)]*\)/g, "$1").replace(/<\/?u>|[*_`~\\|]/g, "").trim();
/** Names at the paragraphs somebody else wrote last. They are no part of the note. */
const marked = () => new Plugin<Mark[]>({
  key: markKey,
  state: {init: () => [], apply: (change, marks) => change.getMeta(markKey) ?? marks},
  props: {
    decorations(state) {
      const by = new Map(markKey.getState(state)!.map(mark => [words(mark.line), mark.by]));
      if (!by.size) return null;
      const found: Decoration[] = [];
      state.doc.descendants((node, at) => {
        if (!node.isTextblock) return true;
        const name = by.get(words(node.textContent));
        if (name) found.push(Decoration.node(at, at + node.nodeSize, {"data-by": name}));
        return false;
      });
      return DecorationSet.create(state.doc, found);
    },
  },
});

/** A Lumen link (`?app=…`, for example back to a recording) opens here; any other web or mail link in a new tab. */
function openLink(href: string) {
  const url = new URL(href, location.href);
  if (url.origin === location.origin) location.assign(url.href);
  else if (["https:", "http:", "mailto:"].includes(url.protocol)) window.open(url.href, "_blank", "noopener,noreferrer");
}
