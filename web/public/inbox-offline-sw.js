// Only public application files are cached. API responses and user data never enter Cache Storage.
const name='lumen-inbox-static-v1';
const staticPath=path=>/^\/assets\/[a-zA-Z0-9_.-]+$/.test(path)||['/inbox-offline.html','/inbox-message.html'].includes(path);
async function prepare(){
 const response=await fetch('/inbox-assets.json',{cache:'no-store',credentials:'omit'});if(!response.ok)throw Error('Offline-Dateiliste nicht verfügbar.');
 const manifest=await response.json(),files=new Set(['/inbox-offline.html','/inbox-message.html']),seen=new Set();
 function visit(key){if(seen.has(key))return;seen.add(key);const entry=manifest[key];if(!entry)throw Error('Unvollständige Offline-Dateiliste.');for(const file of [entry.file,...entry.css||[],...entry.assets||[]]){const path='/'+file;if(!staticPath(path))throw Error('Ungültige Offline-Datei.');files.add(path);}for(const child of [...entry.imports||[],...entry.dynamicImports||[]])visit(child);}
 visit('inbox-offline.html');const cache=await caches.open(name);
 let entry;for(const path of files){if(path.startsWith('/assets/')&&await cache.match(path))continue;const value=await fetch(path,{cache:'no-store',credentials:'omit'});if(!value.ok||value.redirected)throw Error('Offline-Datei nicht verfügbar.');if(path==='/inbox-offline.html')entry=value;else await cache.put(path,value);}
 // Publish the new entry only after its complete asset graph is cached. Failed updates keep the old working entry.
 if(!entry)throw Error('Offline-Einstieg fehlt.');await cache.put('/inbox-offline.html',entry);
}
self.addEventListener('install',event=>event.waitUntil(self.skipWaiting()));
self.addEventListener('activate',event=>event.waitUntil(self.clients.claim()));
self.addEventListener('message',event=>{
 if(event.data!=='lumen-inbox-offline:prepare'||!event.ports[0]||!event.source?.url||new URL(event.source.url).origin!==self.location.origin)return;
 event.waitUntil(prepare().then(()=>event.ports[0].postMessage({ok:true})).catch(()=>event.ports[0].postMessage({ok:false})));
});
self.addEventListener('fetch',event=>{
 const url=new URL(event.request.url);if(event.request.method!=='GET'||url.origin!==self.location.origin)return;
 const navigation=event.request.mode==='navigate'&&(url.pathname==='/inbox-offline.html'||(url.pathname==='/'&&url.searchParams.get('app')==='inbox'));
 if(navigation){event.respondWith(fetch(event.request).catch(async()=>{const cached=await caches.match('/inbox-offline.html',{cacheName:name});return cached||Response.error();}));return;}
 if(staticPath(url.pathname)&&!url.search)event.respondWith(caches.match(url.pathname,{cacheName:name}).then(value=>value||fetch(event.request)));
});
