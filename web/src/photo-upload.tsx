// Uploading to Photos goes the way of Drive (`uploadDrive`). The run lives here, above the page: it goes on while
// she is elsewhere in Lumen, and ends with her session.
import { useEffect, useRef, useState, useSyncExternalStore, type DragEvent } from "react";
import { FolderUp, Images, Upload, X } from "lucide-react";
import { accountSignal } from "./account-request";
import { api } from "./api";
import { droppedTree, folderPlaces, pickedTree, uploadDrive, type KnownFolder, type TreeFile } from "./drive-upload";
import { tr } from "./i18n";
import { Menu, menuBelow, type MenuTarget } from "./menu";
import type { PhotoLibrary } from "./photo-settings";

/** File ending → type, as the server lists what Photos takes. */
type Types = Map<string, string>;
type Item = TreeFile & {base: string; mime: string};
type State = {
  total: number; added: number; present: number; skipped: number; reading: number; unread: boolean;
  failed: (Item & {reason: string})[]; running: boolean; cancelled: boolean;
  large: {name: string; percent: number} | null;
};
type Run = {
  account: string; state: State; queue: Item[]; next: number; workers: number; cancel: AbortController; signal: AbortSignal;
  /** How many files of the run the server is finishing right now. */
  finishing: number;
  /** `stopped`: why no further file is begun. `same`: how often in a row the same reason came. */
  stopped?: string; same?: {reason: string; times: number};
  known?: Promise<KnownFolder[] | null>; places: Map<string, ReturnType<typeof folderPlaces>>;
};
// three at once. The server runs two transfers at a time for everyone; the third hashes meanwhile.
const atOnce = 3;
const pauses = [1, 3, 10, 30];
const large = 20 * 1024 ** 2;
// Stuck to whatever begins to be dragged on this page: a picture of it let go on Photos would come back as a copy.
// On the thing itself, not remembered beside it: the grid may take the tile away meanwhile, and no `dragend` comes.
const ownDrag = "application/x-lumen-own";

let run: Run | null = null, view: State | null = null;
const listeners = new Set<() => void>();
const subscribe = (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener); }; };
const warn = (event: BeforeUnloadEvent) => { event.preventDefault(); event.returnValue = ""; };
function show() {
  view = run && {...run.state};
  window[run?.state.running ? "addEventListener" : "removeEventListener"]("beforeunload", warn);
  listeners.forEach(listener => listener());
}

/** The open run takes more files; a finished, stopped or called-off one makes room for a new one. */
function open(account: string): Run {
  if (run?.account === account && run.state.running && !run.stopped && !run.signal.aborted) return run;
  const cancel = new AbortController();
  const next: Run = {account, queue: [], next: 0, workers: 0, finishing: 0, cancel, signal: accountSignal(cancel.signal, account), places: new Map(),
    state: {total: 0, added: 0, present: 0, skipped: 0, reading: 0, unread: false, failed: [], running: true, cancelled: false, large: null}};
  // Signed out or another account: nothing of hers stays on the screen.
  accountSignal(undefined, account).addEventListener("abort", () => { if (run === next) { run = null; show(); } }, {once: true});
  return run = next;
}

function uploadPhotos(account: string, base: string, types: Types, files: TreeFile[] | Promise<TreeFile[]>) {
  const job = open(account);
  job.state.reading++;
  show();
  void Promise.resolve(files).then(tree => {
    if (job.signal.aborted) return;
    for (const {file, folders} of tree) {
      const mime = file.name.startsWith(".") ? undefined : types.get(file.name.slice(file.name.lastIndexOf(".")).toLowerCase());
      if (!mime) job.state.skipped++;
      else { job.state.total++; job.queue.push({file, folders, base, mime}); }
    }
  }).catch(() => { job.state.unread = true; }).finally(() => { job.state.reading--; pump(job); });
}

function pump(job: Run) {
  if (job.stopped) giveUp(job, job.stopped);
  while (job.workers < atOnce && job.next < job.queue.length && !job.signal.aborted && !job.stopped) {
    job.workers++;
    void work(job);
  }
  if (!job.workers && !job.state.reading) { job.state.running = false; job.state.large = null; }
  if (job === run) show();
}

/** What hits every file ends the run once, with that one reason, instead of once per file. */
function giveUp(job: Run, reason: string) {
  job.stopped = reason;
  for (const item of job.queue.splice(job.next)) job.state.failed.push({...item, reason});
}

async function work(job: Run) {
  while (job.next < job.queue.length && !job.signal.aborted && !job.stopped) {
    await send(job, job.queue[job.next++]);
    if (job === run) show();
  }
  job.workers--;
  pump(job);
}

/** The folder of the library this file goes to: its own as in Drive, or the library's where folders are not for this device. */
async function folderFor(job: Run, item: Item) {
  if (!item.folders.length) return item.base;
  job.known ??= api<KnownFolder[]>("/file-folders", undefined, undefined, job.signal).catch(error => {
    if (error.status === 403) return null;
    job.known = undefined;
    throw error;
  });
  const known = await job.known;
  if (!known) return item.base;
  let place = job.places.get(item.base);
  if (!place) job.places.set(item.base, place = folderPlaces(item.base, known));
  try { return (await place(item.folders)).id; }
  catch (error) {
    if ((error as {status?: number}).status === 403) return item.base; // may see folders but not make them: flat
    throw error;
  }
}

async function send(job: Run, item: Item) {
  const {file: picked, mime} = item;
  // The type by the list of the server: what a browser calls a camera file differs, and Photos would not show it.
  const file = picked.type === mime ? picked : new File([picked], picked.name, {type: mime, lastModified: picked.lastModified});
  let finishing = false;
  const settled = () => { if (finishing) { finishing = false; job.finishing--; } };
  const progress = (done: number, size: number) => {
    // All of it is told right before the server is asked to finish the file.
    if (done === size && !finishing) { finishing = true; job.finishing++; }
    const percent = Math.floor(done / size * 100);
    if (size <= large || job.state.large?.name === file.name && job.state.large.percent === percent) return;
    job.state.large = {name: file.name, percent};
    if (job === run) show();
  };
  // `tries` runs out; `turn` only says how long the next pause is.
  for (let tries = 0, turn = 0; ; ) {
    try {
      const saved = await uploadDrive<object | null>(file, job.account, await folderFor(job, item), undefined, progress, job.signal, true, true).finally(settled);
      if (saved) job.state.added++; else job.state.present++;
      job.same = undefined;
    } catch (error) {
      if (job.signal.aborted) break;
      const {status, message} = error as Error & {status?: number};
      // No answer, busy or in the way of another transfer: the same file goes on where it was.
      const unanswered = error instanceof TypeError || (error as Error).name === "TimeoutError";
      // While the server finishes a file it keeps every other request of hers waiting and then says busy: not a try.
      const held = status === 503 && job.finishing > 0;
      if ((unanswered || [409, 502, 503, 504].includes(status!)) && (held || tries < pauses.length) && !job.stopped) {
        await new Promise<void>(done => {
          const timer = setTimeout(done, pauses[Math.min(turn++, pauses.length - 1)] * 1000);
          job.signal.addEventListener("abort", () => { clearTimeout(timer); done(); }, {once: true});
        });
        if (job.signal.aborted) break;
        if (!held) tries++;
        continue;
      }
      job.state.failed.push({...item, reason: message});
      const times = job.same?.reason === message ? job.same.times + 1 : 1;
      job.same = {reason: message, times};
      // No server or signed out: every other file would end the same way. No room (413, 507) is about this file,
      // a smaller one may still fit; a store that is full says it ten times in a row.
      if (unanswered || [401, 502, 503, 504].includes(status!) || status && times === 10) giveUp(job, message);
    }
    break;
  }
  if (job.state.large?.name === file.name) job.state.large = null;
}

function cancel() {
  if (!run) return;
  run.state.cancelled = true;
  run.cancel.abort();
  show();
}

/** Only what did not arrive, to where it was to go. */
function retry() {
  if (!run) return;
  const {account, state} = run;
  const job = open(account);
  job.queue = state.failed.map(({reason: _, ...item}) => item);
  job.state.total = job.queue.length;
  pump(job);
}

export function PhotoUploadLine() {
  const state = useSyncExternalStore(subscribe, () => view);
  if (!state) return null;
  const {added, present, skipped, failed, total} = state, done = added + present + failed.length;
  const left = state.cancelled ? total - done : 0;
  const summary = [
    ...total ? [`${added} ${tr("hinzugefügt")}`] : state.cancelled || state.unread ? [] : [tr("Keine Fotos oder Videos dabei.")],
    ...state.unread ? [tr("Abgelegtes konnte nicht gelesen werden. Wähle es über Hochladen.")] : [],
    ...present ? [`${present} ${tr("schon da")}`] : [],
    ...failed.length ? [`${failed.length} ${tr("nicht hochgeladen")}`] : [],
    ...left ? [`${left} ${tr("nach dem Abbrechen nicht mehr hochgeladen")}`] : [],
    ...skipped ? [`${skipped} ${tr(skipped === 1 ? "andere Datei übersprungen" : "andere Dateien übersprungen")}`] : [],
  ].join(" · ");
  const reasons = new Map<string, string[]>();
  if (!state.running) for (const {reason, folders, file} of failed) {
    if (!reasons.has(reason)) reasons.set(reason, []);
    reasons.get(reason)!.push([...folders, file.name].join("/"));
  }
  return <section className="photos-upload" aria-label={tr("Hochladen")}>
    <p className="sr-only" role="status">{state.running ? tr("Dateien werden hochgeladen …") : (state.cancelled ? tr("Abgebrochen.") + " " : "") + summary}</p>
    {state.running ? <>
      <div className="photos-upload-now">
        <p>{state.reading && !total ? tr("Dateien werden gelesen …") : <>{done} {tr("von")} {total}</>}
          {state.large && <span> · {state.large.name} · {state.large.percent} %</span>}</p>
        <progress max={total || 1} value={total ? done : undefined} aria-label={tr("Fortschritt beim Hochladen")}/>
      </div>
      <button type="button" onClick={cancel}>{tr("Abbrechen")}</button>
    </> : <>
      <p className="photos-upload-now" aria-hidden="true">{state.cancelled && tr("Abgebrochen.") + " "}{summary}</p>
      <button type="button" aria-label={tr("Meldung schließen")} onClick={() => { run = null; show(); }}><X size={18}/></button>
      {!!failed.length && <div className="photos-upload-failed">
        <details><summary>{tr("Gründe anzeigen")}</summary>
          {[...reasons].map(([reason, names]) => <div key={reason}><p>{reason}</p>
            <ul>{names.slice(0, 50).map((name, index) => <li key={index}>{name}</li>)}</ul>
            {names.length > 50 && <p>{tr("und weitere")} {names.length - 50}</p>}</div>)}
        </details>
        <button type="button" onClick={retry}>{tr("Nicht hochgeladene erneut versuchen")}</button>
      </div>}
    </>}
  </section>;
}

/** The button "Hochladen" and what is dropped onto Photos, for who may add to a library. `off`: nothing is taken here
 *  (the locked folder), and what is dropped there does not land in the open library. */
export function usePhotoUpload(user: string, libraries: PhotoLibrary[], off: boolean) {
  const targets = off ? [] : libraries.filter(l => l.enabled && l.available && l.can_write && l.folder_id);
  const [chosen, setChosen] = useState("");
  const target = targets.find(l => l.folder_id === chosen) ?? targets.find(l => l.personal) ?? targets[0];
  const [types, setTypes] = useState<Types | null>(null);
  const [menu, setMenu] = useState<MenuTarget | null>(null);
  const files = useRef<HTMLInputElement>(null), folder = useRef<HTMLInputElement | null>(null);
  useEffect(() => {
    if (!target) return;
    const c = new AbortController();
    api<{formats: {extension: string; mime: string}[]}>("/photos/formats", undefined, undefined, c.signal)
      .then(value => { if (!c.signal.aborted) setTypes(new Map(value.formats.map(f => [f.extension, f.mime]))); })
      .catch(() => undefined); // The button stays off; the page says why it cannot be read.
    return () => c.abort();
  }, [!!target]);
  useEffect(() => {
    const mark = (event: globalThis.DragEvent) => event.dataTransfer?.setData(ownDrag, "1");
    document.addEventListener("dragstart", mark, true);
    return () => document.removeEventListener("dragstart", mark, true);
  }, []);
  const add = (tree: () => TreeFile[] | Promise<TreeFile[]>) => { if (target && types) uploadPhotos(user, target.folder_id!, types, tree()); };
  const picked = (input: HTMLInputElement) => { const tree = pickedTree(input.files!); input.value = ""; add(() => tree); };
  return {
    drop: {
      onDragOver(event: DragEvent) {
        if (!event.dataTransfer.types.includes("Files")) return;
        event.preventDefault(); // also for who may not add: the browser would leave Lumen to show the file
        event.dataTransfer.dropEffect = target && types && !event.dataTransfer.types.includes(ownDrag) ? "copy" : "none"; // "none" sends no drop
      },
      onDrop(event: DragEvent) {
        if (!event.dataTransfer.types.includes("Files")) return;
        event.preventDefault();
        if (event.dataTransfer.types.includes(ownDrag)) return;
        const entries = [...event.dataTransfer.items].map(item => item.webkitGetAsEntry?.()).filter(entry => !!entry);
        const plain = [...event.dataTransfer.files].map(file => ({file, folders: []}));
        add(() => entries.length ? droppedTree(entries) : plain);
      },
    },
    control: target && <div className="photos-upload-choose">
      {targets.length > 1 && <select aria-label={tr("Hochladen in")} value={target.folder_id!} onChange={e => setChosen(e.target.value)}>
        {targets.map(l => <option key={l.folder_id} value={l.folder_id!}>{l.folder_name}</option>)}</select>}
      <button type="button" className="primary" disabled={!types} aria-haspopup="menu" aria-expanded={!!menu}
        onClick={event => setMenu(menuBelow("photo-upload", event.currentTarget))}><Upload size={18}/>{tr("Hochladen")}</button>
      {!target.personal && <small>{tr("Sichtbar für Mitglieder dieses Projekts.")}</small>}
      {/* The endings and the types: a phone that reads "image/heic" hands over the original with its date. */}
      <input ref={files} type="file" multiple hidden accept={types ? [...types.keys(), ...new Set(types.values())].join(",") : ""} onChange={e => picked(e.target)}/>
      <input ref={element => { folder.current = element; element?.setAttribute("webkitdirectory", ""); }} type="file" multiple hidden onChange={e => picked(e.target)}/>
      {menu && <Menu label={tr("Hochladen")} target={menu} close={() => setMenu(null)}>
        <button type="button" role="menuitem" onClick={() => files.current?.click()}><Images size={17}/>{tr("Fotos und Videos wählen")}</button>
        <button type="button" role="menuitem" onClick={() => folder.current?.click()}><FolderUp size={17}/>{tr("Ordner wählen")}</button>
      </Menu>}
    </div>,
  };
}
