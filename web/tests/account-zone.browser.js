async page => {
 // The server names times to the person ("Offen bis …" in the Mitteilung of a request, the clock of every run, quiet
 // hours) in the zone of her notification settings, which is UTC until she has saved them. The settings form shows the
 // zone of her browser at that point; the page now hands it over once, as it does her language, so that the Mitteilung
 // and its header (the browser's time) agree. Once she has saved settings of her own the page never touches them.
 // Mocked API, no server; the browser of this test lives in America/New_York, where the hour differs from UTC by five.
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private loopback only');
 const browser=page.context().browser(),errors=[];
 const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
 const delivery={modes:{},timezone:'UTC',quiet_from:22,quiet_until:8,digest_hour:9};
 async function open(saved,refuse){
  const seen=[],context=await browser.newContext({viewport:{width:1400,height:900},timezoneId:'America/New_York'}),p=await context.newPage();
  p.on('pageerror',e=>errors.push(e.message));
  await p.addInitScript(()=>{
   localStorage.setItem('lumen-language','de');localStorage.setItem('lumen-appearance','graphite');
   window.EventSource=class{constructor(){setTimeout(()=>this.onopen?.(),0);}close(){}addEventListener(){}};
  });
  await p.route('**/api/**',async route=>{
   const request=route.request(),path=new URL(request.url()).pathname.slice(4),method=request.method();
   if(path==='/notifications/delivery'){
    if(method==='PUT'){seen.push(request.postDataJSON());return refuse?route.fulfill({status:422,json:{detail:'Ungültige Eingabe.'}}):route.fulfill({json:{...request.postDataJSON(),revision:1}});}
    return route.fulfill({json:{...delivery,timezone:saved?'Europe/Zurich':'UTC',revision:saved?3:0}});
   }
   if(path==='/me')return route.fulfill({json:{user:{id:'user-a',name:'Person A',email:'a@test.invalid',csrf:'csrf-a',admin:false},can_create:true}});
   if(path==='/status')return route.fulfill({json:{ready:true}});
   if(path==='/health')return route.fulfill({json:{worker:true}});
   if(path==='/chats')return route.fulfill({json:{chats:[],names:{}}});
   if(path==='/chats/linked')return route.fulfill({json:{places:[],chats:[],names:{}}});
   if(path==='/sync-preferences')return route.fulfill({json:{enabled:false,revision:1,profile:{language:'de',appearance:'graphite'}}});
   if(path==='/notifications/count')return route.fulfill({json:{unread:0,next_change:null}});
   return route.fulfill({json:[]});
  });
  await p.goto(origin+'/',{waitUntil:'commit'});
  await p.waitForSelector('.panorama-rail',{state:'visible',timeout:30000});
  await sleep(1500);
  await context.close();
  return seen;
 }
 const first=await open(false,false);
 if(first.length!==1)throw Error('unsaved settings: the zone is handed over exactly once, got '+JSON.stringify(first));
 const [put]=first;
 if(put.timezone!=='America/New_York'||put.revision!==0)throw Error('the zone of the browser and the revision 0 of the form: '+JSON.stringify(put));
 if(JSON.stringify({...put,timezone:'UTC',revision:undefined})!==JSON.stringify({...delivery,revision:undefined}))throw Error('nothing but the zone changes: '+JSON.stringify(put));
 const kept=await open(true,false);
 if(kept.length)throw Error('settings she saved are never touched: '+JSON.stringify(kept));
 const refused=await open(false,true);
 if(refused.length!==1)throw Error('a refused hand-over is tried once and stays quiet: '+JSON.stringify(refused));
 // The form of the settings loads at the same time as the hand-over, and used to keep revision 0 while the server was at 1:
 // her first save on a page she opened directly was refused. The form takes the revision the hand-over made.
 const form=await browser.newContext({viewport:{width:1400,height:900},timezoneId:'America/New_York'}),fp=await form.newPage();
 let stored={...delivery,revision:0};const answers=[];
 fp.on('pageerror',e=>errors.push(e.message));
 await fp.addInitScript(()=>{
  localStorage.setItem('lumen-language','de');localStorage.setItem('lumen-appearance','graphite');
  window.EventSource=class{constructor(){setTimeout(()=>this.onopen?.(),0);}close(){}addEventListener(){}};
 });
 await fp.route('**/api/**',async route=>{
  const request=route.request(),path=new URL(request.url()).pathname.slice(4),method=request.method();
  if(path==='/notifications/delivery'){
   if(method==='PUT'){
    await sleep(800); // a server that takes its time: the form has loaded revision 0 by the time the hand-over is stored
    const body=request.postDataJSON();
    if(body.revision!==stored.revision){answers.push(409);return route.fulfill({status:409,json:{detail:'Die Einstellungen wurden inzwischen geändert.'}});}
    stored={...body,revision:body.revision+1};answers.push(200);return route.fulfill({json:stored});
   }
   return route.fulfill({json:stored});
  }
  if(path==='/me')return route.fulfill({json:{user:{id:'user-a',name:'Person A',email:'a@test.invalid',csrf:'csrf-a',admin:false},can_create:true}});
  if(path==='/status')return route.fulfill({json:{ready:true}});
  if(path==='/health')return route.fulfill({json:{worker:true}});
  if(path==='/sync-preferences')return route.fulfill({json:{enabled:false,revision:1,profile:{language:'de',appearance:'graphite'}}});
  if(path==='/notifications/count')return route.fulfill({json:{unread:0,next_change:null}});
  if(path==='/notifications/feed'||path==='/notifications')return route.fulfill({json:{items:[],next:null,unread:0}});
  return route.fulfill({json:[]});
 });
 await fp.goto(origin+'/?app=settings&section=notifications',{waitUntil:'commit'});
 await fp.getByText('Zustellung und Ruhezeit',{exact:true}).click();
 await fp.getByRole('button',{name:'Zustellung speichern',exact:true}).waitFor();
 for(let i=0;i<40&&stored.revision!==1;i++)await sleep(100);
 if(stored.revision!==1)throw Error('the hand-over did not reach the server: '+JSON.stringify(stored));
 await sleep(300);
 await fp.getByRole('button',{name:'Zustellung speichern',exact:true}).click();
 await fp.getByRole('status').filter({hasText:'Zustellung gespeichert.'}).waitFor({timeout:5000}).catch(()=>{});
 const alerts=await fp.getByRole('alert').allTextContents();
 await form.close();
 if(JSON.stringify(answers)!=='[200,200]'||alerts.length)throw Error('her first save after the hand-over is accepted, answers '+JSON.stringify(answers)+', alerts '+JSON.stringify(alerts));
 if(errors.length)throw Error('page errors '+JSON.stringify(errors));
 return {handedOver:put.timezone,firstSave:answers};
}
