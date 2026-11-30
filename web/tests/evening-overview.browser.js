// Heute → Mein Tag and Heute → Lumen bleibt dran against a synthetic API: the Abendüberblick beside
// the Morgenüberblick in one block (Morgen | Abend), „Vorlesen“ only on a click, the evening line with
// its time before the quiet time, held notices waiting for the next overview; four themes, 1440 and 390 px.
// „Vorlesen“ plays part by part in order while the voice still works, says which part it is at, and stops on „Abbrechen“.
async (page, screenshot) => {
  const shot=async name=>{if(screenshot){await page.waitForTimeout(200);await screenshot(name);}};
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(origin))throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({behavior:'wait'});
  const assert=(value,message)=>{if(!value)throw Error(message)},errors=[],writes=[],speech=[];
  const at=(h,m,days=0)=>{const d=new Date();d.setDate(d.getDate()+days);d.setHours(h,m,0,0);return d.toISOString()};
  const evening='Heute erledigt: 2 Aufgaben von dir, dazu hat Lumen ohne Rückfrage die Notiz „Zählertausch Donnerstag“ angelegt.\nNoch offen: Das Steuerbüro Kranz wartet bis Freitag auf deine Unterlagen.\nMorgen stehen 2 Termine an, der erste um 09:30: „Zahnarzt“.\nDein Ja braucht der Termin „Zählertausch“ am Donnerstag.\nEs blieben 6 Neuigkeiten still.';
  const routine=(id,template,name,cron,enabled,next,notice)=>({id,name,kind:'assistant',prompt:'',trigger:'schedule',cron,timezone:'Europe/Zurich',source_ids:[],service_refs:[],enabled,revision:3,next_run:next,project_error:'',can_write:true,event_key:false,template,notice});
  let routines=[
    routine('50000000-0000-4000-8000-000000000001','morning_overview','Morgenüberblick','30 7 * * *',true,at(7,30,1),{id:7,title:'Morgenüberblick',body:'Heute stehen 3 Termine an.\nÜber Nacht blieben 11 Neuigkeiten still.',updated:at(7,30)}),
    routine('50000000-0000-4000-8000-000000000003','evening_overview','Abendüberblick','0 19 * * *',true,at(19,0,1),{id:8,title:'Abendüberblick',body:evening,updated:at(19,0)}),
  ];
  // The voice at work: `parts` as GET /api/tasks/…/speech tells them, `done` once the task has its file.
  let voice={ready:true,resources:true},parts={total:0,ready:0},done=false;
  const held={read:false,archived:false,resolved:false,snoozed_until:null,attention:false,proactive:true,task_id:'60000000-0000-4000-8000-000000000001',id:13,state_revision:1,created:at(16,48),kind:'message',title:'Paket kommt morgen',body:'Die Sendung kommt morgen zwischen 10 und 12 Uhr.',
    origin:{kind:'day_watch',id:'60000000-0000-4000-8000-000000000001',type:'hint',area:'mail',why:['Mail von „Paketdienst“, 16:44'],rules:[],proposal:null,push:false,held:true}};
  const watch={routine:{id:'50000000-0000-4000-8000-000000000002',revision:2,enabled:true,next_run:at(17,0),push_budget:2},quiet:{from:22,until:7,timezone:'Europe/Zurich'},proactive_push:true,preferences_revision:3,
    today:{looks:31,quiet:27,seen:23,runs:4,held:1,last:at(16,58)},cost:{input:0,output:0,reasoning:0,cache_read:0},model_budget:{remaining:180,limit:184},
    acts:{levels:[],house_service:null,houses:[],revision:3,switch:true},learned:[],notices:[held],silent:[]};
  // Silent WAVs: 0.5 s is one part, 3 s what /api/files/…/content of the finished speech task returns.
  const wav=seconds=>{const n=16000*seconds,b=new ArrayBuffer(44+n*2),v=new DataView(b),s=(o,t)=>[...t].forEach((c,i)=>v.setUint8(o+i,c.charCodeAt(0)));
    s(0,'RIFF');v.setUint32(4,36+n*2,true);s(8,'WAVEfmt ');v.setUint32(16,16,true);v.setUint16(20,1,true);v.setUint16(22,1,true);v.setUint32(24,16000,true);v.setUint32(28,32000,true);v.setUint16(32,2,true);v.setUint16(34,16,true);s(36,'data');v.setUint32(40,n*2,true);
    return Buffer.from(b);};
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.route('**/api/**',async route=>{
    const request=route.request(),url=new URL(request.url()),path=url.pathname,method=request.method();
    const send=json=>route.fulfill({json});
    const sent=()=>{try{return request.postDataJSON()}catch{return null}};
    if(path==='/api/voice/status'||path==='/api/media/speak'||path.startsWith('/api/tasks/9')||path.startsWith('/api/files/'))speech.push([method,path,sent()]);
    if(path==='/api/voice/status')return send(voice);
    if(path==='/api/media/speak'&&method==='POST')return send({id:'90000000-0000-4000-8000-000000000001',state:'queued',kind:'speech',result:'',error:null});
    if(path==='/api/tasks/90000000-0000-4000-8000-000000000001')return send(done?{id:'90000000-0000-4000-8000-000000000001',state:'completed',artifact_id:'91000000-0000-4000-8000-000000000001',error:null}:{id:'90000000-0000-4000-8000-000000000001',state:'running',error:null});
    if(path==='/api/tasks/90000000-0000-4000-8000-000000000001/speech')return send(done?{total:0,ready:0}:parts);
    let part=path.match(/^\/api\/tasks\/90000000-0000-4000-8000-000000000001\/speech\/(\d+)$/);
    if(part)return !done&&+part[1]>=1&&+part[1]<=parts.ready?route.fulfill({status:200,contentType:'audio/wav',body:wav(0.5)}):route.fulfill({status:404,json:{detail:'Dieser Abschnitt ist nicht bereit.'}});
    if(path==='/api/tasks/90000000-0000-4000-8000-000000000001/cancel'&&method==='POST')return send({ok:true});
    if(path==='/api/files/91000000-0000-4000-8000-000000000001/content')return route.fulfill({status:200,contentType:'audio/wav',body:wav(3)});
    if(path==='/api/routines'&&method==='POST'){
      const b=sent();writes.push(['POST',b]);
      if(b.template==='evening_overview'&&b.cron.split(' ')[1]>='22')return route.fulfill({status:422,json:{detail:'Der Abendüberblick liegt in deiner Ruhezeit. Wähle eine Uhrzeit davor.'}});
      const row=routine('50000000-0000-4000-8000-000000000004',b.template,b.name,b.cron,false,null,null);routines=[...routines,row];return send(row);
    }
    let m=path.match(/^\/api\/routines\/(.+)$/);
    if(m&&method==='PATCH'){const b=sent();writes.push(['PATCH',b]);routines=routines.map(r=>r.id===m[1]?{...r,enabled:b.enabled,revision:b.revision+1,next_run:b.enabled?at(19,30):null}:r);return send({ok:true});}
    if(method!=='GET')throw Error('Unexpected write '+method+' '+path);
    if(path==='/api/routines')return send(routines);
    if(path==='/api/day-watch')return send(watch);
    if(path==='/api/me')return send({user:{id:'40000000-0000-4000-8000-000000000001',name:'QA',csrf:'synthetic',admin:false},can_create:true});
    if(path==='/api/health')return send({worker:true});
    if(path==='/api/notifications/feed'||path==='/api/notifications')return send({items:[],next:null,unread:0});
    if(path==='/api/devices'||path==='/api/system')return send(path.endsWith('devices')?[]:{unavailable:true});
    if(path==='/api/sync-preferences')return send({profile:{language:'de',appearance:'glass'},enabled:false,revision:0});
    if(path==='/api/conversations'||path==='/api/code-library'||path==='/api/project-collections')return send({items:[],next:null});
    if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if(['/api/tasks','/api/services','/api/services/mcp','/api/documents','/api/managed-devices','/api/desktop-actions','/api/vault/assistant/requests','/api/vault/assistant/catalogue'].includes(path))return send([]);
    return send({});
  });
  await page.setViewportSize({width:1440,height:1000});await page.goto(origin+'/?app=home');
  const block=page.locator('#main-content .morning-overview');
  // The newer overview comes first: in the evening, the Abendüberblick.
  await block.getByRole('heading',{name:'Abendüberblick · 19:00',exact:true}).waitFor();
  assert(await block.locator('li').count()===5,'One line per sentence line');
  const pick=block.getByRole('group',{name:'Überblick wählen'});
  assert(await pick.getByRole('button',{name:'Abend',exact:true}).getAttribute('aria-pressed')==='true','Abend is chosen');
  // The held notice waits for the overview that comes next: tomorrow 07:30 before tomorrow 19:00.
  const day=page.locator('#main-content .watch-day');
  await day.getByText('ohne Push · im nächsten Morgenüberblick').waitFor();
  routines=routines.map(r=>r.template==='evening_overview'?{...r,next_run:at(19,0)}:r);
  await page.reload();
  await day.getByText('ohne Push · im nächsten Abendüberblick').waitFor();
  assert(await day.getByText('warten still auf den nächsten Abendüberblick.',{exact:false}).isVisible(),'The side column names the Abendüberblick');
  // Nothing speaks by itself: neither loading, switching nor waiting asks for the voice.
  await pick.getByRole('button',{name:'Morgen',exact:true}).click();
  await block.getByRole('heading',{name:'Morgenüberblick · 07:30',exact:true}).waitFor();
  await pick.getByRole('button',{name:'Abend',exact:true}).click();
  await block.getByRole('heading',{name:'Abendüberblick · 19:00',exact:true}).waitFor();
  await page.waitForTimeout(1500);
  assert(speech.length===0,'No voice request before the click: '+JSON.stringify(speech));
  assert(await block.locator('audio').count()===0,'No player before the click');
  for(const [theme,word] of [['glass','glas'],['graphite','graphit'],['atelier','atelier'],['midnight','mitternacht']])for(const width of [1440,390]){
    await page.setViewportSize({width,height:width===390?844:900});await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);
    await block.scrollIntoViewIfNeeded();
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'No horizontal overflow '+width+theme);
    const box=await block.boundingBox();assert(box&&box.x>=0&&box.x+box.width<=width,'Block fits '+width+theme);
    assert(await block.locator('li').evaluateAll(rows=>rows.every(row=>row.scrollWidth<=row.clientWidth+1)),'Every line wraps '+width+theme);
    await shot('abend-'+word+'-'+width);
  }
  await page.setViewportSize({width:1440,height:1000});await page.evaluate(()=>document.documentElement.dataset.theme='glass');
  // Without the local voice the click explains where it is installed and sends nothing.
  voice={ready:false,resources:true};
  await block.getByRole('button',{name:'Vorlesen',exact:true}).click();
  await block.getByRole('alert').getByText('Vorlesen braucht die lokale Stimme',{exact:false}).waitFor();
  assert(!speech.some(([, path])=>path==='/api/media/speak'),'Nothing is sent without the voice');
  // With it, the click sends exactly the shown text. While the voice works the block says which part it
  // computes and that this takes time; „Abbrechen“ ends the task and nothing sounded.
  voice={ready:true,resources:true};
  const heard=()=>speech.filter(([,path])=>/\/speech\/\d+$/.test(path)).map(([,path])=>+path.split('/').pop());
  const cancels=()=>speech.filter(([method,path])=>method==='POST'&&path.endsWith('/cancel')).length;
  parts={total:3,ready:0};
  await block.getByRole('button',{name:'Vorlesen',exact:true}).click();
  await block.getByRole('status').getByText('Lumen berechnet Abschnitt 1 von 3 …',{exact:true}).waitFor();
  await block.getByText('Jeder Abschnitt spielt, sobald er berechnet ist.',{exact:false}).waitFor();
  assert(await block.locator('audio[controls]').count()===0,'No player controls while nothing is ready');
  for(const [theme,word] of [['glass','glas'],['graphite','graphit'],['atelier','atelier'],['midnight','mitternacht']])for(const width of [1440,390]){
    await page.setViewportSize({width,height:width===390?844:900});await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);
    await block.scrollIntoViewIfNeeded();
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'No horizontal overflow while waiting '+width+theme);
    const box=await block.boundingBox();assert(box&&box.x>=0&&box.x+box.width<=width,'Waiting block fits '+width+theme);
    await shot('vorlesen-wartet-'+word+'-'+width);
  }
  await page.setViewportSize({width:1440,height:1000});await page.evaluate(()=>document.documentElement.dataset.theme='glass');
  await block.getByRole('button',{name:'Abbrechen',exact:true}).click();
  await block.getByRole('button',{name:'Vorlesen',exact:true}).waitFor();
  assert(cancels()===1,'Abbrechen cancels the task');
  parts={total:3,ready:3};
  await page.waitForTimeout(1500);
  assert(heard().length===0&&await block.locator('audio').count()===0,'Nothing sounds after Abbrechen: '+JSON.stringify(heard()));
  // A new click: the first part sounds as soon as it is ready, then the next ones in order, also when two
  // become ready at once; the finished file takes over where the parts ended, with the browser's controls.
  speech.length=0;parts={total:3,ready:0};
  await block.getByRole('button',{name:'Vorlesen',exact:true}).click();
  await block.getByRole('status').getByText('Lumen berechnet Abschnitt 1 von 3 …',{exact:true}).waitFor();
  parts={total:3,ready:1};
  await block.getByRole('status').getByText('Lumen liest Abschnitt 1 von 3 vor',{exact:true}).waitFor();
  await block.getByRole('status').getByText('Lumen berechnet Abschnitt 2 von 3 …',{exact:true}).waitFor();
  assert(await block.getByText('Jeder Abschnitt spielt, sobald er berechnet ist.',{exact:false}).count()===0,'The waiting hint ends with the first sound');
  parts={total:3,ready:3};
  await block.getByRole('status').getByText('Lumen liest Abschnitt 3 von 3 vor',{exact:true}).waitFor();
  done=true;
  await block.locator('audio[controls]').waitFor();
  assert(JSON.stringify(heard())==='[1,2,3]','Each part once and in order: '+JSON.stringify(heard()));
  assert(await block.locator('audio').evaluate(audio=>audio.currentTime>=1.4),'The file goes on after the three parts');
  const spoken=speech.find(([method,path])=>method==='POST'&&path==='/api/media/speak');
  assert(spoken&&spoken[2].text===evening&&spoken[2].language==='de'&&spoken[2].idempotency_key,'The shown text goes to the voice once: '+JSON.stringify(spoken));
  assert(speech.filter(([method,path])=>method==='POST'&&path==='/api/media/speak').length===1,'One speech task per click');
  assert(cancels()===0&&writes.length===0,'Reading aloud to the end cancels nothing and changes no routine');
  for(const width of [1440,390]){
    await page.setViewportSize({width,height:width===390?844:900});await block.scrollIntoViewIfNeeded();
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'No horizontal overflow with the player '+width);
    await shot('vorlesen-'+width);
  }
  // Heute → Lumen bleibt dran: one line per overview; the evening time lies before the quiet time.
  routines=routines.filter(r=>r.template!=='evening_overview');
  await page.setViewportSize({width:1440,height:1000});await page.reload();
  const main=page.locator('#main-content');
  await main.getByRole('button',{name:'Lumen bleibt dran',exact:true}).click();
  const setup=main.locator('.watch-setup');
  const line=setup.locator('.watch-line').filter({has:page.getByRole('switch',{name:'Abendüberblick',exact:true})});
  await line.waitFor();
  assert(await setup.getByRole('switch',{name:'Morgenüberblick',exact:true}).isChecked(),'The Morgenüberblick stays on');
  const time=line.getByLabel('Abendüberblick: Uhrzeit');
  assert(await time.inputValue()==='19:00','19:00 is suggested');
  await time.fill('22:30');
  await line.getByRole('switch',{name:'Abendüberblick',exact:true}).click();
  await setup.getByRole('alert').getByText('Der Abendüberblick liegt in deiner Ruhezeit',{exact:false}).waitFor();
  await time.fill('19:30');
  await line.getByRole('switch',{name:'Abendüberblick',exact:true}).click();
  await setup.getByRole('heading',{name:'Abendüberblick um 19:30',exact:true}).waitFor();
  const posted=writes.filter(([w])=>w==='POST').map(([,b])=>b);
  assert(posted.length===2&&posted[1].template==='evening_overview'&&posted[1].cron==='30 19 * * *'&&posted[1].kind==='assistant'&&posted[1].prompt==='','Switching on creates the prepared routine at the chosen time');
  assert(writes.some(([w,b])=>w==='PATCH'&&b.enabled===true),'Switching on enables it');
  await line.getByRole('switch',{name:'Abendüberblick',exact:true}).click();
  await setup.getByRole('heading',{name:'Abendüberblick',exact:true}).waitFor();
  assert(writes.some(([w,b])=>w==='PATCH'&&b.enabled===false),'Switching off');
  for(const [theme,word] of [['glass','glas'],['graphite','graphit'],['atelier','atelier'],['midnight','mitternacht']])for(const width of [1440,390]){
    await page.setViewportSize({width,height:width===390?844:900});await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);
    await line.scrollIntoViewIfNeeded();
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'No horizontal overflow Lumen bleibt dran '+width+theme);
    await shot('dran-'+word+'-'+width);
  }
  // Routinen → Neue Routine: the same prepared routine as a template, without an instruction of its own.
  await page.setViewportSize({width:1440,height:1000});await page.evaluate(()=>document.documentElement.dataset.theme='glass');
  await page.goto(origin+'/?app=routines');
  await main.getByRole('button',{name:'Neue Routine',exact:true}).click();
  await main.getByRole('button',{name:/^Zeitplan\s*Abendüberblick/}).click();
  await main.getByText('Die Uhrzeit liegt vor deiner Ruhezeit.',{exact:false}).waitFor();
  assert(await main.locator('#routine-flow-prompt').count()===0,'No instruction for the prepared routine');
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'No horizontal overflow on Routinen');
  await shot('routine-vorlage-1440');
  assert(errors.length===0,'No browser errors: '+errors.join(','));
  return {passed:true,evening:true,pick:true,held:true,quietBeforeClick:true,voiceMissing:true,readAloud:true,partsInOrder:true,cancel:true,setup:true,template:true,themes:4,widths:2,writes:writes.length};
}
