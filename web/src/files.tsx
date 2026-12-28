import { accountFetch } from "./account-request.ts";
import {liveRefresh} from "./live-refresh";
import {Loading} from "./loading";
import { presentationLink } from "./app-routes";
import { DriveCopy } from "./drive-copy";
import { DriveReuse } from "./drive-reuse";
import { droppedTree, pickedTree, uploadDrive, type TreeFile } from "./drive-upload";
import { AppIcon } from "./app-icon";
import { Suspense, useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { Folder, FolderPlus, FolderUp, Upload, Download, Search, Star, Clock, Trash2, List, LayoutGrid, ArrowLeft, Pencil, Share2, X, FileText, Image, Server, RotateCcw, RefreshCw, Sparkles, BookOpen, ExternalLink, MoreHorizontal, Info, ChevronRight, Copy } from "lucide-react";
import { api, type Profile } from "./api";
import { gone, lastRead } from "./read-requests";
import { tr, locale } from "./i18n";
import { bytes, InChat } from "./chat-links";
import { inPhotoLibrary, type PhotoLibrary } from "./photo-settings";
import { Sources } from "./sources";
import type { Attachment } from "./context-picker";
import { sourceCapability, type SourceCapability } from "./context-source";
import { DriveFolders, type DriveFolder as FolderRow } from "./drive-folders";
import { DriveShare, type ShareTarget } from "./drive-share";
import { Menu as FileMenu, menuBelow, type MenuTarget } from "./menu";
import {ConfirmPurge, type PurgePreview, type PurgeTarget} from "./drive-trash";
import { later } from "./ui";
import "./files.css";

const PDFWorkshop=later(()=>import("./pdf-workshop"));

type FileRow = { can_purge?: boolean; can_write: boolean; shared_with_me?: boolean; id: string; family: string; name: string; mime: string; size: number; created: string; updated: string; version: number; revision: number; current: boolean; folder_id: string | null; trashed: boolean; favorite?: boolean };
type Inventory = {can_empty:boolean; items: FileRow[]; folders: FolderRow[]; next_offset: number | null; trash_count:number; matches: SearchHit[]};
type SearchHit = {id:string;matches:{snippet:string;open_url:string;location:Record<string,string|number>}[]};
type Preparation = {enabled:boolean;states:{state:string;count:number;bytes:number}[];account_budget:number};
type Activity = { kind: string; created: string };
type Replacement = { file: File; previous: FileRow; label: string };
const canPickFolder = "webkitdirectory" in HTMLInputElement.prototype;
const imageFile = (f: FileRow) => /^image\/(png|jpeg|webp|gif)$/.test(f.mime);
const textFile = (f: FileRow) => ["text/plain", "text/markdown", "application/json", "text/csv"].includes(f.mime) && f.size <= 60000;
const date = (s: string) => new Date(s).toLocaleDateString(locale(), { day: "2-digit", month: "short" });
const url = (f: FileRow) => "/api/files/" + f.id + "/content";
const lumenFileActions = [
  ["Besprechen", ""],
  ["Zusammenfassen", "Bitte fasse diese Datei zusammen."],
  ["Analysieren", "Bitte analysiere diese Datei und belege deine Ergebnisse mit Fundstellen."],
  ["Erklären", "Bitte erkläre mir den Inhalt dieser Datei verständlich."],
  ["Übersetzen", "Bitte übersetze diese Datei. Frage nach der Zielsprache, falls sie noch nicht bekannt ist."],
  ["Beschreiben", "Bitte beschreibe diese Datei. Nutze bei Bildern und PDF-Seiten auch die Seitenansicht, wenn sie für die Beschreibung nötig ist."],
] as const;
export function Files({ initialId, initialFolder, openReader, openPhotos, discuss }: {
  canCreate: boolean; action: (fn: () => Promise<unknown>) => Promise<void>; initialId?: string; initialFolder?: string;
  openPhotos: (id: string) => void; openReader: (id: string) => void; discuss: (attachments: Attachment[], prompt: string) => void;
}) {
  const [account, setAccount] = useState<Profile | null>(null);
  const [photoLibraries, setPhotoLibraries] = useState<PhotoLibrary[]>([]);
  const [photoMimes, setPhotoMimes] = useState<string[]>([]);
  const photoFile = (f: FileRow) => !f.trashed && photoMimes.includes(f.mime);
  const photoInLibrary = (f: FileRow) => photoFile(f) && !f.trashed && inPhotoLibrary(f.folder_id, folders, photoLibraries.find(library => inPhotoLibrary(f.folder_id, folders, library)) ?? null);
  const [files, setFiles] = useState<FileRow[]>([]), [trash, setTrash] = useState<FileRow[]>([]);
  const [linkedFiles,setLinkedFiles]=useState<FileRow[]>([]);
  const selectionFiles=[...files,...linkedFiles.filter(f=>!files.some(v=>v.id===f.id))];
  const [folders, setFolders] = useState<FolderRow[]>([]), [usage, setUsage] = useState({ used: 0, limit: 0, files: 0, application: 0 });
  const [selected, setSelected] = useState<FileRow | null>(null), [scope, setScope] = useState(initialFolder ?? "all");
  const selectedRef=useRef(selected);selectedRef.current=selected;
  const [hits,setHits]=useState<SearchHit[]>([]);
  const [query,setQuery]=useState(""),[offset,setOffset]=useState(0),[nextOffset,setNextOffset]=useState<number|null>(null);
  const loadSequence=useRef(0);
  const [canEmpty,setCanEmpty]=useState(false);
  const [purge,setPurge]=useState<{target:PurgeTarget; preview:PurgePreview}|null>(null);
  const [trashCount,setTrashCount]=useState<number|null>(null);
  const [preparation,setPreparation]=useState<Preparation|null>(null),[preparationError,setPreparationError]=useState("");
  const [q, setQ] = useState(""), [filter, setFilter] = useState("all"), [view, setView] = useState("list"), [sort, setSort] = useState("updated");
  const [checked, setChecked] = useState<string[]>([]), [busy, setBusy] = useState(false), [loaded, setLoaded] = useState(false);
  const [error, setError] = useState(""), [notice, setNotice] = useState("");
  const [tab, setTab] = useState("details"), [versions, setVersions] = useState<FileRow[]>([]), [events, setEvents] = useState<Activity[]>([]);
  const [text, setText] = useState(""), [detailsError, setDetailsError] = useState("");
  const [modal, setModal] = useState(""), [value, setValue] = useState("");
  const initialSelection=useRef(false);
  const toolOpener=useRef<HTMLElement|null>(null);
  function restoreToolFocus(){requestAnimationFrame(()=>{const opener=toolOpener.current;if(opener?.isConnected)opener.focus();else document.querySelector<HTMLButtonElement>(".lf-title > button:last-child")?.focus();});}
  const [copying,setCopying]=useState<FileRow[]|null>(null);
  const [workshop,setWorkshop]=useState<FileRow[]|null>(null);
  const [reuse,setReuse]=useState<FileRow|null>(null);
  const [shareTarget, setShareTarget] = useState<ShareTarget|null>(null);
  const [parentChoice, setParentChoice] = useState("");
  const [menu, setMenu] = useState<MenuTarget | null>(null);
  const [capability, setCapability] = useState<{ key: string; value?: SourceCapability; error?: string } | null>(null);
  const [compactInspector, setCompactInspector] = useState(() => matchMedia("(max-width:900px)").matches);
  const [inspectorOpen, setInspectorOpen] = useState(false);
  const inspector = useRef<HTMLElement>(null), inspectorDialog = useRef<HTMLDialogElement>(null), inspectorOpener = useRef<HTMLElement | null>(null);
  const [pending, setPending] = useState<Replacement[] | null>(null);
  const [uploadMenu, setUploadMenu] = useState<MenuTarget | null>(null);
  const dialog = useRef<HTMLDialogElement>(null), picker = useRef<HTMLInputElement>(null), folderPicker = useRef<HTMLInputElement>(null);
  const sourceSelection = useCallback(() => {}, []);
  const currentFolder = folders.find(f => f.id === scope && !f.trashed);
  const folderRequested = !["all", "recent", "favorites", "trash", "sources", "shared"].includes(scope);
  const missingFolder = folderRequested && !currentFolder;
  const writable = scope === "shared" ? false : folderRequested ? currentFolder?.can_write === true : account?.can_create === true;
  const selectedWritable = selected?.can_write === true;
  const menuFile = menu ? [...files, ...trash].find(f => f.id === menu.id) : null;
  const capabilityKey = menuFile && !menuFile.trashed ? JSON.stringify([scope, menuFile.id, menuFile.version, menuFile.revision]) : "";
  const currentCapability = capability?.key === capabilityKey ? capability : null;
  const canDiscuss = currentCapability?.value?.supported === true || currentCapability?.value?.inspectable === true;
  let capabilityHint = "Dateiformat wird geprüft …";
  if (currentCapability?.error) capabilityHint = currentCapability.error;
  else if (currentCapability?.value) capabilityHint = currentCapability.value.supported
    ? "Öffnet einen Entwurf. Du sendest selbst."
    : currentCapability.value.inspectable
      ? "Lumen prüft die Datei mit verfügbaren Werkzeugen."
      : currentCapability.value.reason || "Für dieses Dateiformat ist kein Lumen-Text verfügbar.";
  const checkedWritable = checked.length > 0 && selectionFiles.concat(trash).filter(f => checked.includes(f.id)).every(f => f.can_write);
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

  useEffect(()=>{
    if(!loaded||initialSelection.current)return;
    initialSelection.current=true;
    const query=new URLSearchParams(location.search),request=query.get("workshop")??query.get("selection");
    if(!request)return;
    const ids=request.split(",");if(ids.length>20||ids.some(id=>!/^\w{8}(?:-\w{4}){3}-\w{12}$/.test(id)))return;
    const controller=new AbortController();
    void Promise.all(ids.map(id=>api<FileRow>("/files/"+id,undefined,undefined,controller.signal))).then(chosen=>{
      if(controller.signal.aborted)return;
      if(query.has("workshop"))setWorkshop(chosen);
      else {setLinkedFiles(chosen);setChecked(ids);setSelected(chosen[0]??null);}
    }).catch(e=>{if(!controller.signal.aborted)setError(e.message);});
    return()=>controller.abort();
  },[loaded]);
  function folderPath(folder: FolderRow): string {
    const parts = [folder.name]; let parent = folder.parent_id;
    for (let n = 0; parent && n < 32; n++) { const row = folders.find(f => f.id === parent); if (!row) break; parts.unshift(row.name); parent = row.parent_id; }
    return parts.join(" / ");
  }
  const sharedScope = scope === "shared" || currentFolder?.shared_with_me === true;
  const sharedFolders = new Set(folders.filter(f => f.shared_with_me && !f.trashed).map(f => f.id));
  const children = folders.filter(f => scope === "trash" ? f.trashed : !f.trashed && (currentFolder ? f.parent_id === currentFolder.id : scope === "shared" ? f.shared_with_me && (!f.parent_id || !sharedFolders.has(f.parent_id)) : !f.parent_id && !f.shared_with_me));
  useEffect(() => {
    const next = q.trim();
    if (next === query) return;
    const timer = setTimeout(() => { setQuery(next); setOffset(0); }, 250);
    return () => clearTimeout(timer);
  }, [q, query]);
  async function preparationStatus(){setPreparationError("");try{setPreparation(await api<Preparation>("/drive/documents/status"));}catch(e){setPreparationError((e as Error).message);}}
  const rows = !loaded || missingFolder ? [] : scope === "trash" ? trash : files;
  const title = currentFolder?.name ?? tr(({ all: "Meine Dateien", shared: "Mit mir geteilt", recent: "Zuletzt geändert", favorites: "Favoriten", trash: "Papierkorb", sources: "Server-Verzeichnisse" } as Record<string, string>)[scope] || "Meine Dateien");

  type Stored = typeof usage;
  type Photos = {libraries: PhotoLibrary[]; supported_mimes: string[]};
  const noPhotos = (profile: Profile) => !!profile.user.capabilities && !profile.user.capabilities.includes("photos");
  function browsePath() {
    const params=new URLSearchParams({scope:folderRequested||scope==="sources"?"recent":scope,query,sort,filter,offset:String(offset)});
    if(folderRequested)params.set("folder",scope);
    return "/drive/browse?"+params;
  }
  function publish(profile: Profile, page: Inventory, stored: Stored, library: Photos) {
    setTrashCount(page.trash_count); setCanEmpty(page.can_empty);
    setPhotoLibraries(library.libraries); setPhotoMimes(library.supported_mimes); setAccount(profile);
    setFiles(page.items.filter(f=>!f.trashed)); setTrash(page.items.filter(f=>f.trashed)); setFolders(page.folders);
    setNextOffset(page.next_offset);setHits(page.matches);setUsage(stored);setLoaded(true);
  }
  async function load(signal?: AbortSignal) {
    const sequence=++loadSequence.current;
    const profileRequest = api<Profile>("/me", undefined, undefined, signal);
    const requests = [
      profileRequest,
      api<Inventory>(browsePath(),undefined,undefined,signal),
      api<Stored>("/files-storage", undefined, undefined, signal),
      profileRequest.then(profile => noPhotos(profile) ? {libraries: [], supported_mimes: []} : api<Photos>("/photos/settings", undefined, undefined, signal)),
    ] as const;
    const [profile, page, stored, library] = await Promise.all(requests).finally(() => Promise.allSettled(requests));
    const focus=selectedRef.current;
    let focused=page.items.find(f=>focus ? f.family===focus.family : f.id===initialId)??null;
    if(focus&&!focused){
      try{focused=await api<FileRow>("/files/"+focus.id,undefined,undefined,signal);}
      catch(e){if(![403,404].includes((e as {status?:number}).status??0))throw e;}
    }
    if (signal?.aborted || sequence!==loadSequence.current) return;
    publish(profile, page, stored, library);
    setSelected(old=>old?.id===focus?.id?focused:old);
  }
  useEffect(() => {
    const c = new AbortController();
    setLoaded(false);setChecked([]);setLinkedFiles([]);
    // What was last read for this view shows at once; the read behind it replaces it.
    const profile = lastRead<Profile>("/me"), page = lastRead<Inventory>(browsePath()), stored = lastRead<Stored>("/files-storage");
    const library = profile && noPhotos(profile) ? {libraries: [], supported_mimes: []} : lastRead<Photos>("/photos/settings");
    if (profile && page && stored && library) publish(profile, page, stored, library);
    load(c.signal).catch(e => { if (!c.signal.aborted) { if (gone(e)) setLoaded(false); setError(e.message); } });
    return () => c.abort();
  }, [scope,sort,filter,query,offset]);
  useEffect(() => {
    if (busy || modal || pending) return;
    const c = new AbortController();
    const stop = liveRefresh(() => { if (!document.hidden) load(c.signal).catch(e => { if (!c.signal.aborted) setError(e.message); }); }, 10000, kind => kind === "reset" || /^(file|folder|drive|photos)\./.test(kind));
    return () => { c.abort(); stop(); };
  }, [busy, modal, pending,scope,sort,filter,query,offset]);
  useEffect(() => { setChecked([]); }, [q, filter]);
  useEffect(() => {
    const c=new AbortController();setMenu(null);
    // A link to a file shows that file: on a narrow screen its details are a dialog.
    if(initialId)api<FileRow>("/files/"+initialId,undefined,undefined,c.signal).then(f=>{if(!c.signal.aborted){setSelected(f);if(compactInspector)setInspectorOpen(true);}}).catch(e=>{if(!c.signal.aborted)setError(e.message);});
    return()=>c.abort();
  }, [initialId]);
  useEffect(() => {
    setCapability(null);
    if (!menuFile || !capabilityKey) return;
    const c = new AbortController(), ref: Attachment = {id:menuFile.id,kind:"file",revision:menuFile.version,mode:"reference",title:menuFile.name};
    void sourceCapability(ref,c.signal).then(value => {
      if (c.signal.aborted) return;
      if (value.id !== ref.id || value.kind !== ref.kind || value.revision !== ref.revision || value.mode !== ref.mode) throw Error(tr("Die Quellenprüfung passt nicht mehr zur gewählten Datei."));
      setCapability({key:capabilityKey,value});
    }).catch(error => { if (!c.signal.aborted) setCapability({key:capabilityKey,error:(error as Error).message}); });
    return () => c.abort();
  }, [capabilityKey]);
  useEffect(() => {
    const c = new AbortController(); setVersions([]); setEvents([]); setText(""); setDetailsError("");
    if (selected) {
      Promise.all([
        api<FileRow[]>("/files/" + selected.id + "/versions", undefined, undefined, c.signal),
        api<Activity[]>("/files/" + selected.id + "/activity", undefined, undefined, c.signal),
      ]).then(([v, a]) => { if (!c.signal.aborted) { setVersions(v); setEvents(a); } }).catch(e => { if (!c.signal.aborted) setDetailsError(e.message); });
      if (textFile(selected)) accountFetch(url(selected), { signal: c.signal }).then(r => { if (!r.ok) throw Error(tr("Vorschau nicht verfügbar.")); return r.text(); }).then(s => { if (!c.signal.aborted) setText(s); }).catch(e => { if (!c.signal.aborted) setDetailsError(e.message); });
    }
    return () => c.abort();
  }, [selected?.id, selected?.revision]);
  useEffect(() => { if (modal) dialog.current?.showModal(); else dialog.current?.close(); }, [modal]);
  useEffect(() => {
    const media = matchMedia("(max-width:900px)"), change = () => setCompactInspector(media.matches);
    media.addEventListener("change", change);
    return () => media.removeEventListener("change", change);
  }, []);
  useEffect(() => {
    if (compactInspector && inspectorOpen) inspectorDialog.current?.showModal();
    else inspectorDialog.current?.close();
  }, [compactInspector, inspectorOpen]);
  async function run(fn: () => Promise<void>) {
    if (busy) return;
    setBusy(true); setError(""); setNotice("");
    try { await fn(); } catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  function changeScope(next: string) { setMenu(null); setInspectorOpen(false); setScope(next); setChecked([]); setSelected(null); setQ(""); setQuery("");setOffset(0); setFilter("all"); setError(""); setPending(null); }
  function openMenu(f: FileRow, opener: HTMLElement, x?: number, y?: number) {
    if (busy) return;
    const rect = opener.getBoundingClientRect();
    setMenu({ id: f.id, opener, x: x ?? rect.left, y: y ?? rect.bottom + 4 });
  }
  function properties(f: FileRow, opener: HTMLElement) {
    inspectorOpener.current = opener; setSelected(f); setTab("details");
    if (compactInspector) setInspectorOpen(true);
    else requestAnimationFrame(() => { inspector.current?.focus({ preventScroll: true }); inspector.current?.scrollIntoView({ block: "nearest" }); });
  }
  async function edit(f: FileRow, changes: Partial<FileRow>) {
    return api<FileRow>("/files/" + f.id, { name: f.name, folder_id: f.folder_id, trashed: f.trashed, revision: f.revision, ...changes }, "PATCH");
  }
  function reviewPurge(target:PurgeTarget) {
    setMenu(null); setInspectorOpen(false);
    void run(async () => {
      const preview = await api<PurgePreview>("/drive/trash",target);
      setPurge({target,preview});
    });
  }
  async function confirmPurge() {
    if (!purge) return;
    try {
      const result = await api<{deleted:true}>("/drive/trash",{...purge.target,confirmation:purge.preview.confirmation});
      if (!result.deleted) throw new Error(tr("Papierkorb geändert oder leer. Bitte erneut prüfen."));
      setChecked([]); setInspectorOpen(false); setSelected(null); selectedRef.current=null;
      setTrash([]); setCanEmpty(false);
      setNotice(tr("Endgültig gelöscht. Speicher wird später freigegeben."));
    } finally {
      setPurge(null);
      if (offset) setOffset(0);
      else await load();
    }
  }
  async function batchTrash() {
    const targets = selectionFiles.concat(trash).filter(f => checked.includes(f.id));
    let completed = 0;
    try { for (const f of targets) { await edit(f, { trashed: scope !== "trash" }); completed++; setChecked(ids => ids.filter(id => id !== f.id)); } }
    finally { await load(); setNotice(completed + " " + tr(scope === "trash" ? "Dateien wiederhergestellt." : "Dateien in den Papierkorb verschoben.")); }
  }
  async function batchMove() {
    const targets = selectionFiles.concat(trash).filter(f => checked.includes(f.id));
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
  async function upload(file: File, previous?: FileRow) {
    const folder = previous ? previous.folder_id : currentFolder?.id;
    if (previous ? !previous.can_write : !writable) throw new Error(tr("Dieser Speicherort ist nicht beschreibbar."));
    if (!account) throw new Error(tr("Konto wird geladen …"));
    const saved = await uploadDrive<FileRow>(file, account.user.id, folder ?? null, previous,
      (done, total) => setNotice(tr("Datei wird übertragen …") + " " + (total ? Math.round(done / total * 100) : 0) + "%")); setPending(null); await load(); setSelected(await api<FileRow>("/files/" + saved.id)); setNotice(tr("Datei hochgeladen."));
  }
  async function existing(name: string, folder: string | null) {
    const matching = await api<FileRow[]>("/files?destination=true&name=" + encodeURIComponent(name) + (folder ? "&folder=" + folder : ""));
    return matching.find(f => f.folder_id === folder);
  }
  async function receive(file: File) {
    if (!writable) throw new Error(tr("Dieser Speicherort ist nicht beschreibbar."));
    const previous = await existing(file.name, currentFolder?.id ?? null);
    if (previous) setPending([{ file, previous, label: file.name }]); else await upload(file);
  }
  /** Uploads a folder tree below the open folder, or (with `replace`) the confirmed new versions. One file at a time; a failed file does not stop the rest. */
  async function uploadMany(tree: TreeFile[], replace?: Replacement[]) {
    if (!replace && !writable) throw new Error(tr("Dieser Speicherort ist nicht beschreibbar."));
    if (!account) throw new Error(tr("Konto wird geladen …"));
    const total = replace?.length ?? tree.length;
    if (!total) throw new Error(tr("Der Ordner enthält keine Dateien."));
    const base = currentFolder?.id ?? null, user = account.user.id;
    type Place = { id: string | null; fresh: boolean };
    const places = new Map<string, Promise<Place>>(); // also remembers a refused folder, so its files fail without asking again
    const place = (names: string[]): Promise<Place> => {
      if (!names.length) return Promise.resolve({ id: base, fresh: false });
      const key = names.join("/");
      let found = places.get(key);
      if (!found) {
        found = place(names.slice(0, -1)).then(async parent => {
          const name = names[names.length - 1].trim();
          const old = parent.fresh ? undefined : folders.find(f => !f.trashed && f.name === name && (f.parent_id ?? null) === parent.id && (parent.id !== null || !f.shared_with_me));
          return old ? { id: old.id, fresh: false } : { id: (await api<FolderRow>("/file-folders", { name, parent_id: parent.id })).id, fresh: true };
        });
        places.set(key, found);
      }
      return found;
    };
    const conflicts: Replacement[] = [], failed: string[] = [];
    let done = 0, streak = 0;
    for (let index = 0; index < total; index++) {
      const file = replace ? replace[index].file : tree[index].file;
      const label = replace ? replace[index].label : [...tree[index].folders, file.name].join("/");
      const step = (index + 1) + " / " + total + " · " + label;
      try {
        let folder = replace ? replace[index].previous.folder_id : null;
        if (!replace) {
          setNotice(tr("Ordner wird hochgeladen …") + " " + step);
          const target = await place(tree[index].folders);
          const previous = target.fresh ? undefined : await existing(file.name, target.id);
          if (previous) { conflicts.push({ file, previous, label }); continue; }
          folder = target.id;
        }
        await uploadDrive<FileRow>(file, user, folder, replace?.[index].previous,
          (sent, size) => setNotice(tr(replace ? "Datei wird übertragen …" : "Ordner wird hochgeladen …") + " " + step + " · " + (size ? Math.round(sent / size * 100) : 100) + "%"));
        done++; streak = 0;
      } catch (e) {
        failed.push(label + ": " + (e as Error).message);
        // five failures in a row end the run (full storage, lost session); a per-cause rule if that stops too early
        if (++streak === 5) { failed.push(tr("Nach fünf Fehlern in Folge abgebrochen.")); break; }
      }
    }
    setPending(conflicts.length ? conflicts : null);
    await load();
    setNotice(done + " / " + total + " " + tr("Dateien hochgeladen."));
    if (failed.length) setError(tr("Nicht hochgeladen:") + " " + failed.slice(0, 5).join(" · ") + (failed.length > 5 ? " · " + tr("und weitere") + " " + (failed.length - 5) : ""));
  }
  function show(kind: string, file = selected) {
    if (file) setSelected(file);
    if (kind === "share" && file) { setShareTarget({kind:"file",id:file.id,name:file.name}); return; }
    setError(""); setNotice(""); setValue(kind === "edit-folder" ? currentFolder?.name ?? "" : kind === "rename" ? file?.name ?? "" : kind === "move" ? file?.folder_id ?? "" : ""); setParentChoice(kind === "edit-folder" ? currentFolder?.parent_id ?? "" : currentFolder?.id ?? ""); setModal(kind);
  }
  async function discussSelection(instruction:string){
    const targets=selectionFiles.filter(f=>checked.includes(f.id));
    if(!targets.length||targets.length>20)throw Error(tr("Bitte 1 bis 20 Dateien auswählen."));
    const refs:Attachment[]=targets.map(f=>({id:f.id,kind:"file",revision:f.version,mode:"reference",title:f.name}));
    for(const ref of refs){const value=await sourceCapability(ref);if(!value.supported&&!value.inspectable)throw Error(ref.title+": "+tr(value.reason));}
    discuss(refs,tr(instruction));
  }
  const moving = modal === "move" || modal === "move-many";
  const moveFolders = destinations;
  const parentFolders = destinations.filter(f => f.id !== (modal === "edit-folder" ? currentFolder?.id : undefined));
  const modalWritable = moving ? (modal === "move-many" ? checkedWritable : selectedWritable) : modal === "rename" ? selectedWritable : writable;
  const labels: Record<string, string> = { "file.created": "Dateiversion hochgeladen", "file.updated": "Name oder Ordner geändert", "file.trashed": "In Papierkorb verschoben", "file.restored": "Aus Papierkorb wiederhergestellt" };
  const fileActions = (f: FileRow, opener: HTMLElement) => <>
    <div className="lf-menu-caption">{f.name}</div>
    {!f.trashed && <><button role="menuitem" onClick={() => photoInLibrary(f) ? openPhotos(f.id) : openReader(f.id)}>{photoInLibrary(f) ? <Image size={17}/> : <BookOpen size={17}/>}{tr(photoInLibrary(f) ? "In Photos öffnen" : "In Lumen Reader öffnen")}</button>
      {photoInLibrary(f) && <button role="menuitem" onClick={() => openReader(f.id)}><BookOpen size={17}/>{tr("In Lumen Reader öffnen")}</button>}</>}
    {!f.trashed && <button role="menuitem" disabled={busy||!account?.can_create} onClick={()=>{toolOpener.current=opener;setCopying([f]);}}><Copy size={17}/>{tr("Kopie in Drive erstellen")}</button>}
    {!f.trashed&&(f.mime==="application/pdf"||/\.pdf$/i.test(f.name))&&<button role="menuitem" onClick={()=>{toolOpener.current=opener;setWorkshop([f]);}}><FileText size={17}/>{tr("PDF-Werkstatt")}</button>}
    <a role="menuitem" href={url(f)} download><Download size={17}/>{tr("Herunterladen")}</a>
    {!f.trashed && <button role="menuitem" onClick={()=>{toolOpener.current=opener;setReuse(f);}}><ExternalLink size={17}/>{tr("In Lumen verwenden …")}</button>}
    {!f.trashed && <details><summary><Sparkles size={17}/><span>{tr("Mit Lumen …")}<small>{tr(capabilityHint)}</small></span><ChevronRight size={15}/></summary>
      <div role="group" aria-label={tr("Mit Lumen …")}>{lumenFileActions.map(([label, instruction]) => <button key={label} role="menuitem" disabled={busy || !canDiscuss}
        onClick={() => { if (canDiscuss) discuss([{id:f.id,kind:"file",revision:f.version,mode:"reference",title:f.name}], tr(instruction)); }}>{tr(label)}</button>)}</div>
    </details>}
    <hr/>
    {!f.trashed && <>
      <button role="menuitem" disabled={busy} onClick={() => show("share", f)}><Share2 size={17}/>{tr("Teilen")}</button>
      <button role="menuitem" disabled={busy} onClick={() => run(async () => { await api("/files/" + f.id + "/favorite", {favorite:!f.favorite}, "PUT"); await load(); })}><Star size={17}/>{tr(f.favorite ? "Aus Favoriten entfernen" : "Zu Favoriten hinzufügen")}</button>
      {f.can_write && <><button role="menuitem" disabled={busy} onClick={() => show("rename", f)}><Pencil size={17}/>{tr("Umbenennen")}</button><button role="menuitem" disabled={busy} onClick={() => show("move", f)}><Folder size={17}/>{tr("Verschieben")}</button></>}
    </>}
    {f.can_write && <button role="menuitem" disabled={busy} onClick={() => run(async () => { await edit(f,{trashed:!f.trashed}); await load(); })}>{f.trashed ? <RotateCcw size={17}/> : <Trash2 size={17}/>}{tr(f.trashed ? "Wiederherstellen" : "In Papierkorb")}</button>}
    {f.trashed && f.can_purge && <button role="menuitem" disabled={busy} onClick={()=>reviewPurge({files:[f.id]})}><Trash2 size={17}/>{tr("Endgültig löschen")}</button>}
    <hr/><button role="menuitem" onClick={() => properties(f,opener)}><Info size={17}/>{tr("Eigenschaften")}</button>
  </>;
  const inspectorContent = <>
        <div className="lf-inspecttitle">{tr("DATEI-EINBLICK")}{selected && <button aria-label={tr("Vorschau schließen")} onClick={() => compactInspector ? setInspectorOpen(false) : setSelected(null)}><X size={15}/></button>}</div>
        {selected && scope !== "sources" ? <>
          <div className="lf-preview">{imageFile(selected) ? <img src={url(selected) + "?preview=true"} alt={selected.name}/> : textFile(selected) ? <pre>{text || tr("Textvorschau wird geladen …")}</pre> : <div className="lf-document"><FileText size={48} strokeWidth={1}/><strong>{selected.name.split(".").pop()?.toUpperCase()}</strong></div>}</div>
          <h2>{selected.name}</h2><p className="lf-small">{bytes(selected.size)} · {tr("Version")} {selected.version}</p>
          <div className="lf-fileactions">
            {selected.trashed ? <button className="primary" disabled={!selectedWritable || busy} onClick={() => run(async () => { await edit(selected, {trashed:false}); await load(); })}><RotateCcw size={16}/>{tr("Wiederherstellen")}</button> : <button className="primary" onClick={() => photoInLibrary(selected) ? openPhotos(selected.id) : openReader(selected.id)}>{photoInLibrary(selected) ? <Image size={17}/> : <BookOpen size={17}/>}{tr(photoInLibrary(selected) ? "In Photos öffnen" : "In Lumen Reader öffnen")}</button>}
            <a href={url(selected)} download aria-label={tr("Herunterladen")}><Download size={17}/></a>
            <button aria-label={tr("Aktionen für") + " " + selected.name} aria-haspopup="menu" disabled={busy} onClick={e => openMenu(selected,e.currentTarget)}><MoreHorizontal size={19}/></button>
          </div>
          {selected.trashed && selected.can_purge && <button className="lf-delete" disabled={busy} onClick={()=>reviewPurge({files:[selected.id]})}><Trash2 size={16}/>{tr("Endgültig löschen")}</button>}
          <div className="lf-tabs">{[["details", "Details"], ["versions", "Versionen"], ["activity", "Aktivität"]].map(([id, name]) => <button key={id} aria-pressed={tab === id} className={tab === id ? "active" : ""} onClick={() => setTab(id)}>{tr(name)}</button>)}</div>
          {detailsError && <p className="error" role="alert">{detailsError}</p>}
          {tab === "details" && <dl><dt>{tr("Speicherort")}</dt><dd>{folders.find(f => f.id === selected.folder_id)?.name ?? tr("Alle Dateien")}</dd><dt>{tr("Zugriff")}</dt><dd>{tr(selected.can_write ? "Du kannst bearbeiten" : "Du kannst ansehen")}</dd><dt>{tr("Typ")}</dt><dd>{selected.mime}</dd><dt>{tr("Erstellt")}</dt><dd>{date(selected.created)}</dd><dt>{tr("Geändert")}</dt><dd>{date(selected.updated)}</dd></dl>}
          {tab === "versions" && <div className="lf-versions">{versions.map(v => <div key={v.id}><strong>{tr("Version")} {v.version} {v.current && "· " + tr("Aktuell")}</strong><small>{new Date(v.created).toLocaleString(locale())} · {bytes(v.size)}</small><a href={url(v)} download>{tr("Herunterladen")}</a>{!v.current && selectedWritable && !selected.trashed && <button disabled={busy} onClick={() => run(async () => { const head = versions.find(x => x.current); if (!head) throw Error(tr("Bitte neu laden.")); const restored = await api<FileRow>("/files/" + v.id + "/restore?replaces=" + head.id, {}); await load(); setSelected(restored); setNotice(tr("Ältere Fassung als neue Version wiederhergestellt.")); })}>{tr("Als neue Fassung")}</button>}</div>)}</div>}
          {tab === "activity" && <div className="lf-activity">{events.map((e, i) => <div key={i}><span>{tr(labels[e.kind] ?? "Datei geändert")}</span><small>{new Date(e.created).toLocaleString(locale())}</small></div>)}{!events.length && <p className="lf-small">{tr("Noch keine Aktivitäten aufgezeichnet.")}</p>}</div>}
          {!selected.trashed && <InChat kind="file" id={selected.id} title={selected.name}/>}

        </> : <div className="lf-empty"><FileText size={38}/><h3>{tr("Ein Blick genügt.")}</h3><p>{tr("Wähle eine Datei für Vorschau, Details und Versionen.")}</p></div>}
  </>;
  const actionMenu = menu && menuFile && <FileMenu label={tr("Dateiaktionen")} target={menu} close={() => setMenu(old => old === menu ? null : old)}>{fileActions(menuFile,menu.opener)}</FileMenu>;
  return <section className="lf-shell" aria-label="Lumen Drive">
    <header className="lf-header"><div className="lf-brand"><AppIcon name="drive" size={32}/>LUMEN <small>DRIVE</small></div><label className="lf-search"><Search size={17}/><input aria-label={tr("Dateien durchsuchen")} placeholder={tr("Name oder Inhalt suchen …")} value={q} onChange={e => setQ(e.target.value)}/></label><span className="lf-space"><span className="dot"/>{tr("Deine Dateien")}</span></header>
    <div className="lf-layout">
      <aside className="lf-nav"><button className="primary" disabled={busy || !writable || scope === "sources" || scope === "trash"} aria-haspopup={canPickFolder ? "menu" : undefined} onClick={e => canPickFolder ? setUploadMenu(menuBelow("upload", e.currentTarget)) : picker.current?.click()}><Upload size={17}/>{tr("Hochladen")}</button><input ref={picker} type="file" hidden disabled={busy || !writable} onChange={e => { const file = e.target.files?.[0]; e.target.value = ""; if (file) void run(() => receive(file)); }}/>
        <input ref={element => { folderPicker.current = element; element?.setAttribute("webkitdirectory", ""); }} type="file" multiple hidden disabled={busy || !writable} onChange={e => { const tree = pickedTree(e.target.files!); e.target.value = ""; void run(() => uploadMany(tree)); }}/>
        {uploadMenu && <FileMenu label={tr("Hochladen")} target={uploadMenu} close={() => setUploadMenu(null)}><button role="menuitem" onClick={() => picker.current?.click()}><Upload size={17}/>{tr("Datei hochladen")}</button><button role="menuitem" onClick={() => folderPicker.current?.click()}><FolderUp size={17}/>{tr("Ordner hochladen")}</button></FileMenu>}
        <nav aria-label={tr("Dateibereiche")}>{[["all", "Meine Dateien", Folder], ["recent", "Zuletzt geändert", Clock], ["favorites", "Favoriten", Star], ["shared", "Mit mir geteilt", Share2], ["trash", "Papierkorb", Trash2], ["sources", "Server-Verzeichnisse", Server]].map(([id, name, Icon]) => { const I = Icon as typeof Folder; return <button key={id as string} className={scope === id ? "active" : ""} onClick={() => changeScope(id as string)}><I size={17}/>{tr(name as string)}{id === "trash" && trashCount!==null && <small>{trashCount}</small>}</button>; })}</nav>
        <div className="lf-navlabel">{tr("ORDNER")}<button aria-label={tr("Neuer Ordner")} disabled={!writable || busy} onClick={() => show("folder")}><FolderPlus size={15}/></button></div>
        <DriveFolders folders={folders.filter(folder => !!folder.shared_with_me === sharedScope)} current={scope} select={changeScope}/>
        {!folders.some(folder => !folder.trashed && !!folder.shared_with_me === sharedScope) && loaded && <p className="lf-small">{tr("Noch keine Ordner.")}</p>}
        <div className="lf-storage"><Server size={16}/>{tr("Belegter Speicher")}<p>{bytes(usage.used)}</p><small>{bytes(usage.files)} {tr("Dateien")} · {bytes(usage.application)} {tr("Anwendungsdaten")}</small><small>{tr("Einschließlich Versionen und Papierkorb.")}</small></div>
      </aside>
      <div className="lf-main" onDragOver={e => { if (writable && !busy) e.preventDefault(); }} onDrop={e => { e.preventDefault(); if (!writable || busy || scope === "trash" || scope === "sources") return; const entries = [...e.dataTransfer.items].map(item => item.webkitGetAsEntry?.()).filter(entry => !!entry); if (entries.some(entry => entry.isDirectory)) { void run(async () => uploadMany(await droppedTree(entries))); return; } if (e.dataTransfer.files.length !== 1) { setError(tr("Bitte jeweils eine Datei oder einen Ordner ablegen.")); return; } void run(() => receive(e.dataTransfer.files[0])); }}>
        <div className="lf-eyebrow">{tr("DEINE DATEIEN")}</div>
        <div className={scope==="trash"?"lf-title lf-trash-title":currentFolder?"lf-title lf-folder-title":"lf-title"}><div>{currentFolder && <button className="lf-back" onClick={() => changeScope(currentFolder?.parent_id ?? "all")}><ArrowLeft size={13}/>{folders.find(f => f.id === currentFolder?.parent_id)?.name ?? tr("Alle Dateien")}</button>}<h1>{currentFolder ? folderPath(currentFolder) : title}</h1><p>{scope === "trash" ? tr("Wähle Dateien zum Wiederherstellen oder endgültigen Löschen aus.") : tr("Deine Dateien. Gemeinsam nutzbar. Unter deiner Kontrolle.")}</p></div>
          {scope==="trash" && <button className="secondary" disabled={!loaded || busy || !canEmpty} onClick={()=>reviewPurge({all:true})}><Trash2 size={16}/>{tr("Papierkorb leeren")}</button>}
          {currentFolder && <a href={"/api/files-zip?folder=" + currentFolder.id} download aria-label={tr("Ordner als ZIP herunterladen")} title={tr("Ordner als ZIP herunterladen")}><Download size={16}/></a>}{currentFolder && <button aria-label={tr("Ordner teilen")} disabled={busy} onClick={()=>setShareTarget({kind:"folder",id:currentFolder.id,name:currentFolder.name})}><Share2 size={16}/></button>}{currentFolder && writable && <><button disabled={busy} onClick={() => show("edit-folder")} aria-label={tr("Ordner bearbeiten")}><Pencil size={16}/></button><button disabled={busy} aria-label={tr("Leeren Ordner in Papierkorb legen")} onClick={() => run(async () => { await api("/file-folders/" + currentFolder.id, {name:currentFolder.name, parent_id:currentFolder.parent_id, revision:currentFolder.revision, trashed:true}, "PATCH"); changeScope(currentFolder.parent_id ?? "all"); await load(); })}><Trash2 size={16}/></button></>}<button className="secondary" aria-label={tr("Aktualisieren")} disabled={busy} onClick={() => run(() => load())}><RefreshCw size={16}/></button></div>
        {currentFolder && <InChat closed kind="folder" id={currentFolder.id} title={currentFolder.name}/>}
        {error && !modal && <p className="error" role="alert">{error}</p>}{notice && <p className="lf-notice" role="status">{notice}</p>}
        {missingFolder && loaded && <p role="alert">{tr("Dieser Ordner ist nicht mehr verfügbar.")} <button onClick={() => changeScope("all")}>{tr("Alle Dateien")}</button></p>}
        {scope === "sources" ? <Sources onActive={sourceSelection}/> : <>
          {pending && <div className="lf-conflict" role="region" aria-label={tr("Dateikonflikt")}><strong>{pending.length === 1 ? pending[0].label : pending.length + " " + tr("Dateien")}</strong><p>{tr(pending.length === 1 ? "Diese Datei existiert bereits. Als neue Version speichern? Die bisherige Fassung bleibt erhalten." : "Diese Dateien existieren bereits. Als neue Versionen speichern? Die bisherigen Fassungen bleiben erhalten.")}</p>{pending.length > 1 && <p className="lf-small">{pending.slice(0, 5).map(item => item.label).join(" · ")}{pending.length > 5 && " …"}</p>}<button className="primary" disabled={busy} onClick={() => run(() => pending.length === 1 ? upload(pending[0].file, pending[0].previous) : uploadMany([], pending))}>{tr(pending.length === 1 ? "Neue Version speichern" : "Neue Versionen speichern")}</button><button disabled={busy} onClick={() => setPending(null)}>{tr("Abbrechen")}</button></div>}
          {(scope === "all" || scope === "shared" || currentFolder || scope === "trash") && <div className="lf-folders">{children.map(f => <button disabled={busy || (f.trashed && !f.can_write)} key={f.id} onClick={() => f.trashed ? run(async () => { await api("/file-folders/"+f.id,{name:f.name,parent_id:f.parent_id,revision:f.revision,trashed:false},"PATCH"); await load(); }) : changeScope(f.id)}><Folder size={27}/><strong>{f.name}</strong><small>{f.trashed ? tr("Wiederherstellen") : f.count + " " + tr("Dateien")}</small></button>)}{writable && scope !== "trash" && <button className="lf-newfolder" disabled={busy} onClick={() => show("folder")}><FolderPlus size={27}/><strong>{tr("Neuer Ordner")}</strong><small>{tr("Dateien übersichtlich ablegen")}</small></button>}</div>}
          <details className="lf-search-settings" onToggle={e=>{if(e.currentTarget.open)void preparationStatus();}}><summary>{tr("Inhaltssuche & Vorbereitung")}</summary>
            <p>{tr("Lumen bereitet unterstützte Dokumente lokal vor. Noch offene Dateien sind nicht vollständig durchsuchbar.")}</p>
            {preparationError&&<p role="alert">{preparationError}</p>}
            {preparation&&<><label><input type="checkbox" checked={preparation.enabled} disabled={busy} onChange={e=>{const enabled=e.target.checked;void run(async()=>{await api("/drive/documents/settings",{enabled},"PUT");await preparationStatus();setHits([]);});}}/>{tr("Inhalte automatisch für Suche vorbereiten")}</label>
              <p>{preparation.states.map(v=>`${tr(({complete:"Bereit",partial:"Teilweise vorbereitet",queued:"Ausstehend",failed:"Fehlgeschlagen",budget:"Speicherbudget erreicht",unsupported:"Format nicht unterstützt"} as Record<string,string>)[v.state]??v.state)}: ${v.count}`).join(" · ")}</p>
              <p>{tr("Ableitungen")}: {bytes(preparation.states.reduce((n,v)=>n+v.bytes,0))} · {tr("Budget je Nutzer")}: {bytes(preparation.account_budget)}. {tr("Datenbankindizes benötigen zusätzlichen Speicher. Originale bleiben unverändert.")}</p>
              <button disabled={busy} onClick={()=>void run(async()=>{await api("/drive/documents/retry",{});await preparationStatus();})}>{tr("Fehlgeschlagene Vorbereitung erneut versuchen")}</button></>}
          </details>
          {q.trim()!==query&&<p role="status">{tr("Inhalte werden durchsucht …")}</p>}
          <div className="lf-sectiontitle"><h2>{tr("Dateien & Dokumente")}</h2><small>{rows.length} {tr("Elemente")}</small></div>
          <div className="lf-toolbar">{[["all", "Alle"], ["docs", "Dokumente"], ["images", "Bilder"]].map(([id, name]) => <button key={id} className={filter === id ? "active" : ""} onClick={() => {setOffset(0);setFilter(id);}}>{tr(name)}</button>)}<button disabled={busy || !rows.length} onClick={() => setChecked(rows.map(f => f.id))}>{tr("Diese Seite auswählen")}</button><select aria-label={tr("Dateien sortieren")} value={sort} onChange={e => {setOffset(0);setSort(e.target.value);}}><option value="updated">{tr("Zuletzt geändert")}</option><option value="name">{tr("Name")}</option><option value="size">{tr("Größe")}</option></select><button aria-label={tr("Listenansicht")} aria-pressed={view === "list"} onClick={() => setView("list")}><List size={17}/></button><button aria-label={tr("Kachelansicht")} aria-pressed={view === "grid"} onClick={() => setView("grid")}><LayoutGrid size={17}/></button></div>
          {checked.length > 0 && <div className="lf-selection"><span>{checked.length} {tr("ausgewählt")}</span><button disabled={!checkedWritable || busy} onClick={() => run(batchTrash)}>{scope === "trash" ? <RotateCcw size={14}/> : <Trash2 size={14}/>} {tr(scope === "trash" ? "Wiederherstellen" : "In Papierkorb")}</button>{scope==="trash" ?
              <button className="lf-delete" disabled={busy || !checked.every(id=>trash.some(f=>f.id===id && f.can_purge))} onClick={()=>reviewPurge({files:checked})}><Trash2 size={14}/>{tr("Endgültig löschen")}</button> :
              <button disabled={!checkedWritable || busy} onClick={() => show("move-many")}><Folder size={14}/> {tr("Verschieben")}</button>}{scope!=="trash"&&<><a href={checked.length === 1 ? "/api/files/" + checked[0] + "/content" : "/api/files-zip?" + checked.map(id => "file=" + id).join("&")} download><Download size={14}/> {tr(checked.length === 1 ? "Herunterladen" : "Als ZIP herunterladen")}</a><button disabled={busy||!selectionFiles.filter(f=>checked.includes(f.id)).every(f=>f.mime==="application/pdf"||/\.pdf$/i.test(f.name))} onClick={e=>{toolOpener.current=e.currentTarget;setWorkshop(selectionFiles.filter(f=>checked.includes(f.id)));}}><FileText size={14}/>{tr("PDF-Werkstatt")}</button><button disabled={busy||!account?.can_create} onClick={e=>{toolOpener.current=e.currentTarget;setCopying(selectionFiles.filter(f=>checked.includes(f.id)));}}><Copy size={14}/>{tr("Kopieren")}</button><details><summary>{tr("Mit Lumen …")}</summary>{lumenFileActions.map(([label,instruction])=><button key={label} disabled={busy||checked.length>20} onClick={()=>void run(()=>discussSelection(tr(instruction)))}>{tr(label)}</button>)}</details></>}
            <button disabled={busy} onClick={() => setChecked([])}>{tr("Aufheben")}</button></div>}
          {loaded&&(offset>0||nextOffset!==null)&&<nav className="lf-pagination" aria-label={tr("Dateiseiten")}><button disabled={busy||offset===0} onClick={()=>{setOffset(Math.max(0,offset-100));setSelected(null);}}>{tr("Vorherige Seite")}</button><span>{tr("Seite")} {offset/100+1}</span><button disabled={busy||nextOffset===null} onClick={()=>{if(nextOffset!==null){setOffset(nextOffset);setSelected(null);}}}>{tr("Nächste Seite")}</button></nav>}
          {view === "list" && <div className="lf-tablehead"><span/><span>{tr("Name")}</span><span>{tr("Geändert")}</span><span>{tr("Größe")}</span><span/></div>}
          <div className={view === "grid" ? "lf-files lf-grid" : "lf-files"}>{rows.map(f => <div key={f.id} className={selected?.id === f.id ? "lf-row selected" : "lf-row"}
            onContextMenu={e => { e.preventDefault(); openMenu(f,e.currentTarget.querySelector<HTMLButtonElement>(".lf-filebutton")!,e.clientX,e.clientY); }}
            onKeyDown={e => { if (e.key === "ContextMenu" || (e.shiftKey && e.key === "F10")) { e.preventDefault(); openMenu(f,e.currentTarget.querySelector<HTMLButtonElement>(".lf-filebutton")!); } }}>
            <input type="checkbox" aria-label={f.name + " " + tr("auswählen")} checked={checked.includes(f.id)} onChange={e => setChecked(ids => e.target.checked ? [...ids, f.id] : ids.filter(id => id !== f.id))}/>
            <button className="lf-filebutton" onClick={e => compactInspector ? properties(f,e.currentTarget) : setSelected(f)} onDoubleClick={() => { if (!f.trashed) photoInLibrary(f) ? openPhotos(f.id) : openReader(f.id); }} aria-pressed={selected?.id === f.id}><span className="lf-fileicon">{imageFile(f) ? <Image size={21}/> : <FileText size={21}/>}</span><span><strong>{f.name}</strong><small>{folders.find(d => d.id === f.folder_id)?.name ?? tr("Ohne Ordner")} · {tr("Version")} {f.version}</small>{hits?.find(h=>h.id===f.id)?.matches.slice(0,1).map((m,i)=><small className="lf-match" key={i}>{m.snippet}</small>)}</span></button><span className="lf-date">{date(f.updated)}</span><span className="lf-size">{bytes(f.size)}</span>
            <button className="lf-more" aria-label={tr("Aktionen für") + " " + f.name} aria-haspopup="menu" aria-expanded={menu?.id === f.id} disabled={busy} onClick={e => openMenu(f,e.currentTarget)}><MoreHorizontal size={19}/></button>
            {hits?.find(h=>h.id===f.id)?.matches.slice(0,1).map((m,i)=><a className="lf-hit-link" key={i} href={presentationLink(m.open_url)}>{tr("Fundstelle öffnen")}{m.location.page?" · "+tr("Seite")+" "+m.location.page:m.location.sheet?" · "+tr("Blatt")+" "+m.location.sheet:""}</a>)}
          </div>)}</div>
          {!loaded ? <Loading label={tr("Dateien werden geladen …")}/> : !rows.length && !((scope === "shared" || scope === "trash") && children.length) && <div className="lf-empty"><Folder size={38}/><h3>{tr(q || filter !== "all" ? "Keine passenden Dateien" : scope === "trash" ? "Der Papierkorb ist leer" : scope === "shared" ? "Noch keine Freigaben." : "Platz für deine Dateien")}</h3>{scope !== "trash" && <p>{tr(scope === "shared" ? "Mit dir geteilte Dateien und Ordner erscheinen hier." : "Dateien hochladen oder hier ablegen.")}</p>}{!files.length && scope === "all" && <p>{tr("Gedächtnis und Anhänge bleiben in ihren Apps. Auftragsergebnisse erscheinen hier, sobald du sie in Drive speicherst.")}</p>}</div>}
        </>}
      </div>
      {!compactInspector && <aside ref={inspector} tabIndex={-1} className="lf-inspector" aria-label={tr("Datei-Einblick")}>{inspectorContent}</aside>}
      <dialog ref={inspectorDialog} className="lf-dialog lf-details-dialog" aria-label={tr("Eigenschaften")} onClose={() => { setInspectorOpen(false); inspectorOpener.current?.focus({preventScroll:true}); }}>{compactInspector && <div className="lf-inspector">{inspectorContent}</div>}{compactInspector && inspectorOpen && actionMenu}</dialog>
    </div>
    {!(compactInspector && inspectorOpen) && actionMenu}
    {copying&&<DriveCopy files={copying} close={()=>{setCopying(null);restoreToolFocus();}} copied={async(id)=>{setChecked(ids=>ids.filter(v=>v!==id));await load();}}/>}
    {workshop&&<Suspense fallback={<p role="status">{tr("PDF-Werkstatt wird geladen …")}</p>}><PDFWorkshop files={files.filter(f=>f.mime==="application/pdf"||/\.pdf$/i.test(f.name))} initial={workshop} close={()=>{setWorkshop(null);restoreToolFocus();}} saved={()=>load()}/></Suspense>}
    {reuse&&<DriveReuse areas={account?.user.capabilities} file={reuse} close={()=>{setReuse(null);restoreToolFocus();}}/>}
    {shareTarget && <DriveShare key={shareTarget.kind+shareTarget.id} target={shareTarget} close={()=>setShareTarget(null)}/>}
    {purge && <ConfirmPurge preview={purge.preview} all={"all" in purge.target} busy={busy}
      cancel={()=>setPurge(null)} confirm={()=>void run(confirmPurge)}/>}
    <dialog ref={dialog} className="lf-dialog" onClose={() => setModal("")} onCancel={e => { if (busy) e.preventDefault(); }} aria-label={tr(modal === "edit-folder" ? "Ordner bearbeiten" : modal === "folder" ? "Neuer Ordner" : modal === "move-many" ? "Dateien verschieben" : modal === "move" ? "Datei verschieben" : "Datei umbenennen")}>
      <form onSubmit={e => { e.preventDefault(); void run(async () => { if (modal === "folder") { if (!writable) throw new Error(tr("Dieser Speicherort ist nicht beschreibbar.")); const f = await api<FolderRow>("/file-folders", { name: value, parent_id: parentChoice || null }); await load(); setScope(f.id); } else if (modal === "edit-folder" && currentFolder) { await api("/file-folders/"+currentFolder.id,{name:value,parent_id:parentChoice || null,revision:currentFolder.revision},"PATCH"); await load(); } else if (modal === "move-many") { await batchMove(); } else if (selected) { await edit(selected, modal === "move" ? { folder_id: value || null } : { name: value }); await load(); } setModal(""); }); }}>
        <div className="lf-dialogtitle"><h2>{tr(modal === "edit-folder" ? "Ordner bearbeiten" : modal === "folder" ? "Neuer Ordner" : modal === "move-many" ? "Dateien verschieben" : modal === "move" ? "Datei verschieben" : "Datei umbenennen")}</h2><button type="button" disabled={busy} aria-label={tr("Schließen")} onClick={() => setModal("")}><X size={18}/></button></div>
        {modal === "move-many" && <p>{checked.length} {tr("Dateien ausgewählt. Bei einem Konflikt bleiben die übrigen Dateien ausgewählt.")}</p>}
        <><label>{tr(moving ? "Zielordner" : "Name")}{moving ? <select disabled={busy} value={value} onChange={e => setValue(e.target.value)}><option value="" disabled={selected?.shared_with_me || currentFolder?.shared_with_me}>{tr("Ohne Ordner")}</option>{moveFolders.map(f => <option key={f.id} value={f.id}>{folderPath(f)}</option>)}</select> : <input autoFocus value={value} onChange={e => setValue(e.target.value)} required maxLength={200}/>}</label>{(modal === "folder" || modal === "edit-folder") && <label>{tr("Übergeordneter Ordner")}<select value={parentChoice} onChange={e => setParentChoice(e.target.value)}><option value="" disabled={modal === "edit-folder" && currentFolder?.shared_with_me}>{tr("Ohne Ordner")}</option>{modal === "edit-folder" && currentFolder?.parent_id && !parentFolders.some(f => f.id === currentFolder.parent_id) && <option value={currentFolder.parent_id}>{tr("Übergeordneten Ordner beibehalten")}</option>}{parentFolders.map(f => <option key={f.id} value={f.id}>{folderPath(f)}</option>)}</select></label>}<footer><button type="button" disabled={busy} onClick={() => setModal("")}>{tr("Abbrechen")}</button><button className="primary" disabled={busy || !modalWritable || (modal === "move-many" && !checked.length)}>{busy ? tr("Wird gespeichert …") : tr(moving ? "Verschieben" : "Speichern")}</button></footer></>
        {error && <p className="error" role="alert">{error}</p>}{notice && <p role="status">{notice}</p>}
      </form>
    </dialog>
  </section>;
}
