import { useEffect, useRef } from "react";
import { tr } from "./i18n";
export function TemplateReview({value,close,confirm,label,busy=false}:{value:object;close:()=>void;confirm:()=>void;label:string;busy?:boolean}){
  const dialog=useRef<HTMLDialogElement>(null);useEffect(()=>{dialog.current?.showModal();},[]);
  return <dialog ref={dialog} className="lc-dialog" onCancel={e=>{e.preventDefault();if(!busy)close();}}><h2>{tr("Werkzeug teilen")}</h2><p>{tr("Die Vorlage enthält Auftrag und App-Inhalt. Prüfe diese Inhalte vor dem Weitergeben. Persönliche Quellen, Ordnerfreigaben und Zeitpläne werden nicht übernommen.")}</p><pre className="lc-template">{JSON.stringify(value,null,2)}</pre><div className="lc-actions"><button disabled={busy} onClick={close}>{tr("Abbrechen")}</button><button disabled={busy} className="primary" onClick={confirm}>{label}</button></div></dialog>;
}
