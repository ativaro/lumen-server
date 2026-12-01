async page => {
  // Heute → Lumen bleibt dran: the levels per area and the one switch of acting on its own. Turning it on asks once;
  // turning it off does not. The requests carry the revision and only the switch.
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({behavior:'wait'});
  const assert=(value,message)=>{if(!value)throw Error(message)},errors=[],puts=[];
  const levels={levels:['household','mail','calendar','tasks','notes','files'].map(area=>({area,level:'confirm',highest:area==='calendar'?'confirm':'unasked'})),
    house_service:null,houses:[],autonomous:false,revision:3};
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
    if(path==='/api/acts')return send([]);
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
