async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({behavior:'wait'});page.removeAllListeners('pageerror');
  let taskReads=0;const errors=[],writes=[],assert=(ok,label)=>{if(!ok)throw Error(label);};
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
    if(path==='/api/sync-preferences')return send({profile:{language:'de',appearance:'graphite'},enabled:false,revision:0});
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
  await main.getByRole('button',{name:/^Benachrichtigungen/}).click();
  await main.getByText('Zustellung und Ruhezeiten',{exact:true}).click();
  const choice=main.getByRole('combobox',{name:'Vorschläge',exact:true});
  await choice.waitFor();assert(await choice.inputValue()==='inbox','Push opt-in by default');
  await choice.selectOption('immediate');
  await main.getByRole('button',{name:'Zustellung speichern',exact:true}).click();
  await main.getByText('Zustellung gespeichert.',{exact:true}).waitFor();
  assert(preferences.modes.suggestion==='immediate'&&writes.length===1,'Opt-in saved once');
  await page.reload();await main.getByRole('button',{name:/^Benachrichtigungen/}).click();
  await main.getByText('Zustellung und Ruhezeiten',{exact:true}).click();
  assert(await choice.inputValue()==='immediate','Preference survives reload');
  await choice.selectOption('inbox');
  await main.getByRole('button',{name:'Zustellung speichern',exact:true}).click();
  await main.getByText('Zustellung gespeichert.',{exact:true}).waitFor();
  assert(preferences.modes.suggestion==='inbox'&&writes.length===2&&errors.length===0,'Opt-out saved, no runtime errors');
  await page.setViewportSize({width:390,height:844});
  assert(!await page.locator('.settings-sidebar').isVisible(),'Mobile categories initially collapsed');
  await page.locator('.settings-mobile-navigation').click();
  await main.getByRole('button',{name:'Allgemein',exact:true}).click();
  const title=main.getByRole('heading',{name:'Allgemein',exact:true});
  await page.waitForFunction(()=>document.querySelector('.settings-heading h1')===document.activeElement);
  assert(await title.evaluate(e=>e===document.activeElement),'Selecting a setting moves focus to its heading');
  assert(!await page.locator('.settings-sidebar').isVisible(),'Selecting a setting closes mobile navigation');
  await page.locator('.settings-mobile-navigation').click();
  await main.getByRole('button',{name:'Geräte',exact:true}).click();
  await main.locator('.device-workspace h1').waitFor();
  await page.waitForFunction(()=>document.querySelector('.device-workspace h1')===document.activeElement);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Mobile settings fit the viewport');
  for(const theme of ['graphite','glass','atelier','midnight']){
    await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);
    await page.waitForTimeout(200);
    const palette=await page.evaluate(()=>{
      const probe=document.createElement('span');probe.style.backgroundColor='var(--window)';document.body.append(probe);
      const expected=getComputedStyle(probe).backgroundColor;probe.style.color='var(--muted)';const muted=getComputedStyle(probe).color;probe.remove();
      const field=document.querySelector('.settings-layout input:not([type=checkbox])');return {expected,muted,page:getComputedStyle(document.querySelector('.settings-active')).backgroundColor,field:getComputedStyle(field).backgroundColor,placeholder:getComputedStyle(field,'::placeholder').color};
    });
    assert(palette.page===palette.expected&&palette.field===palette.expected&&palette.placeholder===palette.muted,'Settings must use the '+theme+' palette: '+JSON.stringify(palette));
  }
  assert(taskReads===0,'Unrelated pages fetched the full task backlog');
  await Promise.all([page.waitForResponse(r=>new URL(r.url()).pathname==='/api/tasks'),page.goto(origin+'/?app=tasks')]);
  assert(taskReads>0,'Task diagnostics did not fetch its own list');
  return {settingsThemes:true,taskBacklogScoped:true,passed:true,filter:true,findingBody:true,defaultOff:true,persistence:true,optOut:true,skipLink:true,mobileNavigation:true,errors,writes};
}
