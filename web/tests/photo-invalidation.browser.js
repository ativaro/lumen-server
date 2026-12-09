async page => {
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private loopback only');
 page.setDefaultTimeout(10000);
 const checks=[],samples=[],requests=[],errors=[],contexts=[],refreshes=[];
 const browser=page.context().browser();
 const check=(passed,label)=>checks.push({passed:!!passed,label});
 const now='2026-10-20T12:00:00Z';
 const items=Array.from({length:112},(_,i)=>({id:'00000000-0000-4000-8000-'+String(i+1).padStart(12,'0'),mime:'image/png',revision:1,name:`Bergreise ${String(i+1).padStart(3,'0')}.png`,favorite:false,folder_id:'pictures',trashed:false,can_write:true,size:80,created:now,version:1,width:1,height:1,ready:true,processed_at:now,metadata:null,task:null}));
 const png=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/Z1sAAAAASUVORK5CYII=','base64');
 let denied=false,settingsEnabled=true,profileId='photos-fixture',analysisReady=false,mobile=false;
 let filteredItems=[items[0]];
 let holdImage=false,releaseImage,holdAlbum=false,releaseAlbum;
 const init=()=>{
  localStorage.setItem('lumen-language','de');localStorage.setItem('lumen-appearance','graphite');
  const streams=[];
  window.EventSource=class extends EventTarget{
   static CONNECTING=0;static OPEN=1;static CLOSED=2;readyState=0;
   constructor(url){super();this.url=url;streams.push(this);setTimeout(()=>{this.readyState=1;if(url.includes('/mobile/'))this.dispatchEvent(new MessageEvent('ready',{data:JSON.stringify({areas:['photos']})}));else this.onopen?.(new Event('open'));},0);}
   close(){this.readyState=2;}
  };
  window.__photoEvents={emit(kind,payload={}){for(const stream of streams)if(stream.readyState===1)stream.onmessage?.({data:JSON.stringify({kind,payload})});},invalidate(kind,area){for(const stream of streams)if(stream.readyState===1)stream.dispatchEvent(new MessageEvent('invalidate',{data:JSON.stringify({kind,area})}));},revoke(){for(const stream of streams)if(stream.readyState===1)stream.dispatchEvent(new MessageEvent('revoked'));}};
 };
 const mock=async route=>{
  const req=route.request(),url=new URL(req.url()),p=url.pathname;
  requests.push({path:p,search:url.search,method:req.method()});
  if(p==='/api/me')return route.fulfill({json:{user:{id:profileId,name:'Synthetische Photos',email:'photos@test.invalid',csrf:'photos-fixture',admin:true,...(mobile?{device_kind:'mobile',capabilities:['photos']}: {})},can_create:true}});
  if(p==='/api/photos/settings')return route.fulfill({json:{enabled:settingsEnabled,available:settingsEnabled,supported_mimes:['image/jpeg','image/png','image/webp','image/heic','image/heif'],libraries:[],can_create:false}});
  if(p.startsWith('/api/photos')&&denied)return route.fulfill({status:403,json:{detail:'Access revoked'}});
  if(p==='/api/photos')return route.fulfill({json:{items:url.searchParams.has('category')?filteredItems:items,next_cursor:null,processor_ready:true}});
  if(p==='/api/photos/collections')return route.fulfill({json:{library:112,favorites:0,trash:0}});
  if(p==='/api/photos/albums'&&holdAlbum){
   holdAlbum=false;
   await new Promise(resolve=>{releaseAlbum=resolve;});
   return route.fulfill({json:{items:[{id:'obsolete-album',title:'Obsolete album',can_write:true,revision:1,count:0,covers:[]}],next_cursor:null}});
  }
  if(p==='/api/photos/albums'||p==='/api/photos/places')return route.fulfill({json:{items:[],next_cursor:null}});
  if(p==='/api/photos/discover')return route.fulfill({json:{total:112,analyzed:analysisReady?1:0,ready:true,categories:[{key:'landscape',label:'Landschaft',count:filteredItems.length,cover_id:items[0].id}],automatic:{enabled:1,total:1,paused:false},analysis:{pending:0,queued:0,running:0,paused:0,cancelled:0,retry_waiting:0,failed:0,disabled:0,read_only:0},retry:[],tasks:[]}});
  if(p==='/api/photos/discover/people')return route.fulfill({json:{items:[],next_cursor:null}});
  if(p==='/api/photos/discover/photo/'+items[0].id)return route.fulfill({json:{analysis:analysisReady?{categories:[{category:'landscape'}],revision:1,analyzed_at:now}:null,faces:[]}});
  const selected=items.find(item=>p==='/api/photos/'+item.id);
  if(selected)return route.fulfill({json:selected});
  if(p.endsWith('/labels'))return route.fulfill({json:{caption:'',rating:0,revision:1,updated:null}});
  if(p==='/api/photos/thumbnails'){
   const form=new FormData();for(const id of url.searchParams.getAll('ids'))form.append(id,new Blob([png],{type:'image/png'}),'thumbnail');
   const response=new Response(form);
   if(holdImage){holdImage=false;await new Promise(resolve=>{releaseImage=resolve;});}
   return route.fulfill({contentType:response.headers.get('content-type'),body:Buffer.from(await response.arrayBuffer())});
  }
  if(/^\/api\/photos\/[^/]+\/(thumbnail|preview)$/.test(p))return route.fulfill({contentType:'image/png',body:png});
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
 const imageReads=()=>requests.filter(r=>r.path==='/api/photos/thumbnails'||/\/(thumbnail|preview)$/.test(r.path)).length;
 const before={photos:photoReads(),images:imageReads()};
 await page.evaluate(()=>window.__photoEvents.emit('task.completed',{id:'unrelated-task'}));
 await page.waitForTimeout(600);
 refreshes.push({kind:'task.completed',photos:photoReads()-before.photos,images:imageReads()-before.images});
 check(photoReads()===before.photos&&imageReads()===before.images,'Unrelated task completion retains every visible image without Photos requests');
 await page.getByRole('button',{name:'Bilddetails',exact:true}).click();
 await page.getByRole('button',{name:items[0].name,exact:true}).click();
 await page.getByText('Für dieses Foto liegen noch keine Erkennungsergebnisse vor.',{exact:true}).waitFor();
 const metadataImages=imageReads();
 analysisReady=true;
 items[0].task={id:'analysis-task',state:'completed',error:null};
 await page.evaluate(id=>window.__photoEvents.emit('photos.changed',{id}),items[0].id);
 await page.getByText(/Analysiert am/).waitFor({timeout:1000});
 check(imageReads()===metadataImages,'Published analysis refreshes open annotations without image downloads');
 const old=await page.locator('.photos-card img').first().getAttribute('src');
 const changedImages=imageReads();
 items[0].processed_at='2026-11-04T12:00:00Z';items[0].revision++;
 await page.evaluate(id=>window.__photoEvents.emit('photos.changed',{id}),items[0].id);
 await page.waitForFunction(old=>document.querySelector('.photos-card img')?.getAttribute('src')!==old,old);
 await painted(112);
 check(imageReads()>changedImages&&imageReads()-changedImages<=2&&await page.locator('.photos-card img').first().getAttribute('src')!==old,'A new processed image reloads only that thumbnail and preview');
 await page.getByRole('button',{name:'Entdecken',exact:true}).click();
 await page.locator('.photos-album').filter({hasText:'Landschaft'}).click();
 await page.waitForFunction(()=>document.querySelectorAll('.photos-card').length===1);
 await painted(1);
 const filteredImages=imageReads();
 filteredItems=[items[0],items[1]];
 await page.evaluate(id=>window.__photoEvents.emit('photos.changed',{id}),items[1].id);
 await page.waitForFunction(()=>document.querySelectorAll('.photos-card').length===2);
 await painted(2);
 check(imageReads()===filteredImages,'Published analysis refreshes an open motif gallery while reusing image bytes');
 await page.locator('.photos-nav').getByRole('button',{name:/^Alle Fotos/}).click();
 await painted(112);
 await page.screenshot({path:'output/playwright/photo-invalidation-graphite-3840.png'});
 for(const event of ['file.updated','drive.share_changed']){
  if(event==='file.updated'){
   holdImage=true;
   items[0].processed_at='2026-11-04T12:00:01Z';items[0].revision++;
   await page.evaluate(id=>window.__photoEvents.emit('photos.changed',{id}),items[0].id);
   for(let i=0;i<40&&!releaseImage;i++)await page.waitForTimeout(25);
   if(!releaseImage)throw Error('Delayed image fixture did not start');
  }
  denied=true;
  await page.evaluate(event=>{
   if(event==='drive.share_changed')window.__photoEvents.emit('photos.changed',{id:'queued-content'});
   window.__photoEvents.emit(event,{id:'revoked-file'});
   if(event==='file.updated')window.__photoEvents.emit('photos.changed',{id:'queued-content'});
  },event);
  await page.waitForTimeout(600);
  check(await page.locator('.photos-card img,.photo-lightbox,.photos-detail').count()===0,event+' denial wins over coalesced content invalidation');
  if(event==='file.updated'){
   denied=false;
   holdAlbum=true;
   await page.evaluate(id=>window.__photoEvents.emit('photos.changed',{id}),items[0].id);
   await page.waitForTimeout(600);
   if(!releaseAlbum)throw Error('Delayed metadata fixture did not start');
   check(await page.locator('.photos-card img').count()===0,'Content invalidation cannot reopen denied photo access');
   await page.getByRole('button',{name:'Neu laden',exact:true}).last().click();
   await painted(112);
   check(await page.locator('.photos-card img').count()>0,'Explicit retry rechecks restored photo access');
   const retryImage=await page.locator('.photos-card img').first().getAttribute('src');
   releaseAlbum();releaseImage();
   await page.waitForTimeout(300);
   check(await page.locator('.photos-card img').first().getAttribute('src')===retryImage,'Late image responses cannot cross an explicit access retry');
   await page.getByRole('button',{name:'Sammlungen',exact:true}).click();
   check(await page.getByText('Obsolete album',{exact:true}).count()===0,'Late metadata responses cannot cross an explicit access retry');
   await page.locator('.photos-nav').getByRole('button',{name:/^Alle Fotos/}).click();
   await painted(112);
  }
  denied=false;await page.goto(origin+'/?app=photos');await painted(112);
 }
 settingsEnabled=false;
 await page.evaluate(()=>window.__photoEvents.emit('photos.settings'));
 await page.waitForTimeout(600);
 check(await page.locator('.photos-card img').count()===0,'Disabling the library removes all visible photos');
 settingsEnabled=true;await page.goto(origin+'/?app=photos');await painted(112);
 profileId='changed-account';
 await page.evaluate(()=>window.__photoEvents.emit('task.completed',{id:'identity-check'}));
 await page.waitForFunction(()=>!document.querySelector('.photos-card img'),null,{timeout:75000});
 check(await page.locator('.photos-card img').count()===0,'A changed account identity removes all protected photos');
 profileId='photos-fixture';await page.goto(origin+'/?app=photos');await painted(112);
 await page.evaluate(()=>{window.__photoEvents.emit('photos.changed',{id:'queued-content'});window.__photoEvents.revoke();});
 await page.waitForTimeout(600);
 check(await page.locator('.photos-card img').count()===0,'Revoked stream immediately removes protected photos');
 mobile=true;
 const mobileContext=await browser.newContext({viewport:{width:1920,height:1080}});contexts.push(mobileContext);
 page=await mobileContext.newPage();page.on('pageerror',e=>errors.push(e.message));
 await page.addInitScript(init);await page.route('**/api/**',mock);
 await page.goto(origin+'/?app=photos&presentation=mobile');
 await page.locator('.photos-card img').first().waitFor();await page.waitForTimeout(300);
 const mobileVisible=await page.evaluate(visible);await painted(mobileVisible);
 const mobileBefore={photos:photoReads(),images:imageReads()};
 await page.evaluate(()=>window.__photoEvents.invalidate('photos.changed','photos'));
 await page.waitForTimeout(600);await painted(mobileVisible);
 check(photoReads()>mobileBefore.photos&&imageReads()===mobileBefore.images,'Mobile Photos content invalidation refreshes metadata without image downloads');
 await page.evaluate(()=>window.__photoEvents.invalidate('photos.changed','drive'));
 await page.waitForTimeout(600);await painted(mobileVisible);
 check(imageReads()>mobileBefore.images,'An inconsistent Mobile Drive invalidation conservatively rechecks access');
 await page.evaluate(()=>{window.__photoEvents.invalidate('photos.changed','photos');window.__photoEvents.revoke();});
 await page.waitForTimeout(600);
 check(await page.locator('.photos-card img').count()===0,'Mobile revocation cancels a queued content refresh');
 check(errors.length===0,'No browser runtime errors');
 const result={passed:checks.every(c=>c.passed),checks,samples,refreshes,errors};
 await Promise.all(contexts.map(context=>context.close()));
 return result;
}
