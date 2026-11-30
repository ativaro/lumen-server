async (page, screenshot) => {
  const shot=async name=>{if(screenshot){await page.waitForTimeout(200);await screenshot(name);}};
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(origin))throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({behavior:'wait'});
  const assert=(value,message)=>{if(!value)throw Error(message)},errors=[],writes=[];
  const now=new Date().toISOString();
  const body='Heute stehen 3 Termine an; Abstimmung und Zahnarzt überschneiden sich um 09:30.\nDie Hausverwaltung möchte bis Mittwoch einen Termin für den Zählertausch.\nÜber Nacht blieben 9 Neuigkeiten still.';
  let routines=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.route('**/api/**',async route=>{
    const request=route.request(),url=new URL(request.url()),path=url.pathname,method=request.method();
    const send=json=>route.fulfill({json});
    if(path==='/api/routines'&&method==='POST'){
      const sent=request.postDataJSON();writes.push(['POST',sent]);
      const row={...sent,id:'50000000-0000-4000-8000-000000000001',revision:1,enabled:false,next_run:null,can_write:true,notice:null};
      routines=[row];return send(row);
    }
    if(path.startsWith('/api/routines/')&&method==='PUT'){
      const sent=request.postDataJSON();writes.push(['PUT',sent]);
      assert(sent.revision===routines[0].revision,'Current revision required');
      routines=[{...routines[0],...sent,revision:sent.revision+1,enabled:false}];return send(routines[0]);
    }
    if(path.startsWith('/api/routines/')&&method==='PATCH'){
      const sent=request.postDataJSON();writes.push(['PATCH',sent]);
      assert(sent.revision===routines[0].revision,'Current revision required for the switch');
      routines=[{...routines[0],enabled:sent.enabled,revision:sent.revision+1,next_run:new Date(Date.now()+864e5).toISOString()}];return send(routines[0]);
    }
    if(method!=='GET')throw Error('Unexpected write '+method+' '+path);
    if(path==='/api/day-watch')return send({routine:null,quiet:{from:22,until:7,timezone:'Europe/Zurich'},proactive_push:false,preferences_revision:0,today:{looks:0,quiet:0,seen:0,runs:0,held:0,last:null},cost:{input:0,output:0,reasoning:0,cache_read:0},model_budget:{remaining:94,limit:96},acts:{levels:[],house_service:null,houses:[],revision:0,switch:false},learned:[],notices:[],silent:[],initiatives:[]});
    if(path==='/api/me')return send({user:{id:'40000000-0000-4000-8000-000000000001',name:'QA',csrf:'synthetic',admin:false},can_create:true});
    if(path==='/api/health')return send({worker:true});
    if(path==='/api/routines')return send(routines);
    if(path==='/api/notifications/7/context')return send({prompt:'Besprich mit mir diese ausgewählte Lumen-Mitteilung. Morgenüberblick',parent_id:null,origin:{}});
    if(path==='/api/notifications/feed'||path==='/api/notifications')return send({items:[],next:null,unread:0});
    if(path==='/api/devices'||path==='/api/system')return send(path.endsWith('devices')?[]:{unavailable:true});
    if(path==='/api/sync-preferences')return send({profile:{language:'de',appearance:'glass'},enabled:false,revision:0});
    if(path==='/api/conversations'||path==='/api/code-library'||path==='/api/project-collections')return send({items:[],next:null});
    if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if(['/api/tasks','/api/services','/api/documents','/api/managed-devices','/api/desktop-actions','/api/vault/assistant/requests','/api/vault/assistant/catalogue'].includes(path))return send([]);
    return send({});
  });
  await page.setViewportSize({width:1440,height:1000});await page.goto(origin+'/?app=home');
  const block=page.locator('#main-content .morning-overview');
  await block.getByRole('heading',{name:'Morgenüberblick',exact:true}).waitFor();
  const time=block.getByLabel('Uhrzeit');
  assert(await time.inputValue()==='07:30','07:30 is suggested');
  await time.fill('07:15');
  await block.getByRole('button',{name:'Einschalten',exact:true}).click();
  await block.getByText('Eingeschaltet. Der erste Überblick kommt',{exact:false}).waitFor();
  const [created,enabled]=writes;
  assert(created&&enabled,'Writes after switching on: '+JSON.stringify(writes));
  assert(created[0]==='POST'&&created[1].cron==='15 7 * * *'&&created[1].template==='morning_overview'&&created[1].prompt===''&&created[1].kind==='assistant','Switching on creates the prepared routine at the chosen time');
  assert(enabled[0]==='PATCH'&&enabled[1].enabled===true,'Switching on enables it');
  routines=[{...routines[0],notice:{id:7,title:'Morgenüberblick',body,updated:now}}];
  await page.reload();
  await block.getByRole('heading',{name:'Morgenüberblick · 07:15',exact:true}).waitFor();
  assert(await block.locator('li').count()===3,'One line per sentence line');
  assert((await block.locator('li').last().innerText()).includes('blieben 9 Neuigkeiten still'),'What stayed quiet is shown');
  await block.getByRole('button',{name:'Uhrzeit ändern',exact:true}).click();
  await block.getByLabel('Uhrzeit').fill('06:45');
  await block.getByRole('button',{name:'Speichern',exact:true}).click();
  await block.getByRole('heading',{name:'Morgenüberblick · 06:45',exact:true}).waitFor();
  const [put,again]=writes.slice(2);
  assert(put&&again,'Writes after the time change: '+JSON.stringify(writes));
  assert(put[0]==='PUT'&&put[1].cron==='45 6 * * *'&&put[1].template==='morning_overview','The time changes the same routine');
  assert(again[0]==='PATCH'&&again[1].enabled===true,'An edit keeps it switched on');
  for(const width of [1440,1024,390])for(const theme of ['glass','graphite','atelier','midnight']){
    await page.setViewportSize({width,height:900});await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'No horizontal overflow '+width+theme);
    const box=await block.boundingBox();assert(box&&box.x>=0&&box.x+box.width<=width,'Block fits '+width+theme);
  }
  // A person with systems in the Infrastruktur app reads them in the same overview, line by line as Lumen wrote it.
  const infra='Der Störfall „Mailserver nimmt keine Mails an“ an mail-01 ist noch offen; zuletzt hat Lumen um 03:16 den Dienst neu gestartet, der Abschlussbericht zu „Platte voll“ liegt in Notes.\nSeit gestern liefen 2 Prüfungen: nas-01 ist in Ordnung, fw-01 antwortete nicht in der Frist.\n„Belegt“ an nas-01 liegt seit 05:12 über der Schwelle, 93 % statt höchstens 90 %; Lumen hat nachgesehen.\nAn fw-01 stieg „Regeln“ von 86 auf 87, ohne dass Lumen dort etwas geändert hat.\nDer Plan „Dienst neu starten“ für nas-01 wartet bis 07:40 auf dein Ja in der Infrastruktur-App.\nDas Zertifikat auf infra-test3.lumen-staging.svc.cluster.local endet in 12 Tagen.\n'+body;
  routines=[{...routines[0],notice:{id:7,title:'Morgenüberblick',body:infra,updated:now}}];
  await page.setViewportSize({width:1440,height:1000});await page.reload();
  await block.getByText('wartet bis 07:40 auf dein Ja',{exact:false}).waitFor();
  assert(await block.locator('li').count()===9,'One line per line, infrastructure included');
  for(const [theme,word] of [['glass','glas'],['graphite','graphit'],['atelier','atelier'],['midnight','mitternacht']])for(const width of [1440,390]){
    await page.setViewportSize({width,height:width===390?844:900});await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);
    await block.scrollIntoViewIfNeeded();
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'No horizontal overflow with infrastructure '+width+theme);
    assert(await block.locator('li').evaluateAll(rows=>rows.every(row=>row.scrollWidth<=row.clientWidth+1)),'Every line wraps '+width+theme);
    await shot('morgen-infra-'+word+'-'+width);
  }
  await page.setViewportSize({width:1440,height:1000});
  await block.getByRole('button',{name:'Mit Lumen besprechen',exact:true}).click();
  await page.waitForURL(/app=conversations/);
  assert((await page.locator('.conversation-composer textarea').inputValue()).includes('Morgenüberblick'),'The discussion starts from the overview');
  assert(writes.length===4,'Discussing writes nothing');
  assert(errors.length===0,'No browser errors: '+errors.join(','));
  return {passed:true,suggested:'07:30',created:true,shown:true,timeChanged:true,infrastructure:true,discussion:true,themes:4,widths:3,writes:writes.length};
}
