async page => {
  // Routines: one kind, a text and a start. Create, change, run once; the requests carry only name, prompt, start and sources.
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({behavior:'wait'});
  const assert=(value,message)=>{if(!value)throw Error(message)},errors=[],posts=[],puts=[],patches=[],tests=[];
  let rows=[],next=1;
  const stamp=()=>new Date().toISOString();
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.route('**/api/**',async route=>{
    const request=route.request(),url=new URL(request.url()),path=url.pathname,method=request.method();
    const send=json=>route.fulfill({json});
    const found=rows.find(row=>path.startsWith('/api/routines/'+row.id));
    if(path==='/api/routines'&&method==='GET')return send(rows);
    if(path==='/api/routines'&&method==='POST'){
      const body=request.postDataJSON();posts.push(body);
      const row={id:'50000000-0000-4000-8000-00000000000'+next++,...body,enabled:false,revision:1,next_run:null,project_error:'',can_write:true,event_key:false,event_last:null,last_run:null,code_plan:null,code_entry_id:null};
      rows.push(row);return send(row);
    }
    if(found&&path==='/api/routines/'+found.id&&method==='PUT'){const body=request.postDataJSON();puts.push(body);Object.assign(found,body,{revision:found.revision+1});return send(found);}
    if(found&&path==='/api/routines/'+found.id&&method==='PATCH'){const body=request.postDataJSON();patches.push(body);Object.assign(found,{enabled:body.enabled,revision:found.revision+1,next_run:body.enabled&&found.trigger==='schedule'?stamp():null});return send(found);}
    if(found&&path.endsWith('/event-key')){found.event_key=true;found.revision++;return send({url:origin+'/api/routine-events/'+found.id,token:'synthetic-token'});}
    if(found&&path.endsWith('/event-test')){tests.push(path);return send({outcome:'started'});}
    if(found&&/\/(history|findings|events)$/.test(path))return send([]);
    if(path==='/api/automation-budget')return send({remaining:5,limit:8});
    if(path==='/api/notifications/delivery')return send({quiet_from:22,quiet_until:7,timezone:'Europe/Zurich'});
    if(path==='/api/me')return send({user:{id:'40000000-0000-4000-8000-000000000001',name:'QA',csrf:'synthetic',admin:false},can_create:true});
    if(path==='/api/health')return send({worker:true});
    if(path==='/api/sync-preferences')return send({profile:{language:'de',appearance:'glass'},enabled:false,revision:0});
    if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if(path==='/api/code-library'||path==='/api/conversations'||path==='/api/project-collections')return send({items:[],next:null});
    if(['/api/tasks','/api/services','/api/services/mcp','/api/documents','/api/managed-devices','/api/desktop-actions'].includes(path))return send([]);
    return send({});
  });
  await page.setViewportSize({width:1440,height:1000});await page.goto(origin+'/?app=routines');
  const main=page.locator('#main-content');
  await main.getByText('Dein Rhythmus. Deine Regeln.',{exact:true}).waitFor();

  // Create: a text and a start, saved and switched on.
  await main.getByRole('button',{name:'Neue Routine'}).click();
  await main.getByRole('button',{name:/Eigene Aufgabe/}).click();
  await main.getByLabel('Name',{exact:true}).fill('Wochenblick');
  await main.getByPlaceholder('Was soll Lumen prüfen oder erledigen?').fill('Fasse zusammen, was diese Woche erledigt wurde.');
  await main.getByRole('button',{name:'Speichern und aktivieren'}).click();
  await main.getByRole('button',{name:'Fertig, zur Routine'}).click();
  await main.getByRole('heading',{name:'Wochenblick'}).waitFor();
  assert(posts.length===1,'One create request');
  assert(!('kind' in posts[0])&&!('template' in posts[0]),'No kind and no template: '+JSON.stringify(Object.keys(posts[0])));
  assert(posts[0].name==='Wochenblick'&&posts[0].prompt.startsWith('Fasse zusammen')&&posts[0].trigger==='schedule','Text and start sent');
  assert(patches.length===1&&patches[0].enabled===true,'Switched on once');
  await main.getByText('Aktiv',{exact:false}).first().waitFor();

  // Change the text.
  await main.getByRole('button',{name:'Bearbeiten'}).click();
  await main.getByPlaceholder('Was soll Lumen prüfen oder erledigen?').fill('Fasse zusammen, was diese Woche erledigt wurde und was offen ist.');
  await main.getByRole('button',{name:'Speichern und aktivieren'}).click();
  await main.getByRole('button',{name:'Fertig, zur Routine'}).click();
  assert(puts.length===1&&puts[0].prompt.endsWith('was offen ist.')&&puts[0].revision===2,'Change sent with its revision: '+JSON.stringify(puts));
  assert(!('kind' in puts[0])&&!('template' in puts[0]),'No kind and no template on change');

  // Run once: a routine started by an event.
  await main.getByRole('button',{name:'Zurück zu den Routinen'}).click();
  await main.getByRole('button',{name:'Neue Routine'}).click();
  await main.getByRole('button',{name:/Wenn jemand klingelt/}).click();
  await main.getByRole('button',{name:'Speichern und aktivieren'}).click();
  await main.getByRole('button',{name:'Fertig, zur Routine'}).click();
  await main.getByRole('button',{name:'Routine jetzt einmal ausführen'}).click();
  assert(tests.length===1,'Run once asked the server once');
  assert(posts.length===2&&posts[1].trigger==='external','Event start sent');

  // The editor offers no kind, no ready-made report and no overview card.
  await main.getByRole('button',{name:'Zurück zu den Routinen'}).click();
  await main.getByRole('button',{name:'Neue Routine'}).click();
  const text=await main.innerText();
  for(const gone of ['Überblick','Wachdienst','Vorhaben','Auftragsart','Fertige Berichte','Art der Routine'])assert(!text.includes(gone),'Gone from the editor: '+gone);
  for(const width of [1440,1024,390]){
    await page.setViewportSize({width,height:900});
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'No horizontal overflow '+width);
  }
  assert(errors.length===0,'No browser errors: '+errors.join(','));
  return {passed:true,created:posts.length,changed:puts.length,runOnce:tests.length};
}
