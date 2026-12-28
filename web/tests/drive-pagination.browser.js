async page => {
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private loopback only');
  const context=await page.context().browser().newContext({locale:await page.evaluate(()=>navigator.language),viewport:{width:1440,height:1000}});
  const p=await context.newPage(),reads=[],errors=[];
  const assert=(ok,message)=>{if(!ok)throw Error(message);};
  p.on('pageerror',e=>errors.push(e.message));
  const linkedId='11111111-1111-4111-8111-111111111111';
  const files=Array.from({length:205},(_,i)=>({id:'file-'+i,family:'file-'+i,name:'File '+String(i).padStart(3,'0')+'.txt',mime:'text/plain',size:i,version:1,revision:1,current:true,trashed:false,folder_id:null,can_write:true,created:'2026-11-01T12:00:00Z',updated:'2026-11-01T12:00:00Z'}));
  await p.addInitScript(()=>{localStorage.setItem('lumen-language','de');window.EventSource=class{close(){}addEventListener(){}};});
  await p.route('**/api/**',async route=>{
    const u=new URL(route.request().url());
    assert(route.request().method()==='GET','No mutations in this test');
    if(u.pathname==='/api/me')return route.fulfill({json:{user:{id:'fixture',name:'Synthetic',email:'qa@test.invalid',csrf:'fixture',capabilities:['drive']},can_create:true}});
    if(u.pathname==='/api/drive/browse'){
      reads.push(u.search);const start=Number(u.searchParams.get('offset')),query=u.searchParams.get('query');
      const rows=files.filter(f=>f.name.includes(query));
      if(u.searchParams.get('sort')==='size')rows.reverse();
      await new Promise(r=>setTimeout(r,150));
      return route.fulfill({json:{items:rows.slice(start,start+100),folders:[],matches:[],next_offset:start+100<rows.length?start+100:null}});
    }
    if(u.pathname==='/api/drive/inventory')throw Error('Full inventory requested');
    if(u.pathname==='/api/files/'+linkedId)return route.fulfill({json:{...files[0],id:linkedId,family:linkedId,name:'Linked outside page.txt'}});
    if(u.pathname==='/api/files-storage')return route.fulfill({json:{used:1000,files:1000,application:0,limit:10000}});
    return route.fulfill({json:[]});
  });
  try {
    // Keep background refreshes out of the page counts and all keystrokes in one burst.
    const now=Date.now();
    await p.clock.install({time:now-60_000});
    await p.clock.pauseAt(now);
    await p.goto(origin+'/?app=files');
    const drive=p.getByRole('region',{name:'Lumen Drive',exact:true});
    await drive.getByRole('button',{name:/^File 099.txt/}).waitFor();
    assert(await drive.locator('.lf-row').count()===100&&reads.length===1,'Only the first page is loaded/rendered');
    await drive.getByRole('button',{name:'Nächste Seite',exact:true}).click();
    await drive.getByRole('button',{name:/^File 199.txt/}).waitFor();
    // Let any initial search timer expire after a quick first page turn.
    await p.clock.runFor(1000);
    assert(await drive.getByRole('button',{name:/^File 199.txt/}).isVisible(),'An unchanged query must not turn back to the first page');
    assert(await drive.locator('.lf-row').count()===100,'Page switch replaces DOM rows');
    await drive.getByRole('button',{name:'Nächste Seite',exact:true}).click();
    await drive.getByRole('button',{name:/^File 204.txt/}).waitFor();
    assert(await drive.locator('.lf-row').count()===5,'Final page contains the last five files');
    const before=reads.length;
    const input=drive.getByRole('textbox',{name:'Dateien durchsuchen'});
    for(const key of 'File 204'){
      await input.pressSequentially(key);
      await p.clock.runFor(10);
    }
    await p.clock.runFor(1000);
    await p.waitForFunction(()=>document.querySelectorAll('.lf-row').length===1);
    const search=new URLSearchParams(reads.at(-1));
    assert(reads.length===before+1,'One search per burst: '+JSON.stringify(reads.slice(before)));
    assert(search.get('query')==='File 204'&&search.get('offset')==='0','Search starts on the first page: '+search);
    assert((await drive.locator('.lf-row').innerText()).includes('File 204.txt'),'Only the matching file is shown');
    await p.clock.resume();
    await input.fill('');
    await p.waitForFunction(()=>document.querySelectorAll('.lf-row').length===100);
    await drive.getByRole('combobox',{name:'Dateien sortieren'}).selectOption('size');
    await drive.getByRole('button',{name:/^File 204.txt/}).waitFor();
    assert((await drive.locator('.lf-row').first().innerText()).includes('File 204.txt'),'Server ordering is preserved');
    await drive.getByRole('button',{name:'Diese Seite auswählen'}).click();
    assert((await drive.locator('.lf-selection').innerText()).includes('100'),'Selection is explicitly limited to visible page');
    await p.screenshot({path:'output/playwright/drive-pagination-graphite-1440.png'});
    for(const theme of ['graphite','glass','atelier','midnight'])for(const width of [390,1440]){
      await p.setViewportSize({width,height:1000});
      await p.evaluate(theme=>localStorage.setItem('lumen-appearance',theme),theme);
      await p.reload();await drive.getByRole('button',{name:/^File 099.txt/}).waitFor();
      const active=await p.locator('html').getAttribute('data-theme');
      assert(active===theme,'Expected '+theme+' at '+width+'px, got '+active);
      assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),theme+' fits '+width+'px');
      if(theme==='midnight'&&width===390)await p.screenshot({path:'output/playwright/drive-pagination-midnight-390.png'});
    }
    await p.goto(origin+'/?app=files&selection='+linkedId);
    await drive.getByRole('heading',{name:'Linked outside page.txt',exact:true}).waitFor();
    assert((await drive.locator('.lf-selection').innerText()).includes('1'),'Linked selection outside the first page remains actionable');
    assert(!errors.length,'No runtime errors: '+errors.join(';'));
    return {passed:true,rows:205,maxRendered:100,reads:reads.length,themes:4,widths:[390,1440],backend:'synthetic delayed API',errors};
  }finally{await context.close();}
}
