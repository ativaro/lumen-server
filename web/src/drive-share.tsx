import { useEffect, useRef, useState } from "react";
import { Link, Plus, X } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";

export type ShareTarget = {kind:"file"|"folder";id:string;name:string};
type Person = {id:string;name:string;email?:string};
type Role="reader"|"editor";
type Member = {id:string;role:Role;recipient:Person;folder?:{id:string;name:string}};
type Access = {photos?:boolean;owner:Person;can_manage:boolean;revision:number;members:Member[];inherited:Member[]};

export function DriveShare({target,close}:{target:ShareTarget;close:()=>void}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [access,setAccess] = useState<Access|null>(null), [email,setEmail] = useState("");
  const [role,setRole] = useState<Role>("reader");
  const [busy,setBusy] = useState(false), [error,setError] = useState(""), [notice,setNotice] = useState("");
  const endpoint = "/drive/shares/"+target.kind+"/"+target.id;
  const link = location.origin+"/?app="+(target.kind === "folder" ? "files&folder=" : "reader&file=")+encodeURIComponent(target.id);
  useEffect(() => {
    const c = new AbortController(); dialog.current?.showModal();
    api<Access>(endpoint,undefined,undefined,c.signal).then(value=>{if(!c.signal.aborted)setAccess(value);}).catch(e=>{if(!c.signal.aborted)setError(e.message);});
    return () => c.abort();
  },[endpoint]);
  async function change(action:()=>Promise<unknown>) {
    setBusy(true);setError("");setNotice("");
    try {await action();setAccess(await api<Access>(endpoint));setEmail("");setNotice(tr("Freigaben aktualisiert."));}
    catch(e) {setError((e as Error).message);}
    finally {setBusy(false);}
  }
  function member(row:Member) {
    return <li key={row.id}><div><strong>{row.recipient.name}</strong>{row.recipient.email && <small>{row.recipient.email}</small>}
      <small>{row.folder ? tr("Über Ordner")+": "+row.folder.name+" · "+tr(row.role === "editor" ? "Bearbeiten" : "Ansehen und herunterladen") : tr(row.role === "editor" ? "Bearbeiten" : "Ansehen und herunterladen")}</small></div>
      {access?.can_manage && !row.folder && <><label className="lf-share-right"><span className="sr-only">{tr("Zugriffsrecht")+": "+row.recipient.name}</span><select aria-label={tr("Zugriffsrecht")+": "+row.recipient.name} disabled={busy} value={row.role} onChange={e=>void change(()=>api(endpoint,{email:row.recipient.email,revision:access.revision,role:e.target.value,share_id:row.id}))}><option value="reader">{tr("Ansehen")}</option><option value="editor">{tr("Bearbeiten")}</option></select></label><button title={tr("Freigabe entfernen")} aria-label={tr("Freigabe entfernen")+": "+row.recipient.name} disabled={busy} onClick={()=>void change(()=>api(endpoint+"/"+row.id+"?revision="+access.revision,undefined,"DELETE"))}><X size={16}/></button></>}</li>;
  }
  return <dialog ref={dialog} className="lf-dialog lf-share-dialog" aria-label={tr(target.kind === "file" ? "Datei teilen" : "Ordner teilen")} onClose={close} onCancel={e=>{if(busy)e.preventDefault();}}>
    <header className="lf-dialogtitle"><h2>{tr(target.kind === "file" ? "Datei teilen" : "Ordner teilen")}</h2><button disabled={busy} aria-label={tr("Schließen")} onClick={()=>dialog.current?.close()}><X size={18}/></button></header>
    <p className="lf-share-name">{target.name}</p>
    {access ? <>
      {access.can_manage && <form onSubmit={e=>{e.preventDefault();void change(()=>api(endpoint,{email:email.trim(),revision:access.revision,role}));}}>
        <label>{tr("Person hinzufügen")}<input type="email" autoComplete="off" required maxLength={254} placeholder={tr("E-Mail eines Lumen-Kontos")} value={email} disabled={busy} onChange={e=>setEmail(e.target.value)}/></label>
        <label className="lf-share-right">{tr("Zugriffsrecht")}<select disabled={busy} value={role} onChange={e=>setRole(e.target.value as Role)}><option value="reader">{tr("Ansehen")}</option><option value="editor">{tr("Bearbeiten")}</option></select></label>
        {target.kind==="folder" && access.photos && <p className="lf-small">{tr("Auch künftige Fotos und Aufnahmeorte sind in Photos sichtbar.")}</p>}
        <button className="primary" disabled={busy || !email.trim()}><Plus size={16}/>{tr("Freigeben")}</button>
        <p className="lf-small">{tr("Nur bestehende Konten auf diesem Server.")}{role === "editor" && <> {tr("Bearbeiten erlaubt Änderungen, neue Versionen und bei Ordnern auch Uploads.")}</>}</p>
      </form>}
      <h3>{tr("Personen mit Zugriff")}</h3>
      <ul className="lf-share-members"><li><div><strong>{access.owner.name}</strong><small>{tr("Eigentümer")}</small></div></li>{access.members.map(member)}{access.inherited.map(member)}</ul>
      {target.kind === "folder" && <p className="lf-small">{tr("Die Freigabe gilt auch für Unterordner und künftig hinzugefügte Dateien.")}</p>}
      {access.inherited.length>0 && <p className="lf-small">{tr("Geerbte Freigaben werden am jeweiligen Ordner verwaltet.")}</p>}
      {!access.can_manage && <p className="lf-small">{tr("Nur der Eigentümer kann Freigaben ändern.")}</p>}
      <footer><div><strong>{tr("Geschützter Link")}</strong><small>{tr("Der Link vergibt keine zusätzlichen Rechte.")}</small></div><button disabled={busy} onClick={async()=>{try{await navigator.clipboard.writeText(link);setNotice(tr("Link kopiert."));}catch{setError(tr("Link konnte nicht kopiert werden."));}}}><Link size={16}/>{tr("Link kopieren")}</button></footer>
    </> : !error && <p role="status">{tr("Freigaben werden geladen …")}</p>}
    {error && <p className="error" role="alert">{error}</p>}{notice && <p role="status">{notice}</p>}
  </dialog>;
}
