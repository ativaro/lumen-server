import { uploadDrive } from "./drive-upload";
import { useCallback, useEffect, useRef, useState } from "react";
import { Folder, FolderPlus, Upload, Download, Search, Star, Clock, Trash2, List, LayoutGrid, ArrowLeft, Pencil, Share2, X, FileText, Image, Server, RotateCcw, RefreshCw, Sparkles, BookOpen, ExternalLink } from "lucide-react";
import { api, type Profile } from "./api";
import { tr, locale } from "./i18n";
import { inPhotoLibrary, type PhotoLibrary } from "./photo-settings";
import { Sources } from "./sources";
import type { Attachment } from "./context-picker";
import "./files.css";

type FileRow = { can_write: boolean; id: string; family: string; name: string; mime: string; size: number; created: string; updated: string; version: number; revision: number; current: boolean; folder_id: string | null; trashed: boolean; favorite?: boolean };
type FolderRow = { can_write: boolean; id: string; name: string; count: number; parent_id: string | null; revision: number; trashed: boolean };
type Inventory = {items: FileRow[]; folders: FolderRow[]; next: string | null};
type Member = { id: string; name: string; role: string };
type Activity = { kind: string; created: string };
const imageFile = (f: FileRow) => /^image\/(png|jpeg|webp|gif)$/.test(f.mime);
const photoFile = (f: FileRow) => !f.trashed && ["image/jpeg", "image/png"].includes(f.mime);
const textFile = (f: FileRow) => ["text/plain", "text/markdown", "application/json", "text/csv"].includes(f.mime) && f.size <= 60000;
const bytes = (n: number) => n < 1024 ? n + " B" : n < 1024 ** 2 ? (n / 1024).toFixed(1) + " KB" : n < 1024 ** 3 ? (n / 1024 ** 2).toFixed(1) + " MB" : (n / 1024 ** 3).toFixed(1) + " GB";
const date = (s: string) => new Date(s).toLocaleDateString(locale(), { day: "2-digit", month: "short" });
const url = (f: FileRow) => "/api/files/" + f.id + "/content";

export function Files({ initialId, openReader, openPhotos, summarize }: {
  canCreate: boolean; action: (fn: () => Promise<unknown>) => Promise<void>; initialId?: string;
  openPhotos: (id: string) => void; openReader: (id: string) => void; summarize: (attachment: Attachment) => void;
}) {
  const [account, setAccount] = useState<Profile | null>(null);
  const [photoLibraries, setPhotoLibraries] = useState<PhotoLibrary[]>([]);
  const photoInLibrary = (f: FileRow) => photoFile(f) && !f.trashed && inPhotoLibrary(f.folder_id, folders, photoLibraries.find(library => inPhotoLibrary(f.folder_id, folders, library)) ?? null);
  const [files, setFiles] = useState<FileRow[]>([]), [trash, setTrash] = useState<FileRow[]>([]);
  const [folders, setFolders] = useState<FolderRow[]>([]), [usage, setUsage] = useState({ used: 0, limit: 0, files: 0, application: 0 });
  const [selected, setSelected] = useState<FileRow | null>(null), [scope, setScope] = useState("all");
  const [q, setQ] = useState(""), [filter, setFilter] = useState("all"), [view, setView] = useState("list"), [sort, setSort] = useState("updated");
  const [checked, setChecked] = useState<string[]>([]), [busy, setBusy] = useState(false), [loaded, setLoaded] = useState(false);
  const [error, setError] = useState(""), [notice, setNotice] = useState("");
  const [tab, setTab] = useState("details"), [versions, setVersions] = useState<FileRow[]>([]), [events, setEvents] = useState<Activity[]>([]);
  const [text, setText] = useState(""), [detailsError, setDetailsError] = useState("");
  const [modal, setModal] = useState(""), [value, setValue] = useState(""), [members, setMembers] = useState<Member[]>([]);
  const [parentChoice, setParentChoice] = useState("");
  const [pending, setPending] = useState<{ file: File; previous: FileRow } | null>(null);
  const dialog = useRef<HTMLDialogElement>(null), picker = useRef<HTMLInputElement>(null);
  const sourceSelection = useCallback(() => {}, []);
  const currentFolder = folders.find(f => f.id === scope && !f.trashed);
  const folderRequested = !["all", "recent", "favorites", "trash", "sources"].includes(scope);
  const missingFolder = folderRequested && !currentFolder;
  const writable = folderRequested ? currentFolder?.can_write === true : account?.can_create === true;
  const selectedWritable = selected?.can_write === true;
  const checkedWritable = checked.length > 0 && files.concat(trash).filter(f => checked.includes(f.id)).every(f => f.can_write);
  const [destinations, setDestinations] = useState<FolderRow[]>([]);
  useEffect(() => {
    const c = new AbortController(); setDestinations([]);
    if (!["folder", "edit-folder", "move", "move-many"].includes(modal)) return () => c.abort();
    const query = new URLSearchParams();
    if (modal === "move-many") checked.forEach(id => query.append("file", id));
    else if (modal === "move" && selected) query.append("file", selected.id);
    else if (modal === "edit-folder" && currentFolder) query.append("folder", currentFolder.id);
    api<FolderRow[]>("/file-destinations?" + query, undefined, undefined, c.signal)
      .then(rows => { if (!c.signal.aborted) setDestinations(rows); }).catch(e => { if (!c.signal.aborted) setError(e.message); });
    return () => c.abort();
  }, [modal, selected?.id, currentFolder?.id, checked.join(",")]);

  const activeFolders = folders.filter(f => !f.trashed);
  function folderPath(folder: FolderRow): string {
    const parts = [folder.name]; let parent = folder.parent_id;
    for (let n = 0; parent && n < 32; n++) { const row = folders.find(f => f.id === parent); if (!row) break; parts.unshift(row.name); parent = row.parent_id; }
    return parts.join(" / ");
  }
  const children = folders.filter(f => scope === "trash" ? f.trashed : !f.trashed && f.parent_id === (currentFolder?.id ?? null));
  const rows = (scope === "trash" ? trash : files).filter(f =>
    !missingFolder && (!currentFolder || f.folder_id === currentFolder.id) && (scope !== "favorites" || f.favorite) &&
    (!q || f.name.toLocaleLowerCase().includes(q.toLocaleLowerCase())) &&
    (filter !== "images" || imageFile(f)) && (filter !== "docs" || !imageFile(f))
  ).sort((a, b) => sort === "name" ? a.name.localeCompare(b.name) : sort === "size" ? b.size - a.size : b.updated.localeCompare(a.updated));
  const title = currentFolder?.name ?? tr(({ all: "Meine Dateien", recent: "Zuletzt geändert", favorites: "Favoriten", trash: "Papierkorb", sources: "Server-Verzeichnisse" } as Record<string, string>)[scope] || "Meine Dateien");

  async function load(signal?: AbortSignal) {
    const root = "?";
    const profile = await api<Profile>("/me", undefined, undefined, signal);
    const collected: FileRow[] = []; let dirs: FolderRow[] = [], after: string | null = null;
    do {
      const page: Inventory = await api<Inventory>("/drive/inventory" + root + (after ? "&after=" + after : ""), undefined, undefined, signal);
      collected.push(...page.items); if (!after) dirs = page.folders; after = page.next;
    } while (after && !signal?.aborted);
    const active = collected.filter(f => !f.trashed), deleted = collected.filter(f => f.trashed);
    dirs = dirs.map(f => ({...f, count: active.filter(row => row.folder_id === f.id).length}));
    const stored = await api<{used: number; limit: number; files: number; application: number}>("/files-storage" + root, undefined, undefined, signal);
    const library = await api<{libraries: PhotoLibrary[]}>("/photos/settings" + root, undefined, undefined, signal);
    if (signal?.aborted) return;
    setPhotoLibraries(library.libraries); setAccount(profile);
    setFiles(active); setTrash(deleted); setFolders(dirs); setUsage(stored); setLoaded(true);
    setSelected(old => [...active, ...deleted].find(f => (old ? f.family === old.family : f.id === initialId)) ?? null);
  }
  useEffect(() => {
    const c = new AbortController();
    load(c.signal).catch(e => { if (!c.signal.aborted) setError(e.message); });
    return () => c.abort();
  }, []);
  useEffect(() => {
    if (busy || modal || pending) return;
    const c = new AbortController();
    const timer = window.setInterval(() => { if (!document.hidden) load(c.signal).catch(e => { if (!c.signal.aborted) setError(e.message); }); }, 10000);
    return () => { c.abort(); window.clearInterval(timer); };
  }, [busy, modal, pending]);
  useEffect(() => { setChecked([]); }, [q, filter]);
  useEffect(() => { if (initialId) setSelected(files.find(f => f.id === initialId) ?? null); }, [initialId]);
  useEffect(() => {
    const c = new AbortController(); setVersions([]); setEvents([]); setText(""); setDetailsError("");
    if (selected) {
      Promise.all([
        api<FileRow[]>("/files/" + selected.id + "/versions", undefined, undefined, c.signal),
        api<Activity[]>("/files/" + selected.id + "/activity", undefined, undefined, c.signal),
      ]).then(([v, a]) => { if (!c.signal.aborted) { setVersions(v); setEvents(a); } }).catch(e => { if (!c.signal.aborted) setDetailsError(e.message); });
      if (textFile(selected)) fetch(url(selected), { signal: c.signal }).then(r => { if (!r.ok) throw Error(tr("Vorschau nicht verfügbar.")); return r.text(); }).then(s => { if (!c.signal.aborted) setText(s); }).catch(e => { if (!c.signal.aborted) setDetailsError(e.message); });
    }
    return () => c.abort();
  }, [selected?.id, selected?.revision]);
  useEffect(() => { if (modal) dialog.current?.showModal(); else dialog.current?.close(); }, [modal]);
  async function run(fn: () => Promise<void>) {
    if (busy) return;
    setBusy(true); setError(""); setNotice("");
    try { await fn(); } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  function changeScope(next: string) { setScope(next); setChecked([]); setSelected(null); setQ(""); setFilter("all"); setError(""); setPending(null); }
  async function edit(f: FileRow, changes: Partial<FileRow>) {
    return api<FileRow>("/files/" + f.id, { name: f.name, folder_id: f.folder_id, trashed: f.trashed, revision: f.revision, ...changes }, "PATCH");
  }
  async function batchTrash() {
    const targets = rows.filter(f => checked.includes(f.id));
    let completed = 0;
    try { for (const f of targets) { await edit(f, { trashed: scope !== "trash" }); completed++; setChecked(ids => ids.filter(id => id !== f.id)); } }
    finally { await load(); setNotice(completed + " " + tr(scope === "trash" ? "Dateien wiederhergestellt." : "Dateien in den Papierkorb verschoben.")); }
  }
  async function batchMove() {
    const targets = rows.filter(f => checked.includes(f.id));
    let completed = 0;
    try {
      for (const f of targets) {
        try { if (f.folder_id !== (value || null)) await edit(f, { folder_id: value || null }); }
        catch (e) { throw new Error(f.name + ": " + (e as Error).message); }
        completed++;
        setChecked(ids => ids.filter(id => id !== f.id));
      }
    } finally {
      setNotice(completed + " / " + targets.length + " " + tr("Dateien verschoben."));
      await load();
    }
  }
  async function upload(file: File, replaces?: string) {
    const folder = replaces ? pending?.previous.folder_id : currentFolder?.id;
    if (replaces ? !pending?.previous.can_write : !writable) throw new Error(tr("Dieser Speicherort ist nicht beschreibbar."));
    if (!account) throw new Error(tr("Konto wird geladen …"));
    const saved = await uploadDrive<FileRow>(file, account.user.id, folder ?? null,
      replaces ? pending?.previous : undefined,
      (done, total) => setNotice(tr("Datei wird übertragen …") + " " + (total ? Math.round(done / total * 100) : 0) + "%")); setPending(null); await load(); setSelected(await api<FileRow>("/files/" + saved.id)); setNotice(tr("Datei hochgeladen."));
  }
  async function receive(file: File) {
    if (!writable) throw new Error(tr("Dieser Speicherort ist nicht beschreibbar."));
    const matching = await api<FileRow[]>("/files?destination=true&name=" + encodeURIComponent(file.name) + (currentFolder ? "&folder=" + currentFolder.id : ""));
    const previous = matching.find(f => f.folder_id === (currentFolder?.id ?? null));
    if (previous) setPending({ file, previous }); else await upload(file);
  }
  function show(kind: string) {
    setError(""); setNotice(""); setValue(kind === "edit-folder" ? currentFolder?.name ?? "" : kind === "rename" ? selected?.name ?? "" : kind === "move" ? selected?.folder_id ?? "" : ""); setParentChoice(kind === "edit-folder" ? currentFolder?.parent_id ?? "" : currentFolder?.id ?? ""); setModal(kind);
    if (kind === "share") { setMembers([]); void api<Member[]>("/files/" + selected?.id + "/access").then(setMembers).catch(e => setError(e.message)); }
  }
  const moving = modal === "move" || modal === "move-many";
  const moveFolders = destinations;
  const parentFolders = destinations.filter(f => f.id !== (modal === "edit-folder" ? currentFolder?.id : undefined));
  const modalWritable = moving ? (modal === "move-many" ? checkedWritable : selectedWritable) : modal === "rename" ? selectedWritable : writable;
  const labels: Record<string, string> = { "file.created": "Dateiversion hochgeladen", "file.updated": "Name oder Ordner geändert", "file.trashed": "In Papierkorb verschoben", "file.restored": "Aus Papierkorb wiederhergestellt" };
  return <section className="lf-shell" aria-label="Lumen Drive">
    <header className="lf-header"><div className="lf-brand"><span className="lf-mark" />LUMEN <small>DRIVE</small></div><label className="lf-search"><Search size={17}/><input aria-label={tr("Dateien durchsuchen")} placeholder={tr("Dateinamen suchen …")} value={q} onChange={e => setQ(e.target.value)}/></label><span className="lf-space"><span className="dot"/>{tr("Deine Dateien")}</span></header>
    <div className="lf-layout">
      <aside className="lf-nav"><button className="primary" disabled={busy || !writable || scope === "sources" || scope === "trash"} onClick={() => picker.current?.click()}><Upload size={17}/>{tr("Hochladen")}</button><input ref={picker} type="file" hidden disabled={busy || !writable} onChange={e => { const file = e.target.files?.[0]; e.target.value = ""; if (file) void run(() => receive(file)); }}/>
        <nav aria-label={tr("Dateibereiche")}>{[["all", "Meine Dateien", Folder], ["recent", "Zuletzt geändert", Clock], ["favorites", "Favoriten", Star], ["trash", "Papierkorb", Trash2], ["sources", "Server-Verzeichnisse", Server]].map(([id, name, Icon]) => { const I = Icon as typeof Folder; return <button key={id as string} className={scope === id ? "active" : ""} onClick={() => changeScope(id as string)}><I size={17}/>{tr(name as string)}{id === "trash" && <small>{trash.length}</small>}</button>; })}</nav>
        <div className="lf-navlabel">{tr("ORDNER")}<button aria-label={tr("Neuer Ordner")} disabled={!writable || busy} onClick={() => show("folder")}><FolderPlus size={15}/></button></div>
        {activeFolders.sort((a,b) => folderPath(a).localeCompare(folderPath(b))).map(f => <button title={folderPath(f)} className={scope === f.id ? "lf-folderlink active" : "lf-folderlink"} key={f.id} onClick={() => changeScope(f.id)}><Folder size={15}/><span style={{paddingLeft: Math.min(72, (folderPath(f).split(" / ").length - 1) * 12)}}>{f.name}</span><small>{f.count}</small></button>)}
        {!folders.length && loaded && <p className="lf-small">{tr("Noch keine Ordner.")}</p>}
        <div className="lf-storage"><Server size={16}/>{tr("Belegter Speicher")}<p>{bytes(usage.used)}</p><small>{bytes(usage.files)} {tr("Dateien")} · {bytes(usage.application)} {tr("Anwendungsdaten")}</small><small>{tr("Einschließlich Versionen und Papierkorb.")}</small></div>
      </aside>
      <div className="lf-main" onDragOver={e => { if (writable && !busy) e.preventDefault(); }} onDrop={e => { e.preventDefault(); if (!writable || busy || scope === "trash" || scope === "sources") return; if (e.dataTransfer.files.length !== 1) { setError(tr("Bitte jeweils eine Datei ablegen.")); return; } void run(() => receive(e.dataTransfer.files[0])); }}>
        <div className="lf-eyebrow">{tr("DEINE DATEIEN")}</div>
        <div className="lf-title"><div>{currentFolder && <button className="lf-back" onClick={() => changeScope(currentFolder?.parent_id ?? "all")}><ArrowLeft size={13}/>{folders.find(f => f.id === currentFolder?.parent_id)?.name ?? tr("Alle Dateien")}</button>}<h1>{currentFolder ? folderPath(currentFolder) : title}</h1><p>{scope === "trash" ? tr("Wiederherstellen ist jederzeit möglich. Dateien werden hier nicht endgültig gelöscht.") : tr("Deine Dateien. Gemeinsam nutzbar. Unter deiner Kontrolle.")}</p></div>{currentFolder && writable && <><button disabled={busy} onClick={() => show("edit-folder")} aria-label={tr("Ordner bearbeiten")}><Pencil size={16}/></button><button disabled={busy} aria-label={tr("Leeren Ordner in Papierkorb legen")} onClick={() => run(async () => { await api("/file-folders/" + currentFolder.id, {name:currentFolder.name, parent_id:currentFolder.parent_id, revision:currentFolder.revision, trashed:true}, "PATCH"); changeScope(currentFolder.parent_id ?? "all"); await load(); })}><Trash2 size={16}/></button></>}<button className="secondary" aria-label={tr("Aktualisieren")} disabled={busy} onClick={() => run(() => load())}><RefreshCw size={16}/></button></div>
        {error && !modal && <p className="error" role="alert">{error}</p>}{notice && <p className="lf-notice" role="status">{notice}</p>}
        {missingFolder && loaded && <p role="alert">{tr("Dieser Ordner ist nicht mehr verfügbar.")} <button onClick={() => changeScope("all")}>{tr("Alle Dateien")}</button></p>}
        {scope === "sources" ? <Sources onActive={sourceSelection}/> : <>
          {pending && <div className="lf-conflict" role="region" aria-label={tr("Dateikonflikt")}><strong>{pending.file.name}</strong><p>{tr("Diese Datei existiert bereits. Als neue Version speichern? Die bisherige Fassung bleibt erhalten.")}</p><button className="primary" disabled={busy} onClick={() => run(() => upload(pending.file, pending.previous.id))}>{tr("Neue Version speichern")}</button><button disabled={busy} onClick={() => setPending(null)}>{tr("Abbrechen")}</button></div>}
          {(scope === "all" || currentFolder || scope === "trash") && <div className="lf-folders">{children.map(f => <button disabled={busy || (f.trashed && !f.can_write)} key={f.id} onClick={() => f.trashed ? run(async () => { await api("/file-folders/"+f.id,{name:f.name,parent_id:f.parent_id,revision:f.revision,trashed:false},"PATCH"); await load(); }) : changeScope(f.id)}><Folder size={27}/><strong>{f.name}</strong><small>{f.trashed ? tr("Wiederherstellen") : f.count + " " + tr("Dateien")}</small></button>)}{writable && scope !== "trash" && <button className="lf-newfolder" disabled={busy} onClick={() => show("folder")}><FolderPlus size={27}/><strong>{tr("Neuer Ordner")}</strong><small>{tr("Dateien übersichtlich ablegen")}</small></button>}</div>}
          <div className="lf-sectiontitle"><h2>{tr("Dateien & Dokumente")}</h2><small>{rows.length} {tr("Elemente")}</small></div>
          <div className="lf-toolbar">{[["all", "Alle"], ["docs", "Dokumente"], ["images", "Bilder"]].map(([id, name]) => <button key={id} className={filter === id ? "active" : ""} onClick={() => setFilter(id)}>{tr(name)}</button>)}<button disabled={busy || !rows.length} onClick={() => setChecked(rows.map(f => f.id))}>{tr("Alle auswählen")}</button><select aria-label={tr("Dateien sortieren")} value={sort} onChange={e => setSort(e.target.value)}><option value="updated">{tr("Zuletzt geändert")}</option><option value="name">{tr("Name")}</option><option value="size">{tr("Größe")}</option></select><button aria-label={tr("Listenansicht")} aria-pressed={view === "list"} onClick={() => setView("list")}><List size={17}/></button><button aria-label={tr("Kachelansicht")} aria-pressed={view === "grid"} onClick={() => setView("grid")}><LayoutGrid size={17}/></button></div>
          {checked.length > 0 && <div className="lf-selection"><span>{checked.length} {tr("ausgewählt")}</span><button disabled={!checkedWritable || busy} onClick={() => run(batchTrash)}>{scope === "trash" ? <RotateCcw size={14}/> : <Trash2 size={14}/>} {tr(scope === "trash" ? "Wiederherstellen" : "In Papierkorb")}</button><button disabled={!checkedWritable || busy || scope === "trash"} onClick={() => show("move-many")}><Folder size={14}/> {tr("Verschieben")}</button><button disabled={busy} onClick={() => setChecked([])}>{tr("Aufheben")}</button></div>}
          {view === "list" && <div className="lf-tablehead"><span/><span>{tr("Name")}</span><span>{tr("Geändert")}</span><span>{tr("Größe")}</span><span/></div>}
          <div className={view === "grid" ? "lf-files lf-grid" : "lf-files"}>{rows.map(f => <div key={f.id} className={selected?.id === f.id ? "lf-row selected" : "lf-row"}>
            <input type="checkbox" aria-label={f.name + " " + tr("auswählen")} checked={checked.includes(f.id)} onChange={e => setChecked(ids => e.target.checked ? [...ids, f.id] : ids.filter(id => id !== f.id))}/>
            <button className="lf-filebutton" onClick={() => setSelected(f)} onDoubleClick={() => photoInLibrary(f) ? openPhotos(f.id) : openReader(f.id)} aria-pressed={selected?.id === f.id}><span className="lf-fileicon">{imageFile(f) ? <Image size={21}/> : <FileText size={21}/>}</span><span><strong>{f.name}</strong><small>{folders.find(d => d.id === f.folder_id)?.name ?? tr("Ohne Ordner")} · {tr("Version")} {f.version}</small></span></button><span className="lf-date">{date(f.updated)}</span><span className="lf-size">{bytes(f.size)}</span>
            <button className="lf-star" aria-label={tr(f.favorite ? "Aus Favoriten entfernen" : "Zu Favoriten hinzufügen") + ": " + f.name} aria-pressed={!!f.favorite} disabled={busy} onClick={() => run(async () => { await api("/files/" + f.id + "/favorite", { favorite: !f.favorite }, "PUT"); await load(); })}><Star size={15} fill={f.favorite ? "currentColor" : "none"}/></button>
          </div>)}</div>
          {!loaded ? <p role="status">{tr("Dateien werden geladen …")}</p> : !rows.length && <div className="lf-empty"><Folder size={38}/><h3>{tr(q || filter !== "all" ? "Keine passenden Dateien" : scope === "trash" ? "Der Papierkorb ist leer" : "Platz für deine Dateien")}</h3><p>{tr("Dateien hochladen oder hier ablegen.")}</p>{!files.length && scope === "all" && <p>{tr("Gedächtnis und Anhänge bleiben in ihren Apps. Auftragsergebnisse erscheinen hier, sobald du sie in Drive speicherst.")}</p>}</div>}
        </>}
      </div>
      <aside className="lf-inspector" aria-label={tr("Datei-Einblick")}>
        <div className="lf-inspecttitle">{tr("DATEI-EINBLICK")}{selected && <button aria-label={tr("Vorschau schließen")} onClick={() => setSelected(null)}><X size={15}/></button>}</div>
        {selected && scope !== "sources" ? <>
          <div className="lf-preview">{imageFile(selected) ? <img src={url(selected) + "?preview=true"} alt={selected.name}/> : textFile(selected) ? <pre>{text || tr("Textvorschau wird geladen …")}</pre> : <div className="lf-document"><FileText size={48} strokeWidth={1}/><strong>{selected.name.split(".").pop()?.toUpperCase()}</strong>{selected.mime === "application/pdf" && <button onClick={() => openReader(selected.id)}>{tr("In Reader öffnen")}<ExternalLink size={13}/></button>}</div>}</div>
          <h2>{selected.name}</h2><p className="lf-small">{bytes(selected.size)} · {tr("Version")} {selected.version}</p>
          {photoInLibrary(selected) && <button className="primary lf-open-reader" onClick={() => openPhotos(selected.id)}><Image size={17}/>{tr("In Photos öffnen")}</button>}
          <button className={(photoInLibrary(selected) ? "secondary" : "primary") + " lf-open-reader"} onClick={() => openReader(selected.id)}><BookOpen size={17}/>{tr("In Lumen Reader öffnen")}</button>
          <div className="lf-fileactions"><button className="primary" onClick={() => show("share")}><Share2 size={15}/>{tr("Teilen")}</button><button aria-label={tr("Umbenennen")} disabled={!selectedWritable || busy} onClick={() => show("rename")}><Pencil size={16}/></button><a href={url(selected)} aria-label={tr("Herunterladen")}><Download size={17}/></a><button aria-label={tr("Verschieben")} disabled={!selectedWritable || busy} onClick={() => show("move")}><Folder size={16}/></button></div>
          {selected.trashed && <button className="secondary" disabled={!selectedWritable || busy} onClick={() => run(async () => { await edit(selected, { trashed: false }); await load(); })}><RotateCcw size={15}/>{tr("Wiederherstellen")}</button>}
          <div className="lf-tabs">{[["details", "Details"], ["versions", "Versionen"], ["activity", "Aktivität"]].map(([id, name]) => <button key={id} aria-pressed={tab === id} className={tab === id ? "active" : ""} onClick={() => setTab(id)}>{tr(name)}</button>)}</div>
          {detailsError && <p className="error" role="alert">{detailsError}</p>}
          {tab === "details" && <dl><dt>{tr("Speicherort")}</dt><dd>{folders.find(f => f.id === selected.folder_id)?.name ?? tr("Alle Dateien")}</dd><dt>{tr("Zugriff")}</dt><dd>{tr(selected.can_write ? "Du kannst bearbeiten" : "Du kannst ansehen")}</dd><dt>{tr("Typ")}</dt><dd>{selected.mime}</dd><dt>{tr("Erstellt")}</dt><dd>{date(selected.created)}</dd><dt>{tr("Geändert")}</dt><dd>{date(selected.updated)}</dd></dl>}
          {tab === "versions" && <div className="lf-versions">{versions.map(v => <div key={v.id}><strong>{tr("Version")} {v.version} {v.current && "· " + tr("Aktuell")}</strong><small>{new Date(v.created).toLocaleString(locale())} · {bytes(v.size)}</small><a href={url(v)}>{tr("Herunterladen")}</a>{!v.current && selectedWritable && !selected.trashed && <button disabled={busy} onClick={() => run(async () => { const head = versions.find(x => x.current); if (!head) throw Error(tr("Bitte neu laden.")); const restored = await api<FileRow>("/files/" + v.id + "/restore?replaces=" + head.id, {}); await load(); setSelected(restored); setNotice(tr("Ältere Fassung als neue Version wiederhergestellt.")); })}>{tr("Als neue Fassung")}</button>}</div>)}</div>}
          {tab === "activity" && <div className="lf-activity">{events.map((e, i) => <div key={i}><span>{tr(labels[e.kind] ?? "Datei geändert")}</span><small>{new Date(e.created).toLocaleString(locale())}</small></div>)}{!events.length && <p className="lf-small">{tr("Noch keine Aktivitäten aufgezeichnet.")}</p>}</div>}
          {!selected.trashed && textFile(selected) && <div className="lf-assistant"><button onClick={() => summarize({ id: selected.id, kind: "file", revision: selected.version, mode: "reference", title: selected.name })}><Sparkles size={16}/>{tr("Mit Lumen zusammenfassen")}</button><p>{tr("Die Datei wird an einen neuen Entwurf angehängt. Du startest die Anfrage selbst.")}</p></div>}
        </> : <div className="lf-empty"><FileText size={38}/><h3>{tr("Ein Blick genügt.")}</h3><p>{tr("Wähle eine Datei für Vorschau, Details und Versionen.")}</p></div>}
      </aside>
    </div>
    <dialog ref={dialog} className="lf-dialog" onClose={() => setModal("")} onCancel={e => { if (busy) e.preventDefault(); }} aria-label={tr(modal === "share" ? "Datei teilen" : modal === "edit-folder" ? "Ordner bearbeiten" : modal === "folder" ? "Neuer Ordner" : modal === "move-many" ? "Dateien verschieben" : modal === "move" ? "Datei verschieben" : "Datei umbenennen")}>
      <form onSubmit={e => { e.preventDefault(); void run(async () => { if (modal === "folder") { if (!writable) throw new Error(tr("Dieser Speicherort ist nicht beschreibbar.")); const f = await api<FolderRow>("/file-folders", { name: value, parent_id: parentChoice || null }); await load(); setScope(f.id); } else if (modal === "edit-folder" && currentFolder) { await api("/file-folders/"+currentFolder.id,{name:value,parent_id:parentChoice || null,revision:currentFolder.revision},"PATCH"); await load(); } else if (modal === "move-many") { await batchMove(); } else if (selected) { await edit(selected, modal === "move" ? { folder_id: value || null } : { name: value }); await load(); } setModal(""); }); }}>
        <div className="lf-dialogtitle"><h2>{tr(modal === "share" ? "Datei teilen" : modal === "edit-folder" ? "Ordner bearbeiten" : modal === "folder" ? "Neuer Ordner" : modal === "move-many" ? "Dateien verschieben" : modal === "move" ? "Datei verschieben" : "Datei umbenennen")}</h2><button type="button" disabled={busy} aria-label={tr("Schließen")} onClick={() => setModal("")}><X size={18}/></button></div>
        {modal === "move-many" && <p>{checked.length} {tr("Dateien ausgewählt. Bei einem Konflikt bleiben die übrigen Dateien ausgewählt.")}</p>}
        {modal === "share" ? <><p>{selected?.name}</p><p>{tr("Dieser interne Link funktioniert nur mit einer bestehenden Freigabe. Er vergibt keine zusätzlichen Rechte.")}</p><div className="lf-members">{members.map(m => <div key={m.id}><span>{m.name}</span><small>{tr(m.role === "reader" ? "Ansehen" : m.role === "manager" ? "Verwalten" : "Bearbeiten")}</small></div>)}</div><p className="lf-small">{tr("Die angezeigten Personen haben bereits Zugriff auf diese Datei.")}</p><button type="button" className="primary" onClick={() => run(async () => { if (selected) { await navigator.clipboard.writeText(location.origin + url(selected)); setNotice(tr("Interner Download-Link kopiert.")); } })}><Share2 size={16}/>{tr("Internen Link kopieren")}</button></> : <><label>{tr(moving ? "Zielordner" : "Name")}{moving ? <select disabled={busy} value={value} onChange={e => setValue(e.target.value)}><option value="">{tr("Ohne Ordner")}</option>{moveFolders.map(f => <option key={f.id} value={f.id}>{folderPath(f)}</option>)}</select> : <input autoFocus value={value} onChange={e => setValue(e.target.value)} required maxLength={200}/>}</label>{(modal === "folder" || modal === "edit-folder") && <label>{tr("Übergeordneter Ordner")}<select value={parentChoice} onChange={e => setParentChoice(e.target.value)}><option value="">{tr("Ohne Ordner")}</option>{parentFolders.map(f => <option key={f.id} value={f.id}>{folderPath(f)}</option>)}</select></label>}<footer><button type="button" disabled={busy} onClick={() => setModal("")}>{tr("Abbrechen")}</button><button className="primary" disabled={busy || !modalWritable || (modal === "move-many" && !checked.length)}>{busy ? tr("Wird gespeichert …") : tr(moving ? "Verschieben" : "Speichern")}</button></footer></>}
        {error && <p className="error" role="alert">{error}</p>}{notice && <p role="status">{notice}</p>}
      </form>
    </dialog>
  </section>;
}
