async page => {
 // The account is read once when the page opens. The check that comes with the live connection does not read it again a
 // moment after: the page has just read it. Everything that asks later does read it: coming back to the tab, a denial, the
 // regular check, opening another app. Every /api call is answered here with made-up data; the live connection opens a little after the page.
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private loopback only');
 const browser=page.context().browser(),errors=[],calls=[];
 const check=(passed,label)=>{if(!passed)throw Error(label+' '+JSON.stringify({calls,errors}));};
 const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
 const count=name=>calls.filter(call=>call==='GET '+name).length;
 const now='2026-12-08T12:00:00Z';
 const context=await browser.newContext({viewport:{width:1400,height:900}}),p=await context.newPage();
 p.on('pageerror',e=>errors.push(e.message));
 await p.addInitScript(()=>{
  localStorage.setItem('lumen-language','de');localStorage.setItem('lumen-appearance','graphite');
  // Like the real stream, it opens after the page has read its account and not before.
  window.EventSource=class{constructor(){setTimeout(()=>this.onopen?.(),400);}close(){}addEventListener(){}};
 });
 await p.route('**/api/**',async route=>{
  const request=route.request(),path=new URL(request.url()).pathname.slice(4);
  calls.push(request.method()+' '+path);
  if(path==='/me')return route.fulfill({json:{user:{id:'user-a',name:'Person A',email:'a@test.invalid',csrf:'csrf-a',admin:false},can_create:true}});
  if(path==='/status')return route.fulfill({json:{ready:true}});
  if(path==='/health')return route.fulfill({json:{worker:true}});
  if(path==='/chats')return route.fulfill({json:{chats:[],names:{}}});
  if(path==='/documents'||path==='/note-collections')return route.fulfill({json:[]});
  if(path==='/note-drafts/tags')return route.fulfill({json:{tags:[],body:''}});
  if(path==='/chats/linked')return route.fulfill({json:{places:[],chats:[],names:{}}});
  if(path==='/conversations')return route.fulfill({json:{items:[{id:'t2',title:'Gespraech-A',state:'completed',created:now,conversation_id:'c1',can_write:true}],next:null}});
  if(path==='/sync-preferences')return route.fulfill({json:{enabled:false,revision:1,profile:{language:'de',appearance:'graphite'}}});
  if(path==='/notifications/count')return route.fulfill({json:{unread:0,next_change:null}});
  return route.fulfill({json:[]});
 });
 await p.goto(origin+'/',{waitUntil:'commit'});
 await p.waitForSelector('.panorama-rail',{state:'visible',timeout:30000});
 // The live connection has opened and what comes with it has been asked.
 for(let waited=0;count('/health')<2&&waited<10000;waited+=100)await sleep(100);
 await sleep(1500);
 check(count('/health')>=2,'the check with the live connection did not run');
 check(count('/me')===1,'the account was read '+count('/me')+' times when the page opened, not once');
 // Coming back to the tab asks for it again.
 await p.evaluate(()=>window.dispatchEvent(new Event('focus')));
 for(let waited=0;count('/me')<2&&waited<5000;waited+=100)await sleep(100);
 check(count('/me')===2,'coming back to the tab did not read the account again');
 // Opening another app asks for it again, as it always did.
 const before=count('/me');
 await p.evaluate(()=>[...document.querySelectorAll('nav.panorama-apps button')].find(b=>b.textContent.trim()==='Notes').click());
 for(let waited=0;count('/me')<=before&&waited<5000;waited+=100)await sleep(100);
 check(count('/me')>before,'changing the app did not read the account again');
 check(!errors.length,'page errors');
 await context.close();
 return {me:count('/me'),health:count('/health')};
}
