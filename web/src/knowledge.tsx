import {liveRefresh} from "./live-refresh";
import { NoteCapture } from "./note-capture";
import { NoteConnections, SystemTasks } from "./note-connections";
import { InChat } from "./chat-links";
import { NoteColumns } from "./note-columns";
import { NoteDiscuss } from "./note-discuss";
import { NoteRecovery, type RecoveryLocation } from "./note-recovery";
import { NoteEditor } from "./note-editor";
import { noteSummary } from "./note-rich-document";
import { NoteTagsEditor } from "./note-tags-editor";
import { tr, locale } from "./i18n";
import { drop, editNote, flushNote, heldNote, watchNotes, type SaveState, type Send } from "./note-save";
import { SaveStatus, UnsavedText } from "./note-status";
import { flushSync } from "react-dom";
import "./knowledge.css";
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  Plus,
  BookOpen,
  Save,
  Trash2,
  Folder,
  Brain,
  LockKeyhole,
  Unlock,
  Ellipsis,
  Search,
  History,
  ShieldCheck,
  Check,
  ListTodo,
  MessageCircle,
  Download,
  Pencil,
} from "lucide-react";
import { api } from "./api";
import { gone, lastRead } from "./read-requests";
import { Empty, PageTitle } from "./ui";
import { MemorySearchStatus } from "./memory-search";
import { KnowledgePermissions } from "./knowledge-permissions";
import { MemoryPreferences } from "./memory-preferences";
import { MemoryReview } from "./memory-review";
import { Menu, menuBelow, type MenuTarget } from "./menu";
const memoryCategories: Record<string, string> = {profile: "Über dich", correction: "Korrekturen", solution: "Anleitungen", preference: "Vorlieben", fact: "Fakten", decision: "Entscheidungen"};
type Action = (fn: () => Promise<unknown>) => Promise<void>;
type Point = { line: number; text: string };
type Collection = { name: string; count: number; app_tasks?: number; can_write?: boolean };
export type Doc = {
  id: string;
  can_write: boolean;
  title: string;
  body: string;
  tags?: string[];
  checklist?: { done: number; total: number; open: Point[] };
  revision: number;
  confirmed: boolean;
  source_task?: string | null;
  kind: string;
  collection: string;
  memory_meta?: {kind?: string; correction?: boolean; source?: string};
  ai_allowed: boolean;
  ai_override: boolean | null;
  updated: string;
};
/** Only what she changed goes out beside title and text: a window that is behind takes nothing back. */
const sendNote: Send = (base, sent, operation) => {
  const changed = (key: "collection" | "ai_override" | "confirmed") => sent[key] === base[key] ? undefined : sent[key];
  return api("/documents/" + base.id, {
    revision: base.revision, title: sent.title, body: sent.body, base: {title: base.title, body: base.body},
    collection: changed("collection"), ai_override: changed("ai_override"), confirmed: changed("confirmed"),
    operation_id: operation,
  }, "PATCH", undefined, {keepalive: true});
};
/** A read that left before her own save answers must not put the older state back into the editor. */
const newer = (next: Doc | null) => (now: Doc | null) => next && now?.id === next.id && next.revision < now.revision ? now : next;
function day(value: string) {
  const date = new Date(value);
  return date.toDateString() === new Date().toDateString() ? tr("Heute")
    : date.toLocaleDateString(locale(), { day: "2-digit", month: "2-digit" });
}
export function Documents({
  action,
  onDirty,
  initial,
  navigate,
  mode = "note",
}: {
  canCreate: boolean;
  mode?: "note" | "memory";
  action: Action;
  onDirty: (dirty: boolean) => void;
  initial: RecoveryLocation | null;
  navigate: (where: RecoveryLocation | null) => void;
}) {
  const kind = mode;
  const [collectionsOpen, setCollectionsOpen] = useState(false);
  const [account, setAccount] = useState<{can_create: boolean} | null>(null);
  const [docs, setDocs] = useState<Doc[]>([]),
    [doc, setDoc] = useState<Doc | null>(null),
    [dirty, setDirty] = useState(false),
    [q, setQ] = useState(""),
    [collection, setCollection] = useState<string | null>(null),
    [collections, setCollections] = useState<Collection[]>([]),
    [newCollection, setNewCollection] = useState<string | null>(null),
    [refresh, setRefresh] = useState(0),
    [busy, setBusy] = useState(false),
    [loading, setLoading] = useState(false),
    [more, setMore] = useState(false),
    [view, setView] = useState<"notes" | "points">("notes"),
    // Items ticked in the open-items view stay listed until the view is left.
    [ticked, setTicked] = useState<Record<string, { revision: number; points: Point[] }>>({}),
    [ticking, setTicking] = useState<{ id: string; line: number; done: boolean } | null>(null),
    [menu, setMenu] = useState<MenuTarget | null>(null),
    [discuss, setDiscuss] = useState(false);
  const summaries = useMemo(() => new Map(docs.map(item => [item.id, noteSummary(item.body)])), [docs]);
  const readOnly = doc?.can_write !== true;
  const canCreate = account?.can_create === true;
  const collectionDoc = collection ? docs.find(item => item.collection === collection) ?? (doc?.collection === collection ? doc : null) : null;
  const editable = (name: string) => collections.find(row => row.name === name)?.can_write === true
    || docs.some(item => item.collection === name && item.can_write) || (doc?.collection === name && doc.can_write);
  const selectFirstNote = useRef(true);
  const selectedNote = useRef(doc);
  selectedNote.current = doc;
  const editing = useRef(false);
  editing.current = dirty || busy;
  // The last state the server confirmed for the open entry: what she typed on.
  const saved = useRef(doc);
  if (!dirty) saved.current = doc;
  // How far the open note's own saving is (`note-save`); a memory entry is saved by its button.
  const [saving, setSaving] = useState<{state: SaveState; error: string}>({state: "saved", error: ""});
  // The entry whose save was refused, and her own text once the current state took its place in the editor.
  const [refused, setRefused] = useState(""),
    [kept, setKept] = useState<{ id: string; text: string } | null>(null);
  const list = useRef<HTMLDivElement>(null), shown = useRef(""), discussButton = useRef<HTMLButtonElement>(null);

  const query = new URLSearchParams({ kind, q });
  if (kind === "note" && collection !== null)
    query.set("collection", collection);
  // The tasks of the Infrastructure app are listed there; a search still finds them.
  if (kind === "note") query.set("tasks", "app");
  if (kind === "memory" && collection !== null) query.set("memory_category", collection);
  const stuck = dirty && (saving.state === "refused" || saving.state === "ended");
  // Not an ordinary effect: that one reaches the shell a render later, and a "Zurück" arriving in between would leave unasked.
  // A note on its way is not held up: it is saved also after leaving.
  const unsaved = (kind === "note" ? stuck : dirty) || !!kept;
  useLayoutEffect(() => {
    onDirty(unsaved);
    return () => onDirty(false);
  }, [unsaved, onDirty]);
  const load = async () => setRefresh((n) => n + 1);
  useEffect(() => watchNotes((id, held, answered) => {
    const show = () => {
      if (held.state === "saved") setDocs(rows => rows.map(row => row.id === id ? held.draft as Doc : row));
      if (selectedNote.current?.id !== id) return;
      setDoc(held.draft as Doc);
      setDirty(held.state !== "saved");
      setSaving({state: held.state, error: held.error});
    };
    if (answered) flushSync(show); else show();
  }), []);
  // A note opened again with a save still on its way shows her draft, not what the server has so far.
  useLayoutEffect(() => {
    const held = kind === "note" && doc ? heldNote(doc.id) : undefined;
    if (kind !== "note") return;
    setDirty(!!held);
    setSaving({state: held?.state ?? "saved", error: held?.error ?? ""});
    if (held) setDoc(held.draft as Doc);
  }, [kind, doc?.id]);
  /** She changed the open entry. A note saves itself; a memory entry waits for its button. */
  function change(next: Doc) {
    setDoc(next);
    if (kind !== "note") setDirty(true);
    else editNote(saved.current?.id === next.id ? saved.current : doc!, next, sendNote);
  }
  useEffect(() => {
    let active = true;
    // The previous list stays in place until the new one has arrived; one last read for this selection shows at once.
    const known = lastRead<Doc[]>("/documents?" + query), folders = lastRead<Collection[]>("/note-collections?tasks=app"),
      profile = lastRead<{can_create: boolean}>("/me");
    // The entry opened from it gives way to what the server says now, unless it was edited meanwhile.
    let opened: Doc | undefined;
    if (known && folders && profile) {
      setAccount(profile); setDocs(known); setCollections(folders); setMore(known.length === 100);
      if (!selectedNote.current && selectFirstNote.current && !initial) { opened = known[0]; setDoc(opened ?? null); }
    }
    setLoading(true);
    action(async () => {
      try {
        const [items, folders, profile] = await Promise.all([
          api<Doc[]>("/documents?" + query),
          api<Collection[]>("/note-collections?tasks=app"),
          api<{can_create: boolean}>("/me"),
        ]);
        if (active) {
          setAccount(profile);
          setDocs(items);
          setDoc((current) => current && current === opened ? items.find(item => item.id === current.id) ?? items[0] ?? null
            : current ?? (selectFirstNote.current ? items[0] : null) ?? null);
          setCollections(folders);
          setMore(items.length === 100);
          const selection = kind + "\n" + collection + "\n" + q;
          if (shown.current !== selection) list.current?.scrollTo({ top: 0 });
          shown.current = selection;
        }
      } catch (error) {
        if (active && gone(error)) { setDocs([]); setDoc(null); setCollections([]); }
        throw error;
      } finally {
        if (active) setLoading(false);
      }
    });
    return () => {
      active = false;
    };
  }, [kind, collection, q, refresh]);
  useEffect(() => {
    let active = true, pending = false;
    const poll = async () => {
      if (pending || editing.current || document.hidden) return;
      pending = true;
      try {
        const [items, folders, profile] = await Promise.all([
          api<Doc[]>("/documents?" + query),
          api<Collection[]>("/note-collections?tasks=app"),
          api<{can_create: boolean}>("/me"),
        ]);
        const selected = selectedNote.current;
        let current = selected ? items.find(item => item.id === selected.id) : selectFirstNote.current ? items[0] : undefined;
        if (selected && !current) {
          try { current = await api<Doc>("/documents/" + selected.id); }
          catch (error) { if (![403,404].includes((error as {status?:number}).status ?? 0)) throw error; }
        }
        if (!active || editing.current || selectedNote.current?.id !== selected?.id) return;
        setAccount(profile);
        setDocs(items);
        setCollections(folders);
        setDoc(newer(current ?? null));
      } catch {
        // Keep the visible content and draft; normal user actions report errors.
      } finally { pending = false; }
    };
    const stop = liveRefresh(poll, 5000, kind => kind === "reset" || /^(document|collection|knowledge)\./.test(kind));
    window.addEventListener("focus", poll);
    return () => { active = false; stop(); window.removeEventListener("focus", poll); };
  }, [kind, collection, q]);
  const requestedId = initial && [kind, "note_versions"].includes(initial.kind) ? initial.id : null;
  useEffect(() => {
    if (!requestedId) {
      if (!initial && !selectFirstNote.current) {
        setDoc(null);
        setDirty(false);
      }
      return;
    }
    // Once a link selects an entry, returning to the list must survive a refresh.
    selectFirstNote.current = false;
    if (selectedNote.current?.id === requestedId) return;
    let active = true;
    action(async () => {
      const next = await api<Doc>("/documents/" + encodeURIComponent(requestedId));
      if (active && next.kind === kind) { setDoc(next); setDirty(false); }
    });
    return () => { active = false; };
  }, [kind, requestedId, initial?.kind]);
  const knownWritable = doc?.can_write || collections.some(row => row.can_write) || docs.some(row => row.can_write);
  const [hasDeletedNote, setHasDeletedNote] = useState(false);
  useEffect(() => {
    setHasDeletedNote(false);
    if (kind !== "note" || knownWritable || !account) return;
    // After deleting the last editable note the server still knows who may restore it.
    const ctl = new AbortController();
    void api<Doc[]>("/notes/trash?writable=true", undefined, "GET", ctl.signal)
      .then(rows => setHasDeletedNote(rows.some(row => row.can_write)))
      .catch(() => {});
    return () => ctl.abort();
  }, [kind, Boolean(account), knownWritable, refresh]);
  const trashAllowed = knownWritable || hasDeletedNote;
  const trashButton = useRef<HTMLButtonElement>(null);
  const moreButton = useRef<HTMLButtonElement>(null);
  const recovery = kind === "note" && initial &&
    ((initial.kind === "note_trash" && trashAllowed) ||
     (initial.kind === "note_versions" && doc?.id === initial.id && doc.can_write)) ? initial : null;
  function choose(next: Doc | null) {
    if (next?.id === doc?.id) return;
    if ((kind === "note" ? !!kept : unsaved) && !confirm(tr("Ungespeicherte Änderungen verwerfen?"))) return;
    setDoc(next);
    setDirty(false);
    setKept(null);
  }
  async function mutate(fn: () => Promise<void>) {
    setBusy(true);
    try {
      await action(fn);
    } finally {
      setBusy(false);
    }
  }
  useEffect(() => {
    const prevent = (e: BeforeUnloadEvent) => {
      if (unsaved) e.preventDefault();
    };
    window.addEventListener("beforeunload", prevent);
    return () => window.removeEventListener("beforeunload", prevent);
  }, [unsaved]);
  // Only the list follows the selection: the open entry and its draft stay as they are.
  function selectCollection(next: string | null) {
    if (next === collection && !q) return;
    setCollection(next);
    setQ("");
    setTicked({});
  }
  /** Reads the open entry again after something outside its editor changed it. */
  async function reopen() {
    const id = selectedNote.current?.id;
    if (!id || editing.current) return;
    try {
      const next = await api<Doc>("/documents/" + id);
      if (selectedNote.current?.id === id && !editing.current) setDoc(newer(next));
    } catch {
      // The regular refresh reports an entry that is gone.
    }
  }
  const save = () =>
    mutate(async () => {
      if (!doc) return;
      const typedOn = saved.current?.id === doc.id ? saved.current : doc;
      const category = (entry: Doc) => entry.memory_meta?.kind || "fact";
      try {
        const updated = await api("/documents/" + doc.id, {
          revision: typedOn.revision, title: doc.title, body: doc.body,
          // A memory's confirmation is always said: an edit without it would take it away.
          confirmed: doc.confirmed,
          memory_kind: category(doc) !== category(typedOn) ? category(doc) : undefined,
        }, "PATCH");
        setDoc(updated);
        setDirty(false);
        setRefused("");
      } catch (error) {
        if ((error as { status?: number }).status === 409) setRefused(doc.id);
        throw error;
      }
      await load();
    });
  /** After a refused save: the current state takes the editor, her own text stays beside it to take over by hand. */
  const loadCurrent = () =>
    mutate(async () => {
      if (!doc) return;
      const now = await api<Doc>("/documents/" + doc.id);
      const own = (doc.title === now.title ? "" : doc.title + "\n\n") + doc.body;
      setKept({ id: doc.id, text: kept?.id === doc.id ? kept.text + "\n\n" + own : own });
      drop(doc.id, now);
      setDoc(now);
      setDirty(false);
      setRefused("");
    });
  const create = () =>
    mutate(async () => {
      if (kind !== "note" && dirty && !confirm(tr("Ungespeicherte Änderungen verwerfen?"))) return;
      const created = await api("/documents", {
        kind,
        memory_kind: kind === "memory" && collection && ["fact","preference","decision","solution"].includes(collection) ? collection : undefined,
        collection: kind === "note" ? collection || "" : undefined,
        title: kind === "memory" ? tr("Neuer Gedächtnis-Eintrag") : tr("Neue Notiz"),
      });
      setDoc(created);
      setDirty(false);
      setQ("");
      setView("notes");
      await load();
    });
  /** The owner of a shared collection is named through one of its notes. */
  async function collectionTarget(name: string) {
    const known = docs.find(item => item.collection === name) ?? (doc?.collection === name ? doc : undefined);
    const id = known?.id ?? (await api<Doc[]>("/documents?" + new URLSearchParams({ kind, q: "", collection: name, ...(kind === "note" && { tasks: "app" }) })))[0]?.id;
    return id ? "?document_id=" + id : "";
  }
  const renameCollection = (name: string) => {
    const target = prompt(tr("Neuer Name oder Pfad der Sammlung"), name);
    if (!target || target === name) return;
    void mutate(async () => {
      const renamed = await api("/note-collections" + await collectionTarget(name), { collection: name, target }, "PATCH");
      if (collection === name) setCollection(renamed.name);
      await reopen();
      await load();
    });
  };
  const removeCollection = (name: string) =>
    mutate(async () => {
      await api("/note-collections" + await collectionTarget(name), { collection: name }, "DELETE");
      if (collection === name) setCollection(null);
      await load();
    });
  const tick = (item: Doc, point: Point, done: boolean) => {
    setTicking({ id: item.id, line: point.line, done });
    void action(async () => {
      try {
        const updated = await api<Doc>("/notes/" + item.id + "/checklist", { revision: item.revision, line: point.line, done });
        setDocs(rows => rows.map(row => row.id === updated.id ? updated : row));
        // A draft in the editor stays: saving it keeps the tick beside it.
        if (selectedNote.current?.id === updated.id && !editing.current) setDoc(updated);
        setTicked(old => {
          const kept = (old[item.id]?.revision === item.revision ? old[item.id].points : []).filter(row => row.line !== point.line);
          return { ...old, [item.id]: { revision: updated.revision, points: done ? [...kept, point] : kept } };
        });
      } catch (error) {
        await load();
        throw error;
      } finally {
        setTicking(null);
      }
    });
  };
  const Columns = kind === "note" ? NoteColumns : "div";
  const shared = doc && doc.confirmed;
  const named = collections.filter(row => row.name);
  const total = collections.reduce((sum, row) => sum + row.count, 0);
  const heading = collection === null ? tr(kind === "note" ? "Alle Notizen" : "Alle Gedächtnis-Einträge")
    : kind === "memory" ? tr(memoryCategories[collection] || "Alle Gedächtnis-Einträge") : collection || tr("Ohne Sammlung");
  const count = kind !== "note" ? undefined : collection === null ? total : collections.find(row => row.name === collection)?.count ?? 0;
  const openPoints = docs.reduce((sum, item) => sum + (item.checklist?.open.length ?? 0), 0);
  const groups = view === "points" ? docs.map(item => ({
    item,
    points: [
      ...(item.checklist?.open ?? []).map(point => ({ ...point, done: false })),
      ...(ticked[item.id]?.revision === item.revision ? ticked[item.id].points : []).map(point => ({ ...point, done: true })),
    ].sort((a, b) => a.line - b.line),
  })).filter(group => group.points.length) : [];
  // Without an own rule the note follows its collection; a pending move makes that unknown until saved.
  const access = !doc ? null : doc.ai_override ?? (saved.current && saved.current.ai_override == null && saved.current.collection === doc.collection ? saved.current.ai_allowed : null);
  const accessText = tr(access === null ? "Regel der Sammlung" : access ? "Lumen darf lesen" : "Für Lumen gesperrt");
  const collectionRow = (value: string | null, label: string, icon: ReactNode, amount?: number) => (
    <div className={"knowledge-collection" + (collection === value ? " active" : "")} key={value ?? "\0"}>
      <button
        aria-current={collection === value ? "page" : undefined}
        disabled={busy}
        title={label}
        onClick={() => selectCollection(value)}
      >
        {icon}
        <span>{label}</span>
        {amount !== undefined && <small>{amount}</small>}
      </button>
      {kind === "note" && value && editable(value) && (
        <button className="knowledge-icon" disabled={busy} aria-haspopup="menu" aria-expanded={menu?.id === "collection:" + value}
          aria-label={tr("Sammlung verwalten") + ": " + value} title={tr("Sammlung verwalten")}
          onClick={e => setMenu(menuBelow("collection:" + value, e.currentTarget))}><Ellipsis size={16} /></button>
      )}
    </div>
  );
  const managed = menu?.id.startsWith("collection:") ? menu.id.slice(11) : null;
  return (
    <>
      <PageTitle
        eyebrow={kind === "memory" ? tr("GEDANKEN, DIE BLEIBEN") : ""}
        title={tr(kind === "memory" ? "Lumen Gedächtnis" : "Lumen Notes")}
      />
      {kind === "memory" && <><MemoryPreferences /><details className="card"><summary>{tr("Suche und Leistung")}</summary><MemorySearchStatus /></details></>}
      {kind === "memory" && canCreate && <MemoryReview
        disabled={dirty || busy} changed={() => { setDoc(null); void load(); }} />}
      <Columns className="knowledge-layout" data-lumen-notes-busy={kind === "note" && busy}>
        <nav
          id={kind === "note" ? "notes-navigation-pane" : undefined}
          className={"knowledge-navigation" + (collectionsOpen ? " is-open" : "")}
          aria-label={tr("Bereiche und Sammlungen")}
        >
          {kind === "note" && <button className="knowledge-collections-toggle" aria-expanded={collectionsOpen}
            aria-controls="note-collections" onClick={() => setCollectionsOpen(open => !open)}>
            <Folder size={16}/>{tr("Sammlungen")}
          </button>}
          <div id={kind === "note" ? "note-collections" : undefined} className="knowledge-collections">
          {kind === "memory" && <p className="knowledge-caption"><Brain size={16} />{tr("Was Lumen über dich weiß")}</p>}
          {newCollection === null ? (
            <div className="knowledge-caption">
              <h2>{kind === "note" ? tr("Sammlungen") : tr("Gedächtnis")}</h2>
              {kind === "note" && canCreate && (
                <button className="knowledge-icon" disabled={busy} aria-label={tr("Neue Sammlung")} title={tr("Neue Sammlung")}
                  onClick={() => setNewCollection("")}><Plus size={16} /></button>
              )}
            </div>
          ) : (
            <form
              className="knowledge-caption"
              onSubmit={(e) => {
                e.preventDefault();
                if (!newCollection.trim()) return;
                void mutate(async () => {
                  const folder = await api("/note-collections", { collection: newCollection.trim() });
                  setNewCollection(null);
                  selectCollection(folder.name);
                  await load();
                });
              }}
            >
              <input
                autoFocus
                required
                maxLength={200}
                disabled={busy}
                aria-label={tr("Name der Sammlung")}
                placeholder={tr("Name der Sammlung")}
                title={tr("Eingabetaste legt die Sammlung an, Escape bricht ab.")}
                value={newCollection}
                onChange={(e) => setNewCollection(e.target.value)}
                onKeyDown={(e) => { if (e.key === "Escape") setNewCollection(null); }}
                onBlur={() => { if (!busy) setNewCollection(null); }}
              />
            </form>
          )}
          <div className="knowledge-collection-list">
            {collectionRow(null, kind === "note" ? tr("Alle Notizen") : tr("Alle Gedächtnis-Einträge"), <BookOpen size={16} />, kind === "note" ? total : undefined)}
            {kind === "note" && trashAllowed && <div className="knowledge-collection"><button ref={trashButton} type="button" disabled={busy}
              onClick={() => navigate({kind:"note_trash", id:""})}><Trash2 size={16}/><span>{tr("Papierkorb")}</span></button></div>}
            {kind === "memory" && Object.entries(memoryCategories).map(([key, title]) => collectionRow(key, tr(title), <Brain size={16} />))}
            {kind === "note" && collectionRow("", tr("Ohne Sammlung"), <Folder size={16} />, collections.find(row => !row.name)?.count ?? 0)}
            {kind === "note" && named.map(row => collectionRow(row.name, row.name, <Folder size={16} />, row.count))}
          </div>
          </div>
        </nav>
        <section
          id={kind === "note" ? "notes-list-pane" : undefined}
          className="knowledge-notes"
          aria-label={kind === "note" ? tr("Notizliste") : tr("Gedächtnis-Einträge")}
        >
          <div className="knowledge-search">
            <Search size={16} />
            <input
              aria-label={tr(kind === "memory" ? "Gedächtnis-Einträge finden" : "Notizen finden")}
              placeholder={tr(kind === "memory" ? "Gedächtnis-Einträge finden …" : "Text oder #tags suchen …")}
              aria-describedby={kind === "note" ? "note-tag-search-hint" : undefined}
              value={q}
              disabled={busy}
              maxLength={200}
              onChange={(e) => { setQ(e.target.value); setTicked({}); }}
            />
            {kind === "note" && <small id="note-tag-search-hint">{tr("Mehrere #tags müssen alle passen. Untertags werden mitgefunden.")}</small>}
          </div>
          <div className="knowledge-list-heading">
            <h2 title={heading}>{heading}</h2>
            {count !== undefined && <span className="knowledge-count">{count}</span>}
            {kind === "note" && collection && editable(collection) && <KnowledgePermissions key={(collectionDoc?.id ?? "personal") + collection}
              documentId={collectionDoc?.id} collection={collection} disabled={busy} action={action}
              changed={() => { void reopen(); void load(); }} />}
            <span className="knowledge-new">
              <button
                className="primary"
                aria-label={kind === "note" ? tr("Neue Notiz") : tr("Neuer Gedächtnis-Eintrag")}
                disabled={!canCreate || busy}
                onClick={create}
              >
                <Plus size={16} />
                {tr("Neu")}
              </button>
              {kind === "note" && <NoteCapture disabled={!canCreate || busy} collection={collection ?? ""}
                failed={message => void action(() => Promise.reject(Error(message)))}
                created={next => { setDoc(next); setDirty(false); setView("notes"); void load(); }}/>}
            </span>
          </div>
          {kind === "note" && <div className="knowledge-views">
            <div className="knowledge-segment" role="group" aria-label={tr("Ansicht der Liste")}>
              <button aria-pressed={view === "notes"} onClick={() => { setView("notes"); setTicked({}); }}>{tr("Notizen")}</button>
              <button aria-pressed={view === "points"} onClick={() => { setView("points"); setTicked({}); list.current?.scrollTo({ top: 0 }); }}>
                {tr("Offene Punkte")} <b>{openPoints}</b></button>
            </div>
            <span className="knowledge-sort">{tr(view === "notes" ? "Neueste zuerst" : "Nach Notiz")}</span>
          </div>}
          <div ref={list} className="knowledge-note-list" aria-busy={loading}>
            {loading && docs.length === 0 && (
              <p role="status" className="muted">
                {tr(kind === "memory" ? "Gedächtnis-Einträge werden geladen …" : "Notizen werden geladen …")}
              </p>
            )}
            {!loading && docs.length === 0 && (
              <p className="muted">{tr(kind === "memory" ? "Keine Gedächtnis-Einträge in dieser Auswahl." : "Keine Notizen in dieser Auswahl.")}</p>
            )}
            {view === "notes" && docs.map((d) => (
              <button
                className={d.id === doc?.id ? "doc-row active" : "doc-row"}
                key={d.id}
                disabled={busy}
                aria-pressed={d.id === doc?.id}
                onClick={() => choose(d)}
              >
                <span><strong>{d.title}</strong><time dateTime={d.updated}>{day(d.updated)}</time></span>
                <span className="knowledge-preview">{summaries.get(d.id) || tr("Noch ohne Inhalt")}</span>
                {kind === "memory"
                  ? <span className="knowledge-meta">{d.confirmed ? <Unlock size={13} /> : <LockKeyhole size={13} />}{d.confirmed ? tr("Für Lumen freigegeben") : tr("Noch nicht für Lumen freigegeben")}</span>
                  : <span className="knowledge-meta">
                      <span><Folder size={13} />{d.collection || tr("Ohne Sammlung")}</span>
                      {!!d.tags?.length && <span aria-label={tr("Tags")}>{d.tags.map(tag => "#" + tag).join(" ")}</span>}
                      {!!d.checklist?.total && <span><ListTodo size={13} />{d.checklist.done} {tr("von")} {d.checklist.total} {tr("erledigt")}</span>}
                    </span>}
              </button>
            ))}
            {view === "points" && docs.length > 0 && groups.length === 0 && (
              <p className="muted">{tr("Keine offenen Punkte in dieser Auswahl.")}</p>
            )}
            {groups.map(({ item, points }) => (
              <div className="knowledge-points" role="group" aria-label={item.title} key={item.id}>
                <button disabled={busy} onClick={() => choose(item)}><BookOpen size={14} />{item.title} · {item.collection || tr("Ohne Sammlung")}</button>
                {points.map(point => (
                  <label className={point.done ? "done" : undefined} key={point.line}>
                    <input type="checkbox" checked={ticking?.id === item.id && ticking.line === point.line ? ticking.done : point.done}
                      disabled={!item.can_write || busy || ticking?.id === item.id || (dirty && item.id === doc?.id)}
                      onChange={e => tick(item, point, e.target.checked)} />
                    <span>{point.text}</span>
                  </label>
                ))}
              </div>
            ))}
            {groups.length > 0 && <p className="muted">{tr("Leere Kästchen aus Vorlagen zählen nicht.")}</p>}
            {more && (
              <button
                disabled={loading || busy}
                onClick={() =>
                  mutate(async () => {
                    const items = await api<Doc[]>(
                      "/documents?" + query + "&offset=" + docs.length,
                    );
                    setDocs([...docs, ...items]);
                    setMore(items.length === 100);
                  })
                }
              >
                {tr(kind === "memory" ? "Weitere Gedächtnis-Einträge laden" : "Weitere Notizen laden")}
              </button>
            )}
          </div>
        </section>
        {doc ? (
          <section
            className="editor knowledge-editor"
            data-document-id={doc.id}
            aria-busy={busy}
            aria-label={
              kind === "note"
                ? tr("Geöffnete Notiz")
                : tr("Geöffneter Gedächtnis-Eintrag")
            }
          >
            <div className="knowledge-note-heading">
            <div className="knowledge-editor-heading">
              {kind === "memory"
                ? <span className="knowledge-location">{tr(memoryCategories[doc.memory_meta?.kind || "fact"] || "Gedächtnis")}</span>
                : <button className="knowledge-location" disabled={readOnly || busy} aria-haspopup="menu" aria-expanded={menu?.id === "move"}
                    aria-label={tr("Verschieben nach") + ": " + (doc.collection || tr("Ohne Sammlung"))} title={tr("Verschieben nach") + " …"}
                    onClick={e => setMenu(menuBelow("move", e.currentTarget))}><Folder size={14} /><span>{doc.collection || tr("Ohne Sammlung")}</span></button>}
              {kind === "memory" && <button
                className="knowledge-chip"
                aria-pressed={!!shared}
                disabled={readOnly || busy}
                aria-label={tr("Für Lumen und meine verbundenen Geräte freigeben")}
                title={tr("Änderungen mit Speichern übernehmen.")}
                onClick={() => change({ ...doc, confirmed: !doc.confirmed })}
              >
                {shared ? <Unlock size={14} /> : <LockKeyhole size={14} />}
                {shared
                  ? tr("Für Lumen freigegeben")
                  : tr("Für Lumen gesperrt")}
              </button>}
              {kind === "note" && <button className="knowledge-chip" disabled={readOnly || busy} aria-haspopup="menu" aria-expanded={menu?.id === "access"}
                aria-label={tr("KI-Zugriff auf diese Notiz") + ": " + accessText}
                onClick={e => setMenu(menuBelow("access", e.currentTarget))}>
                {access === false ? <LockKeyhole size={14} /> : <ShieldCheck size={14} />}{accessText}
              </button>}
              {kind === "note" && <button ref={discussButton} className="secondary" aria-expanded={discuss} aria-label={tr("Mit Lumen besprechen")}
                title={tr("Mit Lumen besprechen")} onClick={() => setDiscuss(open => !open)}>
                <MessageCircle size={16} /><span>{tr("Mit Lumen besprechen")}</span>
              </button>}
              <button ref={moreButton} className="knowledge-icon" aria-haspopup="menu" aria-expanded={menu?.id === "more"} aria-label={tr("Mehr")} title={tr("Mehr")}
                onClick={e => setMenu(menuBelow("more", e.currentTarget))}><Ellipsis size={18} /></button>
            </div>
            <input
              aria-label={tr("Notiztitel")}
              className="title-input"
              value={doc.title}
              maxLength={200}
              readOnly={readOnly || busy}
              onChange={(e) => change({ ...doc, title: e.target.value })}
            />
            {kind === "note" && <NoteTagsEditor compact key={doc.id} value={doc.body} readOnly={readOnly || busy} onChange={body => change({...doc, body})}/>}
            </div>
            {kind === "note" && doc.collection === "Infrastruktur" && <SystemTasks key={"system:" + doc.id} id={doc.id} revision={doc.revision}/>}
            <NoteConnections key={"connections:" + doc.id} id={doc.id} revision={doc.revision}/>
            {kind === "note" && <InChat closed kind="note" id={doc.id} title={doc.title}/>}
            {kind === "memory" && <InChat closed share={false} kind="memory" id={doc.id} title={doc.title}/>}
            <NoteEditor key={"editor:" + doc.id}
              value={doc.body}
              readOnly={readOnly || busy}
              onChange={(body) => change({ ...doc, body })}
            />
            {kind === "memory" && <label>{tr("Kategorie")}
              <select disabled={readOnly || busy} value={doc.memory_meta?.kind || "fact"}
                onChange={e => change({...doc, memory_meta: {...doc.memory_meta, kind:e.target.value}})}>
                {["fact","preference","decision","solution"].map(key => <option key={key} value={key}>{tr(memoryCategories[key])}</option>)}
              </select>
            </label>}
            {kind === "memory" && (
              <p className="muted">
                {doc.source_task
                  ? tr("Herkunft: Lumen · Auftrag ") +
                    doc.source_task.slice(0, 8)
                  : tr("Herkunft: von dir eingetragen")}
              </p>
            )}
            <div className="knowledge-save">
              <p className="muted">
                <SaveStatus state={!dirty ? "saved" : kind !== "note" ? "typed" : doc.title.trim() ? saving.state : "untitled"}
                  error={saving.error} revision={doc.revision}/>
                {" · "}{tr("Geändert: ")}
                <time dateTime={doc.updated}>
                  {new Date(doc.updated).toLocaleString(locale())}
                </time>
              </p>
              {(kind === "note" ? stuck && saving.state === "refused" : refused === doc.id && dirty)
                && <button className="secondary" disabled={busy} onClick={loadCurrent}>{tr("Aktuellen Stand laden")}</button>}
              {kind === "memory" && <button
                className="primary"
                disabled={readOnly || busy || !dirty || !doc.title.trim()}
                onClick={save}
              >
                <Save size={16} />
                {tr("Speichern")}
              </button>}
            </div>
            {kept?.id === doc.id && <UnsavedText text={kept.text} action={action} discard={() => setKept(null)}/>}
            {kind === "note" && stuck && saving.state === "ended" && <UnsavedText text={doc.body} action={action}
              discard={() => { drop(doc.id, doc); setDoc(null); void load(); }}/>}
            {kind === "note" && discuss && <NoteDiscuss key={doc.id} doc={doc} readOnly={readOnly} canCreate={canCreate}
              flush={async () => {
                const now = await flushNote(doc.id);
                if (heldNote(doc.id)) throw new Error(tr("Die Notiz ist noch nicht gespeichert."));
                return (now as Doc | null) ?? selectedNote.current!;
              }} allow={() => change({ ...doc, ai_override: true })}
              changed={() => { void reopen(); void load(); }}
              close={() => { setDiscuss(false); discussButton.current?.focus(); }} />}
          </section>
        ) : (
          <Empty
            icon={BookOpen}
            title={
              kind === "memory"
                ? tr("Was Lumen über dich wissen darf")
                : tr("Ein guter Platz für deine Gedanken")
            }
            text={
              kind === "memory"
                ? tr(
                    "Freigegebene Einträge nutzt Lumen in deinen Gesprächen. Gekoppelte Geräte bekommen sie auch.",
                  )
                : tr("Wähle eine Notiz oder halte einen neuen Gedanken fest.")
            }
          />
        )}
      </Columns>
      {menu && managed !== null && (
        <Menu target={menu} label={tr("Sammlung verwalten")} close={() => setMenu(null)}>
          <button role="menuitem" disabled={busy} onClick={() => renameCollection(managed)}><Pencil size={16} />{tr("Umbenennen oder verschieben …")}</button>
          <button role="menuitem" disabled={busy || collections.some(row => row.name === managed && row.count + (row.app_tasks ?? 0) > 0)}
            onClick={() => void removeCollection(managed)}><Trash2 size={16} />{tr("Leere Sammlung entfernen")}</button>
          {collections.some(row => row.name === managed && row.count + (row.app_tasks ?? 0) > 0) && <p>{tr("Entfernen geht nur, wenn die Sammlung leer ist.")}</p>}
        </Menu>
      )}
      {menu?.id === "move" && doc && (
        <Menu target={menu} label={tr("Verschieben nach")} close={() => setMenu(null)}>
          <div className="lf-menu-caption">{tr("Verschieben nach")}</div>
          {["", ...named.map(row => row.name)].map(name => (
            <button role="menuitemradio" aria-checked={doc.collection === name} key={name}
              onClick={() => { if (name !== doc.collection) change({ ...doc, collection: name }); }}>
              <Check size={14} />{name || tr("Ohne Sammlung")}</button>
          ))}
        </Menu>
      )}
      {menu?.id === "access" && doc && (
        <Menu target={menu} label={tr("KI-Zugriff auf diese Notiz")} close={() => setMenu(null)}>
          <div className="lf-menu-caption">{tr("KI-Zugriff auf diese Notiz")}</div>
          {([[null, "Regel der Sammlung übernehmen"], [true, "Lesen für diese Notiz erlauben"], [false, "Lesen für diese Notiz sperren"]] as const).map(([value, text]) => (
            <button role="menuitemradio" aria-checked={doc.ai_override === value} key={text}
              onClick={() => { if (value !== doc.ai_override) change({ ...doc, ai_override: value }); }}>
              <Check size={14} />{tr(text)}</button>
          ))}
          <p>{tr("Gilt für Aufträge und Routinen auf diesem Server. Gewählte Inhalte können an deinen KI-Anbieter gesendet werden. Bereits angehängte Kopien bleiben erhalten.")}</p>
        </Menu>
      )}
      {menu?.id === "more" && doc && (
        <Menu target={menu} label={tr("Mehr")} close={() => setMenu(null)}>
          {kind === "note" && doc.can_write && <button role="menuitem" disabled={busy}
            onClick={() => {setMenu(null); void flushNote(doc.id).then(() => navigate({kind:"note_versions", id:doc.id}));}}>
            <History size={16}/>{tr("Frühere Versionen")}</button>}
          {dirty
            ? <p>{tr(kind === "note" ? "Exportieren geht, sobald die Notiz gespeichert ist." : "Für den Export zuerst deine Änderungen speichern.")}</p>
            : <a role="menuitem" href={"/api/documents/" + doc.id + "/export"}><Download size={16} />{tr("Als Markdown exportieren")}</a>}
          <button role="menuitem" disabled={readOnly || busy}
            onClick={() =>
              mutate(async () => {
                if (!confirm(tr("Diese Notiz löschen?"))) return;
                const now = await flushNote(doc.id) ?? doc;
                await api("/documents/" + doc.id + "?revision=" + now.revision, undefined, "DELETE");
                drop(doc.id, now);
                setDoc(null);
                setDirty(false);
                await load();
              })
            }
          >
            <Trash2 size={16} />
            {kind === "note" ? tr("Notiz entfernen …") : tr("Gedächtnis-Eintrag entfernen …")}
          </button>
        </Menu>
      )}
      {recovery && <NoteRecovery key={recovery.kind + (recovery.kind === "note_versions" ? recovery.id : "")}
        location={recovery} note={doc} select={navigate} close={() => {
          navigate(doc ? {kind:"note", id:doc.id} : null);
          const opener = recovery.kind === "note_trash" ? trashButton : moreButton;
          requestAnimationFrame(() => opener.current?.focus());
        }}
        restored={next => {
          setDoc(next); setDirty(false); setCollection(next.collection || ""); setQ(""); setView("notes");
          setDocs(rows => [next, ...rows.filter(row => row.id !== next.id)]);
          navigate({kind:"note", id:next.id}); void load();
        }}/>}
    </>
  );
}
