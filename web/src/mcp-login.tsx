import {useEffect,useRef,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';
import {rightName} from './mcp-rights';

/** `scopes`: the rights to choose among; `reuse`: connections whose client signs in at the same place (`issuer`). */
type Flow={status:string;main_address?:string;url:string|null;redirect?:string;scopes?:string[];chosen?:string[]|null;reuse?:{id:string;title:string}[];issuer?:string};
export type Client={client_id?:string;client_secret?:string;reuse?:string;scopes?:string[];token_auth?:string};

/** Starting a connection's sign-in and following it until it is ready; then `ready` runs. */
export function useSignIn(identity:string,ready:()=>Promise<void>) {
  const [flow,setFlow]=useState<Flow|null>(null),[error,setError]=useState(''),[starting,setStarting]=useState(false);
  const pending=flow?.status==='starting'||flow?.status==='waiting';
  // The sign-in takes a while: what runs at its end is what the page holds then.
  const latest=useRef(ready);latest.current=ready;
  useEffect(()=>{
    if(!pending)return;
    const abort=new AbortController();let timer:ReturnType<typeof setTimeout>;
    const load=async()=>{
      try {
        const value=await api<Flow>('/services/mcp/'+identity+'/oauth',undefined,undefined,abort.signal);
        if(abort.signal.aborted)return;
        setFlow(value);
        if(value.status==='ready')await latest.current();
        else if(value.status==='starting'||value.status==='waiting')timer=setTimeout(()=>void load(),1000);
      } catch(cause) {if(!abort.signal.aborted){setError((cause as Error).message);setFlow(null);}}
    };
    void load();return()=>{abort.abort();clearTimeout(timer);};
  },[identity,pending]);
  const start=async(client:Client={})=>{
    setStarting(true);setError('');
    try{const value=await api<Flow>('/services/mcp/'+identity+'/oauth',client);setFlow(value);if(value.status==='ready')await latest.current();}
    catch(cause){setError((cause as Error).message);}finally{setStarting(false);}
  };
  return {flow,error,setError,starting,pending,start};
}

export function MainAddress({address}:{address:string}) {
  return <p role="status">{tr("Öffne Lumen dafür unter")} <a href={address} rel="noreferrer">{address}</a>.</p>;
}

/** Copy the exact provider value. Selection still works where the clipboard API is unavailable. */
export function CopyValue({label,value}:{label:string;value:string}) {
  const [copied,setCopied]=useState('');
  const field=useRef<HTMLInputElement>(null);
  const copy=async()=>{
    try{await navigator.clipboard.writeText(value);setCopied(tr('Kopiert.'));}
    catch{field.current?.focus();field.current?.select();setCopied(tr('Kopieren ging nicht. Kopiere den markierten Wert von Hand.'));}
  };
  return <div className="service-copy">
    <label>{label}<input ref={field} readOnly value={value} onFocus={event=>event.target.select()} spellCheck={false}/></label>
    <button type="button" className="secondary" onClick={()=>void copy()}>{tr('Kopieren')}</button>
    {copied&&<small role="status">{copied}</small>}
  </div>;
}

export function RedirectAddress({address}:{address:string}) {
  return <CopyValue key={address} label={tr('Rücksprungadresse')} value={address}/>;
}

/** The two fields of an own client; `form` keeps them out of a form around the sign-in. */
export function ClientFields({form,secret}:{form?:string;secret?:boolean}) {
  return <>
    <label>{tr('Kennung (Client-ID)')}<input name="client_id" form={form} required maxLength={4096} autoComplete="off" spellCheck={false}/></label>
    <label>{tr('Geheimnis (Client-Secret), falls der Dienst eines ausgibt')}<input name="client_secret" form={form} type="password" required={secret} maxLength={4096} autoComplete="new-password" spellCheck={false}/></label>
  </>;
}
/** `own`: the redirect address of a connection that signs in with a client its owner created at the service;
 * `scopes` and `chosen`: its rights and those picked. */
export function MCPLogin({identity,ready,own,scopes,chosen,disabled,refresh}:{identity:string;ready:boolean;own?:string;scopes?:string[];chosen?:string[]|null;disabled:boolean;refresh:()=>Promise<void>}) {
  const {flow,error,setError,starting,pending,start:signIn}=useSignIn(identity,refresh);
  const [changing,setChanging]=useState(false);
  const start=(client:Client={})=>{setChanging(false);return signIn(client);};
  // Set whenever an own client is in play. The fields open when the service asks for one or refused it, and
  // on request: with a mistyped identifier a service may show its own error page and never send the person back.
  const address=flow?.redirect??own;
  const rights=flow?.scopes??scopes??[],picked=flow?.scopes?flow.chosen:chosen;
  const entering=!!address&&(changing||flow?.status==='client_required'||(flow?.status==='failed'&&!!flow.redirect));
  // A saved client is taken only by its own button; Enter in a field sends what she typed.
  const submit=(form:HTMLFormElement,reuse?:string)=>{
    const data=new FormData(form),picks=data.getAll('scope').map(String);
    if(rights.length&&!picks.length){setError(tr('Lass mindestens ein Häkchen stehen.'));return;}
    const client={...(reuse?{reuse}:{client_id:String(data.get('client_id')??''),client_secret:String(data.get('client_secret')??'')}),
      ...(rights.length?{scopes:picks}:{})};
    // Never retain the secret in the DOM after submission.
    form.reset();
    void start(client);
  };
  if(flow?.main_address)return <MainAddress address={flow.main_address}/>;
  return <div className="remote-mcp-login">
    <button className="secondary" disabled={disabled||starting||pending} onClick={()=>void start()}>{tr(ready?'Erneut beim Dienst anmelden':'Beim Dienst anmelden')}</button>
    {ready&&<p className="muted">{tr('Nimm beim erneuten Anmelden dasselbe Konto wie bisher.')}</p>}
    {own&&!entering&&<RedirectAddress address={own}/>}
    {address&&!entering&&<button className="secondary" disabled={disabled||starting} onClick={()=>setChanging(true)}>{tr('Andere Kennung eintragen')}</button>}
    {flow?.url&&<a className="button" href={flow.url} target="_blank" rel="noopener noreferrer">{tr('Anmeldung öffnen')} ↗</a>}
    {flow&&!changing&&flow.status!=='client_required'&&<p role="status">{tr(flow.status==='failed'&&flow.redirect?'Anmeldung nicht abgeschlossen. Prüfe Kennung, Geheimnis, Rücksprungadresse und Zielzulassung und trage die Kennung neu ein.':({starting:'Anmeldung wird vorbereitet …',waiting:'Schließe die Anmeldung beim Dienst ab.',ready:'MCP-Anmeldung geprüft.',failed:'Anmeldung nicht abgeschlossen. Prüfe die Dienst- und Zielzulassung und versuche es erneut.',expired:'Die Anmeldung ist abgelaufen.',cancelled:'Anmeldung abgebrochen.'} as Record<string,string>)[flow.status]||'Anmeldung bitte erneut starten.')}</p>}
    {entering&&<form className="service-form" onSubmit={event=>{event.preventDefault();submit(event.currentTarget);}}>
      {!!rights.length&&<fieldset key={rights.join(' ')}><legend>{tr('Das darf Lumen dann bei diesem Dienst')}</legend>
        {rights.map(right=><div key={right}><label className="checkbox-label"><input type="checkbox" name="scope" value={right} defaultChecked={!picked||picked.includes(right)}/><span>{rightName(right)}</span></label><CopyValue label={tr("Berechtigung")} value={right}/></div>)}
        <p className="muted">{tr('Nimm Häkchen weg, wenn Lumen weniger dürfen soll. Der Dienst zeigt dir beim Anmelden selbst noch einmal, was du erlaubst.')}</p>
      </fieldset>}
      {!!flow?.reuse?.length&&<>
        <p>{tr('Bei {0} ist schon eine Kennung von dir hinterlegt. Du musst dich dort nur noch anmelden.').replace('{0}',()=>new URL(flow.issuer!).host)}</p>
        <div className="actions">{flow.reuse.map(other=><button key={other.id} type="button" className="primary" disabled={disabled||starting} onClick={event=>submit(event.currentTarget.form!,other.id)}>{tr('Mit der Kennung aus „{0}“ anmelden').replace('{0}',()=>other.title)}</button>)}</div>
        <p className="muted">{tr('Oder trag unten eine andere Kennung ein.')}</p>
      </>}
      <p>{tr(changing&&own?'Lege beim Dienst eine Kennung mit Geheimnis an und trage beides hier ein. Die bisherige Kennung bleibt, bis die neue Anmeldung geklappt hat.':'Dieser Dienst verlangt, dass du dort selbst eine Kennung für Lumen anlegst (oft „OAuth-Client“ genannt). Trage dabei die Rücksprungadresse beim Dienst ein, danach Kennung und Geheimnis hier.')}</p>
      <RedirectAddress address={address}/>
      <ClientFields/>
      <div className="actions"><button className="primary" disabled={disabled||starting}>{tr('Mit dieser Kennung anmelden')}</button>
        {changing&&<button type="button" className="secondary" onClick={()=>setChanging(false)}>{tr('Abbrechen')}</button>}</div>
    </form>}
    {error&&<p role="alert">{error}</p>}
  </div>;
}
