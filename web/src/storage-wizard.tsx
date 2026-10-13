import { useEffect, useRef, useState } from "react";
import { Cloud, HardDrive, Network, X, Check } from "lucide-react";
import { api } from "./api";
import { tr } from "./i18n";
import type { Storage } from "./storage";
import { StorageAssistant, type StorageProposal } from "./storage-assistant";

const categories: Record<string,string> = {data:"Drive",photos:"Photos",app_data:"Anwendungsdaten",vault:"Tresore",backup:"Backups"};
const empty = {name:"",root:"",endpoint:"",bucket:"",prefix:"",region:"us-east-1",access_key:"",secret_key:""};

export function StorageWizard({storage,close,changed}: {storage:Storage;close:()=>void;changed:()=>Promise<void>}) {
  const dialog=useRef<HTMLDialogElement>(null), form=useRef<HTMLFormElement>(null), heading=useRef<HTMLHeadingElement>(null);
  const [step,setStep]=useState(0), [type,setType]=useState("nas"), [fields,setFields]=useState(empty);
  const [purposes,setPurposes]=useState<string[]>([]), [budget,setBudget]=useState("100");
  const [busy,setBusy]=useState(false), [error,setError]=useState(""), [notice,setNotice]=useState(""), [created,setCreated]=useState("");
  const [uncertain,setUncertain]=useState(false);
  const kind=type==="s3"?"s3":"filesystem";
  useEffect(()=>{const previous=document.activeElement as HTMLElement;dialog.current?.showModal();return()=>{previous?.focus();};},[]);
  useEffect(()=>{heading.current?.focus();},[step]);
  const field=(name:keyof typeof empty,label:string,options:{required?:boolean;password?:boolean;max?:number}={})=><label>{tr(label)}<input name={name} value={fields[name]} type={options.password?"password":"text"} autoComplete={options.password?"new-password":"off"} required={options.required} maxLength={options.max||120} disabled={busy||!!created} onChange={e=>setFields(old=>({...old,[name]:e.target.value}))}/></label>;
  function apply(p:StorageProposal) {
    if (p.kind==="filesystem"&&!storage.roots.some(r=>r.id===p.root) || p.kind==="s3"&&!storage.origins.includes(p.endpoint)) {setError(tr("Dieser Speicher ist nicht mehr freigegeben. Bitte die Übersicht neu laden."));return;}
    setType(p.kind==="s3"?"s3":"nas");
    setFields(old=>({...old,name:p.name,root:p.root,endpoint:p.endpoint,bucket:p.bucket}));
    setPurposes(p.purposes); setNotice(tr("Lumens Vorschlag wurde übernommen. Bitte prüfe die Auswahl und ergänze fehlende Angaben."));setError("");
  }
  async function finish() {
    setBusy(true);setError(""); let identity=created;
    try {
      if (!identity) {
        try {
          const payload=kind==="filesystem"?{name:fields.name,kind,root:fields.root}:{...fields,kind};
          identity=(await api<{id:string}>("/storage/targets",payload)).id;setCreated(identity);
        } catch(e) {
          if (!(e as {status?:number}).status) setUncertain(true);
          throw e;
        }
      }
      await api("/storage/targets/"+identity+"/limits",{budget_bytes:Math.round(Number(budget)*1024**3),reserve_bytes:kind==="s3"?0:5*1024**3,reserve_percent:kind==="s3"?0:10},"PUT");
      for(const purpose of purposes) await api("/storage/classes/"+purpose,{target_id:identity},"PUT");
      await changed();setStep(4);setFields(old=>({...old,access_key:"",secret_key:""}));
    } catch(e) {setError((identity?tr("Der Speicher wurde hinzugefügt. Grenzen oder Zuordnungen konnten noch nicht vollständig gespeichert werden. Erneut versuchen setzt hier fort.")+" ":"")+(e instanceof Error?e.message:tr("Speicherprüfung fehlgeschlagen.")));}
    finally {setBusy(false);}
  }
  return <dialog ref={dialog} className="storage-wizard" aria-labelledby="storage-wizard-title" onCancel={e=>{e.preventDefault();if(!busy)close();}}>
    <header><div><small>{tr("Lumen Speicher einrichten")}</small><h2 ref={heading} tabIndex={-1} id="storage-wizard-title">{tr(["Welchen Speicher möchtest du verbinden?","Verbindung einrichten","Wofür möchtest du ihn nutzen?","Prüfen und verbinden","Dein Speicher ist bereit."][step])}</h2></div><button type="button" className="secondary" aria-label={tr("Schließen")} disabled={busy} onClick={close}><X size={20}/></button></header>
    {step<4&&<ol className="storage-wizard-steps">{["Speicherart","Verbinden","Verwenden","Prüfen"].map((label,i)=><li key={label} aria-current={step===i?"step":undefined}><span>{i<step?<Check size={13}/>:i+1}</span>{tr(label)}</li>)}</ol>}
    <form ref={form} onSubmit={e=>{e.preventDefault();if(step===3)void finish();else {setError("");setStep(step+1);}}}>
      <div className="storage-wizard-body">
        {step===0&&<><p>{tr("Wähle, wo dein zusätzlicher Speicher liegt.")}</p><div className="storage-kind-choices">{([{id:"nas",label:"NAS / Netzwerk",hint:"Ein Ordner auf deinem NAS oder im Netzwerk.",Icon:Network},{id:"disk",label:"Festplatte",hint:"Ein Laufwerk, das an deinem Server hängt.",Icon:HardDrive},{id:"s3",label:"Cloud / S3",hint:"SeaweedFS, dein Anbieter oder ein anderer S3-Dienst.",Icon:Cloud}]).map(({id,label,hint,Icon})=><button key={id} type="button" className="secondary" aria-pressed={type===id} onClick={()=>setType(id)}><Icon size={26}/><strong>{tr(label)}</strong><small>{tr(hint)}</small></button>)}</div></>}
        {step===1&&<>
          {field("name","Name in Lumen",{required:true,max:80})}
          {kind==="filesystem"?<><label>{tr("Am Server verfügbar")}<select name="root" required value={fields.root} disabled={busy} onChange={e=>setFields({...fields,root:e.target.value})}><option value="">{tr("Speicher auswählen")}</option>{storage.roots.map(r=><option key={r.id} value={r.id}>{r.name}</option>)}</select></label><p className="muted">{tr("Hier stehen Speicher, die bereits für Lumen vorbereitet sind. Fehlt dein NAS oder Laufwerk, hilft Lumen bei den nächsten Schritten.")}</p></>:<>
            <label>{tr("S3-Adresse")}<select required value={fields.endpoint} onChange={e=>setFields({...fields,endpoint:e.target.value})}><option value="">{tr("Adresse auswählen")}</option>{storage.origins.map(o=><option key={o}>{o}</option>)}</select></label>
            {field("bucket","Bucket",{required:true,max:63})}
            <div className="storage-two-fields">{field("access_key","Zugriffsschlüssel",{required:true,password:true,max:256})}{field("secret_key","Geheimer Schlüssel",{required:true,password:true,max:512})}</div>
            <details><summary>{tr("Weitere Einstellungen")}</summary>{field("region","Region",{required:true,max:80})}{field("prefix","Präfix (optional)")}</details>
            <p className="muted">{tr("Der Bucket muss bereits existieren. Lumen speichert die Schlüssel verschlüsselt auf dem Server.")}</p>
          </>}
          {notice&&<p role="status">{notice}</p>}
        </>}
        <div hidden={step!==1}><StorageAssistant kind={kind} apply={apply} busy={busy||step!==1}/><details className="storage-manual-help"><summary>{tr("Manuell vorbereiten")}</summary><p>{tr("NAS oder Festplatte: Die Freigabe muss am Server eingebunden und ein Lumen-Ordner mit Speicherkennung in LUMEN_STORAGE_ROOTS freigegeben sein. Für Tresore und Backups ist ein separates Volume erforderlich.")}</p><p>{tr("S3: Die Dienstadresse muss in LUMEN_STORAGE_S3_ORIGINS freigegeben sein. Bucket und Zugangsschlüssel erhältst du bei deinem Anbieter. Nach der Servervorbereitung die Speicherübersicht neu laden.")}</p></details></div>
        {step===2&&<><p>{tr("Optional als Standard für neue Daten verwenden.")}</p>{Object.entries(categories).map(([key,label])=><label className="storage-check" key={key}><input type="checkbox" checked={purposes.includes(key)} onChange={e=>setPurposes(old=>e.target.checked?[...old,key]:old.filter(v=>v!==key))}/><span>{tr(label)}{key==="backup"&&<small>{tr("Für neu verbundene Geräte")}</small>}</span></label>)}<label>{tr("Speicherbudget in GiB")}<input type="number" required min="0.01" max="8388607" step="0.01" value={budget} onChange={e=>setBudget(e.target.value)}/></label><p className="muted">{tr("Das Budget begrenzt Lumens Belegung, nicht die gesamte Festplatte. Bei Laufwerken bleiben zusätzlich mindestens 5 GiB oder 10 % frei.")}</p><p>{tr("Vorhandene Dateien werden nicht verschoben. Bereits verbundene Geräte behalten ihr Backup-Ziel.")}</p></>}
        {step===3&&<><div className="storage-review"><h3>{fields.name}</h3><p>{kind==="filesystem"?storage.roots.find(r=>r.id===fields.root)?.name:fields.endpoint+" · "+fields.bucket}</p><p>{budget} GiB · {tr("Speicherbudget")}</p><p>{purposes.length?purposes.map(p=>tr(categories[p])).join(", "):tr("Zunächst nur verbinden")}</p></div><p>{tr("Lumen prüft Lesen, Schreiben und den Schutz vor Überschreiben. Erst nach erfolgreicher Prüfung wird der Speicher hinzugefügt.")}</p>{created&&<p role="status">{tr("Speicher bereits hinzugefügt. Noch offene Einstellungen werden beim Wiederholen fortgesetzt.")}</p>}{uncertain&&<p role="alert">{tr("Die Serverantwort fehlt. Bitte schließe den Wizard und lade die Übersicht neu, bevor du erneut einen Speicher anlegst.")}</p>}</>}
        {step===4&&<div className="storage-success"><Check size={40}/><h3>{fields.name}</h3><p>{tr("Der Speicher wurde geprüft und hinzugefügt.")}</p><p>{tr("Vorhandene Daten bleiben an ihrem bisherigen Ort.")}</p></div>}
        {error&&<p role="alert" className="storage-error">{error}</p>}
      </div>
      <footer><small>{tr("Bestehende Daten bleiben erhalten.")}</small><div>{step>0&&step<4&&<button type="button" className="secondary" disabled={busy||!!created||uncertain} onClick={()=>setStep(step-1)}>{tr("Zurück")}</button>}{step<4?<button className="primary" disabled={busy||uncertain}>{tr(busy?"Wird geprüft …":step===3?created?"Erneut versuchen":"Prüfen und hinzufügen":"Weiter")}</button>:<button type="button" className="primary" onClick={close}>{tr("Zur Speicherübersicht")}</button>}</div></footer>
    </form>
  </dialog>;
}
