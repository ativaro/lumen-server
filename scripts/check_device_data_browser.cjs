// Synthetic device data only; no real account or desktop is changed.
const { execFileSync } = require("node:child_process");
const cli = process.env.LUMEN_PLAYWRIGHT_CLI, origin = process.env.LUMEN_BROWSER_TEST_URL;
if (!cli || !/^http:\/\/127\.0\.0\.1:\d+$/.test(origin || "")) throw Error("Loopback test origin required");
const code = String.raw`async page => {
const assert=(ok,message)=>{if(!ok)throw Error(message)};
await page.unrouteAll({behavior:'wait'});
const errors=[];page.on('pageerror',e=>errors.push(e.message));
const rows=[{id:'old',name:'Old PC',revoked:true,capabilities:['backup','notes'],last_seen:null},
 {id:'new',name:'New PC',revoked:false,capabilities:['backup'],last_seen:null},
 {id:'second',name:'Second PC',revoked:false,capabilities:['backup'],last_seen:null}];
const access={old:{areas:['notes'],revision:0,revoked:true},new:{areas:[],revision:0,revoked:false},second:{areas:[],revision:0,revoked:false}};
let fail=true,writes=0,pairingBody;
await page.route('**/api/**',async route=>{
 const req=route.request(),p=new URL(req.url()).pathname;let data=[];
 if(p==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
 if(p==='/api/me')data={user:{id:'fixture',name:'Tester',email:'fixture@example.invalid',admin:true,csrf:'fixture'},workspaces:[{id:'private',title:'Mein Bereich',private:true,role:'owner'}]};
 if(p==='/api/conversations')data={items:[],next:null};
 if(p==='/api/provider')data={configured:false};
 if(p==='/api/security')data={totp:false};
 if(p==='/api/health')data={worker:true};
 if(p==='/api/devices')data=rows;
 if(p==='/api/devices/old/disconnection')data={...rows[0],backup:{state:'retain',kind:'s3',objects:1,bytes:16,active_recoveries:0}};
 if(p==='/api/device-pairings'&&req.method()==='POST'){pairingBody=req.postDataJSON();data={id:'pairing',code:'synthetic',expires_seconds:300}}
 if(p==='/api/device-pairings/pairing')data={state:'pending'};
 const match=p.match(/^\/api\/devices\/(old|new|second)\/data-access$/);
 if(match){const id=match[1];data=access[id];if(req.method()==='PUT'){
   const body=req.postDataJSON();assert(id!=='old','Revoked device mutated');
   if(fail){fail=false;return route.fulfill({status:503,json:{detail:'Synthetic save failure'}})}
   assert(body.revision===data.revision,'Wrong permission revision');
   access[id]={...data,areas:body.areas,revision:data.revision+1};data=access[id];writes++;
 }}
 return route.fulfill({json:data});
});
await page.goto('http://127.0.0.1:18744/?device=old');
await page.getByLabel('Sprache / Language').selectOption('de');
await page.getByRole('button',{name:'Daten für anderes Gerät freigeben',exact:true}).click();
const area=page.getByRole('region',{name:'Serverdaten für dieses Gerät'});
await area.getByRole('checkbox',{name:'Alle Notizen',exact:true}).waitFor();
assert(await area.getByRole('checkbox',{name:'Alle Notizen',exact:true}).isDisabled(),'Orphan still editable');
await area.getByRole('combobox',{name:'Zielgerät',exact:true}).selectOption('new');
await area.getByRole('button',{name:'Datenfreigaben des Zielgeräts öffnen'}).click();
await area.getByRole('checkbox',{name:'Alle Notizen',exact:true}).waitFor();
assert(!(await area.getByRole('checkbox',{name:'Alle Notizen',exact:true}).isChecked()),'Old rights copied without selection');
assert(await area.getByRole('checkbox',{name:'Alle Notizen',exact:true}).evaluate(e=>getComputedStyle(e.parentElement).flexDirection==='row'),'Checkbox row layout regressed');
await area.getByRole('checkbox',{name:'Alle Notizen',exact:true}).check();
await area.getByRole('button',{name:'Datenfreigaben speichern',exact:true}).click();
await area.getByRole('alert').getByText('Synthetic save failure').waitFor();assert(writes===0,'Failed write applied');
await area.getByRole('button',{name:'Datenfreigaben speichern',exact:true}).click();
await area.getByRole('status').getByText('Datenfreigaben gespeichert. Lokalen Abgleich am Desktop einrichten.').waitFor();
assert(writes===1&&access.new.areas.join(',')==='notes','Unexpected grant');
await page.getByRole('button',{name:/^Second PC/}).click();
await page.getByRole('button',{name:'Serverdaten',exact:true}).click();
assert(!(await area.getByRole('checkbox',{name:'Alle Notizen',exact:true}).isChecked()),'Second device inherited first draft');
await area.getByRole('checkbox',{name:'Alle Drive-Dateien',exact:true}).check();
await area.getByRole('button',{name:'Datenfreigaben speichern',exact:true}).click();
await area.getByRole('status').waitFor();assert(writes===2&&access.second.areas.join(',')==='drive','Wrong second device grant');
await page.reload();await page.getByRole('button',{name:'Serverdaten',exact:true}).click();
assert(await area.getByRole('checkbox',{name:'Alle Drive-Dateien',exact:true}).isChecked(),'Grant lost on reload');
for(const width of [360,768,1440]){
 await page.setViewportSize({width,height:1000});
 assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Data page overflow');
 await page.screenshot({path:'output/playwright/device-data-'+width+'.png',fullPage:true});
}
await page.getByLabel('Sprache / Language').selectOption('en');
await page.getByRole('region',{name:'Server data for this device'}).getByRole('checkbox',{name:'All Drive files',exact:true}).waitFor();
await page.getByLabel('Sprache / Language').selectOption('de');
await page.getByRole('button',{name:'Gerät hinzufügen',exact:true}).click();
await page.getByRole('dialog').getByRole('button',{name:/Lumen Desktop/}).click();
const modal=page.getByRole('dialog');
assert(!(await modal.getByRole('checkbox',{name:'Notizen synchronisieren',exact:true}).isChecked()),'New pairing preselected personal data');
await modal.getByRole('button',{name:'Verbindungsanfrage erstellen',exact:true}).click();
await modal.getByText('Jetzt Lumen auf deinem Desktop öffnen.').waitFor();
assert(pairingBody&&!pairingBody.capabilities.includes('notes')&&!pairingBody.capabilities.includes('drive'),'Pairing silently granted data areas');
assert(errors.length===0,'Browser errors: '+errors.join('; '));
return 'PASS: orphan -> target, explicit area selection, failed-save retry, two independent devices, reload, pairing opt-in, DE/EN, 360/768/1440';
}`.replaceAll("http://127.0.0.1:18744",origin);
const result=execFileSync("/bin/bash",[cli,"--session","lumen-data-check","run-code",code],{encoding:"utf8",maxBuffer:4*1024*1024});
process.stdout.write(result);
if(result.includes("### Error"))process.exitCode=1;
