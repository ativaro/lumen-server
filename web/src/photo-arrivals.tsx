import {useEffect, useRef, useState} from "react";
import {api} from "./api";
import {uploadDrive} from "./drive-upload";
import {tr,locale} from "./i18n";
import type {Report} from "./photo-import";

const size=(n:number)=>new Intl.NumberFormat(locale(),{style:"unit",unit:"megabyte",maximumFractionDigits:1}).format(n/1000000);

export function Deliver({user,folder,album,report,locked,lock,show,error}:{
  user:string;folder:string;album:string;report:Report|null;locked:boolean;lock:(active:boolean)=>void;
  show:(report:Report)=>void;error:(message:string)=>void;
}) {
  const [files,choose]=useState<File[]>([]), [progress,tell]=useState(""), [amount,count]=useState(""), [sending,setSending]=useState(false);
  const picker=useRef<HTMLInputElement>(null),directory=useRef<HTMLInputElement>(null), current=useRef<AbortController|null>(null);
  // Every delivery that was not discarded takes more files: the first choice does not close it.
  const resume=report?.parts && !report.abandoned ? report : null;
  useEffect(()=>{directory.current?.setAttribute("webkitdirectory","");return()=>current.current?.abort();},[]);
  function select(input:HTMLInputElement){
    if(input.files?.length)choose(Array.from(input.files));
    input.value="";
    tell("");count("");error("");
  }
  async function deliver(){
    if(locked||!files.length||current.current)return;
    const controller=new AbortController(), signal=controller.signal;
    current.current=controller;
    error("");lock(true);setSending(true);
    try {
      let job=resume||await api<Report>("/photos/imports",{parts:files.length,folder_id:folder||null,album_id:album||null},undefined,signal);
      show(job);
      const base="/photos/imports/"+job.id;
      // Named before the first byte: what never arrives is then missing by name. In several requests, none too large.
      for(let at=0;at<files.length;at+=500)
        await api(base+"/files",files.slice(at,at+500).map(f=>[f.webkitRelativePath||f.name,f.size]),undefined,signal);
      const read=async()=>{
        tell(tr("Der Server prüft die Dateien …"));count("");
        await api(base+"/start",{request_id:crypto.randomUUID()},undefined,signal);
        for(;;){
          job=await api<Report>(base,undefined,undefined,signal);
          show(job);
          if(!["queued","running"].includes(job.task?.state??""))return job.task?.state==="completed";
          await new Promise(done=>setTimeout(done,1500));
        }
      };
      const refused:string[]=[];
      let unread=false;
      for(const [index,file] of files.entries()){
        let checked=false;
        const update=(done:number)=>{
          const phase=checked?tr("Platz reicht für die Übertragung."):tr("Prüfsumme und Platz werden geprüft …");
          tell(file.name+" · "+phase);count(size(done)+" / "+size(file.size));
        };
        update(0);
        try {
          await uploadDrive(file,user,job.folder_id,undefined,update,signal,undefined,undefined,
            {id:job.id,ready:()=>{checked=true;update(0);}});
          unread=true;
        } catch(e) {
          // A name the server refuses is this file's matter: the others go on.
          if((e as {status?:number}).status!==422)throw e;
          refused.push(file.name+": "+(e as Error).message);
        }
        // A ZIP is read before the next is sent, so that its room is free again. Loose files are read together at the end:
        // every reading is a task, and a person has only so many in an hour.
        if(unread&&(/\.zip$/i.test(file.name)||index===files.length-1)){
          unread=false;
          if(!await read())break;
        }
      }
      choose([]);
      if(refused.length)error(refused.join(" · "));
    } catch(e){
      if(!signal.aborted)error((e as Error).message);
    } finally {
      current.current=null;lock(false);setSending(false);tell("");count("");
    }
  }
  return <section className="photo-delivery">
    <p>{tr("Wähle alle ZIP-Dateien zusammen aus. Du brauchst sie nicht zu entpacken.")}</p>
    {resume&&!sending&&!locked&&<p>{tr(resume.missing>0?"Wähle die fehlenden Teile für diesen Import. Bereits gesendete Teile kannst du erneut auswählen.":"Weitere Dateien, die du jetzt wählst, kommen zu diesem Import.")}</p>}
    <input type="file" multiple hidden ref={picker} onChange={e=>select(e.target)}/>
    <input type="file" multiple hidden ref={directory} onChange={e=>select(e.target)}/>
    <div className="inline-actions">
      <button className="primary" disabled={locked} onClick={()=>picker.current?.click()}>{tr("Dateien wählen")}</button>
      <button className="secondary" disabled={locked} onClick={()=>directory.current?.click()}>{tr("Ordner wählen")}</button>
      {!!files.length&&!sending&&<button className="primary" disabled={locked} onClick={()=>void deliver()}>{tr(resume?"Teile nachreichen":"Jetzt importieren")}</button>}
      {sending&&<button onClick={()=>current.current?.abort()}>{tr("Übertragung anhalten")}</button>}
    </div>
    {!!files.length&&<details><summary>{files.length} {tr("Dateien")} · {size(files.reduce((n,f)=>n+f.size,0))}</summary>
      <ul>{files.map((f,i)=><li key={i}>{f.webkitRelativePath||f.name} · {size(f.size)}</li>)}</ul></details>}
    {/* Read out when the file or what happens to it changes, not at every piece. */}
    {progress&&<p><span role="status">{progress}</span>{amount&&" · "+amount}</p>}
    {sending&&<p>{tr("Lass diese Seite offen. Nach einer Unterbrechung kannst du dieselben Dateien wieder auswählen.")}</p>}
  </section>;
}

type Backup={available:boolean;storage_locations?:boolean;targets:{confirmed:boolean;last?:number;last_probe?:number;probe_failed?:boolean;failed:boolean;damaged:boolean;gaps:boolean;missing:string[];locations?:boolean}[]};
/** Is everything there, and what now? Lumen only knows the files that were chosen, and says so. */
export function Answer({report,over}:{report:Report;over:boolean}){
  const counts=report.counts, parts=report.parts??0;
  const arrived=<>{report.received} {tr("von")} {parts} {tr("gewählten Teilen angekommen")}</>;
  if(!over)return <p role="status" className="photo-answer">{tr("Der Import läuft.")} {arrived}.</p>;
  if(report.abandoned)return <p role="status" className="photo-answer">{tr("Import abgebrochen.")} {arrived}.</p>;
  const gaps=report.gaps??[], unsent=report.unsent??[], waiting=report.unsent_count??0;
  const short=report.missing>0||gaps.length>0||!!report.damaged||!!report.part_errors?.length||!!report.orphans||!!report.nested||waiting>0
    ||!!counts&&(counts.not_imported>0||counts.open>0||counts.incomplete>0);
  const done=report.task?.state==="completed"&&!report.resumable;
  return <>
    <p role="status" className="photo-answer">{done&&<>{tr("Abgeschlossen.")} </>}{tr(short?"Noch nicht alles ist in Lumen."
      :!done?"Der Import ist noch nicht abgeschlossen."
      :counts?.total?"Alle erkannten Fotos und Videos aus den gewählten Teilen sind in Lumen."
      :"In den gewählten Teilen waren keine Fotos oder Videos.")}</p>
    <ul>
      <li>{arrived}</li>
      {(report.missing>0||waiting>0)&&<li>{tr("Fehlende Teile")}: {Math.max(report.missing,waiting)}{!!unsent.length&&<> · {unsent.join(", ")}</>}{waiting>unsent.length&&<> {tr("und")} {waiting-unsent.length} {tr("weitere")}</>}</li>}
      {!!gaps.length&&<li>{tr("Nach den Dateinamen fehlt")}: {gaps.join(", ")}</li>}
      {!!report.damaged_names?.length&&<li>{tr("Beschädigt")}: {report.damaged_names.join(", ")}. {tr("Lade diesen Teil beim Anbieter noch einmal herunter und wähle ihn hier.")}</li>}
      {!!report.nested&&<li>{tr("Nicht geöffnete ZIP-Dateien darin")}: {report.nested}</li>}
      {report.part_errors?.map((part,i)=><li key={i}>{part.name} · {tr(part.error)}</li>)}
      {!!counts?.incomplete&&<li>{tr("Möglicherweise unvollständig")}: {counts.incomplete}</li>}
      {!!report.orphans&&<li>{tr("Begleitdateien ohne passendes Bild")}: {report.orphans}</li>}
    </ul>
    <p>{(report.missing>0||waiting>0||gaps.length>0)&&<>{tr("Wähle die fehlenden Teile über „Dateien wählen“.")} </>}{tr("Lumen kennt nur die Dateien, die du gewählt hast. Vergleiche sie mit der Download-Liste deines Anbieters.")}</p>
  </>;
}

export function BackupNotice({admin,report}:{admin:boolean;report:Report}){
  const [backup,setBackup]=useState<Backup|null>(null);
  useEffect(()=>{
    if(!admin)return;
    const c=new AbortController();
    api<Backup>("/server-backup",undefined,undefined,c.signal).then(s=>{if(!c.signal.aborted)setBackup(s);}).catch(()=>setBackup(null));
    return ()=>c.abort();
  },[admin,report.task?.state,report.id]);
  const last=backup?.available&&backup.targets.filter(t=>t.confirmed).sort((a,b)=>(b.last??0)-(a.last??0))[0];
  function when(value?:number){
    return value?new Date(value*1000).toLocaleString(locale()):tr("Noch nicht erfolgt");
  }
  return <aside>
    <p>{tr("Behalte deinen Export. „Nur Einträge mit Hinweisen“ weiter unten zeigt die offenen Punkte. Öffne einige Originale. Prüfe vor dem Löschen, ob du deine Fotos aus einer zweiten Kopie zurückholen kannst.")}</p>
    <p>{tr("Serversicherung")} · {tr(!admin?"Frag die Serververwaltung, ob deine Fotos gesichert sind.":last?"Eingerichtet":"Sicherung nicht bestätigt")}</p>
    {last&&<>
      <p>{tr("Letzte Sicherung")} · {when(last.last)}</p>
      <p>{tr("Letzte Rückspielprobe")} · {when(last.last_probe)}
        {last.last_probe&&!last.probe_failed&&" · "+tr("Bestanden")}</p>
      {last.probe_failed&&<p>{tr("Die Rückspielprobe ist fehlgeschlagen. Prüfe den freien Platz auf dem Server.")}</p>}
      {(last.gaps||last.damaged||last.failed||last.missing?.length>0)&&<p>{tr("In der Sicherung fehlt etwas oder ist beschädigt. Was fehlt, sichere zusätzlich.")}</p>}
      {backup?.storage_locations&&!last.locations&&<p>{tr("Die Dateien aus Speicherorten fehlen, solange „Dateien aus Speicherorten mitsichern“ aus ist.")}</p>}
      <p>{tr("Vollständigkeit nach dem Import und Wiederherstellung prüfen.")}</p>
    </>}
    {admin&&<a href="/?app=settings&section=server-backup">{tr("Zur Serversicherung")}</a>}
  </aside>;
}
