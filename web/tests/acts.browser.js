// `screenshot(name)` is optional.
async (page, screenshot) => {
  // Heute → Lumen bleibt dran: the levels per area and the one switch of acting on its own. Turning it on asks once;
  // turning it off does not. The requests carry the revision and only the switch.
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({behavior:'wait'});
  const assert=(value,message)=>{if(!value)throw Error(message)},errors=[],puts=[];
  const levels={levels:['household','mail','calendar','tasks','notes','files'].map(area=>({area,level:'confirm',highest:area==='calendar'?'confirm':'unasked'})),
    house_service:null,houses:[],autonomous:false,revision:3};
  const step=(id,area,title,body)=>({id,area,title,state:'proposed',asked:true,error:'',created:'2026-12-09T10:00:00Z',why:['Mail von 11:31'],step:body});
  const steps=[step('a1','mail','Rechnung im Postfach verschieben',{kind:'mail_change',message_id:'m1',revision:2,action:'move',folder:'QXJjaGl2ZQ=='}),
    step('a2','mail','Mail als wichtig markieren',{kind:'mail_change',message_id:'m2',revision:1,action:'star'}),
    step('a3','tasks','Mail ins Projekt Haus legen',{kind:'project_link',project_id:'p1',revision:3,resource_kind:'mail',resource_id:'m1'}),
    step('a4','tasks','Aufgabe ins Projekt Haus',{kind:'project_task',project_id:'p1',title:'Dach prüfen'}),
    step('a5','tasks','Projekt Haus ergänzen',{kind:'project_update',project_id:'p1',revision:3,title:'Haus',notes:'Dach im Frühjahr prüfen.',archived:false})];
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.route('**/api/**',async route=>{
    const request=route.request(),path=new URL(request.url()).pathname,method=request.method();
    const send=json=>route.fulfill({json});
    if(path==='/api/acts/levels'&&method==='GET')return send(levels);
    if(path==='/api/acts/levels'&&method==='PUT'){const body=request.postDataJSON();puts.push(body);
      if('autonomous' in body)levels.autonomous=body.autonomous;levels.revision++;return send(levels);}
    if(path==='/api/notifications/feed')return send({items:[],next:null});
    if(path==='/api/notifications/count')return send({unread:0});
    if(path==='/api/vault/assistant/requests'||path==='/api/vault/assistant/catalogue')return send([]);
    if(path==='/api/acts')return send(steps);
    if(path==='/api/notifications/delivery')return send({quiet_from:22,quiet_until:7,timezone:'Europe/Zurich'});
    if(path==='/api/notifications/preferences')return send({revision:1,proactive_push:false});
    if(path==='/api/me')return send({user:{id:'40000000-0000-4000-8000-000000000001',name:'QA',csrf:'synthetic',admin:false},can_create:true});
    if(path==='/api/health')return send({worker:true});
    if(path==='/api/sync-preferences')return send({profile:{language:'de',appearance:'glass'},enabled:false,revision:0});
    if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if(path==='/api/code-library'||path==='/api/conversations'||path==='/api/project-collections')return send({items:[],next:null});
    if(['/api/tasks','/api/services','/api/services/mcp','/api/documents','/api/routines','/api/notifications'].includes(path))return send([]);
    return send({});
  });
  await page.setViewportSize({width:1440,height:1000});await page.goto(origin+'/?app=home');
  await page.getByRole('button',{name:'Lumen bleibt dran'}).click();
  const main=page.locator('#main-content');
  await main.getByRole('heading',{name:'Von sich aus handeln'}).waitFor();
  const off=main.getByRole('group',{name:'Von sich aus handeln'}).getByRole('button',{name:'Ausgeschaltet'});
  const on=main.getByRole('group',{name:'Von sich aus handeln'}).getByRole('button',{name:'Eingeschaltet'});
  assert(await off.getAttribute('aria-pressed')==='true'&&await on.getAttribute('aria-pressed')==='false','Off to begin with');
  assert(await main.getByText('Zurzeit nimmt Lumen in keinem Lauf').count()===0,'The old sentence is gone');
  // The steps of the mailbox and of a project say what they do, in one line each.
  for(const [title,line] of [['Rechnung im Postfach verschieben','Mail verschieben: Archive'],['Mail als wichtig markieren','Mail als Favorit markieren'],['Mail ins Projekt Haus legen','Mail in ein Projekt legen'],['Aufgabe ins Projekt Haus','Aufgabe in einem Projekt „Dach prüfen“'],['Projekt Haus ergänzen','Projekt ändern: „Haus“ · Dach im Frühjahr prüfen.']]){
    const card=main.locator('article',{has:page.getByRole('heading',{name:title})});
    await card.waitFor();
    assert((await card.locator('.watch-stepline').innerText())===line,title+': '+await card.innerText());
  }
  if(screenshot){
    await main.locator('article').first().scrollIntoViewIfNeeded();await screenshot('heute-schritte-1440');
    await page.setViewportSize({width:390,height:900});await main.locator('article').first().scrollIntoViewIfNeeded();await screenshot('heute-schritte-390');
    await page.setViewportSize({width:1440,height:1000});
  }

  // Turning on asks; Abbrechen changes nothing.
  await on.click();
  const dialog=page.getByRole('dialog',{name:'Lumen darf von sich aus handeln?'});
  await dialog.waitFor();
  await dialog.getByRole('button',{name:'Abbrechen'}).click();
  await dialog.waitFor({state:'hidden'});
  assert(puts.length===0&&await off.getAttribute('aria-pressed')==='true','Cancelled: nothing sent, still off');

  // Einschalten sends the switch with the revision; the page shows it on.
  await on.click();
  await dialog.getByRole('button',{name:'Einschalten'}).click();
  await dialog.waitFor({state:'hidden'});
  await page.waitForFunction(()=>[...document.querySelectorAll('[aria-label="Von sich aus handeln"] button')].some(b=>b.textContent==='Eingeschaltet'&&b.getAttribute('aria-pressed')==='true'));
  assert(puts.length===1&&puts[0].autonomous===true&&puts[0].revision===3&&Object.keys(puts[0]).sort().join()==='autonomous,revision','The switch only: '+JSON.stringify(puts));

  // Off again without asking; a level is a level request of its own and does not touch the switch.
  await off.click();
  await page.waitForFunction(()=>[...document.querySelectorAll('[aria-label="Von sich aus handeln"] button')].some(b=>b.textContent==='Ausgeschaltet'&&b.getAttribute('aria-pressed')==='true'));
  assert(puts.length===2&&puts[1].autonomous===false&&puts[1].revision===4,'Off sent once: '+JSON.stringify(puts));
  await main.getByRole('group',{name:'Notizen'}).getByRole('button',{name:'nur lesen'}).click();
  await page.waitForFunction(()=>true);
  await page.waitForTimeout(200);
  assert(puts.length===3&&!('autonomous' in puts[2])&&puts[2].levels.notes==='read','A level changes only its area: '+JSON.stringify(puts[2]));
  assert(errors.length===0,'No page errors: '+errors.join('; '));
  return 'ok';
}
