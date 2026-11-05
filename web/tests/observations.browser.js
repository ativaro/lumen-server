async page=>{
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Loopback fixture required');
 await page.unrouteAll({behavior:'wait'});const errors=[],writes=[],assert=(ok,label)=>{if(!ok)throw Error(label)};
 page.on('pageerror',error=>errors.push(error.message));
 const file={id:'11111111-1111-4111-8111-111111111111',kind:'file',title:'Lieferplan.txt',revision:1,mode:'reference',supported:true,reason:''};
 const task={id:'22222222-2222-4222-8222-222222222222',title:'Unterlagen liefern',done:false};
 let items=[],outsidePage=false,budget={daily_limit:96,max_limit:512,reserve:8,revision:0};
 await page.route('**/api/**',route=>{
  const request=route.request(),url=new URL(request.url()),path=url.pathname,send=json=>route.fulfill({json});
  if(path==='/api/automation-budget'&&request.method()==='PUT'){
   const body=request.postDataJSON();assert(body.revision===budget.revision,'Budget edit uses current revision');
   budget={...budget,daily_limit:body.daily_limit,revision:budget.revision+1};return send(budget);
  }
  if(path==='/api/observations')return send({items:outsidePage?[]:items,next_offset:null,budget});
  if(path.startsWith('/api/observations/')){
   if(path.includes('/proposals/'))return send({id:'33333333-3333-4333-8333-333333333333',configuration:{title:'Vorgeschlagenes Thema',prompt:'Melde wichtige Änderungen.',revision:0,enabled:true,source_ids:[file.id],timezone:'Europe/Zurich',interval_minutes:30,quiet_start:22,quiet_end:7},sources:[file],active:false});
   const id=path.split('/').at(-1);
   if(request.method()==='PUT'){
    const body=request.postDataJSON();writes.push(body);
    const row={...body,id,name:body.title,revision:body.revision+1,project_id:null,project_error:'',sources:[file]};items=[row];return send(row);
   }
   return send(items.find(item=>item.id===id));
  }
  if(path==='/api/note-collections')return send([{name:'Vorbereitung',can_write:true}]);
  if(path==='/api/context/sources')return send({items:[file],next_offset:null});
  if(path==='/api/context/capability')return send(file);
  if(path==='/api/inbox/accounts'||path==='/api/calendar/local')return send([]);
  if(path==='/api/inbox/tasks')return send({items:[task],next:null});
  throw Error('Unexpected endpoint '+path);
 });
 await page.goto(origin+'/tests/project-watch.html?personal=1');
 await page.getByText('KI-Budget',{exact:true}).click();
 await page.getByRole('spinbutton',{name:'Automatische Modellaufträge in 24 Stunden'}).fill('120');
 await page.getByRole('button',{name:'Speichern',exact:true}).click();
 await page.getByText('KI-Budget gespeichert.',{exact:true}).waitFor();
 assert(budget.daily_limit===120,'Changed budget persisted');
 await page.getByRole('button',{name:'Thema hinzufügen',exact:true}).click();
 await page.getByRole('textbox',{name:'Worauf soll Lumen achten?',exact:true}).fill('Behalte meine Liefertermine im Blick.');
 await page.getByRole('button',{name:'Dateien & Notizen auswählen',exact:true}).click();
 assert(await page.getByRole('button',{name:'Gespräche',exact:true}).count()===0,'Only supported sources offered');
 await page.getByRole('button',{name:'Lieferplan.txt',exact:true}).click();
 await page.getByRole('button',{name:'Quelle auswählen',exact:true}).click();
 await page.getByText('Aufgaben einbeziehen',{exact:true}).click();
 await page.getByRole('checkbox',{name:'Unterlagen liefern',exact:true}).check();
 await page.getByRole('checkbox',{name:'Vorbereitungen in meinen Notes speichern',exact:true}).check();
 await page.getByRole('combobox',{name:'Zielsammlung',exact:true}).selectOption('Vorbereitung');
 await page.getByRole('button',{name:'Auswahl prüfen',exact:true}).click();
 assert(writes.length===0,'Review does not activate');
 await page.getByRole('button',{name:'Für mich mitdenken',exact:true}).click();
 await page.getByRole('heading',{name:'Behalte meine Liefertermine im Blick.',exact:true}).waitFor();
 assert(writes.length===1&&writes[0].enabled&&writes[0].source_ids.length===2,'New personal goal uses real selected sources');
 assert(writes[0].preparation.note_collection==='Vorbereitung','Selected preparation grant persisted');
 assert(!('project_id' in writes[0]),'No synthetic project');
 items[0].next_review_at='2026-11-06T22:00:00+00:00';items[0].effective_review_at='2026-11-07T06:00:00+00:00';
 outsidePage=true;
 await page.goto(origin+'/tests/project-watch.html?personal=1&observation='+items[0].id);
 await page.getByText('Prüfung nach der Ruhezeit',{exact:false}).waitFor();
 assert(await page.locator('time').getAttribute('datetime')===items[0].effective_review_at,'Display actual review after quiet hours');
 assert(await page.getByRole('heading',{name:'Dein Thema',exact:true}).evaluate(e=>e===document.activeElement),'Editor receives focus for deep link');
 assert(await page.getByRole('textbox',{name:'Worauf soll Lumen achten?',exact:true}).inputValue()===items[0].prompt,'Direct link opens a theme outside the first page');
 items[0].budget={limit:24,remaining:0,resumes_at:'2026-11-08T06:00:00+00:00'};
 await page.reload();await page.getByText('Wartet auf Tagesbudget',{exact:true}).waitFor();
 assert(await page.locator('time').getAttribute('datetime')===items[0].budget.resumes_at,'Budget pause shows actual rolling reset');
 assert(await page.getByText('0 / 24 automatische KI-Aufträge verfügbar · letzte 24 Stunden',{exact:true}).isVisible(),'Remaining budget visible');
 outsidePage=false;

 await page.getByRole('button',{name:'Pausieren',exact:true}).click();
 await page.getByText('Pausiert · 2 Quellen',{exact:true}).waitFor();
 assert(writes.length===2&&!writes[1].enabled,'Pause preserves sources');
  items[0].sources=[];items[0].enabled=true;
  await page.getByRole('button',{name:'Anpassen',exact:true}).click();
  assert(await page.getByRole('button',{name:'Auswahl prüfen',exact:true}).isDisabled(),'Missing sources cannot be silently reactivated');
  await page.getByRole('button',{name:'Pausieren',exact:true}).click();
  await page.getByText('Pausiert · 2 Quellen',{exact:true}).waitFor();
  assert(writes.length===3&&writes[2].source_ids.includes(file.id),'Pausing retains a revoked source reference');
  await page.goto(origin+'/tests/project-watch.html?personal=1&observe_proposal=44444444-4444-4444-8444-444444444444');
  await page.waitForFunction(()=>document.querySelector('.observation-editor textarea')?.value==='Melde wichtige Änderungen.');
  assert(writes.length===3,'Opening model proposal does not activate');
  await page.getByRole('button',{name:'Auswahl prüfen',exact:true}).click();
  await page.getByRole('button',{name:'Für mich mitdenken',exact:true}).click();
  await page.waitForFunction(()=>!new URL(location.href).searchParams.has('observe_proposal'));
  assert(writes.length===4&&writes[3].interval_minutes===30,'Reviewed model proposal preserves timing');
 for(const width of [390,1024,1440])for(const theme of ['glass','graphite','atelier','midnight']){
  await page.setViewportSize({width,height:1000});await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'No overflow '+width+theme);
 }
 assert(errors.length===0,errors.join(','));return {passed:true,selectedSources:true,review:true,created:true,paused:true,noSyntheticProject:true,widths:3,themes:4,scheduledReview:true,paginatedDeepLink:true};
}
