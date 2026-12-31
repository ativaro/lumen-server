import {Deliver,BackupNotice,Answer} from "./photo-arrivals";
import { useEffect, useRef, useState } from "react";
import { api, states, type Task } from "./api";
import { locale, tr, storageName } from "./i18n";

import { inPhotoLibrary, photoFolderPath, type PhotoLibraries, type PhotoFolder } from "./photo-settings";

type Choice = {id:string; title?:string; name?:string};
type Item = {part_name?:string;target_name?:string;camera?:string;export?:string;position:number; path:string; size:number; state:string; error:string; file_id:string|null; sha256:string|null; notice?:string};
type Counts={imported:number;duplicate:number;not_imported:number;open:number;total:number;incomplete:number;other:number;other_unused:number};
type History={id:string;source_path:string;created:string;parts?:number;open?:boolean};
export type Report = {parts?:number;received:number;missing:number;unreadable:number;damaged?:number;gaps?:string[];unsent?:string[];unsent_count?:number;orphans?:number;nested?:number;damaged_names?:string[];resumable?:boolean;finishable?:boolean;discardable?:boolean;part_errors?:{name:string;error:string}[];abandoned?:boolean;counts?:Counts;complete:boolean;can_write:boolean;id:string; source_path:string; storage_name:string; folder_id:string|null; album_id:string|null; created:string; previews_pending:number; summary:{state:string;count:number;bytes:number}[]; items:Item[]; next_cursor:number|null; task:{id:string;state:string;error:string|null}|null};
const labels:Record<string,string>={pending:"Bereit", imported:"Übernommen", duplicate:"Bereits vorhanden", skipped:"Übersprungen", failed:"Fehlgeschlagen"};
import {bytes} from "./chat-links";

export default function PhotoImport({user,admin,canCreate,openTask,changed}:{user:string;admin:boolean;canCreate:boolean;openTask:(task:Task)=>void;changed:()=>void}) {
  const [sources,setSources]=useState<Choice[]>([]),[folders,setFolders]=useState<PhotoFolder[]>([]),[albums,setAlbums]=useState<Choice[]>([]);
  const [source,setSource]=useState(""),[path,setPath]=useState(""),[recursive,setRecursive]=useState(true),[folder,setFolder]=useState(""),[album,setAlbum]=useState("");
  const [history,setHistory]=useState<History[]>([]),[report,setReport]=useState<Report|null>(null),[selected,setSelected]=useState(""),[after,setAfter]=useState(-1);
  const [error,setError]=useState(""),[busy,setBusy]=useState(false),[revision,setRevision]=useState(0);
  const [problems,filter]=useState(false),[pages,remember]=useState<number[]>([]),[more,canLoad]=useState(false);
  const looked=useRef(false);
  const query=(id:string)=>"/photos/imports/"+id+"?after="+after+"&problems="+problems;
  function reset(){setAfter(-1);remember([]);}
  function show(r:Report){
    reset();filter(false);setSelected(r.id);setReport(r);
    if(!r.task||r.task.state==="completed")setRevision(n=>n+1);
  }
  async function start(early=false){
    if(!report)return;
    await api("/photos/imports/"+report.id+"/start",{request_id:crypto.randomUUID(),finish_partial:early});
    setReport(await api<Report>(query(report.id)));
  }
  const writable=canCreate || folders.some(f=>f.can_write), running=!!report?.task&&["queued","running"].includes(report.task.state);
  function optional<T>(request: Promise<T>, empty: T): Promise<T> {
    return request.catch(e => { if (e.status === 403) return empty; throw e; });
  }
  useEffect(()=>{const c=new AbortController();Promise.all([
    optional(api<Choice[]>(`/sources`,undefined,undefined,c.signal),[]),optional(api<PhotoFolder[]>(`/file-folders`,undefined,undefined,c.signal),[]),api<{items:Choice[]}>(`/photos/albums`,undefined,undefined,c.signal),optional(api<typeof history>(`/photos/imports`,undefined,undefined,c.signal),[]),
    api<PhotoLibraries>(`/photos/settings`,undefined,undefined,c.signal),
  ]).then(([s,f,a,h,l])=>{if(!c.signal.aborted){setSources(s);setFolders(f.filter(d=>d.can_write && l.libraries.some(lib=>inPhotoLibrary(d.id,f,lib))));setAlbums(a.items);setHistory(h);canLoad(h.length===50);
    // On opening, an interrupted delivery comes back by itself; a new import is still one choice away.
    if(!looked.current){looked.current=true;const open=h.find(x=>x.open);if(open)setSelected(chosen=>chosen||open.id);}}}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[revision]);
  useEffect(()=>{if(!selected||busy)return;const c=new AbortController();api<Report>(query(selected),undefined,undefined,c.signal).then(r=>{if(!c.signal.aborted)setReport(r);}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[selected,after,problems,busy]);
  useEffect(()=>{if(!running||!selected||busy)return;let alive=true;const timer=setInterval(()=>{api<Report>(query(selected)).then(r=>{if(alive){setReport(r);if(!["queued","running"].includes(r.task?.state??""))changed();}}).catch(e=>{if(alive)setError(e.message);});},2000);return()=>{alive=false;clearInterval(timer);};},[running,selected,after,problems,busy]);
  async function action(run:()=>Promise<void>){if(busy)return;setBusy(true);setError("");try{await run();}catch(e){setError((e as Error).message);}finally{setBusy(false);}}
  const adding=!!report?.parts&&!report.abandoned;
  return <section className="photo-import">
    {writable&&<fieldset className="photo-import-target" disabled={busy||running||adding}>
      <legend>{tr("Ziel")}</legend>
        <label>{tr("Zielordner in Lumen Drive")}<select value={adding ? report!.folder_id??"" : folder} onChange={e=>setFolder(e.target.value)}><option value="">{tr("Photos-Verzeichnis")}</option>{folders.map(f=><option key={f.id} value={f.id}>{photoFolderPath(f,folders)}</option>)}</select></label>
        <label>{tr("Zu Album hinzufügen")}<select value={adding ? report!.album_id??"" : album} onChange={e=>setAlbum(e.target.value)}><option value="">{tr("Kein Album")}</option>{albums.map(a=><option key={a.id} value={a.id}>{a.title}</option>)}</select></label>
    </fieldset>}
    {writable&&<Deliver user={user} folder={folder} album={album} report={report} locked={busy||running} lock={setBusy} show={show} error={setError}/>}
    {writable&&sources.length>0&&<details><summary>{tr("Serverordner")}</summary>
    <p>{tr("Kopiere Bilder aus einem freigegebenen Ordner oder NAS in Photos. Die Quelle bleibt unverändert.")}</p>
    <form onSubmit={e=>{e.preventDefault();void action(async()=>{const r=await api<Report>("/photos/imports",{source_id:source,path,recursive,folder_id:folder||null,album_id:album||null});show(r);});}}>
      <fieldset disabled={busy}><legend>{tr("Importvorschau erstellen")}</legend>
        <label>{tr("Dateiquelle")}<select required value={source} onChange={e=>setSource(e.target.value)}><option value="">{tr("Quelle auswählen")}</option>{sources.map(s=><option key={s.id} value={s.id}>{s.title}</option>)}</select></label>
        {!sources.length&&<p>{tr("Noch keine Quelle freigegeben. Die Serververwaltung kann einen Ordner oder NAS unter Lumen Drive verbinden.")}</p>}
        <label>{tr("Unterordner (optional)")}<input value={path} maxLength={2048} onChange={e=>setPath(e.target.value)} placeholder={tr("Relativer Pfad in der Quelle")}/></label>
        <label className="photo-import-check"><input type="checkbox" checked={recursive} onChange={e=>setRecursive(e.target.checked)}/>{tr("Unterordner einschließen")}</label>
        <p>{tr("Gleiche Dateien werden anhand ihres Inhalts erkannt. Namenskonflikte werden gemeldet. Photos unterstützt auch moderne Bildformate, Kamera-RAW und Videos; Fehler erscheinen je Datei im Bericht.")}</p>
        <button disabled={!source||busy} type="submit">{tr("Vorschau erstellen")}</button>
      </fieldset>
    </form></details>}
    {!!history.length&&<label>{tr("Importverlauf")}<select disabled={busy} value={selected} onChange={e=>{reset();filter(false);setSelected(e.target.value);setReport(null);setError("");}}><option value="">{tr("Neuer Import")}</option>{history.map(h=><option key={h.id} value={h.id}>{new Date(h.created).toLocaleString(locale())} · {h.parts?tr("Dateien"):h.source_path||tr("Hauptordner")}</option>)}</select></label>}
    {more&&<button disabled={busy} onClick={()=>void action(async()=>{
      const older=await api<History[]>("/photos/imports?before="+history.at(-1)!.id);
      setHistory([...history,...older]);canLoad(older.length===50);
    })}>{tr("Ältere Importe laden")}</button>}
    {error&&<p role="alert" className="error">{error}</p>}
    {report&&<section className="photo-receipt" aria-label={tr("Importbericht")}>
      <h3>{tr("Importbericht")}</h3>
      {report.parts&&<>
        <Answer report={report} over={!busy&&!running}/>
        {report.counts&&<>
          <dl className="photo-import-summary">
            <div><dt>{tr("Übernommen")}</dt><dd>{report.counts.imported}</dd></div>
            <div><dt>{tr("Bereits vorhanden")}</dt><dd>{report.counts.duplicate}</dd></div>
            <div><dt>{tr("Nicht übernommen")}</dt><dd>{report.counts.not_imported}</dd></div>
            {report.counts.open>0&&<div><dt>{tr("Offen")}</dt><dd>{report.counts.open}</dd></div>}
          </dl>
          {report.counts.other>0&&<p><small>{tr("Andere Dateien")}: {report.counts.other} · {tr("nicht verwendet")}: {report.counts.other_unused}. {tr("Von Begleitdateien werden die Angaben übernommen, die JSON-Dateien selbst nicht gesichert.")}</small></p>}
        </>}
      </>}
      {!report.parts&&<dl className="photo-import-summary">{report.summary.map(s=><div key={s.state}><dt>{tr(labels[s.state])}</dt><dd>{s.count} · {bytes(s.bytes)}</dd></div>)}</dl>}
      {report.previews_pending>0&&<p>{report.previews_pending} {tr("Vorschauen noch offen")}</p>}
      {report.task&&(!report.parts||report.task.state!=="completed")&&<p role="status">{tr("Auftrag")}: {tr(states[report.task.state]??report.task.state)} {tr(report.task.error??"")}</p>}
      <div className="inline-actions">
        {report.can_write&&!report.abandoned&&!running&&<>
          {report.finishable&&!busy&&<button className="secondary" disabled={busy} onClick={()=>void action(()=>start(true))}>{tr("Mit angekommenen Teilen abschließen")}</button>}
          {(report.parts ? report.resumable : report.previews_pending>0||report.summary.some(s=>["pending","failed"].includes(s.state)&&s.count>0))&&<button className="primary" disabled={busy} onClick={()=>void action(()=>start())}>{tr(report.task||report.parts?"Import fortsetzen":"Jetzt importieren")}</button>}
          {report.discardable&&<button className="secondary" disabled={busy} onClick={()=>void action(async()=>{
            if(!confirm(tr("Vorgemerkte Dateien verwerfen? Bereits übernommene Fotos bleiben erhalten.")))return;
            await api("/photos/imports/"+report.id,undefined,"DELETE");show(await api<Report>(query(report.id)));
          })}>{tr("Vormerkungen verwerfen")}</button>}
        </>}
      {report.can_write&&running&&<button className="secondary" disabled={busy} onClick={()=>void action(async()=>{await api(`/tasks/${report.task!.id}/cancel`,{});setReport(await api<Report>(`/photos/imports/${report.id}`));changed();})}>{tr("Import stoppen")}</button>}
      {report.task&&<button className="secondary" onClick={()=>void action(async()=>openTask(await api<Task>(`/tasks/${report.task!.id}`)))}>{tr("Auftrag öffnen")}</button>}</div>
      {report.parts&&<><BackupNotice report={report} admin={admin}/><p><small>{tr("Speicherziel")}: {storageName(report.storage_name)} · {new Date(report.created).toLocaleString(locale())}</small></p></>}
      {!report.parts&&<p>{tr("Speicherziel")}: {storageName(report.storage_name)} · {new Date(report.created).toLocaleString(locale())}</p>}
      {!report.parts&&<p>{tr("Nach einem Abbruch bleiben übernommene Bilder erhalten. Fortsetzen prüft nur offene oder fehlgeschlagene Dateien erneut.")}</p>}
      <label className="photo-import-check"><input type="checkbox" disabled={busy} checked={problems} onChange={e=>{filter(e.target.checked);reset();}}/>{tr("Nur Einträge mit Hinweisen")}</label>
      <ul className="photo-import-items">{report.items.map(item=><li key={item.position}>{item.part_name&&<small>{item.part_name}</small>}<strong>{item.path}</strong>{item.target_name&&<span>→ {item.target_name}</span>}<span>{bytes(item.size)} · {tr(item.state==="pending"&&(item.error||item.notice)?"Offen":labels[item.state])}</span>{(item.error||item.notice)&&<span>{[item.error??"",...item.notice?.split(/(?<=\.) /)??[]].filter(Boolean).map(tr).join(" ")}</span>}{item.camera&&<span>{tr("Kamera")} · {item.camera} · {tr("Export")} · {item.export}</span>}{item.sha256&&<details><summary>{tr("Prüfsumme")}</summary><code>{item.sha256}</code></details>}</li>)}</ul>
      {after>=0&&<button disabled={busy} onClick={()=>{setAfter(pages.at(-1)??-1);remember(pages.slice(0,-1));}}>{tr("Vorherige Dateien")}</button>}{report.next_cursor!==null&&<button disabled={busy} onClick={()=>{remember([...pages,after]);setAfter(report.next_cursor!);}}>{tr("Weitere Dateien laden")}</button>}
    </section>}
  </section>;
}
