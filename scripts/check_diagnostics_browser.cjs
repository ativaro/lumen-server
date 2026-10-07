// Isolated API fixtures; run after opening the named Playwright CLI session.
const { execFileSync } = require("node:child_process");
const cli = process.env.LUMEN_PLAYWRIGHT_CLI;
if (!cli) throw Error("Set LUMEN_PLAYWRIGHT_CLI");
const origin = process.env.LUMEN_BROWSER_TEST_URL;
if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin || ""))
  throw Error("Loopback fixture required");
const code = String.raw`async page => {
  const now = new Date().toISOString();
  const devices = ['Arbeitsplatz','Notebook','Studio'].map((name,i)=>({id:'d'+i,name,capabilities:['desktop','system_read'],inventory:{status_access:true},snapshot:{measured:now,cores:4,cpu:12.5,memory_used:2147483648,memory_total:8589934592,disk_used:12884901888,disk_total:68719476736},revoked:false,last_seen:i===2?null:now}));
  let batch=null, calls=[], lost=true, groups=[], management=null, schedules=[];
  await page.route('**/api/**', async route=>{
    const path = new URL(route.request().url()).pathname;
    let data=[];
    if(path==='/api/events/stream') return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if(path==='/api/me')data={user:{id:'fixture',name:'Testkonto',email:'fixture@test.invalid',admin:true,csrf:'fixture'},workspaces:[{id:'private',title:'Mein Bereich',private:true,role:'owner'}]};
    if(path==='/api/conversations')data={items:[],next:null};
    if(path==='/api/provider')data={configured:false};
    if(path==='/api/security')data={totp:false};
    if(path==='/api/health')data={worker:true};
    if(path==='/api/devices')data=devices;
    if(path==='/api/device-groups')data=groups;
    if(path==='/api/device-schedules')data=schedules;
    if(path.startsWith('/api/device-schedules/')){data={id:path.split('/').pop(),...route.request().postDataJSON(),enabled:true,next_run:now};schedules=[data];}
    if(path==='/api/managed-devices')data=[{id:'managed',name:'Managed desktop',owned:true,operations:['services','update-check','update-apply']}];
    if(path==='/api/device-management'){
      const body=route.request().postDataJSON();
      management={id:body.request_id,actions:[{id:'managed-action',device_id:'managed',state:'completed',result:{operation:body.operation,version:body.operation==='update-check'?'a'.repeat(40):null,services:body.operation==='services'?{'lumen-watch.service':'active'}:undefined}}]};data=management;
    }
    if(path.startsWith('/api/device-groups/')) {
      const id=path.split('/').pop();
      if(route.request().method()==='DELETE')groups=groups.filter(g=>g.id!==id);
      else { data={id,...route.request().postDataJSON()}; groups=[data]; }
    }
    if(path==='/api/system')data={scope:'host',cpu_total:1000,cpu_busy:100,memory_total:16000000000,memory_used:2000000000};
    if(path==='/api/device-diagnostics'){
      const body=route.request().postDataJSON();calls.push(body);
      batch={id:body.request_id,actions:body.devices.map(id=>({id:'a'+id,device_id:id,state:id==='d0'?'completed':id==='d1'?'failed':'pending',expired:id==='d2',result:id==='d0'?{measured:now,cpu:12.5,memory_used:2147483648,memory_total:8589934592,disk_used:12884901888,disk_total:68719476736}:null}))};
      if(lost){lost=false;return route.abort('failed');}
      data=batch;
    }
    if(path.startsWith('/api/device-diagnostics/'))data=batch;
    return route.fulfill({json:data});
  });
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  await page.goto('${origin}');
  await page.getByRole('button',{name:'Geräte',exact:true}).click();
  await page.getByRole('button',{name:'Mehrere Geräte',exact:true}).click();
  await page.getByRole('heading',{name:'Desktops gemeinsam prüfen'}).waitFor();
  await page.getByRole('checkbox',{name:/Managed desktop/}).check();
  await page.getByRole('button',{name:'Auf ausgewählten Geräten ausführen'}).click();
  await page.getByText('lumen-watch.service: active',{exact:true}).waitFor();
  await page.getByLabel('Aktion',{exact:true}).selectOption('update-check');
  await page.getByRole('checkbox',{name:/Managed desktop/}).check();
  await page.getByRole('button',{name:'Auf ausgewählten Geräten ausführen'}).click();
  await page.getByRole('button',{name:'Diese Version verwenden'}).click();
  if(await page.getByLabel('Geprüfte Version',{exact:true}).inputValue()!=='a'.repeat(40))throw Error('Checked version lost');
  await page.getByText('Diese Auswahl regelmäßig ausführen',{exact:true}).click();
  await page.getByLabel('Name',{exact:true}).fill('Pilot-Ring');
  await page.getByLabel('Erster Lauf',{exact:true}).fill('2027-01-01T09:00');
  await page.getByRole('button',{name:'Zeitplan speichern'}).click();
  await page.getByText('Pilot-Ring',{exact:true}).waitFor();
  if(schedules.length!==1 || schedules[0].request.devices[0]!=='managed')throw Error('Schedule scope lost');
  for(const name of ['Arbeitsplatz','Notebook','Studio'])await page.getByRole('checkbox',{name:new RegExp(name)}).check();
  await page.getByLabel('Gruppenname',{exact:true}).fill('Büro');
  await page.getByRole('button',{name:'Auswahl speichern',exact:true}).click();
  await page.getByRole('option',{name:'Büro',exact:true}).waitFor({state:'attached'});
  if(groups.length!==1 || groups[0].devices.length!==3)throw Error('Group selection not persisted');
  await page.getByRole('button',{name:'Systemstatus anfragen',exact:true}).click();
  await page.getByRole('dialog').getByRole('button',{name:'Übermittlung erneut prüfen'}).click();
  await page.getByRole('cell',{name:'12.5 %',exact:true}).waitFor();
  if(calls.length!==2 || calls[0].request_id!==calls[1].request_id)throw Error('Lost response created a new receipt');
  for(const width of [390,768,1440]){
    await page.setViewportSize({width,height:1000});
    if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1))throw Error('Page overflow '+width);
  }
  await page.screenshot({path:'output/playwright/device-diagnostics.png',fullPage:true});
  await page.getByRole('button',{name:'Nur fehlgeschlagene oder abgelaufene Ziele erneut anfragen'}).click();
  await page.getByText('0 / 2 Abgeschlossen',{exact:true}).waitFor();
  if(calls[2].devices.includes('d0') || calls[2].devices.length!==2 || calls[2].request_id===calls[1].request_id)throw Error('Successful device was retried');
  await page.getByRole('button',{name:'Schließen',exact:true}).click();
  await page.getByLabel('Sprache / Language').selectOption('en');
  await page.getByRole('button',{name:'Multiple devices',exact:true}).click();
  await page.getByRole('heading',{name:'Check desktops together'}).waitFor();
  return 'PASS: device selection, lost-response receipt replay, per-target results, failed-only retry, DE/EN and responsive widths.';
}`;
const output = execFileSync(
  "/bin/bash",
  [
    cli,
    "--session",
    process.env.LUMEN_PLAYWRIGHT_SESSION || "lumen-diagnostics",
    "run-code",
    code,
  ],
  { encoding: "utf8" },
);
if (output.includes("### Error")) throw Error(output);
console.log(output);
