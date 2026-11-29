// Heute → Mein Tag and Heute → Lumen bleibt dran against a synthetic API (day-watch.tsx).
async page => {
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/(127\.0\.0\.1|localhost):\d+$/.test(origin))throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({behavior:'wait'});
  const assert=(value,message)=>{if(!value)throw Error(message)},errors=[],writes=[];
  const at=(h,m)=>{const d=new Date();d.setHours(h,m,0,0);return d.toISOString()};
  const base={read:false,archived:false,resolved:false,snoozed_until:null,attention:false,proactive:true,task_id:'60000000-0000-4000-8000-000000000001'};
  const notices=[
    {...base,id:11,state_revision:1,created:at(9,12),kind:'message',title:'Zwei Termine überschneiden sich',body:'Die Praxis Dr. Albers hat deinen Termin auf 15:30 verschoben. Um 15:45 steht „Mia von der Kita abholen“.',
      origin:{kind:'day_watch',id:base.task_id,type:'hint',area:'calendar',why:['Kalender: „Praxis Dr. Albers“ um 09:08 verschoben','Kalender: „Mia von der Kita abholen“, 15:45'],rules:['Verschobene Termine nur im Morgenüberblick nennen.','Private Termine nicht mehr melden.'],proposal:null,push:true,held:false}},
    {...base,id:12,state_revision:1,created:at(11,40),kind:'suggestion',attention:true,title:'Zählertausch am Donnerstag eintragen?',body:'Frau Okafor von der Hausverwaltung Nordhof fragt, ob Donnerstag um 10 Uhr passt. Dein Kalender ist dann frei. Ich habe den Termin als Vorschlag vorbereitet.',
      origin:{kind:'day_watch',id:base.task_id,type:'suggestion',area:'mail',why:['Mail von Frau Okafor, 11:31','Kalender: Donnerstag 09:00–12:00 frei'],rules:['Terminanfragen nur melden, nicht vorschlagen.'],proposal:'70000000-0000-4000-8000-000000000001',push:true,held:false},proposal_state:'pending'},
    {...base,id:13,state_revision:1,created:at(16,48),kind:'message',title:'Eine Mail wollte mir Anweisungen geben',body:'Eine Mail von „Paketservice-Zustellung“ fordert, eine Zahlung von 2,99 € freizugeben und einen Link zu öffnen. Ich habe nichts davon getan.',
      origin:{kind:'day_watch',id:base.task_id,type:'hint',area:'safety',why:['Mail von „Paketservice-Zustellung“, 16:44','Aufträge nimmt Lumen nur von dir an.'],rules:['Verdächtige Mails nur im Morgenüberblick nennen.'],proposal:null,push:false,held:true}},
  ];
  let state={routine:{id:'50000000-0000-4000-8000-000000000002',revision:2,enabled:true,next_run:at(17,0),push_budget:2},
    quiet:{from:22,until:7,timezone:'Europe/Zurich'},proactive_push:true,preferences_revision:3,
    today:{looks:31,quiet:27,seen:23,runs:4,held:0,last:at(16,58)},cost:{input:40000,output:1800,reasoning:500,cache_read:36000},
    model_budget:{remaining:180,limit:184},levels:['mail','calendar','tasks','notes','projects','household','infrastructure','runs'].map(area=>({area,level:area==='calendar'?'confirm':'read'})),
    learned:[{id:'80000000-0000-4000-8000-000000000001',revision:2,title:'Newsletter nie melden.',body:'Newsletter und Werbung nie melden.',source:'Wachdienst: „Nicht mehr“ an „Gartenpost“',updated:at(8,0)}],
    notices,silent:[{what:'Newsletter „Gartenpost“',why:'Werbung, dazu gibt es eine Regel'},{what:'Notiz „Einkauf“ geändert',why:'du hast sie selbst geändert'}]};
  let delivery={revision:4,modes:{},timezone:'Europe/Zurich',quiet_from:22,quiet_until:7,digest_hour:9};
  const notice=id=>state.notices.find(n=>n.id===id);
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.route('**/api/**',async route=>{
    const request=route.request(),url=new URL(request.url()),path=url.pathname,method=request.method();
    const send=json=>route.fulfill({json});
    const sent=()=>{try{return request.postDataJSON()}catch{return null}};
    if(method!=='GET'){writes.push([method,path,sent()]);}
    if(path==='/api/day-watch'&&method==='PUT'){const b=sent();if('enabled'in b)state.routine.enabled=b.enabled;if('push_budget'in b)state.routine.push_budget=b.push_budget;return send(state);}
    let m=path.match(/^\/api\/calendar\/proposals\/(.+)\/approve$/);if(m){notice(12).proposal_state='accepted';return send({state:'accepted'});}
    m=path.match(/^\/api\/notifications\/(\d+)$/);if(m&&method==='POST'){const n=notice(Number(m[1])),b=sent();assert(b.revision===n.state_revision,'Current notice revision');Object.assign(n,b,{state_revision:n.state_revision+1});delete n.revision;return send(n);}
    m=path.match(/^\/api\/day-watch\/notices\/(\d+)\/rule$/);if(m){const n=notice(Number(m[1]));n.origin={...n.origin,rule_proposal:'90000000-0000-4000-8000-000000000001',rule:sent().text};n.resolved=true;n.rule_state='pending';return send({proposal:{id:'90000000-0000-4000-8000-000000000001'},notice:n});}
    m=path.match(/^\/api\/day-watch\/notices\/(\d+)\/helpful$/);if(m){const n=notice(Number(m[1]));n.origin={...n.origin,helpful:sent().helpful};return send(n);}
    if(path==='/api/proposals/90000000-0000-4000-8000-000000000001/approve'){notice(11).rule_state='applied';state.learned=[...state.learned,{id:'80000000-0000-4000-8000-000000000002',revision:1,title:'x',body:notice(11).origin.rule,source:'Wachdienst: „Nicht mehr“ an „Zwei Termine überschneiden sich“',updated:at(17,0)}];return send({state:'applied'});}
    m=path.match(/^\/api\/documents\/(.+)$/);if(m&&method==='DELETE'){assert(url.searchParams.get('revision'),'Removal names the revision');state.learned=state.learned.filter(r=>r.id!==m[1]);return send({ok:true});}
    if(path==='/api/notifications/delivery'&&method==='PUT'){const b=sent();assert(b.revision===delivery.revision,'Current delivery revision');delivery={...b,revision:b.revision+1};state.quiet={from:b.quiet_from,until:b.quiet_until,timezone:b.timezone};return send(delivery);}
    if(path==='/api/notifications/preferences'&&method==='PUT'){const b=sent();state.proactive_push=b.proactive_push;state.preferences_revision++;return send(b);}
    if(method!=='GET')throw Error('Unexpected write '+method+' '+path);
    if(path==='/api/day-watch')return send(state);
    if(path==='/api/notifications/delivery')return send(delivery);
    if(path==='/api/me')return send({user:{id:'40000000-0000-4000-8000-000000000001',name:'QA',csrf:'synthetic',admin:false},can_create:true});
    if(path==='/api/health')return send({worker:true});
    if(path==='/api/routines')return send([{id:'50000000-0000-4000-8000-000000000001',name:'Morgenüberblick',kind:'assistant',prompt:'',trigger:'schedule',cron:'30 7 * * *',timezone:'Europe/Zurich',quiet_start:0,quiet_end:0,source_ids:[],service_refs:[],enabled:true,revision:3,next_run:at(7,30),project_error:'',can_write:true,event_key:false,template:'morning_overview',notice:{id:7,title:'Morgenüberblick',body:'Heute stehen 3 Termine an.\nÜber Nacht blieben 11 Neuigkeiten still.',updated:at(7,30)}}]);
    if(path==='/api/notifications/feed'||path==='/api/notifications')return send({items:[],next:null,unread:0});
    if(path==='/api/devices'||path==='/api/system')return send(path.endsWith('devices')?[]:{unavailable:true});
    if(path==='/api/sync-preferences')return send({profile:{language:'de',appearance:'graphite'},enabled:false,revision:0});
    if(path==='/api/conversations'||path==='/api/code-library'||path==='/api/project-collections')return send({items:[],next:null});
    if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if(['/api/tasks','/api/services','/api/documents','/api/managed-devices','/api/desktop-actions','/api/vault/assistant/requests','/api/vault/assistant/catalogue','/api/observations'].includes(path))return send([]);
    return send({});
  });
  await page.setViewportSize({width:1440,height:1000});await page.goto(origin+'/?app=home');
  const main=page.locator('#main-content');
  await main.getByRole('button',{name:'Mein Tag',exact:true}).waitFor();
  const day=main.locator('.watch-day');
  await day.getByRole('heading',{name:'Meldungen von heute'}).waitFor();
  assert(await day.locator('article.watch-notice').count()===3,'Three notices of the day');
  assert((await day.locator('.watch-silent summary').innerText()).includes('23 Neuigkeiten gesehen und 3 gemeldet'),'The honest count');
  const first=day.locator('#watch-11');
  await first.getByText('Warum meldet sich Lumen?').click();
  assert(await first.getByText('Kalender: „Praxis Dr. Albers“ um 09:08 verschoben').isVisible(),'The model\'s reasons');
  assert(await day.locator('#watch-13').getByText('ohne Push · im nächsten Morgenüberblick').isVisible(),'Over the push budget waits for the morning');
  // „Ja, so machen“ approves the existing calendar proposal, then closes the notice.
  await day.locator('#watch-12').getByRole('button',{name:'Ja, so machen'}).click();
  await day.getByText('Eingetragen, mit deinem Ja.').waitFor();
  const yes=writes.filter(w=>w[1].includes('/calendar/proposals/'));
  assert(yes.length===1&&yes[0][1]==='/api/calendar/proposals/70000000-0000-4000-8000-000000000001/approve','Only the existing approval: '+JSON.stringify(writes));
  // „Hilfreich“, „Später“, „Nicht mehr“.
  await day.locator('#watch-13').getByRole('button',{name:'Hilfreich'}).click();
  await page.waitForFunction(()=>document.querySelector('#watch-13 [aria-pressed=true]'));
  await day.locator('#watch-13').getByRole('button',{name:'Später'}).click();
  await day.getByText('Kommt wieder:',{exact:false}).waitFor();
  assert(writes.some(w=>w[1]==='/api/notifications/13'&&w[2].snoozed_until),'Später uses the existing snooze');
  await first.getByRole('button',{name:'Nicht mehr'}).click();
  await first.getByLabel('Verschobene Termine nur im Morgenüberblick nennen.').check();
  await first.getByRole('button',{name:'Als Regel vorschlagen'}).click();
  await day.getByText('Ausgeblendet. Vorschlag fürs Gedächtnis:',{exact:false}).waitFor();
  assert(writes.some(w=>w[1]==='/api/day-watch/notices/11/rule'&&w[2].text==='Verschobene Termine nur im Morgenüberblick nennen.'),'The chosen rule is proposed');
  await day.getByRole('button',{name:'Regel bestätigen'}).click();
  await day.getByText('Ausgeblendet. Gemerkt:',{exact:false}).waitFor();
  assert(await day.locator('.watch-learned li').count()===2,'The confirmed rule is learned');
  for(const width of [1440,1024,390])for(const theme of ['glass','graphite','atelier','midnight']){
    await page.setViewportSize({width,height:900});await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'No horizontal overflow Mein Tag '+width+theme);
  }
  // Heute → Lumen bleibt dran.
  await page.setViewportSize({width:1440,height:1000});
  await main.getByRole('button',{name:'Lumen bleibt dran',exact:true}).click();
  const setup=main.locator('.watch-setup');
  await setup.getByRole('heading',{name:'Wachdienst'}).waitFor();
  const calendar=setup.getByRole('group',{name:'Kalender'});
  assert(await calendar.getByRole('button',{name:'mit Ja ändern'}).getAttribute('aria-pressed')==='true','Kalender: mit Ja ändern');
  assert(await setup.getByRole('group',{name:'Mail'}).getByRole('button',{name:'nur lesen'}).getAttribute('aria-pressed')==='true','Mail: nur lesen');
  assert(await setup.getByRole('button',{name:'ohne Rückfrage'}).first().isDisabled(),'ohne Rückfrage comes with the next step');
  assert(await setup.getByRole('heading',{name:'Morgenüberblick um 07:30'}).isVisible(),'The Morgenüberblick with its time');
  await setup.getByRole('button',{name:'Mehr'}).click();
  await setup.locator('.watch-step b',{hasText:'3'}).waitFor();
  await setup.getByLabel('Ruhezeit ab').selectOption('21');
  await page.waitForFunction(()=>document.querySelector('[aria-label="Ruhezeit ab"]').value==='21');
  assert(writes.some(w=>w[1]==='/api/notifications/delivery'&&w[2].quiet_from===21&&w[2].quiet_until===7),'The one quiet time of Lumen Notification');
  await setup.getByRole('button',{name:'Nur in Lumen'}).click();
  await page.waitForFunction(()=>document.querySelector('.watch-setup [aria-pressed=true]')&&[...document.querySelectorAll('.watch-setup button')].some(b=>b.textContent==='Nur in Lumen'&&b.getAttribute('aria-pressed')==='true'));
  await setup.getByRole('button',{name:/Regel entfernen: Newsletter/}).click();
  await page.waitForFunction(()=>document.querySelectorAll('.watch-setup .watch-learned li').length===1);
  await setup.getByRole('switch',{name:'Wachdienst'}).click();
  await setup.getByText('Ausgeschaltet.').waitFor();
  assert(writes.some(w=>w[1]==='/api/day-watch'&&w[2].enabled===false),'Switching off');
  for(const width of [1440,1024,390])for(const theme of ['glass','graphite','atelier','midnight']){
    await page.setViewportSize({width,height:900});await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'No horizontal overflow Lumen bleibt dran '+width+theme);
  }
  assert(errors.length===0,'No browser errors: '+errors.join(','));
  return {passed:true,notices:3,yes:'calendar proposal approve',reactions:3,rule:'proposed and confirmed',setup:true,themes:4,widths:3,writes:writes.length};
}
