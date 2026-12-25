// Lumen's own public files are kept on the device, so that it opens without a connection.
// API responses and user data never enter Cache Storage.
// Below them: what another app shares with Lumen, and the Mitteilungen of this browser (Web Push, `src/web-push.tsx`).
const name='lumen-app-v1';
// Built files carry their content in their name; these few do not.
const built=path=>/^\/assets\/[a-zA-Z0-9_.-]+$/.test(path);
const fixed=path=>/^\/(app-icons\/[a-z]+\/[a-z0-9-]+\.svg|lumen-[a-z-]+\.(css|png|js)|alpenlicht\.png|recorder\.js)$/.test(path);
const pages=['/','/inbox-offline.html','/inbox-message.html'];
async function get(path){const value=await fetch(path,{cache:'no-cache',credentials:'omit'});if(!value.ok||value.redirected)throw Error('Offline-Datei nicht verfügbar.');return value;}
async function prepare(loaded){
 const manifest=await(await get('/app-assets.json')).json(),files=new Set();
 for(const entry of Object.values(manifest))for(const file of [entry.file,...entry.css||[],...entry.assets||[]]){if(!built('/'+file))throw Error('Ungültige Offline-Datei.');files.add('/'+file);}
 const cache=await caches.open(name);
 for(const path of files)if(!await cache.match(path))await cache.put(path,await get(path));
 // The page's start script is always kept: the page waits for it before its own code runs.
 for(const address of [...loaded,'/lumen-start.js']){const url=new URL(address,self.location.origin),key=url.pathname+url.search;if(url.origin===self.location.origin&&fixed(url.pathname)&&!await cache.match(key))await cache.put(key,await get(key));}
 // The pages only once everything they load is there. A failed update keeps the old working ones.
 const entries=await Promise.all(pages.map(get));
 for(const[at,path]of pages.entries())await cache.put(path,entries[at]);
 // What only an earlier version loaded goes.
 for(const request of await cache.keys()){const path=new URL(request.url).pathname;if(built(path)&&!files.has(path))await cache.delete(request);}
 await caches.delete('lumen-inbox-static-v1');
}
self.addEventListener('install',event=>event.waitUntil(self.skipWaiting()));
self.addEventListener('activate',event=>event.waitUntil(self.clients.claim()));
self.addEventListener('message',event=>{
 if(event.data?.prepare===undefined||!event.ports[0]||!event.source?.url||new URL(event.source.url).origin!==self.location.origin)return;
 event.waitUntil(prepare(event.data.prepare).then(()=>event.ports[0].postMessage({ok:true})).catch(()=>event.ports[0].postMessage({ok:false})));
});
// The server's page. The kept one when there is no answer, none within three seconds, or only a proxy's "no server".
function page(request,path){
 const kept=()=>caches.match(path,{cacheName:name});
 return new Promise((resolve,reject)=>{
  const late=setTimeout(()=>void kept().then(old=>old&&resolve(old)),3000);
  fetch(request).then(async value=>{clearTimeout(late);resolve([502,503,504].includes(value.status)&&await kept()||value);},
   async error=>{clearTimeout(late);const old=await kept();old?resolve(old):reject(error);});
 });
}
// What another app shares with Lumen (`share_target` of the manifest) waits on this device until a signed-in page has
// asked where it goes (`takeShared` in `src/chat-outbox.ts`, whose store this is). Nothing of it goes to the server here.
async function share(request){
 try{
  // Only a whole page opened by the device shares: not a frame, and not a form of another website.
  if(request.destination!=='document'||/^https?:/.test(request.referrer)&&!request.referrer.startsWith(self.location.origin+'/'))throw Error('not a share');
  const data=await request.formData(),[title,text,url]=['title','text','url'].map(name=>String(data.get(name)??'').trim());
  // Apps often send the address in the text as well, and the title as the text.
  const words=[title===text||title===url?'':title,text,text.includes(url)?'':url].filter(Boolean).join('\n');
  const files=data.getAll('files').filter(value=>typeof value!=='string'&&(value.name||value.size));
  if(words||files.length){
   const opened=await new Promise((ok,fail)=>{const opening=indexedDB.open('lumen-shared',1);opening.onupgradeneeded=()=>opening.result.createObjectStore('picked');opening.onsuccess=()=>ok(opening.result);opening.onerror=()=>fail(opening.error);});
   // "/" is nobody's yet. What still waits there stays, and this comes after it.
   await new Promise((ok,fail)=>{const transaction=opened.transaction('picked','readwrite'),store=transaction.objectStore('picked'),found=store.get('/');
    found.onsuccess=()=>store.put({text:[found.result?.text,words].filter(Boolean).join('\n'),files:[...found.result?.files??[],...files]},'/');
    transaction.oncomplete=ok;transaction.onabort=()=>fail(transaction.error);});
   opened.close();
  }
  return Response.redirect(self.location.origin+'/',303);
 }catch{return Response.redirect(self.location.origin+'/?share=failed',303);}
}
self.addEventListener('fetch',event=>{
 const url=new URL(event.request.url);if(url.origin!==self.location.origin)return;
 if(event.request.method==='POST'&&url.pathname==='/share'){event.respondWith(share(event.request));return;}
 if(event.request.method!=='GET')return;
 if((built(url.pathname)||url.pathname==='/inbox-message.html')&&!url.search){event.respondWith(caches.match(url.pathname,{cacheName:name}).then(value=>value||fetch(event.request)));return;}
 if(event.request.mode==='navigate'){
  if(url.pathname==='/'||url.pathname==='/inbox-offline.html')event.respondWith(page(event.request,url.pathname==='/'&&url.searchParams.get('app')!=='inbox'?'/':'/inbox-offline.html'));
  return;
 }
 // At once from the device, and read again behind it.
 if(fixed(url.pathname))event.respondWith(caches.open(name).then(async cache=>{
  const key=url.pathname+url.search,old=await cache.match(key);
  const fresh=fetch(event.request).then(async value=>{if(value.ok)await cache.put(key,value.clone());return value;});
  if(!old)return fresh;
  event.waitUntil(fresh.catch(()=>{}));return old;
 }));
});
// The windows of the app itself: not the offline pages, not a window of Lumen Desktop.
const own=url=>url.origin===self.location.origin&&url.pathname==='/'&&!url.searchParams.has('presentation');
const windows=async()=>(await self.clients.matchAll({type:'window',includeUncontrolled:true})).filter(client=>own(new URL(client.url)));
// What a window shows; nothing where it does not answer soon.
const shows=client=>new Promise(resolve=>{
 const channel=new MessageChannel(),done=value=>{clearTimeout(late);channel.port1.close();resolve(value||{});},late=setTimeout(done,500);
 channel.port1.onmessage=event=>done(event.data);
 client.postMessage({lumen:'shows'},[channel.port2]);
});
async function show(message){
 // The window she is in rings by itself, or already shows this chat or conversation: nothing on top of it. Safari
 // withdraws the permission where a push shows nothing (`always`).
 if(!message.always)for(const client of await windows()){
  if(!client.focused)continue;
  const seen=await shows(client);
  // The sign-in mask rings and shows nothing; a tab from before Mitteilungen does not answer.
  if(!seen.in)continue;
  if(message.ring)return;
  const query=new URL(message.url,self.location.origin).searchParams;
  if(query.get('chat')&&query.get('chat')===seen.chat||query.get('task')&&query.get('task')===seen.task)return;
 }
 await self.registration.showNotification(message.title,{tag:message.tag,renotify:true,requireInteraction:message.ring===true,actions:message.actions||[],icon:'/app-icons/lumen-notification.png',data:{url:message.url,id:message.id}});
}
// „Später“ on a call ends its ringing without opening anything, as the button in the page does.
async function later(meeting){
 const{user}=await(await fetch('/api/me')).json();
 if(!(await fetch('/api/meetings/'+encodeURIComponent(meeting)+'/later',{method:'POST',headers:{'Content-Type':'application/json','X-Lumen-CSRF':user.csrf},body:'{}'})).ok)throw Error('later');
}
// The number on the app's icon, where the browser has one; the page sets the same one (`countInTitle`).
async function badge(){
 if(!self.navigator.setAppBadge)return;
 const{unread}=await(await fetch('/api/notifications/count')).json();
 if(typeof unread==='number')await self.navigator.setAppBadge(unread);
}
// The Mitteilung never depends on the number.
self.addEventListener('push',event=>event.waitUntil(Promise.all([show(event.data.json()),badge().catch(()=>{})])));
self.addEventListener('notificationclick',event=>{
 event.notification.close();
 const url=new URL(event.notification.data?.url||'/',self.location.origin);if(url.origin!==self.location.origin)return;
 const meeting=url.searchParams.get('meeting');
 // An open window goes there without loading anew; else a new one opens. Only a window that answers takes it: an old
 // tab and the sign-in mask would only come to the front.
 const go=async()=>{
  const open=await windows(),said=await Promise.all(open.map(shows)),ready=open.filter((_,at)=>said[at].in);
  const client=ready.find(value=>value.focused)||ready[0];
  if(!client)return self.clients.openWindow(url.href);
  await client.focus();client.postMessage({lumen:'open',url:url.pathname+url.search});
 };
 // „Später“ ends the ringing and opens nothing. Where that fails (signed out by now) Lumen opens, and she sees why.
 if(event.action==='later'){if(meeting)event.waitUntil(later(meeting).catch(go));return;}
 event.waitUntil(go());
});
