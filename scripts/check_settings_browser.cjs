// Loopback fixtures only: never exercise write paths against a real user account.
const { execFileSync } = require('node:child_process');

const cli=process.env.LUMEN_PLAYWRIGHT_CLI, origin=process.env.LUMEN_BROWSER_TEST_URL;
if(!cli || !/^http:\/\/127\.0\.0\.1:\d+$/.test(origin||''))throw Error('CLI and loopback fixture required');
// The persona catalogue the native backend serves (compiled in from rust/shared/persona/src/catalog.json), without its internal style text.
const persona=JSON.parse(require('node:fs').readFileSync(require('node:path').join(__dirname,'../rust/shared/persona/src/catalog.json'),'utf8'));
const catalogue=JSON.stringify({profile:persona.default,revision:0,presets:persona.presets,fields:persona.fields});
const code=String.raw`async page=>{
 const assert=(ok,message)=>{if(!ok)throw Error(message)};
 let profileFields={},offline=false;
 let admin=true,failSave=false,memory={enabled:true,learn:true,solutions:true,automatic:false,revision:1};
 let syncPrefs={enabled:false,revision:0,profile:{language:"de",appearance:"glass"}};
 const errors=[],writes=[],catalogue=CATALOGUE;
 page.on('dialog',dialog=>dialog.accept());await page.unrouteAll();page.on('pageerror',e=>errors.push(e.message));
 // Settings must also work without the chat group artwork.
 await page.route('**/app-icons/ui/lumen-group-*.svg',route=>route.fulfill({status:404,body:''}));
 await page.route('**/api/**',async route=>{
  const req=route.request(),p=new URL(req.url()).pathname;let data=[];
  if(req.method()!=='GET')writes.push(p);
  if(p==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
  if(offline)return route.fulfill({status:503,json:{}});
  if(p==='/api/me')data={user:{id:'fixture',name:'Nina Muster',email:'alex@example.test',csrf:'fixture',admin,...profileFields}};
  if(p==='/api/sync-preferences'){if(req.method()==='PUT')syncPrefs={...req.postDataJSON(),revision:syncPrefs.revision+1};data=syncPrefs;}
  if(p==='/api/people/history'){
   admin=false;profileFields={account_role:'member'};
   return route.fulfill({status:403,json:{}});
  }
  if(p==='/api/status')data={ready:true};
  if(p==='/api/services/calls')data=[{id:'request',title:'Example',operation:'read',state:'completed'}];
  if(p==='/api/notifications/delivery')data={revision:1,modes:{},timezone:'UTC',quiet_from:22,quiet_until:7,digest_hour:8};
  if(p==='/api/engine/extensions')data={mcp:[],plugins:[],skills:[],issues:[]};
  if(p==='/api/token-usage')data={current:'2026-12',rows:[]};
  if(p==='/api/photos/settings')data={libraries:[],can_create:true};
  if(p==='/api/code-library/demo')data={id:'demo',title:'Demo',kind:'code',definition:{},revision:1};
  if(p==='/api/code-library'||p==='/api/project-collections'||p.endsWith('/runtime/tree')||p.endsWith('/runtime/models'))data={items:[],next:null,next_offset:null};
  if(p.endsWith('/runtime/status'))data={head:'',changes:false,preview_port:null};
  if(p.endsWith('/runtime/execution'))data={target:'',available:true,items:[]};
  if(p==='/api/code-build-targets')data={items:[],owners:[]};
  if(p==='/api/server-backup')data={configured:false};
  if(p==='/api/health')data={worker:true};
  if(p==='/api/provider')data={provider:'opencode',model:'',base_url:'',configured:false,has_key:false,vision:{provider:'',base_url:'',model:'',configured:false,has_key:false}};
  if(p==='/api/security')data={two_factor:true};
  if(p==='/api/persona')data=catalogue;
  if(p==='/api/memory/preferences'){
   if(req.method()==='PUT'){if(failSave){failSave=false;return route.fulfill({status:503,json:{detail:'Synthetic save failure'}})}memory={...req.postDataJSON(),revision:memory.revision+1}}data=memory;
  }
  if(p==='/api/memory/learning-status')data={state:'completed'};
  if(p==='/api/memory/search-status')data={mode:'ready'};
  if(p==='/api/storage')data={targets:[],classes:{},roots:[],origins:[]};
  if(p==='/api/files-storage')data={files:0,application:0,knowledge:0,cache:0,backups:0};
  if(p==='/api/note-collections')data=[{name:'Projekte'}];
  if(p==='/api/notifications')data={items:[],next:null,unread:0};
  await route.fulfill({json:data});
 });
 await page.addInitScript(()=>localStorage.setItem('lumen-language',new URLSearchParams(location.search).get('lang')||'de'));
 await page.setViewportSize({width:1440,height:1024});await page.goto('ORIGIN/?app=settings');
 const groups=[
  ['Ich','Me','general notifications security diagnostics about'],
  ['Lumen','Lumen','persona memory provider extensions automation projects search-model'],
  ['Verbindungen und Geräte','Connections and devices','devices connections permissions'],
  ['Daten und Sicherung','Data and backup','usage photos apps'],
  ['Verwaltung','Administration','administration people storage server-backup updates code-build'],
 ];
 const shell=page.locator('.settings-layout'),nav=shell.locator('.settings-sidebar nav');
 const search=shell.locator('.settings-search input'),results=shell.locator('.settings-results');
 const title=shell.locator('h1:visible').first(),mobile=shell.locator('.settings-mobile select');
 const button=(root,name)=>root.getByRole('button',{name,exact:true});
 const ids=root=>root.locator('.settings-entry').evaluateAll(nodes=>nodes.map(n=>n.dataset.section||n.dataset.link).join(' '));
 const targets=group=>group[2].replace('permissions','permissions accounts inbox').replace('usage photos','usage backups photos');
 const focus=async()=>page.waitForFunction(()=>document.activeElement.matches('.settings-layout h1'));
 const choose=async name=>{await button(nav,name).click();await focus()};
 const open=async id=>{await shell.locator('button[data-section="'+id+'"]:visible').click();await focus()};
 const find=async (q,expected)=>{
  await search.fill(q);
  const actual=await ids(results);
  assert(actual===expected,q+' found '+actual+' instead of '+expected);
  assert(parseInt(await results.getByRole('status').innerText())===(expected?expected.split(' ').length:0),'Count for '+q);
 };
 const stable=()=>JSON.stringify([memory,syncPrefs,writes]);
 async function checkGroups(language){
  const shown=groups.slice(0,admin?5:4),names=shown.map(g=>g[language]);
  const before=stable();
  assert(JSON.stringify(await nav.getByRole('button').allTextContents())===JSON.stringify(names),'Wrong groups');
  assert(JSON.stringify(await mobile.locator('option').allTextContents())===JSON.stringify(names),'Wrong mobile groups');
  for(const group of shown){
   await choose(group[language]);
   assert(await title.innerText()===group[language],'Wrong group heading');
   assert(await ids(shell.locator('.settings-overview'))===targets(group),'Order for '+group[language]);
   assert(await shell.locator('.settings-overview [data-section]').count()===group[2].split(' ').length,'Page count');
   await find(group[language],targets(group));
   assert(!(await glyphs()).length,'Empty search icon in '+group[language]);await search.press('Escape');
  }
  assert(shown.flatMap(g=>g[2].split(' ')).length===(admin?24:18),'Wrong number of pages');
  assert(before===stable(),'Browsing groups wrote preferences');
 }
 await title.waitFor();assert(await title.innerText()==='Ich','Expected Ich on entry, got '+await title.innerText());
 assert(!writes.length,'Opening wrote data');
 // Only a fresh browser profile can fall back to the old session flag.
 async function checkRole(expected,manage){
  await title.waitFor();
  assert((await shell.locator('.settings-account').textContent()).endsWith(' · '+expected),'Sidebar: '+expected);
  assert(await shell.locator('[data-section="general"]').getByText(expected,{exact:true}).count()===1,'Me: '+expected);
  assert(await shell.locator('[data-section="general"]').evaluate((node,label)=>
   node.getAttribute('aria-describedby').split(' ').some(id=>document.getElementById(id)?.textContent.includes(label)),expected),
   'Account button description lacks role');
  assert(await button(nav,'Verwaltung').count()===Number(manage),'Display value changed management');
  await open('general');
  assert(await shell.locator('.settings-tag').first().textContent()===expected,'Account: '+expected);
 }
 await checkRole('Verwalter',true);
 profileFields={account_role:'admin'};
 await page.goto('ORIGIN/?app=settings');await checkRole('Verwalter',true);
 assert(await page.evaluate(()=>!('account_role' in JSON.parse(localStorage.getItem('lumen:signed-in')).user)),'Role stored offline');
 await page.evaluate(()=>{
  const saved=JSON.parse(localStorage.getItem('lumen:signed-in'));
  saved.user.admin=true;
  localStorage.setItem('lumen:signed-in',JSON.stringify(saved));
 });
 offline=true;
 await page.goto('ORIGIN/?app=settings');await checkRole('Rolle unbekannt',false);
 assert(await shell.locator('.settings-account').evaluate(el=>
  el.getBoundingClientRect().bottom<=document.querySelector('.statusbar').getBoundingClientRect().top),
  'Offline notice pushed the sidebar role behind the status bar');
 await page.goto('ORIGIN/?app=settings&lang=en');
 await shell.locator('.settings-account').filter({hasText:'Role unknown'}).waitFor();
 await page.setViewportSize({width:360,height:844});
 await shell.locator('[data-section="general"]').getByText('Role unknown',{exact:true}).waitFor();
 await open('general');
 await shell.locator('.settings-tag').filter({hasText:'Role unknown'}).waitFor();
 assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Unknown role overflow');
 await page.setViewportSize({width:1440,height:1024});
 offline=false;admin=false;
 for(const [fields,label] of [
  [{},'Mitglied'],[{account_role:'member'},'Mitglied'],[{account_role:'admin'},'Rolle unbekannt'],
  [{account_role:'guest'},'Rolle unbekannt'],[{account_role:null},'Rolle unbekannt'],[{account_role:true},'Rolle unbekannt'],
  [{device_kind:'desktop',desktop_app:'notes'},'Rolle unbekannt'],[{device_id:'mobile'},'Rolle unbekannt'],
  [{device_kind:'mobile',device_id:'mobile',account_role:'admin'},'Verwalter']
 ]){
  profileFields=fields;await page.goto('ORIGIN/?app=settings');await checkRole(label,false);
 }
 profileFields={};admin=true;await page.goto('ORIGIN/?app=settings');await title.waitFor();
 // A management denial invalidates even the visited pages. A fresh promotion restores People in this tab.
 await choose('Verwaltung');await open('code-build');
 await choose('Verwaltung');await open('people');
 const log=button(shell,'Änderungsprotokoll');
 await log.click();
 await button(nav,'Verwaltung').waitFor({state:'detached',timeout:2500});
 assert(!await shell.locator('.people,.settings-page form').count(),'Visited administration still mounted');
 await shell.locator('.settings-account').filter({hasText:'Mitglied'}).waitFor();
 admin=true;profileFields={account_role:'admin'};
 await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
 await button(nav,'Verwaltung').waitFor({timeout:2500});
 await choose('Verwaltung');await open('people');await log.waitFor();
 profileFields={};await page.goto('ORIGIN/?app=settings');await title.waitFor();
 // A halo without a glyph is still a valid SVG. Check the actual masks, including search-only icons.
 const glyphs=async()=>shell.locator('.lumen-symbol:visible').evaluateAll(async nodes=>{
  const empty=[];
  for(const node of nodes){
   const mask=getComputedStyle(node,'::after').maskImage;
   const image=new Image();image.src=mask.slice(5,-2);
   await image.decode();
   const canvas=document.createElement('canvas');canvas.width=canvas.height=22;
   const ctx=canvas.getContext('2d');ctx.drawImage(image,0,0,22,22);
   if(!ctx.getImageData(5,5,12,12).data.some((v,i)=>i%4===3&&v>64))empty.push(mask);
  }
  return empty;
 });
 const empty=await glyphs();assert(!empty.length,'Missing glyph '+empty);
 await checkGroups(0);
 for(const [word,id] of Object.entries({'Allgemein':'general','Benachrichtigungen':'notifications','Sicherheit':'security',
  'Hilfe & Diagnose':'diagnostics','Über':'about','Persona':'persona','Gedächtnis & Lernen':'memory',
  'KI & Modelle':'provider','Fähigkeiten & Erweiterungen':'extensions','Automationen':'automation',
  'Lokale Suche':'search-model','Notes & Freigaben':'permissions','Apps & Sicherungen':'apps','Speicher':'storage','Updates':'updates'})){
  await search.fill(word);assert((await ids(results)).split(' ').includes(id),'Missing former title '+word);
 }
 await search.press('Escape');
 await choose('Ich');await page.keyboard.press('/');
 assert(await search.evaluate(el=>el===document.activeElement),'Search shortcut');
 await find('Geräte & Abgleich','devices');await find('Projekte & Mitglieder','projects');
 await search.press('Enter');await focus();await page.goBack();await results.waitFor();
 assert(await search.inputValue()==='Projekte & Mitglieder','Browser back lost query');
 await search.press('Escape');
 await open('general');await shell.getByRole('heading',{name:'Konto und Darstellung',exact:true}).waitFor();
 await choose('Lumen');await open('memory');
 await shell.getByText('Einzelne Freigaben anpassen',{exact:true}).click();
 const learning=shell.getByRole('checkbox',{name:'Aus Gesprächen lernen',exact:true});await learning.waitFor();
 assert(!await shell.getByRole('checkbox',{name:'Gelernte Erinnerungen automatisch übernehmen'}).count(),'Automatic learning switch still present');
 await learning.uncheck();await shell.getByRole('button',{name:'Verwerfen',exact:true}).click();
 assert(await learning.isChecked(),'Discard lost the saved preference');await learning.uncheck();
 await choose('Ich');await open('security');await shell.getByRole('heading',{name:'Anmeldung schützen'}).waitFor();
 await choose('Lumen');await open('memory');assert(!(await learning.isChecked()),'Category lost draft');assert(!writes.length,'Navigation saved draft');
 failSave=true;await shell.getByRole('button',{name:'Speichern',exact:true}).click();await shell.getByRole('alert').filter({hasText:'Synthetic save failure'}).waitFor();assert(!(await learning.isChecked()),'Failed save lost draft');
 await shell.getByRole('button',{name:'Speichern',exact:true}).click();await page.waitForFunction(()=>!document.querySelector('.settings-unsaved'));assert(!memory.learn,'Memory save failed');
 assert(!('automatic' in memory),'Web sent the legacy switch');
 await search.fill('Verschlüsselung');await results.getByRole('button',{name:/Speicher/}).click();
 assert(await title.innerText()==='Speicherziele'&&await nav.locator('[aria-current]').innerText()==='Verwaltung','Group search failed');
 await search.fill('Sammlungen');await search.press('Enter');await focus();
 assert(await title.innerText()==='Zugriff in Notes','Notes search');
 await button(shell,'Routinen verwalten').waitFor();
 await button(shell,'Freigaben in Notes verwalten').waitFor();assert(writes.length===2,'Navigation mutated permissions');
 await find('xyz-nothing','');await shell.getByText('Keine passende Einstellung gefunden. Versuche einen anderen Suchbegriff.').waitFor();await search.press('Escape');
 await choose('Lumen');await open('memory');
 for(const width of [360,768,1440]){await page.setViewportSize({width,height:1024});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Overflow '+width);await page.screenshot({path:'output/playwright/settings-'+width+'.png',fullPage:true})}
 await choose('Lumen');await open('persona');
 const preset=shell.getByRole('combobox',{name:'Persönlichkeitsvorlage',exact:true});
 await preset.selectOption('companion');
 const before=stable();
 await choose('Ich');await open('general');
 const desktop=shell.getByLabel('Desktop-Design',{exact:true});await desktop.selectOption('midnight');
 await choose('Lumen');await open('persona');assert(await preset.inputValue()==='companion','Persona draft lost');
 await button(shell,'Auf Lotse zurücksetzen').click();
 await search.fill('Token');await results.getByRole('button',{name:/Dienstzugänge/}).waitFor();await search.press('Escape');
 await find('Wissen & Freigaben','permissions');await search.press('Enter');await focus();
 await button(shell,'Suchergebnisse').click();
 assert(await search.inputValue()==='Wissen & Freigaben','Return lost query');await search.press('Escape');
 await choose('Ich');await open('general');assert(await desktop.inputValue()==='midnight','Sync draft lost');
 await choose('Ich');await shell.getByRole('combobox',{name:'Darstellung',exact:true}).selectOption('atelier');
 await open('general');
 assert(await shell.getByRole('combobox',{name:'Darstellung',exact:true}).inputValue()==='atelier','Stale appearance');
 await page.goBack();await focus();assert(await title.innerText()==='Ich','Browser back');
 await page.goForward();await focus();assert(await desktop.inputValue()==='midnight','Browser forward lost draft');
 assert(before===stable(),'Browsing saved drafts');
 const sections=SECTIONS;
 for(const group of groups){
  for(const id of group[2].split(' ')){
   await choose(group[0]);await open(id);
   assert(await title.innerText()===(id==='devices'?'Deine Geräte.':sections[id]),'Wrong page '+id);
   await search.fill(sections[id]);
   assert((await ids(results)).split(' ').includes(id),'Missing title '+id);
   await search.press('Escape');
  }
 }
 assert(before===stable(),'Navigation wrote data '+writes);
 await choose('Daten und Sicherung');await open('photos');
 await shell.getByText(/Einstellungen → Verwaltung → Speicherziele/).waitFor();
 await shell.getByRole('checkbox',{name:'Photos aktivieren'}).check();
 await choose('Verwaltung');await open('code-build');
 await shell.getByRole('textbox',{name:'Name',exact:true}).fill('Synthetic draft');
 await choose('Daten und Sicherung');await open('photos');
 assert(await shell.getByRole('checkbox',{name:'Photos aktivieren'}).isChecked(),'Lost photo draft');
 await choose('Verwaltung');await open('code-build');
 assert(await shell.getByRole('textbox',{name:'Name',exact:true}).inputValue()==='Synthetic draft','Lost build draft');
 assert(before===stable(),'Navigation saved photo or build draft');
 await find('Synthetic draft','');await search.press('Escape');
 await choose('Ich');await shell.getByRole('combobox',{name:'Sprache / Language'}).selectOption('en');await shell.getByRole('heading',{name:'Me',exact:true}).waitFor();
 await checkGroups(1);
 for(const [word,id] of Object.entries({'General':'general','Notifications':'notifications','Security':'security',
  'Help & diagnostics':'diagnostics','About':'about','Persona':'persona','Memory & learning':'memory',
  'AI & models':'provider','Capabilities & extensions':'extensions','Automations':'automation','Local search':'search-model',
  'Notes & permissions':'permissions','Apps & backups':'apps','Storage':'storage','Updates':'updates'})){
  await search.fill(word);assert((await ids(results)).split(' ').includes(id),'Missing English former title '+word);
 }
 await shell.getByRole('searchbox',{name:'Search settings'}).fill('recovery');await results.getByRole('button',{name:/Sign-in and security/}).waitFor();
 await page.goto('ORIGIN/?app=photos');await page.getByText(/Einstellungen → Verwaltung → Speicherziele/).waitFor();
 await page.goto('ORIGIN/?app=devices');await shell.locator('.device-page').waitFor();
 await page.goto('ORIGIN/?app=settings&section=provider#tokenverbrauch');await shell.locator('#tokenverbrauch').waitFor();
 await page.goto('ORIGIN/?app=settings&section=connections#service-requests');await shell.locator('#service-requests[open]').waitFor();
 for(const id of Object.keys(sections)){
  await page.goto('ORIGIN/?app=settings&section='+id);
  await title.waitFor();assert(await title.innerText()===(id==='devices'?'Deine Geräte.':sections[id]),'Direct '+id);
 }
 await choose('Verwaltung');await open('storage');
 admin=false;profileFields={account_role:'member'};
 await button(nav,'Verwaltung').waitFor({state:'detached',timeout:10000});
 assert(await title.innerText()==='Ich','Lost admin rights');
 await page.goBack();await focus();assert(await title.innerText()==='Ich','Back exposed admin group');
 await page.goForward();await focus();assert(await title.innerText()==='Ich','Forward exposed admin page');
 await page.reload();await title.waitFor();assert(await title.innerText()==='Ich','Reload exposed admin page');
 for(const id of groups[4][2].split(' ')){
  await page.goto('ORIGIN/?app=settings&section='+id);await title.waitFor();
  assert(await title.innerText()==='Ich','Forbidden '+id);
 }
 await page.goto('ORIGIN/#settings/security');await title.waitFor();assert(await title.innerText()==='Anmeldung und Sicherheit','Old hash');
 await page.evaluate(()=>{location.hash='settings/persona'});
 await shell.getByRole('heading',{name:'Persönlichkeit',level:1,exact:true}).waitFor();
 await page.goto('ORIGIN/?app=settings#settings/updates');await title.waitFor();assert(await title.innerText()==='Ich','Forbidden hash');
 await checkGroups(0);
 for(const q of ['Verwaltung','Verschlüsselung','Buildrechner','Serversicherung','Updates'])await find(q,'');
 await find('Sicherung','backups apps');
 for(const [word,href] of [['Mail und Kalender','/?app=inbox&area=accounts'],['Inbox-Einstellungen','/?app=inbox&area=preferences'],['Gerätesicherungen','/?app=backups']]){
  await search.fill(word);
  const link=results.getByRole('link',{name:word,exact:true});
  assert(await link.getAttribute('href')===href,'Wrong destination '+word);
 }
 await search.fill('Backup');assert((await ids(results)).split(' ')[0]==='backups','Backup must lead to device backups first');await search.press('Escape');
 await choose('Daten und Sicherung');await open('photos');await shell.getByText('Photos-Verzeichnis',{exact:true}).waitFor();
 assert(!await shell.getByText(/Einstellungen → Verwaltung → Speicherziele/).count(),'Photos suggests admin settings');
 assert(!await shell.locator('a[href*="section=storage"],a[href*="section=code-build"]').count(),'Admin link');
 await page.goto('ORIGIN/?app=photos');await page.getByText('Photos-Verzeichnis',{exact:true}).waitFor();
 assert(!await page.getByText(/Einstellungen → Verwaltung → Speicherziele/).count(),'Photos app suggests admin settings');
 await button(page,'Einstellungen').click();await title.waitFor();
 assert(await title.innerText()==='Ich','Gear did not open Me');
 for(const lang of ['de','en']){
  await shell.getByRole('combobox',{name:'Sprache / Language'}).selectOption(lang);
  await shell.getByRole('heading',{name:lang==='de'?'Ich':'Me',exact:true}).waitFor();
  for(const theme of ['graphite','glass','atelier','midnight']){
   await shell.getByRole('combobox',{name:/^(Darstellung|Appearance)$/}).selectOption(theme);
   for(const width of [1440,390]){
    await page.setViewportSize({width,height:width===390?844:900});
    assert(await mobile.isVisible()===(width===390),'Mobile group picker');
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Overflow '+width);
    await page.mouse.move(0,0);
    const colors=await shell.evaluate(el=>[getComputedStyle(el).backgroundColor,getComputedStyle(el.querySelector('.settings-sidebar')).backgroundColor]);
    const expected={glass:['rgb(24, 43, 53)','rgb(32, 52, 63)'],graphite:['rgb(26, 28, 31)','rgb(34, 37, 41)'],
     atelier:['rgb(252, 250, 245)','rgb(242, 239, 232)'],midnight:['rgb(20, 28, 41)','rgb(16, 21, 31)']};
    assert(colors.join()===expected[theme].join(),'Palette '+theme+' '+colors);
    await page.screenshot({animations:'disabled',path:'output/playwright/settings-'+lang+'-'+theme+'-'+width+'.png'});
   }
  }
  await mobile.selectOption({label:'Lumen'});await focus();await open('persona');
  await mobile.selectOption({label:lang==='de'?'Ich':'Me'});await focus();
  assert(await title.innerText()===(lang==='de'?'Ich':'Me'),'Mobile return to Me');
  await page.setViewportSize({width:1440,height:900});
 }
 await checkGroups(1);
 await find('encryption','');await find('Administration','');await search.press('Escape');
 await choose('Me');await open('general');
 const prefs=shell.locator('section').filter({has:page.getByRole('heading',{name:'Server & synchronization',exact:true})});
 const enabled=prefs.getByRole('checkbox',{name:'Synchronize personal preferences',exact:true});
 assert(!(await enabled.isChecked()),'Preference sync must default off');
 await enabled.check();await prefs.getByLabel('Language',{exact:true}).selectOption('de');
 await prefs.getByLabel('Desktop theme',{exact:true}).selectOption('graphite');await prefs.getByRole('button',{name:'Save',exact:true}).click();
 await page.waitForFunction(()=>document.documentElement.lang==='de');assert(syncPrefs.enabled&&syncPrefs.profile.appearance==='graphite','Preference opt-in did not save');
 for(const width of [360,1440]){await page.setViewportSize({width,height:1024});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Preference overflow '+width);await page.screenshot({path:'output/playwright/sync-settings-'+width+'.png',fullPage:true})}
 // The open build dialog follows the same session, even when the display field is wrong.
 admin=true;profileFields={account_role:'admin'};
 await page.goto('ORIGIN/?app=code&entry=demo');
 await page.locator('.cs-execution summary').click();
 await page.locator('.cs-execution .cs-setup-link').click();
 const buildLink=page.locator('.cs-execution-guide a[href*="section=code-build"]');
 await buildLink.waitFor();
 admin=false;profileFields={account_role:'admin'};
 await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
 await buildLink.waitFor({state:'detached',timeout:2500});
 admin=true;profileFields={account_role:'admin'};
 await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
 await buildLink.waitFor({timeout:2500});

 assert(!errors.length,errors.join('\n'));return {passed:true,viewports:[360,390,768,1440],admin:24,member:18,writes};
}`.replaceAll('ORIGIN',origin).replace('SECTIONS',JSON.stringify(Object.fromEntries(
 require('../server/lumen_about.json').settings.sections.map(s=>[s.id,s.title])))).replace('CATALOGUE',catalogue);
try {
 const out=execFileSync('bash',[cli,'--session','lumen-settings','run-code',code],{encoding:'utf8',maxBuffer:3e6});
 console.log(out.split('### Ran Playwright code')[0]);
 if(out.includes('### Error') || !/"passed"\s*:\s*true/.test(out))process.exitCode=1;
} catch(e) { console.error(e.stdout || e.message); process.exitCode=1; }
