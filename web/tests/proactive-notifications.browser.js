async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({behavior:'wait'});page.removeAllListeners('pageerror');
  let taskReads=0,language='de';const errors=[],writes=[],assert=(ok,label)=>{if(!ok)throw Error(label);};
  let preferences={revision:1,modes:{suggestion:'inbox'},timezone:'Europe/Zurich',quiet_from:22,quiet_until:7,digest_hour:8};
  const now=new Date().toISOString(),items=[
    {id:1,task_id:null,title:'Neue relevante Frist',body:'Eine **synthetische Frist** benötigt Aufmerksamkeit.\n\n[Aufgabe öffnen](/?app=inbox&area=tasks)\n\n<script>window.__noticeInjected=true</script>',proactive:true},
    {id:2,task_id:null,title:'Normale Meldung',body:'Eine normale Testmeldung.',proactive:false},
  ].map(item=>({...item,created:now,read:false,archived:false,snoozed_until:null,state_revision:0,attention:true}));
  page.on('pageerror',error=>errors.push(error.message));
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.route('**/api/**',route=>{
    const req=route.request(),path=new URL(req.url()).pathname;
    const send=json=>route.fulfill({json});
    if(req.method()!=='GET') {
      assert(path==='/api/notifications/delivery'&&req.method()==='PUT','Unexpected write');
      const body=req.postDataJSON();assert(body.revision===preferences.revision&&['inbox','immediate','digest'].includes(body.modes.suggestion),'Revision-scoped preference');
      writes.push(body);preferences={...body,revision:preferences.revision+1};return send(preferences);
    }
    if(path==='/api/me')return send({user:{id:'30000000-0000-4000-8000-000000000001',name:'Lumen QA',email:'fixture@example.test',csrf:'synthetic',admin:false},can_create:true});
    if(path==='/api/health')return send({worker:true});
    if(path==='/api/tasks'){taskReads++;assert(new URL(req.url()).searchParams.get('limit')==='50','Initial diagnostic page is bounded');return send([]);}
    if(path==='/api/sync-preferences')return send({profile:{language,appearance:'graphite'},enabled:false,revision:0});
    if(path==='/api/notifications/delivery')return send(preferences);
    if(path==='/api/notifications/feed')return send({items,next:null});
    if(path==='/api/notifications')return send({items,next:null,unread:2});
    if(path==='/api/conversations'||path==='/api/code-library')return send({items:[],next:null});
    if(path==='/api/project-collections')return send({items:[],next_offset:null});
    if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if(['/api/tasks','/api/routines','/api/services','/api/documents','/api/devices','/api/managed-devices','/api/desktop-actions','/api/vault/assistant/requests','/api/vault/assistant/catalogue'].includes(path))return send([]);
    return send({});
  });
  await page.setViewportSize({width:1440,height:1080});
  await page.goto(origin+'/?app=notifications');
  const main=page.locator('#main-content');
  await main.getByRole('heading',{name:'Neue relevante Frist',exact:true}).waitFor();
  await page.keyboard.press('Tab');await page.keyboard.press('Enter');assert(await main.evaluate(e=>e===document.activeElement),'Skip link focuses the main content');
  await main.getByRole('button',{name:'Proaktiv',exact:true}).click();
  assert(await main.getByRole('heading',{name:'Normale Meldung',exact:true}).count()===0,'Filter keeps proactive only');
  assert(await main.locator('.notification-card .answer strong').textContent()==='synthetische Frist','Result formatting renders');
  assert(await main.getByRole('link',{name:'Aufgabe öffnen',exact:true}).getAttribute('href')==='/?app=inbox&area=tasks','Result links remain usable');
  assert(await page.evaluate(()=>!window.__noticeInjected),'Result HTML cannot execute');
  await page.goto(origin+'/?app=settings');
  await main.getByRole('button',{name:'Mitteilungen und Ruhezeit',exact:true}).click();
  await main.getByText('Zustellung und Ruhezeit',{exact:true}).click();
  await main.getByText('Standard: Zeitnah kommen Chat-Nachrichten direkt an dich und mit @. Ebenso kommt, was aus deinen Fragen vom iPhone oder aus einem Browser mit eingeschalteten Mitteilungen wird: Ergebnisse, Entscheidungen, Probleme und alles, was Lumen dabei selbst meldet, auch Rückfragen und Vorschläge. Alles andere bleibt in Lumen.',{exact:true}).waitFor({timeout:3000});
  const choice=main.getByRole('combobox',{name:'Vorschläge',exact:true});
  await choice.waitFor();assert(await choice.inputValue()==='inbox','Push opt-in by default');
  await choice.selectOption('immediate');
  await main.getByRole('button',{name:'Zustellung speichern',exact:true}).click();
  await main.getByText('Zustellung gespeichert.',{exact:true}).waitFor();
  assert(preferences.modes.suggestion==='immediate'&&writes.length===1,'Opt-in saved once');
  await page.reload();
  await main.getByRole('heading',{name:'Mitteilungen und Ruhezeit',level:1,exact:true}).waitFor();
  const params=new URL(page.url()).searchParams;
  assert(params.get('app')==='settings'&&params.get('section')==='notifications','Reload keeps the notification section');
  await main.getByText('Zustellung und Ruhezeit',{exact:true}).click();
  assert(await choice.inputValue()==='immediate','Preference survives reload');
  await choice.selectOption('inbox');
  await main.getByRole('button',{name:'Zustellung speichern',exact:true}).click();
  await main.getByText('Zustellung gespeichert.',{exact:true}).waitFor();
  assert(preferences.modes.suggestion==='inbox'&&writes.length===2&&errors.length===0,'Opt-out saved, no runtime errors');
  await page.setViewportSize({width:390,height:844});
  assert(!await page.locator('.settings-sidebar').isVisible(),'Mobile group picker replaces the sidebar');
  const groups=main.getByRole('combobox',{name:'Gruppe wählen'});
  assert(await groups.inputValue()==='me','Notifications belong to Ich');
  await main.getByRole('button',{name:'Ich',exact:true}).click();
  await main.getByRole('button',{name:'Lumen QA · Konto und Darstellung',exact:true}).click();
  const title=main.getByRole('heading',{name:'Konto und Darstellung',exact:true});
  await page.waitForFunction(()=>document.querySelector('.settings-heading h1')===document.activeElement);
  assert(await title.evaluate(e=>e===document.activeElement),'Selecting a setting moves focus to its heading');
  assert(!await page.locator('.settings-sidebar').isVisible(),'Sidebar stays hidden on mobile');
  await groups.selectOption({label:'Verbindungen und Geräte'});
  await main.getByRole('button',{name:'Geräte',exact:true}).click();
  await main.locator('.device-page h1').waitFor();
  await page.waitForFunction(()=>document.querySelector('.device-page h1')===document.activeElement);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Mobile settings fit the viewport');
  for(const theme of ['graphite','glass','atelier','midnight']){
    await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);
    await page.waitForTimeout(200);
    const palette=await page.evaluate(()=>{
      const settings=document.querySelector('.settings-active');
      const search=settings.querySelector('.settings-search'),field=search.querySelector('input');
      // The search wrapper paints the field. Glass uses the approved Settings palette.
      const probe=document.createElement('span');
      probe.style.backgroundColor='var(--window)';
      probe.style.color='var(--muted)';
      settings.append(probe);
      const {backgroundColor:expected,color:muted}=getComputedStyle(probe);
      probe.remove();
      return {expected,muted,page:getComputedStyle(settings).backgroundColor,
        field:getComputedStyle(search).backgroundColor,input:getComputedStyle(field).backgroundColor,
        placeholder:getComputedStyle(field,'::placeholder').color};
    });
    assert(palette.input==='rgba(0, 0, 0, 0)','Search input must show the field background');
    assert(palette.page===palette.expected&&palette.field===palette.expected&&palette.placeholder===palette.muted,'Settings must use the '+theme+' palette: '+JSON.stringify(palette));
  }
  assert(taskReads===0,'Unrelated pages fetched the full task backlog');
  await Promise.all([page.waitForResponse(r=>new URL(r.url()).pathname==='/api/tasks'),page.goto(origin+'/?app=tasks')]);
  assert(taskReads>0,'Task diagnostics did not fetch its own list');
  // The one Mitteilung of a card's waiting changes (`acts:<run>:decision`) reads in her language.
  language='en';
  await page.addInitScript(()=>localStorage.setItem('lumen-language','en'));
  items.unshift({id:3,task_id:null,source_key:'acts:30000000-0000-4000-8000-000000000009:decision',kind:'decision',title:'2 Änderungen warten auf deine Erlaubnis',body:'Lumen schlägt das vor und wartet auf deine Erlaubnis.',
    proactive:true,created:now,read:false,archived:false,snoozed_until:null,state_revision:0,attention:true});
  await page.setViewportSize({width:1440,height:1080});
  await page.goto(origin+'/?app=notifications');
  await main.getByRole('heading',{name:'2 changes are waiting for your permission',exact:true}).waitFor({timeout:10000});
  await main.getByText('Lumen proposes this and waits for your permission.',{exact:true}).waitFor({timeout:10000});
  // One date of a repeating meeting was moved: from when to when is the program's sentence, in her language too.
  items.unshift({id:4,task_id:null,source_key:'meeting:30000000-0000-4000-8000-00000000000b',kind:'message',title:'Besprechung in „Gartenhaus“ verschoben',body:'Bisher 08.03.2027 um 09:00, neu 15.03.2027 um 10:30.',
    origin:{kind:'chat',id:'30000000-0000-4000-8000-00000000000a',meeting:'30000000-0000-4000-8000-00000000000b',moved:'2027-03-15T09:30:00Z',changed:'2027-01-02T10:00:00Z'},
    proactive:false,created:now,read:false,archived:false,snoozed_until:null,state_revision:0,attention:true});
  await page.reload();
  await main.getByText(/^Previously .*2027.*, now .*2027.*\.$/).waitFor({timeout:10000});
  return {settingsThemes:true,taskBacklogScoped:true,passed:true,filter:true,findingBody:true,defaultOff:true,persistence:true,optOut:true,skipLink:true,mobileNavigation:true,errors,writes};
}
