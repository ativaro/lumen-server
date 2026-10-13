import { useEffect, useState } from "react";
import { api, type Space } from "./api";
import { tr } from "./i18n";
import "./photo-settings.css";

export type PhotoLibrary = { enabled: boolean; folder_id: string | null; revision: number; available: boolean };
export type PhotoFolder = { id: string; name: string; parent_id: string | null; trashed?: boolean };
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

export default function PhotoSettings({ space, changed, onDirty }: { space: Space; changed?: () => void; onDirty?: (dirty: boolean) => void }) {
  const [saved, setSaved] = useState<PhotoLibrary | null>(null), [folders, setFolders] = useState<PhotoFolder[]>([]);
  const [enabled, setEnabled] = useState(false), [folder, setFolder] = useState("");
  const [error, setError] = useState(""), [busy, setBusy] = useState(false), [notice, setNotice] = useState("");
  const [reload, setReload] = useState(0);
  const writable = space.role === "manager";
  const dirty = !!saved && (saved.enabled !== enabled || (saved.folder_id ?? "") !== folder);
  useEffect(() => { onDirty?.(dirty); return () => onDirty?.(false); }, [dirty, onDirty]);
  useEffect(() => {
    const c = new AbortController(); setError("");
    Promise.all([api<PhotoLibrary>(`/photos/settings?workspace=${space.id}`, undefined, undefined, c.signal), api<PhotoFolder[]>(`/file-folders?workspace=${space.id}`, undefined, undefined, c.signal)])
      .then(([s, f]) => { if (!c.signal.aborted) { setSaved(s); setEnabled(s.enabled); setFolder(s.folder_id ?? ""); setFolders(f); } })
      .catch(e => { if (!c.signal.aborted) setError(e.message); });
    return () => c.abort();
  }, [space.id, reload]);
  return <section className="panel form-panel photo-settings">
    <h2>{tr("Photos-Verzeichnis")}</h2>
    <p>{tr("Dieser Drive-Ordner und seine Unterordner bilden deine Fotobibliothek. Neue Fotos werden hier gespeichert. Bilder außerhalb öffnest du mit Lumen Reader.")}</p>
    <p className="muted">{tr("Der Photos-Speicher für Originale und Vorschauen wird unter Einstellungen → Speicher separat zugeordnet. Die Ordner bleiben in Drive sichtbar.")}</p>
    {!saved && !error && <p role="status">{tr("Wird geladen …")}</p>}
    {saved && <form onSubmit={async e => {
      e.preventDefault(); if (busy || !writable) return; setBusy(true); setError(""); setNotice("");
      try {
        const s = await api<PhotoLibrary>(`/photos/settings?workspace=${space.id}`, { enabled, folder_id: folder || null, revision: saved.revision }, "PUT");
        setSaved(s); setNotice(tr("Photos-Einstellungen gespeichert.")); changed?.();
      } catch (e) { setError((e as Error).message); } finally { setBusy(false); }
    }}>
      <fieldset disabled={!writable || busy}>
        <label><input type="checkbox" checked={enabled} onChange={e => setEnabled(e.target.checked)}/>{tr("Photos aktivieren")}</label>
        <label>{tr("Verzeichnis in Lumen Drive")}<select required={enabled} value={folder} onChange={e => setFolder(e.target.value)}>
          <option value="">{tr("Verzeichnis auswählen")}</option>
          {folder && !folders.some(f => f.id === folder) && <option value={folder} disabled>{tr("Verzeichnis nicht verfügbar")}</option>}
          {folders.map(f => <option key={f.id} value={f.id}>{photoFolderPath(f, folders)}</option>)}
        </select></label>
        {!folders.length && <p>{tr("Erstelle zuerst einen Ordner in Lumen Drive.")}</p>}
        <p>{tr("Ein Wechsel verschiebt oder löscht keine Dateien. Alben und Bearbeitungen bleiben erhalten. Der gesperrte Ordner bleibt separat verschlüsselt.")}</p>
        {saved.enabled && !saved.available && <p role="alert">{tr("Das bisherige Photos-Verzeichnis ist nicht verfügbar. Bitte einen gültigen Ordner auswählen.")}</p>}
        {writable && <button className="primary" disabled={busy || !dirty || (enabled && !folder)}>{tr(busy ? "Wird gespeichert …" : "Speichern")}</button>}
      </fieldset>
      {!writable && <p>{tr("Die Projektverwaltung legt das Photos-Verzeichnis fest.")}</p>}
    </form>}
    {notice && <p role="status">{notice}</p>}
    {error && <p className="error" role="alert">{error}</p>}
    {error && <button onClick={() => setReload(n => n + 1)}>{tr("Neu laden")}</button>}
  </section>;
}
