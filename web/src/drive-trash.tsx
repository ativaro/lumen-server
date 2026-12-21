import {useEffect, useRef} from "react";
import {FileText, Folder, Trash2, X} from "lucide-react";
import {tr} from "./i18n";

export type PurgeTarget = {all:true} | {files:string[]};
export type PurgePreview = {
  confirmation:string;
  files:{id:string; name:string; versions:number}[];
  folders:string[];
  versions:number;
  shares:number;
};

function versionCount(n:number) {
  return n + " " + tr(n === 1 ? "Version" : "Versionen");
}

export function ConfirmPurge({preview, all, busy, cancel, confirm}:{
  preview:PurgePreview; all:boolean; busy:boolean; cancel:()=>void; confirm:()=>void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const back = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    dialog.current?.showModal();
    back.current?.focus();
  }, []);
  return <dialog className="lf-dialog lf-purge" ref={dialog} aria-labelledby="purge-title"
    aria-describedby="purge-warning purge-sync" onCancel={e=>{e.preventDefault(); if(!busy) cancel();}}>
    <div className="lf-dialogtitle">
      <h2 id="purge-title">{tr(all ? "Papierkorb leeren?" : "Endgültig löschen?")}</h2>
      <button disabled={busy} onClick={cancel} aria-label={tr("Schließen")}><X size={18}/></button>
    </div>
    <p id="purge-warning">{tr(all
      ? "Du löschst alle aufgeführten Dateien, Versionen und Ordner. Das gilt für alle Seiten und unabhängig von der Suche."
      : "Du löschst die ausgewählten Dateien mit allen Versionen.")} <strong>{tr("Das lässt sich nicht zurücknehmen.")}</strong></p>
    <p className="lf-purge-count">{[
      preview.files.length + " " + tr(preview.files.length === 1 ? "Datei" : "Dateien"),
      versionCount(preview.versions),
      preview.folders.length === 1 ? "1 " + tr("Ordner") : tr("{0} Ordner").replace("{0}", String(preview.folders.length))
    ].join(" · ")}</p>
    <ul tabIndex={0} aria-label={tr("Einträge zum Löschen")}>
      {preview.files.map(f=><li key={f.id}><FileText size={16}/><bdi>{f.name}</bdi><small>{versionCount(f.versions)}</small></li>)}
      {preview.folders.map((name,i)=><li key={i}><Folder size={16}/><bdi>{name}</bdi></li>)}
    </ul>
    {preview.shares>0 && <p>{tr("Direkte Freigaben, die entfernt werden")} ({preview.shares}). {tr("Freigaben übergeordneter Ordner bleiben bestehen.")}</p>}
    <p id="purge-sync">{tr("Bei älteren Desktop-Versionen kann der Abgleich des betroffenen Ordners anhalten. Auch andere Änderungen warten dann.")}</p>
    <p className="lf-small">{tr("Der aktuelle Desktop verschiebt unveränderte Kopien in den lokalen Verlauf. Lokale Änderungen bleiben erhalten. Projekte, Fotobibliotheken und Sicherungen bleiben unberührt. Speicher wird später freigegeben.")}</p>
    <footer>
      <button className="secondary" ref={back} onClick={cancel} disabled={busy}>{tr("Abbrechen")}</button>
      <button className="primary" disabled={busy} onClick={confirm}><Trash2 size={16}/>{tr("Endgültig löschen")}</button>
    </footer>
  </dialog>;
}
