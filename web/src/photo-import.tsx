import { useEffect, useState } from "react";
import { api, states, type Task } from "./api";
import { locale, tr, storageName } from "./i18n";

import { inPhotoLibrary, photoFolderPath, type PhotoLibraries, type PhotoFolder } from "./photo-settings";

type Choice = {id:string; title?:string; name?:string};
type Item = {position:number; path:string; size:number; mime:string; state:string; error:string; file_id:string|null; sha256:string|null};
type Report = {can_write:boolean;id:string; source_path:string; storage_name:string; folder_id:string|null; album_id:string|null; created:string; previews_pending:number; summary:{state:string;count:number;bytes:number}[]; items:Item[]; next_cursor:number|null; task:{id:string;state:string;error:string|null}|null};
const labels:Record<string,string>={pending:"Bereit", imported:"Übernommen", duplicate:"Bereits vorhanden", skipped:"Übersprungen", failed:"Fehlgeschlagen"};
const bytes=(value:number)=>new Intl.NumberFormat(locale(),{maximumFractionDigits:1}).format(value/1024**2)+" MiB";

export default function PhotoImport({canCreate,openTask,changed}:{canCreate:boolean;openTask:(task:Task)=>void;changed:()=>void}) {
  const [sources,setSources]=useState<Choice[]>([]),[folders,setFolders]=useState<PhotoFolder[]>([]),[albums,setAlbums]=useState<Choice[]>([]);
  const [library,setLibrary]=useState<PhotoLibraries|null>(null);
  const [accept,setAccept]=useState(".jpg,.jpeg,.png");
  const [source,setSource]=useState(""),[path,setPath]=useState(""),[recursive,setRecursive]=useState(true),[folder,setFolder]=useState(""),[album,setAlbum]=useState("");
  const [history,setHistory]=useState<{id:string;source_path:string;created:string}[]>([]),[report,setReport]=useState<Report|null>(null),[selected,setSelected]=useState(""),[after,setAfter]=useState(-1);
  const [error,setError]=useState(""),[busy,setBusy]=useState(false),[revision,setRevision]=useState(0);
  const writable=canCreate || folders.some(f=>f.can_write), running=!!report?.task&&["queued","running"].includes(report.task.state);
  function optional<T>(request: Promise<T>, empty: T): Promise<T> {
    return request.catch(e => { if (e.status === 403) return empty; throw e; });
  }
  useEffect(()=>{const c=new AbortController();Promise.all([
    optional(api<Choice[]>(`/sources`,undefined,undefined,c.signal),[]),optional(api<PhotoFolder[]>(`/file-folders`,undefined,undefined,c.signal),[]),api<{items:Choice[]}>(`/photos/albums`,undefined,undefined,c.signal),api<typeof history>(`/photos/imports`,undefined,undefined,c.signal),
    api<PhotoLibraries>(`/photos/settings`,undefined,undefined,c.signal),api<{accept:string}>(`/photos/formats`,undefined,undefined,c.signal),
  ]).then(([s,f,a,h,l,formats])=>{if(!c.signal.aborted){setSources(s);setFolders(f.filter(d=>d.can_write && l.libraries.some(lib=>inPhotoLibrary(d.id,f,lib))));setLibrary(l);setAlbums(a.items);setHistory(h);setAccept(formats.accept);}}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[revision]);
  useEffect(()=>{setReport(null);if(!selected)return;const c=new AbortController();api<Report>(`/photos/imports/${selected}?after=${after}`,undefined,undefined,c.signal).then(r=>{if(!c.signal.aborted)setReport(r);}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[selected,after]);
  useEffect(()=>{if(!running||!selected)return;let alive=true;const timer=setInterval(()=>{api<Report>(`/photos/imports/${selected}?after=${after}`).then(r=>{if(alive){setReport(r);if(!["queued","running"].includes(r.task?.state??""))changed();}}).catch(e=>{if(alive)setError(e.message);});},2000);return()=>{alive=false;clearInterval(timer);};},[running,selected,after]);
  async function action(run:()=>Promise<void>){if(busy)return;setBusy(true);setError("");try{await run();}catch(e){setError((e as Error).message);}finally{setBusy(false);}}
  return <section className="photo-import">
    {writable && <label>{tr("Fotos und Videos hochladen")}<input type="file" accept={accept} multiple disabled={busy || !library?.available} onChange={e=>{
      const files=Array.from(e.target.files??[]);e.target.value="";
      void action(async()=>{for(const file of files){const body=new FormData();body.set("file",file);body.set("photos","true");if(folder)body.set("folder",folder);await api("/files",body);}changed();});
    }}/></label>}
    <p>{tr("Kopiere Bilder aus einem freigegebenen Ordner oder NAS in Photos. Die Quelle bleibt unverändert.")}</p>
    {writable&&sources.length>0&&<form onSubmit={e=>{e.preventDefault();void action(async()=>{const r=await api<Report>("/photos/imports",{source_id:source,path,recursive,folder_id:folder||null,album_id:album||null});setAfter(-1);setSelected(r.id);setReport(r);setRevision(n=>n+1);});}}>
      <fieldset disabled={busy}><legend>{tr("Importvorschau erstellen")}</legend>
        <label>{tr("Dateiquelle")}<select required value={source} onChange={e=>setSource(e.target.value)}><option value="">{tr("Quelle auswählen")}</option>{sources.map(s=><option key={s.id} value={s.id}>{s.title}</option>)}</select></label>
        {!sources.length&&<p>{tr("Noch keine Quelle freigegeben. Die Serververwaltung kann einen Ordner oder NAS unter Lumen Drive verbinden.")}</p>}
        <label>{tr("Unterordner (optional)")}<input value={path} maxLength={2048} onChange={e=>setPath(e.target.value)} placeholder={tr("Relativer Pfad in der Quelle")}/></label>
        <label className="photo-import-check"><input type="checkbox" checked={recursive} onChange={e=>setRecursive(e.target.checked)}/>{tr("Unterordner einschließen")}</label>
        <label>{tr("Zielordner in Lumen Drive")}<select value={folder} onChange={e=>setFolder(e.target.value)}><option value="">{tr("Photos-Verzeichnis")}</option>{folders.map(f=><option key={f.id} value={f.id}>{photoFolderPath(f,folders)}</option>)}</select></label>
        <label>{tr("Zu Album hinzufügen")}<select value={album} onChange={e=>setAlbum(e.target.value)}><option value="">{tr("Kein Album")}</option>{albums.map(a=><option key={a.id} value={a.id}>{a.title}</option>)}</select></label>
        <p>{tr("Gleiche Dateien werden anhand ihres Inhalts erkannt. Namenskonflikte werden gemeldet. Photos unterstützt auch moderne Bildformate, Kamera-RAW und Videos; Fehler erscheinen je Datei im Bericht.")}</p>
        <button disabled={!source||busy} type="submit">{tr("Vorschau erstellen")}</button>
      </fieldset>
    </form>}
    {!!history.length&&<label>{tr("Letzte 50 Importberichte")}<select value={selected} onChange={e=>{setAfter(-1);setSelected(e.target.value);setError("");}}><option value="">{tr("Import auswählen")}</option>{history.map(h=><option key={h.id} value={h.id}>{new Date(h.created).toLocaleString(locale())} · {h.source_path||tr("Hauptordner")}</option>)}</select></label>}
    {error&&<p role="alert" className="error">{error}</p>}
    {report&&<section aria-label={tr("Importbericht")}>
      <h3>{tr("Importbericht")}</h3><p>{tr("Speicherziel")}: {storageName(report.storage_name)} · {new Date(report.created).toLocaleString(locale())}</p>
      <dl className="photo-import-summary">{report.summary.map(s=><div key={s.state}><dt>{tr(labels[s.state])}</dt><dd>{s.count} · {bytes(s.bytes)}</dd></div>)}</dl>
      {report.previews_pending>0&&<p>{report.previews_pending} {tr("Vorschauen noch offen")}</p>}
      {report.task&&<p role="status">{tr("Auftrag")}: {tr(states[report.task.state]??report.task.state)} {tr(report.task.error??"")}</p>}
      <div className="inline-actions">{report.can_write&&!running&&(report.previews_pending>0||report.summary.some(s=>["pending","failed"].includes(s.state)&&s.count>0))&&<button disabled={busy} onClick={()=>void action(async()=>{await api<Task>(`/photos/imports/${report.id}/start`,{request_id:crypto.randomUUID()});setReport(await api<Report>(`/photos/imports/${report.id}`));})}>{tr(report.task?"Import fortsetzen":"Jetzt importieren")}</button>}
      {report.can_write&&running&&<button disabled={busy} onClick={()=>void action(async()=>{await api(`/tasks/${report.task!.id}/cancel`,{});setReport(await api<Report>(`/photos/imports/${report.id}`));changed();})}>{tr("Import stoppen")}</button>}
      {report.task&&<button onClick={()=>void action(async()=>openTask(await api<Task>(`/tasks/${report.task!.id}`)))}>{tr("Auftrag öffnen")}</button>}</div>
      <p>{tr("Nach einem Abbruch bleiben übernommene Bilder erhalten. Fortsetzen prüft nur offene oder fehlgeschlagene Dateien erneut.")}</p>
      <ul className="photo-import-items">{report.items.map(item=><li key={item.position}><strong>{item.path}</strong><span>{bytes(item.size)} · {tr(labels[item.state])} {item.mime}</span>{item.error&&<span>{tr(item.error)}</span>}{item.sha256&&<details><summary>{tr("Prüfsumme")}</summary><code>{item.sha256}</code></details>}</li>)}</ul>
      {after>=0&&<button disabled={busy} onClick={()=>setAfter(Math.max(-1,after-100))}>{tr("Vorherige Dateien")}</button>}{report.next_cursor!==null&&<button disabled={busy} onClick={()=>setAfter(report.next_cursor!)}>{tr("Weitere Dateien laden")}</button>}
    </section>}
  </section>;
}
