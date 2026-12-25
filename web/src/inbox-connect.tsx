import {useEffect,useState} from 'react';
import {api} from './api';
import {tr} from './i18n';
import {InboxOAuth,type InboxProvider} from './inbox-oauth';
import {detectedProvider,mailProviders,providerServers} from './inbox-provider-settings';
import {ServiceConnect} from './service-setup';

type Target={id:string;host:string;protocol:string;port:number;tls:string};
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
 const [username,setUsername]=useState(''),[title,setTitle]=useState(''),[imap,setImap]=useState(''),[smtp,setSmtp]=useState('');
 const [imapPort,setImapPort]=useState(993),[smtpPort,setSmtpPort]=useState(465),[smtpTLS,setSmtpTLS]=useState<'ssl'|'starttls'>('ssl');
 const [imapTarget,setImapTarget]=useState(''),[smtpTarget,setSmtpTarget]=useState('');
 const [saved,setSaved]=useState(false),[resultNotice,setResultNotice]=useState('');
 const [imapTLS,setImapTLS]=useState<'ssl'|'starttls'>('ssl');
 const [requestId]=useState(()=>crypto.randomUUID());
 useEffect(()=>{const c=new AbortController();setProvidersLoading(true);api<InboxProvider[]>('/inbox/oauth/providers',undefined,undefined,c.signal).then(setProviders).catch(e=>{if(!c.signal.aborted)setError(e.message);}).finally(()=>{if(!c.signal.aborted)setProvidersLoading(false);});return()=>c.abort();},[providerReload]);
 useEffect(()=>{onDirty(!!(address||password));return()=>onDirty(false);},[address,password,onDirty]);
 const selected=provider||detectedProvider(address), preset=mailProviders.find(p=>p.id===selected);
 const oauth=selected==='microsoft';
 const passwordFlow=!['proton','google','microsoft'].includes(selected);
 async function connect() {
  if(busy||!canCreate)return;if(selected==="proton"){onProton?.();return;}setBusy(true);setError('');
  try {
   let incoming=imapTarget,outgoing=smtpTarget;
   const servers=providerServers(selected);
   if(selected==='custom'&&admin)servers.push({host:imap.trim(),port:imapPort,protocol:'imap',tls:imapTLS},{host:smtp.trim(),port:smtpPort,protocol:'smtp',tls:smtpTLS});
   const allowed=await api<Target[]>('/inbox/targets');
   for(const server of servers) {
    let target=allowed.find(t=>t.protocol===server.protocol&&t.host===server.host&&t.port===server.port&&t.tls===server.tls);
    if(!target) {
     if(!admin)throw Error(tr('Dein Administrator muss diesen Mailanbieter einmal freigeben.'));
     target=await api<Target>('/inbox/targets',server);
    }
    if(server.protocol==='imap')incoming=target.id;else outgoing=target.id;
   }
   if(!incoming||!outgoing)throw Error(tr('Bitte Posteingangs- und Postausgangsserver auswählen.'));
   const account=await api<{id:string}>('/inbox/accounts',{id:requestId,title:title.trim()||address.trim().slice(0,100),address:address.trim(),username:username.trim()||address.trim(),password,imap_target:incoming,smtp_target:outgoing,preferences:{},store_credentials:true});
   setPassword('');setSaved(true);
   let checked=false;
   try {const result=await api<{imap:boolean;smtp:boolean}>('/inbox/accounts/'+account.id+'/check',{});checked=result.imap&&result.smtp;}catch{/* Saved account remains available for correction if the connection check fails. */}
   const notice=tr(checked?'Konto verbunden. Empfang und Versand sind geprüft; es wurde keine Mail gesendet.':'Konto gespeichert. Die Verbindung konnte noch nicht vollständig geprüft werden. Öffne «Verwalten», um sie zu korrigieren.');setResultNotice(notice);await onConnected(notice);
  } catch(e){setError((e as Error).message);}finally{setBusy(false);}
 }
 if(saved)return <div className="li-connect"><p role="status">{tr(busy?'Die Verbindung wird geprüft …':'Konto gespeichert.')}</p>{error&&<p className="error" role="alert">{error}</p>}<button disabled={busy} onClick={()=>void onConnected(resultNotice).catch(e=>setError(e.message))}>{tr('Konten aktualisieren')}</button></div>;
 return <div className="li-connect">
  <p className="muted">{tr('Gib deine E-Mail-Adresse ein. Lumen übernimmt die passenden Servereinstellungen.')}</p>
  {error&&<p role="alert" className="error">{error}</p>}
  {!address.includes("@")&&onProton&&<button type="button" disabled={busy||!canCreate} onClick={onProton}>{tr("Proton verbinden")} · {tr("Experimentell")}</button>}
  <form onSubmit={e=>{e.preventDefault();void connect();}}><fieldset disabled={busy||!canCreate}>
   <label>{tr('E-Mail-Adresse')}<input type="email" autoComplete="email" placeholder={tr("name@anbieter.ch")} required maxLength={254} value={address} onChange={e=>{setAddress(e.target.value);setProvider('');setPassword('');}}/></label>
   {address.includes('@')&&<>
    <label>{tr('Mailanbieter')}<select value={selected} onChange={e=>{setProvider(e.target.value);setError('');setPassword('');}}><option value="">{tr('Anbieter auswählen')}</option>{mailProviders.map(p=><option value={p.id} key={p.id}>{p.title}</option>)}<option value="google">Gmail / Google Workspace</option><option value="microsoft">Outlook / Microsoft 365</option><option value="proton">Proton Mail</option><option value="custom">{tr('Anderer Anbieter')}</option></select></label>
    {selected==="proton"&&<button className="primary" type="button" onClick={onProton}>{tr("Proton verbinden")}</button>}
    {oauth&&providersLoading&&<p role="status">{tr('Anmeldung wird vorbereitet …')}</p>}
    {selected&&passwordFlow&&<>
     {preset&&<p className="muted">{tr(preset.hint)} <a href={preset.help} target="_blank" rel="noopener noreferrer">{tr('Hilfe beim Anbieter')}</a></p>}
     {selected==='custom'&&(admin?<><label>{tr('Posteingangsserver (IMAP)')}<input required placeholder={tr("imap.beispiel.ch")} value={imap} onChange={e=>setImap(e.target.value)} maxLength={253}/></label><label>{tr('Postausgangsserver (SMTP)')}<input required placeholder={tr("smtp.beispiel.ch")} value={smtp} onChange={e=>setSmtp(e.target.value)} maxLength={253}/></label></>:<><label>{tr('Posteingangsserver (IMAP)')}<select required value={imapTarget} onChange={e=>setImapTarget(e.target.value)}><option value="">{tr('Server auswählen')}</option>{targets.filter(t=>t.protocol==='imap').map(t=><option key={t.id} value={t.id}>{t.host}</option>)}</select></label><label>{tr('Postausgangsserver (SMTP)')}<select required value={smtpTarget} onChange={e=>setSmtpTarget(e.target.value)}><option value="">{tr('Server auswählen')}</option>{targets.filter(t=>t.protocol==='smtp').map(t=><option key={t.id} value={t.id}>{t.host}</option>)}</select></label></>)}
     <label>{tr(preset?.passwordLabel??'Passwort')}<input type="password" required maxLength={4000} autoComplete="new-password" value={password} onChange={e=>setPassword(e.target.value)}/></label>
     <details className="li-connect-details"><summary>{tr('Weitere Einstellungen')}</summary><label>{tr('Kontoname (optional)')}<input value={title} maxLength={100} placeholder={address} onChange={e=>setTitle(e.target.value)}/></label><label>{tr('Abweichender Benutzername (optional)')}<input autoComplete="username" maxLength={300} placeholder={address} value={username} onChange={e=>setUsername(e.target.value)}/></label>
      {selected==='custom'&&admin&&<><label>{tr('IMAP-Verschlüsselung')}<select value={imapTLS} onChange={e=>{const tls=e.target.value as 'ssl'|'starttls';setImapTLS(tls);setImapPort(tls==='ssl'?993:143);}}><option value="ssl">TLS</option><option value="starttls">STARTTLS</option></select></label><label>{tr('IMAP-Port')}<input type="number" min={1} max={65535} value={imapPort} onChange={e=>setImapPort(Number(e.target.value))}/></label><label>{tr('SMTP-Verschlüsselung')}<select value={smtpTLS} onChange={e=>{const tls=e.target.value as 'ssl'|'starttls';setSmtpTLS(tls);setSmtpPort(tls==='ssl'?465:587);}}><option value="ssl">TLS</option><option value="starttls">STARTTLS</option></select></label><label>{tr('SMTP-Port')}<input type="number" min={1} max={65535} value={smtpPort} onChange={e=>setSmtpPort(Number(e.target.value))}/></label></>}
     </details>
     <p className="muted">{tr('Mit «Konto verbinden» erlaubst du Lumen, den Zugang verschlüsselt auf diesem Server zu speichern. Der Serverbetreiber kann ihn entschlüsseln.')}</p>
     <button className="primary" disabled={!selected}>{tr(busy?'Wird verbunden …':'Konto verbinden')}</button>
    </>}
   </>}
  </fieldset></form>
  {selected==='google'&&address.includes('@')&&<GmailService address={address} canCreate={canCreate} onConnected={onConnected}/>}
  {canCreate&&address.includes('@')&&oauth&&<InboxOAuth provider="microsoft" availableProviders={providers} admin={admin} onConnected={onConnected}/ >}
  {oauth&&!providersLoading&&!providers.length&&<button type="button" onClick={()=>{setError('');setProviderReload(value=>value+1);}}>{tr('Anmeldung erneut prüfen')}</button>}
 </div>;
}
