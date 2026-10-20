async page => {
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private loopback only');
 page.setDefaultTimeout(10000);
 const checks=[],errors=[];
 const check=(ok,label)=>{checks.push({label,passed:!!ok});if(!ok)throw Error(label);};
 page.on('pageerror',e=>errors.push(e.message));
 // Exact synthetic JPEG bytes produced by the existing qualified photo processor.
 const jpeg=Buffer.from('/9j/2wCEAAUEBAQEAwUEBAQGBQUGCA0ICAcHCBALDAkNExAUExIQEhIUFx0ZFBYcFhISGiMaHB4fISEhFBkkJyQgJh0gISABBQYGCAcIDwgIDyAVEhUgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgIP/AABEIAAwAEAMBIgACEQEDEQH/xAGiAAABBQEBAQEBAQAAAAAAAAAAAQIDBAUGBwgJCgsQAAIBAwMCBAMFBQQEAAABfQECAwAEEQUSITFBBhNRYQcicRQygZGhCCNCscEVUtHwJDNicoIJChYXGBkaJSYnKCkqNDU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6g4SFhoeIiYqSk5SVlpeYmZqio6Slpqeoqaqys7S1tre4ubrCw8TFxsfIycrS09TV1tfY2drh4uPk5ebn6Onq8fLz9PX29/j5+gEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoLEQACAQIEBAMEBwUEBAABAncAAQIDEQQFITEGEkFRB2FxEyIygQgUQpGhscEJIzNS8BVictEKFiQ04SXxFxgZGiYnKCkqNTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqCg4SFhoeIiYqSk5SVlpeYmZqio6Slpqeoqaqys7S1tre4ubrCw8TFxsfIycrS09TV1tfY2dri4+Tl5ufo6ery8/T19vf4+fr/2gAMAwEAAhEDEQA/AOSooor74+BP/9k=','base64');
 await page.route('**/api/photos/*/thumbnail*',r=>r.fulfill({contentType:'image/jpeg',body:jpeg}));
 await page.route('**/api/photos/*/preview*',r=>r.fulfill({contentType:'image/jpeg',body:jpeg}));
 await page.setViewportSize({width:1280,height:900});
 await page.goto(origin+'/tests/photo-previews.html');
 await page.getByRole('heading',{name:'Alle Fotos',exact:true}).waitFor();
 await page.waitForFunction(()=>window.__photos.posts.length===10,null,{timeout:3000});
 check(await page.evaluate(()=>window.__photos.ready===0),'First batch is bounded to ten before processing');
 await page.waitForFunction(()=>window.__photos.posts.length===12&&window.__photos.ready===12,null,{timeout:10000});
 await page.waitForFunction(()=>[...document.querySelectorAll('.photos-card img')].filter(e=>e.complete&&e.naturalWidth>0).length===12);
 check(await page.evaluate(()=>window.__photos.posts.every(p=>p.body.revision===1)&&new Set(window.__photos.posts.map(p=>p.id)).size===12),'Loaded twelve files prepared once with revision');
 await page.getByRole('status').filter({hasText:'Vorschauen sind bereit.'}).waitFor();
 const count=await page.evaluate(()=>window.__photos.reads.length);await page.waitForTimeout(2200);
 check(await page.evaluate(n=>window.__photos.reads.length===n,count),'Completed jobs stop polling');
 await page.evaluate(async()=>{document.documentElement.dataset.theme='graphite';await document.fonts.ready;});
 await page.screenshot({path:'source/output/playwright/photos-ready-graphite-1280.png'});
 await page.evaluate(()=>document.documentElement.dataset.theme='atelier');
 await page.setViewportSize({width:390,height:844});
 await page.screenshot({path:'source/output/playwright/photos-ready-atelier-390.png'});
 check(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Narrow viewport has no horizontal overflow');
 await page.setViewportSize({width:1280,height:900});
 const open=async mode=>{await page.goto(origin+'/tests/photo-previews.html?mode='+mode);await page.getByRole('heading',{name:'Alle Fotos',exact:true}).waitFor();};
 for(const mode of ['readonly','terminal','paused','budget','unavailable']){
  await open(mode);
  if(mode==='readonly')await page.getByRole('status').filter({hasText:'Berechtigung'}).waitFor();
  else await page.getByRole('alert').waitFor();
  const before=await page.evaluate(()=>({posts:window.__photos.posts.length,reads:window.__photos.reads.length}));
  await page.waitForTimeout(2200);
  check(await page.evaluate(({before,mode})=>window.__photos.posts.length===(mode==='readonly'?0:1)&&window.__photos.reads.length===before.reads,{before,mode}),mode+' stops automatic writes and polling');
 }
 for(const change of ['Fixture: unmount','Fixture: account','Favoriten']){
  await open('delay');await page.waitForFunction(()=>window.__photos.posts.length===1);
  const first=await page.evaluate(()=>window.__photos.posts[0]);
  if(change==='Favoriten')await page.getByRole('button',{name:/^Favoriten/}).click();
  else await page.getByRole('button',{name:change,exact:true}).click();
  await page.evaluate(()=>window.__photos.release());await page.waitForTimeout(300);
  check(await page.evaluate(first=>window.__photos.posts.filter(p=>p.account===first.account&&p.view===first.view).length===1,first),'Late POST cannot continue old generation after '+change);
  if(change==='Fixture: unmount')check(await page.getByText('Other app',{exact:true}).isVisible(),'Unmount keeps the other app');
 }
 await page.clock.install();
 await open('delay');await page.waitForFunction(()=>window.__photos.posts.length===1);
 await page.clock.fastForward(121000);
 await page.getByRole('alert').filter({hasText:'Die Vorbereitung dauert länger.'}).waitFor();
 await page.evaluate(()=>window.__photos.release());await page.waitForTimeout(100);
 check(await page.evaluate(()=>window.__photos.posts.length===1),'A stalled POST has a finite deadline and no late continuation');
 check(errors.length===0,'No browser runtime errors');
 return {passed:true,checks,errors};
}
