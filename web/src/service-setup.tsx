/** Known services (`server/service_directory.json`): the list, and one entry's way from nothing to a finished
 * connection. What is special about a service is in its entry; nothing here names one. */
import {useCallback,useEffect,useRef,useState,type KeyboardEvent,type ReactNode} from 'react';
import {api} from './api';
import {tr} from './i18n';
import {ClientFields,CopyValue,MainAddress,RedirectAddress,useSignIn} from './mcp-login';
import './service-setup.css';

type Step={text:string;link?:string;label?:string;copy?:'redirect';values?:{label:string;value:string}[];secret?:boolean};
/** What a connection that was never finished says about itself; the guide saves over it. */
type Saved={id:string;revision:number;origin:string};
/** `address`: the service runs under the person's own address, which fills `{}` in `url`. `key`: it takes a key in
 * one header instead of a sign-in. */
export type ServiceEntry={id:string;title:string;about:string;notice?:string|null;app?:string;connect?:string;url:string;scopes?:string[];apis?:string[];before?:Step;https:boolean;steps:Step[]|null;missing:string[];unfinished:string|null;connected:boolean;
  address?:{text:string;example:string};key?:{text:string;header:string;prefix:string};saved?:Saved|null;token_auth?:string|null};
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
      {entry.connected?<small className="muted">{tr('Zugang gespeichert')}</small>
        :<button type="button" className="secondary" aria-label={tr('{0} verbinden').replace('{0}',()=>tr(entry.title))} onClick={()=>onPick(entry)}>{tr('Verbinden')}</button>}
    </div>)}
    {!shown.length&&<p className="muted" role="status">{tr('Kein Dienst mit diesem Namen.')}</p>}
  </div>;
}

/** The entry's address for what the person typed. Without a scheme https is meant; an address that already holds
 * the service's path, as copied from the service, is not given it twice. */
function serviceAddress(template:string,typed:string):string|null {
  const text=typed.trim();
  // Chromium takes a host with spaces and writes them as %20.
  if(/\s/.test(text))return null;
  let url:URL;
  try{url=new URL(text.includes('://')?text:'https://'+text);}catch{return null;}
  if(!/^https?:$/.test(url.protocol)||url.username||url.password||url.search||url.hash)return null;
  const end=template.slice(2).replace(/\/$/,''),path=url.pathname.replace(/\/+$/,'');
  if(path.includes(end+'/'))return url.origin+path;
  return template.replace('{}',url.origin+(path.endsWith(end)?path.slice(0,-end.length):path));
}
const allowedOrigins=async()=>(await api<{origin:string}[]>('/services/origins')).map(row=>row.origin);
/** The address of a sign-in as the server compares it with the allowed ones (small host, no default port); "" while
 * it is none. */
export const signInAddress=(typed:string)=>{try{const url=new URL(typed.trim());return url.protocol==='https:'?url.href:'';}catch{return '';}};
/** The target of that address while it is not among the allowed ones; "" where nothing is missing or `allowed` is not read yet. */
export const missingSignIn=(typed:string,allowed:string[]|null)=>{const url=signInAddress(typed),origin=url&&new URL(url).origin;return origin&&allowed&&!allowed.includes(origin)?origin:'';};

/** Targets the server may not reach yet: the administration allows them here, everyone else reads whom to ask. */
export function AllowAddresses({missing,mayAllow,busy,allow,recheck}:{missing:string[];mayAllow:boolean;busy:boolean;allow:()=>void;recheck:()=>void}) {
  return <>
    <p>{tr(mayAllow?'Dafür muss Lumen diese Adressen erreichen dürfen:':'Dafür muss Lumen diese Adressen erreichen dürfen. Bitte deine Serververwaltung, sie unter Einstellungen → Dienstzugänge → „Erlaubte Dienstziele verwalten“ zu erlauben:')}</p>
    <ul>{missing.map(origin=><li key={origin}><code>{origin}</code></li>)}</ul>
    {missing.some(origin=>origin.startsWith('http:'))&&<p>{tr('HTTP-Ziel erlauben: Verbindungen sind unverschlüsselt.')}</p>}
    {mayAllow?<button type="button" className="primary" disabled={busy} onClick={allow}>{tr('Adressen erlauben')}</button>
      :<button type="button" className="secondary" disabled={busy} onClick={recheck}>{tr('Erneut prüfen')}</button>}
  </>;
}

/** Where Lumen signs in before a call (OAuth 2.0 client credentials): the address and the scope, the same for a service
 * access and for a system of the Infrastructure app. ID and secret stay fields of each form. `children`: what is said
 * about the address, such as its missing approval. */
export function SignInFields({url,setUrl,scope,setScope,required,children}:{url:string;setUrl:(value:string)=>void;scope:string;setScope:(value:string)=>void;required:boolean;children?:ReactNode}) {
  return <>
    <label>{tr('Adresse der Anmeldung')}<input type="url" pattern="https://.*" value={url} required={required} maxLength={500} autoCapitalize="none" spellCheck={false}
      placeholder="https://login.example.com/oauth2/token" onChange={event=>setUrl(event.target.value)}/></label>
    {children}
    <label>{tr('Umfang (falls der Dienst einen verlangt)')}<input value={scope} maxLength={1000} autoCapitalize="none" spellCheck={false} onChange={event=>setScope(event.target.value)}/></label>
  </>;
}

/** Enter in a field does what the button below it does; there is no form here. */
const onEnter=(action:()=>void)=>(event:KeyboardEvent)=>{if(event.key==='Enter'){event.preventDefault();action();}};

/** What the entry asks for, targets the server may reach, the connection, the sign-in or the key; then `onReady`
 * gets the connection. It holds no form, so it may stand inside one. */
export function ServiceSetup({entry,directory,reload,onReady,onClose}:{entry:ServiceEntry;directory:Directory;reload:()=>Promise<void>;onReady:(connection:Connected)=>Promise<void>;onClose:()=>void}) {
  const [identity,setIdentity]=useState(''),[signedIn,setSignedIn]=useState(false);
  const [busy,setBusy]=useState(false),[error,setError]=useState('');
  // The address the connection gets; `editing` while the person is asked for it.
  const [target,setTarget]=useState(entry.address?'':entry.url),[editing,setEditing]=useState(!!entry.address);
  const [allowed,setAllowed]=useState<string[]|null>(null);
  const [written,setWritten]=useState<Saved|null>(null),[plain,setPlain]=useState(false);
  const addressField=useRef<HTMLInputElement>(null),keyField=useRef<HTMLInputElement>(null);
  const title=tr(entry.title);
  const saved=written??entry.saved??null;
  const origin=entry.address&&target?new URL(target).origin:'';
  const missing=origin&&allowed&&!allowed.includes(origin)?[origin,...entry.missing]:entry.missing;
  const unencrypted=target.startsWith('http:');
  async function run(action:()=>Promise<void>) {
    // Enter in a field asks no button whether it is locked.
    if(busy)return;
    setBusy(true);setError('');
    try{await action();}catch(cause){setError((cause as Error).message);}finally{setBusy(false);}
  }
  const recheck=async()=>{await reload();if(entry.address)setAllowed(await allowedOrigins());};
  const allow=()=>run(async()=>{
    for(const origin of missing)await api('/services/origins',origin.startsWith('http:')?{origin,allow_plaintext:true}:{origin});
    await recheck();
  });
  const address=()=>run(async()=>{
    const url=serviceAddress(entry.url,addressField.current!.value);
    if(!url)throw new Error(tr('Das ist keine Adresse eines Dienstes. Trag sie so ein wie im Beispiel.'));
    if(!entry.key&&url.startsWith('http:'))throw new Error(tr('Bei diesem Dienst meldest du dich an, und das geht nur mit einer Adresse mit https.'));
    setAllowed(await allowedOrigins());setTarget(url);setPlain(false);setEditing(false);
  });
  const save=(id:string,revision:number,body:object)=>api<{revision:number}>('/services/mcp',{id,revision,title,...body});
  const begin=()=>run(async()=>{
    if(!entry.address&&entry.unfinished){setIdentity(entry.unfinished);return;}
    const id=saved?.id??crypto.randomUUID();
    // An app's connection gives runs no raw tools of it; any other is for tasks, and the guide says so first.
    await save(id,saved?.revision??0,{url:target,oauth:true,headers:{},scopes:entry.scopes,allow_tools:!entry.app,entry:entry.address?entry.id:undefined});
    setIdentity(id);
  });
  // Saved without the tools switch, asked, and only then switched on: a wrong key reaches no task.
  const connect=()=>run(async()=>{
    const field=keyField.current!,key=entry.key!;
    let value=field.value.trim();
    // Never retain the key in the DOM after submission.
    field.value='';
    // Copied with the word in front that Lumen puts there itself.
    if(value.toLowerCase().startsWith(key.prefix.toLowerCase()))value=value.slice(key.prefix.length).trim();
    if(!value)throw new Error(tr('Bitte zuerst den Schlüssel einfügen.'));
    const id=saved?.id??crypto.randomUUID();
    const {revision}=await save(id,saved?.revision??0,{url:target,headers:{[key.header]:key.prefix+value},oauth:false,allow_plaintext:unencrypted,allow_tools:false,entry:entry.id});
    setWritten({id,revision,origin:new URL(target).origin});
    try{await api('/services/mcp/'+id+'/check',{});}
    catch{throw new Error(tr('Der Dienst hat nicht geantwortet oder den Schlüssel nicht angenommen. Prüfe Adresse und Schlüssel.'));}
    await save(id,revision,{allow_tools:true});
    await onReady({id,title});
  });
  const finish=()=>run(()=>onReady({id:identity,title}));
  return <section className="service-setup" aria-label={title}>
    <h4>{title}</h4>
    <p className="muted">{tr(entry.about)}</p>
    {entry.notice&&<p>{tr(entry.notice)}</p>}
    {entry.https&&!directory.redirect.startsWith('https://')&&<p className="error" role="alert">{tr('Dieser Dienst nimmt nur eine Adresse mit https an. Diese Lumen-Adresse beginnt nicht so: Bitte deine Serververwaltung, https einzurichten.')}</p>}
    {editing?<>
      <label>{tr(entry.address!.text)}<input key={saved?.origin} ref={addressField} defaultValue={target||saved?.origin} placeholder={entry.address!.example} inputMode="url" autoComplete="off" spellCheck={false} maxLength={2000} onKeyDown={onEnter(()=>void address())}/></label>
      <button type="button" className="primary" disabled={busy} onClick={()=>void address()}>{tr('Weiter')}</button>
    </>:missing.length>0?<AllowAddresses missing={missing} mayAllow={directory.may_allow} busy={busy} allow={()=>void allow()} recheck={()=>void run(recheck)}/>:entry.key?<>
      {entry.before&&<StepText step={entry.before} redirect={directory.redirect}/>}
      <p>{tr('Mit dem Verbinden erlaubst du Lumen dauerhaft, alle Werkzeuge dieses Dienstes für deine persönlichen Aufträge zu verwenden, einschließlich Änderungen.')}</p>
      {unencrypted&&<label className="checkbox-label"><input type="checkbox" checked={plain} onChange={event=>setPlain(event.target.checked)}/>{tr('HTTP ohne Transportverschlüsselung ausdrücklich erlauben; Endpunkt, Header und Dienstinhalte können mitgelesen werden.')}</label>}
      <label>{tr(entry.key.text)}<input ref={keyField} type="password" autoComplete="new-password" spellCheck={false} maxLength={4096} onKeyDown={onEnter(()=>{if(!unencrypted||plain)void connect();})}/></label>
      <button type="button" className="primary" disabled={busy||unencrypted&&!plain} onClick={()=>void connect()}>{tr(busy?'Wird verbunden …':'Verbinden')}</button>
    </>:!identity?<>
      {entry.before&&<StepText step={entry.before} redirect={directory.redirect}/>}
      <p>{tr('Gleich meldest du dich beim Dienst an und erlaubst Lumen den Zugriff. Dein Passwort bleibt beim Dienst.')}</p>
      {!entry.app&&<p>{tr('Mit der Anmeldung erlaubst du Lumen dauerhaft, alle Werkzeuge dieses Dienstes für deine persönlichen Aufträge zu verwenden, einschließlich Änderungen.')}</p>}
      <button type="button" className="primary" disabled={busy} onClick={()=>void begin()}>{tr('Anmeldung beginnen')}</button>
    </>:signedIn?<>
      <p role="status">{tr(busy?'Wird verbunden …':'Angemeldet.')}</p>
      {error&&<button type="button" className="primary" disabled={busy} onClick={()=>void finish()}>{tr('Noch einmal versuchen')}</button>}
    </>:<GuidedSignIn entry={entry} identity={identity} steps={entry.steps??plainSteps} redirect={directory.redirect} tokenAuth={entry.token_auth??undefined} onReady={async()=>{setSignedIn(true);await finish();}}/>}
    {error&&<p className="error" role="alert">{error}</p>}
    {entry.address&&!editing&&!identity&&<button type="button" className="text-button" disabled={busy} onClick={()=>{setEditing(true);setError('');}}>{tr('Adresse ändern')}</button>}
    <button type="button" className="text-button" onClick={onClose}>{tr(identity||written?'Später weitermachen':'Abbrechen')}</button>
  </section>;
}

/** What one step says, the page it opens and the address to enter there. */
function StepText({step,redirect,entry}:{step:Step;redirect:string;entry?:ServiceEntry}) {
  return <>
    <p role="status">{tr(step.text)}</p>
    {step.link&&<a className="button secondary" href={step.link} target="_blank" rel="noopener noreferrer">{tr(step.label!)} ↗</a>}
    {step.values?.map(item=><CopyValue key={item.label} label={tr(item.label)} value={item.value}/>)}
    {step.copy==='redirect'&&<>
      <RedirectAddress address={redirect}/>
      {entry?.apis&&<>
        <p>{tr('Die Einrichtungsseite schaltet die Schnittstellen ein. Falls du sie einzeln einrichten musst, findest du hier die Namen und die benötigten Berechtigungen.')}</p>
        {entry.apis.map(value=><CopyValue key={value} label={tr('Schnittstelle')} value={value}/>)}
        {entry.scopes?.map(value=><CopyValue key={value} label={tr('Berechtigung')} value={value}/>)}
      </>}
    </>}
  </>;
}

/** The usual sign-in of a connection (`useSignIn`), an own client asked for one step at a time. */
function GuidedSignIn({entry,identity,steps,redirect,tokenAuth,onReady}:{entry:ServiceEntry;identity:string;steps:Step[];redirect:string;tokenAuth?:string;onReady:()=>Promise<void>}) {
  const {flow,error,starting,start}=useSignIn(identity,onReady);
  const [at,setAt]=useState(0),[own,setOwn]=useState(false);
  const [missing,setMissing]=useState<"id"|"secret"|null>("id");
  const fields=useRef<HTMLDivElement>(null),started=useRef(false);
  useEffect(()=>{if(!started.current){started.current=true;void start();}},[]);
  const status=flow?.status,refused=status==='failed'&&!!flow?.redirect;
  const reuse=!own&&status==='client_required'?flow?.reuse??[]:[];
  const entering=own||status==='client_required'||refused;
  const over=!!error||status==='expired'||status==='cancelled'||status==='failed'&&!refused;
  const step=steps[at],last=at===steps.length-1;
  function progress(fields:HTMLDivElement) {
    const [id,secret]=fields.querySelectorAll("input");
    setMissing(!id.value.trim()?"id":step.secret&&!secret.value?"secret":null);
  }
  function send() {
    const inputs=[...fields.current!.querySelectorAll('input')];
    if(!inputs.every(input=>input.reportValidity()))return;
    const [client_id,client_secret]=inputs.map(input=>input.value);
    // Never retain the secret in the DOM after submission.
    inputs.forEach(input=>{input.value='';});
    setMissing("id");setOwn(false);void start({client_id,client_secret,token_auth:tokenAuth});
  }
  if(flow?.main_address)return <MainAddress address={flow.main_address}/>;
  return <div className="service-sign-in">
    {!entering&&<>
      {flow?.url&&<a className="button primary" href={flow.url} target="_blank" rel="noopener noreferrer">{tr('Jetzt anmelden')} ↗</a>}
      {!error&&<p role="status">{tr(status==='waiting'?'Melde dich im neuen Tab an und erlaube den Zugriff. Diese Seite merkt selbst, wenn du fertig bist.':over?'Die Anmeldung hat nicht geklappt.':'Anmeldung wird vorbereitet …')}</p>}
      {over&&<button type="button" className="primary" disabled={starting} onClick={()=>void start()}>{tr('Noch einmal versuchen')}</button>}
      {status==='waiting'&&flow?.redirect&&<button type="button" className="text-button" onClick={()=>{setAt(steps.length-1);setOwn(true);}}>{tr('Andere Kennung eintragen')}</button>}
    </>}
    {reuse.length>0?<>
      <p>{tr('Bei {0} ist schon eine Kennung von dir hinterlegt. Du musst dich dort nur noch anmelden.').replace('{0}',()=>new URL(flow!.issuer!).host)}</p>
      {reuse.map(other=><button key={other.id} type="button" className="primary" disabled={starting} onClick={()=>void start({reuse:other.id,token_auth:tokenAuth})}>{tr('Mit der Kennung aus „{0}“ anmelden').replace('{0}',()=>other.title)}</button>)}
      <button type="button" className="text-button" onClick={()=>setOwn(true)}>{tr('Andere Kennung eintragen')}</button>
    </>:entering&&<>
      {refused&&<p className="error" role="alert">{tr('Anmeldung nicht abgeschlossen. Prüfe Kennung, Geheimnis, Rücksprungadresse und Zielzulassung und trage die Kennung neu ein.')}</p>}
      {steps.length>1&&<p className="muted">{tr('Schritt {0} von {1}').replace('{0}',String(at+1)).replace('{1}',String(steps.length))}</p>}
      <StepText step={step} redirect={flow?.redirect??redirect} entry={entry}/>
      {last&&<div className="service-client" ref={fields} onInput={event=>progress(event.currentTarget)} onKeyDown={event=>{if(event.key==='Enter'&&event.target instanceof HTMLInputElement){event.preventDefault();send();}}}>
        <ClientFields form="service-client" secret={step.secret}/>
        <p className="muted" role="status">{tr(missing==='id'?'Die Kennung fehlt noch.':missing==='secret'?'Der geheime Clientschlüssel fehlt noch.':'Noch offen sind die Anmeldung beim Dienst und die Prüfung des Zugriffs.')}</p>
        <button type="button" className="primary" disabled={starting} onClick={send}>{tr('Mit dieser Kennung anmelden')}</button>
      </div>}
      {steps.length>1&&<div className="service-steps">
        {at>0&&<button type="button" className="secondary" onClick={()=>{setMissing("id");setAt(at-1);}}>{tr('Zurück')}</button>}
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
