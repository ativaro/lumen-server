async page => {
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private loopback required');
  const assert=(ok,message)=>{if(!ok)throw Error(message);};
  const errors=[],writes=[],requests=[],failed=[];
  page.on('pageerror',error=>errors.push(error.message));
  page.on('requestfailed',request=>{if(new URL(request.url()).pathname.startsWith('/api/'))failed.push(request.failure()?.errorText);});
  let mode='normal',release,paused;
  const hold=()=>{paused=new Promise(resolve=>{release=resolve;});};
  const now='2026-10-24T08:00:00Z';
  const folders=[{id:'folder',name:'Unterlagen',parent_id:null,revision:1,count:0,trashed:false,can_write:true}];
  const files=Array.from({length:1201},(_,i)=>({id:'file-'+i,family:'file-'+i,name:'Datei '+String(i).padStart(4,'0')+'.pdf',mime:'application/pdf',size:128000,created:now,updated:now,version:1,revision:1,current:true,folder_id:i?'folder':null,trashed:i===1,shared_with_me:i===2,can_write:i!==2}));
  await page.goto('about:blank');
  await page.route('**/api/**',async route=>{
    const req=route.request(),url=new URL(req.url());requests.push(url.pathname+url.search);
    if(req.method()!=='GET'){writes.push(url.pathname);return route.fulfill({status:500,json:{detail:'No writes'}});}
    if(mode==='pending'||(mode==='denied-late'&&url.pathname==='/api/drive/inventory'))await paused;
    if(['error','denied-late'].includes(mode)&&url.pathname==='/api/files-storage')return route.fulfill({status:403,json:{detail:'Fixture denied'}});
    let data=[];
    if(url.pathname==='/api/me')data={user:{id:'fixture',name:'Synthetic',email:'drive@test.invalid',admin:true,csrf:'fixture'},can_create:true};
    else if(url.pathname==='/api/drive/inventory'){
      const start=Number(url.searchParams.get('after')??0),limit=Number(url.searchParams.get('limit'));
      assert(limit===500,'use existing max page size');
      data={items:files.slice(start,start+limit),folders:start?[]:folders,next:start+limit<files.length?String(start+limit):null};
    }else if(url.pathname==='/api/files-storage')data={used:153728000,limit:1000000000,files:153728000,application:0};
    else if(url.pathname==='/api/photos/settings')data={libraries:[]};
    await route.fulfill({json:data}).catch(error=>{if(mode!=='pending')throw error;});
  });
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.goto(origin+'/tests/drive-performance.html');
  await page.waitForFunction(()=>document.querySelectorAll('.lf-row').length===1199);
  assert(requests.filter(p=>p.startsWith('/api/drive/inventory')).length===3,'all three inventory pages loaded: '+requests.join(', '));
  assert(await page.locator('.lf-folders button').filter({hasText:'Unterlagen'}).locator('small').innerText()==='1199 Dateien','count active files, including shared, excluding trash and null folder');
  const expected=language=>new Intl.DateTimeFormat(language,{day:'2-digit',month:'short'}).format(new Date(now));
  assert(await page.locator('.lf-date').first().innerText()===expected('de-CH'),'German date unchanged');
  await page.evaluate(()=>window.driveFixture.language('en'));
  await page.waitForFunction(()=>document.querySelector('.lf-date')?.textContent===new Intl.DateTimeFormat('en-GB',{day:'2-digit',month:'short'}).format(new Date('2026-10-24T08:00:00Z')));
  await page.getByRole('button',{name:/^Trash/}).click();
  assert(await page.locator('.lf-row').count()===1,'trash preserved');
  await page.getByRole('button',{name:'Shared with me',exact:true}).click();
  assert(await page.locator('.lf-row').count()===1,'shared scope preserved');
  mode='denied-late';hold();await page.goto(origin+'/tests/drive-performance.html');
  await page.getByRole('alert').filter({hasText:'Fixture denied'}).waitFor();
  assert(await page.locator('.lf-row').count()===0,'failed metadata does not publish partial inventory');
  assert(await page.getByRole('button',{name:/^(Upload|Hochladen)$/}).isDisabled(),'failed metadata does not enable writes');
  release();await page.waitForTimeout(80);
  assert(await page.locator('.lf-row').count()===0,'late inventory cannot override a denied metadata request');
  mode='pending';hold();requests.length=0;failed.length=0;await page.goto(origin+'/tests/drive-performance.html');
  await page.waitForFunction(()=>!!window.driveFixture);
  await page.waitForTimeout(80);
  assert(requests.length===4,'independent branches run in parallel');
  await page.evaluate(()=>window.driveFixture.unmount());
  for(let attempt=0;failed.length<4&&attempt<20;attempt++)await page.waitForTimeout(50);
  assert(failed.length===4&&failed.every(error=>error?.includes('ERR_ABORTED')),'all four fetches were actually aborted');
  release();await page.waitForTimeout(80);
  assert(await page.locator('.lf-shell').count()===0,'unmount cannot publish a late inventory');
  assert(!errors.length,'no browser errors: '+errors.join('; '));assert(!writes.length,'reads never write');
  return {passed:true,pages:3,independent_reads:4,aborted_fetches:failed.length,checks:['count','trash','shared','de','en','error','late-denied-response','fetch-abort','unmount','no-writes'],errors};
}
