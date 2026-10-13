// Synthetic API fixtures only; no device changes or network wake packets.
const { execFileSync } = require("node:child_process");
const cli = process.env.LUMEN_PLAYWRIGHT_CLI,
  origin = process.env.LUMEN_BROWSER_TEST_URL;
if (!cli || !/^http:\/\/127\.0\.0\.1:\d+$/.test(origin || ""))
  throw Error("CLI and loopback fixture required");
const code = String.raw`async page => {
const browserErrors=[];page.on('pageerror',error=>browserErrors.push(error.message));
const now=new Date().toISOString(), old=new Date(Date.now()-7200000).toISOString();
const sample={measured:now,cpu:8,cores:16,memory_used:6657199309,memory_total:34359738368,disk_used:197568495616,disk_total:1099511627776,receive:1200,send:300};
const inventory={os:'CachyOS · KDE Plasma',architecture:'x86_64',connector:'1.3',lumen:'unknown',status_access:true,supported:['system_snapshot','services','update','wake']};
const devices=[{id:'work',name:'Arbeitsplatz',capabilities:['desktop','system_read','manage','wake'],revoked:false,last_seen:now,created:old,inventory_seen:now,inventory,snapshot:sample},{id:'book',name:'Notebook',capabilities:['desktop','system_read'],revoked:false,last_seen:now,created:old,inventory_seen:now,inventory:{...inventory,os:'Fedora · KDE Plasma'},snapshot:{...sample,cpu:12}},{id:'studio',name:'Studio-PC',capabilities:['desktop','system_read'],revoked:false,last_seen:old,created:old,inventory_seen:old,inventory,snapshot:{...sample,measured:old},wake_profile:{relay:'work',mac:'02:00:00:00:00:42',broadcast:'192.168.150.255'}},{id:'mini',name:'Mini-PC',capabilities:['desktop'],revoked:false,last_seen:null,created:old}];
const history=[{id:'failed-attempt',device_id:'work',app:'wake',state:'failed',created:now},{id:'a1',device_id:'work',app:'system_snapshot',state:'completed',created:now,result:sample}];
let requestLog=[],pair=null,wake=null,lose=true,deleteFails=true;
await page.route('**/api/**',async route=>{
 const url=new URL(route.request().url()),p=url.pathname,method=route.request().method();let data=[];
 if(p==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
 if(p==='/api/me')data={user:{id:'fixture',name:'Alex',email:'fixture@example.test',admin:true,csrf:'fixture'},workspaces:[{id:'private',title:'Mein Bereich',private:true,role:'owner'}]};
 if(p==='/api/conversations')data={items:[],next:null};
 if(p==='/api/provider')data={configured:false};
 if(p==='/api/security')data={totp:false};
 if(p==='/api/health')data={worker:true};
 if(p==='/api/devices')data=devices;
 if(p==='/api/devices/mini'&&method==='DELETE'){devices.find(d=>d.id==='mini').revoked=true;data={ok:true};}
 if(p==='/api/devices/mini/disconnection'){data={...devices.find(d=>d.id==='mini'),backup:{state:'undecided',kind:'s3',objects:3,bytes:1024,active_recoveries:0}};}
 if(p==='/api/managed-devices')data=devices.slice(0,2).map(d=>({...d,owned:true,operations:d.id==='work'?['services','update-check','update-apply','restart-watch','restart-jobs']:['services','update-check']}));
 if(p==='/api/desktop-actions')data=history.filter(a=>!url.searchParams.get('device_id')||a.device_id===url.searchParams.get('device_id')||a.wake_target===url.searchParams.get('device_id'));
 if(p==='/api/desktop-actions/failed-attempt/dismiss'){if(deleteFails){deleteFails=false;return route.fulfill({status:503,json:{detail:'Synthetic deletion failure'}})}history.splice(history.findIndex(a=>a.id==='failed-attempt'),1);data={ok:true};}
 if(p==='/api/device-management'){
 const b=route.request().postDataJSON();requestLog.push(b);const a={id:b.request_id,device_id:b.devices[0],app:'management',management:b,state:'pending',created:now,result:null};
 if(!history.some(h=>h.id===a.id))history.unshift(a);data={id:b.request_id,actions:[a]};if(lose){lose=false;return route.abort('failed')}
 }
 if(p.startsWith('/api/device-diagnostics/'))data={id:p.split('/').pop(),actions:history.filter(a=>a.batch_id===p.split('/').pop())};
 if(p.startsWith('/api/device-management/'))data={id:p.split('/').pop(),actions:history.filter(a=>a.management?.request_id===p.split('/').pop())};
 if(p==='/api/device-diagnostics'){const b=route.request().postDataJSON();requestLog.push(b);const a={id:'snapshot-'+b.request_id,batch_id:b.request_id,device_id:b.devices[0],app:'system_snapshot',state:'pending',created:now};history.unshift(a);data={id:b.request_id,actions:[a]};}
 if(p==='/api/devices/studio/wake'&&method==='POST'){const b=route.request().postDataJSON();wake={id:b.request_id,device_id:'work',wake_target:'studio',app:'wake',state:'completed',created:now};history.unshift(wake);data=wake;}
 if(p==='/api/device-pairings'&&method==='POST'){pair={id:'pair',code:'x'.repeat(43),state:'pending',...route.request().postDataJSON()};data=pair;}
 if(p==='/api/device-pairings/pair'){if(method==='DELETE')pair.state='declined';data=pair;}
 return route.fulfill({json:data});
});
await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
await page.goto('http://127.0.0.1:18743/?device=work');

const assert=(value,message)=>{if(!value)throw Error(message)};
await page.getByRole('heading',{name:'Arbeitsplatz',exact:true}).waitFor();
await page.getByRole('button',{name:'Dienste prüfen Ohne Rückfrage',exact:true}).click();
await page.getByRole('button',{name:'Übermittlung erneut prüfen',exact:true}).click();
const panel=page.getByRole('complementary',{name:'Diensteprüfung',exact:true});
await panel.getByText('Wartet auf Desktop',{exact:true}).waitFor();
assert(await panel.getByRole('progressbar').getAttribute('aria-valuenow')==='0','Pending progress fabricated');
const operation=history.find(a=>a.app==='management');operation.state='claimed';operation.progress={checks:{},current:'lumen-server-connector.service'};
await panel.getByText('Prüft …',{exact:true}).waitFor();
operation.progress={checks:{'lumen-server-connector.service':{state:'active',load:'loaded',expected:'running'}},current:'lumen-watch.service'};
await panel.getByText('1 in Ordnung',{exact:true}).waitFor();
assert(await panel.getByRole('progressbar').getAttribute('aria-valuenow')==='1','First result not counted');
operation.progress={checks:{...operation.progress.checks,'lumen-watch.service':{state:'inactive',load:'loaded',expected:'running'}},current:'lumen-jobs.service'};
await panel.getByText('Soll laufen, ist aber gestoppt.',{exact:true}).waitFor();
operation.progress={checks:{...operation.progress.checks,'lumen-jobs.service':{state:'inactive',load:'loaded',expected:'on-demand'}},current:null};
operation.state='completed';operation.result={operation:'services',services:{'lumen-server-connector.service':'active','lumen-watch.service':'inactive','lumen-jobs.service':'inactive'}};
await panel.getByText('Prüfung abgeschlossen',{exact:true}).waitFor();
await panel.getByText('Bereit · läuft nur bei Bedarf.',{exact:true}).waitFor();
assert(await panel.getByRole('progressbar').getAttribute('aria-valuenow')==='3','Final result not counted');
for(const width of [390,768,1440]){
 await page.setViewportSize({width,height:1050});
 assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Panel overflow '+width);
 await page.screenshot({path:'output/playwright/service-panel-'+width+'.png',fullPage:true});
}
await page.getByLabel('Sprache / Language').selectOption('en');
await page.getByRole('complementary',{name:'Service check',exact:true}).getByText('Check complete',{exact:true}).waitFor();
await page.getByLabel('Sprache / Language').selectOption('de');
await panel.getByRole('button',{name:'Prüfpanel schließen',exact:true}).click();
await page.getByRole('button',{name:'Dienste prüfen · Abgeschlossen · Fortschritt ansehen',exact:true}).click();
await panel.getByText('Prüfung abgeschlossen',{exact:true}).waitFor();
const detailedProgress=operation.progress;
operation.progress=null;
await panel.getByText('Unklar',{exact:true}).first().waitFor();
assert(await panel.getByText('Unklar',{exact:true}).count()===2,'Legacy inactive state was incorrectly marked healthy');
operation.progress=detailedProgress;
operation.state='failed';operation.progress={checks:{'lumen-server-connector.service':detailedProgress.checks['lumen-server-connector.service']},current:'lumen-watch.service'};
await panel.getByText('Prüfung unterbrochen',{exact:true}).waitFor();
assert(await panel.getByRole('progressbar').getAttribute('aria-valuenow')==='1','Interrupted progress fabricated');
operation.progress=detailedProgress;operation.state='completed';
await panel.getByText('Prüfung abgeschlossen',{exact:true}).waitFor();
await panel.getByRole('button',{name:'Prüfpanel schließen',exact:true}).click();
assert(requestLog.length===2 && requestLog[0].request_id===requestLog[1].request_id,'Lost response duplicated operation');
// Every other action shares the confirmed lifecycle; fixtures never run real changes.
await page.evaluate(()=>{window.confirm=()=>true});
await page.getByRole('button',{name:'Aktionen',exact:true}).click();
const actionPanel=page.getByRole('complementary',{name:'Aktionsfortschritt',exact:true});
for(const [key,label] of [['update-check','Updates prüfen'],['restart-watch','Lumen-Wächter neu starten'],['restart-jobs','Lumen-Auftragsdienst neu starten'],['update-apply','Geprüftes Update installieren']]){
 await page.getByRole('button',{name:new RegExp('^'+label+' ')}).click();
 await actionPanel.getByRole('heading',{name:'Wartet auf Desktop',exact:true}).waitFor();
 const a=history.find(a=>a.management?.operation===key);
 assert(a,'Action not recorded '+key);
 assert(await actionPanel.getByRole('progressbar').getAttribute('aria-valuenow')==='1','Pending fabricated '+key);
 a.state='claimed';await actionPanel.getByRole('heading',{name:'In Arbeit',exact:true}).waitFor();
 assert(await actionPanel.getByRole('progressbar').getAttribute('aria-valuenow')==='2','Running not confirmed '+key);
 a.state='completed';a.result=key.startsWith('update')?{operation:key,version:'a'.repeat(40)}:{operation:key,services:{'lumen-watch.service':'inactive','lumen-jobs.service':'active'}};
 await actionPanel.getByRole('heading',{name:'Abgeschlossen',exact:true}).waitFor();
 assert(await actionPanel.getByRole('progressbar').getAttribute('aria-valuenow')==='3','Completion absent '+key);
 if(key.startsWith('update'))await actionPanel.getByText('a'.repeat(40),{exact:true}).waitFor();
 if(key==='restart-jobs'){
  a.state='failed';a.result=null;await actionPanel.getByRole('heading',{name:'Fehlgeschlagen',exact:true}).waitFor();
  assert(await actionPanel.getByRole('button',{name:'Erneut prüfen',exact:true}).count()===0,'Destructive retry exposed');
  a.state='completed';
 }
 if(key==='update-apply'){
  for(const width of [390,768,1440]){
   await page.setViewportSize({width,height:1000});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Action panel overflow '+width);
   if(width===390)assert((await actionPanel.boundingBox()).y<(await page.locator('.dw-detail').boundingBox()).y,'Mobile panel hidden below controls');
   await page.screenshot({path:'output/playwright/action-panel-'+width+'.png',fullPage:true});
  }
  await page.getByLabel('Sprache / Language').selectOption('en');
  await page.getByRole('complementary',{name:'Action progress',exact:true}).getByText('Installed version',{exact:true}).waitFor();
  await page.getByLabel('Sprache / Language').selectOption('de');
 }
 await actionPanel.getByRole('button',{name:'Aktionspanel schließen',exact:true}).click();
}
await page.getByRole('region',{name:'Gerätedetails',exact:true}).getByRole('button',{name:'Übersicht',exact:true}).click();
await page.getByRole('button',{name:'Aktualisieren',exact:true}).click();
await actionPanel.getByRole('heading',{name:'Wartet auf Desktop',exact:true}).waitFor();
const snapshotAction=history.find(a=>a.app==='system_snapshot');snapshotAction.state='claimed';
await actionPanel.getByText('Der Desktop liest die aktuellen Systemwerte.',{exact:true}).first().waitFor();
snapshotAction.state='completed';snapshotAction.result=sample;
await actionPanel.getByText('8 %',{exact:true}).waitFor();
await actionPanel.getByRole('button',{name:'Aktionspanel schließen',exact:true}).click();
await page.getByRole('button',{name:'Systemstatus · Abgeschlossen · Fortschritt ansehen',exact:true}).click();
await actionPanel.getByText('8 %',{exact:true}).waitFor();
snapshotAction.state='claimed';snapshotAction.result=null;snapshotAction.expired=true;
await actionPanel.getByRole('heading',{name:'Abgelaufen',exact:true}).waitFor();
assert(await actionPanel.getByRole('progressbar').getAttribute('aria-valuenow')==='2','Expired action fabricated completion');
snapshotAction.state='completed';snapshotAction.expired=false;snapshotAction.result=sample;
await actionPanel.getByRole('button',{name:'Aktionspanel schließen',exact:true}).click();
await page.getByRole('button',{name:'Verlauf',exact:true}).click();
for(const [app,title] of [['companion','Lumen Companion öffnen'],['system','Lumen System öffnen'],[null,'Datei übergeben']]){
 const a={id:'handoff-'+app,app,device_id:'work',state:'declined',created:now};history.unshift(a);
 const item=page.locator('.dw-history article').filter({has:page.getByText(title,{exact:true})});
 await item.getByRole('button',{name:'Fortschritt ansehen',exact:true}).click();
 await actionPanel.getByRole('heading',{name:'Abgelehnt',exact:true}).waitFor();
 a.state='completed';await actionPanel.getByText('Übergabe vom Desktop bestätigt.',{exact:true}).waitFor();
 await actionPanel.getByRole('button',{name:'Aktionspanel schließen',exact:true}).click();
}
await page.getByRole('button',{name:'Notebook Verbunden',exact:true}).click();
assert(await page.getByRole('button',{name:'Lumen-Wächter neu starten Verwaltung nicht freigegeben',exact:true}).isDisabled(),'Read-only device allowed restart');
await page.getByRole('button',{name:'Studio-PC Nicht erreichbar',exact:true}).click();
await page.getByRole('button',{name:'Gerät aufwecken',exact:true}).click();
await page.getByText('Wecksignal gesendet. Auf Verbindung des Geräts warten.',{exact:true}).waitFor();
assert(await page.getByRole('button',{name:'Studio-PC Nicht erreichbar',exact:true}).count()===1,'WOL falsely marked connected');
await page.getByRole('button',{name:'Gerät hinzufügen',exact:true}).click();
await page.getByRole('dialog').getByRole('button',{name:/Lumen Desktop/}).click();
await page.getByRole('textbox',{name:'Gerätename',exact:true}).fill('Neuer Desktop');
await page.getByRole('button',{name:'Verbindungsanfrage erstellen',exact:true}).click();
await page.getByRole('link',{name:'In Lumen Desktop öffnen',exact:true}).waitFor();
assert(pair.capabilities.includes('system_read'),'New pairing lacks automatic status capability');
await page.getByRole('button',{name:'Anfrage abbrechen',exact:true}).click();
assert(pair.state==='declined','Cancel left invitation active');
await page.getByRole('button',{name:'Mehrere Geräte',exact:true}).click();
await page.getByRole('heading',{name:'Desktops gemeinsam prüfen',exact:true}).waitFor();
await page.getByRole('region',{name:'Diagnoseergebnisse',exact:true}).getByRole('button',{name:'Fortschritt ansehen',exact:true}).click();
await page.getByRole('dialog').getByRole('complementary',{name:'Aktionsfortschritt',exact:true}).getByText('8 %',{exact:true}).waitFor();
await page.getByRole('dialog').getByRole('button',{name:'Aktionspanel schließen',exact:true}).click();
const fleet=page.locator('.dw-fleet section.panel').filter({has:page.getByRole('heading',{name:'Desktops verwalten',exact:true})});
await fleet.getByRole('combobox',{name:'Aktion',exact:true}).selectOption('update-check');
await fleet.getByRole('checkbox',{name:'Arbeitsplatz Eigenes Gerät',exact:true}).check();
await fleet.getByRole('button',{name:'Auf ausgewählten Geräten ausführen',exact:true}).click();
await fleet.getByRole('button',{name:'Fortschritt ansehen',exact:true}).click();
await fleet.getByRole('complementary',{name:'Aktionsfortschritt',exact:true}).getByRole('heading',{name:'Wartet auf Desktop',exact:true}).waitFor();
const fleetAction=history.find(a=>a.management?.operation==='update-check');fleetAction.state='completed';fleetAction.result={operation:'update-check',version:'b'.repeat(40)};
await fleet.getByRole('complementary',{name:'Aktionsfortschritt',exact:true}).getByText('b'.repeat(40),{exact:true}).waitFor();
await fleet.getByRole('button',{name:'Aktionspanel schließen',exact:true}).click();

await page.getByRole('button',{name:'Schließen',exact:true}).click();
await page.getByRole('button',{name:'Arbeitsplatz Verbunden',exact:true}).click();
await page.getByRole('button',{name:'Verlauf',exact:true}).click();
await page.getByRole('button',{name:'Versuch löschen: Wake-on-LAN',exact:true}).click();
await page.getByText('Synthetic deletion failure',{exact:true}).waitFor();
assert(await page.getByRole('button',{name:'Versuch löschen: Wake-on-LAN',exact:true}).count()===1,'Failed delete hid attempt');
await page.getByRole('button',{name:'Versuch löschen: Wake-on-LAN',exact:true}).click();
await page.getByRole('button',{name:'Versuch löschen: Wake-on-LAN',exact:true}).waitFor({state:'detached'});
await page.reload();
await page.getByRole('button',{name:'Verlauf',exact:true}).click();
await page.getByText('Systemstatus',{exact:true}).first().waitFor();
assert(await page.getByRole('button',{name:/Versuch löschen/}).count()===0,'Dismissed attempt returned or completed action deletable');
await page.getByRole('region',{name:'Gerätedetails',exact:true}).getByRole('button',{name:'Übersicht',exact:true}).click();
for(const width of [390,768,1440]){
 await page.setViewportSize({width,height:1000});
 assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Page overflow '+width);
 await page.screenshot({path:'output/playwright/devices-live-'+width+'.png',fullPage:true});
}
await page.getByLabel('Sprache / Language').selectOption('en');
await page.getByRole('heading',{name:'Your devices.',exact:true}).waitFor();
await page.getByRole('button',{name:'Add device',exact:true}).click();
await page.getByRole('button',{name:'Create connection request',exact:true}).waitFor();
await page.getByRole('button',{name:'Close',exact:true}).click();
await page.getByLabel('Sprache / Language').selectOption('de');
await page.getByRole('button',{name:'Mini-PC Wartet auf erste Verbindung',exact:true}).click();
await page.getByRole('button',{name:'Verbindung',exact:true}).click();
await page.getByRole('button',{name:'Verbindung trennen',exact:true}).click();
await page.getByRole('dialog').getByRole('button',{name:'Abbrechen',exact:true}).click();
assert(!devices.find(d=>d.id==='mini').revoked,'Cancelled disconnect revoked access');
await page.getByRole('button',{name:'Verbindung trennen',exact:true}).click();
await page.getByRole('dialog').getByRole('button',{name:'Trennen und Daten behalten',exact:true}).click();
await page.getByRole('heading',{name:'Getrennt / verwaist',exact:true}).waitFor();
await page.reload();
await page.getByRole('heading',{name:'Mini-PC',exact:true}).waitFor();
assert(await page.getByRole('button',{name:/Mini-PC/}).count()===1,'Orphan disappeared');
assert(browserErrors.length===0,'Browser errors: '+browserErrors.join('; '));
return 'PASS: all device action panels, pending/running/completed/failed/expired, update versions, snapshot metrics, real service 0/1/2/3 progress, health/expected idle, close/reopen, connection removal/cancel/reload, failed-attempt removal/error/reload, detail selection, read-only actions, lost-response receipt reuse, WOL status, pairing/cancellation, fleet access, DE/EN and responsive 390/768/1440.';

}
`.replaceAll(
    "http://127.0.0.1:18743",
    origin,
  );
const result = execFileSync(
  "/bin/bash",
  [cli, "--session", "lumen-devices-impl", "run-code", code],
  { encoding: "utf8" },
);
require("node:fs").writeFileSync(".runtime/devices-browser-full.log", result);
if (result.includes("### Error") || !/### Result\s+"PASS:/.test(result)) throw Error(result);
console.log(result.split("\n").find((l) => l.startsWith('"PASS:')));
