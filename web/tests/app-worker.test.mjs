// node web/tests/app-worker.test.mjs
// The worker that lets Lumen open without a connection (public/sw.js), run against a stand-in for the browser.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import vm from 'node:vm';
const code=await readFile(new URL('../public/sw.js',import.meta.url),'utf8');
const origin='https://lumen.test';
const handlers={},cache=new Map([['/',new Response('working old page')],['/assets/old-1.js',new Response('old')]]),dropped=[],fetched=[];
let broken=false,evil=false,offline=false,proxy=false,expired=false;
const key=value=>typeof value==='string'?value:new URL(value.url).pathname+new URL(value.url).search;
const store={match:async value=>cache.get(key(value))?.clone(),put:async(path,value)=>void cache.set(path,value),delete:async value=>cache.delete(key(value)),keys:async()=>[...cache.keys()].map(path=>({url:origin+path}))};
// The number on the icon, and the device's store for what another app shares.
const badges=[];let counted={unread:3},full=false;
const kept=new Map(),answer=value=>{const request={};queueMicrotask(()=>{request.result=value;request.onsuccess?.();});return request;};
const indexedDB={open(name,version){
 assert.deepEqual([name,version],['lumen-shared',1]);
 return answer({createObjectStore:store=>assert.equal(store,'picked'),close(){},transaction(){const transaction={};
  transaction.objectStore=()=>({get:key=>answer(kept.get(key)),put:(value,key)=>{if(!full)kept.set(key,value);setTimeout(()=>full?transaction.onabort():transaction.oncomplete());}});
  return transaction;}});
}};
const calls=new Map(),streams=new Set();
class EventSource {
 constructor(url){assert.equal(url,'/api/events/stream?tail=true');streams.add(this);queueMicrotask(()=>this.onopen?.());}
 close(){streams.delete(this);}
}
const fetch=async(request,options)=>{
 if(typeof request==='string'&&request.startsWith('/api/notifications/')&&calls.has(request))return Response.json(calls.get(request));
 if(offline)throw new TypeError('offline');
 if(request==='/api/notifications/count')return counted?Response.json(counted):Response.json({detail:'Bitte anmelden.'},{status:401});
 // „Später“ on a call: the page's own request, with her session and its proof against forgery.
 if(request==='/api/me')return expired?Response.json({detail:'Bitte anmelden.'},{status:401}):Response.json({user:{csrf:'proof'}});
 if(typeof request==='string'&&request.startsWith('/api/meetings/')){posted.push([request,options.method,options.headers['X-Lumen-CSRF'],options.body]);return new Response('{}');}
 if(typeof request!=='string')return proxy?new Response('bad gateway',{status:502}):new Response('from the server');
 assert.equal(options.credentials,'omit');fetched.push(request);
 if(request==='/app-assets.json')return Response.json({'index.html':{file:evil?'api/me':'assets/main-2.js',css:['assets/main-2.css'],imports:['_chat.js']},'_chat.js':{file:'assets/chat-2.js',assets:['assets/font-2.woff2']}});
 if(broken&&request==='/assets/chat-2.js')return new Response('',{status:503});
 return new Response(request==='/'?'new page':request);
};
// Windows of the app and what the worker shows. A window answers what it shows, or stays silent.
let open=[];const shown=[],opened=[],told=[],posted=[];
const view=(path,focused,shows)=>({url:origin+path,focused,focus:async()=>void told.push('focus '+path),
 postMessage:(value,ports)=>value.lumen==='shows'?shows&&ports[0].postMessage({in:true,...shows}):void told.push(value)});
vm.runInNewContext(code,{EventSource,Set,Error,URL,Response,Promise,setTimeout,clearTimeout,fetch,MessageChannel,indexedDB,
 self:{navigator:{setAppBadge:async number=>void badges.push(number)},location:{origin},addEventListener:(name,fn)=>handlers[name]=fn,registration:{getNotifications:async({tag})=>shown.filter(row=>row.tag===tag&&row.close),showNotification:async(title,options)=>void shown.push({title,...options,close(){this.closed=true;}})},clients:{matchAll:async()=>open,openWindow:async url=>void opened.push(url)}},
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

// Mitteilungen (Web Push). What arrives is shown unless the window she is in already shows it.
async function push(message){let pending;const before=shown.length;handlers.push({data:{json:()=>message},waitUntil:value=>pending=value});await pending;return shown.length>before;}
const chat={title:'Lumen: Neue Nachricht von Anna',tag:'lumen-chat-c1',url:'/?app=chat&chat=c1&message=4',ring:false,always:false,id:4};
assert.equal(await push(chat),true,'no window');
assert.deepEqual(JSON.parse(JSON.stringify(shown.at(-1))),{title:chat.title,tag:chat.tag,renotify:true,requireInteraction:false,actions:[],icon:'/app-icons/lumen-notification.png',data:{url:chat.url,id:4}});
for(const [windows,expected,why] of [
 [[view('/?app=chat',true,{chat:'c1',task:''})],false,'she reads this chat'],
 [[view('/?app=chat',false,{chat:'c1',task:''})],true,'the window is behind another one'],
 [[view('/?app=chat',true,{chat:'c2',task:''})],true,'another chat'],
 [[view('/?app=files',true,{chat:'',task:''})],true,'another page'],
 [[view('/?app=chat',true)],true,'a window that does not answer'],
 [[view('/?app=chat&presentation=desktop',true,{chat:'c1'})],true,'a window of Lumen Desktop is not this browser'],
 [[view('/recovery.html',true,{chat:'c1'})],true,'not the app'],
]){open=windows;assert.equal(await push(chat),expected,why);}
const task={...chat,tag:'lumen-notification-7',url:'/?app=conversations&task=t1'};
open=[view('/?app=conversations',true,{chat:'',task:'t1'})];assert.equal(await push(task),false,'she reads this conversation');
// A call: any window she is in rings itself. Without one the notice stays until she taps it.
const call={...chat,tag:'lumen-notification-8',url:'/?app=chat&chat=c1&meeting=m1',ring:true};
open=[view('/?app=files',true,{})];assert.equal(await push(call),false);
open=[view('/?app=files',false,{})];const actions=[{action:'accept',title:'Annehmen'},{action:'decline',title:'Ablehnen'}];
assert.equal(await push({...call,actions}),true);assert.equal(shown.at(-1).requireInteraction,true);assert.deepEqual(JSON.parse(JSON.stringify(shown.at(-1).actions)),actions);
const groupActions=[{action:'accept',title:'Annehmen'},{action:'later',title:'Später'}];
assert.equal(await push({...call,actions:groupActions}),true);assert.deepEqual(JSON.parse(JSON.stringify(shown.at(-1).actions)),groupActions);
// The sign-in mask rings for nobody, and an old tab does not say: there the call is shown.
open=[view('/?app=chat',true,{in:false})];assert.equal(await push(call),true,'signed out');
open=[view('/?app=chat',true)];assert.equal(await push(call),true,'an old tab');
// Safari shows every message.
open=[view('/?app=chat',true,{chat:'c1'})];assert.equal(await push({...chat,always:true}),true);

async function click(url){let pending,closed=false;handlers.notificationclick({notification:{data:{url},close:()=>closed=true},waitUntil:value=>pending=value});await pending;assert.ok(closed);}
open=[];await click(chat.url);assert.deepEqual(opened,[origin+chat.url]);
open=[view('/?app=files',false,{}),view('/?app=home',true,{})];told.length=0;await click(chat.url);
assert.deepEqual(JSON.parse(JSON.stringify(told)),['focus /?app=home',{lumen:'open',url:chat.url}]);
// A window that does not take a click there (an old tab, the sign-in mask) is left as it is: a new one opens.
for(const stale of [view('/?app=files',true),view('/?app=files',true,{in:false})]){
 open=[stale];told.length=0;opened.length=0;await click(chat.url);assert.deepEqual([told,opened],[[],[origin+chat.url]]);
}
open=[view('/?app=files',true),view('/?app=home',false,{})];told.length=0;opened.length=0;await click(chat.url);
assert.deepEqual([told[0],opened.length],['focus /?app=home',0],'the window that answers');
told.length=0;opened.length=0;await click('https://elsewhere.test/x');assert.deepEqual([told.length,opened.length],[0,0],'never another site');
// „Ablehnen“ ends the ringing, says no and opens nothing; „Annehmen“ opens the call to go straight in.
async function act(action,url){let pending;handlers.notificationclick({action,notification:{data:{url},close:()=>{}},waitUntil:value=>pending=value});await pending;}
offline=false;open=[];opened.length=0;await act('decline',call.url);assert.deepEqual(posted,[['/api/meetings/m1/later','POST','proof','{"declined":true}']]);assert.equal(opened.length,0);
await act('accept',call.url);assert.deepEqual(opened,[origin+call.url+'&accept=1']);
// A group: „Später“ only stops the ringing. „Annehmen“ goes straight in too.
posted.length=0;opened.length=0;await act('later',call.url);assert.deepEqual(posted,[['/api/meetings/m1/later','POST','proof','{}']]);assert.equal(opened.length,0);
await act('accept',call.url);assert.deepEqual(opened,[origin+call.url+'&accept=1']);
expired=true;posted.length=0;opened.length=0;await act('later',call.url);assert.deepEqual([posted,opened],[[],[origin+call.url]]);
// Signed out by now, „Ablehnen“ can say nothing: Lumen opens and she sees why.
expired=true;posted.length=0;opened.length=0;await act('decline',call.url);assert.deepEqual([posted,opened],[[],[origin+call.url]]);
// A push sets the number on the icon. Without a count (signed out) the number stays as it is and the Mitteilung comes.
offline=false;open=[];badges.length=0;assert.equal(await push(chat),true);assert.deepEqual(badges,[3]);
counted=null;assert.equal(await push(chat),true);assert.deepEqual(badges,[3]);

// Even without an open tab, the worker follows an actual ring through its end. The missed entry stays unread.
offline=false;open=[];
for(const [id,finish] of [[11,{read:true,resolved:true}],[12,{read:true}],[13,{origin:{ring_left:0}}]]){
 const path='/api/notifications/'+id,tag='lumen-notification-'+id;
 calls.set(path,{id,read:false,origin:{meeting:'m1',ring_left:45}});
 const sent=push({...call,id,tag,missed:'Lumen: Verpasster Anruf von Anna'});
 await new Promise(done=>setImmediate(done));
 const ring=shown.at(-1),before=shown.length;
 assert.equal(ring.tag,tag);
 assert.ok(!ring.closed);
 calls.set(path,{...calls.get(path),...finish});
 for(const stream of streams)stream.onmessage({data:JSON.stringify({kind:'notification.changed',payload:{id}})});
 await sent;
 if(id===13){
  // Unread and over: it stays as a missed call, under the same tag, without ringing and buttons.
  const left=shown.at(-1);
  assert.equal(shown.length,before+1,'the missed call went from the screen');
  assert.deepEqual([left.title,left.tag,left.silent,left.data.id,left.data.ring],['Lumen: Verpasster Anruf von Anna',tag,true,13,undefined]);
  assert.ok(!left.requireInteraction&&!left.actions&&!left.renotify);
 }else{assert.ok(ring.closed,'an answered call stayed on screen');assert.equal(shown.length,before);}
 assert.equal(streams.size,0);
}
assert.equal(calls.get('/api/notifications/13').read,false);
assert.ok(!shown.find(row=>row.tag===chat.tag).closed);

// What another app shares: kept on the device for the page to ask where it goes.
async function share(fields,{referrer='',destination='document'}={}){
 const data=new FormData();for(const[name,value]of fields)data.append(name,value);
 let reply;handlers.fetch({request:{url:origin+'/share',method:'POST',mode:'navigate',referrer,destination,formData:async()=>data},respondWith:value=>reply=value});
 const response=await reply;assert.equal(response.status,303);return response.headers.get('location');
}
const stored=()=>{const value=kept.get('/');return value&&JSON.parse(JSON.stringify([value.text,value.files.map(file=>file.name)]));};
// A form of another website, a frame, and a full device keep nothing, and the page says so.
for(const how of [{referrer:'https://elsewhere.test/'},{destination:'iframe'}])assert.equal(await share([['text','hineingeschoben']],how),origin+'/?share=failed');
full=true;assert.equal(await share([['text','zu viel']]),origin+'/?share=failed');full=false;
assert.equal(stored(),undefined);
assert.equal(await share([['title',''],['text','']]),origin+'/');assert.equal(stored(),undefined,'nothing shared');
assert.equal(await share([['title','Seite'],['text','Seite'],['url','']]),origin+'/');
assert.deepEqual(stored(),['Seite',[]]);
// What waits stays; the address an app repeats in its text comes once.
await share([['title','Karte'],['text','Schau: https://example.test/a'],['url','https://example.test/a'],['files',new File(['1'],'a.jpg')],['files',new File(['2'],'b.pdf')],['files',new File([],'')]],{referrer:'android-app://org.example/'});
assert.deepEqual(stored(),['Seite\nKarte\nSchau: https://example.test/a',['a.jpg','b.pdf']]);
// No other POST is the worker's.
for(const path of ['/api/chats','/share/x']){let touched=false;handlers.fetch({request:{url:origin+path,method:'POST'},respondWith:()=>touched=true});assert.equal(touched,false,path);}
console.log('The worker keeps the app, keeps the old page after a failed update, never touches the API, shows Mitteilungen, and keeps what is shared');
