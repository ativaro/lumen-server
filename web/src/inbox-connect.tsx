import {useEffect,useRef,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';
import {InboxOAuth,type InboxProvider} from './inbox-oauth';
import {detectedProvider,mailProviders,providerServers,type MailServer} from './inbox-provider-settings';
import {ServiceConnect} from './service-setup';

type Target={id:string;host:string;protocol:string;port:number;tls:string};
type Discovery={servers:MailServer[];unsupported:MailServer['protocol'][]};
const mailDomain=(address:string)=>address.trim().split('@')[1]?.toLowerCase();
const incomingDefault:MailServer={host:'',port:993,protocol:'imap',tls:'ssl'};
const outgoingDefault:MailServer={host:'',port:465,protocol:'smtp',tls:'ssl'};
type ServerFields=Partial<Pick<MailServer,'host'|'port'|'tls'>>;
function changeEncryption(manual:ServerFields,current:MailServer,tls:MailServer['tls']) {
 const ports=current.protocol==='imap'?{ssl:incomingDefault.port,starttls:143}:{ssl:outgoingDefault.port,starttls:587};
 const port=!current.port||current.port===ports[current.tls]?ports[tls]:current.port;
 return {...manual,tls,port};
}
// Clearing a field hides its old suggestion until the next search.
function entered(fields:ServerFields) {
 const kept={...fields};
 if(!kept.host?.trim())delete kept.host;
 if(!kept.port)delete kept.port;
 return kept;
}

export function GmailService({address,canCreate,onConnected}:{address:string;canCreate:boolean;onConnected:(notice?:string)=>Promise<void>}) {
 const [services,setServices]=useState<{id:string;title:string;enabled:boolean}[]>();
 const [service,setService]=useState(''),[busy,setBusy]=useState(false),[error,setError]=useState('');
 const [requestId]=useState(()=>crypto.randomUUID());
 useEffect(()=>{const c=new AbortController();api<{id:string;title:string;enabled:boolean}[]>('/services/mcp',undefined,undefined,c.signal).then(rows=>{if(!c.signal.aborted)setServices(rows.filter(row=>row.enabled));}).catch(e=>{if(!c.signal.aborted)setError(e.message);});return()=>c.abort();},[]);
 async function attach(id:string) {
  await api('/inbox/accounts/service',{id:requestId,service_id:id,title:address.trim().slice(0,100),address:address.trim()});
  await onConnected(tr('Gmail-Postfach verbunden.'));
 }
 async function connect() {
  if(busy||!canCreate)return;setBusy(true);setError('');
  try {await attach(service);} catch(e){setError((e as Error).message);}finally{setBusy(false);}
 }
 return <div className="li-form-section">
  <h3>{tr('Gmail über einen Dienstzugang')}</h3>
  <p className="muted">{tr('Lumen liest, ändert und sendet die Post über deinen Dienstzugang zu Googles Gmail-Server.')}</p>
  {canCreate&&<ServiceConnect app="mail" onConnected={connection=>attach(connection.id)}/>}
  {error&&<p role="alert" className="error">{tr(error)}</p>}
  {!!services?.length&&<form onSubmit={e=>{e.preventDefault();void connect();}}><fieldset disabled={busy||!canCreate}>
   <label>{tr('Dienstzugang')}<select required value={service} onChange={e=>setService(e.target.value)}><option value="">{tr('Dienstzugang wählen')}</option>{services.map(row=><option key={row.id} value={row.id}>{row.title}</option>)}</select></label>
   <button>{tr(busy?'Wird verbunden …':'Gmail-Postfach verbinden')}</button>
  </fieldset></form>}
 </div>;
}

export function InboxConnect({onProton,admin,canCreate,targets,onConnected,onDirty}:{onProton?:()=>void;admin:boolean;canCreate:boolean;targets:Target[];onConnected:(notice?:string)=>Promise<void>;onDirty:(dirty:boolean)=>void}) {
 const [address,setAddress]=useState(''),[password,setPassword]=useState(''),[provider,setProvider]=useState('');
 const [providers,setProviders]=useState<InboxProvider[]>([]),[busy,setBusy]=useState(false),[error,setError]=useState('');
 const [providersLoading,setProvidersLoading]=useState(true),[providerReload,setProviderReload]=useState(0);
 const [username,setUsername]=useState(''),[title,setTitle]=useState('');
 const [manualImap,setImap]=useState<ServerFields>({}),[manualSmtp,setSmtp]=useState<ServerFields>({});
 const [suggestions,setSuggestions]=useState<MailServer[]>([]);
 const imap={...incomingDefault,...suggestions.find(s=>s.protocol==='imap'),...manualImap};
 const smtp={...outgoingDefault,...suggestions.find(s=>s.protocol==='smtp'),...manualSmtp};
 const [imapTarget,setImapTarget]=useState(''),[smtpTarget,setSmtpTarget]=useState('');
 const [saved,setSaved]=useState(false),[resultNotice,setResultNotice]=useState('');
 const [requestId]=useState(()=>crypto.randomUUID());
 useEffect(()=>{const c=new AbortController();setProvidersLoading(true);api<InboxProvider[]>('/inbox/oauth/providers',undefined,undefined,c.signal).then(setProviders).catch(e=>{if(!c.signal.aborted)setError(e.message);}).finally(()=>{if(!c.signal.aborted)setProvidersLoading(false);});return()=>c.abort();},[providerReload]);
 useEffect(()=>{onDirty(!!(address||password));return()=>onDirty(false);},[address,password,onDirty]);
 const selected=provider||detectedProvider(address), preset=mailProviders.find(p=>p.id===selected);
 const oauth=selected==='microsoft';
 const passwordFlow=!['proton','google','microsoft'].includes(selected);
 const lookup=useRef<AbortController|null>(null);
 const [searching,setSearching]=useState(false),[hint,setHint]=useState('');
 useEffect(()=>()=>lookup.current?.abort(),[]);
 function resetServers() {
  lookup.current?.abort();setSearching(false);setHint('');
  setImap({});setSmtp({});setSuggestions([]);
  setImapTarget('');setSmtpTarget('');
 }
 async function search() {
  const parts=address.trim().split('@');
  if(parts.length!==2||!parts[0]||!parts[1]){setHint(tr('Bitte gib eine vollständige E-Mail-Adresse ein.'));return;}
  const controller=new AbortController();lookup.current=controller;
  setSearching(true);setHint('');setError('');setSuggestions([]);
  setImap(entered);setSmtp(entered);
  try {
   const {servers,unsupported}=await api<Discovery>('/inbox/targets/discover',{domain:parts[1].toLowerCase()},undefined,controller.signal);
   if(controller.signal.aborted)return;
   setSuggestions(servers);
   const reasons=unsupported.map(protocol=>protocol==='imap'
    ?tr('Für IMAP nennt der Anbieter keine Passwortanmeldung, die Lumen hier unterstützt.')
    :tr('Für SMTP nennt der Anbieter keine Passwortanmeldung, die Lumen hier unterstützt.'));
   if(servers.length)reasons.push(tr('Prüfe die vorgeschlagenen Server und ergänze fehlende Angaben. Ports und Verschlüsselung findest du unter „Weitere Einstellungen“.'));
   else if(!reasons.length)reasons.push(tr('Keine Server gefunden. Trage die Angaben deines Mailanbieters von Hand ein.'));
   setHint(reasons.join(' '));
  } catch {
   if(!controller.signal.aborted)setHint(tr('Die Suche ist fehlgeschlagen. Du kannst die Server von Hand eintragen.'));
  } finally {if(!controller.signal.aborted)setSearching(false);}
 }
 async function connect() {
  if(busy||searching||!canCreate)return;if(selected==="proton"){onProton?.();return;}setBusy(true);setError('');
  let requested='';
  try {
   let incoming=imapTarget,outgoing=smtpTarget;
   const servers=providerServers(selected);
   if(selected==='custom'&&admin)servers.push({...imap,host:imap.host.trim()},{...smtp,host:smtp.host.trim()});
   const allowed=await api<Target[]>('/inbox/targets');
   for(const server of servers) {
    let target=allowed.find(t=>t.protocol===server.protocol&&t.host===server.host&&t.port===server.port&&t.tls===server.tls);
    if(!target) {
     const {host,port,protocol,tls}=server;
     requested=`${protocol.toUpperCase()} · ${host}:${port} · ${tls==='ssl'?'TLS':'STARTTLS'} – `;
     if(!admin)throw Error(requested+tr('Dein Administrator muss diesen Mailanbieter einmal freigeben.'));
     target=await api<Target>('/inbox/targets',{host,port,protocol,tls});
     requested='';
    }
    if(server.protocol==='imap')incoming=target.id;else outgoing=target.id;
   }
   if(!incoming||!outgoing)throw Error(tr('Bitte Posteingangs- und Postausgangsserver auswählen.'));
   const account=await api<{id:string}>('/inbox/accounts',{id:requestId,title:title.trim()||address.trim().slice(0,100),address:address.trim(),username:username.trim()||address.trim(),password,imap_target:incoming,smtp_target:outgoing,preferences:{},store_credentials:true});
   setPassword('');setSaved(true);
   let checked=false;
   try {const result=await api<{imap:boolean;smtp:boolean}>('/inbox/accounts/'+account.id+'/check',{});checked=result.imap&&result.smtp;}catch{/* Saved account remains available for correction if the connection check fails. */}
   const notice=tr(checked?'Konto verbunden. Empfang und Versand sind geprüft; es wurde keine Mail gesendet.':'Konto gespeichert. Die Verbindung konnte noch nicht vollständig geprüft werden. Öffne «Verwalten», um sie zu korrigieren.');setResultNotice(notice);await onConnected(notice);
  } catch(e){
   const reason=(e as Error).message;
   setError(admin&&reason===tr('Dieses Mailziel ist nicht freigegeben.')
    ?requested+reason+' '+tr('Wähle unter „Konten“ den Punkt „Serverfreigaben verwalten“ und erlaube den Server dort erneut.')
    :reason);
  }finally{setBusy(false);}
 }
 if(saved)return <div className="li-connect"><p role="status">{tr(busy?'Die Verbindung wird geprüft …':'Konto gespeichert.')}</p>{error&&<p className="error" role="alert">{error}</p>}<button disabled={busy} onClick={()=>void onConnected(resultNotice).catch(e=>setError(e.message))}>{tr('Konten aktualisieren')}</button></div>;
 return <div className="li-connect">
  <p className="muted">{tr('Gib deine E-Mail-Adresse ein.')}</p>
  {error&&<p role="alert" className="error">{error}</p>}
  {!address.includes("@")&&onProton&&<button type="button" disabled={busy||!canCreate} onClick={onProton}>{tr("Proton verbinden")} · {tr("Experimentell")}</button>}
  <form onSubmit={e=>{e.preventDefault();void connect();}}><fieldset disabled={busy||!canCreate}>
   <label>{tr('E-Mail-Adresse')}<input type="email" autoComplete="email" placeholder={tr("name@anbieter.ch")} required maxLength={254} value={address} onChange={e=>{if(mailDomain(address)!==mailDomain(e.target.value)){resetServers();setProvider('');}setAddress(e.target.value);setPassword('');}}/></label>
   {address.includes('@')&&<>
    {!selected&&<p className="muted">{admin?tr('Wähle deinen Mailanbieter oder „Anderer Anbieter“, um die Server zu suchen oder selbst einzutragen.'):tr('Wähle deinen Mailanbieter oder „Anderer Anbieter“, um bereits freigegebene Server auszuwählen.')}</p>}
    {selected==='custom'&&!admin&&(!targets.some(t=>t.protocol==='imap')||!targets.some(t=>t.protocol==='smtp'))&&<p className="muted">{tr('Bitte die Serververwaltung, den Posteingangs- und den Postausgangsserver deines Anbieters freizugeben.')}</p>}
    <label>{tr('Mailanbieter')}<select value={selected} onChange={e=>{resetServers();setProvider(e.target.value);setError('');setPassword('');}}><option value="">{tr('Anbieter auswählen')}</option>{mailProviders.map(p=><option value={p.id} key={p.id}>{p.title}</option>)}<option value="google">Gmail / Google Workspace</option><option value="microsoft">Outlook / Microsoft 365</option><option value="proton">Proton Mail</option><option value="custom">{tr('Anderer Anbieter')}</option></select></label>
    {selected==="proton"&&<button className="primary" type="button" onClick={onProton}>{tr("Proton verbinden")}</button>}
    {oauth&&providersLoading&&<p role="status">{tr('Anmeldung wird vorbereitet …')}</p>}
    {selected&&passwordFlow&&<>
     {preset&&<p className="muted">{tr(preset.hint)} <a href={preset.help} target="_blank" rel="noopener noreferrer">{tr('Hilfe beim Anbieter')}</a></p>}
     {selected==='custom'&&admin&&<>
      <button type="button" className="secondary" disabled={searching} onClick={()=>void search()}>{tr(searching?'Server werden gesucht …':'Server suchen')}</button>
      <p className="muted">{tr('Lumen fragt dafür die Server deiner Mail-Domain. Dafür nutzt Lumen nur den Teil nach dem @. Dein Passwort bleibt hier.')}</p>
      {hint&&<p className="muted" role="status">{hint}</p>}
     </>}
     {selected==='custom'&&(admin?<><label>{tr('Posteingangsserver (IMAP)')}<input required placeholder={tr("imap.beispiel.ch")} disabled={searching} value={imap.host} onChange={e=>setImap({...manualImap,host:e.target.value})} maxLength={253}/></label><label>{tr('Postausgangsserver (SMTP)')}<input required placeholder={tr("smtp.beispiel.ch")} disabled={searching} value={smtp.host} onChange={e=>setSmtp({...manualSmtp,host:e.target.value})} maxLength={253}/></label></>:<><label>{tr('Posteingangsserver (IMAP)')}<select required value={imapTarget} onChange={e=>setImapTarget(e.target.value)}><option value="">{tr('Server auswählen')}</option>{targets.filter(t=>t.protocol==='imap').map(t=><option key={t.id} value={t.id}>{t.host}</option>)}</select></label><label>{tr('Postausgangsserver (SMTP)')}<select required value={smtpTarget} onChange={e=>setSmtpTarget(e.target.value)}><option value="">{tr('Server auswählen')}</option>{targets.filter(t=>t.protocol==='smtp').map(t=><option key={t.id} value={t.id}>{t.host}</option>)}</select></label></>)}
     <label>{tr(preset?.passwordLabel??'Passwort')}<input type="password" required maxLength={4000} autoComplete="new-password" value={password} onChange={e=>setPassword(e.target.value)}/></label>
     <details className="li-connect-details"><summary>{tr('Weitere Einstellungen')}</summary><label>{tr('Kontoname (optional)')}<input value={title} maxLength={100} placeholder={address} onChange={e=>setTitle(e.target.value)}/></label><label>{tr('Abweichender Benutzername (optional)')}<input autoComplete="username" maxLength={300} placeholder={address} value={username} onChange={e=>setUsername(e.target.value)}/></label>
      {selected==='custom'&&admin&&<><label>{tr('IMAP-Verschlüsselung')}<select disabled={searching} value={imap.tls} onChange={e=>setImap(changeEncryption(manualImap,imap,e.target.value as MailServer['tls']))}><option value="ssl">TLS</option><option value="starttls">STARTTLS</option></select></label><label>{tr('IMAP-Port')}<input type="number" min={1} max={65535} disabled={searching} required value={imap.port||''} onChange={e=>setImap({...manualImap,port:Number(e.target.value)})}/></label><label>{tr('SMTP-Verschlüsselung')}<select disabled={searching} value={smtp.tls} onChange={e=>setSmtp(changeEncryption(manualSmtp,smtp,e.target.value as MailServer['tls']))}><option value="ssl">TLS</option><option value="starttls">STARTTLS</option></select></label><label>{tr('SMTP-Port')}<input type="number" min={1} max={65535} disabled={searching} required value={smtp.port||''} onChange={e=>setSmtp({...manualSmtp,port:Number(e.target.value)})}/></label></>}
     </details>
     <p className="muted">{tr('Mit «Konto verbinden» erlaubst du Lumen, den Zugang verschlüsselt auf diesem Server zu speichern. Der Serverbetreiber kann ihn entschlüsseln.')}</p>
     <button className="primary" disabled={!selected||searching}>{tr(busy?'Wird verbunden …':'Konto verbinden')}</button>
    </>}
   </>}
  </fieldset></form>
  {selected==='google'&&address.includes('@')&&<GmailService address={address} canCreate={canCreate} onConnected={onConnected}/>}
  {canCreate&&address.includes('@')&&oauth&&<InboxOAuth provider="microsoft" availableProviders={providers} admin={admin} onConnected={onConnected}/ >}
  {oauth&&!providersLoading&&!providers.length&&<button type="button" onClick={()=>{setError('');setProviderReload(value=>value+1);}}>{tr('Anmeldung erneut prüfen')}</button>}
 </div>;
}
