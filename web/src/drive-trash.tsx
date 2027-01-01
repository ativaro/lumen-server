import {FileText, Folder} from "lucide-react";
import {api} from "./api";
import {PurgeDialog, type PurgeStays} from "./purge";
import {counted,locale,tr} from "./i18n";

export type PurgeTarget = ({all:true} | {files:string[]}) & {library?:string};
export type PurgePreview = {
  confirmation:string;
  files:{id:string; name:string; versions:number; project?:string}[];
  folders:string[];
  versions:number;
  shares:number;
  stays:PurgeStays[];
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
  const rows = [
    ...preview.files.map(f=>({key:f.id, name:f.name, icon:<FileText size={16}/>, detail:[f.project, versionCount(f.versions)].filter(Boolean).join(" · ")})),
    ...preview.folders.map((name,i)=>({key:"folder-"+i, name, icon:<Folder size={16}/>})),
  ];
  return <PurgeDialog rows={rows} stays={preview.stays} busy={busy} cancel={cancel} confirm={confirm} about={<>
    <p>{photos ? tr(all
      ? "Du löschst alle Fotos und Videos im Papierkorb deiner privaten Bibliothek, auch außerhalb der Suche."
      : "Du löschst die ausgewählten Fotos und Videos aus deiner privaten Bibliothek und ihre Livebild-Videos im Papierkorb.") : tr(all
      ? "Du löschst alle Dateien, Versionen und Ordner in deinem Papierkorb und in den Papierkörben der Projekte, die du verwaltest, auch außerhalb der Suche. Fotoordner bleiben ausgenommen."
      : "Du löschst die ausgewählten Dateien mit allen Versionen.")} {tr("Bei Fotos und Videos werden alle Versionen, Vorschauen, Beschriftungen und Auswertungen gelöscht. Bearbeitete Varianten und Kopien bleiben.")}</p>
    <p className="lf-purge-count">{[
      counted(preview.files.length, "1 Datei", "{0} Dateien"),
      versionCount(preview.versions),
      photos ? null : preview.folders.length === 1 ? "1 " + tr("Ordner") : tr("{0} Ordner").replace("{0}", String(preview.folders.length))
    ].filter(Boolean).join(" · ")}</p>
  </>}>
    {preview.shares>0 && <p>{tr("Direkte Freigaben, die entfernt werden")} ({preview.shares}). {tr("Freigaben übergeordneter Ordner bleiben bestehen.")}</p>}
    <p>{tr("Die gelöschten Dateien lassen sich in Gesprächen nicht mehr öffnen. Kopien aus externen Speicherorten bleiben dort vorerst erhalten.")}</p>
    <p className="lf-small">{tr("Der aktuelle Desktop verschiebt unveränderte Kopien in den lokalen Verlauf. Lokale Änderungen bleiben erhalten. Bei älteren Versionen kann der Abgleich des betroffenen Ordners anhalten. Speicher wird später freigegeben.")}</p>
  </PurgeDialog>;
}
