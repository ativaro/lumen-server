// node web/tests/app-worker.test.mjs
// The worker that lets Lumen open without a connection (public/sw.js), run against a stand-in for the browser.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import vm from 'node:vm';
const code=await readFile(new URL('../public/sw.js',import.meta.url),'utf8');
const origin='https://lumen.test';
const handlers={},cache=new Map([['/',new Response('working old page')],['/assets/old-1.js',new Response('old')]]),dropped=[],fetched=[];
let broken=false,evil=false,offline=false,proxy=false;
const key=value=>typeof value==='string'?value:new URL(value.url).pathname+new URL(value.url).search;
const store={match:async value=>cache.get(key(value))?.clone(),put:async(path,value)=>void cache.set(path,value),delete:async value=>cache.delete(key(value)),keys:async()=>[...cache.keys()].map(path=>({url:origin+path}))};
const fetch=async(request,options)=>{
 if(offline)throw new TypeError('offline');
 if(typeof request!=='string')return proxy?new Response('bad gateway',{status:502}):new Response('from the server');
 assert.equal(options.credentials,'omit');fetched.push(request);
 if(request==='/app-assets.json')return Response.json({'index.html':{file:evil?'api/me':'assets/main-2.js',css:['assets/main-2.css'],imports:['_chat.js']},'_chat.js':{file:'assets/chat-2.js',assets:['assets/font-2.woff2']}});
 if(broken&&request==='/assets/chat-2.js')return new Response('',{status:503});
 return new Response(request==='/'?'new page':request);
};
vm.runInNewContext(code,{Set,Error,URL,Response,Promise,setTimeout,clearTimeout,fetch,
 self:{location:{origin},addEventListener:(name,fn)=>handlers[name]=fn},
 caches:{open:async()=>store,match:async value=>store.match(value),delete:async name=>void dropped.push(name)}});

async function prepare(loaded=[]){let pending,reply;handlers.message({data:{prepare:loaded},source:{url:origin+'/'},ports:[{postMessage:value=>reply=value}],waitUntil:value=>pending=value});await pending;return reply.ok;}
const text=async path=>cache.get(path)?.clone().text();

// A file that does not arrive: the page that worked stays.
broken=true;assert.equal(await prepare(),false);assert.equal(await text('/'),'working old page');
// Everything arrives: the new page with all it loads; what only the old one loaded goes.
broken=false;
assert.equal(await prepare([origin+'/app-icons/ui/lumen-chat.svg',origin+'/lumen-brand.css?v=1',origin+'/api/me','https://elsewhere.test/lumen-x.png']),true);
assert.equal(await text('/'),'new page');
for(const path of ['/assets/main-2.js','/assets/main-2.css','/assets/chat-2.js','/assets/font-2.woff2','/inbox-offline.html','/inbox-message.html','/app-icons/ui/lumen-chat.svg','/lumen-brand.css?v=1','/lumen-start.js'])assert.ok(cache.has(path),path);
assert.equal(cache.has('/assets/old-1.js'),false);
assert.deepEqual(dropped,['lumen-inbox-static-v1']);
// A list that names anything but built files is refused.
evil=true;assert.equal(await prepare(),false);evil=false;
assert.equal(fetched.some(path=>path.startsWith('/api')||path.includes('elsewhere')),false);

async function ask(path,mode='cors'){let answer;handlers.fetch({request:{url:origin+path,method:'GET',mode},respondWith:value=>answer=value,waitUntil:()=>{}});return answer&&(await answer).text();}
// Nothing of the API, the bridge or another page is touched.
for(const [path,mode] of [['/api/me','cors'],['/api/chats','cors'],['/bridge/vault','cors'],['/api/drive/files/1/content','navigate'],['/recovery.html','navigate']])assert.equal(await ask(path,mode),undefined,path);
// With a server the page comes from it; without one the kept page, for Inbox its own.
assert.equal(await ask('/?app=chat','navigate'),'from the server');
proxy=true;assert.equal(await ask('/?app=chat','navigate'),'new page');proxy=false;
offline=true;
assert.equal(await ask('/?app=chat','navigate'),'new page');
assert.equal(await ask('/','navigate'),'new page');
assert.equal(await ask('/?app=inbox','navigate'),'/inbox-offline.html');
assert.equal(await ask('/assets/chat-2.js'),'/assets/chat-2.js');
assert.equal(await ask('/lumen-brand.css?v=1'),'/lumen-brand.css?v=1');
console.log('The worker keeps the app, keeps the old page after a failed update, and never touches the API');
