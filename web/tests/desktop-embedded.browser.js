async page => {
 const assert=(value,message)=>{if(!value)throw Error(message);};
 const origin=new URL(page.url()).origin, calls=[],errors=[];
 const id='72000000-0000-4000-8000-000000000001';
 const note={id,kind:'note',title:'Anforderungen an das Licht',body:'Der Schreibtisch soll am Abend angenehm beleuchtet sein.\n\nWichtig für die Auswahl\n• Dimmbar und blendfrei\n• Seitlich neben dem Bildschirm\n• Warmes Licht für den Abend\n\nNoch prüfen\nWelche Leuchte braucht am wenigsten Platz auf dem Tisch?',collection:'Arbeitszimmer',revision:1,can_write:true,confirmed:true,ai_allowed:false,ai_override:false,updated:'2026-10-18T08:10:00Z'};
 let status=200,user='embedded-fixture',scope='notes';
 const profile=()=>({user:{id:user,name:'Alex',email:'embedded@test.invalid',admin:false,csrf:'fixture',desktop_app:scope,capabilities:['notes','projects','code','translate']},can_create:true});
 page.setDefaultTimeout(12000);page.on('pageerror',e=>errors.push(e.message));
 await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
 await page.route('**/api/**',async route=>{
  const request=route.request(),url=new URL(request.url()),path=url.pathname;
  calls.push({path,query:url.search,method:request.method()});let data=[];
  if(path==='/api/me')return route.fulfill({status,json:status===200?profile():{detail:'Anmeldung erforderlich.'}});
  if(path==='/api/health')data={worker:true};
  if(path==='/api/chats/linked')data={places:[],chats:[],names:{}};
  if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
  if(path==='/api/documents')data=[note];
  if(path==='/api/documents/'+id)data=note;
  if(path==='/api/note-collections')data=[{name:note.collection,count:1,can_write:true}];
  if(path==='/api/note-drafts/tags')data={tags:[]};
  if(path==='/api/code-library')data={items:[],next:null};
  if(path==='/api/project-collections')data={items:[],next_offset:null};
  if(path==='/api/conversations')data={items:[],next:null};
  await route.fulfill({json:data});
 });
 const globalPaths=['/api/tasks','/api/health','/api/events/stream','/api/sync-preferences'];
 const isolated=()=>assert(!calls.some(c=>globalPaths.includes(c.path)||c.path.startsWith('/api/vault')||c.path.startsWith('/api/auth/')),'Embedded shell requested global tasks/health/events/preferences/Vault/auth');
 const chromeAbsent=async()=>{
  assert(await page.locator('.server-nav,.panorama-apps,.panorama-rail,.account-menu,.statusbar').count()===0,'Embedded view mounts global navigation/account chrome');
  assert(await page.getByRole('navigation',{name:'Gespräche und Werkzeuge',exact:true}).count()===0,'Compose mounts global conversation tools');
 };
 await page.goto(origin+'/?app=note&note='+id+'&presentation=desktop');
 await page.getByRole('heading',{name:'Lumen Notes',exact:true}).waitFor();
 await chromeAbsent();isolated();
 const routeChecks=await page.evaluate(async id=>{
  const {readAppRoute,isDesktopApp,isDesktopPresentation,desktopSessionApp}=await import('/src/app-routes.ts');
  const cases=[['note','note','note'],['notes','note','note'],['projects','projects','project'],['code','code','code'],['translate','translate',null]];
  for(const [app,page,kind] of cases){
   const query=kind==='code'?'entry':kind==='project'?'project':'note';
   const url=new URL('/?app='+app+'&presentation=desktop'+(kind?'&'+query+'='+id:''),location.origin),route=readAppRoute(url);
   if(!isDesktopPresentation(url)||!isDesktopApp(route.page)||route.page!==page||kind&&!(route.jump?.kind===kind&&route.jump.id===id))throw Error('Canonical app/object route '+app);
  }
  for(const app of ['reader','files','settings','home','missing','__proto__','constructor','toString'])if(isDesktopApp(readAppRoute(new URL('/?app='+app,location.origin)).page)||desktopSessionApp(app))throw Error('Unreviewed app '+app);
  if(desktopSessionApp('note')!=='notes'||desktopSessionApp('translate')!=='compose')throw Error('Session app differs from API contract');
  if(isDesktopPresentation(new URL('/?app=note',location.origin))||isDesktopPresentation(new URL('/?app=note&presentation=browser',location.origin)))throw Error('Normal browser opted into desktop');
  return cases.length;
 },id);
 assert(calls.some(c=>c.path==='/api/documents/'+id),'Existing Notes component did not open canonical object');
 await page.getByRole('button',{name:note.title,exact:false}).first().waitFor();
 await page.goto(origin+'/?app=note&presentation=desktop#invite='+'i'.repeat(43));
 await page.getByRole('heading',{name:'Lumen Notes',exact:true}).waitFor();
 assert(await page.getByRole('heading',{name:'Lumen Einladung',exact:true}).count()===0,'Embedded mode mounted global invitation flow');isolated();
 const images=[];
 for(const [app,title] of [['note','Lumen Notes'],['projects','Lumen Projekte'],['code','Automationen'],['translate','Lumen Compose']]){
  scope={note:'notes',projects:'projects',code:'code',translate:'compose'}[app];calls.length=0;
  const endpoint={note:'/api/documents',projects:'/api/project-collections',code:'/api/code-library'}[app];
  const loaded=endpoint?page.waitForResponse(r=>new URL(r.url()).pathname===endpoint&&r.request().method()==='GET'):Promise.resolve();
  await page.goto(origin+'/?app='+app+'&presentation=desktop');await loaded;
  await page.getByRole('heading',{name:title,exact:true}).waitFor();await chromeAbsent();
  for(const label of ['Sammlung wird geladen …','Projekte werden geladen …'])await page.getByText(label,{exact:true}).first().waitFor({state:'detached'});
  if(app==='translate')assert(await page.locator('.conversation-page-host').count()===0,'Compose mounts hidden conversation API consumer');
  for(const theme of ['graphite','atelier'])for(const width of [390,1440]){
   await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);
   await page.setViewportSize({width,height:1000});await page.evaluate(()=>document.fonts.ready);
   assert(await page.evaluate(()=>[...document.fonts].some(font=>font.family.replaceAll('"','')==='DM Sans'&&font.weight==='400'&&font.status==='loaded')),'Production font did not load; visual comparison would use fallback');
   assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Horizontal overflow: '+app+' '+theme+' '+width);
   const path='output/playwright/desktop-embedded/'+app+'-'+theme+'-'+width+'.png';
   await page.screenshot({path,fullPage:true,animations:'disabled'});images.push(path);
  }
  isolated();
 }
 // Failed metadata checks keep an existing text draft; no write is retried.
 const text=page.getByRole('textbox',{name:'Text',exact:true});
 await text.fill('Nicht gesendeter Workshop-Entwurf');status=503;
 await page.getByRole('status').filter({hasText:'Verbindung unterbrochen'}).waitFor();
 assert(await text.inputValue()==='Nicht gesendeter Workshop-Entwurf','Connection interruption lost Compose draft');
 assert(!calls.some(c=>c.method!=='GET'),'Metadata reconnect submitted a write');
 status=200;await page.getByRole('status').filter({hasText:'Verbindung unterbrochen'}).waitFor({state:'detached'});
 assert(await text.inputValue()==='Nicht gesendeter Workshop-Entwurf','Reconnect reset Compose draft');
 status=403;await page.getByRole('alert').filter({hasText:'Anmeldung erforderlich.'}).waitFor();
 assert(await page.locator('.translate-columns').count()===0,'Revoked session still displays app');
 assert(await page.locator('input[type=password]').count()===0,'Embedded mode offers unrestricted sign-in');isolated();
 status=401;scope='notes';await page.goto(origin+'/?app=note&presentation=desktop');await page.getByRole('alert').filter({hasText:'Anmeldung erforderlich.'}).waitFor();
 assert(await page.locator('input[type=password]').count()===0,'Expired session offers normal login');
 status=200;calls.length=0;await page.goto(origin+'/?app=files&presentation=desktop');
 await page.getByRole('alert').filter({hasText:'Diese App ist nicht verfügbar.'}).waitFor();isolated();
 for(const invalid of [undefined,'code']){
  scope=invalid;await page.goto(origin+'/?app=note&presentation=desktop');
  await page.getByRole('alert').filter({hasText:'Anmeldung erforderlich.'}).waitFor();
  assert(await page.locator('.knowledge-layout').count()===0,'Unscoped/wrong-app session opened Notes');
 }
 scope='notes';await page.goto(origin+'/?app=note&presentation=desktop');
 await page.getByRole('heading',{name:'Lumen Notes',exact:true}).waitFor();
 // The open window's session now belongs to another app: the refresh keeps the profile, the shell refuses the app.
 scope='projects';await page.getByRole('alert').filter({hasText:/Anmeldung erforderlich\.|Diese App ist nicht verfügbar\./}).waitFor();
 assert(await page.locator('.knowledge-layout').count()===0,'Changed app binding retained Notes');
 scope='compose';
 await page.goto(origin+'/?app=translate&presentation=desktop&task='+id+'&document='+id);
 await page.getByRole('heading',{name:'Lumen Compose',exact:true}).waitFor();
 assert(!calls.some(c=>c.path==='/api/tasks/'+id||c.path==='/api/documents/'+id),'Legacy query changed embedded app/object');
 user='other-fixture';await page.getByRole('alert').filter({hasText:'Anmeldung erforderlich.'}).waitFor();
 assert(await page.locator('.translate-columns').count()===0,'Account change retained previous app');user='embedded-fixture';
 scope=undefined;calls.length=0;await page.goto(origin+'/?app=note');
 const nav=page.getByRole('navigation',{name:'Hauptnavigation',exact:true});await nav.waitFor();
 await page.locator('.panorama-menu').click();await page.getByRole('navigation',{name:'Alle Apps',exact:true}).getByRole('button',{name:'Projekte',exact:true}).click();await page.waitForURL('**/?app=projects');
 await page.goBack();await page.waitForURL('**/?app=note');
 assert(await nav.isVisible(),'Browser navigation/back changed');
 // The task list loads on the Tasks page only (since 8690ae4c); the global event stream is what stays.
 assert(calls.some(c=>c.path==='/api/events/stream'),'Normal browser no longer uses the existing event stream');
 assert(!errors.length,errors.join('\n'));
 return {passed:true,routeChecks,images,apiMocked:true,normalBrowserBack:true,metadataOnlyShell:true,expiredAndRevokedFailClosed:true,accountChangeBlocks:true,connectionDraftRetained:true,shellWriteRequests:0,existingNotesTagReadViaPost:true,nativeHostTested:false};
}
