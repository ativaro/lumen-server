async page => {
 // What a page does when it opens, and in which order. The account is asked for by the page itself, before any code of
 // it has run; work that no first screen waits for (Chat reads what has arrived, and sends what was written without a
 // connection) waits until the browser has nothing else to do. Every /api call is answered here with made-up data.
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private loopback only');
 const browser=page.context().browser(),errors=[],calls=[];
 const check=(passed,label)=>{if(!passed)throw Error(label+' '+JSON.stringify({calls,errors}));};
 const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
 const now='2026-12-08T12:00:00Z';
 const context=await browser.newContext({viewport:{width:1400,height:900}}),p=await context.newPage();
 p.on('pageerror',e=>errors.push(e.message));
 await p.addInitScript(()=>{
  localStorage.setItem('lumen-language','de');localStorage.setItem('lumen-appearance','graphite');
  window.EventSource=class{constructor(){setTimeout(()=>this.onopen?.(),0);}close(){}addEventListener(){}};
  // The test decides when the browser has nothing else to do.
  window.__idle=[];window.requestIdleCallback=run=>window.__idle.push(run);window.cancelIdleCallback=()=>{};
 });
 await p.route('**/api/**',async route=>{
  const request=route.request(),path=new URL(request.url()).pathname.slice(4);
  calls.push(request.method()+' '+path);
  if(path==='/me')return route.fulfill({json:{user:{id:'user-a',name:'Person A',email:'a@test.invalid',csrf:'csrf-a',admin:false},can_create:true}});
  if(path==='/status')return route.fulfill({json:{ready:true}});
  if(path==='/health')return route.fulfill({json:{worker:true}});
  if(path==='/chats')return route.fulfill({json:{chats:[],names:{}}});
  if(path==='/chats/linked')return route.fulfill({json:{places:[],chats:[],names:{}}});
  if(path==='/conversations')return route.fulfill({json:{items:[{id:'t2',title:'Gespraech-A',state:'completed',created:now,conversation_id:'c1',can_write:true}],next:null}});
  if(path==='/sync-preferences')return route.fulfill({json:{enabled:false,revision:1,profile:{language:'de',appearance:'graphite'}}});
  if(path==='/notifications/count')return route.fulfill({json:{unread:0,next_change:null}});
  return route.fulfill({json:[]});
 });
 await p.goto(origin+'/',{waitUntil:'commit'});
 // The page names the request for the account itself, so that it goes out beside the loading of its code.
 await p.waitForSelector('link[rel=preload]',{state:'attached',timeout:30000});
 const named=await p.evaluate(()=>{const link=document.querySelector('link[rel=preload][as=fetch][href="/api/me"]');return link&&link.crossOrigin;});
 check(named==='anonymous','the page does not ask for the account before its code runs');
 await p.waitForSelector('.panorama-rail',{state:'visible',timeout:30000});
 await sleep(2000);
 check(!calls.includes('GET /chats'),'Chat read its list before the browser was idle: '+calls.join(','));
 // Once the browser is idle, what waited is done.
 await p.evaluate(()=>{for(const run of window.__idle.splice(0))run({didTimeout:false,timeRemaining:()=>50});});
 for(let waited=0;!calls.includes('GET /chats')&&waited<10000;waited+=100)await sleep(100);
 check(calls.includes('GET /chats'),'Chat never read its list');
 check(!errors.length,'page errors');
 await context.close();
 return {calls:calls.length};
}
