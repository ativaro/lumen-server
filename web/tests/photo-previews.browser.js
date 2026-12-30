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
 await page.goto(origin+'/tests/photo-previews.html?mode=startup');
 await page.getByRole('button',{name:'Fixture: stream ready',exact:true}).waitFor();
 await page.waitForTimeout(100);
 check(await page.evaluate(()=>window.__photos.reads.length===0),'Preloaded gallery waits for the live event cursor before reading protected data');
 await page.getByRole('button',{name:'Fixture: stream ready',exact:true}).click();
 await page.getByRole('heading',{name:'Alle Fotos',exact:true}).waitFor();
 check(await page.evaluate(()=>window.__photos.reads.some(r=>r.path==='/api/photos')),'Opening the live cursor releases the preloaded gallery');
 await page.goto(origin+'/tests/photo-previews.html');
 await page.getByRole('heading',{name:'Alle Fotos',exact:true}).waitFor();
 await page.getByRole('status').filter({hasText:'Vorschauen werden im Hintergrund erstellt'}).waitFor();
 check(await page.evaluate(()=>window.__photos.posts.length===0),'Opening the gallery creates no jobs');
 await page.evaluate(()=>window.__photos.complete());
 await page.waitForFunction(()=>[...document.querySelectorAll('.photos-card img')].filter(e=>e.complete&&e.naturalWidth>0).length===12,null,{timeout:10000});
 check(await page.evaluate(()=>window.__photos.posts.length===0),'Background completions appear without client writes');
 const count=await page.evaluate(()=>window.__photos.reads.length);await page.waitForTimeout(4300);
 check(await page.evaluate(n=>window.__photos.reads.length===n,count),'Completed previews stop polling');
 await page.evaluate(async()=>{document.documentElement.dataset.theme='graphite';await document.fonts.ready;});
 await page.screenshot({path:'source/output/playwright/photos-ready-graphite-1280.png'});
 await page.evaluate(()=>document.documentElement.dataset.theme='atelier');
 await page.setViewportSize({width:390,height:844});
 await page.screenshot({path:'source/output/playwright/photos-ready-atelier-390.png'});
 check(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Narrow viewport has no horizontal overflow');
 await page.setViewportSize({width:1280,height:900});
 const open=async mode=>{await page.goto(origin+'/tests/photo-previews.html?mode='+mode);await page.getByRole('heading',{name:'Alle Fotos',exact:true}).waitFor();};
 for(const mode of ['readonly','terminal','unavailable']){
  await open(mode);
  if(mode==='readonly'){
   await page.getByRole('status').filter({hasText:'Vorschauen werden im Hintergrund erstellt'}).waitFor();
   await page.evaluate(()=>window.__photos.complete());
   await page.waitForFunction(()=>document.querySelectorAll('.photos-card img').length===12,null,{timeout:10000});
  } else if(mode==='unavailable') await page.getByRole('status').filter({hasText:'Bildverarbeitung'}).waitFor();
  const before=await page.evaluate(()=>window.__photos.reads.length);
  await page.waitForTimeout(4300);
  check(await page.evaluate(n=>window.__photos.posts.length===0&&window.__photos.reads.length===n,before),mode+' uses no writes and stops idle polling');
 }
 await open('delay');
 await page.waitForTimeout(4300);
 const before=await page.evaluate(()=>window.__photos.reads.length);
 await page.getByRole('button',{name:'Fixture: unmount',exact:true}).click();
 await page.evaluate(()=>{window.__photos.complete();window.__photos.release();});
 await page.waitForTimeout(200);
 check(await page.getByText('Other app',{exact:true}).isVisible(),'Late status response does not reopen an unmounted gallery');
 check(await page.evaluate(n=>window.__photos.posts.length===0&&window.__photos.reads.length===n,before),'Unmount stops old generation reads');
 await page.clock.install();
 await open('normal');
 await page.clock.fastForward(121000);
 check(await page.getByRole('alert').count()===0,'A long background queue causes no two-minute timeout error');
 check(await page.evaluate(()=>window.__photos.posts.length===0),'A long queue never creates client jobs');
 await open('revoked');
 await page.clock.fastForward(4100);
 await page.getByRole('alert').filter({hasText:'Access revoked'}).waitFor();
 check(await page.locator('.photos-card').count()===0,'Revoked status reads remove protected gallery content');
 // The view starts anew without its photos: the reason stays all the same, with the way to load them again.
 await page.clock.runFor(1000);
 check(await page.getByRole('alert').filter({hasText:'Access revoked'}).count()===1&&await page.getByRole('button',{name:'Neu laden',exact:true}).filter({hasText:'Neu laden'}).count()===1,'Why the photos are gone stays, with the way back');
 await open('gone');
 await page.clock.fastForward(4100);
 await page.waitForFunction(()=>window.__photos.reads.filter(r=>r.path==='/api/photos').length>1);
 await page.clock.runFor(1000);
 check(await page.getByRole('alert').filter({hasText:'No longer there'}).count()===1&&await page.locator('.photos-card').count()===0,'Photos that are no longer there leave their reason');
 await open('revoked-empty');
 await page.evaluate(()=>window.__photos.complete());
 await page.locator('.photos-detail-toggle').click();
 await page.locator('.photos-card').first().click();
 await page.locator('.photos-detail').waitFor();
 await page.locator('.photos-detail img').waitFor();
 await page.getByRole('button',{name:'Fixture: reload',exact:true}).click();
 await page.getByRole('heading',{name:'Hier ist Platz für deine Fotos',exact:true}).waitFor();
 check(await page.locator('.photos-detail').count()===0,'A fresh authorized empty feed clears the previously selected completed photo');
 // Keep the first page beyond the grid's overscan, so the user starts pagination.
 await page.setViewportSize({width:1280,height:600});
 await open('pagination');
 await page.locator('.photos-more').waitFor();
 await page.getByRole('status').filter({hasText:'Vorschauen werden im Hintergrund erstellt'}).waitFor();
 await page.evaluate(()=>window.__photos.insert());
 await page.clock.fastForward(4100);
 check(await page.evaluate(()=>window.__photos.pending.includes('poll')),'A shifted first-page status response is held in flight');
 // Avoid scrolling the virtual grid into its automatic end-reached loader first.
 await page.locator('.photos-more').evaluate(button=>button.click());
 check(await page.evaluate(()=>window.__photos.pending.includes('more')),'User pagination starts while the older status response is pending');
 await page.evaluate(()=>window.__photos.release('poll'));
 await page.clock.runFor(50);
 await page.evaluate(()=>window.__photos.release('more'));
 await page.clock.runFor(50);
 check(await page.locator('.photos-card').first().getAttribute('id')==='photo-1','A stale status page cannot replace the list while pagination owns it');
 check(await page.evaluate(()=>window.__photos.posts.length===0),'Concurrent pagination and status refresh remain read only');
 // The reason stands where she asked for more, not only above a long grid.
 await open('pagination');
 await page.locator('.photos-more').waitFor();
 await page.locator('.photos-more').evaluate(button=>button.click());
 await page.evaluate(()=>window.__photos.release('more',500));
 await page.clock.runFor(50);
 check(await page.locator('.error + .photos-more').count()===1,'A further page that fails says so at its button');
 check(errors.length===0,'No browser runtime errors');
 return {passed:true,checks,errors};
}
