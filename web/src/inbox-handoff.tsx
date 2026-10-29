import { useEffect, useRef, useState } from "react";
import { ArrowLeft, ArrowUpRight } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";

export type InboxHandoffTarget = "note" | "project" | "project_task" | "conversation";
type Project = {id:string;title:string;revision:number};
export function InboxHandoff({ message, target, analysis, close }: {message:string;target:InboxHandoffTarget;analysis?:string;close:()=>void}) {
  const dialog=useRef<HTMLDialogElement>(null),intent=useRef(crypto.randomUUID()),pending=useRef(false);
  const [projects,setProjects]=useState<Project[]>([]),[project,setProject]=useState("");
  const [busy,setBusy]=useState(false),[error,setError]=useState(""),[result,setResult]=useState<{url:string;mode:string}|null>(null);
  useEffect(()=>{dialog.current?.showModal();return()=>dialog.current?.close();},[]);
  useEffect(()=>{
    if(target!=="project"&&target!=="project_task")return;
    const c=new AbortController();
    void api<Project[]>("/inbox/projects",undefined,undefined,c.signal).then(rows=>{if(!c.signal.aborted){setProjects(rows);setProject(rows[0]?.id||"");}}).catch(e=>{if(!c.signal.aborted)setError(e.message);});
    return()=>c.abort();
  },[target]);
  const names={note:"In Notes speichern",project:"Zum Projekt hinzufügen",project_task:"Projektaufgabe erstellen",conversation:"Mit Lumen besprechen"};
  return <dialog className="li-handoff" ref={dialog} onCancel={e=>{if(busy)e.preventDefault();else close();}} onClose={close} aria-labelledby="li-handoff-title">
    <button disabled={busy} onClick={close}><ArrowLeft size={16}/>{tr("Zur Nachricht")}</button><h2 id="li-handoff-title">{tr(names[target])}</h2>
    {result?<><p className="li-notice">{tr(result.mode==="link"?"Der Link zur Mail ist im Projekt abgelegt.":"Die Kopie ist gespeichert. Der Rückweg zur Originalmail bleibt erhalten.")}</p><a className="button primary" href={result.url} target="_blank" rel="noopener noreferrer">{tr("Öffnen")}<ArrowUpRight size={16}/></a></>:<>
      <p className="muted">{tr(target==="project"?"Das Projekt erhält Titel und Link. Die Mail bleibt in deiner privaten Inbox. Andere Projektmitglieder erhalten dadurch keinen Zugriff auf das Postfach.":target==="project_task"?"Der Text wird in eine normale Projektaufgabe kopiert. Projektmitglieder können ihn dort lesen und bearbeiten. Die Originalmail bleibt privat.":target==="note"?"Der ausgewählte Inhalt wird als eigene Notiz gespeichert. Die Originalmail bleibt unverändert. Lumen-Zugriff ist für die neue Notiz zunächst ausgeschaltet.":"Der ausgewählte Inhalt wird in ein neues privates Gespräch kopiert. Lumen bespricht ihn mit dir; dieser erste Beitrag führt keine Werkzeuge aus.")}</p>
      {(target==="project"||target==="project_task")&&<label>{tr("Projekt")}<select value={project} disabled={busy} onChange={e=>setProject(e.target.value)}><option value="">{tr("Projekt auswählen")}</option>{projects.map(p=><option key={p.id} value={p.id}>{p.title}</option>)}</select></label>}
      {(target==="project"||target==="project_task")&&!projects.length&&!error&&<p>{tr("Kein bearbeitbares Projekt verfügbar. Lege es in Projekte an oder lass dir Bearbeitungsrechte geben.")}</p>}
      {error&&<p className="error" role="alert">{error}</p>}
      <button className="primary" disabled={busy||((target==="project"||target==="project_task")&&!project)} onClick={async()=>{
        if(pending.current)return;pending.current=true;setBusy(true);setError("");
        try{setResult(await api("/inbox/messages/"+message+"/handoff",{operation_id:intent.current,target,
          ...(project?{project_id:project,project_revision:projects.find(p=>p.id===project)?.revision}:{}),...(analysis?{analysis_id:analysis}:{})}));}
        catch(e){setError((e as Error).message);}finally{pending.current=false;setBusy(false);}
      }}>{tr(busy?"Wird übergeben …":names[target])}</button>
    </>}
  </dialog>;
}
