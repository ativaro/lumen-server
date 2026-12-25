/** Known services (`server/service_directory.json`): the list, and one entry's way from nothing to a signed-in
 * connection. What is special about a service is in its entry; nothing here names one. */
import {useCallback,useEffect,useRef,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';
import {ClientFields,RedirectAddress,useSignIn} from './mcp-login';
import './service-setup.css';

type Step={text:string;link?:string;label?:string;copy?:'redirect'};
export type ServiceEntry={id:string;title:string;about:string;app?:string;connect?:string;url:string;scopes:string[];https:boolean;steps:Step[]|null;missing:string[];unfinished:string|null};
type Directory={redirect:string;may_allow:boolean;entries:ServiceEntry[]};
export type Connected={id:string;title:string};
/** For a service without steps of its own that still wants a client from the person. */
const plainSteps:Step[]=[{text:'Dieser Dienst verlangt, dass du dort selbst eine Kennung für Lumen anlegst. Trage dabei diese Rücksprungadresse ein und danach Kennung und Geheimnis hier.',copy:'redirect'}];

/** The directory, read while `wanted`; `load` reads it again. */
export function useDirectory(wanted=true) {
  const [directory,setDirectory]=useState<Directory|null>(null),[error,setError]=useState('');
  const load=useCallback(async()=>{
    try{const value=await api<Directory>('/services/directory');setDirectory(Array.isArray(value.entries)?value:null);setError('');}
    catch(cause){setError((cause as Error).message);}
  },[]);
  useEffect(()=>{if(wanted)void load();},[wanted,load]);
  return {directory,error,load};
}

export function ServiceList({entries,onPick}:{entries:ServiceEntry[];onPick:(entry:ServiceEntry)=>void}) {
  const [query,setQuery]=useState('');
  const sought=query.trim().toLocaleLowerCase();
  const shown=entries.filter(entry=>(tr(entry.title)+' '+tr(entry.about)).toLocaleLowerCase().includes(sought));
  return <div className="service-list">
    <label>{tr('Dienst suchen')}<input type="search" value={query} autoComplete="off" onChange={event=>setQuery(event.target.value)}/></label>
    {shown.map(entry=><div className="list-row" key={entry.id}>
      <span><strong>{tr(entry.title)}</strong><small>{tr(entry.about)}</small></span>
      <button type="button" className="secondary" aria-label={tr('{0} verbinden').replace('{0}',()=>tr(entry.title))} onClick={()=>onPick(entry)}>{tr('Verbinden')}</button>
    </div>)}
    {!shown.length&&<p className="muted" role="status">{tr('Kein Dienst mit diesem Namen.')}</p>}
  </div>;
}

/** Targets the server may reach, the connection, the sign-in; then `onReady` gets the connection. It holds no
 * form, so it may stand inside one. */
export function ServiceSetup({entry,directory,reload,onReady,onClose}:{entry:ServiceEntry;directory:Directory;reload:()=>Promise<void>;onReady:(connection:Connected)=>Promise<void>;onClose:()=>void}) {
  const [identity,setIdentity]=useState(''),[signedIn,setSignedIn]=useState(false);
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  const title=tr(entry.title);
  async function run(action:()=>Promise<void>) {
    setBusy(true);setError('');
    try{await action();}catch(cause){setError((cause as Error).message);}finally{setBusy(false);}
  }
  const allow=()=>run(async()=>{for(const origin of entry.missing)await api('/services/origins',{origin});await reload();});
  const begin=()=>run(async()=>{
    if(entry.unfinished){setIdentity(entry.unfinished);return;}
    const id=crypto.randomUUID();
    // The apps use it; runs get no raw tools of it (`allow_tools`).
    await api('/services/mcp',{id,revision:0,title,url:entry.url,oauth:true,headers:{},scopes:entry.scopes,allow_tools:false});
    setIdentity(id);
  });
  const finish=()=>run(()=>onReady({id:identity,title}));
  return <section className="service-setup" aria-label={title}>
    <h4>{title}</h4>
    <p className="muted">{tr(entry.about)}</p>
    {entry.https&&!directory.redirect.startsWith('https://')&&<p className="error" role="alert">{tr('Dieser Dienst nimmt nur eine Adresse mit https an. Diese Lumen-Adresse beginnt nicht so: Bitte deine Serververwaltung, https einzurichten.')}</p>}
    {entry.missing.length>0?<>
      <p>{tr(directory.may_allow?'Dafür muss Lumen diese Adressen erreichen dürfen:':'Dafür muss Lumen diese Adressen erreichen dürfen. Bitte deine Serververwaltung, sie unter Einstellungen → Dienstzugänge → „Erlaubte Dienstziele verwalten“ zu erlauben:')}</p>
      <ul>{entry.missing.map(origin=><li key={origin}><code>{origin}</code></li>)}</ul>
      {directory.may_allow?<button type="button" className="primary" disabled={busy} onClick={()=>void allow()}>{tr('Adressen erlauben')}</button>
        :<button type="button" className="secondary" disabled={busy} onClick={()=>void run(reload)}>{tr('Erneut prüfen')}</button>}
    </>:!identity?<>
      <p>{tr('Gleich meldest du dich beim Dienst an und erlaubst Lumen den Zugriff. Dein Passwort bleibt beim Dienst.')}</p>
      <button type="button" className="primary" disabled={busy} onClick={()=>void begin()}>{tr('Anmeldung beginnen')}</button>
    </>:signedIn?<>
      <p role="status">{tr(busy?'Wird verbunden …':'Angemeldet.')}</p>
      {error&&<button type="button" className="primary" disabled={busy} onClick={()=>void finish()}>{tr('Noch einmal versuchen')}</button>}
    </>:<GuidedSignIn identity={identity} steps={entry.steps??plainSteps} redirect={directory.redirect} onReady={async()=>{setSignedIn(true);await finish();}}/>}
    {error&&<p className="error" role="alert">{error}</p>}
    <button type="button" className="text-button" onClick={onClose}>{tr(identity?'Später weitermachen':'Abbrechen')}</button>
  </section>;
}

/** The usual sign-in of a connection (`useSignIn`), an own client asked for one step at a time. */
function GuidedSignIn({identity,steps,redirect,onReady}:{identity:string;steps:Step[];redirect:string;onReady:()=>Promise<void>}) {
  const {flow,error,starting,start}=useSignIn(identity,onReady);
  const [at,setAt]=useState(0),[own,setOwn]=useState(false);
  const fields=useRef<HTMLDivElement>(null),started=useRef(false);
  useEffect(()=>{if(!started.current){started.current=true;void start();}},[]);
  const status=flow?.status,refused=status==='failed'&&!!flow?.redirect;
  const reuse=!own&&status==='client_required'?flow?.reuse??[]:[];
  const entering=own||status==='client_required'||refused;
  const over=!!error||status==='expired'||status==='cancelled'||status==='failed'&&!refused;
  const step=steps[at],last=at===steps.length-1;
  function send() {
    const inputs=[...fields.current!.querySelectorAll('input')];
    if(!inputs.every(input=>input.reportValidity()))return;
    const [client_id,client_secret]=inputs.map(input=>input.value);
    // Never retain the secret in the DOM after submission.
    inputs.forEach(input=>{input.value='';});
    setOwn(false);void start({client_id,client_secret});
  }
  return <div className="service-sign-in">
    {!entering&&<>
      {flow?.url&&<a className="button primary" href={flow.url} target="_blank" rel="noopener noreferrer">{tr('Jetzt anmelden')} ↗</a>}
      {!error&&<p role="status">{tr(status==='waiting'?'Melde dich im neuen Tab an und erlaube den Zugriff. Diese Seite merkt selbst, wenn du fertig bist.':over?'Die Anmeldung hat nicht geklappt.':'Anmeldung wird vorbereitet …')}</p>}
      {over&&<button type="button" className="primary" disabled={starting} onClick={()=>void start()}>{tr('Noch einmal versuchen')}</button>}
      {status==='waiting'&&flow?.redirect&&<button type="button" className="text-button" onClick={()=>{setAt(steps.length-1);setOwn(true);}}>{tr('Andere Kennung eintragen')}</button>}
    </>}
    {reuse.length>0?<>
      <p>{tr('Bei {0} ist schon eine Kennung von dir hinterlegt. Du musst dich dort nur noch anmelden.').replace('{0}',()=>new URL(flow!.issuer!).host)}</p>
      {reuse.map(other=><button key={other.id} type="button" className="primary" disabled={starting} onClick={()=>void start({reuse:other.id})}>{tr('Mit der Kennung aus „{0}“ anmelden').replace('{0}',()=>other.title)}</button>)}
      <button type="button" className="text-button" onClick={()=>setOwn(true)}>{tr('Andere Kennung eintragen')}</button>
    </>:entering&&<>
      {refused&&<p className="error" role="alert">{tr('Anmeldung nicht abgeschlossen. Prüfe Kennung, Geheimnis, Rücksprungadresse und Zielzulassung und trage die Kennung neu ein.')}</p>}
      {steps.length>1&&<p className="muted">{tr('Schritt {0} von {1}').replace('{0}',String(at+1)).replace('{1}',String(steps.length))}</p>}
      <p role="status">{tr(step.text)}</p>
      {step.link&&<a className="button secondary" href={step.link} target="_blank" rel="noopener noreferrer">{tr(step.label!)} ↗</a>}
      {step.copy==='redirect'&&<RedirectAddress address={redirect}/>}
      {last&&<div className="service-client" ref={fields} onKeyDown={event=>{if(event.key==='Enter'&&event.target instanceof HTMLInputElement){event.preventDefault();send();}}}>
        <ClientFields form="service-client"/>
        <button type="button" className="primary" disabled={starting} onClick={send}>{tr('Mit dieser Kennung anmelden')}</button>
      </div>}
      {steps.length>1&&<div className="service-steps">
        {at>0&&<button type="button" className="secondary" onClick={()=>setAt(at-1)}>{tr('Zurück')}</button>}
        {!last&&<button type="button" className="primary" onClick={()=>setAt(at+1)}>{tr('Erledigt, weiter')}</button>}
      </div>}
    </>}
    {error&&<p className="error" role="alert">{error}</p>}
  </div>;
}

/** An app's own way in: one button for each entry that names the app, its steps in place, and then the app
 * takes the connection. */
export function ServiceConnect({app,onConnected}:{app:'mail'|'calendar'|'contacts';onConnected:(connection:Connected)=>Promise<void>}) {
  const {directory,error,load}=useDirectory();
  const [open,setOpen]=useState('');
  const entries=directory?.entries.filter(entry=>entry.app===app)??[];
  const entry=entries.find(item=>item.id===open);
  return <div className="service-connect">
    {entry?<ServiceSetup entry={entry} directory={directory!} reload={load} onClose={()=>setOpen('')} onReady={async connection=>{await onConnected(connection);setOpen('');}}/>
      :entries.map(item=><button key={item.id} type="button" className="primary" onClick={()=>{setOpen(item.id);void load();}}>{tr(item.connect!)}</button>)}
    {error&&<p className="error" role="alert">{error}</p>}
  </div>;
}
