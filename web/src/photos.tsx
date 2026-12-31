import { PhotoCover } from "./photo-cover";
import { Suspense, useEffect, useLayoutEffect, useMemo, useRef, useState, type RefObject, type ComponentProps } from "react";
import { CalendarDays, Compass, ScanFace, Shapes, Camera, Folder, FolderHeart, Images, LoaderCircle, LockKeyhole, MapPin, Maximize2, PanelRight, Plus, RefreshCw, Search, Star, Trash2, X } from "lucide-react";
import { api, states, type Profile, type Task } from "./api";
import { isDesktopPresentation } from "./app-routes";
import { Answer } from "./answer";
import { decimal, gapped, locale, tr } from "./i18n";
import { Empty, PageTitle, later } from "./ui";
import "./photos.css";
import PhotoText from "./photo-text";
import PhotoEditor from "./photo-editor";
import PhotoMap, { placeTitle, type PhotoPlace } from "./photo-map";
import PhotoDiscover, { type DiscoveryFilter } from "./photo-discover";
import PhotoAnnotations from "./photo-annotations";
import PhotoImport from "./photo-import";
import { PhotoUploadLine, usePhotoUpload } from "./photo-upload";
import { AccountPhotoSettings, ShowPhotoFolder, type PhotoLibraries, type PhotoLibrary } from "./photo-settings";
import PhotoSimilar from "./photo-similar";
import PhotoLabels from "./photo-labels";
import {ConfirmPurge, emptyTrash, reviewTrash, type PurgePreview, type PurgeTarget} from "./drive-trash";
import PhotoBulk from "./photo-bulk";
import PhotoDuplicates from "./photo-duplicates";
import PhotoTimeline from "./photo-timeline";
import { captureTitle, monthOf, monthTitle, placeOf } from "./photo-dates";
import { VirtualGrid } from "./photo-grid";
import PhotoLightbox from "./photo-lightbox";
import PhotoPlayback from "./photo-playback";
import { AttachPhoto } from "./photo-material";
import type { Attachment } from "./context-picker";
import { appendPage, readPhotoPage, restorePhotoFeed, type PhotoFeed as Feed } from "./photo-feed";
import { PhotoThumbnailCache } from "./photo-thumbnail-cache";
import PhotoThumbnail from "./photo-thumbnail";

const LockedPhotos = later(() => import("./photo-locked"));

export type Photo = {
  match?: "words" | "part" | "sense";
  mime: string; favorite: boolean; revision: number; folder_id: string | null; trashed: boolean;
  id: string; family: string; shared_by?: string; shared_folder?: string; can_write: boolean; name: string; size: number; created: string; version: number;
  width: number | null; height: number | null; ready: boolean; processed_at: string | null;
  display_time?: string; in_project?: boolean;
  live_video_id?: string | null;
  metadata: { captured_local?: string; captured_source?: "file" | "name"; make?: string; model?: string; latitude?: number; longitude?: number; playback_id?:string; duration_ms?:number } | null;
  task: { id: string; title?: string; state: string; error: string | null } | null;
};
type Album = { can_write: boolean; id: string; title: string; revision: number; count: number; covers: string[] };
type AlbumPage = { items: Album[]; next_cursor: string | null };
type Place = PhotoPlace & { cover_id: string };
type PlacePage = { items: Place[]; next_cursor: string | null };
type Scope = "timeline" | "duplicates" | "import" | "discover" | "people" | "motifs" | "discovery" | "library" | "collections" | "favorites" | "trash" | "album" | "places" | "locked";
type Counts = { library: number; favorites: number; trash: number; can_empty?: boolean };
export type PhotoNavigation = {
  scope: Scope; album: Album | null; place: Place | null; discovery: DiscoveryFilter | null;
  q: string; query: string; detailMode: boolean; selectedId?: string; initialId?: string;
  start?: string; loaded: number; scrollY: number;
};
const active = (photo: Photo | null) => ["queued", "running"].includes(photo?.task?.state ?? "");
const imageURL = (photo: Photo, kind: string) => `/api/photos/${photo.id}/${kind}?v=${encodeURIComponent(photo.processed_at ?? "")}`;
// A photo gets its capture date while she looks and moves to that month: a list that goes on, further down or above a
// month she jumped to, may still hold what is not in it. Only where all of the list is here is gone gone.
const whole = (feed: Feed) => !feed.next_cursor && !feed.previous_cursor;
// The open photo after a reading. A deleted one also closes by its own read (404); the trash has no such read, so
// there a list read far enough (`complete`) decides.
const stillOpen = (open: Photo, data: Feed, before: Photo[] | undefined, complete = true) =>
  data.items.find(photo => photo.id === open.id)
  ?? (open.trashed && complete || whole(data) && before?.some(photo => photo.id === open.id) ? null : open);
// Picked ones by their newest reading. One that is not there is asked about once the list is read (below).
const stillChosen = (chosen: Photo[], data: Feed) => chosen.flatMap(photo => {
  const fresh = data.items.find(item => item.id === photo.id);
  return !fresh ? [photo] : fresh.revision === photo.revision ? [fresh] : [];
});
// Whether the photo's place is within what was read: there the list has it, or has it no more.
const reached = (photo: Photo, feed: Feed) => !(feed.previous_cursor && placeOf(photo) > placeOf(feed.items[0]))
  && !(feed.next_cursor && placeOf(photo) < placeOf(feed.items.at(-1)!));

function PhotoTaskDialog({ task: initial, close }: { task: Task; close: () => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [task, setTask] = useState<Task | null>(initial), [error, setError] = useState("");
  useEffect(() => { dialog.current?.showModal(); }, []);
  useEffect(() => {
    if (!task || ["completed", "failed", "cancelled", "interrupted"].includes(task.state)) return;
    const controller = new AbortController();
    const timer = setTimeout(() => {
      api<Task>(`/tasks/${task.id}`, undefined, undefined, controller.signal)
        .then(value => { if (!controller.signal.aborted) setTask(value); })
        .catch(e => { if (!controller.signal.aborted) { setTask(null); setError(e.message); } });
    }, 2000);
    return () => { clearTimeout(timer); controller.abort(); };
  }, [task]);
  return <dialog ref={dialog} className="photo-material-dialog" aria-label={tr("Photos-Auftrag")} onClose={close}>
    <header><h2>{tr("Photos-Auftrag")}</h2><button type="button" aria-label={tr("Schließen")} onClick={() => dialog.current?.close()}><X/></button></header>
    {task && <><h3>{task.title}</h3><p role="status">{tr(states[task.state] ?? task.state)}</p>
      {task.result && <Answer text={task.result}/>}{task.error && <p role="alert">{tr(task.error)}</p>}</>}
    {error && <p role="alert">{error}</p>}
  </dialog>;
}

export default function Photos({ ready = true, profile, ...props }: Omit<ComponentProps<typeof PhotosLibrary>, "libraries" | "changed" | "admin" | "own"> & { ready?: boolean; profile: Profile }) {
  const [library, setLibrary] = useState<PhotoLibraries | null>(null), [error, setError] = useState("");
  const [reload, setReload] = useState(0), [locked, setLocked] = useState(false);
  const [task, setTask] = useState<Task | null>(null);
  useEffect(() => {
    if (!ready) return;
    const c = new AbortController();
    api<PhotoLibraries>(`/photos/settings`, undefined, undefined, c.signal)
      .then(s => { if (!c.signal.aborted) { setLibrary(s); setError(""); } })
      .catch(e => { if (!c.signal.aborted) { setLibrary(null); setError(e.message); } });
    return () => c.abort();
  }, [ready, props.user, props.accessRevision, reload]);
  if (!ready) return <p role="status">{tr("Fotos werden geladen …")}</p>;
  const own = !!library && library.enabled && library.available;
  if (library && (own || library.shared?.some(s=>s.visible))) return <><PhotosLibrary
    own={own}
    key={props.user} {...props} admin={profile.user.admin} changed={()=>setReload(n=>n+1)} libraries={library.libraries}
    openTask={isDesktopPresentation() ? setTask : props.openTask}/>
    {task && <PhotoTaskDialog key={task.id} task={task} close={() => setTask(null)}/>}</>;
  return <section className="photos"><PageTitle eyebrow="Lumen" title="Photos"/>
    {error ? <><p role="alert" className="error">{error}</p><button onClick={() => setReload(n => n + 1)}>{tr("Neu laden")}</button></> : library ? <>
      <AccountPhotoSettings profile={profile} changed={() => setReload(n => n + 1)}/>
      <button onClick={() => setLocked(v => !v)}>{tr("Gesperrter Ordner")}</button>
      {locked && <Suspense fallback={<p>{tr("Wird geladen …")}</p>}><LockedPhotos user={props.user}/></Suspense>}
    </> : <p role="status">{tr("Wird geladen …")}</p>}
  </section>;
}

const searchGroup = (photo:Photo) => photo.match === "sense" ? "sense" : "words";
const searchTitle = (group:string) => group === "sense" ? tr("Dem Sinn nach") : tr("Treffer");

function PhotosLibrary({ own, admin, changed, discuss, canCreate, user, libraries, initialId, navigation, serverRevision = 0, accessRevision, openDrive, openTask, openProject }: {
  own:boolean; admin:boolean; changed: () => void; libraries: PhotoLibrary[];
  discuss?: (items:Attachment[], instruction:string) => void;
  canCreate: boolean; user: string; initialId?: string; openDrive: (id?: string, family?: string) => void; openTask: (task: Task) => void; openProject: (id: string) => void;
  navigation: RefObject<PhotoNavigation | null>;
  serverRevision?: number;
  accessRevision: number;
}) {
  const saved = useRef(!initialId || initialId === navigation.current?.initialId ? navigation.current : null).current;
  const restoring = useRef(!!saved);
  const [purge,setPurge] = useState<{target:PurgeTarget; preview:PurgePreview; authorization:string} | null>(null);
  const [toLock,setToLock]=useState<Photo[]>([]);
  const [selecting,setSelecting]=useState(false),[chosen,setChosen]=useState<Photo[]>([]);
  const [discovery, setDiscovery] = useState<DiscoveryFilter | null>(saved?.discovery ?? null);
  const [detailMode, setDetailMode] = useState(saved?.detailMode ?? false);
  const [restoreFocus, setRestoreFocus] = useState<{ index: number; request: number }>();
  const feedBase = useRef(""), feedAuthorization = useRef("");
  const feedGeneration = useRef(0), metadataGeneration = useRef(0), feedRequest = useRef<AbortController | null>(null);
  const [storedFeed, setFeed] = useState<Feed | null>(null), [storedSelected, setSelected] = useState<Photo | null>(null);
  const [starting, setStarting] = useState(false);
  const [q, setQ] = useState(saved?.q ?? ""), [query, setQuery] = useState(saved?.query ?? ""), [localRevision, setRevision] = useState(0);
  const [accessRetry, setAccessRetry] = useState(0);
  // A new or changed photo does not call off a list that is being read: one more read follows it. A change of what she
  // may see (`accessRevision`) does.
  const content = serverRevision - accessRevision;
  const [contentRead, setContentRead] = useState(content);
  const revision = localRevision + accessRevision + contentRead + accessRetry;
  const [error, setError] = useState(""), [detailError, setDetailError] = useState(""), [imageError, setImageError] = useState(false);
  const [loading, setLoading] = useState(true), [busy, setBusy] = useState(false);
  const [preparedFeed, setPreparedFeed] = useState("");
  const [previewStatus, setPreviewStatus] = useState(""), [previewError, setPreviewError] = useState("");
  const [scope, setScope] = useState<Scope>(saved?.scope ?? (new URLSearchParams(location.search).get("photo_view") === "locked" ? "locked" : "library")), [album, setAlbum] = useState<Album | null>(saved?.album ?? null);
  const [albums, setAlbums] = useState<AlbumPage | null>(null), [counts, setCounts] = useState<Counts | null>(null);
  // Only "Alle Fotos" shows where an upload goes: every other view takes only her own library.
  const upload = usePhotoUpload(user, scope === "library" ? libraries : libraries.filter(l => l.personal), scope === "locked");
  const [places, setPlaces] = useState<PlacePage | null>(null), [place, setPlace] = useState<Place | null>(saved?.place ?? null);
  const [modal, setModal] = useState(""), [value, setValue] = useState(""), [notice, setNotice] = useState("");
  const [modalError, setModalError] = useState("");
  const dialog = useRef<HTMLDialogElement>(null);
  const request = useRef<{ file: string; id: string } | null>(null);
  const pagination = useRef<AbortController | null>(null), title = useRef<HTMLHeadingElement>(null);
  const paginationRevision = useRef(0);
  const searching = !!query && scope !== "trash";
  const base = `/photos?q=${encodeURIComponent(query)}${searching ? "&sense=true" : ""}&trash=${scope === "trash"}&favorites=${scope === "favorites"}${scope === "album" && album ? "&album=" + album.id : ""}${scope === "places" && place ? "&place=" + encodeURIComponent(place.id) : ""}${scope === "discovery" && discovery?.person ? "&person=" + discovery.person : ""}${scope === "discovery" && discovery?.category ? "&category=" + discovery.category : ""}${scope === "discovery" && discovery?.year ? "&year=" + discovery.year : ""}${scope === "discovery" && discovery?.anniversary ? "&anniversary=" + discovery.anniversary : ""}${scope === "discovery" && discovery?.undated ? "&undated=true" : ""}`;
  // The anchor is only for the first page. Subsequent pages still use file IDs.
  const start = useRef({base, query: saved?.start ?? ""});
  const firstPage = searching ? base : base + (start.current.base === base ? start.current.query : "") + "&months=true";
  const showFeed = !["timeline", "duplicates", "import", "discover", "people", "motifs", "collections", "places", "locked"].includes(scope) || (scope === "places" && !!place);
  const showPlaces = scope === "places" && !place;
  const feedContext = JSON.stringify([user, base]);
  const feedIdentity = JSON.stringify([user, base, revision]);
  const currentIdentity = useRef(feedIdentity); currentIdentity.current = feedIdentity;
  const authorization = JSON.stringify([user, accessRevision, accessRetry]);
  const thumbnails = useMemo(() => new PhotoThumbnailCache(), [authorization]);
  useLayoutEffect(() => () => thumbnails.clear(), [thumbnails]);
  const currentAuthorization = useRef(authorization); currentAuthorization.current = authorization;
  const deniedAuthorization = useRef("");
  const openedInitialSelection = useRef("");
  const authorized = () => deniedAuthorization.current !== authorization;
  const reload = () => setAccessRetry(n => n + 1);
  const feed = feedBase.current === feedContext ? storedFeed : null;
  const selected = feedBase.current === feedContext ? storedSelected : null;
  const pane = useRef<HTMLDivElement>(null), inHand = useRef(false);
  inHand.current = !!selected || chosen.length > 0;
  // How many photos a new reading of the shown list has to bring. Further down, or with a photo open or picked, what
  // came in above the loaded photos must not push those off its end. At the top the list stays as long as it was; the
  // rest comes with scrolling.
  // far down, every read grows with what arrived; a window from the first photo in sight if that gets slow.
  const reach = (loaded: number, shown: Feed, fresh: Feed) => {
    const total = (months: Feed["months"]) => months?.reduce((sum, month) => sum + month.count, 0) ?? 0;
    const holds = inHand.current || (pane.current?.getBoundingClientRect().top ?? 0) < 0;
    return holds ? loaded + Math.max(0, total(fresh.months) - total(shown.months)) : loaded;
  };
  const writable = selected?.can_write === true;
  const privateTrash = scope === "trash" && !isDesktopPresentation() && counts?.can_empty
    ? libraries.find(l => l.personal && l.enabled && l.available)?.id : null;
  const personal = (item:Photo) => item.trashed && item.in_project === false && item.can_write;
  const loadedPhotos = feed?.items.map(photo => `${photo.id}:${photo.revision}`).join(",") ?? "";
  const heading = scope === "discovery" ? discovery?.label : scope === "album" ? album?.title : scope === "places" && place ? placeTitle(place) : tr({timeline: "Rückblicke", duplicates: "Duplikate", import: "Importieren", discover: "Entdecken", people: "Personen", motifs: "Motive", discovery: "Entdecken", library: "Alle Fotos", collections: "Sammlungen", favorites: "Favoriten", trash: "Papierkorb", places: "Orte", album: "Album", locked: "Gesperrter Ordner"}[scope]);
  function clearProtectedPhotos() {
    thumbnails.clear();
    setPurge(null);
    deniedAuthorization.current = authorization;
    feedGeneration.current++;
    metadataGeneration.current++;
    feedRequest.current?.abort(); pagination.current?.abort(); pagination.current = null;
    setFeed(null); setSelected(null); setChosen([]); setPreparedFeed(""); setLoading(false);
    setAlbums(null); setPlaces(null); setCounts(null); setAlbum(null); setPlace(null); setToLock([]);
    setScope(old => old === "album" ? "library" : old);
  }
  const accessDenied = (error: { status?: number }) => error.status === 401 || error.status === 403;

  // Only navigation survives an app switch; photo data and unlocked keys do not.
  useLayoutEffect(() => {
    navigation.current = { scope, album, place, discovery, q, query, detailMode,
      selectedId: selected?.id, initialId, start: start.current.base === base ? start.current.query : "", loaded: feed?.items.length ?? 0,
      scrollY: restoring.current ? saved?.scrollY ?? 0 : window.scrollY };
  });
  useEffect(() => {
    const rememberScroll = () => { if (navigation.current && !restoring.current) navigation.current.scrollY = window.scrollY; };
    window.addEventListener("scroll", rememberScroll, { passive: true });
    return () => window.removeEventListener("scroll", rememberScroll);
  }, [navigation]);
  useLayoutEffect(() => {
    if (!restoring.current || loading || (scope === "collections" && !albums) || (showPlaces && !places)) return;
    restoring.current = false;
    window.scrollTo(0, saved?.scrollY ?? 0);
  }, [loading, feed, albums, places, scope, showPlaces, saved]);

  useEffect(() => {
    const c = new AbortController();
    const generation = metadataGeneration.current;
    const valid = () => authorized() && !c.signal.aborted && generation === metadataGeneration.current && currentAuthorization.current === authorization;
    Promise.all([
      api<AlbumPage>(`/photos/albums`, undefined, undefined, c.signal),
      api<Counts>(`/photos/collections`, undefined, undefined, c.signal),
    ]).then(([a, n]) => { if (valid()) { setAlbums(a); setCounts(n); } })
      .catch(e => { if (valid()) { if (accessDenied(e)) clearProtectedPhotos(); setError(e.message); } });
    return () => c.abort();
  }, [user, revision]);
  useEffect(() => {
    // Places resolve every geotagged photo; read them only while their overview is open.
    const c = new AbortController(); setPlaces(null);
    if (!showPlaces) return () => c.abort();
    const generation = metadataGeneration.current;
    const valid = () => authorized() && !c.signal.aborted && generation === metadataGeneration.current && currentAuthorization.current === authorization;
    api<PlacePage>(`/photos/places`, undefined, undefined, c.signal)
      .then(p => { if (valid()) setPlaces(p); })
      .catch(e => { if (valid()) { if (accessDenied(e)) clearProtectedPhotos(); setError(e.message); } });
    return () => c.abort();
  }, [user, revision, showPlaces]);
  useEffect(() => {
    if (!album) return;
    const c = new AbortController();
    const generation = metadataGeneration.current;
    const valid = () => authorized() && !c.signal.aborted && generation === metadataGeneration.current && currentAuthorization.current === authorization;
    api<Album>(`/photos/albums/${album.id}`, undefined, undefined, c.signal)
      .then(fresh => { if (valid()) setAlbum(fresh); })
      .catch(e => { if (valid()) {
        if (accessDenied(e)) clearProtectedPhotos();
        // The album is gone, and with it this view: its reason goes along to the others.
        if (e.status === 404) { navigate("collections"); setNotice(e.message); } else setError(e.message);
      } });
    return () => c.abort();
  }, [album?.id, user, revision]);
  useEffect(() => { if (modal) dialog.current?.showModal(); else dialog.current?.close(); }, [modal]);
  function navigate(next: Scope, target?: Album) {
    restoring.current = false;
    // A jumped-to month ends here; within the same selection only reading anew leaves it.
    if (start.current.query) { setFeed(null); setRevision(n => n + 1); }
    start.current = {base, query:""};
    setPurge(null); setToLock([]); setChoosingOff(); setDiscovery(null); setScope(next); setAlbum(target ?? null); setSelected(null); setPlace(null); setRestoreFocus(undefined);
    // Why nothing is shown any more holds for every section, until she loads again. After any other failure
    // choosing a section reads it anew, the one she is in included.
    setQ(""); setQuery(""); if (authorized() && error) { setError(""); reload(); } setNotice("");
  }
  function moveToLocked(photos: Photo[]) { navigate("locked"); setToLock(photos); }
  function setChoosingOff(){setSelecting(false);setChosen([]);}
  async function reviewDeletion(items?: Photo[]) {
    if (busy || !privateTrash || !authorized() || (items && !items.every(personal))) return;
    const target:PurgeTarget = items ? {library:privateTrash, files:items.map(p=>p.id)} : {library:privateTrash, all:true};
    setBusy(true); setError(""); setNotice("");
    try {
      const preview = await reviewTrash(target);
      if (currentIdentity.current === feedIdentity && authorized()) setPurge({target,preview,authorization});
    } catch (e) {
      if (currentAuthorization.current === authorization) setError((e as Error).message);
    } finally { setBusy(false); }
  }
  async function confirmDeletion() {
    if (!purge || busy || purge.authorization !== authorization || !authorized()) return;
    setBusy(true);
    try {
      await emptyTrash(purge.target,purge.preview);
      thumbnails.clear();
      setNotice(tr("Endgültig gelöscht. Speicher wird später freigegeben."));
    } catch (e) { setNotice((e as Error).message); }
    finally {
      setBusy(false); setPurge(null); setSelected(null); setChoosingOff();
      setFeed(null); setRevision(n=>n+1);
    }
  }
  function showModal(kind: string) {
    setValue(kind === "rename" ? album?.title ?? "" : ""); setModalError(""); setModal(kind);
  }
  async function mutate(action: () => Promise<unknown>, done?: () => void) {
    if (busy) return;
    setBusy(true); if (authorized()) setError(""); setModalError("");
    try { await action(); setRevision(n => n + 1); done?.(); }
    catch (e) { (modal ? setModalError : setError)((e as Error).message); }
    finally { setBusy(false); }
  }
  async function saveModal() {
    await mutate(async () => {
      if (modal === "new") {
        const created = await api<Album>(`/photos/albums`, { title: value });
        if (selected) await api(`/photos/albums/${created.id}/items`, { files: [selected.id] }, "PUT");
        navigate("album", { ...created, count: selected ? 1 : 0, covers: [] });
      } else if (modal === "rename" && album) {
        const renamed = await api<Album>(`/photos/albums/${album.id}`, { title: value, revision: album.revision }, "PATCH");
        setAlbum(old => old && { ...old, ...renamed });
      } else if (modal === "delete" && album) {
        await api(`/photos/albums/${album.id}?revision=${album.revision}`, undefined, "DELETE"); setAlbums(old => old && ({...old, items:old.items.filter(a => a.id !== album.id)})); navigate("collections");
      } else if (modal === "add" && selected) {
        await api(`/photos/albums/${value}/items`, { files: [selected.id] }, "PUT"); setNotice(tr("Foto zum Album hinzugefügt."));
      } else if ((modal === "trash" || modal === "restore") && selected) {
        await api(`/files/${selected.id}`, { name: selected.name, folder_id: selected.folder_id, revision: selected.revision, trashed: modal === "trash" }, "PATCH"); setSelected(null);
      }
    }, () => setModal(""));
  }
  async function moreAlbums() {
    if (!albums?.next_cursor || busy) return;
    const generation = metadataGeneration.current;
    const valid = () => authorized() && generation === metadataGeneration.current && currentAuthorization.current === authorization;
    setBusy(true);
    try {
      const next = await api<AlbumPage>(`/photos/albums?after=${albums.next_cursor}`);
      if (valid()) setAlbums(old => valid() && old ? { ...next, items: [...old.items, ...next.items] } : old);
    } catch (e) { if (valid()) { if (accessDenied(e as {status?:number})) clearProtectedPhotos(); setError((e as Error).message); } }
    finally { setBusy(false); }
  }
  async function morePlaces() {
    if (!places?.next_cursor || busy) return;
    const generation = metadataGeneration.current;
    const valid = () => authorized() && generation === metadataGeneration.current && currentAuthorization.current === authorization;
    setBusy(true);
    try {
      const next = await api<PlacePage>(`/photos/places?after=${encodeURIComponent(places.next_cursor)}`);
      if (valid()) setPlaces(old => valid() && old ? { ...next, items: [...old.items, ...next.items] } : old);
    } catch (e) { if (valid()) { if (accessDenied(e as {status?:number})) clearProtectedPhotos(); setError((e as Error).message); } }
    finally { setBusy(false); }
  }

  useEffect(() => {
    const c = new AbortController(); pagination.current?.abort(); pagination.current = null;
    const generation = ++feedGeneration.current; feedRequest.current = c;
    const valid = () => authorized() && !c.signal.aborted && generation === feedGeneration.current && currentIdentity.current === feedIdentity;
    const target = restoring.current ? saved?.loaded ?? 0 : feed?.items.length ?? 0;
    // A list on the screen is replaced in one go, so that it never shrinks to its first page in between.
    const shown = feedAuthorization.current === authorization ? feed : null;
    if (feedBase.current !== feedContext) { if (start.current.base !== base) start.current = {base, query:""}; setFeed(null); setSelected(null); setChosen([]); feedBase.current = feedContext; }
    setPreparedFeed(""); if (authorized()) setError("");
    if (!showFeed || !valid()) { setLoading(false); return () => c.abort(); }
    setLoading(true);
    setStarting(false);
    const read = (path: string) => readPhotoPage(() => api<Feed>(path, undefined, undefined, c.signal),
      c.signal, () => { if (valid()) setStarting(true); });
    void restorePhotoFeed(async cursor => {
      const data = await read(cursor ? base + "&after=" + cursor : firstPage).catch(e => {
        if (cursor || e.status !== 404 || !start.current.query || !valid()) throw e;
        return null;
      });
      // The photo jumped to, or all from its month on, is gone: without the anchor the rest shows.
      if (data && (cursor || data.items.length || !data.months?.length || !start.current.query || !valid())) return data;
      start.current = {base, query:""};
      return read(base + "&months=true");
    }, shown ? fresh => reach(target, shown, fresh) : target,
      (data, complete) => {
        if (!valid() || !complete && shown) return;
        feedAuthorization.current = authorization;
        setFeed(old => valid() ? data : old);
        if (complete) setPreparedFeed(old => valid() ? feedIdentity : old);
        setSelected(old => valid() && old ? stillOpen(old, data, feed?.items, complete) : old);
        setChosen(old => valid() ? stillChosen(old, data) : old);
      }, valid)
      .catch(e => { if (valid()) {
        // One failed read takes neither the album nor the place from her: starting anew would drop the reason.
        if (accessDenied(e)) clearProtectedPhotos(); else { setFeed(null); setSelected(null); }
        setChoosingOff(); setError(e.message);
      } })
      .finally(() => { if (valid()) { setLoading(false); setStarting(false); } });
    return () => { c.abort(); if (feedRequest.current === c) feedRequest.current = null; pagination.current?.abort(); };
  }, [user, base, revision, showFeed]);
  useEffect(() => { if (!loading && !pagination.current) setContentRead(content); }, [content, loading]);
  useEffect(() => {
    const c = new AbortController();
    let current = true;
    const generation = feedGeneration.current;
    const valid = () => authorized() && current && !c.signal.aborted && generation === feedGeneration.current && currentIdentity.current === feedIdentity;
    setPreviewError("");
    // While the same list is only being read again the line stays: taken away, it would move the pictures each time.
    if (showFeed && feed && preparedFeed !== feedIdentity) return () => { current = false; c.abort(); };
    setPreviewStatus("");
    if (searching || !showFeed || !feed) return () => { current = false; c.abort(); };
    if (!feed.processor_ready) {
      if (feed.items.some(photo => !photo.ready && !photo.trashed)) setPreviewStatus("Die Bildverarbeitung ist auf diesem Server noch nicht verfügbar.");
      return () => { current = false; c.abort(); };
    }
    const waiting = (photo: Photo) => !photo.ready && !photo.trashed &&
      (active(photo) || (!photo.task && !photo.shared_folder && photo.mime.startsWith("image/")));
    if (!feed.items.some(waiting)) return () => { current = false; c.abort(); };
    const wait = () => new Promise<void>(resolve => {
      const done = () => { window.clearTimeout(timer); c.signal.removeEventListener("abort", done); resolve(); };
      const timer = window.setTimeout(done, 4000);
      c.signal.addEventListener("abort", done, {once: true});
    });
    // The server prepares images even with no open client; this view only reads status.
    setPreviewStatus("Vorschauen werden im Hintergrund erstellt …");
    void (async () => {
      while (valid()) {
        await wait();
        if (!valid()) return;
        if (document.hidden || pagination.current) continue;
        const pageRevision = paginationRevision.current;
        let data = await api<Feed>(firstPage, undefined, undefined, c.signal);
        while (valid() && data.next_cursor && data.items.length < reach(feed.items.length, feed, data)) {
          const next = await api<Feed>(base + "&after=" + data.next_cursor, undefined, undefined, c.signal);
          if (!next.items.length || next.next_cursor === data.next_cursor) break;
          data = { ...data, next_cursor: next.next_cursor, items: [...data.items, ...next.items] };
        }
        if (!valid()) return;
        if (pagination.current || paginationRevision.current !== pageRevision) continue;
        setFeed(old => valid() ? data : old);
        setSelected(old => valid() && old ? stillOpen(old, data, feed.items) : old);
        setChosen(old => valid() ? stillChosen(old, data) : old);
        if (!data.items.some(waiting)) { setPreviewStatus(""); return; }
      }
    })().catch(e => { if (valid()) {
      const denied = accessDenied(e), gone = e.status === 404;
      if (denied) clearProtectedPhotos();
      else if (gone) { setFeed(null); setSelected(null); setChosen([]); setPreparedFeed(""); }
      // Without its photos this effect starts anew and drops its own words: that reason stands with the page's.
      setPreviewStatus(""); (denied || gone ? setError : setPreviewError)((e as Error).message);
    } });
    return () => { current = false; c.abort(); };
  }, [user, base, revision, showFeed, preparedFeed, feedIdentity, loadedPhotos]);
  // A list that goes on says nothing about a picked photo it does not have. One that got another date and moved stays
  // picked; one that is gone, changed or out of this view does not. Its own read tells which. The trash has no such
  // read: there its place alone decides. Where all of the list is here, what it does not have is out of this view. A
  // search does not follow the dates: what it no longer shows is not picked any more.
  // one read per such pick, at most 100 after a reading; one read of many if that gets slow.
  useEffect(() => {
    if (!feed || preparedFeed !== feedIdentity) return;
    const c = new AbortController(), listed = new Set(feed.items.map(photo => photo.id));
    void (async () => {
      for (const photo of chosen) {
        if (listed.has(photo.id)) continue;
        let fresh: Photo | null = photo;
        if (!photo.trashed) try { fresh = await api<Photo>("/photos/" + photo.id, undefined, undefined, c.signal); }
          catch (e) { if ((e as {status?:number}).status !== 404) continue; fresh = null; }
        if (c.signal.aborted || !authorized()) return;
        const gone = !fresh || fresh.revision !== photo.revision || searching || whole(feed) || placeOf(fresh) === placeOf(photo) && reached(photo, feed);
        setChosen(old => old.flatMap(item => item.id !== photo.id ? [item] : gone ? [] : [fresh!]));
      }
    })();
    return () => c.abort();
  }, [loadedPhotos, preparedFeed]);
  useEffect(() => {
    const resume = saved && (!initialId || initialId === saved.initialId);
    const identity = resume ? saved.selectedId : initialId;
    const selection = JSON.stringify([user, initialId, identity]);
    if (!identity || openedInitialSelection.current === selection) return;
    const c = new AbortController();
    const generation = feedGeneration.current;
    const valid = () => authorized() && !c.signal.aborted && generation === feedGeneration.current && currentIdentity.current === feedIdentity;
    api<Photo>("/photos/" + identity, undefined, undefined, c.signal).then(photo => {
      if (valid()) { openedInitialSelection.current = selection; if (!resume) navigate("library"); setSelected(old => valid() ? photo : old); }
    }).catch(e => { if (valid()) { if (accessDenied(e)) clearProtectedPhotos(); setError(e.message); } });
    return () => c.abort();
  }, [initialId, user, revision]);
  useEffect(() => { setImageError(false); setDetailError(""); if (detailMode) title.current?.focus(); }, [selected?.id, detailMode]);
  useEffect(() => {
    if (!selected || selected.trashed) return;
    const c = new AbortController(); let pending = false;
    const generation = feedGeneration.current;
    const valid = () => authorized() && !c.signal.aborted && generation === feedGeneration.current && currentIdentity.current === feedIdentity;
    async function refreshPhoto() {
      if (pending) return;
      pending = true;
      try {
        const photo = await api<Photo>("/photos/" + selected!.id, undefined, undefined, c.signal);
        if (!valid()) return;
        setSelected(old => valid() && old?.id === photo.id ? photo : old); setDetailError("");
        // A photo with a new date is not drawn into its old place: the reading anew puts it where it belongs.
        setFeed(old => valid() && old ? { ...old, items: old.items.map(item => item.id === photo.id && placeOf(item) === placeOf(photo) ? photo : item) } : old);
      } catch (e) {
        if (valid()) {
          const error = e as Error & { status?: number };
          if (accessDenied(error)) { clearProtectedPhotos(); setError(error.message); }
          else if (error.status === 404) { setSelected(null); setError(error.message); }
          else setDetailError(error.message);
        }
      } finally { pending = false; }
    }
    // Once also while the tab is hidden: a list that goes on does not close what is gone. Only the repeats wait.
    setImageError(false); void refreshPhoto();
    const timer = active(selected) ? window.setInterval(() => { if (!document.hidden) void refreshPhoto(); }, 2000) : undefined;
    return () => { c.abort(); window.clearInterval(timer); };
  }, [selected?.id, selected?.task?.state, feedIdentity, showFeed]);

  function jump(month: string) {
    start.current = {base, query: month ? "&month=" + month : ""};
    setFeed(null); setSelected(null); setRestoreFocus({index: 0, request: Date.now()});
    setRevision(n => n + 1);
  }
  const more = () => loadPage(false);
  const newer = () => loadPage(true);
  async function loadPage(back: boolean) {
    const cursor = back ? feed?.previous_cursor : feed?.next_cursor;
    if (!cursor || preparedFeed !== feedIdentity || loading || pagination.current) return;
    paginationRevision.current++;
    const c = new AbortController(); pagination.current = c; setLoading(true); setError("");
    const generation = feedGeneration.current;
    const valid = () => authorized() && !c.signal.aborted && generation === feedGeneration.current && currentIdentity.current === feedIdentity;
    try {
      const data = await readPhotoPage(() => api<Feed>(base + (back ? "&before=" : "&after=") + cursor, undefined, undefined, c.signal),
        c.signal, () => { if (valid()) setStarting(true); });
      if (!valid()) return;
      if (back) {
        start.current = {base, query: data.previous_cursor && data.items.length ? "&at=" + data.items[0].id : ""};
        setFeed(old => valid() && old ? {...old, previous_cursor:data.previous_cursor, items:[...data.items,...old.items]} : old);
        if (!selected && data.items.length) setRestoreFocus({index: data.items.length - 1, request: Date.now()});
      } else {
        setFeed(old => valid() && old ? appendPage(old, data) : old);
      }
    } catch (e) { if (valid()) { if (accessDenied(e as {status?:number})) clearProtectedPhotos(); setError((e as Error).message); } }
    finally { if (pagination.current === c) pagination.current = null; if (valid()) { setLoading(false); setStarting(false); } }
  }
  async function process() {
    if (!selected || busy) return;
    const photo = selected; setBusy(true); setDetailError("");
    if (request.current?.file !== photo.id) request.current = { file: photo.id, id: crypto.randomUUID() };
    try {
      const task = await api<Task>(`/photos/${photo.id}/process`, { request_id: request.current.id });
      request.current = null;
      setSelected(old => old?.id === photo.id ? { ...old, task: { id: task.id, state: task.state, error: null } } : old);
    } catch (e) { setDetailError((e as Error).message); }
    finally { setBusy(false); }
  }
  function close() {
    const index = feed?.items.findIndex(photo => photo.id === selected?.id) ?? -1; setSelected(null);
    if (index >= 0) setRestoreFocus({ index, request: Date.now() });
    else title.current?.focus();
  }

  const organize = selected && (<div className="photos-actions photos-organize">
          {!selected.trashed && <button aria-pressed={selected.favorite} disabled={busy} onClick={() => mutate(async () => { await api(`/files/${selected.id}/favorite`, { favorite: !selected.favorite }, "PUT"); setSelected(old => old?.id === selected.id ? ({...old, favorite: !selected.favorite}) : old); })}><Star size={18} fill={selected.favorite ? "currentColor" : "none"}/>{tr(selected.favorite ? "Aus Favoriten entfernen" : "Zu Favoriten hinzufügen")}</button>}
          {selected.shared_folder && <ShowPhotoFolder id={selected.shared_folder} photo={selected.id} visible changed={()=>{setSelected(null); reload(); changed();}}/>}
          {!selected.shared_folder && !selected.trashed && (canCreate || albums?.items.some(a=>a.can_write)) && <><button disabled={busy} onClick={() => showModal("add")}><Plus size={18}/>{tr("Zu Album hinzufügen")}</button>{scope === "album" && album?.can_write && <button disabled={busy} onClick={() => mutate(async () => { await api(`/photos/albums/${album.id}/items`, {files:[selected.id], remove:true}, "PUT"); setSelected(null); })}>{tr("Aus Album entfernen")}</button>}</>}
          {!selected.shared_folder && writable && !selected.trashed && <button disabled={busy} onClick={()=>moveToLocked([selected])}><LockKeyhole size={17}/>{tr("In gesperrten Ordner verschieben")}</button>}
          {privateTrash && personal(selected) && <button disabled={busy} onClick={()=>void reviewDeletion([selected])}><Trash2 size={17}/>{tr("Endgültig löschen")}</button>}
          {writable && <button disabled={busy} onClick={() => showModal(selected.trashed ? "restore" : "trash")}><Trash2 size={17}/>{tr(selected.trashed ? "Wiederherstellen" : "In den Papierkorb")}</button>}
        </div>);
  const links = selected && (<div className="photos-actions">
          {discuss && canCreate && !selected.trashed && selected.mime.startsWith("image/") &&
            <button onClick={() => discuss([{id:selected.id, kind:"file", revision:selected.version, mode:"reference", title:selected.name}], "")}>{tr("Lumen fragen")}</button>}
          {!selected.shared_folder && writable && !selected.trashed && <AttachPhoto key={selected.id} photo={selected} openProject={openProject}/>}<button onClick={() => openDrive(selected.id, selected.family)}><Folder size={17}/>{tr("In Lumen Drive öffnen")}</button>
          {!selected.trashed && <><a href={`/api/files/${selected.id}/content?preview=true`} target="_blank" rel="noreferrer">{tr("Original ansehen")}</a>
          <a href={`/api/files/${selected.id}/content`}>{tr("Original herunterladen")}</a></>}</div>);
  const details = selected && (<section className="photos-detail" aria-labelledby="photo-title">
        <header><h2 id="photo-title" tabIndex={-1} ref={title}>{selected.name}</h2><button onClick={close} aria-label={tr("Foto schließen")}><X size={20}/></button></header>
        {selected.shared_by && <p>{tr("Von {0}").replace("{0}",()=>selected.shared_by!)}</p>}
        <button className="photos-enlarge" onClick={() => setDetailMode(false)}><Maximize2 size={17}/>{tr("Groß öffnen")}</button>
        <div className="photos-preview">{selected.ready && !selected.trashed && !imageError ? <>
          {!selected.mime.startsWith("video/") && <img key={selected.processed_at} src={imageURL(selected, "preview")} alt={selected.name} onError={() => setImageError(true)}/>}
          <PhotoPlayback key={selected.id} photo={selected} source={imageURL}/></> : <Camera size={60} strokeWidth={1}/>}</div>
        {imageError && <p role="alert">{tr("Die Vorschau ist nicht erreichbar. Prüfe den Dateispeicher und lade neu.")}</p>}
        {!selected.ready && !selected.trashed && <p>{tr("Für diese Datei gibt es noch keine Vorschau.")}</p>}
        {detailError && <p className="error" role="alert">{detailError}</p>}
        {!selected.trashed && selected.task && <div className="photos-job" role="status"><span>{selected.task.title || tr("Vorschauauftrag")}: {tr(states[selected.task.state] ?? selected.task.state)}</span>
          <button onClick={async () => { try { openTask(await api<Task>("/tasks/" + selected.task!.id)); } catch (e) { setDetailError((e as Error).message); } }}>{tr("Auftrag öffnen")}</button>
          {selected.task.error && <p className="error">{tr(selected.task.error)}</p>}
        </div>}
        {!selected.trashed && !selected.ready && !selected.shared_folder && selected.can_write && <button className="primary" disabled={busy || active(selected) || !feed?.processor_ready} onClick={process}>{active(selected) ? <LoaderCircle size={18} className="spin"/> : <Camera size={18}/>} {tr("Vorschau erstellen")}</button>}
        {!selected.trashed && !selected.ready && feed && !feed.processor_ready && <p>{tr("Die Bildverarbeitung ist auf diesem Server noch nicht verfügbar.")}</p>}
        {organize}
        <dl><dt>{tr("In Lumen seit")}</dt><dd>{new Date(selected.created).toLocaleString(locale())}</dd>
          <dt>{tr("Dateiversion")}</dt><dd>{selected.version} · {(selected.size / 1024).toLocaleString(locale(), { maximumFractionDigits: 1 })} KiB</dd>
          {selected.width && <><dt>{tr("Bildgröße")}</dt><dd>{selected.width} × {selected.height}</dd></>}
          {selected.metadata?.captured_local && <><dt>{tr("Aufnahmedatum")}</dt><dd>{captureTitle(selected.metadata.captured_local, selected.metadata.captured_source === "name")}<small>{tr(selected.metadata.captured_source === "name" ? "Aus dem Dateinamen" : "Aus der Kamera")}</small></dd></>}
          {selected.metadata?.model && <><dt>{tr("Kamera")}</dt><dd>{[selected.metadata.make, selected.metadata.model].filter(Boolean).join(" ")}</dd></>}
          {selected.metadata?.latitude != null && <><dt>{tr("Standort laut Foto")}</dt><dd>{decimal(selected.metadata.latitude, 5)}, {selected.metadata.longitude != null && decimal(selected.metadata.longitude, 5)}</dd></>}
        </dl>
        {!selected.shared_folder && <>{!selected.trashed && ["image/jpeg","image/png"].includes(selected.mime) && <PhotoEditor key={"editor:" + selected.id} id={selected.id} writable={writable} openTask={openTask}/>}
        {!selected.trashed && !selected.mime.startsWith("video/") && <PhotoText key={selected.id+"-text"} photo={selected} writable={writable} openTask={openTask}/>}
        {!selected.trashed && <PhotoSimilar key={selected.id+"-similar"} photo={selected} writable={writable} prepare={()=>{void process();}} changed={()=>setRevision(n=>n+1)}/>}
        {!selected.trashed && <PhotoLabels key={"labels:" + selected.id} id={selected.id} writable={writable} project={selected.in_project}/>}
        {!selected.trashed && !selected.mime.startsWith("video/") && <PhotoAnnotations key={selected.id} photo={selected} writable={writable} revision={revision} changed={() => setRevision(n => n + 1)} openTask={openTask}/>}
        </>}{links}
      </section>);

  return <section className="photos" {...upload.drop}>
    <PageTitle eyebrow="Lumen" title={tr("Photos")} />
    <PhotoUploadLine/>
    <div className="photos-shell">
    <nav className="photos-nav" aria-label={tr("Fotobibliothek")}>
      {([["library", "Alle Fotos", Images], ["collections", "Sammlungen", FolderHeart], ["favorites", "Favoriten", Star], ["discover", "Entdecken", Compass], ["people", "Personen", ScanFace], ["places", "Orte", MapPin], ["motifs", "Motive", Shapes], ["timeline", "Rückblicke", Images], ["duplicates", "Duplikate", Images], ["import", "Importieren", Plus], ["locked", "Gesperrter Ordner", LockKeyhole], ["trash", "Papierkorb", Trash2]] as const).map(([key, label, Icon]) =>
        <button key={key} className={scope === key ? "active" : ""} onClick={() => navigate(key)} aria-current={scope === key ? "page" : undefined}><Icon size={18}/>{tr(label)}{counts && key in counts && <small>{counts[key as keyof Counts]}</small>}</button>)}
      {!!albums?.items.length && <><span className="photos-nav-label">{tr("Deine Alben")}</span>{albums.items.slice(0,6).map(item => <button key={item.id} className={album?.id === item.id ? "active" : ""} onClick={() => navigate("album", item)} aria-current={album?.id === item.id ? "page" : undefined}><FolderHeart size={18}/><span>{item.title}</span></button>)}</>}
    </nav>
    <div className="photos-content">
    {scope === "locked" ? <Suspense fallback={<p>{tr("Wird geladen …")}</p>}><LockedPhotos user={user} writable={canCreate} incoming={toLock} moved={id=>{setToLock(items=>items.filter(p=>p.id!==id));reload();}} cancelIncoming={()=>setToLock([])}/></Suspense> : <header className="photos-section-title"><div><h2>{heading}</h2><p>{tr(scope === "import" ? "Importiere ZIP-Dateien oder Ordner. Die Originale bleiben unverändert." : scope === "album" ? "Ein Album ordnet Fotos zu. Die Originale bleiben in Lumen Drive." : scope === "collections" ? "Deine Fotos zusammenstellen und wiederfinden." : scope === "trash" ? "Fotos und Videos wiederherstellen." : ["discover", "people", "motifs", "discovery"].includes(scope) ? "Deine Fotos über Personen, Orte und Motive wiederfinden." : scope === "places" ? "Fotos nach ihren gespeicherten GPS-Koordinaten. Es werden keine Standorte an Kartendienste gesendet." : "Deine Fotos aus Lumen Drive.")}{privateTrash && " " + tr("Endgültiges Löschen betrifft nur deine private Bibliothek.")}</p></div>
      {privateTrash && !selecting && <button className="secondary" disabled={busy || loading} onClick={()=>void reviewDeletion()}>{tr("Papierkorb leeren")}</button>}
      {scope === "library" && !own && <a className="button secondary" href="/?app=settings&section=photos" {...isDesktopPresentation() ? { target: "_blank", rel: "noopener noreferrer" } : {}}>{tr("Eigene Fotos einrichten")}</a>}
      {scope === "library" && <div className="inline-actions">{upload.control}{canCreate&&<button className="secondary" onClick={()=>navigate("import")}>{tr("ZIP-Dateien importieren")}</button>}</div>}
      {canCreate && scope === "collections" && <button className="primary" onClick={() => showModal("new")}><Plus size={17}/>{tr("Neues Album")}</button>}
      {album?.can_write && scope === "album" && <div className="photos-actions"><button onClick={() => showModal("rename")}>{tr("Umbenennen")}</button><button onClick={() => showModal("delete")}>{tr("Album löschen")}</button></div>}
    </header>}
    {(["discover", "people", "motifs"] as string[]).includes(scope) && <PhotoDiscover key={user} view={scope as "discover" | "people" | "motifs"} navigate={navigate} filter={value => { navigate("discovery"); setDiscovery(value); }} openTask={openTask} revision={revision} changed={() => setRevision(n => n + 1)}/>}
    {scope === "discovery" && <button className="photos-discover-back" onClick={() => navigate(discovery?.year || discovery?.anniversary || discovery?.undated ? "timeline" : discovery?.person ? "people" : "motifs")}>{tr(discovery?.year || discovery?.anniversary || discovery?.undated ? "Alle Rückblicke" : discovery?.person ? "Alle Personen" : "Alle Motive")}</button>}
    {scope === "places" && !place && <button className="photos-discover-back" onClick={() => navigate("discover")}>{tr("Zurück zu Entdecken")}</button>}
    {scope === "timeline" && <PhotoTimeline key={authorization} filter={f=>{navigate("discovery");setDiscovery(f);}}/>}
    {scope === "duplicates" && <PhotoDuplicates openTask={openTask} key={user} changed={() => setRevision(n => n + 1)}/>}
    {scope === "import" && <PhotoImport key={user} user={user} admin={admin} canCreate={canCreate} openTask={openTask} changed={() => setRevision(n => n + 1)}/>}
    {scope === "collections" && <>
      <div className="photos-collections">{([["library", "Alle Fotos", Images], ["favorites", "Favoriten", Star], ["trash", "Papierkorb", Trash2]] as const).map(([key, name, Icon]) => <button className="photos-collection" key={key} onClick={() => navigate(key)}><Icon size={27}/><strong>{tr(name)}</strong><small>{counts?.[key] ?? "…"} {tr("Fotos")}</small></button>)}</div>
      <button className="photos-collection photos-locked-shortcut" onClick={() => navigate("locked")}><LockKeyhole size={25}/><strong>{tr("Gesperrter Ordner")}</strong><small>{tr("Mit Passkey entsperren")}</small></button>
      <h3>{tr("Deine Alben")}</h3>
      <div className="photos-collections">{albums?.items.map(item => <button className="photos-album" key={item.id} onClick={() => navigate("album", item)}>
        <span className="photos-mosaic">{item.covers.length ? item.covers.map(id => <img key={id} src={`/api/photos/${id}/thumbnail`} alt="" loading="lazy"/>) : <FolderHeart size={36}/>}</span><strong>{item.title}</strong><small>{item.count} {tr("Fotos")}</small>
      </button>)}</div>
      {albums && !albums.items.length && <Empty icon={FolderHeart} title={tr("Noch keine Alben")} text={tr("Erstelle ein Album und füge Fotos aus deiner Bibliothek hinzu.")}/>}
      {albums?.next_cursor && <button disabled={busy} onClick={moreAlbums}>{tr("Weitere Alben laden")}</button>}
    </>}
    {showPlaces && <>
      {!places && !error && <p role="status">{tr("Wird geladen …")}</p>}
      {places && places.items.length > 0 && <PhotoMap places={places.items} select={item => { setChoosingOff(); setPlace(item); setSelected(null); }}/>}
      <div className="photos-collections">{places?.items.map(item => <button className="photos-album" key={item.id} onClick={() => { setChoosingOff(); setPlace(item); setSelected(null); }}><PhotoCover file={item.cover_id} icon={MapPin}/><strong><MapPin size={16}/> {placeTitle(item)}</strong><small>{item.count} {tr("Fotos")}</small></button>)}</div>
      {places && !places.items.length && <Empty icon={MapPin} title={tr("Noch keine Orte")} text={tr("Lumen liest gespeicherte GPS-Koordinaten im Hintergrund. Fotos ohne Standort findest du unter „Alle Fotos“.")}/>}
      {places?.next_cursor && <button disabled={busy} onClick={morePlaces}>{tr("Weitere Orte laden")}</button>}
    </>}
    {scope === "places" && place && <button onClick={() => { setChoosingOff(); setPlace(null); setSelected(null); }}>{tr("Alle Orte anzeigen")}</button>}
    {notice && <p role="status">{notice}</p>}
    {previewStatus && <p role="status">{tr(previewStatus)}</p>}
    {previewError && <p className="error" role="alert">{tr(previewError)}</p>}
    {error && <><p className="error" role="alert">{error}</p><button className="secondary" onClick={reload}>{tr("Neu laden")}</button></>}
    {showFeed && <>
    <form className="photos-search" onSubmit={e => { e.preventDefault(); setSelected(null); setRestoreFocus(undefined); setQuery(q.trim());setChoosingOff(); }}>
      <label><span className="sr-only">{tr(scope === "trash" ? "Fotos nach Dateiname oder Bildtext suchen" : "Suchen, wie du redest")}</span><Search size={18}/><input value={q} maxLength={200} onFocus={() => { if (scope !== "trash") void api("/photos?warm=true").catch(() => {}); }} onChange={e => setQ(e.target.value)} placeholder={tr(scope === "trash" ? "Dateiname oder Bildtext" : "Suchen, wie du redest")}/></label>
      <button type="submit">{tr("Suchen")}</button>
      {!!feed?.items.length&&<button type="button" aria-pressed={selecting} onClick={()=>{setSelected(null);setChosen([]);setSelecting(v=>!v);}}>{tr("Mehrere auswählen")}</button>}
      <button className="photos-detail-toggle" type="button" aria-label={tr("Bilddetails")} aria-pressed={detailMode} onClick={() => setDetailMode(value => !value)}><PanelRight size={18}/><span>{tr("Bilddetails")}</span></button>
      {!error && <button type="button" aria-label={tr("Neu laden")} onClick={reload}><RefreshCw size={18}/></button>}
      {!searching && !!feed?.months?.length && <div className="photos-month-jump">
        <CalendarDays size={18} aria-hidden="true"/>
        <select aria-label={tr("Zum Monat springen")} disabled={loading} value="" onChange={e => jump(e.target.value)}>
          <option value="" disabled>{tr("Zum Monat springen")}</option>
          {feed.months.map(({month,count}) => <option key={month} value={month}>{monthTitle(month)} ({count})</option>)}
        </select>
      </div>}
    </form>

    {searching && <div className="photos-search-status" role="status">
      {starting && <p>{tr("Die Suche dem Sinn nach startet …")}</p>}
      {!starting && feed?.sense?.state === "unavailable" && <p>{tr("Die Suche dem Sinn nach ist auf diesem Server nicht verfügbar. Wörtliche Treffer bleiben sichtbar.")}</p>}
      {feed?.sense && (feed.sense.searched < feed.sense.of || feed.sense.read < feed.sense.of) && <p>{gapped(tr("{anzahl} von {gesamt} für die Suche dem Sinn nach vorbereitet. Bei {gelesen} von {gesamt} ist die Texterkennung abgeschlossen."),
        {anzahl:decimal(feed.sense.searched,0),gesamt:decimal(feed.sense.of,0),gelesen:decimal(feed.sense.read,0)})}</p>}
      {libraries.some(l => l.enabled && !l.auto_analysis) && <p>{tr("Die automatische Auswertung ist für mindestens eine Bibliothek aus. Du kannst sie in den Photos-Einstellungen einschalten.")}</p>}
    </div>}
    {selecting&&<PhotoBulk reviewing={busy} purge={privateTrash && chosen.length && chosen.every(personal) ? ()=>void reviewDeletion(chosen) : undefined} lockPhotos={()=>moveToLocked(chosen)} photos={chosen} trash={scope==="trash"} done={()=>{setChosen([]);setRevision(n=>n+1);}} cancel={setChoosingOff}/>}
    {loading && !feed && <p role="status"><LoaderCircle className="spin" size={18}/> {tr("Fotos werden geladen …")}</p>}
    {feed && !starting && !feed.items.length && <><Empty icon={Camera} title={query ? tr("Keine passenden Fotos") : scope === "library" ? tr("Hier ist Platz für deine Fotos") : tr("Keine Fotos in dieser Auswahl")}
      text={query ? tr("Probiere andere Wörter.") : scope === "album" ? tr("Öffne ein Foto in Alle Fotos und wähle Zu Album hinzufügen.") : scope === "library" ? tr("Lade Bilder hoch oder zieh sie auf diese Seite. Vorschauen werden automatisch im Hintergrund erstellt.") : ""}/>
      {!query && scope === "library" && <button className="secondary" onClick={() => openDrive()}><Folder size={18}/>{tr("Lumen Drive öffnen")}</button>}</>}
    <div className={"photos-layout" + (selected && detailMode ? " has-selection" : "")}>
      <div className="photos-grid-pane" ref={pane}>
        {feed?.previous_cursor && <button className="secondary photos-newer" disabled={loading} onClick={newer}>{tr("Neuere Fotos laden")}</button>}
        <VirtualGrid monthOf={searching ? searchGroup : monthOf} monthTitle={searching ? searchTitle : monthTitle} key={base} className="photos-grid" restoreFocus={restoreFocus} items={feed?.items ?? []} keyOf={photo => photo.id} placeOf={placeOf} minTileWidth={170} aspect={0.8} gap={6}
        onEndReached={feed?.next_cursor && preparedFeed === feedIdentity && !loading ? more : undefined}
        renderItem={photo => <button id={"photo-" + photo.id} className={"photos-card" + (!photo.ready || photo.trashed ? " is-unready" : "")} aria-label={photo.shared_by ? photo.name+" · "+tr("Von {0}").replace("{0}",()=>photo.shared_by!) : photo.name} aria-pressed={selecting?chosen.some(p=>p.id===photo.id):selected?.id === photo.id} onClick={() => {if(selecting){setChosen(old=>old.some(p=>p.id===photo.id)?old.filter(p=>p.id!==photo.id):old.length<100?[...old,photo]:old);}else setSelected(photo);}}>
          <span className="photos-tile"><Camera size={32} strokeWidth={1}/>{photo.ready && !photo.trashed && <PhotoThumbnail source={imageURL(photo, "thumbnail")} cache={thumbnails} denied={() => { clearProtectedPhotos(); setError(tr("Der Zugriff auf diese Fotos wurde verweigert. Bitte lade die Ansicht neu.")); }}/>}</span>
          {photo.shared_by && <span className="photos-source">{tr("Von {0}").replace("{0}",()=>photo.shared_by!)}</span>}
          {photo.favorite && <span className="photos-favorite" aria-label={tr("Favorit")}><Star size={13} fill="currentColor"/></span>}<strong>{photo.name}</strong><small>{photo.ready ? `${photo.width} × ${photo.height}` : tr("Noch keine Vorschau")}</small>
        </button>}/>{feed?.next_cursor && <>{error && <p className="error">{error}</p>}<button className="secondary photos-more" disabled={loading} onClick={more}>{tr(loading ? "Wird geladen …" : "Weitere Fotos laden")}</button></>}</div>
      {selected && detailMode && details}
    </div></>}
    </div></div>
    {selected && !detailMode && <PhotoLightbox photo={selected} list={feed?.items ?? []} source={imageURL} select={setSelected} close={close}
      details={details} actions={<>{organize}{links}{error && <p className="error" role="alert">{error}</p>}{detailError && <p className="error" role="alert">{detailError}</p>}{notice && <p role="status">{notice}</p>}</>} loading={loading} hasMore={!!feed?.next_cursor} more={more} newer={feed?.previous_cursor ? newer : undefined}/>}
    {purge && purge.authorization === authorization && privateTrash === purge.target.library &&
      <ConfirmPurge photos preview={purge.preview} all={"all" in purge.target} busy={busy}
        cancel={()=>setPurge(null)} confirm={()=>void confirmDeletion()}/>}
    <dialog ref={dialog} className="photos-dialog" onClose={() => setModal("")} onCancel={e => { if (busy) e.preventDefault(); }} aria-labelledby="photo-dialog-title">
      <form onSubmit={e => { e.preventDefault(); void saveModal(); }}>
        <h2 id="photo-dialog-title">{tr(({new:"Neues Album", rename:"Album umbenennen", delete:"Album löschen", add:"Zu Album hinzufügen", trash:"In den Papierkorb", restore:"Wiederherstellen"} as Record<string,string>)[modal])}</h2>
        {["new", "rename"].includes(modal) && <label>{tr("Name")}<input autoFocus required maxLength={200} value={value} onChange={e => setValue(e.target.value)}/></label>}
        {modal === "delete" && <p>{tr("Nur das Album wird gelöscht. Deine Fotos bleiben erhalten.")}</p>}
        {["trash", "restore"].includes(modal) && <p>{selected?.name}</p>}
        {modal === "trash" && selected?.shared_folder && <p>{tr("Ein geteiltes Foto kannst du im Papierkorb von Lumen Drive wiederherstellen.")}</p>}
        {modal === "add" && <><label>{tr("Album")}<select required value={value} onChange={e => setValue(e.target.value)}><option value="">{tr("Album auswählen")}</option>{albums?.items.filter(a=>a.can_write).map(a => <option key={a.id} value={a.id}>{a.title}</option>)}</select></label>{albums?.next_cursor && <button type="button" disabled={busy} onClick={moreAlbums}>{tr("Weitere Alben laden")}</button>}<button type="button" onClick={() => showModal("new")}>{tr("Neues Album erstellen")}</button></>}
        {modalError && <p className="error" role="alert">{modalError}</p>}
        <footer><button type="button" disabled={busy} onClick={() => setModal("")}>{tr("Abbrechen")}</button><button className="primary" disabled={busy || (["add", "new", "rename"].includes(modal) && !value.trim())}>{tr(modal === "delete" ? "Löschen" : "Bestätigen")}</button></footer>
      </form>
    </dialog>
  </section>;
}
