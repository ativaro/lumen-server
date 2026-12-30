async page => {
  const phase = 'after';
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Private loopback only');
  page.setDefaultTimeout(6000);
  await page.goto('about:blank');
  await page.unrouteAll({behavior:'wait'});
  const errors = [], writes = [], reads = [], capabilityReads = [];
  const capabilityBehavior = new Map();
  const fontResponses = [];
  page.on('response', response => { if (/dm-sans.*\.woff2(?:$|\?)/.test(response.url())) fontResponses.push({url:response.url(),status:response.status()}); });
  let holdRename = null;
  page.on('pageerror', e => errors.push(e.message));
  const assert = (ok, message) => { if (!ok) throw Error(message); };
  const settleTheme = () => page.evaluate(async () => { await Promise.race([new Promise(r=>setTimeout(r,2000)), Promise.all(document.getAnimations().filter(a=>a.effect?.getComputedTiming().iterations!==Infinity).map(a=>a.finished.catch(()=>{})))]); });
  const now = '2026-10-19T10:00:00Z';
  const file = (id, name, mime, can_write = true, folder_id = null) => ({id, family:id, name, mime, can_write, folder_id, size:400, version:2, revision:3, current:true, trashed:false, favorite:false, created:now, updated:now});
  let files = [file('text-a','Workshopnotizen.md','text/markdown'), file('text-b','Zweite Notiz mit einem längeren Namen.md','text/markdown'), file('pdf','Raumplan.pdf','application/pdf',false), file('office','Angebote.docx','application/vnd.openxmlformats-officedocument.wordprocessingml.document'), file('photo','Bergreise.jpg','image/jpeg',true,'pictures'), file('unknown','Archiv.bin','application/octet-stream')];
  const folders = [{id:'pictures',name:'Reisefotos',parent_id:null,revision:1,trashed:false,can_write:true,count:1}];
  await page.route('**/api/**', async route => {
    const req=route.request(), u=new URL(req.url()), p=u.pathname, method=req.method();
    reads.push(p);
    if(p==='/api/sync-preferences'){
      assert(method==='GET'||(method==='PUT'&&req.headers()['x-lumen-csrf']==='drive-fixture'),'preferences use CSRF');
      return route.fulfill({json:{enabled:false,revision:1,profile:{language:'de',appearance:'graphite'}}});
    }
    if(p==='/api/context/capability') {
      const ref=req.postDataJSON();
      assert(method==='POST'&&req.headers()['x-lumen-csrf']==='drive-fixture','capability CSRF');
      assert(Object.keys(ref).sort().join(',')==='id,kind,mode,revision'&&ref.kind==='file'&&ref.mode==='reference','exact four-field capability ref, no title');
      capabilityReads.push(ref);
      const behavior=capabilityBehavior.get(ref.id), f=files.find(f=>f.id===ref.id);
      if(behavior?.delay) await behavior.delay;
      if(behavior?.offline) return route.abort('failed');
      if(behavior?.status) return route.fulfill({status:behavior.status,json:{detail:behavior.reason}});
      const format=ref.id==='pdf'?'pdf':ref.id==='office'?'docx':ref.id.startsWith('text-')?'text':'';
      return route.fulfill({json:{...ref,...behavior?.ref,title:f.name,supported:!!format,readable:null,format,limits:{bytes:1000000,characters:60000,pages:format==='pdf'?100:null},reason:format?'':'Dieser Dateityp ist nicht als Textquelle unterstützt.'}});
    }
    if (method !== 'GET') {
      assert(req.headers()['x-lumen-csrf']==='drive-fixture','CSRF retained');
      const body=req.postDataJSON(); writes.push({p,method,body});
      if(p==='/api/drive/trash') {
        assert(method==='POST' && (body.all===true || (body.files.length===1 && body.files[0]==='text-a')),'explicit trash scope');
        const targets=files.filter(f=>f.trashed && (body.all || body.files.includes(f.id)));
        if(body.confirmation) return route.fulfill({status:409,json:{detail:'Papierkorb geändert oder leer. Bitte erneut prüfen.'}});
        return route.fulfill({json:{confirmation:'fixture',files:targets.map(f=>({id:f.id,name:f.name,versions:2})),folders:[],versions:2,shares:1}});
      }
      const target=files.find(f=>p==='/api/files/'+f.id);
      if(target) {
        if(holdRename) await holdRename;
        if(!target.can_write) return route.fulfill({status:403,json:{detail:'Kein Schreibzugriff.'}});
        if(body.revision!==target.revision) return route.fulfill({status:409,json:{detail:'Datei geändert. Bitte neu laden.'}});
        Object.assign(target,body,{revision:target.revision+1}); return route.fulfill({json:target});
      }
      if(p.endsWith('/favorite')) { const f=files.find(f=>p==='/api/files/'+f.id+'/favorite'); assert(!!f,'known favorite'); f.favorite=body.favorite; return route.fulfill({json:{}}); }
      throw Error('Unexpected fixture mutation: '+p);
    }
    if(p==='/api/events/stream') return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if(p==='/api/me') return route.fulfill({json:{user:{id:'drive-fixture',name:'Synthetic Drive',email:'drive@test.invalid',csrf:'drive-fixture',admin:true},can_create:true}});
    if(p==='/api/chats/linked') return route.fulfill({json:{places:[],chats:[],names:{}}});
    if(p==='/api/drive/browse') return route.fulfill({json:{items:files.map(f=>({...f,can_purge:f.trashed&&f.can_write})),folders,next_offset:null,can_empty:files.some(f=>f.trashed),matches:[]}});
    if(p==='/api/files-storage') return route.fulfill({json:{used:2000,limit:100000,files:2000,application:0}});
    if(p==='/api/photos/settings') return route.fulfill({json:{supported_mimes:['image/jpeg','image/png','image/webp','image/heic','image/heif'],libraries:[{id:'photos',folder_id:'pictures',enabled:true,available:true,can_manage:true,revision:1}],can_create:true}});
    if(p.startsWith('/api/drive/shares/')) return route.fulfill({json:{owner:{id:'drive-fixture',name:'Synthetic Drive'},can_manage:true,revision:3,members:[],inherited:[]}});
    if(p==='/api/file-destinations') return route.fulfill({json:folders});
    if(p==='/api/files') return route.fulfill({json:files});
    if(files.some(f=>p==='/api/files/'+f.id)) return route.fulfill({json:files.find(f=>p==='/api/files/'+f.id)});
    if(p.endsWith('/versions')) { const f=files.find(f=>p==='/api/files/'+f.id+'/versions'); return route.fulfill({json:f?[f,{...f,id:f.id+'-old',current:false,version:1}]:[]}); }
    if(p.endsWith('/activity')) return route.fulfill({json:[{kind:'file.created',created:now}]});
    if(p.endsWith('/access')) return route.fulfill({json:[{id:'drive-fixture',name:'Synthetic Drive',role:'manager'}]});
    if(p.endsWith('/content')) return route.fulfill({contentType:'text/plain',body:'Bewusst ausgewählte synthetische Workshopnotiz.'});
    if(p==='/api/notifications') return route.fulfill({json:{items:[],unread:0,next:null}});
    if(p==='/api/conversations') return route.fulfill({json:{items:[],next:null}});
    if(p==='/api/context/sources') return route.fulfill({json:{items:[],next_offset:null}});
    if(p==='/api/sync-preferences') return route.fulfill({json:{enabled:false,revision:1,profile:{}}});
    if(p==='/api/persona') return route.fulfill({json:{presets:[],profile:{}}});
    return route.fulfill({json:[]});
  });
  await page.addInitScript(() => {localStorage.setItem('lumen-language','de');localStorage.setItem('lumen-appearance','graphite');});
  await page.setViewportSize({width:1440,height:1200});
  await page.goto(origin+'/?app=files');
  const drive=page.getByRole('region',{name:'Lumen Drive',exact:true}), row=name=>drive.locator('.lf-row').filter({has:page.getByRole('button',{name:new RegExp('^'+name)})});
  await drive.getByRole('button',{name:/^Workshopnotizen.md/}).click();
  await drive.locator('.lf-inspector h2').getByText('Workshopnotizen.md',{exact:true}).waitFor();
  await drive.locator('.lf-inspector').getByRole('region',{name:'In Chat & Meet',exact:true}).waitFor();
  assert(reads.includes('/api/chats/linked'),'the selected file is asked where Chat & Meet names it');
  await page.evaluate(()=>document.fonts.ready);
  const fonts = await page.evaluate(async () => {
    await Promise.all([400,500,600].map(weight=>document.fonts.load(weight+' 14px "DM Sans"')));
    return [400,500,600].every(weight=>document.fonts.check(weight+' 14px "DM Sans"'));
  });
  assert(fonts&&fontResponses.length>=3&&fontResponses.every(r=>r.status===200),'real DM Sans must load with HTTP 200');
  await page.screenshot({path:'output/playwright/drive-capability-'+phase+'-graphite-wide.png'});
  await page.evaluate(()=>{document.documentElement.dataset.theme='atelier';});
  await page.getByRole('combobox',{name:'Sprache / Language',exact:true}).selectOption('en');
  await page.waitForFunction(()=>document.documentElement.lang==='en');
  await settleTheme();
  await page.screenshot({path:'output/playwright/drive-capability-'+phase+'-atelier-en-wide.png'});
  await page.getByRole('combobox',{name:'Sprache / Language',exact:true}).selectOption('de');
  await page.evaluate(()=>{document.documentElement.dataset.theme='graphite';});
  await settleTheme();
  if(phase==='before') return {phase,passed:true,fonts,fontResponses};
  const menu=page.getByRole('menu');
  // A file's Lumen actions sit in one group of its menu, closed until asked for.
  const lumen=menu.locator('summary'), actions=menu.locator('details [role="menuitem"]');
  const ready=()=>page.waitForFunction(()=>{const items=[...document.querySelectorAll('.lf-menu details [role="menuitem"]')];return items.length===6&&items.every(item=>!item.disabled);});
  const enabled=()=>actions.evaluateAll(items=>items.length===6&&items.every(item=>!item.disabled));
  const disabled=()=>actions.evaluateAll(items=>items.length===6&&items.every(item=>item.disabled));
  const contentBefore=reads.filter(p=>p.endsWith('/content')).length;
  const firstCapability=page.waitForRequest(req=>new URL(req.url()).pathname==='/api/context/capability');
  await row('Workshopnotizen.md').click({button:'right'}); await menu.waitFor(); await firstCapability;
  await ready();
  assert(reads.filter(p=>p.endsWith('/content')).length===contentBefore&&!reads.some(p=>p==='/api/context/preview'),'capability has no content/preview side effect');
  assert(await menu.getByRole('menuitem',{name:'Eigenschaften',exact:true}).count()===1,'properties reachable');
  assert((await menu.getByRole('menuitem').allTextContents()).at(-1)==='Eigenschaften','properties last');
  await lumen.click();
  assert((await menu.getByRole('group',{name:'Mit Lumen …',exact:true}).getByRole('menuitem').allTextContents()).join('|')==='Besprechen|Zusammenfassen|Analysieren|Erklären|Übersetzen|Beschreiben','supported explicit Lumen actions');
  await lumen.focus(); await page.keyboard.press('ArrowLeft');
  assert(await actions.first().isHidden()&&await lumen.evaluate(e=>e===document.activeElement),'ArrowLeft closes the Lumen group');
  await page.keyboard.press('ArrowRight');
  assert(await menu.getByRole('menuitem',{name:'Besprechen',exact:true}).evaluate(e=>e===document.activeElement),'ArrowRight opens the group on its first action');
  await page.keyboard.press('ArrowLeft');
  await page.keyboard.press('End'); assert(await menu.getByRole('menuitem',{name:'Eigenschaften',exact:true}).evaluate(e=>e===document.activeElement),'End to properties');
  await page.keyboard.press('Home'); assert(await menu.getByRole('menuitem').first().evaluate(e=>e===document.activeElement),'Home to first');
  await page.keyboard.press('Escape'); await menu.waitFor({state:'hidden'});
  assert(await row('Workshopnotizen.md').getByRole('button',{name:/^Workshopnotizen.md/}).evaluate(e=>e===document.activeElement),'rightclick Escape returns focus');
  await row('Workshopnotizen.md').getByRole('button',{name:/^Aktionen für/}).click();
  await drive.getByRole('textbox',{name:'Dateien durchsuchen',exact:true}).click(); await menu.waitFor({state:'hidden'});
  assert(await drive.getByRole('textbox',{name:'Dateien durchsuchen',exact:true}).evaluate(e=>e===document.activeElement),'outside click keeps target focus');
  await row('Workshopnotizen.md').getByRole('button',{name:/^Aktionen für/}).focus(); await page.keyboard.press('Enter'); await menu.waitFor();
  await page.setViewportSize({width:390,height:844});
  await page.waitForFunction(()=>{const r=document.querySelector('.lf-menu')?.getBoundingClientRect();return r&&r.x>=0&&r.right<=innerWidth+1;});
  await page.keyboard.press('Tab'); await menu.waitFor({state:'hidden'});
  await page.setViewportSize({width:1440,height:1200});
  await row('Workshopnotizen.md').getByRole('button',{name:/^Workshopnotizen.md/}).press('Shift+F10'); await menu.waitFor();
  await menu.getByRole('menuitem',{name:'Eigenschaften',exact:true}).click();
  await page.waitForFunction(()=>document.activeElement?.classList.contains('lf-inspector'));
  // Opening B immediately after A must bind every callback to B.
  await row('Workshopnotizen.md').getByRole('button',{name:/^Aktionen für/}).click();
  await row('Zweite Notiz').click({button:'right'}); await menu.getByText('Zweite Notiz mit einem längeren Namen.md',{exact:true}).waitFor();
  await menu.getByRole('menuitem',{name:'Umbenennen',exact:true}).click();
  const rename=page.getByRole('dialog',{name:'Datei umbenennen',exact:true});
  await rename.getByRole('textbox',{name:'Name',exact:true}).fill('Umbenannt.md');
  await rename.getByRole('button',{name:'Speichern',exact:true}).click(); await rename.waitFor({state:'hidden'});
  assert(writes.at(-1).p==='/api/files/text-b'&&writes.at(-1).body.revision===3,'exact B ID and saved revision');
  assert(files.find(f=>f.id==='text-a').name==='Workshopnotizen.md','A unchanged');
  await row('Umbenannt.md').getByRole('button',{name:/^Aktionen für/}).click(); await menu.getByRole('menuitem',{name:'Zu Favoriten hinzufügen',exact:true}).click();
  await row('Umbenannt.md').getByRole('button',{name:/^Aktionen für/}).click(); await menu.getByRole('menuitem',{name:'Aus Favoriten entfernen',exact:true}).waitFor(); await page.keyboard.press('Escape');
  await row('Umbenannt.md').getByRole('button',{name:/^Aktionen für/}).click(); await menu.getByRole('menuitem',{name:'Umbenennen',exact:true}).click();
  let release; holdRename=new Promise(resolve=>{release=resolve;});
  try {
    await rename.getByRole('button',{name:'Speichern',exact:true}).click(); await rename.getByRole('button',{name:'Wird gespeichert …',exact:true}).waitFor();
    assert(await rename.getByRole('button',{name:'Wird gespeichert …',exact:true}).isDisabled(),'busy prevents duplicate submit');
    assert(await drive.locator('.lf-row .lf-more:enabled').count()===0,'busy disables row actions');
  } finally {release();holdRename=null;}
  await rename.waitFor({state:'hidden'});
  await row('Umbenannt.md').getByRole('button',{name:/^Aktionen für/}).click();
  await menu.getByRole('menuitem',{name:'Umbenennen',exact:true}).click();
  files.find(f=>f.id==='text-b').revision++;
  await rename.getByRole('textbox',{name:'Name',exact:true}).fill('Stale.md'); await rename.getByRole('button',{name:'Speichern',exact:true}).click();
  await rename.getByRole('alert').getByText('Datei geändert. Bitte neu laden.',{exact:true}).waitFor();
  assert(files.find(f=>f.id==='text-b').name==='Umbenannt.md','CAS conflict not applied'); await rename.getByRole('button',{name:'Abbrechen',exact:true}).click();
  await row('Raumplan.pdf').getByRole('button',{name:/^Aktionen für/}).click();
  assert(await menu.getByRole('menuitem',{name:'Umbenennen',exact:true}).count()===0,'read-only mutation hidden');
  assert(await menu.getByRole('menuitem',{name:'In Papierkorb',exact:true}).count()===0,'read-only trash hidden');
  await ready();
  assert(await enabled(),'PDF uses common metadata capability');
  await page.keyboard.press('Escape');
  await row('Workshopnotizen.md').getByRole('button',{name:/^Aktionen für/}).click(); await menu.getByRole('menuitem',{name:'In Papierkorb',exact:true}).click();
  await drive.getByRole('button',{name:/^Papierkorb/}).click(); await row('Workshopnotizen.md').waitFor();
  await row('Workshopnotizen.md').getByRole('button',{name:/^Aktionen für/}).click();
  assert(await menu.getByRole('menuitem',{name:'Umbenennen',exact:true}).count()===0,'trash state has no rename');
  await menu.getByRole('menuitem',{name:'Endgültig löschen',exact:true}).click();
  const purge=page.locator('.lf-purge[open]');
  await purge.waitFor();
  assert((await purge.innerText()).includes('Workshopnotizen.md')&&(await purge.innerText()).includes('2 Versionen'),'file name and version count shown');
  assert((await purge.innerText()).includes('Abgleich des betroffenen Ordners'),'desktop sync consequence visible before confirmation');
  assert((await purge.innerText()).includes('lokalen Verlauf'),'desktop history visible before confirmation');
  assert(await purge.getByRole('button',{name:'Abbrechen'}).evaluate(e=>e===document.activeElement),'cancel initially focused');
  await page.keyboard.press('Escape'); await purge.waitFor({state:'detached'});
  await drive.getByRole('button',{name:'Papierkorb leeren',exact:true}).click();
  await purge.getByRole('button',{name:'Abbrechen'}).click();
  const confirmations=()=>writes.filter(w=>w.p==='/api/drive/trash'&&w.body.confirmation);
  assert(!confirmations().length,'Escape and cancel do not commit');
  await drive.getByRole('button',{name:'Papierkorb leeren',exact:true}).click();
  await purge.getByRole('button',{name:'Endgültig löschen',exact:true}).click();
  await drive.getByRole('alert').getByText('Papierkorb geändert oder leer. Bitte erneut prüfen.',{exact:true}).waitFor();
  assert(confirmations().length===1&&confirmations()[0].body.all===true,'no automatic retry after stale preview');
  await row('Workshopnotizen.md').getByRole('button',{name:/^Aktionen für/}).click();
  await menu.getByRole('menuitem',{name:'Wiederherstellen',exact:true}).click();
  await drive.getByRole('button',{name:'Meine Dateien',exact:true}).click(); await row('Workshopnotizen.md').waitFor();
  assert(!files.find(f=>f.id==='text-a').trashed,'reversible trash');
  // Rights revoked after the menu opens are still rejected by the API.
  await row('Workshopnotizen.md').getByRole('button',{name:/^Aktionen für/}).click(); files.find(f=>f.id==='text-a').can_write=false;
  await menu.getByRole('menuitem',{name:'In Papierkorb',exact:true}).click(); await drive.getByRole('alert').getByText('Kein Schreibzugriff.',{exact:true}).waitFor();
  assert(!files.find(f=>f.id==='text-a').trashed,'revoked mutation rejected');
  await drive.getByRole('button',{name:'Aktualisieren',exact:true}).click();
  await row('Workshopnotizen.md').getByRole('button',{name:/^Aktionen für/}).click(); assert(await menu.getByRole('menuitem',{name:'In Papierkorb',exact:true}).count()===0,'refreshed rights reflected'); await page.keyboard.press('Escape');
  await row('Archiv.bin').getByRole('button',{name:/^Aktionen für/}).click(); await menu.getByRole('menuitem',{name:'Verschieben',exact:true}).click();
  const move=page.getByRole('dialog',{name:'Datei verschieben',exact:true}); await move.getByRole('combobox',{name:'Zielordner',exact:true}).selectOption('pictures'); await move.getByRole('button',{name:'Verschieben',exact:true}).click(); await move.waitFor({state:'hidden'});
  assert(files.find(f=>f.id==='unknown').folder_id==='pictures','move binds exact file');
  await drive.getByRole('button',{name:'Diese Seite auswählen',exact:true}).click(); assert(await drive.locator('.lf-selection').getByRole('button',{name:'In Papierkorb',exact:true}).isDisabled(),'mixed rights batch disabled');
  await drive.locator('.lf-selection').getByRole('button',{name:'Aufheben',exact:true}).click();
  await row('Umbenannt.md').getByRole('checkbox').check(); await row('Archiv.bin').getByRole('checkbox').check();
  await drive.locator('.lf-selection').getByRole('button',{name:'Verschieben',exact:true}).click();
  const many=page.getByRole('dialog',{name:'Dateien verschieben',exact:true}); await many.getByRole('combobox',{name:'Zielordner',exact:true}).selectOption(''); await many.getByRole('button',{name:'Verschieben',exact:true}).click(); await many.waitFor({state:'hidden'});
  assert(files.find(f=>f.id==='unknown').folder_id===null&&files.find(f=>f.id==='photo').folder_id==='pictures','batch preserves unrelated folder');
  // Native detail dialog retains the same Details / Versions / Activity pathways on small screens.
  await page.setViewportSize({width:390,height:844});
  await row('Workshopnotizen.md').getByRole('button',{name:/^Aktionen für/}).click(); await menu.getByRole('menuitem',{name:'Eigenschaften',exact:true}).click();
  const properties=page.getByRole('dialog',{name:'Eigenschaften',exact:true}); await properties.waitFor();
  await properties.getByRole('button',{name:'Versionen',exact:true}).click(); await properties.getByText('Version 1',{exact:true}).waitFor();
  await properties.getByRole('button',{name:'Aktivität',exact:true}).click(); await properties.getByText('Dateiversion hochgeladen',{exact:true}).waitFor();
  await page.screenshot({path:'output/playwright/drive-capability-after-graphite-small.png'});
  await properties.getByRole('button',{name:/^Aktionen für/}).click(); await menu.waitFor();
  await menu.getByRole('menuitem',{name:'Teilen',exact:true}).click();
  const share=page.getByRole('dialog',{name:'Datei teilen',exact:true}); await share.getByText('Synthetic Drive',{exact:true}).waitFor();
  await share.getByRole('button',{name:'Schließen',exact:true}).click(); await share.waitFor({state:'hidden'});
  await properties.waitFor();
  await page.setViewportSize({width:1440,height:1200}); await properties.waitFor({state:'hidden'});
  assert(await drive.locator('.lf-inspector').isVisible(),'resize retains wide inspector');
  await page.setViewportSize({width:390,height:844});
  await row('Workshopnotizen.md').getByRole('button',{name:/^Aktionen für/}).click(); await menu.getByRole('menuitem',{name:'Eigenschaften',exact:true}).click(); await properties.waitFor();
  await page.keyboard.press('Escape'); await properties.waitFor({state:'hidden'});
  assert(await row('Workshopnotizen.md').getByRole('button',{name:/^Aktionen für/}).evaluate(e=>e===document.activeElement),'dialog returns to exact opener');
  // Capability is metadata-only; its reply never grants access or starts a task.
  const capabilityContentBefore=reads.filter(p=>p.endsWith('/content')).length;
  await row('Angebote.docx').getByRole('button',{name:/^Aktionen für/}).click();
  await ready();
  assert(await enabled(),'Office uses common capability'); await page.keyboard.press('Escape');
  await row('Archiv.bin').getByRole('button',{name:/^Aktionen für/}).click();
  await menu.getByText('Dieser Dateityp ist nicht als Textquelle unterstützt.',{exact:true}).waitFor();
  assert(await disabled(),'unsupported format fails closed'); await page.keyboard.press('Escape');
  for(const status of [403,409]) {
    capabilityBehavior.set('pdf',{status,reason:'Quellenprüfung '+status});
    await row('Raumplan.pdf').getByRole('button',{name:/^Aktionen für/}).click();
    await menu.getByText('Quellenprüfung '+status,{exact:true}).waitFor(); assert(await disabled(),'HTTP '+status+' fails closed'); await page.keyboard.press('Escape');
  }
  capabilityBehavior.set('pdf',{offline:true}); await row('Raumplan.pdf').getByRole('button',{name:/^Aktionen für/}).click();
  await menu.locator('summary small').filter({hasText:/Keine Verbindung zum Server\./}).waitFor(); assert(await disabled(),'offline fails closed'); await page.keyboard.press('Escape');
  capabilityBehavior.set('pdf',{ref:{id:'not-the-current-file'}}); await row('Raumplan.pdf').getByRole('button',{name:/^Aktionen für/}).click();
  await menu.getByText('Die Quellenprüfung passt nicht mehr zur gewählten Datei.',{exact:true}).waitFor(); assert(await disabled(),'wrong ref fails closed'); await page.keyboard.press('Escape');
  capabilityBehavior.delete('pdf');
  let releaseCapability;
  capabilityBehavior.set('text-a',{delay:new Promise(resolve=>{releaseCapability=resolve;})});
  const delayed=page.waitForRequest(req=>new URL(req.url()).pathname==='/api/context/capability'&&req.postDataJSON().id==='text-a');
  await row('Workshopnotizen.md').getByRole('button',{name:/^Aktionen für/}).click(); await delayed;
  assert(await disabled(),'pending probe cannot send');
  // A's open menu covers the middle of B's row; its left edge stays reachable.
  await row('Raumplan.pdf').click({button:'right',position:{x:24,y:20}}); await ready();
  releaseCapability(); capabilityBehavior.delete('text-a');
  await menu.getByText('Raumplan.pdf',{exact:true}).waitFor(); assert(await enabled(),'late A cannot replace current B'); await page.keyboard.press('Escape');
  assert(reads.filter(p=>p.endsWith('/content')).length===capabilityContentBefore,'menus do not read selected or alternate file contents');
  await page.setViewportSize({width:1440,height:1200});
  capabilityBehavior.set('pdf',{delay:new Promise(resolve=>{releaseCapability=resolve;})});
  const oldVersionProbe=page.waitForRequest(req=>new URL(req.url()).pathname==='/api/context/capability'&&req.postDataJSON().id==='pdf');
  await row('Raumplan.pdf').getByRole('button',{name:/^Aktionen für/}).click(); await oldVersionProbe;
  const oldReply=releaseCapability; capabilityBehavior.delete('pdf');
  files.find(f=>f.id==='pdf').version++; files.find(f=>f.id==='pdf').revision++;
  await drive.getByRole('button',{name:'Aktualisieren',exact:true}).click(); await menu.waitFor({state:'hidden'});
  const newVersionProbe=page.waitForRequest(req=>new URL(req.url()).pathname==='/api/context/capability'&&req.postDataJSON().id==='pdf'&&req.postDataJSON().revision===3);
  await row('Raumplan.pdf').getByRole('button',{name:/^Aktionen für/}).click(); await newVersionProbe;
  await ready(); oldReply();
  assert(await enabled(),'old version reply cannot replace current version'); await page.keyboard.press('Escape');
  capabilityBehavior.set('pdf',{delay:new Promise(resolve=>{releaseCapability=resolve;})});
  const scopeProbe=page.waitForRequest(req=>new URL(req.url()).pathname==='/api/context/capability'&&req.postDataJSON().id==='pdf');
  await row('Raumplan.pdf').getByRole('button',{name:/^Aktionen für/}).click(); await scopeProbe;
  await drive.getByRole('button',{name:'Favoriten',exact:true}).click(); releaseCapability();capabilityBehavior.delete('pdf');
  assert(await menu.count()===0,'scope change retires pending menu');
  await drive.getByRole('button',{name:'Meine Dateien',exact:true}).click(); await row('Umbenannt.md').waitFor();
  capabilityBehavior.set('text-a',{delay:new Promise(resolve=>{releaseCapability=resolve;})});
  const unmountProbe=page.waitForRequest(req=>new URL(req.url()).pathname==='/api/context/capability'&&req.postDataJSON().id==='text-a');
  await row('Workshopnotizen.md').getByRole('button',{name:/^Aktionen für/}).click(); await unmountProbe;
  await page.getByRole('navigation',{name:'Hauptnavigation',exact:true}).getByRole('button',{name:'Gespräche',exact:true}).click();
  releaseCapability();capabilityBehavior.delete('text-a');
  assert(await menu.count()===0,'unmounted source cannot retain menu');
  // With Gespräche open the bar has no room for Drive at this width; it waits under "Alle Apps".
  await page.locator('.header-navigation').getByRole('button',{name:'Alle Apps',exact:true}).click();
  await page.getByRole('navigation',{name:'Alle Apps',exact:true}).getByRole('button',{name:'Drive',exact:true}).click(); await row('Umbenannt.md').waitFor();
  assert(await menu.count()===0,'unmount reply cannot reopen menu');
  // Every theme, language and viewport uses actual app tokens, including menus near a viewport edge.
  const themes={graphite:'#222529',glass:'#202c34',atelier:'#f2efe8',midnight:'#10151f'};
  for(const [theme,color] of Object.entries(themes)) {
    await page.evaluate(t=>{document.documentElement.dataset.theme=t;},theme);
    for(const width of [320,390,768,1440]) {
      await page.setViewportSize({width,height:844});
      await row('Umbenannt.md').getByRole('button',{name:/^Aktionen für/}).click();
      await settleTheme();
      await ready();
      await page.waitForFunction(()=>{const menu=document.querySelector('.lf-menu'),r=menu?.getBoundingClientRect();return r&&r.x>=0&&r.y>=0&&r.right<=innerWidth+1&&r.bottom<=innerHeight;});
      const bounds=await menu.boundingBox(); assert(bounds.x>=0&&bounds.y>=0&&bounds.x+bounds.width<=width+1&&bounds.y+bounds.height<=844,'menu fits '+theme+'/'+width);
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'no horizontal overflow '+theme+'/'+width);
      assert(await page.evaluate(()=>getComputedStyle(document.documentElement).getPropertyValue('--window').trim())===color,'theme '+theme);
      assert(await menu.getByRole('menuitem',{name:'Eigenschaften',exact:true}).evaluate(e=>e.scrollWidth<=e.clientWidth+1),'full property label');
      if(theme==='graphite'&&width===1440) await page.screenshot({path:'output/playwright/drive-capability-after-graphite-menu.png'});
      await page.keyboard.press('Escape');
    }
  }
  await page.evaluate(()=>{document.documentElement.dataset.theme='atelier';});
  await page.getByRole('combobox',{name:'Sprache / Language',exact:true}).selectOption('en');
  await page.setViewportSize({width:390,height:844});
  await row('Umbenannt.md').getByRole('button',{name:/^Actions for/}).click();
  await lumen.click();
  await menu.getByRole('group',{name:'With Lumen…',exact:true}).getByRole('menuitem',{name:'Summarize',exact:true}).waitFor();
  await menu.getByRole('menuitem',{name:'Share',exact:true}).waitFor();
  await menu.getByText('Opens a draft. You choose when to send.',{exact:true}).waitFor();
  await page.screenshot({path:'output/playwright/drive-capability-after-atelier-en-menu.png'});
  await menu.getByRole('menuitem',{name:'Properties',exact:true}).click();
  await page.getByRole('dialog',{name:'Properties',exact:true}).waitFor();
  await page.getByRole('dialog',{name:'Properties',exact:true}).locator('.lf-preview pre').getByText('Bewusst ausgewählte synthetische Workshopnotiz.',{exact:true}).waitFor();
  await page.screenshot({path:'output/playwright/drive-capability-after-atelier-en-small.png'});
  await page.keyboard.press('Escape'); await page.setViewportSize({width:1440,height:1200});
  await page.getByRole('combobox',{name:'Sprache / Language',exact:true}).selectOption('de');
  await row('Angebote.docx').getByRole('button',{name:/^Aktionen für/}).click(); await ready();
  await lumen.click(); await menu.getByRole('menuitem',{name:'Zusammenfassen',exact:true}).click();
  await page.getByRole('textbox',{name:'Nachricht an Lumen',exact:true}).waitFor();
  assert((await page.getByRole('textbox',{name:'Nachricht an Lumen',exact:true}).inputValue()).includes('Bitte fasse diese Datei zusammen.'),'explicit source opens unsent draft');
  assert(!writes.some(w=>w.p==='/api/tasks'||w.p.endsWith('/questions'))&&!reads.some(p=>p==='/api/context/preview'),'capability and explicit draft do not execute or preview source');
  await page.getByRole('button',{name:'Kontext anhängen',exact:true}).click();
  await page.getByText('Angebote.docx · Verknüpfung · v2',{exact:true}).waitFor();
  assert(!errors.length,'runtime errors '+errors.join('; '));
  return {passed:true,phase,fonts,fontResponses,themes:4,widths:[320,390,768,1440],languages:['de','en'],synthetic:true,backend:'mocked',writes:writes.length,capabilityReads:capabilityReads.length,checks:['exact-target','keyboard','focus','outside-close','rights','CAS','busy','favorite','trash-restore','single-move','batch','small-properties','share-in-properties','resize','versions','activity','bounds','capability-four-fields','metadata-only','PDF-Office-text','unsupported','403-409-offline','mismatched-ref','late-A-B','version-scope-change','unmount','unsent-draft'],errors};
}
