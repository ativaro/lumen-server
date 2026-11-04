async page => {
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private loopback only');
 const checks=[],samples=[],requests=[],errors=[],contexts=[],refreshes=[];
 const browser=page.context().browser();
 const check=(passed,label)=>checks.push({passed:!!passed,label});
 const now='2026-10-20T12:00:00Z';
 const items=Array.from({length:112},(_,i)=>({id:'00000000-0000-4000-8000-'+String(i+1).padStart(12,'0'),mime:'image/png',revision:1,name:`Bergreise ${String(i+1).padStart(3,'0')}.png`,favorite:false,folder_id:'pictures',trashed:false,can_write:true,size:80,created:now,version:1,width:1,height:1,ready:true,processed_at:now,metadata:null,task:null}));
 const png=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/Z1sAAAAASUVORK5CYII=','base64');
 let denied=false,settingsEnabled=true,profileId='photos-fixture';
 const init=()=>{
  localStorage.setItem('lumen-language','de');localStorage.setItem('lumen-appearance','graphite');
  const streams=[];
  window.EventSource=class extends EventTarget{
   static CONNECTING=0;static OPEN=1;static CLOSED=2;readyState=0;
   constructor(url){super();this.url=url;streams.push(this);setTimeout(()=>{this.readyState=1;this.onopen?.(new Event('open'));},0);}
   close(){this.readyState=2;}
  };
  window.__photoEvents={emit(kind,payload={}){for(const stream of streams)if(stream.readyState===1)stream.onmessage?.({data:JSON.stringify({kind,payload})});},revoke(){for(const stream of streams)if(stream.readyState===1)stream.dispatchEvent(new MessageEvent('revoked'));}};
 };
 const mock=async route=>{
  const req=route.request(),url=new URL(req.url()),p=url.pathname;
  requests.push({path:p,search:url.search,method:req.method()});
  if(p==='/api/me')return route.fulfill({json:{user:{id:profileId,name:'Synthetische Photos',email:'photos@test.invalid',csrf:'photos-fixture',admin:true},can_create:true}});
  if(p==='/api/photos/settings')return route.fulfill({json:{enabled:settingsEnabled,available:settingsEnabled,libraries:[],can_create:false}});
  if(p.startsWith('/api/photos')&&denied)return route.fulfill({status:403,json:{detail:'Access revoked'}});
  if(p==='/api/photos')return route.fulfill({json:{items,next_cursor:null,processor_ready:true}});
  if(p==='/api/photos/collections')return route.fulfill({json:{library:112,favorites:0,trash:0}});
  if(p==='/api/photos/albums'||p==='/api/photos/places')return route.fulfill({json:{items:[],next_cursor:null}});
  if(p==='/api/photos/thumbnails'){
   const form=new FormData();for(const id of url.searchParams.getAll('ids'))form.append(id,new Blob([png],{type:'image/png'}),'thumbnail');
   const response=new Response(form);
   return route.fulfill({contentType:response.headers.get('content-type'),body:Buffer.from(await response.arrayBuffer())});
  }
  if(/^\/api\/photos\/[^/]+\/thumbnail$/.test(p))return route.fulfill({contentType:'image/png',body:png});
  if(p==='/api/notifications')return route.fulfill({json:{items:[],unread:0,next:null}});
  if(p==='/api/provider')return route.fulfill({json:{configured:false}});
  if(p==='/api/health')return route.fulfill({json:{worker:true}});
  if(p==='/api/security')return route.fulfill({json:{totp:false}});
  return route.fulfill({json:[]});
 };
 const visible=()=>[...document.querySelectorAll('.photos-card')].filter(e=>{const r=e.getBoundingClientRect();return r.top<innerHeight&&r.bottom>0;}).length;
 const painted=async expected=>{
  await page.waitForFunction(({expected})=>{
   const cards=[...document.querySelectorAll('.photos-card')].filter(e=>{const r=e.getBoundingClientRect();return r.top<innerHeight&&r.bottom>0;});
   return cards.length===expected&&cards.every(e=>{const i=e.querySelector('img');return i?.complete&&i.naturalWidth>0;});
  },{expected});
  return page.evaluate(async()=>{await Promise.all([...document.querySelectorAll('.photos-card img')].map(i=>i.decode()));await document.fonts.ready;await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));return performance.now();});
 };
 for(const [width,height,expected] of [[1920,1080,45],[2560,1440,84],[3840,2160,112]]){
  const context=await browser.newContext({viewport:{width,height}});contexts.push(context);
  page=await context.newPage();page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(init);await page.route('**/api/**',mock);
  for(let run=0;run<2;run++){
   await page.goto(origin+'/?app=photos');
   const paint_ms=await painted(expected);
   samples.push({width,height,run,cold:run===0,visible:await page.evaluate(visible),paint_ms});
  }
 }
 check(await page.evaluate(async()=>{await Promise.all([400,500,600].map(w=>document.fonts.load(w+' 14px "DM Sans"')));return [400,500,600].every(w=>document.fonts.check(w+' 14px "DM Sans"'));}),'Actual product fonts are loaded');
 check(samples.every(sample=>sample.paint_ms<2000),'Every complete visible grid is decoded and painted within the controlled two-second budget');
 const photoReads=()=>requests.filter(r=>r.path.startsWith('/api/photos')).length;
 const imageReads=()=>requests.filter(r=>r.path==='/api/photos/thumbnails'||/\/thumbnail$/.test(r.path)).length;
 const before={photos:photoReads(),images:imageReads()};
 await page.evaluate(()=>window.__photoEvents.emit('task.completed',{id:'unrelated-task'}));
 await page.waitForTimeout(600);
 refreshes.push({kind:'task.completed',photos:photoReads()-before.photos,images:imageReads()-before.images});
 check(photoReads()===before.photos&&imageReads()===before.images,'Unrelated task completion retains every visible image without Photos requests');
 const old=await page.locator('.photos-card img').first().getAttribute('src');
 items[0].processed_at='2026-11-04T12:00:00Z';items[0].revision++;
 await page.evaluate(id=>window.__photoEvents.emit('file.updated',{id}),items[0].id);
 await page.waitForFunction(old=>document.querySelector('.photos-card img')?.getAttribute('src')!==old,old);
 await painted(112);
 check(imageReads()>before.images&&await page.locator('.photos-card img').first().getAttribute('src')!==old,'A changed photo refreshes its visible image');
 await page.screenshot({path:'output/playwright/photo-invalidation-graphite-3840.png'});
 for(const event of ['file.updated','drive.share_changed']){
  denied=true;
  await page.evaluate(event=>window.__photoEvents.emit(event,{id:'revoked-file'}),event);
  await page.waitForTimeout(600);
  check(await page.locator('.photos-card img,.photo-lightbox,.photos-detail').count()===0,event+' denial removes protected photos');
  denied=false;await page.goto(origin+'/?app=photos');await painted(112);
 }
 settingsEnabled=false;
 await page.evaluate(()=>window.__photoEvents.emit('photos.settings'));
 await page.waitForTimeout(600);
 check(await page.locator('.photos-card img').count()===0,'Disabling the library removes all visible photos');
 settingsEnabled=true;await page.goto(origin+'/?app=photos');await painted(112);
 profileId='changed-account';
 await page.evaluate(()=>window.__photoEvents.emit('task.completed',{id:'identity-check'}));
 await page.waitForFunction(()=>!document.querySelector('.photos-card img'));
 check(await page.locator('.photos-card img').count()===0,'A changed account identity removes all protected photos');
 profileId='photos-fixture';await page.goto(origin+'/?app=photos');await painted(112);
 await page.evaluate(()=>window.__photoEvents.revoke());
 await page.waitForTimeout(100);
 check(await page.locator('.photos-card img').count()===0,'Revoked stream immediately removes protected photos');
 check(errors.length===0,'No browser runtime errors');
 const result={passed:checks.every(c=>c.passed),checks,samples,refreshes,errors};
 await Promise.all(contexts.map(context=>context.close()));
 return result;
}
