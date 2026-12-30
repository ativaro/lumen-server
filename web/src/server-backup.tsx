import {StorageFolders} from "./storage-folders";
import {useEffect, useRef, useState, type InputHTMLAttributes} from "react";
import {CalendarClock, CheckCircle2, Cloud, Download, Plus, Printer, RefreshCw, ShieldCheck} from "lucide-react";
import {api} from "./api";
import {locale, tr, uiLanguage} from "./i18n";
import {bytes} from "./chat-links";
import {deviceAddress, KindSelect, DeviceFields, DeviceAccess, ConfirmKey, type Pin, type Kind, targetName, deviceNote, destination, exportSheet, LeftOut, reconnectHint, SheetInput, TargetFields, warning, type Sheet} from "./backup-sheet";
import {dailyClock, hourLabel, UpdateCommand} from "./update-setup";

type Policy = {enabled:boolean; hour:number; zone:string; retain_days:number; warn_hours:number};
type Target = {kind?:Kind;retry?:number;id:string; revision:number; name:string; confirmed:boolean; policy:Policy; last?:number; last_probe?:number;
  next:number; failed:boolean; error?:string; gaps:boolean; late:boolean; damaged:boolean; probe_failed:boolean;
  running:boolean; retrying?:boolean; phase:string; bytes?:number; missing:string[]; left?:string[]; locations?:boolean};
// `storage_locations`: whether there are any to save. An update service from before the switch does not name it.
type Status = {devices?:string[];available:boolean; cluster?:boolean; waiting?:boolean; targets:Target[]; storage_locations?:boolean};
type History = {count:number;oldest:number|null;damaged:number};
type Check = {checked:boolean;free?:number;detail?:string};
type Command = <T=unknown>(request:object, complete?:(data:T)=>void)=>Promise<void>;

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
        <option key={i} value={i}>{hourLabel(i)}</option>)}</select><small>{value.zone}</small></label>
      <label>{tr("Aufbewahrung in Tagen")}<input name="retain_days" type="number" min="1" required defaultValue={value.retain_days} onChange={e=>onDays?.(e.target.valueAsNumber)}/></label>
      <label>{tr("Warnen nach Stunden")}<input name="warn_hours" type="number" min="1" required defaultValue={value.warn_hours}/></label>
    </div>
    <small>{tr("Während eines Updates startet keine Serversicherung.")}</small>
    <small>{tr("Lumen warnt dich, wenn in dieser Zeit kein neuer Stand entsteht. Lücken meldet Lumen gesondert. Der letzte geprüfte Stand bleibt erhalten.")}</small>
  </fieldset>;
}

function Locations(input:InputHTMLAttributes<HTMLInputElement>) {
  return <div>
    <label className="backup-check"><input type="checkbox" name="locations" {...input}/>{tr("Dateien aus Speicherorten mitsichern")}</label>
    <small>{tr("Das Ziel braucht dafür Platz. Was dort einmal gespeichert ist, räumt Lumen noch nicht wieder ab.")}</small>
  </div>;
}

function NewTarget({devices=[],locations, reconnect, busy, send, close}:{devices?:string[];locations?:boolean;reconnect:boolean;busy:boolean;send:Command;close:()=>void}) {
  const [kind,setKind]=useState<Kind>("s3");
  const [pasted,setPasted]=useState<ReturnType<typeof deviceAddress>>();
  const [pin,setPin]=useState<Pin>();
  const [free,setFree]=useState<number>();
  const [detail,setDetail]=useState<string>();
  function changed(){revision.current++;setChecked(false);setFree(undefined);setDetail(undefined);}
  const [checked,setChecked]=useState(false);
  const [sheet,setSheet]=useState<Sheet>();
  const [history,setHistory]=useState<History>();
  const [days,setDays]=useState(30);
  const [confirmed,confirm]=useState(false);
  const cutoff=new Date(Date.now()-days*86400000);
  const initial={enabled:true,...dailyClock(),retain_days:30,warn_hours:36};
  const revision=useRef(0);
  function reset(value?:Sheet){
    revision.current++;setSheet(value);setHistory(undefined);setDays(initial.retain_days);confirm(false);
  }
  return <section className="panel form-panel">
    <h2>{tr("Ziel hinzufügen")}</h2>
    {!reconnect&&devices.length>0&&<p>{tr("Wähle ein eigenes Gerät oder einen S3-Speicher außerhalb dieses Servers.")}</p>}
    {devices.length===0&&!reconnect&&<p>{tr("Du brauchst einen S3-Speicher außerhalb dieses Servers. Der Zugang muss Dateien lesen, schreiben und löschen und den ganzen Bucket auflisten dürfen.")}</p>}
    <details open={reconnect} onToggle={event=>{if(!event.currentTarget.open)reset();}}>
      <summary>{tr("Vorhandenes Ziel mit Rettungsblatt verbinden")}</summary>
      <SheetInput onSheet={reset} readKey={(address,port,done)=>void send<Pin>({action:"host_key",address,port},done)}/>
      {sheet && (!history ? <button className="primary" disabled={busy} onClick={()=>{
        const version=revision.current;
        void send<History>({action:"inspect",sheet},data=>{if(revision.current===version)setHistory(data);});
      }}>{tr("Stände prüfen")}</button> : <form className="backup-fields" onSubmit={e=>{
        e.preventDefault();
        const data=new FormData(e.currentTarget);
        if(confirmed)void send({action:"reconnect",sheet,name:targetName(sheet.target),review:history,policy:policy(data,initial.zone),locations:data.has("locations")||undefined},close);
      }}>
        <p><strong>{targetName(sheet.target)}</strong> · {history.count} {tr(history.count===1?"Sicherungsstand":"Stände")}</p>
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
      if(kind==="sftp"&&!pin&&"kind" in target){
        const {address,port}=target;
        void send<Pin>({action:"host_key",address,port},key=>{if(current===revision.current)setPin({...key,address,port});});
      }else if(!checked)void send<Check>({action:"check",target},result=>{
        if(current!==revision.current)return;
        if(!result.checked){setDetail(result.detail??"");return;}
        setFree(result.free);setChecked(true);setDetail(undefined);
      });
      else void send({action:"add",name:data.get("name")||targetName(target),target,policy:policy(data,initial.zone),locations:data.has("locations")||undefined},close);
    }}>
      <KindSelect devices={devices} kind={kind} change={k=>{changed();setPin(undefined);setPasted(undefined);setKind(k);}}/>
      <label>{tr("Name des Ziels")}<input name="name" required={kind==="s3"} autoComplete="off"/>
        <small>{tr("Wähle selbst einen Namen, damit du das Ziel wiedererkennst.")}</small></label>
      <div className="backup-connection" onChange={event=>{
        changed();
        const field=event.target;
        if(field instanceof HTMLInputElement&&["address","endpoint"].includes(field.name)){
          const parsed=deviceAddress(field.value);
          if(parsed&&parsed.kind!==kind&&devices.includes(parsed.kind)){
            setPin(undefined);setPasted(parsed);setKind(parsed.kind);
          }
        }
      }}>
        {kind==="s3"&&devices.length>0&&<small>{tr("Der S3-Zugang muss Dateien lesen, schreiben und löschen und den ganzen Bucket auflisten dürfen.")}</small>}
        {kind==="s3"?<TargetFields/>:<DeviceFields key={kind} kind={kind} initial={pasted} pin={pin} reset={()=>setPin(undefined)}/>}
      </div>
      {detail!==undefined&&<p role="alert">{tr("Verbindung fehlgeschlagen")}<br/>{detail}</p>}
      {checked&&<>
        <strong role="status" className="backup-ok"><CheckCircle2 size={18}/>{tr("Verbindung geprüft. Wenn der Zeitplan aktiv ist, startet die erste Sicherung beim Speichern.")}</strong>
        {free!=null&&<small>{tr("Frei:")} {free>=1e12?(free/1e12).toLocaleString(uiLanguage(),{maximumFractionDigits:1})+" "+tr("TB"):bytes(free)}</small>}
        <Schedule value={initial}/>
        {locations&&<Locations defaultChecked/>}
      </>}
      <div className="inline-actions">
        <button className="primary" disabled={busy}>{kind==="sftp"&&!pin?tr("Geräteschlüssel lesen"):tr(checked?"Speichern":"Verbindung prüfen")}</button>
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
  const [pin,setPin]=useState<Pin>();
  const [confirmed,confirm]=useState(false);
  const clear=()=>{setForm(undefined);setPin(undefined);confirm(false);};
  const delayed=item.phase==="quota"?tr("Sicherung verschoben. Das Kontingent im Cluster reicht für den Sicherungspod nicht aus."):
    item.phase==="full"?tr("Sicherung verschoben. Auf dem Knoten der App fehlt Platz für die Sicherung."):
    item.phase==="deferred"?tr("Sicherung verschoben. Der Server ist noch nicht bereit."):"";
  const reserve=item.kind&&item.kind!=="s3"?"Die Sicherung ist fehlgeschlagen. Prüfe den Speicherplatz und den Zugang am Gerät.":"Die Sicherung ist fehlgeschlagen. Prüfe den Speicherplatz und den Zugang beim Anbieter.";
  const issue=delayed|| (item.failed?tr(item.error||reserve):"");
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
    {item.failed&&item.retrying&&!!item.retry&&item.retry>Date.now()/1000&&<small>{tr("Nächster Versuch")} · {when(item.retry)}</small>}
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
      <div><dt>{tr("Nächste Sicherung")}</dt><dd>{item.policy.enabled?when(Math.max(item.next,item.retry||0)):tr("Pausiert")}</dd></div>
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
      const data=new FormData(e.currentTarget);
      const {access,secret}=original.kind&&original.kind!=="s3"
        ?{access:data.get("access"),secret:data.get("secret")}:destination(data);
      void send({action:"credentials",...editing,access,secret,host_key:pin?.host_key},clear);
    }}>
      <p>{tr("Gib den neuen Zugang für dieselbe Ablage ein. Drucke danach ein neues Rettungsblatt.")}</p>
      {pin?<><ConfirmKey pin={pin} confirm={confirm}/>{confirmed&&<DeviceAccess/>}</>:original.kind==="smb"?<DeviceAccess/>:<TargetFields credentials/>}
      <div className="inline-actions"><button className="primary" disabled={locked}>{tr("Speichern")}</button>
        <button type="button" className="secondary" onClick={clear}>{tr("Abbrechen")}</button></div>
    </form>:edit==="remove"?<div>
      <p>{item.kind&&item.kind!=="s3"?tr("Dieses Ziel entfernen? Die Kopien auf dem Gerät bleiben erhalten. Für den Zugriff brauchst du das Rettungsblatt und den Gerätezugang."):tr("Dieses Ziel entfernen? Die Kopien beim Anbieter bleiben erhalten. Für den Zugriff brauchst du das Rettungsblatt.")}</p>
      <div className="inline-actions">
        <button className="secondary" disabled={locked} onClick={()=>send({action:"remove",...editing})}>{tr("Ziel entfernen")}</button>
        <button className="secondary" onClick={clear}>{tr("Abbrechen")}</button>
      </div></div>:<div className="inline-actions">
        <button className="secondary" disabled={locked} onClick={()=>setForm({edit:"policy",target:item})}><CalendarClock size={16}/>{tr("Zeitplan ändern")}</button>
        <button className="secondary" disabled={locked} onClick={()=>{
          if(item.kind==="sftp")void send<Pin>({action:"host_key",id:item.id},key=>{setPin(key);setForm({edit:"credentials",target:item});});
          else setForm({edit:"credentials",target:item});
        }}>{tr("Zugang ändern")}</button>
        <button className="text-button" disabled={locked} onClick={()=>setForm({edit:"remove",target:item})}>{tr("Ziel entfernen")}</button>
      </div>}
    <div className="backup-paper">
      <h3><ShieldCheck size={18}/>{tr("Rettungsblatt")}</h3>
      <p>{warning()}</p>
      {item.kind&&item.kind!=="s3"&&<small>{deviceNote()}</small>}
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
  const [adding,setAdding]=useState<"new"|"reconnect">();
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
      else if(body.action!=="check"&&body.action!=="host_key"&&body.action!=="inspect")setStatus(response);
      complete?.(response);
    }catch(e){setError((e as Error).message);}
    finally{generation.current++;pending.current=false;setBusy(false);}
  };
  if(!active)return null;
  return <div className="backup-page">
    {status?.storage_locations&&<StorageFolders/>}
    {(error||readError)&&<p className="error" role="alert">{error||readError}</p>}
    {!status?!error&&!readError&&<p role="status">{tr("Sicherungsstand wird geladen …")}</p>:
      status.waiting&&status.cluster?<p>{tr("Der Update-Dienst antwortet gerade nicht. Versuche es in ein paar Minuten erneut. Hilft das nicht, muss nachsehen, wer den Cluster betreut.")}</p>:
      status.waiting?<><p>{tr("Die Sicherung braucht den Update-Dienst, und der antwortet gerade nicht. Am Server starten:")}</p>
        <UpdateCommand/></>:
      !status.available?<p>{tr("Für die Serversicherung fehlt der Update-Dienst.")}</p>:
      adding?<NewTarget devices={status.devices} locations={status.storage_locations} reconnect={adding==="reconnect"} busy={busy} send={send} close={()=>setAdding(undefined)}/>:<>
        {status.cluster&&<p>{tr("Zum Zurückholen brauchst du eine frische Installation mit Docker. In einem Cluster kannst du die Sicherung nicht zurückholen.")}</p>}
        {!status.targets.length&&<section className="panel form-panel">
          <h2>{tr("Dein Server sichert sich gerade nicht.")}</h2>
          <p>{reconnectHint()}</p>
          <button className="secondary" disabled={busy} onClick={()=>setAdding("reconnect")}>{tr("Ziel mit Rettungsblatt verbinden")}</button>
          <p>{tr("Mit einer verschlüsselten Kopie außerhalb des Servers kannst du Lumen auf einem neuen Rechner zurückholen.")}</p>
        </section>}
        {status.targets.map(item=><TargetRow key={item.id} item={item} locations={status.storage_locations} busy={busy} send={send}/>)}
        <LeftOut left={status.targets.flatMap(item=>item.left??[])}/>
        <button className={status.targets.length?"secondary":"primary"} disabled={busy} onClick={()=>setAdding("new")}>
          <Plus size={16}/>{tr("Ziel hinzufügen")}</button>
        <details><summary>{tr("Was gehört zur Sicherung?")}</summary>
          <p>{tr("Lumen sichert Konten, Datenbank, Gerätesicherungen und Dateien auf dem Server. Was in deinen Speicherorten liegt, kommt nur bei einem Ziel mit, bei dem du es einschaltest; was ein Zurückholen auf diesen Server gebracht hat, ist immer dabei. Geöffnete Arbeitskopien können sich während der Sicherung ändern.")}</p>
          <p>{tr("Zum Zurückholen brauchst du eine frische Installation mit Docker in der aktuellen Version. Öffne ihren Einrichtungslink. Halte dein Rettungsblatt bereit.")}</p>
        </details>
      </>}
    {busy&&<small role="status">{tr("Bitte warten …")}</small>}
  </div>;
}
