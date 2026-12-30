async (page,screenshot) => {
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private loopback only');
 page.setDefaultTimeout(10000);
 await page.setViewportSize({width:1440,height:1000});
 const checks=[],errors=[];
 const check=(ok,label)=>{checks.push({label,passed:!!ok});if(!ok)throw Error(label);};
 page.on('pageerror',error=>errors.push(error.message));
 const png=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/Z1sAAAAASUVORK5CYII=','base64');
 await page.route('**/api/photos/*/thumbnail*',r=>r.fulfill({contentType:'image/png',body:png}));
 await page.route('**/api/photos/*/preview*',r=>r.fulfill({contentType:'image/png',body:png}));
 const open=async mode=>{await page.goto(origin+'/tests/photo-feed.html?mode='+mode);await page.getByRole('heading',{name:'Photos',exact:true}).waitFor();};
 const released=()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
 await open('feed');
 await page.waitForFunction(()=>document.querySelectorAll('.photos-card img').length===2&&window.__feed.pending.includes('page'));
 check(await page.locator('.photos-more').isDisabled(),'First page is visible while further restoration remains disabled');
 await page.locator('.photos-nav button').filter({hasText:'Favoriten'}).click();
 await page.getByRole('button',{name:'Photo favorite.png',exact:true}).waitFor();
 await page.evaluate(()=>window.__feed.release('page'));
 await page.evaluate(released);
 check(await page.locator('.photos-card').count()===1&&!await page.locator('#photo-3').count(),'A stale partial page cannot enter a changed filter');
 for(const status of [401,403]){
  await open('feed');
  await page.getByRole('button',{name:'Photo 1.png',exact:true}).click();
  await page.locator('.photo-lightbox').waitFor();
  await page.evaluate(status=>window.__feed.release('page',status),status);
  await page.getByRole('alert').filter({hasText:'Access revoked'}).waitFor();
  check(await page.locator('.photos-card img,.photo-lightbox,.photos-detail').count()===0,`${status} on a later page removes published photos and selection`);
 }
 for(const kind of ['covers','places'])for(const status of [401,403]){
  await open(kind);
  await page.locator('.photos-album img').first().waitFor();
  await page.getByRole('button',{name:kind==='covers'?'Weitere Alben laden':'Weitere Orte laden',exact:true}).click();
  await page.waitForFunction(key=>window.__feed.pending.includes(key),kind==='covers'?'albums':'places');
  await page.evaluate(status=>window.__feed.deny(status),status);
  await page.getByRole('button',{name:'Fixture: reload',exact:true}).click();
  await page.getByRole('alert').filter({hasText:'Access revoked'}).waitFor();
  check(await page.locator('.photos-album img').count()===0,`${status} removes ${kind} images`);
  await page.evaluate(key=>window.__feed.release(key),kind==='covers'?'albums':'places');
  await page.evaluate(released);
  check(await page.locator('.photos-album img').count()===0,`A late successful ${kind} page cannot restore revoked images`);
 }
 for(const single of [true,false]){
  await page.setViewportSize({width:single?1440:390,height:900});
  await open('feed');
  await page.evaluate(theme=>document.documentElement.dataset.theme=theme,single?'graphite':'atelier');
  const tile=page.getByRole('button',{name:'Photo 1.png',exact:true});
  await tile.waitFor();
  await page.evaluate(()=>window.__feed.lose(404));
  if(single)await tile.click();
  else await page.getByRole('button',{name:'Fixture: reload',exact:true}).click();
  const gone=page.getByRole('alert').filter({hasText:'Photo is gone'});
  await gone.waitFor();
  const again=page.getByText('Neu laden',{exact:true});
  check(await again.isVisible(),`No visible retry after a missing ${single?'photo':'feed'}`);
  if(screenshot)await screenshot(single?'single-404':'feed-404');
  await page.evaluate(()=>window.__feed.lose(0));
  await again.click();
  await gone.waitFor({state:'detached'});
  await tile.waitFor();
  await tile.click();
  await page.locator('.photo-lightbox').waitFor();
 }
 await page.setViewportSize({width:1440,height:1000});
 // Her album: it was deleted elsewhere, reading it fails once, or her access ends.
 const inAlbum=async()=>{await open('covers');await page.locator('.photos-collections .photos-album').first().click();await page.getByRole('button',{name:'Photo 1.png',exact:true}).waitFor();};
 const reload=async(what,status)=>{await page.evaluate(([what,status])=>window.__feed[what](status),[what,status]);await page.getByRole('button',{name:'Fixture: reload',exact:true}).click();};
 const section=page.locator('.photos-section-title h2');
 await inAlbum();
 await reload('lose',404);
 await section.filter({hasText:'Sammlungen'}).waitFor();
 await page.waitForTimeout(300);
 check(await page.getByText('Album is gone',{exact:true}).count()===1,'An album that is gone leaves its reason where she lands');
 await inAlbum();
 await reload('lose',500);
 await page.getByRole('alert').filter({hasText:'Read failed'}).waitFor();
 await page.waitForTimeout(300);
 check(await section.innerText()==='Synthetic album'&&await page.locator('.photos-card').count()===0&&await page.getByRole('alert').filter({hasText:'Read failed'}).count()===1
  &&await page.locator('.photos-nav button').filter({hasText:'Synthetic album'}).count()===1,'One failed read leaves her in the album, with the reason and without the whole library');
 await page.evaluate(()=>window.__feed.lose(0));
 await page.locator('.photos-nav button').filter({hasText:'Synthetic album'}).click();
 await page.getByRole('button',{name:'Photo 1.png',exact:true}).waitFor({timeout:5000}).catch(()=>{});
 check(await page.locator('.photos-card').count()>0&&await page.getByRole('alert').filter({hasText:'Read failed'}).count()===0,'Choosing the same album after a failed read reads it again');
 await inAlbum();
 await reload('deny',403);
 const denial=page.getByRole('alert').filter({hasText:'Access revoked'});
 await denial.waitFor();
 for(const name of ['Orte','Sammlungen','Favoriten']){
  await page.locator('.photos-nav button').filter({hasText:name}).click();
  await page.waitForTimeout(300);
  check(await denial.count()===1&&await page.getByText('Wird geladen …',{exact:true}).count()===0,`Why the photos are gone stays in ${name}`);
 }
 await page.locator('.photos-nav button').filter({hasText:'Sammlungen'}).click();
 await page.getByRole('button',{name:'Neues Album',exact:true}).click();
 const dialog=page.locator('dialog.photos-dialog[open]');
 await dialog.getByRole('textbox').fill('Synthetic new album');
 await dialog.getByRole('button',{name:'Bestätigen',exact:true}).click();
 await dialog.getByRole('alert').waitFor();
 await dialog.getByRole('button',{name:'Abbrechen',exact:true}).click();
 for(const name of ['Sammlungen','Orte']){
  await page.locator('.photos-nav button').filter({hasText:name}).click();
  await page.waitForTimeout(300);
  check(await denial.count()===1&&await page.getByText('Wird geladen …',{exact:true}).count()===0,`Why the photos are gone stays in ${name} after an album could not be made`);
 }
 await inAlbum();
 await reload('deny',403);
 await denial.waitFor();
 await page.evaluate(()=>window.__feed.deny(0));
 await page.locator('.photos-content').getByRole('button',{name:'Neu laden',exact:true}).last().click();
 await page.locator('.photos-card').first().waitFor();
 check(await section.innerText()==='Alle Fotos','Loading again after a denial names what it shows');
 check(errors.length===0,'No browser runtime errors');
 return {passed:true,checks,errors};
}
