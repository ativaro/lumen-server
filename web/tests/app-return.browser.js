async page => {
 // Returning to an app: what shows, how fast, and what must never show again. The page's origin serves the built
 // web app; every /api call is answered here with made-up data for two made-up accounts.
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private loopback only');
 const browser=page.context().browser(),checks=[],times={},errors=[];
 const check=(passed,label)=>checks.push({passed:!!passed,label});
 const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
 const now='2026-12-08T12:00:00Z',delay=300;
 const apps={
  drive:{label:'Drive',root:'main',marker:'Datei',list:/^\/drive\/browse$/},
  bookmarks:{label:'Lesezeichen',root:'main',marker:'Lesezeichen',list:/^\/bookmarks$/},
  notes:{label:'Notes',root:'main',marker:'Notiz',list:/^\/documents$/},
  projects:{label:'Projekte',root:'main',marker:'Projekt',list:/^\/project-collections$/},
  code:{label:'Code & Automation',root:'main',marker:'Automation',list:/^\/code-library$/},
  conversations:{label:'Gespräche',root:'.panorama-rail',marker:'Gespraech',list:/^\/conversations$/},
 };
 const task=(who,id,extra)=>({id,title:'Auftrag-'+who,prompt:'Frage '+id,state:'completed',result:'Antwort '+id,error:null,created:now,updated:now,revision:1,kind:'assistant',conversation_id:'c1',conversation_title:'Gespraech-'+who,can_write:true,attachments:[],...extra});
 function answer(server,path){
  const who=server.who,rows=make=>['',server.removed?null:'weg-'].filter(x=>x!==null).map(make);
  if(path==='/me')return {user:{id:'user-'+who,name:'Person '+who,email:who+'@test.invalid',csrf:'csrf-'+who+'-'+server.logins,admin:false},can_create:true};
  if(path==='/status')return {ready:true};
  if(path==='/health')return {worker:true};
  if(path==='/drive/browse')return {items:rows(x=>({id:x+'file',family:x+'file',name:x+'Datei-'+who+'.md',mime:'text/markdown',size:80,version:1,revision:1,current:true,trashed:false,folder_id:null,can_write:true,created:now,updated:now})),folders:[],next_offset:null,matches:[],trash_count:0};
  if(path==='/files-storage')return {used:80,limit:10000,files:80,application:0};
  if(path==='/photos/settings')return {supported_mimes:[],libraries:[],can_create:true};
  if(path==='/bookmarks')return {tiles:rows(x=>({id:x+'tile',url:'https://example.invalid/'+x,name:x+'Lesezeichen-'+who,group:'',note:'',noted:null,state:'unchecked',title:'',checked:null,logo:false})),trash:[]};
  if(path==='/bookmarks/check')return {tiles:[]};
  if(path==='/documents')return rows(x=>({id:x+'note',kind:'note',title:x+'Notiz-'+who,body:'Text',collection:'',revision:1,can_write:true,updated:now,created:now,tags:[]}));
  if(path==='/note-collections')return [];
  if(path==='/note-drafts/tags')return {tags:[],body:'Text'};
  if(path==='/chats/linked')return {places:[],chats:[],names:{}};
  if(path==='/memory/search-status')return {mode:'text'};
  if(path==='/project-collections')return {items:rows(x=>({id:x+'project',title:x+'Projekt-'+who,notes:'',archived:false,revision:1,role:'owner',updated:now})),next_offset:null};
  if(path==='/code-library')return {items:rows(x=>({id:x+'entry',kind:'automation',title:x+'Automation-'+who,description:'',definition:{},project_id:null,favorite:false,archived:false,revision:1,last_task:null,updated:now,created:now})),next:null};
  if(path==='/conversations')return {items:[{id:'t2',title:'Gespraech-'+who,state:'completed',created:now,conversation_id:'c1',can_write:true}],next:null};
  if(path==='/conversations/c1'||path==='/tasks/t2')return task(who,'t2',{parent_id:'t1'});
  if(path==='/tasks/t2/history')return [task(who,'t1'),task(who,'t2',{parent_id:'t1'})];
  if(path==='/tasks')return [task(who,'t9',{conversation_id:'c9'})];
  if(path==='/sync-preferences')return {enabled:false,revision:1,profile:{language:'de',appearance:'graphite'}};
  if(path==='/notifications/count')return {unread:0,next_change:null};
  if(path==='/notifications/feed')return {items:[],next:null};
  if(path==='/chats')return {chats:[],names:{}};
  return [];
 }
 async function world(start='home',before){
  const server={who:'A',signedIn:true,logins:0,delay,removed:false,fail:null,calls:[]};
  const context=await browser.newContext({viewport:{width:1600,height:1000}}),p=await context.newPage();
  p.on('pageerror',e=>errors.push(e.message+' @ '+(e.stack||'').split('\n')[1]?.trim()));
  await p.addInitScript(()=>{
   localStorage.setItem('lumen-language','de');localStorage.setItem('lumen-appearance','graphite');
   window.EventSource=class{constructor(){window.__stream=this;setTimeout(()=>this.onopen?.(),0);}close(){}addEventListener(){}};
  });
  await p.route('**/api/**',async route=>{
   const request=route.request(),path=new URL(request.url()).pathname.slice(4);
   server.calls.push(request.method()+' '+path);
   await sleep(server.delay);
   try{
    if(path==='/auth/logout'){server.signedIn=false;return await route.fulfill({json:{}});}
    if(path==='/auth/login'){server.signedIn=true;server.who='B';server.logins++;return await route.fulfill({json:{}});}
    if(!server.signedIn&&path!=='/status')return await route.fulfill({status:401,json:{detail:'Anmeldung erforderlich.'}});
    if(server.fail?.path.test(path))return server.fail.status?await route.fulfill({status:server.fail.status,json:{detail:'Abgleich nicht möglich.'}}):await route.abort('failed');
    await route.fulfill({json:answer(server,path)});
   }catch{/* the page cancelled the read or closed */}
  });
  if(before)await before(p);
  await p.goto(origin+'/?app='+start);
  await p.locator('nav.panorama-apps').waitFor({state:'attached'});
  return {server,context,p};
 }
 // Click in the app navigation, then the time until the marker stands in the app (or a failure after `limit`).
 const visit=(p,app,marker=app.marker+'-A',limit=8000)=>p.evaluate(({label,root,marker,limit})=>new Promise((resolve,reject)=>{
  const button=[...document.querySelectorAll('nav.panorama-apps button')].find(b=>b.textContent.trim()===label);
  if(!button)return reject(Error('No app button '+label));
  let done=false,start=0;
  const end=ok=>{done=true;observer.disconnect();clearInterval(timer);ok?resolve(Math.round(performance.now()-start)):reject(Error('Not shown: '+marker+' in '+label));};
  const look=()=>{if(done)return;if(document.querySelector(root)?.innerText.includes(marker))end(true);else if(performance.now()-start>limit)end(false);};
  const observer=new MutationObserver(look);observer.observe(document.body,{subtree:true,childList:true,characterData:true,attributes:true});
  const timer=setInterval(look,10);start=performance.now();button.click();look();
 }),{...app,marker,limit});
 const away=async p=>{await p.locator('a.brand').click();await sleep(delay*2+200);};
 const settle=()=>sleep(delay*2+500);
 // Every text that appears from now on, searched for one of the first account.
 const watch=p=>p.evaluate(()=>{
  window.__leaks=[];
  const look=()=>{const found=document.body.innerText.match(/(Datei|Lesezeichen|Notiz|Projekt|Automation|Gespraech|Auftrag|Person)[- ]A\b/);if(found)window.__leaks.push(found[0]);};
  new MutationObserver(look).observe(document.body,{subtree:true,childList:true,characterData:true,attributes:true});
 });
 // Whether a text appears anywhere from now on.
 const spy=(p,text)=>p.evaluate(text=>{window.__spied=false;const look=()=>{if(document.body.innerText.includes(text))window.__spied=true;};window.__spy?.disconnect();window.__spy=new MutationObserver(look);window.__spy.observe(document.body,{subtree:true,childList:true,characterData:true,attributes:true});},text);
 const logout=async p=>{await p.locator('details.account-menu summary').click();await p.getByRole('button',{name:'Abmelden'}).click();await p.locator('input[type=password]').first().waitFor();};
 const login=async p=>{await p.locator('input[name=email]').fill('b@test.invalid');await p.locator('input[name=password]').fill('probe-only-password');await p.getByRole('button',{name:'Anmelden',exact:true}).click();await p.locator('nav.panorama-apps').waitFor({state:'attached'});};
 const step=async(label,run)=>{try{await run();}catch(error){check(false,label+': '+String(error.message||error).split('\n')[0]);}};

 await step('times',async()=>{
  // Slow network: 150 ms and 5 Mbit/s for the app's own files, 300 ms for every answer of the API.
  const {p,context}=await world('home',async p=>{const cdp=await p.context().newCDPSession(p);await cdp.send('Network.enable');await cdp.send('Network.emulateNetworkConditions',{offline:false,latency:150,downloadThroughput:625000,uploadThroughput:125000});});
  await sleep(8000);
  for(const [id,app] of Object.entries(apps)){times[id]={first:await visit(p,app),back:[]};await settle();}
  for(let round=0;round<3;round++)for(const [id,app] of Object.entries(apps)){await away(p);times[id].back.push(await visit(p,app));await settle();}
  for(const value of Object.values(times))value.back=value.back.sort((a,b)=>a-b)[1];
  for(const [id,value] of Object.entries(times))check(value.back<100,id+': return shows the last state without waiting ('+value.back+' ms)');
  await context.close();
 });

 for(const how of ['logout','another tab'])await step('account change by '+how,async()=>{
  const {p,server,context}=await world();
  for(const app of Object.values(apps)){await visit(p,app);await settle();}
  if(how==='logout')await logout(p);
  else{server.who='B';server.logins++;await p.evaluate(()=>window.__stream.onopen());await p.locator('input[type=password]').first().waitFor();}
  await watch(p);server.delay=1200;
  await login(p);
  for(const app of Object.values(apps))await visit(p,app,app.marker+'-B');
  const leaks=await p.evaluate(()=>window.__leaks);
  check(!leaks.length,'Account change by '+how+': nothing of the first account shows ('+[...new Set(leaks)].join(',')+')');
  await context.close();
 });

 await step('task list across accounts',async()=>{
  const {p,server,context}=await world('tasks');
  await p.getByText('Auftrag-A').first().waitFor();
  await logout(p);await watch(p);server.delay=1500;await login(p);
  await p.getByText('Auftrag-B').first().waitFor();
  const leaks=await p.evaluate(()=>window.__leaks);
  check(!leaks.length,'The task list of the first account never shows to the second ('+[...new Set(leaks)].join(',')+')');
  await context.close();
 });

 for(const how of ['a write in this browser','an event'])await step('removal by '+how,async()=>{
  const {p,server,context}=await world();
  for(const id of ['drive','notes','projects','code']){await visit(p,apps[id],'weg-'+apps[id].marker);await settle();}
  await visit(p,apps.bookmarks,'weg-Lesezeichen');await settle();
  if(how==='an event'){await away(p);server.removed=true;await p.evaluate(()=>window.__stream.onmessage({data:JSON.stringify({kind:'file.trashed',payload:{}})}));}
  else{
   server.removed=true;
   await p.getByRole('button',{name:'Details zu weg-Lesezeichen-A',exact:true}).click();
   await p.getByRole('button',{name:'In den Papierkorb',exact:true}).click();
   await settle();await away(p);
  }
  server.delay=1200;
  for(const id of ['drive','notes','projects','code','bookmarks']){
   await spy(p,'weg-'+apps[id].marker);
   await visit(p,apps[id]);
   check(!await p.evaluate(()=>window.__spied),'After removal by '+how+' the removed entry never shows again in '+id);
   await away(p);
  }
  await context.close();
 });

 await step('removal nobody told this browser about',async()=>{
  const {p,server,context}=await world();
  await visit(p,apps.drive,'weg-Datei');await settle();await away(p);server.removed=true;
  await visit(p,apps.drive);await settle();
  check(!(await p.locator('main').innerText()).includes('weg-Datei'),'A removal without any news is gone once the read behind it has answered');
  await context.close();
 });

 for(const [id,app] of Object.entries(apps))await step('failed read in '+id,async()=>{
  const {p,server,context}=await world();
  await visit(p,app);await settle();await away(p);
  server.fail={path:app.list,status:0};
  await visit(p,app,app.marker+'-A',1500);
  await p.getByRole('alert').first().waitFor({timeout:5000});
  check((await p.locator(app.root).innerText()).includes(app.marker+'-A'),id+': a failed read keeps the last state and says so');
  server.fail=null;await away(p);await visit(p,app);await settle();await away(p);
  server.fail={path:app.list,status:403};
  await p.evaluate(label=>[...document.querySelectorAll('nav.panorama-apps button')].find(b=>b.textContent.trim()===label).click(),app.label);
  await p.getByRole('alert').first().waitFor({timeout:5000});await settle();
  check(!(await p.locator(app.root).innerText()).includes(app.marker+'-A'),id+': a refused read takes the last state off the screen');
  await context.close();
 });

 await step('earlier turns',async()=>{
  const {p,context}=await world('conversations');
  const row=p.locator('.panorama-rail .list-row').first();await row.waitFor();await settle();
  const open=()=>p.evaluate(()=>new Promise((resolve,reject)=>{
   const main=document.querySelector('main'),start=performance.now();
   const timer=setInterval(()=>{if(main.innerText.includes('Antwort t2')){clearInterval(timer);resolve(main.innerText.includes('Antwort t1'));}else if(performance.now()-start>8000){clearInterval(timer);reject(Error('Conversation did not open'));}},5);
   document.querySelector('.panorama-rail .list-row').click();
  }));
  check(await open(),'A conversation opens with its earlier turns already in place');
  await context.close();
 });

 await step('code of an app that could not be fetched ahead',async()=>{
  let blocked=true,tries=0;
  const {p,context}=await world('home',async p=>{await p.route(/\/assets\/files-[^/]+\.js$/,route=>{tries++;return blocked?route.abort('failed'):route.continue();});});
  await sleep(5000);blocked=false;
  check(tries>0,'The code of Drive is fetched ahead, before anyone opens it');
  await p.evaluate(()=>[...document.querySelectorAll('nav.panorama-apps button')].find(b=>b.textContent.trim()==='Drive').click());
  // Chromium may or may not try again: either the app opens, or the page says so and a reload opens it.
  const reload=p.getByRole('button',{name:'Neu laden',exact:true});
  await reload.or(p.getByText('Datei-A.md').first()).waitFor();
  if(await reload.count()){await reload.click();await p.getByText('Datei-A.md').first().waitFor();}
  check(true,'Code that failed to be fetched ahead leaves no empty page ('+tries+' requests)');
  await context.close();
 });

 check(!errors.length,'No browser runtime errors'+(errors.length?': '+[...new Set(errors)].slice(0,3).join(' | '):''));
 return {passed:checks.every(c=>c.passed),failed:checks.filter(c=>!c.passed).map(c=>c.label),checks:checks.length,times};
}
