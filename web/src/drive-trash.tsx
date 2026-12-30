import {useEffect, useRef, useState} from "react";
import {FileText, Folder, Trash2, X} from "lucide-react";
import {api} from "./api";
import "./files.css";
import {counted,locale,tr} from "./i18n";

export type PurgeTarget = ({all:true} | {files:string[]}) & {library?:string};
export type PurgePreview = {
  confirmation:string;
  files:{id:string; name:string; versions:number}[];
  folders:string[];
  versions:number;
  shares:number;
};

export function reviewTrash(target:PurgeTarget) {
  return api<PurgePreview>("/drive/trash",target,"POST",undefined,{untimed:true});
}

export async function emptyTrash(target:PurgeTarget, preview:PurgePreview) {
  const result = await api<{deleted:true}>("/drive/trash",{...target,confirmation:preview.confirmation},"POST",undefined,{untimed:true});
  if (!result.deleted) throw new Error(tr("Papierkorb geändert oder leer. Bitte erneut prüfen."));
}

function versionCount(n:number) {
  return n.toLocaleString(locale()) + " " + tr(n === 1 ? "Version" : "Versionen");
}

export function ConfirmPurge({preview, all, photos, busy, cancel, confirm}:{
  preview:PurgePreview; all:boolean; photos?:boolean; busy:boolean; cancel:()=>void; confirm:()=>void;
}) {
  const [whole, setWhole] = useState(false);
  const visible = whole ? Infinity : 20;
  const files = preview.files.slice(0, visible);
  const folders = preview.folders.slice(0, visible-files.length);
  const remaining = preview.files.length+preview.folders.length-files.length-folders.length;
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
    <p id="purge-warning">{photos ? tr(all
      ? "Du löschst alle Fotos und Videos im Papierkorb deiner privaten Bibliothek, auch außerhalb der Suche."
      : "Du löschst die ausgewählten Fotos und Videos aus deiner privaten Bibliothek und ihre Livebild-Videos im Papierkorb.") : tr(all
      ? "Du löschst alle Dateien, Versionen und Ordner in diesem Papierkorb, auch außerhalb der Suche. Fotoordner bleiben ausgenommen."
      : "Du löschst die ausgewählten Dateien mit allen Versionen.")} {tr("Bei Fotos und Videos werden alle Versionen, Vorschauen, Beschriftungen und Auswertungen gelöscht. Bearbeitete Varianten und Kopien bleiben.")} <strong>{tr("Das lässt sich nicht zurücknehmen.")}</strong></p>
    <p className="lf-purge-count">{[
      counted(preview.files.length, "1 Datei", "{0} Dateien"),
      versionCount(preview.versions),
      photos ? null : preview.folders.length === 1 ? "1 " + tr("Ordner") : tr("{0} Ordner").replace("{0}", String(preview.folders.length))
    ].filter(Boolean).join(" · ")}</p>
    <ul tabIndex={0} aria-label={tr("Einträge zum Löschen")}>
      {files.map(f=><li key={f.id}><FileText size={16}/><bdi>{f.name}</bdi><small>{versionCount(f.versions)}</small></li>)}
      {folders.map((name,i)=><li key={i}><Folder size={16}/><bdi>{name}</bdi></li>)}
    </ul>
    {remaining>0 && <p>{counted(remaining,"1 weiterer Eintrag","{0} weitere Einträge")} <button className="secondary" onClick={()=>setWhole(true)}>{tr("Alle {0} anzeigen").replace("{0}", (preview.files.length+preview.folders.length).toLocaleString(locale()))}</button></p>}
    {preview.shares>0 && <p>{tr("Direkte Freigaben, die entfernt werden")} ({preview.shares}). {tr("Freigaben übergeordneter Ordner bleiben bestehen.")}</p>}
    <p>{tr("Gespräche behalten ihren Text. Die gelöschten Dateien lassen sich darin nicht mehr öffnen.")}</p>
    <p>{tr("Ältere Serversicherungen enthalten die Dateien noch, bis sie ablaufen. Kopien aus externen Speicherorten bleiben dort vorerst erhalten.")}</p>
    <p className="lf-small" id="purge-sync">{tr("Der aktuelle Desktop verschiebt unveränderte Kopien in den lokalen Verlauf. Lokale Änderungen bleiben erhalten. Bei älteren Versionen kann der Abgleich des betroffenen Ordners anhalten. Speicher wird später freigegeben.")}</p>
    <footer>
      <button className="secondary" ref={back} onClick={cancel} disabled={busy}>{tr("Abbrechen")}</button>
      <button className="primary" disabled={busy} onClick={confirm}><Trash2 size={16}/>{tr("Endgültig löschen")}</button>
    </footer>
  </dialog>;
}
