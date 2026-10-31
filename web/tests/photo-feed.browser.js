async page => {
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
 check(errors.length===0,'No browser runtime errors');
 return {passed:true,checks,errors};
}
