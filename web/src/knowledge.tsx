import {liveRefresh} from "./live-refresh";
import { NoteCapture } from "./note-capture";
import { NoteConnections } from "./note-connections";
import { NoteColumns } from "./note-columns";
import { NoteEditor } from "./note-editor";
import { noteSummary } from "./note-rich-document";
import { NoteTagsEditor } from "./note-tags-editor";
import { tr, locale } from "./i18n";
import "./knowledge.css";
import { useEffect, useMemo, useRef, useState } from "react";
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
} from "lucide-react";
import { api } from "./api";
import { Empty, PageTitle } from "./ui";
import { MemorySearchStatus } from "./memory-search";
import { KnowledgePermissions } from "./knowledge-permissions";
import { MemoryPreferences } from "./memory-preferences";
import { MemoryReview } from "./memory-review";
const memoryCategories: Record<string, string> = {profile: "Über dich", correction: "Korrekturen", solution: "Lösungswege", preference: "Vorlieben", fact: "Fakten", decision: "Entscheidungen"};
type Action = (fn: () => Promise<unknown>) => Promise<void>;
export type Doc = {
  id: string;
  can_write: boolean;
  title: string;
  body: string;
  tags?: string[];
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
export function Documents({
  action,
  onDirty,
  initial,
  mode = "note",
}: {
  canCreate: boolean;
  mode?: "note" | "memory";
  action: Action;
  onDirty: (dirty: boolean) => void;
  initial: { id: string; kind: string } | null;
}) {
  const kind = mode;
  const [collectionsOpen, setCollectionsOpen] = useState(false);
  const [account, setAccount] = useState<{can_create: boolean} | null>(null);
  const [docs, setDocs] = useState<Doc[]>([]),
    [doc, setDoc] = useState<Doc | null>(null),
    [dirty, setDirty] = useState(false),
    [q, setQ] = useState(""),
    [collection, setCollection] = useState<string | null>(null),
    [collections, setCollections] = useState<{ name: string; count: number; can_write?: boolean }[]>(
      [],
    ),
    [creatingCollection, setCreatingCollection] = useState(false),
    [newCollection, setNewCollection] = useState(""),
    [refresh, setRefresh] = useState(0),
    [busy, setBusy] = useState(false),
    [loading, setLoading] = useState(false),
    [more, setMore] = useState(false);
  const summaries = useMemo(() => new Map(docs.map(item => [item.id, noteSummary(item.body)])), [docs]);
  const readOnly = doc?.can_write !== true;
  const canCreate = account?.can_create === true;
  const collectionDoc = doc?.collection === collection ? doc : null;
  const canEditCollection = collectionDoc?.can_write === true || collections.find(row => row.name === collection)?.can_write === true;
  const collectionTarget = collectionDoc ? "?document_id=" + collectionDoc.id : "";
  const selectedNote = useRef(doc);
  selectedNote.current = doc;
  const editing = useRef(false);
  editing.current = dirty || busy;

  const query = new URLSearchParams({ kind, q });
  if (kind === "note" && collection !== null)
    query.set("collection", collection);
  if (kind === "memory" && collection !== null) query.set("memory_category", collection);
  useEffect(() => {
    onDirty(dirty);
    return () => onDirty(false);
  }, [dirty, onDirty]);
  const load = async () => setRefresh((n) => n + 1);
  useEffect(() => {
    let active = true;
    setLoading(true);
    setDocs([]);
    setMore(false);
    action(async () => {
      try {
        const [items, folders, profile] = await Promise.all([
          api<Doc[]>("/documents?" + query),
          api<{ name: string; count: number; can_write?: boolean }[]>(
            "/note-collections",
          ),
          api<{can_create: boolean}>("/me"),
        ]);
        if (active) {
          setAccount(profile);
          setDocs(items);
          setDoc((current) => current ?? items[0] ?? null);
          setCollections(folders);
          setMore(items.length === 100);
        }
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
          api<{name: string; count: number; can_write?: boolean}[]>("/note-collections"),
          api<{can_create: boolean}>("/me"),
        ]);
        const selected = selectedNote.current;
        let current = selected ? items.find(item => item.id === selected.id) : items[0];
        if (selected && !current) {
          try { current = await api<Doc>("/documents/" + selected.id); }
          catch (error) { if (![403,404].includes((error as {status?:number}).status ?? 0)) throw error; }
        }
        if (!active || editing.current || selectedNote.current?.id !== selected?.id) return;
        setAccount(profile);
        setDocs(items);
        setCollections(folders);
        setDoc(current ?? null);
      } catch {
        // Keep the visible content and draft; normal user actions report errors.
      } finally { pending = false; }
    };
    const stop = liveRefresh(poll, 5000, kind => kind === "reset" || /^(document|collection|knowledge)\./.test(kind));
    window.addEventListener("focus", poll);
    return () => { active = false; stop(); window.removeEventListener("focus", poll); };
  }, [kind, collection, q]);
  useEffect(() => {
    let active = true;
    action(async () => {
      if (initial?.id) {
        const d = await api("/documents/" + initial.id);
        if (active && d.kind === kind) setDoc(d);
      }
    });
    setDoc(null);
    setDirty(false);
    setCollection(null);
    setQ("");
    setCreatingCollection(false);
    return () => {
      active = false;
    };
  }, [kind, initial]);
  function choose(next: Doc | null) {
    if (dirty && !confirm(tr("Ungespeicherte Änderungen verwerfen?"))) return;
    setDoc(next);
    setDirty(false);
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
      if (dirty) e.preventDefault();
    };
    window.addEventListener("beforeunload", prevent);
    return () => window.removeEventListener("beforeunload", prevent);
  }, [dirty]);
  function selectCollection(next: string | null) {
    if (next === collection && !q) return;
    if (dirty && !confirm(tr("Ungespeicherte Änderungen verwerfen?"))) return;
    setDoc(null);
    setDirty(false);
    setCollection(next);
    setQ("");
  }
  const save = () =>
    mutate(async () => {
      if (!doc) return;
      const updated = await api("/documents/" + doc.id, {...doc, ai_allowed: undefined, memory_kind: kind === "memory" ? doc.memory_meta?.kind || "fact" : undefined}, "PATCH");
      setDoc(updated);
      setDirty(false);
      await load();
    });
  const savedNote = dirty && kind === "note" && doc ? docs.find(item => item.id === doc.id) : undefined;
  const permissionPending = savedNote && doc && (savedNote.ai_override !== doc.ai_override || savedNote.collection !== doc.collection);
  const Columns = kind === "note" ? NoteColumns : "div";
  const shared = doc && (kind === "note" ? doc.ai_allowed : doc.confirmed);
  return (
    <>
      <PageTitle
        eyebrow={kind === "memory" ? tr("GEDANKEN, DIE BLEIBEN") : ""}
        title={tr(kind === "memory" ? "Lumen Gedächtnis" : "Lumen Notes")}
      />
      {kind === "memory" && <><MemoryPreferences /><details className="card"><summary>{tr("Suche und Leistung")}</summary><MemorySearchStatus /></details></>}
      {kind === "memory" && canCreate && <MemoryReview
        disabled={dirty || busy} changed={() => { setDoc(null); void load(); }} />}
          {kind === "note" && collection && canEditCollection && <KnowledgePermissions key={(collectionDoc?.id ?? "personal") + collection}
            documentId={collectionDoc?.id} collection={collection} disabled={busy || dirty}
            changed={() => { setDoc(null); load(); }} />}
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
          <div className="knowledge-areas">
            <span className="knowledge-caption">{kind === "memory" ? <Brain size={17} /> : <BookOpen size={17} />} {tr(kind === "memory" ? "Was Lumen über dich weiß" : "Meine Notizen")}</span>
          </div>
          <h2 className="knowledge-caption">
            {kind === "note" ? tr("Sammlungen") : tr("Gedächtnis")}
          </h2>
          {kind === "note" && canCreate && (
            <button
              className="knowledge-new-collection"
              aria-expanded={creatingCollection}
              disabled={busy}
              onClick={() => setCreatingCollection(!creatingCollection)}
            >
              <Plus size={16} />
              {tr("Neue Sammlung")}
            </button>
          )}
          {kind === "note" && creatingCollection && canCreate && (
            <form
              className="knowledge-collection-form"
              onSubmit={(e) => {
                e.preventDefault();
                mutate(async () => {
                  if (
                    dirty &&
                    !confirm(tr("Ungespeicherte Änderungen verwerfen?"))
                  )
                    return;
                  const folder = await api(
                    "/note-collections",
                    { collection: newCollection.trim() },
                  );
                  setCollection(folder.name);
                  setQ("");
                  setDoc(null);
                  setDirty(false);
                  setCreatingCollection(false);
                  setNewCollection("");
                  await load();
                });
              }}
            >
              <label>
                {tr("Name der Sammlung")}
                <input
                  autoFocus
                  required
                  maxLength={200}
                  disabled={busy}
                  value={newCollection}
                  onChange={(e) => setNewCollection(e.target.value)}
                />
              </label>
              <button
                className="primary"
                type="submit"
                disabled={busy || !newCollection.trim()}
              >
                {tr("Anlegen")}
              </button>
            </form>
          )}
          <div className="knowledge-collection-list">
            <button
              className={collection === null ? "active" : ""}
              aria-current={collection === null ? "page" : undefined}
              disabled={busy}
              onClick={() => selectCollection(null)}
            >
              <BookOpen size={16} />
              <span>
                {kind === "note" ? tr("Alle Notizen") : tr("Alle Erinnerungen")}
              </span>
            </button>
            {kind === "memory" && Object.entries(memoryCategories).map(([key, title]) => (
              <button key={key} className={collection === key ? "active" : ""}
                aria-current={collection === key ? "page" : undefined} disabled={busy}
                onClick={() => selectCollection(key)}><Brain size={16} /><span>{tr(title)}</span></button>
            ))}
            {kind === "note" && (
              <>
                <button
                  className={collection === "" ? "active" : ""}
                  aria-current={collection === "" ? "page" : undefined}
                  disabled={busy}
                  onClick={() => selectCollection("")}
                >
                  <Folder size={16} />
                  <span>{tr("Ohne Sammlung")}</span>
                </button>
                {collections
                  .filter((c) => c.name)
                  .map((c) => (
                    <button
                      key={c.name}
                      className={collection === c.name ? "active" : ""}
                      aria-current={collection === c.name ? "page" : undefined}
                      disabled={busy}
                      onClick={() => selectCollection(c.name)}
                      title={c.name}
                    >
                      <Folder size={16} />
                      <span>{c.name}</span>
                      <small>{c.count}</small>
                    </button>
                  ))}
              </>
            )}
          </div>
          {kind === "note" && collection && canEditCollection && (
            <button className="secondary" disabled={busy || dirty} onClick={() => {
              const target = prompt(tr("Neuer Name oder Pfad der Sammlung"), collection);
              if (!target || target === collection) return;
              mutate(async () => {
                const renamed = await api("/note-collections" + collectionTarget,
                  { collection, target }, "PATCH");
                setDoc(null);
                setCollection(renamed.name);
                await load();
              });
            }}>{tr("Sammlung umbenennen oder verschieben")}</button>
          )}
          {kind === "note" &&
            collection &&
            canEditCollection &&
            collections.some((c) => c.name === collection && c.count === 0) && (
              <button
                className="knowledge-remove-collection"
                disabled={busy}
                onClick={() =>
                  mutate(async () => {
                    await api(
                      "/note-collections" + collectionTarget,
                      { collection },
                      "DELETE",
                    );
                    setCollection(null);
                    await load();
                  })
                }
              >
                <Trash2 size={15} />
                {tr("Leere Sammlung entfernen")}
              </button>
            )}
          </div>
        </nav>
        <section
          id={kind === "note" ? "notes-list-pane" : undefined}
          className="knowledge-notes"
          aria-label={kind === "note" ? tr("Notizliste") : tr("Erinnerungen")}
        >
          <input
            aria-label={tr(kind === "memory" ? "Erinnerungen finden" : "Notizen finden")}
            placeholder={tr(kind === "memory" ? "Erinnerungen finden …" : "Text oder #tags suchen …")}
            aria-describedby={kind === "note" ? "note-tag-search-hint" : undefined}
            value={q}
            disabled={busy}
            maxLength={200}
            onChange={(e) => setQ(e.target.value)}
          />
          {kind === "note" && <small id="note-tag-search-hint" className="muted">{tr("Mehrere #tags müssen alle passen. Untertags werden mitgefunden.")}</small>}
          <div className="knowledge-list-heading">
            <h2>
              {collection === null
                ? tr("Zuletzt bearbeitet")
                : kind === "memory" ? tr(memoryCategories[collection] || "Alle Erinnerungen") : collection || tr("Ohne Sammlung")}
            </h2>
            <button
              aria-label={
                kind === "note" ? tr("Neue Notiz") : tr("Neue Erinnerung")
              }
              disabled={!canCreate || busy}
              onClick={() =>
                mutate(async () => {
                  if (
                    dirty &&
                    !confirm(tr("Ungespeicherte Änderungen verwerfen?"))
                  )
                    return;
                  const created = await api("/documents", {
                    kind,
                    memory_kind: kind === "memory" && collection && ["fact","preference","decision","solution"].includes(collection) ? collection : undefined,
                    collection: kind === "note" ? collection || "" : undefined,
                    title:
                      kind === "memory"
                        ? tr("Neue Erinnerung")
                        : tr("Neue Notiz"),
                  });
                  setDoc(created);
                  setDirty(false);
                  setQ("");
                  await load();
                })
              }
            >
              <Plus size={16} />
              {tr("Neu")}
            </button>
          </div>
          {kind === "note" && <NoteCapture disabled={!canCreate || busy || dirty} collection={collection ?? ""} created={next => { setDoc(next); setDirty(false); setCollection(next.collection ?? null); setQ(""); setRefresh(value => value+1); }}/>}
          <div className="knowledge-note-list" aria-busy={loading}>
            {loading && (
              <p role="status" className="muted">
                {tr(kind === "memory" ? "Erinnerungen werden geladen …" : "Notizen werden geladen …")}
              </p>
            )}
            {!loading && docs.length === 0 && (
              <p className="muted">{tr(kind === "memory" ? "Keine Erinnerungen in dieser Auswahl." : "Keine Notizen in dieser Auswahl.")}</p>
            )}
            {docs.map((d) => (
              <button
                className={d.id === doc?.id ? "doc-row active" : "doc-row"}
                key={d.id}
                disabled={busy || loading}
                aria-pressed={d.id === doc?.id}
                onClick={() => choose(d)}
              >
                <span>
                  <strong>{d.title}</strong>
                  <small className="knowledge-preview">{(summaries.get(d.id) ?? "").slice(0, kind === "note" ? 180 : 75) || tr("Noch ohne Inhalt")}</small>
                  {kind === "note" && !!d.tags?.length && <small className="note-tags" aria-label={tr("Tags")}>{d.tags.map(tag => "#" + tag).join(" · ")}</small>}
                  <small>
                    {kind === "memory" ? (d.confirmed ? tr("Für Lumen freigegeben") : tr("Noch nicht für Lumen freigegeben")) :
                      d.collection || tr("Eigene Notiz")}
                  </small>
                </span>
              </button>
            ))}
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
                {tr(kind === "memory" ? "Weitere Erinnerungen laden" : "Weitere Notizen laden")}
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
                : tr("Geöffnete Erinnerung")
            }
          >
            <div className="knowledge-note-heading">
            <div className="knowledge-editor-heading">
              <span className="knowledge-location">
                {kind === "memory"
                  ? tr(memoryCategories[doc.memory_meta?.kind || "fact"] || "Gedächtnis")
                  : doc.collection || tr("Meine Notizen")}
              </span>
              {kind === "memory" && <button
                className="knowledge-share"
                aria-pressed={!!shared}
                disabled={readOnly || busy}
                aria-label={tr("Für Lumen und meine verbundenen Geräte freigeben")}
                title={tr("Änderungen mit Speichern übernehmen.")}
                onClick={() => {
                  setDoc({ ...doc, confirmed: !doc.confirmed });
                  setDirty(true);
                }}
              >
                {shared ? <Unlock size={15} /> : <LockKeyhole size={15} />}
                {shared
                  ? tr("Für Lumen freigegeben")
                  : tr("Für Lumen gesperrt")}
              </button>}
              {kind === "note" && <label className="note-ai-permission">
                <span>{tr("KI-Zugriff auf diese Notiz")}</span>
                <select aria-label={tr("KI-Zugriff auf diese Notiz")} disabled={readOnly || busy} value={doc.ai_override == null ? "inherit" : String(doc.ai_override)}
                  aria-describedby="note-ai-status" onChange={e => {
                    setDoc({...doc, ai_override: e.target.value === "inherit" ? null : e.target.value === "true"}); setDirty(true);
                  }}>
                  <option value="inherit">{tr("Regel der Sammlung übernehmen")}</option>
                  <option value="true">{tr("Lesen für diese Notiz erlauben")}</option>
                  <option value="false">{tr("Lesen für diese Notiz sperren")}</option>
                </select>
              </label>}
              <details
                className="knowledge-more"
                name={kind === "note" ? "note-header-actions" : undefined}
                key={"actions:" + doc.id}
                onKeyDown={(e) => {
                  if (e.key === "Escape") {
                    e.currentTarget.open = false;
                    e.currentTarget.querySelector("summary")?.focus();
                  }
                }}
                onBlur={(e) => {
                  if (!e.currentTarget.contains(e.relatedTarget))
                    e.currentTarget.open = false;
                }}
              >
                <summary>
                  <Ellipsis size={18} />
                  {tr("Mehr")}
                </summary>
                <div className="knowledge-actions">
                  {dirty ? <p className="muted">{tr("Für den Export zuerst deine Änderungen speichern.")}</p> : <a className="secondary" href={"/api/documents/" + doc.id + "/export"}>{tr("Als Markdown exportieren")}</a>}
                  {kind === "note" && (
                    <label>
                      {tr("Verschieben nach")}
                      <select
                        aria-label={tr("Sammlung")}
                        value={doc.collection}
                        disabled={readOnly || busy}
                        onChange={(e) => {
                          setDoc({ ...doc, collection: e.target.value });
                          setDirty(true);
                        }}
                      >
                        <option value="">{tr("Ohne Sammlung")}</option>
                        {collections
                          .filter((c) => c.name)
                          .map((c) => (
                            <option key={c.name} value={c.name}>
                              {c.name}
                            </option>
                          ))}
                      </select>
                    </label>
                  )}
                  <p className="muted">
                    {tr(
                      "Gilt für Aufträge und Routinen auf diesem Server. Gewählte Inhalte können an deinen KI-Anbieter gesendet werden. Bereits angehängte Kopien bleiben erhalten.",
                    )}
                  </p>
                  <button
                    disabled={readOnly || busy}
                    onClick={() =>
                      mutate(async () => {
                        if (!confirm(tr("Diese Notiz löschen?"))) return;
                        await api(
                          "/documents/" + doc.id + "?revision=" + doc.revision,
                          undefined,
                          "DELETE",
                        );
                        setDoc(null);
                        setDirty(false);
                        await load();
                      })
                    }
                  >
                    <Trash2 size={16} />
                    {kind === "note"
                      ? tr("Notiz entfernen …")
                      : tr("Erinnerung entfernen …")}
                  </button>
                </div>
              </details>
            </div>
            {kind === "note" && <small id="note-ai-status" className="note-ai-status">
              {tr(doc.ai_allowed ? "Gespeichert: Lumen darf diese Notiz als Kontext an das KI-Modell geben." :
                "Gespeichert: Der Inhalt dieser Notiz ist für den KI-Kontext gesperrt.")}
              {permissionPending && " " + tr("Neue Auswahl mit „Speichern“ übernehmen.")}
            </small>}
            <input
              aria-label={tr("Notiztitel")}
              className="title-input"
              value={doc.title}
              maxLength={200}
              readOnly={readOnly || busy}
              onChange={(e) => {
                setDoc({ ...doc, title: e.target.value });
                setDirty(true);
              }}
            />
            {kind === "note" && <NoteTagsEditor compact key={doc.id} value={doc.body} readOnly={readOnly || busy} onChange={body => { setDoc({...doc, body}); setDirty(true); }}/>}
            </div>
            {kind === "memory" && <p className="knowledge-timestamp muted">
              {tr("Geändert: ")}
              <time dateTime={doc.updated}>
                {new Date(doc.updated).toLocaleString(locale())}
              </time>
            </p>}
            {!dirty && <NoteConnections key={"connections:" + doc.id} id={doc.id} revision={doc.revision}/>}
            <NoteEditor key={"editor:" + doc.id}
              value={doc.body}
              readOnly={readOnly || busy}
              onChange={(body) => {
                setDoc({ ...doc, body });
                setDirty(true);
              }}
            />
            {kind === "memory" && <label>{tr("Kategorie")}
              <select disabled={readOnly || busy} value={doc.memory_meta?.kind || "fact"}
                onChange={e => {setDoc({...doc, memory_meta: {...doc.memory_meta, kind:e.target.value}}); setDirty(true);}}>
                {["fact","preference","decision","solution"].map(key => <option key={key} value={key}>{tr(memoryCategories[key])}</option>)}
              </select>
            </label>}
            {kind === "memory" && (
              <p className="muted">
                {doc.source_task
                  ? tr("Herkunft: bestätigter Lumen-Vorschlag · Auftrag ") +
                    doc.source_task.slice(0, 8)
                  : tr("Herkunft: von dir eingetragen")}
              </p>
            )}
            <div className="inline-actions knowledge-save">
              <span className="muted" role="status">
                {dirty
                  ? tr("Ungespeicherte Änderungen")
                  : tr("Gespeichert · Version ") + doc.revision}
              </span>
            {kind === "note" && <p className="knowledge-timestamp muted">
              {tr("Geändert: ")}
              <time dateTime={doc.updated}>
                {new Date(doc.updated).toLocaleString(locale())}
              </time>
            </p>}
              <button
                className="primary"
                disabled={readOnly || busy || !dirty || !doc.title.trim()}
                onClick={save}
              >
                <Save size={16} />
                {tr("Speichern")}
              </button>
            </div>
          </section>
        ) : (
          <Empty
            icon={BookOpen}
            title={
              kind === "memory"
                ? tr("Erinnerungen, die mitkommen")
                : tr("Ein guter Platz für deine Gedanken")
            }
            text={
              kind === "memory"
                ? tr(
                    "Nur von dir bestätigte Erinnerungen werden an deine gekoppelten Geräte übertragen.",
                  )
                : tr("Wähle eine Notiz oder halte einen neuen Gedanken fest.")
            }
          />
        )}
      </Columns>
    </>
  );
}
