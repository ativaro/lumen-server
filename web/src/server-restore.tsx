import {useEffect, useState} from "react";
import {ArrowLeft, Check, Database, HardDriveDownload} from "lucide-react";
import {api, serverConfigured} from "./api";
import {tr, locale} from "./i18n";
import {LeftOut, reconnectHint, SheetInput, targetName, type Pin, type Sheet} from "./backup-sheet";
import {bytes} from "./chat-links";
import {UpdateCommand} from "./update-setup";

type Stand = {id:string; time:string; size:number; missing:number; version:string; compatible:boolean; left?:string[]};
type State = {available:boolean; waiting?:boolean; running:boolean; error?:string};

// An empty server has no account to update it with, and with one it is no longer empty.
const UPDATE = `sudo /srv/lumen/lumen updates check
sudo /srv/lumen/lumen updates download
sudo /srv/lumen/lumen updates install
sudo /srv/lumen/lumen link`;

function call<T>(token:string, body:object) {
  return api<T>("/auth/restore",{token,...body},"POST",undefined,{untimed:true});
}

export function useRestore(token:string, done:()=>void) {
  const [state,setState]=useState<State>();
  const [open,setOpen]=useState(false);
  const running=Boolean(state?.running);
  useEffect(()=>{
    if(!token)return;
    let gone=false, timer:ReturnType<typeof setTimeout>;
    async function check(){
      try {
        if(running){
          if(await serverConfigured()){if(!gone)done();return;}
        }
        const reply=await call<State>(token,{action:"availability"});
        if(gone)return;
        if(!running || reply.available){
          setState(reply);
          if(reply.running||reply.error)setOpen(true);
          if(!reply.running&&!reply.waiting)return;
        }
      } catch (e) {
        // The web service and API both restart. Never repeat the accepted POST.
        if(!running){
          if(gone)return;
          const status=(e as {status?:number}).status;
          if(status&&status<500){setState(undefined);return;}
          setState({available:false,running:false,waiting:true});
        }
      }
      if(!gone)timer=setTimeout(check,2000);
    }
    void check();
    return ()=>{gone=true;clearTimeout(timer);};
  },[token,running]);
  return {
    notice:running && !token && <p role="status">{reconnectHint()}{" "}
      <a className="secondary" href="/?app=settings&section=server-backup">{tr("Zur Serversicherung")}</a>
    </p>,
    choice:state?.waiting ? <div className="restore-wait">
      <p role="status">{tr("Zum Zurückholen aus einer Sicherung muss der Update-Dienst laufen. Sobald er läuft, erscheint die Auswahl hier.")}</p>
      <details><summary>{tr("Er startet nicht von selbst?")}</summary><UpdateCommand/></details>
    </div> : state?.available && <button type="button" className="secondary wide restore-choice" onClick={()=>setOpen(true)}>
      <HardDriveDownload size={18}/>{tr("Aus einer Sicherung zurückholen")}
    </button>,
    panel:open && <ServerRestore token={token} state={state} close={()=>setOpen(false)}
      started={()=>setState({available:true,running:true})}/>
  };
}

function StandDetails({stand,names}:{stand: Stand;names?:string[]}) {
  const date=new Date(stand.time);
  return <span className="stand-details">
    <strong><time dateTime={stand.time}>{date.toLocaleString(locale(),{dateStyle:"long",timeStyle:"short"})}</time></strong>
    <small>{bytes(stand.size)} · {tr("Version")} {stand.version}</small>
    {!stand.compatible && <small>{tr("Dieser Stand ist neuer. Aktualisiere zuerst den Server.")}</small>}
    {stand.missing>0 ? <span className="backup-warning">{names ? tr("Das fehlt oder ist beschädigt") : <>{tr("Lücken")} · {stand.missing}</>}
      {names&&<span>{names.map(item=><small key={item}>{tr(item)}</small>)}</span>}</span>
      : <small>{tr("Keine bekannten Lücken.")}</small>}
    <LeftOut left={stand.left}/>
  </span>;
}

function ServerRestore({token,state,close,started}:{token:string;state?:State;close:()=>void;started:()=>void}) {
  const [sheet,setSheet]=useState<Sheet>();
  const [list,setList]=useState<Stand[]>();
  const [selected,select]=useState<Stand>();
  const [review,setReview]=useState<string[]>();
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState("");
  useEffect(()=>{if(state?.error)setError(tr(state.error));},[state?.error]);
  // Nothing reviewed for one sheet or snapshot survives into the next attempt.
  function reset(){setSheet(undefined);setList(undefined);select(undefined);setReview(undefined);}
  const step=review?3:list?2:sheet?1:0;
  const labels=[tr("Rettungsblatt"),tr("Sicherungsziel"),tr("Sicherungsstand"),tr("Prüfen")];
  useEffect(()=>{document.querySelector<HTMLElement>(".restore-form h2")?.focus();},[step,state?.running]);
  async function submit(){
    if(busy || !sheet)return;
    setError("");setBusy(true);
    try {
      if(review&&selected){
        await call(token,{action:"restore",sheet,id:selected.id});
        reset();started();
      }else if(list&&selected){
        setReview(await call<string[]>(token,{action:"details",sheet,id:selected.id}));
      }else{
        setList(await call<Stand[]>(token,{action:"list",sheet}));
      }
    }catch(e){
      if(review && !(e as {status?:number}).status){reset();started();}
      else setError((e as Error).message);
    }finally{setBusy(false);}
  }
  return <div className="restore-form">
    <h2 tabIndex={-1}>{tr("Aus einer Sicherung zurückholen")}</h2>
    {state?.running?<div role="status">
      <strong>{tr("Lumen holt die Sicherung gerade zurück.")}</strong>
      <p>{reconnectHint()}</p>
      <p>{tr("Du kannst den Browser schließen. Nach dem Neustart meldest du dich mit dem Passwort vom Zeitpunkt der Sicherung an.")}</p>
    </div>:<>
      <ol className="restore-steps">{labels.map((label,i)=><li key={label} aria-current={i===step?"step":undefined}>
        <span>{i<step?<Check size={14}/>:i+1}</span>{label}</li>)}</ol>
      {!sheet ? <>
        <p>{tr("Wähle das Blatt, das du beim Einrichten der Serversicherung gespeichert hast. Mit einem Ausdruck kannst du die Angaben auch abtippen.")}</p>
        <SheetInput onSheet={value=>{setError("");reset();setSheet(value);}} readKey={(address,port,done)=>{
          setError("");setBusy(true);
          void call<Pin>(token,{action:"host_key",address,port}).then(done,e=>setError((e as Error).message)).finally(()=>setBusy(false));
        }}/>
      </>:<>
        <div className="backup-place"><Database size={20}/><span><strong>{targetName(sheet.target)}</strong>
          <small>{"kind" in sheet.target?<>{sheet.target.kind.toUpperCase()} · {sheet.target.port} · {sheet.target.kind==="smb"&&sheet.target.share+"/"}{sheet.target.prefix}</>:<>{sheet.target.endpoint} · {sheet.target.region}</>}</small></span></div>
        {review&&selected ? <>
          <StandDetails stand={selected} names={review}/>
          <h3>{tr("Bevor du beginnst")}</h3>
          <ul>
            <li>{tr("Schalte den bisherigen Server ab. Der neue Server muss leer sein und genügend freien Platz haben.")}</li>
            <li>{tr("Fehlen Speicherorte in diesem Stand oder reicht der Platz nicht für ihre Dateien, holt Lumen alles andere zurück. Diese Speicherorte brauchen dann weiter ihren Bucket oder Ordner.")}</li>
            <li>{tr("Änderungen nach diesem Stand fehlen. Es gelten wieder die Passwörter, Wiederherstellungscodes und Geräte vom Zeitpunkt der Sicherung.")}</li>
            <li>{tr("Geplante Sendungen und Routinen bleiben angehalten. Prüfe sie vor dem nächsten Start.")}</li>
          </ul>
          <button className="primary" disabled={busy} onClick={submit}>{tr("Jetzt zurückholen")}</button>
        </>:list?.length ? <>
          <fieldset><legend>{tr("Welchen Stand möchtest du zurückholen?")}</legend>
            {list.map(stand=><label key={stand.id} className="backup-option">
              <input name="stand" type="radio" disabled={busy||!stand.compatible} checked={selected===stand} onChange={()=>select(stand)}/>
              <StandDetails stand={stand}/></label>)}
          </fieldset>
          {list.some(stand=>!stand.compatible) && <>
            <p>{tr("Für einen neueren Stand aktualisierst du diesen Server ohne Konto, mit diesen Befehlen einzeln am Server. Jeder Befehl wartet, bis sein Schritt fertig ist. Der letzte zeigt den Einrichtungslink: Öffne ihn danach neu.")}</p>
            <code>{UPDATE}</code>
          </>}
          <button className="primary" disabled={busy||!selected} onClick={submit}>{tr("Weiter")}</button>
        </>:<>
          {list && <p role="status">{tr("Kein lesbarer Stand gefunden. Versuche es noch einmal. Bleibt die Liste leer, prüfe, ob du das richtige Blatt gewählt hast.")}</p>}
          <p>{sheet.format===2?tr("Prüfe die Adresse und den Ordner auf dem Blatt, bevor du die Stände abrufst."):tr("Prüfe die Adresse und den Bucket auf dem Blatt, bevor du die Stände abrufst.")}</p>
          <button className="primary" disabled={busy} onClick={submit}>{tr("Stände anzeigen")}</button>
        </>}
      </>}
      {busy&&<small role="status">{tr("Lumen prüft den Speicher …")}</small>}
      {error&&<p role="alert" className="error">{error}</p>}
      <button className="text-button" disabled={busy} onClick={()=>{
        setError("");
        if(review)setReview(undefined);
        else if(list){setList(undefined);select(undefined);}
        else if(sheet)setSheet(undefined);
        else close();
      }}><ArrowLeft size={16}/>{tr(sheet?"Zurück":"Konto erstellen")}</button>
    </>}
  </div>;
}
