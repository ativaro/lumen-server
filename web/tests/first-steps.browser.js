async page => {
  // „Erste Schritte“ on the start page: what a new server still lacks, each row leading to the page that exists.
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({behavior:'wait'});
  const assert=(value,message)=>{if(!value)throw Error(message)},errors=[];
  let admin=true,targets=[],mode='notify',codes=0,updater=true,asked=[];
  page.on('pageerror',e=>errors.push(e.message));
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.route('**/api/**',async route=>{
    const request=route.request(),path=new URL(request.url()).pathname,send=json=>route.fulfill({json});
    assert(request.method()==='GET','Nothing is written '+path);
    asked.push(path);
    if(path==='/api/me')return send({user:{id:admin?'40000000-0000-4000-8000-000000000001':'40000000-0000-4000-8000-000000000002',name:'QA',csrf:'synthetic',admin},can_create:true});
    if(path==='/api/health')return send({worker:true});
    if(path==='/api/server-backup')return send({available:updater,targets});
    if(path==='/api/server-updates')return send(updater?{available:true,manager:'docker',mode,hour:3,renews:true}:{available:false,manager:'docker'});
    if(path==='/api/security')return send({two_factor:false,codes,log:[]});
    if(path==='/api/auth/mobile/sessions')return send([]);
    if(path==='/api/notifications/feed')return send({items:[],next:null});
    if(path==='/api/notifications')return send({items:[],next:null,unread:0});
    if(path==='/api/sync-preferences')return send({profile:{language:'de',appearance:'glass'},enabled:false,revision:0});
    if(path==='/api/conversations'||path==='/api/code-library'||path==='/api/project-collections')return send({items:[],next:null});
    if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if(['/api/tasks','/api/routines','/api/services','/api/documents','/api/managed-devices','/api/desktop-actions','/api/vault/assistant/requests','/api/vault/assistant/catalogue'].includes(path))return send([]);
    return send({});
  });
  const main=page.locator('#main-content'),card=main.locator('.today-steps'),names=()=>card.locator('li strong').allInnerTexts();
  const home=async()=>{asked=[];await page.goto(origin+'/?app=home');await main.locator('.today-presence').waitFor();};
  await page.setViewportSize({width:1440,height:1000});
  await home();await card.waitFor();
  assert((await names()).join('|')==='Serversicherung einrichten|Updates von selbst installieren lassen|Wiederherstellungscode erstellen','All three: '+await names());
  assert((await card.innerText()).includes('Lumen sieht täglich zur gewählten Uhrzeit nach und installiert neue Versionen selbst.'),'What the row promises: '+await card.innerText());

  // Pictures: the start page on a computer and on a phone, light and dark.
  for(const [theme,shade] of [['atelier','hell'],['graphite','dunkel']])for(const [width,height,device] of [[1440,1000,'rechner'],[390,844,'handy']]){
    await page.setViewportSize({width,height});await page.evaluate(theme=>localStorage.setItem('lumen-appearance',theme),theme);
    await home();await card.waitFor();
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'No horizontal overflow '+device+theme);
    await page.screenshot({path:`output/playwright/first-steps-${device}-${shade}.png`,fullPage:true,animations:'disabled'});
  }
  await page.setViewportSize({width:1440,height:1000});

  // Each row leads to the page that exists for it.
  for(const [name,section,title] of [['Serversicherung einrichten','server-backup','Serversicherung'],['Updates von selbst installieren lassen','updates','Serverupdates'],['Wiederherstellungscode erstellen','security','Anmeldung und Sicherheit']]){
    await home();await card.getByRole('button',{name}).click();
    await main.getByRole('heading',{level:1,name:title}).waitFor();
    assert(new URL(page.url()).searchParams.get('section')===section,'Address of '+section+': '+page.url());
  }

  // The recovery code stands below the password: its row lands on it, on a phone too.
  for(const [width,height] of [[390,844],[1440,1000]]){
    await page.setViewportSize({width,height});await home();
    await card.getByRole('button',{name:'Wiederherstellungscode erstellen'}).click();
    const heading=main.getByRole('heading',{level:2,name:'Wiederherstellungscode',exact:true});await heading.waitFor();
    await page.waitForLoadState('networkidle');
    const at=await heading.evaluate(h=>{const r=h.getBoundingClientRect();return {top:Math.round(r.top),height:innerHeight,seen:h.contains(document.elementFromPoint(r.left+4,r.top+r.height/2))};});
    assert(at.top>=0&&at.top<at.height/2&&at.seen,'On the recovery code at '+width+': '+JSON.stringify(at));
    if(width===390)await page.screenshot({path:'output/playwright/first-steps-handy-code.png'});
    // The mark in the address belongs to this page only.
    await page.goBack();await card.waitFor();
    await card.getByRole('button',{name:'Serversicherung einrichten'}).click();
    await main.getByRole('heading',{level:1,name:'Serversicherung'}).waitFor();
    assert(!new URL(page.url()).hash,'The mark is gone: '+page.url());
  }
  await page.setViewportSize({width:1440,height:1000});

  // What is done is gone; with nothing left there is no card at all.
  targets=[{id:'t'}];await home();await card.waitFor();
  assert((await names()).join('|')==='Updates von selbst installieren lassen|Wiederherstellungscode erstellen','Backup done: '+await names());
  mode='automatic';codes=8;await home();
  await page.waitForLoadState('networkidle');
  assert(asked.includes('/api/security')&&await card.count()===0,'All done');

  // Who chose "download, I install myself" has decided: only the default is asked about.
  targets=[{id:'t'}];mode='download';codes=0;await home();await card.waitFor();
  assert((await names()).join('|')==='Wiederherstellungscode erstellen','Download chosen: '+await names());

  // A server without an update service offers neither backup nor updates.
  targets=[];mode='notify';codes=0;updater=false;await home();await card.waitFor();
  assert((await names()).join('|')==='Wiederherstellungscode erstellen','No update service: '+await names());
  updater=true;

  // One click puts all of it off, and it stays put off for this person.
  await home();await card.waitFor();
  await card.getByRole('button',{name:'Später',exact:true}).click();
  await card.waitFor({state:'detached'});
  await home();await page.waitForLoadState('networkidle');
  assert(await card.count()===0,'Stays away');

  // Who does not run the server sees only what concerns her, and the server is not asked about the rest.
  admin=false;await home();await card.waitFor();
  assert((await names()).join('|')==='Wiederherstellungscode erstellen','Not an administrator: '+await names());
  assert(!asked.includes('/api/server-backup')&&!asked.includes('/api/server-updates'),'Not asked: '+asked.join(' '));
  assert(errors.length===0,'No browser errors: '+errors.join(','));
  return {passed:true};
}
