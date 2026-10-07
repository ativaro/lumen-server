// Isolated browser fixture; no network wake packets are emitted.
const { execFileSync } = require("node:child_process");
const cli = process.env.LUMEN_PLAYWRIGHT_CLI,
  origin = process.env.LUMEN_BROWSER_TEST_URL;
if (!cli || !/^http:\/\/127\.0\.0\.1:\d+$/.test(origin || ""))
  throw Error("CLI and loopback fixture required");
const code = String.raw`async page=>{
const now=new Date().toISOString();let requests=[],profile=null,wake=null,lose=true;
const devices=[{id:'target',name:'Arbeitsplatz',revoked:false,capabilities:[],last_seen:null},{id:'relay',name:'Heimserver',revoked:false,capabilities:['desktop','wake'],last_seen:now}];
await page.route('**/api/**',async r=>{
 const p=new URL(r.request().url()).pathname, method=r.request().method();let data=[];
 if(p==='/api/events/stream')return r.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
 if(p==='/api/me')data={user:{id:'fixture',name:'Test',email:'test@test.invalid',admin:false,csrf:'fixture'},workspaces:[{id:'private',title:'Mein Bereich',private:true,role:'owner'}]};
 if(p==='/api/conversations')data={items:[],next:null};
 if(p==='/api/provider')data={configured:false};
 if(p==='/api/security')data={totp:false};
 if(p==='/api/health')data={worker:true};
 if(p==='/api/devices')data=devices;
 if(p==='/api/system')data={scope:'host',cpu_total:1000,cpu_busy:100,memory_total:16000000000,memory_used:2000000000};
 if(p==='/api/devices/target/wake'){
  if(method==='PUT'){profile=r.request().postDataJSON();devices[0].wake_profile=profile;data={ok:true};}
  if(method==='DELETE'){delete devices[0].wake_profile;data={ok:true};}
  if(method==='POST'){const body=r.request().postDataJSON();requests.push(body);wake={id:body.request_id,state:'completed',created:now};if(lose){lose=false;return r.abort('failed');}data=wake;}
 }
 if(p.startsWith('/api/desktop-actions/'))data=wake;
 return r.fulfill({json:data});
});
await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
await page.goto('${origin}');await page.getByRole('button',{name:'Geräte',exact:true}).click();
await page.getByText('Wake-on-LAN einrichten',{exact:true}).first().click();
await page.getByLabel('MAC-Adresse des Zielgeräts').fill('02:11:22:33:44:55');
await page.getByLabel('Broadcast-Adresse des Netzwerks').fill('192.168.150.255');
await page.getByRole('button',{name:'Speichern',exact:true}).click();
await page.getByRole('button',{name:'Gerät aufwecken',exact:true}).click();
await page.getByRole('button',{name:'Übermittlung erneut prüfen',exact:true}).click();
await page.getByText('Wecksignal gesendet. Auf Verbindung des Geräts warten.',{exact:true}).waitFor();
if(profile.relay!=='relay'||profile.mac!=='02:11:22:33:44:55'||requests.length!==2||requests[0].request_id!==requests[1].request_id)throw Error('Wrong profile or duplicate request');
for(const width of [390,768,1440]){await page.setViewportSize({width,height:1000});if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth+1))throw Error('Overflow '+width);}
await page.screenshot({path:'output/playwright/device-wake.png',fullPage:true});
await page.getByLabel('Sprache / Language').selectOption('en');await page.getByRole('button',{name:'Wake device',exact:true}).waitFor();
await page.getByRole('button',{name:'Remove Wake-on-LAN',exact:true}).click();
await page.getByRole('button',{name:'Wake device',exact:true}).waitFor({state:'detached'});
return 'PASS: configure relay/MAC/network, wake receipt replay, truthful sent status, removal, DE/EN, responsive layout; no packets sent.';
}`;
const result = execFileSync(
  "/bin/bash",
  [cli, "--session", "lumen-wake", "run-code", code],
  { encoding: "utf8" },
);
if (result.includes("### Error")) throw Error(result);
console.log(result.split("\n").find((l) => l.includes("PASS:")));
