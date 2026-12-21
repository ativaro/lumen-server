async page => {
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private loopback fixture required');
  const assert=(value,message)=>{if(!value)throw Error(message);};
  const id='10000000-0000-4000-8000-000000000001',taskId='20000000-0000-4000-8000-000000000001',user='30000000-0000-4000-8000-000000000001';
  const entry={id,kind:'tool',title:'Lumen Angebotsprüfung',description:'Prüft ein Angebot und schlägt Verbesserungen vor.',definition:{prompt:'Prüfe das Angebot.',tool_spec:JSON.stringify({input:'Angebot',output:'Prüfliste',rules:['Nenne offene Fragen.']})},favorite:false,archived:false,project_id:null,revision:1,last_task:taskId};
  let task={id:taskId,title:'Lumen Angebot prüfen',kind:'assistant',prompt:'Prüfe das ausgewählte Angebot.',state:'running',revision:1,can_write:true,actor_id:user,created:'2026-10-21T10:00:00Z',updated:'2026-10-21T10:01:00Z',error:null,result:'## Prüfung\n\n| Position | Ergebnis |\n| --- | --- |\n| Leistung | Verständlich beschrieben |\n| Termin | Rückfrage nötig |',attachments:[]};
  const proposal={id:'40000000-0000-4000-8000-000000000001',document_id:'50000000-0000-4000-8000-000000000001',operation:'remember',title:'Lumen Angebotsnotiz',body:'Liefertermin schriftlich bestätigen.',before:{kind:'note',title:'Lumen Angebotsnotiz',body:'Liefertermin offen.',revision:1,review:{reason:'Lumen zugehörige Quelle',targets:[{id:'60000000-0000-4000-8000-000000000001',title:'Lumen Lieferbedingungen',revision:1}]}},created:task.created,task_id:taskId,state:'pending',expired:false,applied_automatically:false};
  const blocked=[],calls=[],errors=[];let approvals=0,undos=0,stops=0; let holdPoll=false, oldPoll=null, heldCancel=null;
  page.setDefaultTimeout(10000);page.on('pageerror',error=>errors.push(error.message));
  await page.route('**/api/**',route=>{
    const path=new URL(route.request().url()).pathname,method=route.request().method();calls.push({path,method});
    const send=json=>route.fulfill({json});
    if(path==='/api/me')return send({user:{id:user,name:'Lumen Prüfung',email:'fixture@invalid.test',admin:false,csrf:'synthetic',desktop_app:'code',capabilities:['code']},can_create:true});
    if(path==='/api/desktop/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if(path==='/api/code-library')return send({items:[entry],next:null});
    if(path==='/api/code-library/'+id)return send(entry);
    if(path==='/api/tasks/'+taskId){ if(holdPoll){oldPoll={route,snapshot:{...task}};holdPoll=false;return;} return send(task); }
    if(path==='/api/tasks/'+taskId+'/events')return send([{id:1,kind:'task.created',created:task.created,payload:{}}]);
    if(path==='/api/tasks/'+taskId+'/tools')return send([{id:'step1',name:'lumen_notes_read',label:'Notiz lesen',state:'completed',error:null}]);
    if(path==='/api/tasks/'+taskId+'/sources')return send({items:[{id:proposal.document_id,title:'Lumen Angebotsnotiz',kind:'note',state:'current'}],unavailable:0});
    if(path==='/api/tasks/'+taskId+'/history')return send([]);
    if(path==='/api/tasks/'+taskId+'/proposals')return send([proposal]);
    if(path==='/api/proposals/'+proposal.id+'/approve'){approvals++;proposal.state='applied';return send({});}
    if(path==='/api/proposals/'+proposal.id+'/undo'){undos++;proposal.state='undone';return send({});}
    if(path==='/api/tasks/'+taskId+'/cancel'){stops++;heldCancel=route;return;}
    blocked.push({path,method});return route.fulfill({status:403,json:{detail:'Unexpected API outside this app fixture'}});
  });
  await page.goto(origin+'/?app=code&entry='+id+'&presentation=desktop');
  const input=page.getByRole('textbox',{name:'Neue Eingabe',exact:true});await input.fill('Mein ungesendeter Entwurf');
  await page.getByRole('button',{name:'Auftrag und Änderungen öffnen',exact:true}).click();
  const dialog=page.getByRole('dialog',{name:task.title,exact:true});await dialog.waitFor();
  await dialog.getByText('Belege und Laufzeitmeldungen',{exact:false}).first().click();await dialog.getByText('Notiz lesen',{exact:false}).waitFor();
  await dialog.getByRole('button',{name:'Einmal erlauben',exact:true}).click();
  await dialog.getByRole('button',{name:'Änderung zurücknehmen',exact:true}).click();
  await dialog.getByText('Zurückgenommen',{exact:true}).waitFor();
  await dialog.getByText('Kontextquellen',{exact:false}).first().click();
  await dialog.getByText('Öffne die Notiz zum Korrigieren in Lumen Notes.',{exact:true}).waitFor();
  await dialog.getByText('Warum ist das so?',{exact:true}).click();
  await dialog.getByText('Ursprung: dieser Durchlauf',{exact:true}).waitFor();
  assert(await dialog.locator('a[href]').count()===0,'Embedded review renders a blocked navigation link');
  const images=[];
  for(const theme of ['glass','graphite','atelier','midnight'])for(const width of [320,1440]){
    await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);await page.setViewportSize({width,height:1000});
    const box=await dialog.boundingBox();assert(box&&box.x>=8&&box.x+box.width<=width-8,'Dialog clipped at '+theme+'/'+width);
    assert(await dialog.evaluate(node=>node.scrollWidth<=node.clientWidth),'Dialog contents overflow horizontally');
    await dialog.evaluate(node=>node.scrollTop=0);
    const path='output/playwright/code-task-details/'+theme+'-'+width+'.png';await page.screenshot({path,fullPage:true,animations:'disabled'});images.push(path);
  }
  holdPoll=true;
  for(let i=0;!oldPoll&&i<60;i++)await page.waitForTimeout(100);
  assert(oldPoll,'Expected delayed original poll');
  await dialog.getByRole('button',{name:'Durchlauf stoppen',exact:true}).click();
  await page.keyboard.press('Escape'); assert(await dialog.isVisible(),'Escape closed during pending cancel');
  assert(await dialog.getByRole('button',{name:'Details schließen',exact:true}).isDisabled(),'Close remains enabled while cancel pending');
  assert(heldCancel,'No pending cancel route');
  task={...task,state:'cancelled',revision:2};await heldCancel.fulfill({json:task});
  await dialog.getByText('Abgebrochen',{exact:true}).first().waitFor();
  await oldPoll.route.fulfill({json:oldPoll.snapshot});
  await page.waitForTimeout(100);
  assert(await dialog.getByText('Abgebrochen',{exact:true}).first().isVisible(),'Old poll overwrote cancellation revision');
  await page.keyboard.press('Escape');await dialog.waitFor({state:'hidden'});
  assert(await input.inputValue()==='Mein ungesendeter Entwurf','Details discarded the unsent tool input');
  assert(await page.getByRole('button',{name:'Auftrag und Änderungen öffnen',exact:true}).evaluate(node=>node===document.activeElement),'Focus was not restored to opener');
  await page.getByRole('button',{name:'Auftrag und Änderungen öffnen',exact:true}).click();await dialog.waitFor();
  await dialog.getByRole('button',{name:'Details schließen',exact:true}).click();await dialog.waitFor({state:'hidden'});
  assert(await page.getByRole('button',{name:'Auftrag und Änderungen öffnen',exact:true}).evaluate(node=>node===document.activeElement),'Close button lost the opener focus');
  assert(approvals===1&&undos===1&&stops===1,'Duplicate or missing controls');
  assert(!blocked.length,JSON.stringify(blocked));assert(!errors.length,errors.join('\n'));
  await page.goto(origin+'/tests/code-task-navigation.html');
  await page.getByText('Kontextquellen',{exact:false}).first().click();
  assert(await page.getByRole('link',{name:'Öffnen / korrigieren',exact:true}).getAttribute('href')==='?app=note&note='+proposal.document_id,'Normal Notes link changed');
  await page.getByText('Warum ist das so?',{exact:true}).click();
  assert(await page.getByRole('link',{name:'Ursprünglichen Auftrag öffnen',exact:true}).getAttribute('href')==='/?task='+taskId,'Normal task link changed');
  assert(await page.getByRole('link',{name:'Lumen Lieferbedingungen',exact:true}).getAttribute('href')==='/?document=60000000-0000-4000-8000-000000000001','Normal related-note link changed');
  assert(!blocked.length,JSON.stringify(blocked));assert(!errors.length,errors.join('\n'));
  return{passed:true,apiMocked:true,approvals,undos,stops,preservedInput:true,pendingCancelGuard:true,revisionGuard:true,focusRestored:true,normalBrowserLinks:true,embeddedBlockedLinks:false,images,calls};
}
