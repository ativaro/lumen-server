import {useEffect,useRef,useState} from 'react';
import {Download,LockKeyhole} from 'lucide-react';
import {api} from './api';
import {offlineOwner} from './inbox-offline-crypto';
import {createInboxOffline,forgetInboxOffline,hasInboxOffline,inboxOfflineEntries,lockInboxOffline,offlineActive,unlockInboxOffline} from './inbox-offline-store';
import type {OfflineAccount} from './inbox-offline-store';
import {prepareInboxOffline} from './inbox-offline-worker';
export function InboxOfflinePanel({userId,disabled,trigger=0}:{userId?:string;disabled:boolean;trigger?:number}){
 const dialog=useRef<HTMLDialogElement>(null),[open,setOpen]=useState(false),[exists,setExists]=useState(false),[unlocked,setUnlocked]=useState(false),[password,setPassword]=useState(''),[confirm,setConfirm]=useState(''),[consent,setConsent]=useState(false),[busy,setBusy]=useState(false),[error,setError]=useState(''),[remove,setRemove]=useState(false);
 useEffect(()=>{if(!userId)return;const refresh=()=>{setUnlocked(offlineActive(userId));void hasInboxOffline(userId).then(setExists).catch(()=>{});};refresh();window.addEventListener('lumen-inbox-offline',refresh);return()=>window.removeEventListener('lumen-inbox-offline',refresh);},[userId]);
 useEffect(()=>{if(trigger)setOpen(true);},[trigger]);
 useEffect(()=>{if(open)dialog.current?.showModal();},[open]);
 if(!userId)return null;
 function close(){setOpen(false);setPassword('');setConfirm('');setError('');setRemove(false);}
 async function enable(){setBusy(true);setError('');try{
  const profile=await api<{user:{id:string}}>('/me');if(profile.user.id!==userId)throw Error('Die Anmeldung hat sich geändert. Inbox neu öffnen.');
  const accounts=await api<OfflineAccount[]>('/inbox/accounts');
  if(!exists&&(!consent||password!==confirm))throw Error('Passphrase bestätigen und der lokalen Speicherung zustimmen.');
  await prepareInboxOffline();
  if(exists)await unlockInboxOffline(await offlineOwner(userId!,location.origin),password);else await createInboxOffline(userId!,accounts,password);
  close();
 }catch(e){setError((e as Error).message);}finally{setBusy(false);}}
 return <><button disabled={disabled} onClick={()=>setOpen(true)} aria-label="Offlinekopien verwalten"><Download size={16}/>Offline</button>{open&&<dialog ref={dialog} className="li-offline-dialog" onCancel={e=>{e.preventDefault();if(!busy)close();}}><h2>Inbox auch offline</h2><p>Optional für dieses Browserprofil. Geöffnete Mailtexte und eigene Entwürfe bleiben verschlüsselt auf diesem Gerät. Anhänge und externe Bilder bleiben online. Kalender wählst du getrennt über „Zeitraum offline speichern“. Lesekopien gelten sieben Tage; eigene Entwürfe bleiben bis zum Entfernen erhalten.</p><p>Der lokale Schlüssel wird nur während der Entsperrung im Arbeitsspeicher gehalten. Die Offline-Passphrase ist unabhängig vom Lumen-Passwort. Ohne sie sind lokale Entwürfe nicht wiederherstellbar. Browser können lokale Kopien löschen; sie ersetzen keine Sicherung.</p>
 {unlocked?<><p role="status">Offlinekopien sind für dieses Konto entsperrt.</p><a href="/inbox-offline.html" target="_blank" rel="noreferrer">Offline-Inbox öffnen</a><button onClick={()=>lockInboxOffline()}><LockKeyhole size={16}/>Kopien sperren</button></>:<><label>Offline-Passphrase<input type="password" autoComplete="off" minLength={12} maxLength={1024} value={password} onChange={e=>setPassword(e.target.value)}/></label>{!exists&&<><label>Passphrase wiederholen<input type="password" autoComplete="off" maxLength={1024} value={confirm} onChange={e=>setConfirm(e.target.value)}/></label><label><input type="checkbox" checked={consent} onChange={e=>setConsent(e.target.checked)}/>Ich möchte Mailtexte und eigene Entwürfe verschlüsselt auf diesem Gerät behalten.</label></>}<button className="primary" disabled={busy||password.length<12||(!exists&&(!consent||password!==confirm))} onClick={()=>void enable()}>{busy?'Wird vorbereitet …':exists?'Entsperren':'Offline aktivieren'}</button></>}
 {exists&&!remove&&<button disabled={busy} onClick={()=>setRemove(true)}>Lokale Offlinekopien entfernen …</button>}{remove&&<div><p>Auch noch nicht abgeglichene lokale Entwürfe werden endgültig von diesem Gerät entfernt. Servermails und Serverentwürfe bleiben erhalten.</p><button disabled={busy} onClick={()=>{setBusy(true);void (async()=>{if(unlocked){const data=await inboxOfflineEntries();if(data.manifest.user!==userId)throw Error('Falsches Offlinekonto.');}await forgetInboxOffline(userId!);setExists(false);close();})().catch(e=>setError(e.message)).finally(()=>setBusy(false));}}>Eigene lokale Kopien endgültig entfernen</button></div>}
 {error&&<p role="alert" className="error">{error}</p>}<button disabled={busy} onClick={close}>Schließen</button></dialog>}</>;
}
