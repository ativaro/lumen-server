// Synthetic API fixtures only; no personal device or backup is changed.
const { execFileSync } = require("node:child_process");
const cli = process.env.LUMEN_PLAYWRIGHT_CLI;
const origin = process.env.LUMEN_BROWSER_TEST_URL;
if (!cli || !/^http:\/\/127\.0\.0\.1:\d+$/.test(origin || "")) throw Error("Loopback test origin required");
const code = String.raw`async page => {
const assert=(ok,message)=>{if(!ok)throw Error(message)};
await page.unrouteAll({behavior:'wait'});
const errors=[];page.on('pageerror',e=>errors.push(e.message));
page.on('console',m=>{if(['error','warning'].includes(m.type())&&!m.text().includes('Failed to load resource'))errors.push(m.text())});
const device={id:'retired',name:'Test desktop',revoked:false,capabilities:['backup','notes','vault_sync','tasks'],last_seen:null};
const backup={state:'undecided',kind:'s3',objects:4,bytes:4096,active_recoveries:0};
let failDisconnect=true,failDelete=true,decisions=0;
await page.route('**/api/**',async route=>{
const r=route.request(),p=new URL(r.url()).pathname;let data=[];
if(p==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
if(p==='/api/me')data={user:{id:'fixture',name:'Tester',email:'test@example.invalid',admin:true,csrf:'fixture'},workspaces:[{id:'private',title:'Mein Bereich',private:true,role:'owner'}]};
if(p==='/api/conversations')data={items:[],next:null};
if(p==='/api/provider')data={configured:false};
if(p==='/api/security')data={totp:false};
if(p==='/api/health')data={worker:true};
if(p==='/api/devices')data=[device];
if(p==='/api/devices/retired/disconnection')data={...device,backup};
if(p==='/api/devices/retired'&&r.method()==='DELETE'){
 if(failDisconnect){failDisconnect=false;return route.fulfill({status:503,json:{detail:'Synthetic disconnect failure'}})}
 device.revoked=true;data={ok:true};
}
if(p==='/api/devices/retired/backup-disposition'){
 const b=r.postDataJSON();
 if(b.decision==='delete'&&failDelete){failDelete=false;return route.fulfill({status:503,json:{detail:'Synthetic retention failure'}})}
 if(b.decision==='delete'){assert(b.confirm_name===device.name,'Wrong name accepted');backup.state='deleting'}else backup.state='retain';
 decisions++;data={ok:true};
}
return route.fulfill({json:data});
});
await page.goto('http://127.0.0.1:18743/?device=retired');
await page.getByLabel('Sprache / Language').selectOption('de');
await page.getByRole('button',{name:'Verbindung',exact:true}).click();
await page.getByRole('button',{name:'Verbindung trennen',exact:true}).click();
const modal=page.getByRole('dialog');
await modal.getByText('Verschlüsselte Sicherungen',{exact:true}).waitFor();
await modal.getByText('Das bleibt erhalten',{exact:true}).waitFor();
for(const width of [360,768,1440]){
 await page.setViewportSize({width,height:1000});
 assert(await modal.evaluate(e=>e.scrollWidth<=e.clientWidth),'Disconnect dialog overflow');
 await page.screenshot({path:'output/playwright/disconnect-'+width+'.png',fullPage:true});
}
await modal.getByRole('button',{name:'Abbrechen',exact:true}).click();assert(!device.revoked,'Cancel revoked device');
await page.getByRole('button',{name:'Verbindung trennen',exact:true}).click();
await modal.getByRole('button',{name:'Trennen und Daten behalten',exact:true}).click();
await modal.getByRole('alert').getByText('Synthetic disconnect failure').waitFor();assert(!device.revoked,'Failed disconnect changed state');
await modal.getByRole('button',{name:'Trennen und Daten behalten',exact:true}).click();
const region=page.getByRole('region',{name:'Daten des getrennten Geräts'});
await region.getByText('Datenentscheidung offen',{exact:true}).waitFor();
await region.getByRole('button',{name:'Sicherungen behalten',exact:true}).click();
await region.getByText('Sicherungen werden behalten',{exact:true}).waitFor();
assert((await region.getByRole('link').getAttribute('href'))==='?app=backups&source=retired','Recovery link loses source');
await region.getByText('Sicherungen endgültig löschen',{exact:true}).click();
await region.getByRole('textbox').fill('wrong');assert(await region.getByRole('button',{name:'Löschung verbindlich anfordern'}).isDisabled(),'Name confirmation missing');
await region.getByRole('textbox').fill(device.name);
await region.getByRole('button',{name:'Löschung verbindlich anfordern'}).click();
await region.getByRole('alert').getByText('Synthetic retention failure').waitFor();assert(decisions===1,'Failed deletion was committed');
await region.getByRole('button',{name:'Löschung verbindlich anfordern'}).click();
await region.getByText('Löschung ausstehend',{exact:true}).waitFor();
await page.reload();await region.getByText('Löschung ausstehend',{exact:true}).waitFor();assert(decisions===2,'Mutation repeated on reload');
await page.getByLabel('Sprache / Language').selectOption('en');
await page.getByRole('region',{name:'Disconnected device data'}).getByText('Deletion pending',{exact:true}).waitFor();
backup.state='operator_required';backup.kind='rest';backup.bytes=null;backup.objects=null;
await page.reload();
await page.getByText('Deletion requested: operator action required',{exact:true}).waitFor();
await page.getByLabel('Sprache / Language').selectOption('de');
for(const width of [360,768,1440]){
 await page.setViewportSize({width,height:1000});
 assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Orphan page overflow');
 await page.screenshot({path:'output/playwright/orphan-'+width+'.png',fullPage:true});
}
assert(errors.length===0,'Browser errors: '+errors.join('; '));
return 'PASS: disconnect impact, cancel, failed-request retry, persistent orphan, retain, named deletion, deletion pending after reload, REST operator state, DE/EN and 360/768/1440';
}`.replaceAll("http://127.0.0.1:18743", origin);
const result = execFileSync("/bin/bash", [cli, "--session", "lumen-lifecycle-check", "run-code", code], {encoding:"utf8",maxBuffer:4*1024*1024});
process.stdout.write(result);
if (result.includes("### Error")) process.exitCode=1;
