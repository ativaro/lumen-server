async page=>{
 const origin=new URL(page.url()).origin;
 if(origin!=='http://127.0.0.1:18581')throw Error('Assigned private Code origin only');
 const errors=[],fontProbes=[];page.on('pageerror',e=>errors.push(e.message));
 const assert=(v,m)=>{if(!v)throw Error(m);};
 const fixtures=await page.evaluate(()=>JSON.parse(sessionStorage.getItem('code-parity-fixtures')||'null'));
 assert(fixtures?.automation,'Explicit synthetic fixtures required');
 async function api(path,body,method='POST'){
  return page.evaluate(async({path,body,method})=>{const me=await(await fetch('/api/me')).json();if(!me.user.email.startsWith('code-parity-')||!me.user.email.endsWith('@test.invalid'))throw Error('Synthetic user only');const r=await fetch('/api'+path,{method,headers:{'Content-Type':'application/json','X-Lumen-CSRF':me.user.csrf},...(body===undefined?{}:{body:JSON.stringify(body)})});const value=await r.json();return{status:r.status,value};},{path,body,method});
 }
 const body=entry=>Object.fromEntries(['kind','title','description','definition','project_id','revision','favorite','archived'].map(k=>[k,entry[k]]));
 await page.evaluate(()=>{localStorage.setItem('lumen-language','de');localStorage.setItem('lumen-appearance','graphite');});
 await page.goto(origin+'/?app=code&entry='+fixtures.automation.id);
 const beforeNotes=(await api('/documents?kind=note',undefined,'GET')).value.filter(n=>n.title==='Prüfnotiz aus Code').length;
 const savedNote='Synthetischer Text aus dem Browser. Keine persönlichen Daten.';
 await page.getByRole('button',{name:'Notiz speichern',exact:true}).click();
 await page.getByText('Das Feld bestimmt den Titel. Der Inhalt kommt aus dem Start oder dem vorherigen Schritt. Ein Test legt keine Notiz an.',{exact:true}).waitFor();
 await page.getByRole('dialog').getByRole('button',{name:'Abbrechen',exact:true}).click();await page.getByRole('tab',{name:'Test & Ergebnis',exact:true}).click();
 await page.getByText('Ein Testlauf legt keine Notiz an. Erst Starten speichert sie in Lumen Notes.',{exact:true}).waitFor();
 await page.getByRole('textbox',{name:'Eingabe',exact:true}).fill(savedNote);
 await page.getByRole('button',{name:'Testlauf',exact:true}).click();
 let dialog=page.getByRole('dialog');await dialog.getByRole('button',{name:'Test starten',exact:true}).click();
 await page.getByRole('tabpanel',{name:'Test & Ergebnis',exact:true}).getByRole('status').filter({hasText:/Abgeschlossen.*Test ohne Ergebnisaktionen/}).waitFor();
 let docs=(await api('/documents?kind=note',undefined,'GET')).value;
 assert(docs.filter(n=>n.title==='Prüfnotiz aus Code').length===beforeNotes,'preview cannot create Notes');
 await page.getByRole('button',{name:'Jetzt ausführen',exact:true}).click();
 dialog=page.getByRole('dialog');await dialog.getByRole('button',{name:'Freigeben & starten',exact:true}).click();
 await page.getByRole('tabpanel',{name:'Test & Ergebnis',exact:true}).getByRole('status').filter({hasText:/Abgeschlossen.*Echter Durchlauf/}).waitFor();
 docs=(await api('/documents?kind=note',undefined,'GET')).value;
 assert(docs.filter(n=>n.title==='Prüfnotiz aus Code'&&n.body===savedNote&&!n.ai_allowed).length===beforeNotes+1,'real private Notes write');
 await page.getByRole('button',{name:'Zur Sammlung',exact:true}).click();
 const row=title=>page.getByRole('listitem').filter({hasText:title});
 const trash=title=>row(title).getByRole('button',{name:'In den Papierkorb: '+title,exact:true});
 async function category(kind){
  await page.getByRole('navigation',{name:'Sammlungsbereiche'}).getByRole('button',{name:({tool:'Werkzeuge',automation:'Automationen',code:'Code-Projekte',app:'Code-Projekte'})[kind],exact:true}).click();
  if(kind==='app'){
   const options=page.locator('.lc-archive-filter');
   if(!await options.evaluate(el=>el.open))await options.locator('summary').click();
   await options.getByLabel('Veröffentlichte Anwendungen').check();
  }
 }
 for(const item of Object.values(fixtures)){
  await category(item.kind);await trash(item.title).click();dialog=page.getByRole('dialog',{name:'In den Papierkorb',exact:true});
  if(item.kind==='app'){
   await dialog.waitFor();await page.keyboard.press('Escape');await dialog.waitFor({state:'detached'});
   assert(!(await api('/code-library/'+item.id,undefined,'GET')).value.archived,'cancel does not mutate');
   assert(await trash(item.title).evaluate(el=>el===document.activeElement),'restore keyboard focus');
   await trash(item.title).click();dialog=page.getByRole('dialog',{name:'In den Papierkorb',exact:true});
  }
  await dialog.getByRole('button',{name:'In den Papierkorb',exact:true}).click();await dialog.waitFor({state:'detached'});
  assert((await api('/code-library/'+item.id,undefined,'GET')).value.archived,'archive '+item.kind);
 }
 const filters=page.locator('.lc-archive-filter');if(!await filters.evaluate(el=>el.open))await filters.locator('summary').click();await filters.getByLabel('Archivierte Einträge anzeigen').check();
 for(const item of Object.values(fixtures)){
  await row(item.title).getByRole('button',{name:'Wiederherstellen: '+item.title,exact:true}).click();
  dialog=page.getByRole('dialog',{name:'Wiederherstellen',exact:true});await dialog.getByRole('button',{name:'Wiederherstellen',exact:true}).click();await dialog.waitFor({state:'detached'});
  assert(!(await api('/code-library/'+item.id,undefined,'GET')).value.archived,'restore '+item.kind);
 }
 await category('tool');
 const task=await api('/code-library/'+fixtures.tool.id+'/runs',{idempotency_key:crypto.randomUUID()});assert(task.status===200,'private queued fixture');
 await trash(fixtures.tool.title).click();dialog=page.getByRole('dialog',{name:'In den Papierkorb',exact:true});await dialog.getByRole('button',{name:'In den Papierkorb',exact:true}).click();
 await dialog.getByRole('alert').filter({hasText:'zuerst beenden'}).waitFor();assert(!(await api('/code-library/'+fixtures.tool.id,undefined,'GET')).value.archived,'running refusal');
 assert((await api('/tasks/'+task.value.id,undefined,'GET')).value.state==='queued','no silent cancel');await dialog.getByRole('button',{name:'Abbrechen',exact:true}).click();
 assert((await api('/tasks/'+task.value.id+'/cancel',{})).status===200,'explicit fixture cancellation');
 await trash(fixtures.tool.title).click();dialog=page.getByRole('dialog',{name:'In den Papierkorb',exact:true});
 let fresh=(await api('/code-library/'+fixtures.tool.id,undefined,'GET')).value;
 assert((await api('/code-library/'+fresh.id,{...body(fresh),description:'Neuere Fassung'},'PUT')).status===200,'parallel edit fixture');
 await dialog.getByRole('button',{name:'In den Papierkorb',exact:true}).click();await dialog.getByRole('alert').filter({hasText:'inzwischen geändert'}).waitFor();assert(!(await api('/code-library/'+fresh.id,undefined,'GET')).value.archived,'stale confirmation cannot archive');await dialog.getByRole('button',{name:'Abbrechen',exact:true}).click();
 await page.setViewportSize({width:1280,height:900});
 for(const unmount of [false,true]){
  await page.goto(origin+'/?app=code');await category('app');await row(fixtures.app.title).getByRole('button',{name:'Beschreibung anzeigen: '+fixtures.app.title,exact:true}).click();await page.locator('.lc-selection[open]').waitFor();
  let ready,release;const started=new Promise(r=>ready=r),gate=new Promise(r=>release=r);
  const routePattern='**/api/code-library/'+fixtures.app.id;
  await page.route(routePattern,async route=>{if(route.request().method()!=='GET')return route.continue();const response=await route.fetch();ready();await gate;await route.fulfill({response});});
  await page.locator('.lc-selection').getByRole('button',{name:'In den Papierkorb: '+fixtures.app.title,exact:true}).click();await started;
  await page.locator('.lc-selection').getByRole('button',{name:'Schließen',exact:true}).click();
  if(unmount)await page.getByRole('button',{name:'Gespräche',exact:true}).click();else await row(fixtures.tool.title).locator('[data-select-entry]').focus();
  const response=page.waitForResponse(r=>r.url().endsWith('/api/code-library/'+fixtures.app.id)&&r.request().method()==='GET');release();await response;
  await page.evaluate(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(r))));
  assert(await page.getByRole('dialog').count()===0,'late response cannot open an old intent');
  if(!unmount)assert(await page.locator('#lc-selection-title').textContent()===fixtures.tool.title,'description follows focused entry');
  await page.unroute(routePattern);
 }
 for(const language of ['de','en'])for(const theme of ['graphite','glass','atelier','midnight']){
  await page.evaluate(({language,theme})=>{localStorage.setItem('lumen-language',language);localStorage.setItem('lumen-appearance',theme);},{language,theme});
  await page.goto(origin+'/?app=code');await page.getByRole('heading',{name:language==='de'?'Automationen':'Automations',exact:true}).waitFor();
  for(const width of [360,1280]){
   await page.setViewportSize({width,height:900});await page.evaluate(()=>document.fonts.ready);
   const fonts=await page.evaluate(()=>({loaded:document.fonts.check('14px "DM Sans"'),family:getComputedStyle(document.body).fontFamily,resources:performance.getEntriesByType('resource').filter(r=>/\.woff/.test(r.name)).map(r=>({status:r.responseStatus,size:r.encodedBodySize}))}));
   fontProbes.push({language,theme,width,...fonts});
   assert(fonts.loaded&&fonts.family.includes('DM Sans')&&fonts.resources.length>0&&fonts.resources.every(r=>r.status===200&&r.size>0),'real bundled DM Sans');
   assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'collection horizontal overflow '+width+' '+language+' '+theme);
   const title=language==='de'?'In den Papierkorb':'Move to trash';
   await row(fixtures.automation.title).getByRole('button',{name:title+': '+fixtures.automation.title,exact:true}).click();dialog=page.getByRole('dialog',{name:title,exact:true});await dialog.waitFor();
   const controls=await dialog.getByRole('button').evaluateAll(buttons=>buttons.map(b=>{const r=b.getBoundingClientRect();return{left:r.left,right:r.right,top:r.top,bottom:r.bottom};}));
   assert(controls.length===2&&controls.every(r=>r.left>=0&&r.right<=width+1&&r.top>=0&&r.bottom<=900),'dialog buttons fit');
   await page.evaluate(()=>window.scrollTo(0,0));
   await page.screenshot({path:'output/playwright/code-management-'+language+'-'+theme+'-'+width+'.png'});
   await dialog.getByRole('button',{name:language==='de'?'Abbrechen':'Cancel',exact:true}).click();
  }
 }
 assert(errors.length===0,'page errors: '+errors.join('; '));
 return {synthetic:true,note_test_and_live:true,archive_restore_kinds:4,keyboard_cancel:true,active_guard:true,stale_guard:true,deferred_selection_and_unmount:true,themes:4,languages:2,viewports:2,fonts:'bundled DM Sans',fontProbes};
}
