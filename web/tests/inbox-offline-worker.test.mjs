import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import vm from 'node:vm';
const code=await readFile(new URL('../public/inbox-offline-sw.js',import.meta.url),'utf8');
const handlers={},cache=new Map([['/inbox-offline.html',new Response('working old entry')]]),fetched=[];
let failed=true,evil=false;
const context={Set,Error,URL,Response,self:{location:{origin:'https://lumen.test'},addEventListener:(name,fn)=>handlers[name]=fn},caches:{open:async()=>({match:async path=>cache.get(path),put:async(path,value)=>cache.set(path,value)})},fetch:async(path,options)=>{assert.equal(options.credentials,'omit');fetched.push(path);if(path==='/inbox-assets.json')return Response.json({'inbox-offline.html':{file:evil?'api/me':'assets/entry-new.js',imports:['_editor.js']},'_editor.js':{file:'assets/editor-new.js'}});if(failed&&path==='/assets/editor-new.js')return new Response('',{status:503});return new Response(path==='/inbox-offline.html'?'new entry':path);}};
vm.runInNewContext(code,context);
async function prepare(){let pending,reply;handlers.message({data:'lumen-inbox-offline:prepare',source:{url:'https://lumen.test/inbox-offline.html'},ports:[{postMessage:value=>reply=value}],waitUntil:value=>pending=value});await pending;return reply;}
assert.equal((await prepare()).ok,false);assert.equal(await cache.get('/inbox-offline.html').clone().text(),'working old entry');
failed=false;assert.equal((await prepare()).ok,true);assert.equal(await cache.get('/inbox-offline.html').clone().text(),'new entry');
evil=true;assert.equal((await prepare()).ok,false);assert.equal(await cache.get('/inbox-offline.html').clone().text(),'new entry');
assert.equal(fetched.some(path=>path.startsWith('/api')||path.includes('token')),false);
let intercepts=0;for(const path of ['/api/me','/api/inbox/drafts','/bridge/vault','/?app=projects'])handlers.fetch({request:{url:'https://lumen.test'+path,method:'GET',mode:path.startsWith('/?')?'navigate':'cors'},respondWith:()=>intercepts++});assert.equal(intercepts,0);
console.log('Offline worker preserves the previous entry after failed updates; caches public graph only');
