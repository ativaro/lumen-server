async page => {
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private loopback only');
 const browser=page.context().browser(),checks=[],samples=[],errors=[];
 const now='2026-10-20T12:00:00Z',file={id:'file',family:'file',name:'Workshopnotiz.md',mime:'text/markdown',size:80,version:1,revision:1,current:true,trashed:false,folder_id:null,can_write:true,created:now,updated:now};
 const check=(passed,label)=>checks.push({passed:!!passed,label});
 const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
 for(const mode of ['normal','offline','no-photos']){
  const context=await browser.newContext({viewport:{width:1440,height:1000}}),p=await context.newPage(),reads=[];
  p.on('pageerror',e=>errors.push(e.message));
  await p.addInitScript(()=>{
   localStorage.setItem('lumen-language','de');localStorage.setItem('lumen-appearance','graphite');
   window.EventSource=class{constructor(){setTimeout(()=>this.onopen?.(),0);}close(){}addEventListener(){}};
   const painted=async()=>{
    if(!document.querySelector('.lf-row')){requestAnimationFrame(painted);return;}
    await document.fonts.ready;await new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r)));
    window.__drivePainted=performance.now();
   };requestAnimationFrame(painted);
  });
  await p.route('**/api/**',async route=>{
   const path=new URL(route.request().url()).pathname,start=Date.now();reads.push({path,start});
   if(path==='/api/me'){
    await pause(150);
    return route.fulfill({json:{user:{id:'drive-fixture',name:'Synthetic Drive',email:'drive@test.invalid',csrf:'drive-fixture',admin:true,...(mode==='no-photos'?{capabilities:['drive']}: {})},can_create:true}});
   }
   if(path==='/api/drive/browse'){
    await pause(180);
    if(mode==='offline')return route.abort('failed');
    return route.fulfill({json:{items:[file],folders:[0,1,2].map(count=>({id:'folder-'+count,name:'Ordner '+count,count,revision:1,parent_id:null,can_write:true})),next_offset:null,matches:[]}});
   }
   if(path==='/api/files-storage'){await pause(120);return route.fulfill({json:{used:80,limit:10000,files:80,application:0}});}
   if(path==='/api/photos/settings'){await pause(30);return route.fulfill({json:{supported_mimes:['image/jpeg','image/png','image/webp','image/heic','image/heif'],libraries:[],can_create:true}});}
   if(path==='/api/health')return route.fulfill({json:{worker:true}});
   if(path==='/api/notifications')return route.fulfill({json:{items:[],unread:0,next:null}});
   if(path==='/api/provider')return route.fulfill({json:{configured:false}});
   if(path==='/api/security')return route.fulfill({json:{totp:false}});
   return route.fulfill({json:[]});
  });
  await p.goto(origin+'/?app=files');
  const drive=p.getByRole('region',{name:'Lumen Drive',exact:true});
  if(mode==='offline'){
   await drive.getByRole('alert').waitFor();
   check(await drive.locator('.lf-row').count()===0,'A failed inventory publishes no partial file rows');
  }else{
   await drive.getByRole('button',{name:/^Workshopnotiz.md/}).waitFor();
   await p.waitForFunction(()=>typeof window.__drivePainted==='number');
   const labels=await drive.locator('.lf-folders small').allTextContents();
   if(!['0 Dateien','1 Datei','2 Dateien'].every(label=>labels.includes(label)))throw Error('File counts: '+labels);
   if(await drive.locator('.lf-sectiontitle small').innerText()!=='1 Element')throw Error('Item count');
   const paint_ms=await p.evaluate(()=>window.__drivePainted);
   check(await p.evaluate(async()=>{await Promise.all([400,500,600].map(w=>document.fonts.load(w+' 14px "DM Sans"')));return [400,500,600].every(w=>document.fonts.check(w+' 14px "DM Sans"'));}),mode+' loads the actual product fonts');
   const inventory=reads.find(r=>r.path==='/api/drive/browse');
   const profile=reads.filter(r=>r.path==='/api/me'&&r.start<=inventory.start).at(-1);
   const storage=reads.find(r=>r.path==='/api/files-storage');
   const overlapping=inventory.start<profile.start+150&&storage.start<profile.start+150;
   samples.push({mode,paint_ms,inventory_wait_after_profile_ms:inventory.start-profile.start,storage_wait_after_profile_ms:storage.start-profile.start});
   check(overlapping,mode+' starts inventory and storage while the Drive profile is pending');
   if(mode==='no-photos')check(!reads.some(r=>r.path==='/api/photos/settings'),'Drive-only capabilities never read Photos settings');
   if(mode==='normal')await p.screenshot({path:'output/playwright/drive-loading-graphite-1440.png'});
  }
  await context.close();
 }
 check(errors.length===0,'No browser runtime errors');
 return {passed:checks.every(c=>c.passed),checks,samples,errors};
}
