// Loopback-only UI fixtures. No write requests reach a real server.
const {execFileSync}=require('node:child_process');
const origin=process.env.LUMEN_BROWSER_TEST_URL;
if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin||''))throw Error('Loopback fixture required');
const cli=process.env.LUMEN_PLAYWRIGHT_CLI;
const code=String.raw`async page=>{
const assert=(ok,msg)=>{if(!ok)throw Error(msg)},errors=[],writes=[];
let turns=0,created=0,failAssign=true,failCreate=true;
const targets=[{id:'local-data',name:'Systemspeicher',kind:'local',files:12,devices:0,budget_bytes:107374182400,reserve_bytes:5368709120,reserve_percent:10,encryption_enabled:false,capacity:{state:'ok',dedicated:false,used:12000000000,free:90000000000}},{id:'s3',name:'Vault & Backup',kind:'s3',files:20,devices:2,budget_bytes:536870912000,reserve_bytes:0,reserve_percent:0,encryption_enabled:false,capacity:{state:'ok',dedicated:true,used:5000000000}},{id:'archive',name:'Archiv',kind:'filesystem',files:63,devices:0,budget_bytes:1000000000000,reserve_bytes:5368709120,reserve_percent:10,encryption_enabled:false,capacity:{state:'unavailable',dedicated:false}}];
const storage={targets,classes:{data:'local-data',app_data:'local-data',vault:'s3',backup:'s3'},roots:[{id:'nas',name:'Familien-NAS'}],origins:['https://s3.example.invalid']};
await page.unrouteAll();page.on('pageerror',e=>errors.push(e.message));
await page.route('**/api/**',async route=>{
 const req=route.request(),path=new URL(req.url()).pathname;let data=[];
 if(req.method()!=='GET')writes.push({path,body:req.postDataJSON()});
 if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
 if(path==='/api/me')data={user:{id:'fixture',name:'Alex',email:'fixture@test.invalid',csrf:'test',admin:true},workspaces:[{id:'space',title:'Privat',private:true,role:'manager'}]};
 if(path==='/api/health')data={worker:true};
 if(path==='/api/provider')data={configured:true,provider:'test',model:'test/model'};
 if(path==='/api/security')data={two_factor:true};
 if(path==='/api/sync-preferences')data={enabled:false,revision:0,profile:{language:'de',appearance:'glass'}};
 if(path==='/api/notifications')data={items:[],next:null,unread:0};
 if(path==='/api/storage')data=storage;
 if(path==='/api/files-storage')data={files:0,application:0,knowledge:0,cache:0,backups:0};
 if(path==='/api/storage/assistant/turn'){
  turns++;const body=req.postDataJSON();assert(!('access_key' in body)&&!JSON.stringify(body).includes('SECRET_FIXTURE'),'Wizard credentials leaked to chat');
  if(turns===1)data={text:'Kennst du die Adresse deines NAS?',token:'signed-1',proposal:null,checks:[]};
  else {assert(body.token==='signed-1','Conversation token missing');data={text:'Ein Lumen-Ordner ist vorbereitet. Übernimm ihn für neue Backups.',token:'signed-2',checks:[{name:'catalogue',result:{}},{name:'inspect_root',result:{root:'nas',available:true,dedicated:true}}],proposal:{kind:'filesystem',name:'Mein Backup-NAS',root:'nas',endpoint:'',bucket:'',purposes:['backup']}};}
 }
 if(path==='/api/storage/targets'){
  if(failCreate){failCreate=false;return route.fulfill({status:503,json:{detail:'Synthetic connection failure'}})}
  created++;data={id:'new-nas'};storage.targets.push({...targets[0],id:'new-nas',kind:'filesystem',name:req.postDataJSON().name,capacity:{state:'ok',dedicated:true,used:0}});
 }
 if(path==='/api/storage/classes/backup'){
  if(failAssign){failAssign=false;return route.fulfill({status:503,json:{detail:'Synthetic assignment failure'}})}
  storage.classes.backup='new-nas';data={ok:true};
 }
 await route.fulfill({json:data});
});
await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
await page.setViewportSize({width:1480,height:1100});await page.goto('ORIGIN/?app=settings');
const shell=page.locator('.settings-layout');await shell.getByRole('button',{name:'Server',exact:true}).click();await shell.getByRole('navigation',{name:'Einstellungen',exact:true}).getByRole('button',{name:'Speicher',exact:true}).click();
await page.getByRole('heading',{name:'Deine Speicherorte',exact:true}).waitFor();assert(await page.locator('.storage-card').count()===3,'Cards missing');assert(writes.length===0,'Opening mutated storage');
await page.screenshot({path:'output/playwright/storage-cards.png',fullPage:true});
await page.getByRole('button',{name:'Speicher hinzufügen',exact:true}).click();const dialog=page.getByRole('dialog');
await dialog.getByRole('button',{name:'Weiter',exact:true}).click();await dialog.getByRole('button',{name:'Mit Lumen sprechen',exact:true}).click();
await dialog.getByRole('textbox',{name:'Deine Nachricht an Lumen'}).fill('Ich habe ein NAS und möchte Backups.');await dialog.getByRole('button',{name:'Nachricht senden'}).click();await dialog.getByText('Kennst du die Adresse deines NAS?').waitFor();
await dialog.getByRole('textbox',{name:'Deine Nachricht an Lumen'}).fill('Nein, bitte hilf mir.');await dialog.getByRole('button',{name:'Nachricht senden'}).click();await dialog.getByRole('button',{name:'In den Wizard übernehmen'}).click();
assert(await dialog.getByRole('textbox',{name:'Name in Lumen',exact:true}).inputValue()==='Mein Backup-NAS','Proposal name missing');assert(await dialog.getByRole('combobox',{name:'Am Server verfügbar'}).inputValue()==='nas','Proposal root missing');
await page.screenshot({path:'output/playwright/storage-conversation.png',fullPage:true});
await dialog.getByRole('button',{name:'Weiter',exact:true}).click();assert(await dialog.getByRole('checkbox',{name:/^Backups/}).isChecked(),'Purpose missing');await dialog.getByRole('button',{name:'Zurück',exact:true}).click();assert(await dialog.getByText('Kennst du die Adresse deines NAS?').isVisible(),'Conversation lost on Back');
await dialog.getByRole('button',{name:'Weiter',exact:true}).click();await dialog.getByRole('button',{name:'Weiter',exact:true}).click();await dialog.getByRole('button',{name:'Prüfen und hinzufügen',exact:true}).click();await dialog.getByRole('alert').filter({hasText:'Synthetic connection failure'}).waitFor();assert(created===0,'Failed create wrote target');
await dialog.getByRole('button',{name:'Prüfen und hinzufügen',exact:true}).click();await dialog.getByRole('alert').filter({hasText:'Synthetic assignment failure'}).waitFor();assert(created===1,'Target not created');await dialog.getByRole('button',{name:'Erneut versuchen',exact:true}).click();await dialog.getByRole('heading',{name:'Dein Speicher ist bereit.'}).waitFor();assert(created===1,'Retry duplicated target');await dialog.getByRole('button',{name:'Zur Speicherübersicht'}).click();
assert(await page.locator('.storage-purpose-summary').getByText('Mein Backup-NAS').isVisible(),'Assignment not refreshed');
for(const width of [390,768,1480]){await page.setViewportSize({width,height:1100});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Page overflow '+width);}
await page.getByRole('button',{name:'Speicher hinzufügen',exact:true}).click();await dialog.getByRole('button',{name:/^Cloud \/ S3/}).click();await dialog.getByRole('button',{name:'Weiter',exact:true}).click();await dialog.getByLabel('Zugriffsschlüssel',{exact:true}).fill('SECRET_FIXTURE');await dialog.getByLabel('Geheimer Schlüssel',{exact:true}).fill('SECRET_FIXTURE');turns=0;await dialog.getByRole('button',{name:'Mit Lumen sprechen'}).click();await dialog.getByRole('textbox',{name:'Deine Nachricht an Lumen'}).fill('Wie finde ich meinen Bucket?');await dialog.getByRole('button',{name:'Nachricht senden'}).click();await dialog.getByText('Kennst du die Adresse deines NAS?').waitFor();
for(const width of [390,768,1480]){await page.setViewportSize({width,height:1000});assert(await dialog.evaluate(el=>el.scrollWidth<=el.clientWidth+1),'Dialog overflow '+width);}
await dialog.getByRole('button',{name:'Schließen',exact:true}).click();
await page.locator('.server-nav').getByLabel('Sprache / Language').selectOption('en');await page.getByRole('heading',{name:'Your storage locations',exact:true}).waitFor();await page.getByRole('button',{name:'Add storage',exact:true}).click();await dialog.getByRole('button',{name:'Next',exact:true}).click();await dialog.getByRole('button',{name:'Talk to Lumen',exact:true}).click();assert(await dialog.getByRole('textbox',{name:'Your message to Lumen'}).isVisible(),'English chat missing');
assert(errors.length===0,errors.join('\n'));return {passed:true,viewports:[390,768,1480],languages:['de','en'],turns:2,created,credentialLeak:false};
}`.replace('ORIGIN',origin);
try{const out=execFileSync('bash',[cli,'-s=lumen-storage-impl','run-code',code],{encoding:'utf8',maxBuffer:3e6});console.log(out.split('### Ran Playwright code')[0]);if(out.includes('### Error')||!/"passed"\s*:\s*true/.test(out))process.exitCode=1;}catch(e){console.error(e.stdout||e.message);process.exitCode=1;}
