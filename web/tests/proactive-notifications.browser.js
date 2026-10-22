async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({behavior:'wait'});page.removeAllListeners('pageerror');
  const errors=[],writes=[],assert=(ok,label)=>{if(!ok)throw Error(label);};
  let preferences={proactive_push:false,revision:0};
  const now=new Date().toISOString(),items=[
    {id:1,task_id:null,title:'Neue relevante Frist',body:'Eine synthetische Frist benötigt Aufmerksamkeit.\nNur dieser Fund wird gemeldet.',proactive:true},
    {id:2,task_id:null,title:'Normale Meldung',body:'Eine normale Testmeldung.',proactive:false},
  ].map(item=>({...item,created:now,read:false,archived:false,snoozed_until:null,state_revision:0,attention:true}));
  page.on('pageerror',error=>errors.push(error.message));
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.route('**/api/**',route=>{
    const req=route.request(),path=new URL(req.url()).pathname;
    const send=json=>route.fulfill({json});
    if(req.method()!=='GET') {
      assert(path==='/api/notifications/preferences'&&req.method()==='PUT','Unexpected write');
      const body=req.postDataJSON();assert(body.revision===preferences.revision&&typeof body.proactive_push==='boolean','Revision-scoped preference');
      writes.push(body);preferences={proactive_push:body.proactive_push,revision:preferences.revision+1};return send(preferences);
    }
    if(path==='/api/me')return send({user:{id:'30000000-0000-4000-8000-000000000001',name:'Lumen QA',email:'fixture@example.test',csrf:'synthetic',admin:false},can_create:true});
    if(path==='/api/health')return send({worker:true});
    if(path==='/api/sync-preferences')return send({profile:{language:'de',appearance:'graphite'},enabled:false,revision:0});
    if(path==='/api/notifications/preferences')return send(preferences);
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
  await main.getByRole('button',{name:'Proaktiv',exact:true}).click();
  assert(await main.getByRole('heading',{name:'Normale Meldung',exact:true}).count()===0,'Filter keeps proactive only');
  assert((await main.locator('.notification-card > p').textContent()).includes('\n'),'Finding keeps structure');
  await page.goto(origin+'/?app=settings');
  await main.getByRole('button',{name:/^Benachrichtigungen/}).click();
  const toggle=main.getByRole('checkbox',{name:'Proaktive Hinweise zusätzlich aufs Handy senden',exact:true});
  const rendered=checked=>page.waitForFunction(value=>[...document.querySelectorAll('label')].some(label=>label.textContent?.includes('Proaktive Hinweise zusätzlich aufs Handy senden')&&label.querySelector('input')?.checked===value&&!label.querySelector('input')?.disabled),checked);
  await toggle.waitFor();await rendered(false);assert(!await toggle.isChecked(),'Push opt-in by default');
  await Promise.all([page.waitForResponse(r=>r.url().endsWith('/api/notifications/preferences')&&r.request().method()==='PUT'),toggle.click()]);
  await rendered(true);
  assert(preferences.proactive_push&&writes.length===1,'Opt-in saved once');
  await page.reload();await main.getByRole('button',{name:/^Benachrichtigungen/}).click();
  await rendered(true);assert(await toggle.isChecked(),'Preference survives reload');
  await Promise.all([page.waitForResponse(r=>r.url().endsWith('/api/notifications/preferences')&&r.request().method()==='PUT'),toggle.click()]);
  await page.getByRole('status').filter({hasText:'Wird gespeichert'}).waitFor({state:'hidden'});
  await rendered(false);assert(!preferences.proactive_push&&writes.length===2&&errors.length===0,'Opt-out saved, no runtime errors');
  return {passed:true,filter:true,findingBody:true,defaultOff:true,persistence:true,optOut:true,errors,writes};
}
