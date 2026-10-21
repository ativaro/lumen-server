async page => {
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private loopback fixture required');
  const assert=(value,message)=>{if(!value)throw Error(message);};
  const id='10000000-0000-4000-8000-000000000001',taskId='20000000-0000-4000-8000-000000000001',user='30000000-0000-4000-8000-000000000001';
  const entry={id,kind:'tool',title:'Lumen Angebotsprüfung',description:'Prüft ein Angebot und schlägt Verbesserungen vor.',definition:{prompt:'Prüfe das Angebot.',tool_spec:JSON.stringify({input:'Angebot',output:'Prüfliste',rules:['Nenne offene Fragen.']})},favorite:false,archived:false,project_id:null,revision:1,last_task:taskId};
  let task={id:taskId,title:'Lumen Angebot prüfen',kind:'assistant',prompt:'Prüfe das ausgewählte Angebot.',state:'running',revision:1,can_write:true,actor_id:user,created:'2026-10-21T10:00:00Z',updated:'2026-10-21T10:01:00Z',error:null,result:'## Prüfung\n\n| Position | Ergebnis |\n| --- | --- |\n| Leistung | Verständlich beschrieben |\n| Termin | Rückfrage nötig |',attachments:[]};
  const proposal={id:'40000000-0000-4000-8000-000000000001',document_id:'50000000-0000-4000-8000-000000000001',operation:'remember',title:'Lumen Angebotsnotiz',body:'Liefertermin schriftlich bestätigen.',before:{kind:'note',title:'Lumen Angebotsnotiz',body:'Liefertermin offen.',revision:1},created:task.created,task_id:taskId,state:'pending',expired:false,applied_automatically:false};
  const blocked=[],calls=[],errors=[];let approvals=0,undos=0,stops=0;
  page.setDefaultTimeout(10000);page.on('pageerror',error=>errors.push(error.message));
  await page.route('**/api/**',route=>{
    const path=new URL(route.request().url()).pathname,method=route.request().method();calls.push({path,method});
    const send=json=>route.fulfill({json});
    if(path==='/api/me')return send({user:{id:user,name:'Lumen Prüfung',email:'fixture@invalid.test',admin:false,csrf:'synthetic',desktop_app:'code'},can_create:true});
    if(path==='/api/code-library')return send({items:[entry],next:null});
    if(path==='/api/code-library/'+id)return send(entry);
    if(path==='/api/tasks/'+taskId)return send(task);
    if(path==='/api/tasks/'+taskId+'/events')return send([{id:1,kind:'task.created',created:task.created,payload:{}}]);
    if(path==='/api/tasks/'+taskId+'/tools')return send([{id:'step1',name:'lumen_notes_read',state:'completed',error:null}]);
    if(path==='/api/tasks/'+taskId+'/sources')return send({items:[],unavailable:0});
    if(path==='/api/tasks/'+taskId+'/history')return send([]);
    if(path==='/api/tasks/'+taskId+'/proposals')return send([proposal]);
    if(path==='/api/proposals/'+proposal.id+'/approve'){approvals++;proposal.state='applied';return send({});}
    if(path==='/api/proposals/'+proposal.id+'/undo'){undos++;proposal.state='undone';return send({});}
    if(path==='/api/tasks/'+taskId+'/cancel'){stops++;task={...task,state:'cancelled',revision:2};return send(task);}
    blocked.push({path,method});return route.fulfill({status:403,json:{detail:'Unexpected API outside this app fixture'}});
  });
  await page.goto(origin+'/?app=code&entry='+id+'&presentation=desktop');
  const input=page.getByRole('textbox',{name:'Neue Eingabe',exact:true});await input.fill('Mein ungesendeter Entwurf');
  await page.getByRole('button',{name:'Auftrag und Änderungen öffnen',exact:true}).click();
  const dialog=page.getByRole('dialog',{name:task.title,exact:true});await dialog.waitFor();
  await dialog.getByText('Werkzeuge',{exact:false}).first().click();await dialog.getByText('Notiz lesen',{exact:false}).waitFor();
  await dialog.getByRole('button',{name:'Genau so übernehmen',exact:true}).click();
  await dialog.getByRole('button',{name:'Änderung rückgängig machen',exact:true}).click();
  await dialog.getByText('Rückgängig gemacht',{exact:true}).waitFor();
  const images=[];
  for(const theme of ['glass','graphite','atelier','midnight'])for(const width of [320,1440]){
    await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);await page.setViewportSize({width,height:1000});
    const box=await dialog.boundingBox();assert(box&&box.x>=8&&box.x+box.width<=width-8,'Dialog clipped at '+theme+'/'+width);
    assert(await dialog.evaluate(node=>node.scrollWidth<=node.clientWidth),'Dialog contents overflow horizontally');
    await dialog.evaluate(node=>node.scrollTop=0);
    const path='output/playwright/code-task-details/'+theme+'-'+width+'.png';await page.screenshot({path,fullPage:true,animations:'disabled'});images.push(path);
  }
  await dialog.getByRole('button',{name:'Durchlauf stoppen',exact:true}).click();
  await dialog.getByText('Abgebrochen',{exact:true}).first().waitFor();
  await page.keyboard.press('Escape');await dialog.waitFor({state:'hidden'});
  assert(await input.inputValue()==='Mein ungesendeter Entwurf','Details discarded the unsent tool input');
  assert(approvals===1&&undos===1&&stops===1,'Duplicate or missing controls');
  assert(!blocked.length,JSON.stringify(blocked));assert(!errors.length,errors.join('\n'));
  return{passed:true,apiMocked:true,approvals,undos,stops,preservedInput:true,images,calls};
}
