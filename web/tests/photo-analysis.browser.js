async page => {
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Isolated loopback fixture only');
  page.setDefaultTimeout(6000);
  await page.goto('about:blank');
  const assert=(ok,message)=>{if(!ok)throw Error(message);};
  const settleTheme=()=>page.evaluate(async()=>{await Promise.all(document.getAnimations().filter(a=>a.effect?.getComputedTiming().iterations!==Infinity).map(a=>a.finished.catch(()=>{})));});
  const errors=[],writes=[],fonts=[];
  page.on('pageerror',e=>errors.push(e.message));
  page.on('response',r=>{if(/\.woff2?(?:\?|$)/.test(r.url()))fonts.push(r.status());});
  let reads=0,peopleReads=0,rejectSave=false,rejectRetry=false;
  let library={id:'library-a',enabled:true,auto_analysis:false,folder_id:'pictures',revision:9,available:true,can_manage:true};
  const summary={total:112,analyzed:9,ready:true,categories:[],tasks:[],pending:['must-not-submit'],automatic:{enabled:1,total:1,paused:false},analysis:{pending:102,queued:0,running:0,paused:0,cancelled:0,retry_waiting:0,failed:1,disabled:0,read_only:0},retry:[{id:'task-failed',media_file:'failed-photo',name:'Bergreise-Langformat-mit-einem-sehr-langen-Dateinamen-zur-Umbruchpruefung-2026.jpg',state:'failed',error:'Die lokale Analyse ist fehlgeschlagen.',can_write:true}]};
  await page.route('**/api/**',async route=>{
    const request=route.request(),url=new URL(request.url()),method=request.method(),path=url.pathname;
    if(method!=='GET'){
      assert(request.headers()['x-lumen-csrf']==='photo-analysis-fixture','CSRF retained');
      const body=request.postDataJSON();writes.push({path,method,body});
      if(path==='/api/photos/settings'){
        assert(method==='PUT'&&body.library_id===library.id&&body.revision===library.revision,'Library revision retained');
        if(rejectSave)return route.fulfill({status:409,json:{detail:'Die Bibliothek wurde inzwischen geändert. Bitte neu laden.'}});
        library={...library,...body,revision:library.revision+1};return route.fulfill({json:library});
      }
      if(path==='/api/photos/discover/analyze/failed-photo'){
        assert(method==='POST'&&Object.keys(body).join(',')==='request_id','Retry targets one photo using existing request contract');
        if(rejectRetry)return route.fulfill({status:503,json:{detail:'Die Analyse konnte nicht gestartet werden.'}});
        return route.fulfill({json:{id:'retry-task',state:'queued'}});
      }
      throw Error('Unexpected fixture write '+path);
    }
    if(path==='/api/photos/discover'){reads++;return route.fulfill({json:summary});}
    if(path==='/api/photos/discover/people'){peopleReads++;return route.fulfill({json:{items:[],next_cursor:null}});}
    if(path==='/api/photos/settings')return route.fulfill({json:library});
    if(path==='/api/file-destinations'||path==='/api/file-folders')return route.fulfill({json:[{id:'pictures',name:'Reisefotos',parent_id:null,can_write:true}]});
    throw Error('Unexpected fixture read '+path);
  });
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.setViewportSize({width:1280,height:900});
  await page.goto(origin+'/tests/photo-analysis.html');
  await page.getByText('9 / 112 Fotos analysiert',{exact:true}).waitFor();
  assert(await page.getByRole('button',{name:/Nächste Fotos analysieren/}).count()===0,'No manual ten-photo producer');
  await page.getByText(/Du kannst Photos schließen/).waitFor();
  const firstReads=reads,firstPeopleReads=peopleReads;await page.waitForTimeout(3200);
  assert(reads>firstReads&&writes.length===0,'Visible polling works without active tasks and never submits photos');
  assert(peopleReads===firstPeopleReads,'Idle status polling does not reset paged people');

  await page.evaluate(value=>window.photoAnalysisFixture.settings(value),library);
  const automatic=page.getByRole('checkbox',{name:'Personen und Motive automatisch erkennen und Text im Bild lesen',exact:true});
  await automatic.waitFor();assert(!(await automatic.isChecked()),'Persisted opt-out shown');
  assert(await page.getByRole('button',{name:'Speichern',exact:true}).isDisabled(),'Opt-out not silently dirty');
  await automatic.focus();await page.keyboard.press('Space');
  assert(await automatic.isChecked(),'Checkbox works by keyboard');
  await page.waitForFunction(()=>document.querySelector('[data-testid="dirty"]')?.textContent==='true');
  assert(await page.getByTestId('dirty').textContent()==='true','Automation change participates in dirty tracking');
  await page.getByRole('button',{name:'Speichern',exact:true}).click();
  await page.getByText('Photos-Einstellungen gespeichert.',{exact:true}).waitFor();
  assert(writes.at(-1).body.auto_analysis===true&&writes.at(-1).body.revision===9,'Explicit auto-analysis and CAS revision saved');
  await automatic.uncheck();rejectSave=true;
  await page.getByRole('button',{name:'Speichern',exact:true}).click();
  await page.getByRole('alert').filter({hasText:'inzwischen geändert'}).waitFor();
  assert(!(await automatic.isChecked())&&await page.getByTestId('dirty').textContent()==='true','Conflict preserves unsaved choice');
  rejectSave=false;
  library={...library,can_manage:false};
  await page.evaluate(value=>window.photoAnalysisFixture.settings(value),library);
  await page.getByText('Für dieses Photos-Verzeichnis fehlt dir die Berechtigung zum Ändern.',{exact:true}).waitFor();
  await automatic.waitFor();assert(await automatic.isDisabled(),'Library manager permission respected');
  assert(await page.getByRole('button',{name:'Speichern',exact:true}).count()===0,'No read-only save');

  await page.evaluate(value=>window.photoAnalysisFixture.settings(value),{id:null,enabled:false,auto_analysis:true,folder_id:null,revision:0,available:false,can_manage:true});
  await automatic.waitFor();assert(await automatic.isChecked(),'New library defaults to local automatic analysis');
  library={...library,can_manage:true};
  await page.evaluate(value=>window.photoAnalysisFixture.settings(value),library);
  await automatic.waitFor();
  await page.evaluate(async()=>{await document.fonts.load('14px "DM Sans"');await document.fonts.ready;});
  assert(await page.evaluate(()=>document.fonts.check('14px "DM Sans"'))&&fonts.length>0&&fonts.every(status=>status===200),'Product font actually loaded');
  const shots=[];
  for(const theme of ['graphite','atelier','glass','midnight']){
    await page.evaluate(value=>document.documentElement.dataset.theme=value,theme);
    await settleTheme();
    const path=`output/playwright/photo-analysis-settings-${theme}.png`;await page.screenshot({path});shots.push(path);
  }
  await page.setViewportSize({width:320,height:900});
  await page.evaluate(()=>document.documentElement.dataset.theme='graphite');await settleTheme();
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Settings do not overflow at 320px');
  await page.screenshot({path:'output/playwright/photo-analysis-settings-graphite-320.png'});shots.push('output/playwright/photo-analysis-settings-graphite-320.png');
  await page.setViewportSize({width:1280,height:900});
  await page.evaluate(()=>window.photoAnalysisFixture.discover());
  await page.getByText('9 / 112 Fotos analysiert',{exact:true}).waitFor();
  await page.getByText('Analysen erneut versuchen (1)',{exact:true}).click();
  const retry=page.getByRole('button',{name:summary.retry[0].name+': Analyse erneut versuchen',exact:true});
  rejectRetry=true;await retry.click();await page.getByRole('alert').filter({hasText:'konnte nicht gestartet'}).waitFor();
  const firstRequest=writes.at(-1).body.request_id;
  rejectRetry=false;await retry.click();await page.waitForTimeout(100);
  assert(writes.at(-1).body.request_id===firstRequest,'Ambiguous retry failure retains idempotency key');
  await retry.click();await page.waitForTimeout(100);
  assert(writes.at(-1).body.request_id!==firstRequest,'A later deliberate retry gets a fresh request');
  assert(writes.filter(w=>w.path.includes('/analyze/')).every(w=>w.path.endsWith('/failed-photo')),'No pending/batch photos submitted');
  summary.automatic.paused=true;summary.analysis.retry_waiting=1;
  await page.evaluate(()=>window.photoAnalysisFixture.refresh());
  await page.getByText('Die automatische Erkennung ist für Wartungsarbeiten pausiert.',{exact:true}).waitFor();
  await page.getByText('1 Foto wartet auf einen erneuten Versuch.',{exact:true}).waitFor();
  summary.automatic.paused=null;
  await page.evaluate(()=>window.photoAnalysisFixture.refresh());
  await page.getByText('Status des Hintergrunddienstes derzeit nicht verfügbar.',{exact:true}).waitFor();
  summary.automatic={enabled:0,total:1,paused:false};summary.analysis.disabled=102;summary.ready=false;summary.retry[0].can_write=false;
  await page.evaluate(()=>window.photoAnalysisFixture.refresh());
  await page.getByText('Die automatische Erkennung ist für keine verfügbare Bibliothek aktiviert.',{exact:true}).waitFor();
  await page.getByText('Die lokalen Fotomodelle sind auf diesem Server noch nicht eingerichtet.',{exact:true}).waitFor();
  assert(await retry.isDisabled(),'Unavailable models and read-only target disable retry');
  summary.ready=true;summary.automatic.enabled=1;summary.analysis.disabled=0;summary.analysis.retry_waiting=0;summary.retry[0].can_write=true;
  await page.evaluate(()=>window.photoAnalysisFixture.refresh());
  await page.getByText(/Du kannst Photos schließen/).waitFor();
  for(const width of [1280,320]){
    await page.setViewportSize({width,height:900});
    await page.evaluate(()=>document.documentElement.dataset.theme='graphite');
    await settleTheme();
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'No horizontal overflow at '+width);
    const path=`output/playwright/photo-analysis-discover-graphite-${width}.png`;await page.screenshot({path});shots.push(path);
  }
  assert(errors.length===0,'No page errors: '+errors.join(';'));
  return {passed:true,scope:'Synthetic loopback-only UI; no real API, private images, model calls or runtime writes',reads,peopleReads,writes,fonts,shots};
}
