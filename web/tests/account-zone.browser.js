async page => {
 // The server names times to the person (the clock of every run, quiet hours, the daily overview) in her one zone.
 // While it has none, `/me` says so and the page hands over the zone of the browser once, before it builds anything:
 // no form reads the default "UTC" and saves it back. Without that word from `/me` the page writes nothing.
 // Mocked API, no server; the browser of this test lives in America/New_York, where the hour differs from UTC by five.
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private loopback only');
 const browser=page.context().browser(),errors=[];
 const sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
 const delivery={modes:{},timezone:'UTC',quiet_from:22,quiet_until:8,digest_hour:9};
 async function open({missing,refuse,path='/'}){
  const seen=[],context=await browser.newContext({viewport:{width:1400,height:900},locale:'en-US',timezoneId:'America/New_York'}),p=await context.newPage();
  let zone=missing?null:'Europe/Zurich';
  p.on('pageerror',e=>errors.push(e.message));
  await p.addInitScript(()=>{
   localStorage.setItem('lumen-language','de');localStorage.setItem('lumen-appearance','graphite');
   window.EventSource=class{constructor(){setTimeout(()=>this.onopen?.(),0);}close(){}addEventListener(){}};
  });
  await p.route('**/api/**',async route=>{
   const request=route.request(),at=new URL(request.url()).pathname.slice(4),method=request.method();
   if(at==='/me/timezone'){
    await sleep(800); // a server that takes its time: nothing of the page may read the settings meanwhile
    seen.push(method+' '+at+' '+JSON.stringify(request.postDataJSON()));
    if(refuse)return route.fulfill({status:422,json:{detail:'Ungültige Eingabe.'}});
    zone='Asia/Tokyo';return route.fulfill({json:{timezone:zone}});
   }
   if(at==='/notifications/delivery'){
    seen.push(method+' '+at+' '+(method==='PUT'?request.postDataJSON().timezone:zone));
    if(method==='PUT')return route.fulfill({json:{...request.postDataJSON(),revision:2}});
    return route.fulfill({json:{...delivery,timezone:zone||'UTC',revision:1}});
   }
   if(at==='/me')return route.fulfill({json:{user:{id:'user-a',name:'Person A',email:'a@test.invalid',csrf:'csrf-a',admin:false},can_create:true,...(missing?{time_zone_missing:true,language_missing:true}:{})}});
   if(at==='/status')return route.fulfill({json:{ready:true}});
   if(at==='/health')return route.fulfill({json:{worker:true}});
   if(at==='/chats')return route.fulfill({json:{chats:[],names:{}}});
   if(at==='/chats/linked')return route.fulfill({json:{places:[],chats:[],names:{}}});
   if(at==='/sync-preferences')return route.fulfill({json:{enabled:false,revision:1,profile:{language:'de',appearance:'graphite'}}});
   if(at==='/notifications/count')return route.fulfill({json:{unread:0,next_change:null}});
   if(at==='/notifications/feed'||at==='/notifications')return route.fulfill({json:{items:[],next:null,unread:0}});
   return route.fulfill({json:[]});
  });
  await p.goto(origin+path,{waitUntil:'commit'});
  if(path==='/')await p.waitForSelector('.panorama-rail',{state:'visible',timeout:30000});
  if(path==='/' && missing && !refuse)seen.push(await p.evaluate(async ()=>(await import('/src/account-zone.ts')).accountZone()));
  return {p,context,seen};
 }
 const handOver='PUT /me/timezone {"timezone":"America/New_York","language":"en"}';
 async function writes(options){
  const {context,seen}=await open(options);
  await sleep(1500);
  await context.close();
  if(options.missing && !options.refuse && !seen.includes('Asia/Tokyo'))throw Error('Ignored first device '+JSON.stringify(seen));
  return seen.filter(line=>line.startsWith('PUT'));
 }
 const first=await writes({missing:true});
 if(JSON.stringify(first)!==JSON.stringify([handOver]))throw Error('no zone yet: the browser\'s is handed over exactly once, got '+JSON.stringify(first));
 const kept=await writes({missing:false});
 if(kept.length)throw Error('the server has a zone: the page writes none, got '+JSON.stringify(kept));
 const refused=await writes({missing:true,refuse:true});
 if(JSON.stringify(refused)!==JSON.stringify([handOver]))throw Error('a refused hand-over is tried once and Lumen opens all the same, got '+JSON.stringify(refused));
 // Her first visit opens the settings: the form reads them after the hand-over, shows her zone, and saves it.
 const {p,context,seen}=await open({missing:true,path:'/?app=settings&section=notifications'});
 await p.getByText('Zustellung und Ruhezeit',{exact:true}).click();
 const field=await p.getByLabel('Zeitzone',{exact:true}).inputValue();
 await p.getByRole('button',{name:'Zustellung speichern',exact:true}).click();
 await p.getByRole('status').filter({hasText:'Zustellung gespeichert.'}).waitFor({timeout:5000});
 await context.close();
 if(field!=='Asia/Tokyo'||seen[0]!==handOver||seen.at(-1)!=='PUT /notifications/delivery Asia/Tokyo')throw Error('the form comes after the hand-over and holds her zone: '+JSON.stringify([field,seen]));
 if(errors.length)throw Error('page errors '+JSON.stringify(errors));
 return {handedOver:'America/New_York',form:field,calls:seen};
}
