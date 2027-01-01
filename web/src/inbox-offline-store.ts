import {offlineOwner,offlineKey,sealOffline,openOffline,type Sealed} from './inbox-offline-crypto.ts';
import type {InboxMessage} from './inbox-mail';
import type {OfflineCalendar,OfflineCalendarDraft} from './calendar-offline-sync';
import type {ForwardedMail,MailDraft} from './inbox-composer';

export type OfflineAccount={id:string;title:string;address:string};
export type OfflineManifest={user:string;accounts:OfflineAccount[];created:number};
export type OfflineDraft={forwarded?:ForwardedMail|null;payload:{id:string;account_id:string;recipients:string[];cc:string[];bcc:string[];subject:string;body:string;body_html?:string|null;source_id?:string|null;forward?:boolean;recipient_text?:{to:string;cc:string;bcc:string}};fork?:string;base:number;pending:boolean;attachments:number;updated:number};
export type OfflineMail={message:InboxMessage;cached:number};
type Entry=Sealed&{owner:string;id:string;updated:number};
type Meta=Sealed&{owner:string;salt:Uint8Array};
type Unlocked={owner:string;key:CryptoKey;salt:Uint8Array;manifest:OfflineManifest};
let active:Unlocked|null=null,writes:Promise<unknown>=Promise.resolve();
const QUOTA=32*1024*1024;
const event=()=>window.dispatchEvent(new Event('lumen-inbox-offline'));
const channel=typeof BroadcastChannel==='undefined'?null:new BroadcastChannel('lumen-inbox-offline-lock');
channel?.addEventListener('message',()=>{active=null;event();});
const result=<T>(request:IDBRequest<T>)=>new Promise<T>((resolve,reject)=>{request.onsuccess=()=>resolve(request.result);request.onerror=()=>reject(request.error);});
const finished=(transaction:IDBTransaction)=>{const done=new Promise<void>((resolve,reject)=>{transaction.oncomplete=()=>resolve();transaction.onabort=transaction.onerror=()=>reject(transaction.error||Error('Offline-Speicher nicht verfügbar.'));});void done.catch(()=>{});return done;};
async function database(){
 const request=indexedDB.open('lumen-inbox-offline',1);
 request.onupgradeneeded=()=>{const db=request.result;db.createObjectStore('meta',{keyPath:'owner'});db.createObjectStore('records',{keyPath:['owner','id']}).createIndex('owner','owner');};
 return result(request);
}
async function meta(owner:string){const db=await database();try{return await result(db.transaction('meta').objectStore('meta').get(owner)) as Meta|undefined;}finally{db.close();}}
export function offlineActive(user?:string){return !!active&&active.manifest.user===user;}
export function offlineUnlocked(){return !!active;}
export function lockInboxOffline(){active=null;channel?.postMessage('lock');event();}
export async function offlineAreas(){const db=await database();try{return (await result(db.transaction('meta').objectStore('meta').getAllKeys())).map(String);}finally{db.close();}}
export async function hasInboxOffline(user:string){return !!await meta(await offlineOwner(user,location.origin));}
export async function unlockInboxOffline(owner:string,passphrase:string){
 const value=await meta(owner);if(!value)throw Error('Keine Offlinekopie gefunden.');
 const key=await offlineKey(passphrase,value.salt);let manifest:OfflineManifest;
 try{manifest=await openOffline(key,owner,'manifest',value);}catch{throw Error('Offline-Passphrase oder gespeicherte Kopie stimmt nicht.');}
 if(typeof manifest.user!=='string'||await offlineOwner(manifest.user,location.origin)!==owner||!Array.isArray(manifest.accounts))throw Error('Ungültiger Offlinebereich.');
 active={owner,key,salt:value.salt,manifest};event();return manifest;
}
export async function createInboxOffline(user:string,accounts:OfflineAccount[],passphrase:string){
 const owner=await offlineOwner(user,location.origin);if(await meta(owner))throw Error('Dieser Offlinebereich besteht bereits. Zuerst entsperren.');
 const salt=crypto.getRandomValues(new Uint8Array(16)),key=await offlineKey(passphrase,salt),manifest:OfflineManifest={user,accounts:accounts.map(({id,title,address})=>({id,title,address})),created:Date.now()};
 const sealed=await sealOffline(key,owner,'manifest',manifest),db=await database();
 try{const tx=db.transaction('meta','readwrite'),done=finished(tx);tx.objectStore('meta').add({owner,salt,...sealed});await done;}finally{db.close();}
 active={owner,key,salt,manifest};event();return manifest;
}
export async function inboxOfflineEntries(){
 const scope=active;if(!scope)throw Error('Offlinebereich ist gesperrt.');
 const db=await database();let rows:Entry[];
 try{rows=await result(db.transaction('records').objectStore('records').index('owner').getAll(scope.owner));}finally{db.close();}
 const entries=await Promise.all(rows.map(async row=>({id:row.id,value:await openOffline<OfflineMail|OfflineDraft|OfflineCalendar|OfflineCalendarDraft>(scope.key,scope.owner,row.id,row)})));
 if(active!==scope)throw Error('Offlinebereich ist gesperrt.');
 return {manifest:scope.manifest,entries};
}
async function write(user:string,id:string,value:OfflineMail|OfflineDraft|OfflineCalendar|OfflineCalendarDraft){
 const scope=active;if(!scope||scope.manifest.user!==user)return false;
 const sealed=await sealOffline(scope.key,scope.owner,id,value);if(active!==scope)return false;
 const db=await database();
 try{const tx=db.transaction(['records','meta'],'readwrite'),done=finished(tx),store=tx.objectStore('records');
  const current:Meta|undefined=await result(tx.objectStore('meta').get(scope.owner));
  if(!current||!(current.salt instanceof Uint8Array)||current.salt.length!==scope.salt.length||current.salt.some((byte,index)=>byte!==scope.salt[index])){tx.abort();await done.catch(()=>{});throw Error('Der Offlinebereich wurde entfernt oder neu eingerichtet. Bitte neu entsperren.');}
  const rows:Entry[]=await result(store.index('owner').getAll(scope.owner));
  let size=sealed.ciphertext.byteLength+rows.filter(row=>row.id!==id).reduce((n,row)=>n+row.ciphertext.byteLength,0);
  const expired=rows.filter(row=>row.id!==id&&(row.id.startsWith('mail:')||row.id.startsWith('calendar:'))).sort((a,b)=>a.updated-b.updated);
  // Evict read copies only; pending and saved drafts are never quota victims.
  while(size>QUOTA&&expired.length){const row=expired.shift()!;store.delete([scope.owner,row.id]);size-=row.ciphertext.byteLength;}
  if(size>QUOTA){tx.abort();await done.catch(()=>{});throw Error('Offline-Speicher voll. Vorhandene Entwürfe bleiben erhalten.');}
  store.put({owner:scope.owner,id,updated:Date.now(),...sealed});await done;
 }finally{db.close();}
 event();return true;
}
async function queuedWrite(user:string|undefined,id:string,value:OfflineMail|OfflineDraft|OfflineCalendar|OfflineCalendarDraft){
 if(!user||!offlineActive(user))return false;
 const scope=active;const next=writes.catch(()=>{}).then(()=>scope===active?write(user,id,value):false);writes=next;return next;
}
export async function saveOfflineMail(user:string|undefined,message:InboxMessage){
 const {body,body_html,reference_id,account_id,subject,sender,to,sent,folder,uid,validity,reference_revision,favorite,snoozed_until,followup_at,wait_for_reply}=message;
 return queuedWrite(user,'mail:'+reference_id,{cached:Date.now(),message:{body,body_html,reference_id,account_id,subject,sender,to,sent,folder,uid,validity,reference_revision,favorite,snoozed_until,followup_at,wait_for_reply}});
}
export const saveOfflineDraft=(user:string|undefined,value:OfflineDraft)=>queuedWrite(user,'draft:'+value.payload.id,value);
export const saveOfflineCalendar=(user:string,value:OfflineCalendar)=>queuedWrite(user,'calendar:'+value.start+':'+value.end+':'+value.calendars.map(c=>c.id).sort().join(','),value);
export const saveOfflineCalendarDraft=(user:string,value:OfflineCalendarDraft)=>queuedWrite(user,'calendar-draft:'+value.id,value);
/** Mails deleted for good at the provider: their copies go, also while the area is locked. */
export async function forgetOfflineMails(user:string|undefined,ids:string[]){
 if(!user||!ids.length)return;
 const owner=await offlineOwner(user,location.origin);await writes.catch(()=>{});
 const db=await database();try{const tx=db.transaction('records','readwrite'),done=finished(tx);ids.forEach(id=>tx.objectStore('records').delete([owner,'mail:'+id]));await done;}finally{db.close();}event();
}
export async function forgetInboxOffline(user:string){
 const owner=await offlineOwner(user,location.origin);lockInboxOffline();await writes.catch(()=>{});
 const db=await database();try{const tx=db.transaction(['meta','records'],'readwrite'),done=finished(tx);tx.objectStore('meta').delete(owner);const store=tx.objectStore('records');const keys=await result(store.index('owner').getAllKeys(owner));keys.forEach(key=>store.delete(key));await done;}finally{db.close();}event();
}
export function offlineMailAvailable(value:Pick<OfflineMail,'cached'>,now=Date.now()){return Number.isFinite(value.cached)&&value.cached<=now+300000&&now-value.cached<=7*24*60*60*1000;}
export function offlineFromDraft(draft:MailDraft):OfflineDraft{return {forwarded:draft.forwarded,payload:{id:draft.id,account_id:draft.account_id,recipients:draft.recipients,cc:draft.cc,bcc:draft.bcc,subject:draft.subject,body:draft.body,body_html:draft.body_html,source_id:draft.source_id,forward:draft.forward,recipient_text:draft.recipient_text||undefined},base:draft.revision,pending:false,attachments:draft.attachments?.length||0,updated:Date.now()};}
