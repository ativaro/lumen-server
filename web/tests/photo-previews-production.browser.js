async page => {
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private loopback only');
 const checks=[],posts=[],fonts=[],errors=[],created=new Set();
 const check=(ok,label)=>{checks.push({label,passed:!!ok});if(!ok)throw Error(label);};
 const now='2026-10-20T12:00:00Z';
 const items=Array.from({length:12},(_,i)=>({id:String(i+1),mime:'image/png',family:String(i+1),revision:1,name:`Bergreise ${String(i+1).padStart(2,'0')}.png`,favorite:false,folder_id:'pictures',trashed:false,can_write:true,size:80,created:now,version:1,width:null,height:null,ready:false,processed_at:null,metadata:null,task:null}));
 const jpeg=Buffer.from('/9j/2wCEAAUEBAQEAwUEBAQGBQUGCA0ICAcHCBALDAkNExAUExIQEhIUFx0ZFBYcFhISGiMaHB4fISEhFBkkJyQgJh0gISABBQYGCAcIDwgIDyAVEhUgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgIP/AABEIAAwAEAMBIgACEQEDEQH/xAGiAAABBQEBAQEBAQAAAAAAAAAAAQIDBAUGBwgJCgsQAAIBAwMCBAMFBQQEAAABfQECAwAEEQUSITFBBhNRYQcicRQygZGhCCNCscEVUtHwJDNicoIJChYXGBkaJSYnKCkqNDU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6g4SFhoeIiYqSk5SVlpeYmZqio6Slpqeoqaqys7S1tre4ubrCw8TFxsfIycrS09TV1tfY2drh4uPk5ebn6Onq8fLz9PX29/j5+gEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoLEQACAQIEBAMEBwUEBAABAncAAQIDEQQFITEGEkFRB2FxEyIygQgUQpGhscEJIzNS8BVictEKFiQ04SXxFxgZGiYnKCkqNTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqCg4SFhoeIiYqSk5SVlpeYmZqio6Slpqeoqaqys7S1tre4ubrCw8TFxsfIycrS09TV1tfY2dri4+Tl5ufo6ery8/T19vf4+fr/2gAMAwEAAhEDEQA/AOSooor74+BP/9k=','base64');
 page.on('pageerror',e=>errors.push(e.message));
 page.on('response',r=>{if(/dm-sans.*\.woff2(?:$|\?)/.test(r.url()))fonts.push({url:r.url(),status:r.status()});});
 await page.route('**/api/**',async route=>{
  const req=route.request(),url=new URL(req.url()),p=url.pathname;
  if(p==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:'retry: 300000\n: fixture\n\n'});
  if(p==='/api/me')return route.fulfill({json:{user:{id:'photos-fixture',name:'Synthetische Photos',email:'photos@test.invalid',csrf:'photos-fixture',admin:true},can_create:true}});
  if(p==='/api/photos/settings')return route.fulfill({json:{enabled:true,available:true,supported_mimes:['image/jpeg','image/png','image/webp','image/heic','image/heif'],libraries:[]}});
  if(p==='/api/photos')return route.fulfill({json:{items,next_cursor:null,processor_ready:true}});
  if(p==='/api/photos/collections')return route.fulfill({json:{library:12,favorites:0,trash:0}});
  if(p==='/api/photos/albums'||p==='/api/photos/places')return route.fulfill({json:{items:[],next_cursor:null}});
  if(req.method()!=='GET'){posts.push(p);return route.fulfill({status:500,json:{detail:'Unexpected write'}});}
  const photo=items.find(f=>p===`/api/photos/${f.id}`);
  if(photo)return route.fulfill({json:photo});
  if(/\/api\/photos\/\d+\/(thumbnail|preview)$/.test(p))return route.fulfill({contentType:'image/jpeg',body:jpeg});
  if(p==='/api/notifications')return route.fulfill({json:{items:[],unread:0,next:null}});
  if(p==='/api/provider')return route.fulfill({json:{configured:false}});
  if(p==='/api/health')return route.fulfill({json:{worker:true}});
  if(p==='/api/security')return route.fulfill({json:{totp:false}});
  return route.fulfill({json:[]});
 });
 await page.addInitScript(()=>{localStorage.setItem('lumen-language','de');localStorage.setItem('lumen-appearance','graphite');});
 await page.setViewportSize({width:1280,height:900});
 await page.goto(origin+'/?app=photos');
 await page.getByRole('heading',{name:'Alle Fotos',exact:true}).waitFor();
 await page.getByRole('status').filter({hasText:'Vorschauen werden im Hintergrund erstellt'}).waitFor();
 for(const item of items){item.ready=true;item.width=16;item.height=12;item.processed_at=now;item.task={id:'task-'+item.id,state:'completed',error:null};}
 await page.waitForFunction(()=>[...document.querySelectorAll('.photos-card img')].filter(e=>e.complete&&e.naturalWidth===16&&e.naturalHeight===12&&!e.hidden).length===12,null,{timeout:10000});
 check(posts.length===0,'Production gallery reads background completions without creating jobs');
 const fontReady=await page.evaluate(async()=>{await Promise.all([400,500,600].map(w=>document.fonts.load(w+' 14px "DM Sans"')));return [400,500,600].every(w=>document.fonts.check(w+' 14px "DM Sans"'));});
 check(fontReady&&fonts.length>=3&&fonts.every(r=>r.status===200),'Actual DM Sans 400/500/600 fonts HTTP200');
 await page.screenshot({path:'source/output/playwright/photos-production-graphite-1280.png'});
 await page.evaluate(()=>{document.documentElement.dataset.theme='atelier';});
 await page.getByRole('combobox',{name:'Sprache / Language',exact:true}).selectOption('en');
 check(await page.getByRole('alert').count()===0,'Background completion shows no error');
 await page.evaluate(async()=>await Promise.race([new Promise(r=>setTimeout(r,2000)), Promise.all(document.getAnimations().filter(a=>a.effect?.getComputedTiming().iterations!==Infinity).map(a=>a.finished.catch(()=>{})))]));
 await page.screenshot({path:'source/output/playwright/photos-production-atelier-en-1280.png'});
 await page.setViewportSize({width:390,height:844});
 await page.screenshot({path:'source/output/playwright/photos-production-atelier-en-390.png'});
 check(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Production narrow width preserves page bounds');
 check(errors.length===0,'No production browser runtime errors');
 return {passed:true,checks,posts,uniqueJobs:created.size,fonts,errors};
}
