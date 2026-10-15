import { useEffect, useRef, useState } from "react";
import { api } from "./api";
import { tr } from "./i18n";

type Members = { revision: number; owner_id: string; items: {id:string;name:string;email:string;role:string}[] };

export function ProjectMembers({projectId,close,changed,onDirty}: {
  projectId:string;close:()=>void;changed:()=>void;onDirty:(dirty:boolean)=>void;
}) {
  const dialog=useRef<HTMLDialogElement>(null);
  const [data,setData]=useState<Members|null>(null),[email,setEmail]=useState(""),[role,setRole]=useState("reader");
  const [busy,setBusy]=useState(false),[error,setError]=useState("");
  useEffect(()=>{dialog.current?.showModal();},[]);
  useEffect(()=>{onDirty(Boolean(email.trim())||busy);return()=>onDirty(false);},[email,busy,onDirty]);
  useEffect(()=>{
    const request=new AbortController();
    api<Members>(`/project-collections/${projectId}/members`,undefined,undefined,request.signal).then(setData).catch(e=>{if(!request.signal.aborted)setError(e.message);});
    return()=>request.abort();
  },[projectId]);
  function leave(){if(!busy&&(!email.trim()||confirm(tr("Ungespeicherte Änderungen verwerfen?"))))close();}
  async function save(member?:string){
    if(!data||busy)return;setBusy(true);setError("");
    try{
      if(member)await api(`/project-collections/${projectId}/members/${member}?revision=${data.revision}`,undefined,"DELETE");
      else await api(`/project-collections/${projectId}/members`,{revision:data.revision,email,role},"PUT");
      setEmail("");changed();setData(await api<Members>(`/project-collections/${projectId}/members`));
    }catch(e){setError((e as Error).message);}finally{setBusy(false);}
  }
  return <dialog ref={dialog} className="lp-editor" aria-label={tr("Projektmitglieder")} onCancel={e=>{e.preventDefault();leave();}}>
    <form onSubmit={e=>{e.preventDefault();void save();}}>
      <h2>{tr("Projektmitglieder")}</h2>
      <p>{tr("Die Freigabe gilt für die Projektsammlung. Dateien, Notizen und Gespräche behalten ihre eigenen Rechte.")}</p>
      {error&&<p role="alert" className="error">{error}<button type="button" disabled={busy} onClick={()=>void api<Members>(`/project-collections/${projectId}/members`).then(value=>{setData(value);setError("");}).catch(e=>setError(e.message))}>{tr("Aktuelle Fassung laden")}</button></p>}
      {data?.items.map(member=><div className="lpc-reference" key={member.id}><span><strong>{member.name}</strong><small>{member.email} · {tr(({reader:"Lesen",editor:"Bearbeiten",manager:"Verwalten"} as Record<string,string>)[member.role] || member.role)}</small></span>{member.id!==data.owner_id&&<button type="button" disabled={busy} onClick={()=>{if(confirm(tr("Dieses Mitglied aus dem Projekt entfernen?")))void save(member.id);}}>{tr("Entfernen")}</button>}</div>)}
      <label>{tr("E-Mail")}<input type="email" required value={email} disabled={busy} onChange={e=>setEmail(e.target.value)}/></label>
      <label>{tr("Rolle")}<select value={role} disabled={busy} onChange={e=>setRole(e.target.value)}><option value="reader">{tr("Lesen")}</option><option value="editor">{tr("Bearbeiten")}</option><option value="manager">{tr("Verwalten")}</option></select></label>
      <footer className="lp-editor-actions"><button type="button" disabled={busy} onClick={leave}>{tr("Schließen")}</button><button disabled={!data||busy||!email.trim()}>{tr("Mitglied speichern")}</button></footer>
    </form>
  </dialog>;
}
