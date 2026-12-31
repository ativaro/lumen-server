import { useCallback, useEffect, useState } from "react";
import { api, type Profile } from "./api";
import { isDesktopPresentation } from "./app-routes";
import { tr } from "./i18n";
import "./photo-settings.css";

export type PhotoLibrary = { id: string | null; can_manage: boolean; enabled: boolean; auto_analysis: boolean; folder_id: string | null; revision: number; available: boolean;
  can_write?: boolean; personal?: boolean; folder_name?: string };
type SharedFolder = {id:string; name:string; shared_by:string; visible:boolean};
export type PhotoLibraries = { shared?:SharedFolder[]; libraries: PhotoLibrary[]; supported_mimes: string[]; can_create: boolean; enabled: boolean; available: boolean };
export type PhotoFolder = { id: string; name: string; parent_id: string | null; trashed?: boolean; can_write?: boolean };
export function inPhotoLibrary(folder: string | null, folders: PhotoFolder[], library: PhotoLibrary | null): boolean {
  if (!library?.enabled || !library.available) return false;
  for (let depth = 0; folder && depth < 32; depth++) {
    const row = folders.find(f => f.id === folder && !f.trashed);
    if (!row) return false;
    if (row.id === library.folder_id) return true;
    folder = row.parent_id;
  }
  return false;
}
export function photoFolderPath(folder: PhotoFolder, folders: PhotoFolder[]): string {
  const parts = [folder.name]; let parent = folder.parent_id;
  for (let n = 0; parent && n < 32; n++) {
    const row = folders.find(f => f.id === parent); if (!row) break;
    parts.unshift(row.name); parent = row.parent_id;
  }
  return parts.join(" / ");
}

export function ShowPhotoFolder({id, photo, visible, changed}:{id:string; photo?:string; visible:boolean; changed:()=>void}) {
  const [busy,setBusy]=useState(false), [error,setError]=useState("");
  async function toggle() {
    setBusy(true); setError("");
    try {
      await api("/photos/settings/shared/"+id,{visible:!visible, photo},"PUT");
      changed();
    } catch(e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  return <><label><input type="checkbox" disabled={busy} checked={visible} onChange={()=>void toggle()}/> {tr("In meinen Fotos zeigen")}</label>
    {error && <p role="alert">{error}</p>}</>;
}

export function AccountPhotoSettings({ profile, onDirty, changed }: { profile?: Profile; onDirty?: (dirty: boolean) => void; changed?: () => void }) {
  const [data, setData] = useState<PhotoLibraries | null>(null);
  const [error, setError] = useState("");
  const [retry, setRetry] = useState(0);
  useEffect(() => {
    const refresh=()=>setRetry(n=>n+1);
    window.addEventListener("lumen-photo-settings",refresh);
    return ()=>window.removeEventListener("lumen-photo-settings",refresh);
  },[]);
  const [drafts, setDrafts] = useState<Record<string, boolean>>({});
  const dirty = useCallback((id: string, value: boolean) => {
    setDrafts(old => old[id] === value ? old : { ...old, [id]: value });
  }, []);
  useEffect(() => { onDirty?.(Object.values(drafts).some(Boolean)); }, [drafts, onDirty]);
  useEffect(() => () => onDirty?.(false), [onDirty]);
  useEffect(() => {
    const controller = new AbortController(); setError("");
    api<PhotoLibraries>("/photos/settings", undefined, undefined, controller.signal)
      .then(value => { if (!controller.signal.aborted) setData(value); })
      .catch(e => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, [profile?.user.id, retry]);
  if (error) return <><p role="alert">{error}</p><button onClick={() => setRetry(n => n + 1)}>{tr("Neu laden")}</button></>;
  if (!data) return <p role="status">{tr("Wird geladen …")}</p>;
  const targets = [...data.libraries];
  if (data.can_create) targets.push({id:null,enabled:false,auto_analysis:true,folder_id:null,revision:0,available:false,can_manage:true});
  return <>{targets.map(row => <PhotoSettings key={row.id ?? "new"} admin={profile?.user.admin} library={row} onLibraryDirty={dirty} changed={changed}/>)}
    {data.shared?.map(s=><section className="panel form-panel photo-settings" key={s.id}>
      <h3>{s.name} · {tr("Von {0}").replace("{0}",()=>s.shared_by)}</h3>
      <ShowPhotoFolder id={s.id} visible={s.visible} changed={()=>{setRetry(n=>n+1);changed?.();}}/>
    </section>)}
    {!targets.length && !data.shared?.length && <p>{tr("Keine Fotobibliothek verfügbar.")}</p>}</>;
}

export default function PhotoSettings({ library, changed, onDirty, onLibraryDirty, admin }: { admin?: boolean; library: PhotoLibrary; changed?: () => void; onDirty?: (dirty: boolean) => void; onLibraryDirty?: (id: string, dirty: boolean) => void }) {
  const [saved, setSaved] = useState<PhotoLibrary | null>(null), [folders, setFolders] = useState<PhotoFolder[]>([]);
  const [enabled, setEnabled] = useState(false), [folder, setFolder] = useState("");
  const [autoAnalysis, setAutoAnalysis] = useState(true);
  const [error, setError] = useState(""), [busy, setBusy] = useState(false), [notice, setNotice] = useState("");
  const [reload, setReload] = useState(0);
  const writable = saved?.can_manage === true;
  const dirty = !!saved && (saved.enabled !== enabled || (saved.auto_analysis !== false) !== autoAnalysis || (saved.folder_id ?? "") !== folder);
  const key = library.id ?? "new";
  useEffect(() => {
    onDirty?.(dirty); onLibraryDirty?.(key, dirty);
    return () => { onDirty?.(false); onLibraryDirty?.(key, false); };
  }, [dirty, onDirty, onLibraryDirty, key]);
  useEffect(() => {
    const c = new AbortController(); setError("");
    Promise.all([library.id ? api<PhotoLibrary>(`/photos/settings?library_id=${library.id}`, undefined, undefined, c.signal) : Promise.resolve(library), api<PhotoFolder[]>(library.id && library.can_manage ? "/file-destinations?library=" + library.id : "/file-folders", undefined, undefined, c.signal)])
      .then(([s, f]) => { if (!c.signal.aborted) { setSaved(s); setEnabled(s.enabled); setAutoAnalysis(s.auto_analysis !== false); setFolder(s.folder_id ?? ""); setFolders(f); } })
      .catch(e => { if (!c.signal.aborted) setError(e.message); });
    return () => c.abort();
  }, [library.id, reload]);
  return <section className="panel form-panel photo-settings">
    <h2>{tr("Photos-Verzeichnis")}{saved?.folder_id && folders.find(row => row.id === saved.folder_id) ? " · " + photoFolderPath(folders.find(row => row.id === saved.folder_id)!, folders) : ""}</h2>
    <p>{tr("Dieser Drive-Ordner und seine Unterordner bilden deine Fotobibliothek. Neue Fotos werden hier gespeichert. Bilder außerhalb öffnest du mit Lumen Reader.")}</p>
    {admin && <p className="muted">{tr("Wo Originale und Vorschauen liegen, legt die Serververwaltung unter Einstellungen → Verwaltung → Speicherziele fest. Ohne eigenes Ziel ist es der normale Speicher des Servers. Die Ordner bleiben in Drive sichtbar.")}</p>}
    {!saved && !error && <p role="status">{tr("Wird geladen …")}</p>}
    {saved && <form onSubmit={async e => {
      e.preventDefault(); if (busy || !writable) return; setBusy(true); setError(""); setNotice("");
      try {
        const s = await api<PhotoLibrary>("/photos/settings", { library_id: saved.id, enabled, auto_analysis: autoAnalysis, folder_id: folder || null, revision: saved.revision }, "PUT");
        setSaved(s); setNotice(tr("Photos-Einstellungen gespeichert.")); changed?.();
      } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
    }}>
      <fieldset disabled={!writable || busy}>
        <label><input type="checkbox" checked={enabled} onChange={e => setEnabled(e.target.checked)}/>{tr("Photos aktivieren")}</label>
        <label>{tr("Verzeichnis in Lumen Drive")}<select required={enabled} value={folder} onChange={e => setFolder(e.target.value)}>
          <option value="">{tr("Verzeichnis auswählen")}</option>
          {folder && !folders.some(f => f.id === folder) && <option value={folder} disabled>{tr("Verzeichnis nicht verfügbar")}</option>}
          {folders.filter(f => f.can_write || f.id === saved.folder_id).map(f => <option key={f.id} value={f.id}>{photoFolderPath(f, folders)}</option>)}
        </select></label>
        {/* A new folder lands in her own Drive, which a project's library does not take; a window of Lumen Desktop may make none. */}
        {writable && !folders.some(f => f.can_write) && (library.id || isDesktopPresentation()
          ? <p>{tr("Erstelle zuerst einen Ordner in Lumen Drive.")}</p>
          : <button type="button" className="secondary" onClick={async () => {
            setBusy(true); setError("");
            try {
              const made = await api<PhotoFolder>("/file-folders", { name: tr("Fotos"), parent_id: null });
              setFolders(old => [...old, { ...made, can_write: true }]); setFolder(made.id);
            } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
          }}>{tr("Ordner „Fotos“ erstellen")}</button>)}
        <div>
          <label><input type="checkbox" checked={autoAnalysis} aria-describedby={`photo-analysis-${key}`} onChange={e => setAutoAnalysis(e.target.checked)}/>{tr("Personen und Motive automatisch erkennen und Text im Bild lesen")}</label>
          <p id={`photo-analysis-${key}`} className="muted">{tr("Lumen erkennt Personen und Motive und liest Text in vorhandenen und neuen Fotos auf deinem Server. Gesperrte Fotos bleiben ausgeschlossen. Ausschalten entfernt keine bisherigen Ergebnisse.")}</p>
        </div>
        <p>{tr("Ein Wechsel verschiebt oder löscht keine Dateien. Alben und Bearbeitungen bleiben erhalten. Der gesperrte Ordner bleibt separat verschlüsselt.")}</p>
        {saved.enabled && !saved.available && <p role="alert">{tr("Das bisherige Photos-Verzeichnis ist nicht verfügbar. Bitte einen gültigen Ordner auswählen.")}</p>}
        {writable && <button className="primary" disabled={busy || !dirty || (enabled && !folder)}>{tr(busy ? "Wird gespeichert …" : "Speichern")}</button>}
      </fieldset>
      {!writable && <p>{tr("Für dieses Photos-Verzeichnis fehlt dir die Berechtigung zum Ändern.")}</p>}
    </form>}
    {notice && <p role="status">{notice}</p>}
    {error && <p className="error" role="alert">{error}</p>}
    {error && !dirty && <button onClick={() => setReload(n => n + 1)}>{tr("Neu laden")}</button>}
  </section>;
}
