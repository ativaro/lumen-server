// Lumen's own public files are kept on the device, so that it opens without a connection.
// API responses and user data never enter Cache Storage.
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
self.addEventListener('fetch',event=>{
 const url=new URL(event.request.url);if(event.request.method!=='GET'||url.origin!==self.location.origin)return;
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
