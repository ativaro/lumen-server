import { useEffect, useRef, useState } from "react";
import { Camera, Paperclip, X } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import type { Photo } from "./photos";
import type { Item, Overview } from "./projects";
import "./photo-material.css";

export type PhotoRef = { id: string; kind: "photo"; revision: number; mode: "reference"; title: string };
const reference = (photo: Photo): PhotoRef => ({ id: photo.id, kind: "photo", revision: photo.version, mode: "reference", title: photo.name });
const explanation = "Das Foto bleibt in Lumen Drive. Angeheftet wird diese Dateiversion; das Bild wird nicht an ein KI-Modell gesendet.";

export function PhotoMaterial({ value, open }: { value: PhotoRef; open: (id: string) => void }) {
  const [photo, setPhoto] = useState<Photo | null>(null);
  const [failed, setFailed] = useState(false), [previewFailed, setPreviewFailed] = useState(false);
  useEffect(() => {
    const controller = new AbortController(); setPhoto(null); setFailed(false); setPreviewFailed(false);
    api<Photo>(`/photos/${value.id}`, undefined, undefined, controller.signal)
      .then(row => { if (!controller.signal.aborted) { setPhoto(row); setFailed(row.version !== value.revision || row.trashed); } })
      .catch(() => { if (!controller.signal.aborted) setFailed(true); });
    return () => controller.abort();
  }, [value.id, value.revision]);
  return <button type="button" className="photo-material-link" onClick={() => open(value.id)} disabled={failed}>
    {photo?.ready && !failed && !previewFailed ? <img src={`/api/photos/${value.id}/thumbnail`} alt="" onError={() => setPreviewFailed(true)} /> : <Camera size={24} />}
    <span><strong>{value.title}</strong><small>v{value.revision} · {tr("Foto ohne KI-Freigabe")}</small><small>{tr(failed ? "Diese Fotoversion ist nicht verfügbar" : "In Lumen Fotos öffnen")}</small></span>
  </button>;
}

export function PhotoPicker({ workspace, disabled, add }: { workspace: string; disabled: boolean; add: (ref: PhotoRef) => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [opened, setOpened] = useState(false), [query, setQuery] = useState("");
  const [rows, setRows] = useState<Photo[]>([]), [next, setNext] = useState<string | null>(null);
  const [selected, setSelected] = useState<Photo | null>(null), [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const request = useRef<AbortController | null>(null);
  async function load(after?: string) {
    request.current?.abort(); const controller = new AbortController(); request.current = controller;
    setBusy(true); setError("");
    if (!after) { setRows([]); setSelected(null); setNext(null); }
    try {
      const result = await api<{ items: Photo[]; next_cursor: string | null }>(`/photos?workspace=${workspace}&q=${encodeURIComponent(query)}${after ? "&after=" + after : ""}`, undefined, undefined, controller.signal);
      if (!controller.signal.aborted) { setRows(old => after ? [...old, ...result.items] : result.items); setNext(result.next_cursor); }
    } catch (e) { if (!controller.signal.aborted) setError((e as Error).message); }
    finally { if (!controller.signal.aborted) setBusy(false); }
  }
  useEffect(() => { if (opened) { const timer = setTimeout(() => void load(), 200); return () => { clearTimeout(timer); request.current?.abort(); }; } }, [opened, query, workspace]);
  return <>
    <button type="button" className="secondary" disabled={disabled} onClick={() => { setQuery(""); setOpened(true); dialog.current?.showModal(); }}><Camera size={18}/>{tr("Fotos hinzufügen")}</button>
    <dialog ref={dialog} className="photo-material-dialog" aria-label={tr("Lumen Fotos · Projektmaterial")} onClose={() => setOpened(false)}>
      <header><h2>{tr("Lumen Fotos · Projektmaterial")}</h2><button type="button" aria-label={tr("Schließen")} onClick={() => dialog.current?.close()}><X/></button></header>
      <p>{tr(explanation)}</p>
      <label>{tr("Nach Dateiname suchen")}<input type="search" value={query} onChange={e => { request.current?.abort(); setRows([]); setNext(null); setSelected(null); setQuery(e.target.value); }}/></label>
      {error && <p role="alert" className="error">{error}</p>}
      <div className="photo-material-grid">{rows.map(photo => <button type="button" key={photo.id} aria-pressed={selected?.id === photo.id} onClick={() => setSelected(photo)}>
        {photo.ready ? <img src={`/api/photos/${photo.id}/thumbnail`} alt="" loading="lazy"/> : <Camera size={32}/>}
        <span>{photo.name}</span><small>v{photo.version}</small>
      </button>)}</div>
      {busy ? <p role="status">{tr("Wird geladen …")}</p> : !rows.length && <p>{tr("Keine Fotos gefunden")}</p>}
      {next && <button type="button" disabled={busy} onClick={() => load(next)}>{tr("Mehr laden")}</button>}
      <button type="button" className="primary" disabled={!selected || busy || disabled} onClick={() => { if (selected) { add(reference(selected)); dialog.current?.close(); } }}>{tr("Foto als Material anheften")}</button>
    </dialog>
  </>;
}

export function AttachPhoto({ photo, workspace, openProject }: { photo: Photo; workspace: string; openProject: (id: string) => void }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [data, setData] = useState<Overview | null>(null), [target, setTarget] = useState("");
  const [busy, setBusy] = useState(false), [error, setError] = useState(""), [saved, setSaved] = useState(false);
  async function load() {
    setBusy(true); setError(""); setData(null); setSaved(false);
    try { const result = await api<Overview>(`/projects/${workspace}`); setData(result); setTarget(result.project.id); }
    catch (e) { setError((e as Error).message); }
    finally { setBusy(false); }
  }
  const items = data ? [data.project, ...data.items] : [];
  const available = (item: Item) => !item.archived && !data?.project.archived && !items.find(parent => parent.id === item.parent_id)?.archived && ["open", "completed", "failed", "cancelled", "interrupted"].includes(item.state || "open");
  const item = items.find(row => row.id === target);
  return <>
    <button type="button" onClick={() => { dialog.current?.showModal(); void load(); }}><Paperclip size={17}/>{tr("In Projekt anheften")}</button>
    <dialog ref={dialog} className="photo-material-dialog" aria-label={tr("Lumen Projekte · Foto anheften")} onCancel={e => { if (busy) e.preventDefault(); }}>
      <header><h2>{tr("Lumen Projekte · Foto anheften")}</h2><button type="button" disabled={busy} aria-label={tr("Schließen")} onClick={() => dialog.current?.close()}><X/></button></header>
      <p><strong>{photo.name}</strong> · v{photo.version}</p><p>{tr(explanation)}</p>
      <p className="muted">{tr("Ziele im selben Arbeitsraum. Es werden keine neuen Freigaben erstellt.")}</p>
      {error && <p role="alert" className="error">{error}</p>}
      {saved ? <><p role="status">{tr("Foto im Projekt angeheftet")}</p><button type="button" className="primary" onClick={() => openProject(target)}>{tr("Material in Lumen Projekte öffnen")}</button></> : <>
        <label>{tr("Projekt, Vorhaben oder Aufgabe")}<select disabled={busy} value={target} onChange={e => setTarget(e.target.value)}>{items.filter(available).map(row => <option key={row.id} value={row.id}>{row.kind === "project" ? row.title : `${items.find(parent => parent.id === row.parent_id)?.title} / ${row.title}`}</option>)}</select></label>
        {!busy && data && !items.some(available) && <p>{tr("Keine bearbeitbaren Projekteinträge vorhanden")}</p>}
        <button type="button" className="primary" disabled={busy || !item || !available(item)} onClick={async () => {
          if (!item) return; setBusy(true); setError("");
          try { await api(`/projects/${workspace}/items/${item.id}`, { ...item, attachments: [...item.attachments.filter(ref => ref.kind !== "photo" || ref.id !== photo.id), reference(photo)] }, "PUT"); setSaved(true); }
          catch (e) { setError((e as Error).message); }
          finally { setBusy(false); }
        }}>{tr(busy ? "Wird geladen …" : "Foto als Material anheften")}</button>
        {error && <button type="button" disabled={busy} onClick={load}>{tr("Aktuelle Fassung laden")}</button>}
      </>}
    </dialog>
  </>;
}
