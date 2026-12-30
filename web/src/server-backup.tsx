import {useEffect, useRef, useState, type InputHTMLAttributes} from "react";
import {CalendarClock, CheckCircle2, Cloud, Download, Plus, Printer, RefreshCw, ShieldCheck} from "lucide-react";
import {api} from "./api";
import {locale, tr} from "./i18n";
import {bytes} from "./chat-links";
import {destination, exportSheet, LeftOut, SheetInput, TargetFields, warning, type Sheet} from "./backup-sheet";
import {UpdateCommand} from "./update-setup";

type Policy = {enabled:boolean; hour:number; zone:string; retain_days:number; warn_hours:number};
type Target = {id:string; revision:number; name:string; confirmed:boolean; policy:Policy; last?:number; last_probe?:number;
  next:number; failed:boolean; error?:string; gaps:boolean; late:boolean; damaged:boolean; probe_failed:boolean;
  running:boolean; retrying?:boolean; phase:string; bytes?:number; missing:string[]; left?:string[]; locations?:boolean};
// `storage_locations`: whether there are any to save. An update service from before the switch does not name it.
type Status = {available:boolean; cluster?:boolean; waiting?:boolean; targets:Target[]; storage_locations?:boolean};
type History = {count:number;oldest:number|null;damaged:number};
type Command = (request:object, complete?:(data:History)=>void)=>Promise<void>;

function when(value?:number) {
  if(!value)return tr("Noch nicht erfolgt");
  const at=new Date(value*1000);
  return <time dateTime={at.toISOString()}>{at.toLocaleString(locale(),{dateStyle:"medium",timeStyle:"short"})}</time>;
}
function policy(form:FormData,zone:string):Policy {
  return {enabled:form.has("enabled"),zone,hour:Number(form.get("hour")),retain_days:Number(form.get("retain_days")),warn_hours:Number(form.get("warn_hours"))};
}
function Schedule({value,onDays}:{value:Policy;onDays?:(days:number)=>void}) {
  return <fieldset className="backup-schedule">
    <legend>{tr("Zeitplan")}</legend>
    <label className="backup-check"><input type="checkbox" name="enabled" defaultChecked={value.enabled}/>{tr("Jede Nacht sichern")}</label>
    <div className="backup-times">
      <label>{tr("Uhrzeit")}<select name="hour" defaultValue={value.hour}>{Array.from({length:24},(_,i)=>
        <option key={i} value={i}>{String(i).padStart(2,"0")}:00</option>)}</select><small>{value.zone}</small></label>
      <label>{tr("Aufbewahrung in Tagen")}<input name="retain_days" type="number" min="1" required defaultValue={value.retain_days} onChange={e=>onDays?.(e.target.valueAsNumber)}/></label>
      <label>{tr("Warnen nach Stunden")}<input name="warn_hours" type="number" min="1" required defaultValue={value.warn_hours}/></label>
    </div>
    <small>{tr("Lumen warnt dich, wenn in dieser Zeit keine vollständige Sicherung gelingt. Der letzte geprüfte Stand bleibt erhalten.")}</small>
  </fieldset>;
}

function Locations(input:InputHTMLAttributes<HTMLInputElement>) {
  return <div>
    <label className="backup-check"><input type="checkbox" name="locations" {...input}/>{tr("Dateien aus Speicherorten mitsichern")}</label>
    <small>{tr("Das Ziel braucht dafür Platz. Was dort einmal gespeichert ist, räumt Lumen noch nicht wieder ab.")}</small>
  </div>;
}

function NewTarget({locations, busy, send, close}:{locations?:boolean;busy:boolean;send:Command;close:()=>void}) {
  const [checked,setChecked]=useState(false);
  const [sheet,setSheet]=useState<Sheet>();
  const [history,setHistory]=useState<History>();
  const [days,setDays]=useState(30);
  const [confirmed,confirm]=useState(false);
  const cutoff=new Date(Date.now()-days*86400000);
  const initial={enabled:true,hour:3,zone:Intl.DateTimeFormat().resolvedOptions().timeZone,retain_days:30,warn_hours:36};
  const revision=useRef(0);
  function reset(value?:Sheet){
    revision.current++;setSheet(value);setHistory(undefined);setDays(initial.retain_days);confirm(false);
  }
  return <section className="panel form-panel">
    <h2>{tr("Ziel hinzufügen")}</h2>
    <p>{tr("Du brauchst einen S3-Speicher außerhalb dieses Servers. Der Zugang muss Dateien lesen, schreiben und löschen und den ganzen Bucket auflisten dürfen.")}</p>
    <details onToggle={event=>{if(!event.currentTarget.open)reset();}}>
      <summary>{tr("Vorhandenes Ziel mit Rettungsblatt verbinden")}</summary>
      <SheetInput onSheet={reset}/>
      {sheet && (!history ? <button className="primary" disabled={busy} onClick={()=>{
        const version=revision.current;
        void send({action:"inspect",sheet},data=>{if(revision.current===version)setHistory(data);});
      }}>{tr("Stände prüfen")}</button> : <form className="backup-fields" onSubmit={e=>{
        e.preventDefault();
        const data=new FormData(e.currentTarget);
        if(confirmed)void send({action:"reconnect",sheet,name:sheet.target.bucket,review:history,policy:policy(data,initial.zone),locations:data.has("locations")||undefined},close);
      }}>
        <p><strong>{sheet.target.bucket}</strong> · {history.count} {tr(history.count===1?"Sicherungsstand":"Stände")}</p>
        {history.oldest!=null && <p>{tr("Ältester Stand")} {when(history.oldest)}</p>}
        {history.damaged>0 && <p role="alert">{tr("Beschädigte Stände, sie bleiben erhalten:")} {history.damaged}</p>}
        <Schedule value={initial} onDays={value=>{setDays(value);confirm(false);}}/>
        {locations&&<Locations defaultChecked/>}
        {history.count>0 && days>0 && Number.isFinite(cutoff.getTime()) && <p>
          {tr("Nach der ersten erfolgreichen Rückspielprobe löscht Lumen ältere, ungeschützte Stände. Heute betrifft das Stände vor dem")} {cutoff.toLocaleString(locale())}.
        </p>}
        <label className="backup-check"><input type="checkbox" required checked={confirmed} onChange={e=>confirm(e.target.checked)}/>
          {tr("Ich habe die Aufbewahrung geprüft.")}</label>
        <button className="primary" disabled={busy||!confirmed}>{tr("Verbinden")}</button>
      </form>)}
    </details>
    <form className="backup-fields" autoComplete="off" onSubmit={event=>{
      event.preventDefault();
      const data=new FormData(event.currentTarget), target=destination(data), current=revision.current;
      if(!checked)void send({action:"check",target},()=>{if(current===revision.current)setChecked(true);});
      else void send({action:"add",name:data.get("name"),target,policy:policy(data,initial.zone),locations:data.has("locations")||undefined},close);
    }}>
      <label>{tr("Name des Ziels")}<input name="name" required autoComplete="off"/>
        <small>{tr("Wähle selbst einen Namen, damit du das Ziel wiedererkennst.")}</small></label>
      <div className="backup-connection" onChange={()=>{revision.current++;setChecked(false);}}><TargetFields/></div>
      {checked&&<>
        <strong role="status" className="backup-ok"><CheckCircle2 size={18}/>{tr("Verbindung geprüft. Wenn der Zeitplan aktiv ist, startet die erste Sicherung beim Speichern.")}</strong>
        <Schedule value={initial}/>
        {locations&&<Locations defaultChecked/>}
      </>}
      <div className="inline-actions">
        <button className="primary" disabled={busy}>{tr(checked?"Speichern":"Verbindung prüfen")}</button>
        <button type="button" className="secondary" disabled={busy} onClick={close}>{tr("Abbrechen")}</button>
      </div>
    </form>
  </section>;
}

function TargetRow({item,locations,busy,send}:{item:Target;locations?:boolean;busy:boolean;send:Command}) {
  const [form,setForm]=useState<{edit:"policy"|"credentials"|"remove";target:Target}>();
  const edit=form?.edit;
  const original=form?.target??item;
  const editing={id:original.id,revision:original.revision};
  const change={id:item.id,revision:item.revision};
  const locked=busy||item.running;
  const clear=()=>setForm(undefined);
  const delayed=item.phase==="quota"?tr("Sicherung verschoben. Das Kontingent im Cluster reicht für den Sicherungspod nicht aus."):
    item.phase==="full"?tr("Sicherung verschoben. Auf dem Knoten der App fehlt Platz für die Sicherung."):
    item.phase==="deferred"?tr("Sicherung verschoben. Der Server ist noch nicht bereit."):"";
  const issue=delayed|| (item.failed?tr(item.error||"Die Sicherung ist fehlgeschlagen. Prüfe den Speicherplatz und den Zugang beim Anbieter."):"");
  return <section className="panel form-panel backup-target">
    <div className="settings-row">
      <span><h2><Cloud size={20}/>{item.name}</h2>
        {item.running?<small role="status">{tr(item.phase==="probe"?"Lumen prüft die Rückholung …":item.phase==="retention"?"Lumen räumt alte Stände auf …":"Sicherung läuft.")} {!!item.bytes&&bytes(item.bytes)}</small>:
          <small>{tr(item.policy.enabled?"Jede Nacht sichern":"Zeitplan pausiert")} · {item.policy.retain_days} {tr("Tage")}</small>}
      </span>
      {item.running&&item.phase!=="probe"&&item.phase!=="retention"?
        <button className="secondary" disabled={busy} onClick={()=>send({action:"cancel",...change})}>{tr("Sicherung abbrechen")}</button>:
        <button className="primary" disabled={locked} onClick={()=>send({action:"run",...change})}><RefreshCw size={16}/>{tr("Jetzt sichern")}</button>}
    </div>
    {issue&&<p role="alert">{issue} {delayed&&(item.retrying??item.policy.enabled)&&tr("Lumen versucht es erneut.")}</p>}
    {item.late&&item.policy.enabled&&<p role="alert">{tr("Die Sicherung ist überfällig. Prüfe den Zugang und starte sie erneut.")}</p>}
    {item.damaged&&<p role="alert">{tr("Ein älterer Stand ist beschädigt. Bewahre ihn auf und prüfe den nächsten Stand.")}</p>}
    {item.gaps&&<details open><summary>{tr("In der Sicherung fehlt etwas oder ist beschädigt. Was fehlt, sichere zusätzlich.")}</summary>
      <ul>{item.missing.map(value=><li key={value}>{tr(value)}</li>)}</ul>
      {locations&&!item.locations&&<p>{tr("Die Dateien aus Speicherorten fehlen, solange „Dateien aus Speicherorten mitsichern“ aus ist.")}</p>}
      <p>{tr("Solange es Lücken gibt, löscht Lumen keine alten Stände.")}</p></details>}
    <dl className="backup-facts">
      <div><dt>{tr("Letzter Stand")}</dt><dd>{when(item.last)}</dd></div>
      <div><dt>{tr("Letzte Rückspielprobe")}</dt><dd>{when(item.last_probe)}
        {item.last_probe&&!item.probe_failed&&<small className="backup-ok"><CheckCircle2 size={14}/>{tr("Bestanden")}</small>}</dd></div>
      <div><dt>{tr("Nächste Sicherung")}</dt><dd>{item.policy.enabled?when(item.next):tr("Pausiert")}</dd></div>
    </dl>
    {item.probe_failed&&<p role="alert">{tr("Die Rückspielprobe ist fehlgeschlagen. Prüfe den freien Platz auf dem Server.")}</p>}
    {/* An open form holds the revision it was filled for; the switch would make its save fail. */}
    {locations&&<Locations checked={!!item.locations} disabled={locked||!!form}
      onChange={e=>send({action:"policy",...change,policy:item.policy,locations:e.target.checked})}/>}
    {edit==="policy"?<form className="backup-fields" onSubmit={e=>{
      e.preventDefault();void send({action:"policy",...editing,policy:policy(new FormData(e.currentTarget),original.policy.zone)},clear);
    }}>
      <Schedule value={original.policy}/>
      <div className="inline-actions"><button className="primary" disabled={locked}>{tr("Speichern")}</button>
        <button type="button" className="secondary" onClick={clear}>{tr("Abbrechen")}</button></div>
    </form>:edit==="credentials"?<form className="backup-fields" autoComplete="off" onSubmit={e=>{
      e.preventDefault();
      const {access,secret}=destination(new FormData(e.currentTarget));
      void send({action:"credentials",...editing,access,secret},clear);
    }}>
      <p>{tr("Gib den neuen Zugang für dieselbe Ablage ein. Drucke danach ein neues Rettungsblatt.")}</p>
      <TargetFields credentials/>
      <div className="inline-actions"><button className="primary" disabled={locked}>{tr("Speichern")}</button>
        <button type="button" className="secondary" onClick={clear}>{tr("Abbrechen")}</button></div>
    </form>:edit==="remove"?<div>
      <p>{tr("Dieses Ziel entfernen? Die Kopien beim Anbieter bleiben erhalten. Für den Zugriff brauchst du das Rettungsblatt.")}</p>
      <div className="inline-actions">
        <button className="secondary" disabled={locked} onClick={()=>send({action:"remove",...editing})}>{tr("Ziel entfernen")}</button>
        <button className="secondary" onClick={clear}>{tr("Abbrechen")}</button>
      </div></div>:<div className="inline-actions">
        <button className="secondary" disabled={locked} onClick={()=>setForm({edit:"policy",target:item})}><CalendarClock size={16}/>{tr("Zeitplan ändern")}</button>
        <button className="secondary" disabled={locked} onClick={()=>setForm({edit:"credentials",target:item})}>{tr("Zugang ändern")}</button>
        <button className="text-button" disabled={locked} onClick={()=>setForm({edit:"remove",target:item})}>{tr("Ziel entfernen")}</button>
      </div>}
    <div className="backup-paper">
      <h3><ShieldCheck size={18}/>{tr("Rettungsblatt")}</h3>
      <p>{warning()}</p>
      <div className="inline-actions">
        <button className="secondary" disabled={busy} onClick={()=>send({action:"sheet",id:item.id,print:false})}><Download size={16}/>{tr("Rettungsblatt herunterladen")}</button>
        <button className="secondary" disabled={busy} onClick={()=>send({action:"sheet",id:item.id,print:true})}><Printer size={16}/>{tr("Drucken")}</button>
      </div>
      {!item.confirmed && <label className="backup-check"><input type="checkbox" checked={false} disabled={locked}
        onChange={()=>send({action:"confirm",...change})}/>{tr("Ich habe das Rettungsblatt getrennt aufbewahrt.")}</label>}
    </div>
  </section>;
}

export function ServerBackup({active}: {active:boolean}) {
  const [status,setStatus]=useState<Status>();
  const [adding,setAdding]=useState(false);
  const [error,setError]=useState("");
  const [readError,setReadError]=useState("");
  const [busy,setBusy]=useState(false);
  const pending=useRef(false);
  const generation=useRef(0);
  useEffect(()=>{
    if(!active)return;
    const controller=new AbortController();
    let timer:ReturnType<typeof setTimeout>;
    async function read(){
      const current=generation.current;
      try {
        const data=await api<Status>("/server-backup",undefined,"GET",controller.signal);
        if(!controller.signal.aborted&&!pending.current&&current===generation.current){
          setStatus(data);
          setReadError("");
        }
      }catch(e){if(!controller.signal.aborted&&current===generation.current)setReadError((e as Error).message);}
      finally{if(!controller.signal.aborted)timer=setTimeout(read,5000);}
    }
    void read();
    return ()=>{controller.abort();clearTimeout(timer);generation.current++;};
  },[active]);
  const send:Command=async(request,complete)=>{
    if(pending.current)return;
    pending.current=true;
    const current=++generation.current;
    setBusy(true);setError("");setReadError("");
    try {
      const {print,...body}=request as {action:string;print?:boolean};
      const response=await api("/server-backup",body,"POST",undefined,{untimed:true});
      if(current!==generation.current)return;
      if(body.action==="sheet")exportSheet(response,!!print);
      else if(body.action!=="check"&&body.action!=="inspect")setStatus(response);
      complete?.(response);
    }catch(e){setError((e as Error).message);}
    finally{generation.current++;pending.current=false;setBusy(false);}
  };
  if(!active)return null;
  return <div className="backup-page">
    {(error||readError)&&<p className="error" role="alert">{error||readError}</p>}
    {!status?!error&&!readError&&<p role="status">{tr("Sicherungsstand wird geladen …")}</p>:
      status.waiting&&status.cluster?<p>{tr("Der Update-Dienst antwortet gerade nicht. Versuche es in ein paar Minuten erneut. Hilft das nicht, muss nachsehen, wer den Cluster betreut.")}</p>:
      status.waiting?<><p>{tr("Die Sicherung braucht den Update-Dienst, und der antwortet gerade nicht. Am Server starten:")}</p>
        <UpdateCommand/></>:
      !status.available?<p>{tr("Für die Serversicherung fehlt der Update-Dienst.")}</p>:
      adding?<NewTarget locations={status.storage_locations} busy={busy} send={send} close={()=>setAdding(false)}/>:<>
        {status.cluster&&<p>{tr("Zum Zurückholen brauchst du eine frische Installation mit Docker. In einem Cluster kannst du die Sicherung nicht zurückholen.")}</p>}
        {!status.targets.length&&<section className="panel form-panel">
          <h2>{tr("Dein Server sichert sich gerade nicht.")}</h2>
          <p>{tr("Mit einer verschlüsselten Kopie außerhalb des Servers kannst du Lumen auf einem neuen Rechner zurückholen.")}</p>
        </section>}
        {status.targets.map(item=><TargetRow key={item.id} item={item} locations={status.storage_locations} busy={busy} send={send}/>)}
        <LeftOut left={status.targets.flatMap(item=>item.left??[])}/>
        <button className={status.targets.length?"secondary":"primary"} disabled={busy} onClick={()=>setAdding(true)}>
          <Plus size={16}/>{tr("Ziel hinzufügen")}</button>
        <details><summary>{tr("Was gehört zur Sicherung?")}</summary>
          <p>{tr("Lumen sichert Konten, Datenbank, Gerätesicherungen und Dateien auf dem Server. Was in deinen Speicherorten liegt, kommt nur bei einem Ziel mit, bei dem du es einschaltest; was ein Zurückholen auf diesen Server gebracht hat, ist immer dabei. Geöffnete Arbeitskopien können sich während der Sicherung ändern.")}</p>
          <p>{tr("Zum Zurückholen brauchst du eine frische Installation mit Docker in der aktuellen Version. Öffne ihren Einrichtungslink. Halte dein Rettungsblatt bereit.")}</p>
        </details>
      </>}
    {busy&&<small role="status">{tr("Bitte warten …")}</small>}
  </div>;
}
