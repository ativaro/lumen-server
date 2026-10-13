// Loopback fixtures only: never exercise write paths against a real user account.
const { execFileSync } = require('node:child_process');

const cli=process.env.LUMEN_PLAYWRIGHT_CLI, origin=process.env.LUMEN_BROWSER_TEST_URL;
if(!cli || !/^http:\/\/127\.0\.0\.1:\d+$/.test(origin||''))throw Error('CLI and loopback fixture required');
const catalogue=execFileSync(process.env.LUMEN_TEST_PYTHON || '.venv/bin/python',['-c',`import json
from server.persona import DEFAULT, PRESETS, FIELDS, EXAMPLES
print(json.dumps(dict(profile=DEFAULT,revision=0,presets=[dict(id=k,title=v[0],description=v[1],traits=v[2],example=EXAMPLES[k]) for k,v in PRESETS.items()],fields=[dict(id=k,title=v[0],options=[dict(id=i,title=t) for i,t in v[1]]) for k,v in FIELDS.items()])))`],{encoding:'utf8'});
const code=String.raw`async page=>{
 const assert=(ok,message)=>{if(!ok)throw Error(message)};
 let admin=true,failSave=false,memory={enabled:true,learn:true,solutions:true,automatic:false,revision:1};
 let syncPrefs={enabled:false,revision:0,profile:{language:"de",appearance:"glass"}};
 const errors=[],writes=[],catalogue=CATALOGUE;
 page.on('dialog',dialog=>dialog.accept());await page.unrouteAll();page.on('pageerror',e=>errors.push(e.message));
 await page.route('**/api/**',async route=>{
  const req=route.request(),p=new URL(req.url()).pathname;let data=[];
  if(req.method()!=='GET')writes.push(p);
  if(p==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
  if(p==='/api/me')data={user:{id:'fixture',name:'Alex',email:'alex@example.test',csrf:'fixture',admin},workspaces:[{id:'space',title:'Privat',private:true,role:'manager'}]};
  if(p==='/api/sync-preferences'){if(req.method()==='PUT')syncPrefs={...req.postDataJSON(),revision:syncPrefs.revision+1};data=syncPrefs;}
  if(p==='/api/health')data={worker:true};
  if(p==='/api/provider')data={provider:'opencode',model:'',base_url:'',configured:false,has_key:false};
  if(p==='/api/security')data={two_factor:true};
  if(p==='/api/persona')data=catalogue;
  if(p==='/api/memory/preferences'){
   if(req.method()==='PUT'){if(failSave){failSave=false;return route.fulfill({status:503,json:{detail:'Synthetic save failure'}})}memory={...req.postDataJSON(),revision:memory.revision+1}}data=memory;
  }
  if(p==='/api/memory/learning-status')data={state:'completed'};
  if(p==='/api/memory/search-status')data={mode:'ready',can_install:admin};
  if(p==='/api/storage')data={targets:[],classes:{},roots:[],origins:[]};
  if(p==='/api/files-storage')data={files:0,application:0,knowledge:0,cache:0,backups:0};
  if(p==='/api/note-collections')data=[{name:'Projekte'}];
  if(p==='/api/workspaces/space/members')data=[{name:'Alex',email:'alex@example.test',role:'manager'}];
  if(p==='/api/notifications')data={items:[],next:null,unread:0};
  await route.fulfill({json:data});
 });
 await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
 await page.setViewportSize({width:1440,height:1024});await page.goto('ORIGIN/?app=settings');
 const shell=page.locator('.settings-layout'),nav=shell.getByRole('navigation',{name:'Einstellungen',exact:true});
 await shell.getByRole('heading',{name:'Allgemein',exact:true}).waitFor();assert(!writes.length,'Opening wrote data');
 await nav.getByRole('button',{name:'Gedächtnis & Lernen',exact:true}).click();
 const learning=shell.getByRole('checkbox',{name:'Aus Gesprächen lernen',exact:true});await learning.uncheck();
 await nav.getByRole('button',{name:'Sicherheit',exact:true}).click();await shell.getByRole('heading',{name:'Anmeldung schützen'}).waitFor();
 await nav.getByRole('button',{name:/Gedächtnis & Lernen/}).click();assert(!(await learning.isChecked()),'Category lost draft');assert(!writes.length,'Navigation saved draft');
 failSave=true;await shell.getByRole('button',{name:'Speichern',exact:true}).click();await shell.getByRole('alert').filter({hasText:'Synthetic save failure'}).waitFor();assert(!(await learning.isChecked()),'Failed save lost draft');
 await shell.getByRole('button',{name:'Speichern',exact:true}).click();await page.waitForFunction(()=>!document.querySelector('.settings-unsaved'));assert(!memory.learn,'Memory save failed');
 const search=shell.getByRole('searchbox',{name:'Einstellungen durchsuchen'});
 await search.fill('Verschlüsselung');await shell.getByRole('region',{name:'Suchergebnisse'}).getByRole('button',{name:/Speicher/}).click();
 await shell.getByRole('heading',{name:'Speicher',exact:true}).first().waitFor();assert(await shell.getByRole('button',{name:'Server',exact:true}).getAttribute('aria-pressed')==='true','Scope search failed');
 await search.fill('Sammlungen');await search.press('Enter');await shell.getByRole('heading',{name:'Wissen & Freigaben',exact:true}).waitFor();
 await shell.getByLabel('Wissenssammlung').selectOption('Projekte');await shell.getByText('Sammlungsfreigabe · Projekte',{exact:true}).click();await shell.getByRole('combobox',{name:'Sammlungsfreigabe',exact:true}).waitFor();assert(writes.length===2,'Navigation mutated permissions');
 await search.fill('xyz-nothing');await shell.getByText('Keine passende Einstellung gefunden. Versuche einen anderen Suchbegriff.').waitFor();await search.press('Escape');
 await shell.getByRole('button',{name:'Persönlich',exact:true}).click();await nav.getByRole('button',{name:'Gedächtnis & Lernen',exact:true}).click();
 for(const width of [360,768,1440]){await page.setViewportSize({width,height:1024});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Overflow '+width);await page.screenshot({path:'output/playwright/settings-'+width+'.png',fullPage:true})}
 await nav.getByRole('button',{name:'Persona',exact:true}).click();await shell.getByRole('combobox',{name:'Persönlichkeitsvorlage',exact:true}).selectOption('companion');
 await nav.getByRole('button',{name:'Allgemein',exact:true}).click();await nav.getByRole('button',{name:/Persona/}).click();assert(await shell.getByRole('combobox',{name:'Persönlichkeitsvorlage',exact:true}).inputValue()==='companion','Persona draft lost');await shell.getByRole('button',{name:'Auf Lotse zurücksetzen',exact:true}).click();
 for(const scope of ['Persönlich','Arbeitsraum','Server']){
  await shell.getByRole('button',{name:scope,exact:true}).click();
  const categories=await nav.getByRole('button').allTextContents();
  for(const title of categories){await nav.getByRole('button',{name:title.trim(),exact:true}).click();await shell.locator('.settings-heading h1').waitFor()}
 }
 await shell.getByRole('button',{name:'Persönlich',exact:true}).click();
 await search.fill('Token');await shell.getByRole('region',{name:'Suchergebnisse'}).getByRole('button',{name:/Dienstzugänge/}).waitFor();await search.press('Escape');
 await shell.getByRole('button',{name:'Persönlich',exact:true}).click();await shell.getByLabel('Sprache / Language').selectOption('en');await shell.getByRole('heading',{name:'General',exact:true}).waitFor();
 await shell.getByRole('searchbox',{name:'Search settings'}).fill('recovery');await shell.getByRole('region',{name:'Search results'}).getByRole('button',{name:/Security/}).waitFor();
 admin=false;await page.reload();await page.locator('.server-nav').getByLabel('Sprache / Language').selectOption('en');await shell.getByRole('heading',{name:'General',exact:true}).waitFor();assert(await shell.getByRole('button',{name:'Server',exact:true}).count()===0,'Non-admin sees server scope');
 await shell.getByRole('searchbox',{name:'Search settings'}).fill('encryption');assert(await shell.getByRole('region',{name:'Search results'}).getByRole('button',{name:/Storage/}).count()===0,'Search exposes admin option');
 await shell.getByRole('searchbox',{name:'Search settings'}).fill('');await shell.getByRole('navigation').getByRole('button',{name:'General',exact:true}).click();
 const prefs=shell.locator('section').filter({has:page.getByRole('heading',{name:'Server & synchronization',exact:true})});
 const enabled=prefs.getByRole('checkbox',{name:'Synchronize personal preferences',exact:true});
 assert(!(await enabled.isChecked()),'Preference sync must default off');
 await enabled.check();await prefs.getByLabel('Desktop theme',{exact:true}).selectOption('graphite');await prefs.getByRole('button',{name:'Save',exact:true}).click();
 await page.waitForFunction(()=>document.documentElement.lang==='de');assert(syncPrefs.enabled&&syncPrefs.profile.appearance==='graphite','Preference opt-in did not save');
 for(const width of [360,1440]){await page.setViewportSize({width,height:1024});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Preference overflow '+width);await page.screenshot({path:'output/playwright/sync-settings-'+width+'.png',fullPage:true})}
 assert(!errors.length,errors.join('\n'));return {passed:true,viewports:[360,768,1440],writes:writes.length};
}`.replace('ORIGIN',origin).replace('CATALOGUE',catalogue);
try {
 const out=execFileSync('bash',[cli,'--session','lumen-settings','run-code',code],{encoding:'utf8',maxBuffer:3e6});
 console.log(out.split('### Ran Playwright code')[0]);
 if(out.includes('### Error') || !/"passed"\s*:\s*true/.test(out))process.exitCode=1;
} catch(e) { console.error(e.stdout || e.message); process.exitCode=1; }
