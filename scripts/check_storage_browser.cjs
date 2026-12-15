// Loopback-only UI fixtures. No write requests reach a real server.
const {execFileSync}=require('node:child_process');
const origin=process.env.LUMEN_BROWSER_TEST_URL;
if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin||''))throw Error('Loopback fixture required');
const cli=process.env.LUMEN_PLAYWRIGHT_CLI;
const code=String.raw`async page=>{
const assert=(ok,msg)=>{if(!ok)throw Error(msg)},errors=[],writes=[];
let created=0,failAssign=true,failCreate=true;
const targets=[{id:'local-data',name:'Systemspeicher',kind:'local',files:12,devices:0,budget_bytes:107374182400,reserve_bytes:5368709120,reserve_percent:10,encryption_enabled:false,capacity:{state:'ok',dedicated:false,used:12000000000,free:90000000000}},{id:'s3',name:'Vault & Backup',kind:'s3',files:20,devices:2,budget_bytes:536870912000,reserve_bytes:0,reserve_percent:0,encryption_enabled:false,capacity:{state:'ok',dedicated:true,used:5000000000}},{id:'archive',name:'Archiv',kind:'filesystem',files:63,devices:0,budget_bytes:1000000000000,reserve_bytes:5368709120,reserve_percent:10,encryption_enabled:false,capacity:{state:'unavailable',dedicated:false}}];
const storage={targets,classes:{data:'local-data',app_data:'local-data',vault:'s3',backup:'s3'},roots:[{id:'nas',name:'Familien-NAS'}],origins:['https://s3.example.invalid']};
await page.unrouteAll();page.on('pageerror',e=>errors.push(e.message));
await page.route('**/api/**',async route=>{
 const req=route.request(),path=new URL(req.url()).pathname;let data=[];
 if(req.method()!=='GET')writes.push({path,body:req.postDataJSON()});
 if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
 if(path==='/api/me')data={user:{id:'fixture',name:'Alex',email:'fixture@test.invalid',csrf:'test',admin:true}};
 if(path==='/api/health')data={worker:true};
 if(path==='/api/provider')data={configured:true,provider:'test',model:'test/model'};
 if(path==='/api/security')data={two_factor:true};
 if(path==='/api/sync-preferences')data={enabled:false,revision:0,profile:{language:'de',appearance:'glass'}};
 if(path==='/api/notifications')data={items:[],next:null,unread:0};
 if(path==='/api/storage')data=storage;
 if(path==='/api/files-storage')data={files:0,application:0,knowledge:0,cache:0,backups:0};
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
const shell=page.locator('.settings-layout');await shell.getByRole('button',{name:'Verwaltung',exact:true}).click();await shell.getByRole('navigation',{name:'Einstellungen',exact:true}).getByRole('button',{name:'Speicherziele',exact:true}).click();
await page.getByRole('heading',{name:'Deine Speicherorte',exact:true}).waitFor();
const cards = page.locator('.storage-card');
await cards.nth(targets.length - 1).waitFor();
assert(await cards.count()===3,'Cards missing');assert(writes.length===0,'Opening mutated storage');
await page.screenshot({path:'output/playwright/storage-cards.png',fullPage:true});
await page.getByRole('button',{name:'Speicher hinzufügen',exact:true}).click();const dialog=page.getByRole('dialog');
await dialog.getByRole('button',{name:'Weiter',exact:true}).click();
const name=dialog.getByRole('textbox',{name:'Name in Lumen',exact:true});
await name.fill('Mein Backup-NAS');
await dialog.getByRole('combobox',{name:'Am Server verfügbar'}).selectOption('nas');
await dialog.getByRole('button',{name:'Weiter',exact:true}).click();
await dialog.getByRole('checkbox',{name:/^Backups/}).check();
await dialog.getByRole('button',{name:'Zurück',exact:true}).click();
assert(await name.inputValue()==='Mein Backup-NAS','Storage name lost on Back');
await dialog.getByRole('button',{name:'Weiter',exact:true}).click();await dialog.getByRole('button',{name:'Weiter',exact:true}).click();await dialog.getByRole('button',{name:'Prüfen und hinzufügen',exact:true}).click();await dialog.getByRole('alert').filter({hasText:'Synthetic connection failure'}).waitFor();assert(created===0,'Failed create wrote target');
await dialog.getByRole('button',{name:'Prüfen und hinzufügen',exact:true}).click();await dialog.getByRole('alert').filter({hasText:'Synthetic assignment failure'}).waitFor();assert(created===1,'Target not created');await dialog.getByRole('button',{name:'Erneut versuchen',exact:true}).click();await dialog.getByRole('heading',{name:'Dein Speicher ist bereit.'}).waitFor();assert(created===1,'Retry duplicated target');await dialog.getByRole('button',{name:'Zur Speicherübersicht'}).click();
assert(await page.locator('.storage-purpose-summary').getByText('Mein Backup-NAS').isVisible(),'Assignment not refreshed');
for(const width of [390,768,1480]){await page.setViewportSize({width,height:1100});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Page overflow '+width);}
await page.getByRole('button',{name:'Speicher hinzufügen',exact:true}).click();await dialog.getByRole('button',{name:/^Cloud \/ S3/}).click();await dialog.getByRole('button',{name:'Weiter',exact:true}).click();await dialog.getByLabel('Zugriffsschlüssel',{exact:true}).fill('SECRET_FIXTURE');await dialog.getByLabel('Geheimer Schlüssel',{exact:true}).fill('SECRET_FIXTURE');
assert(!writes.some(x=>JSON.stringify(x.body).includes('SECRET_FIXTURE')),'Unsaved credentials sent');

for(const width of [390,768,1480]){await page.setViewportSize({width,height:1000});assert(await dialog.evaluate(el=>el.scrollWidth<=el.clientWidth+1),'Dialog overflow '+width);}
await dialog.getByRole('button',{name:'Schließen',exact:true}).click();
await page.locator('.server-nav').getByLabel('Sprache / Language').selectOption('en');await page.getByRole('heading',{name:'Your storage locations',exact:true}).waitFor();await page.getByRole('button',{name:'Add storage',exact:true}).click();await dialog.getByRole('button',{name:'Next',exact:true}).click();assert(await dialog.getByRole('textbox',{name:'Name in Lumen',exact:true}).isVisible(),'English form missing');

assert(errors.length===0,errors.join('\n'));return {passed:true,viewports:[390,768,1480],languages:['de','en'],created,credentialLeak:false};
}`.replace('ORIGIN',origin);
try{const out=execFileSync('bash',[cli,'-s=lumen-storage-impl','run-code',code],{encoding:'utf8',maxBuffer:3e6});console.log(out.split('### Ran Playwright code')[0]);if(out.includes('### Error')||!/"passed"\s*:\s*true/.test(out))process.exitCode=1;}catch(e){console.error(e.stdout||e.message);process.exitCode=1;}
