const { execFileSync } = require('node:child_process');
const cli = process.env.LUMEN_PLAYWRIGHT_CLI;
const origin = process.env.LUMEN_BROWSER_TEST_URL;
if (!cli || !/^http:\/\/127\.0\.0\.1:\d+$/.test(origin || '')) throw Error('Loopback fixture URL required');
const code = String.raw`async page => {
page.setDefaultTimeout(15000);await page.unrouteAll();const errors=[];page.on('pageerror',e=>errors.push(e.message));
const now=new Date().toISOString(),expires=new Date(Date.now()+86400000).toISOString();
let desktops=[{id:'desktop',name:'Arbeitsplatz',capabilities:['desktop'],created:now,last_seen:null,revoked:false}];
let mobile=[{id:'phone',created:now,expires}],deleted=0,fail=true;const requests=[];
await page.route('**/api/**',async route=>{
const req=route.request(),url=new URL(req.url()),p=url.pathname;requests.push(p+url.search);
let data=[];
if(p==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
if(p==='/api/me')data={user:{id:'fixture',name:'Alex',email:'fixture@example.test',admin:true,csrf:'fixture'},workspaces:[{id:'private',title:'Privat',private:true,role:'owner'}]};
if(p==='/api/conversations')data={items:[],next:null};
if(p==='/api/provider')data={configured:false};
if(p==='/api/security')data={totp:false};
if(p==='/api/health')data={worker:true};
if(p==='/api/devices')data=[...desktops,...mobile.map(m=>({...m,name:'Lumen Mobile',kind:'mobile',revoked:!!m.revoked,capabilities:['notes']}))];
if(p==='/api/devices/phone/data-access')data={areas:['notes'],revision:1,revoked:!!mobile[0]?.revoked};
if(p==='/api/auth/mobile/sessions')data=mobile;
if(p==='/api/auth/mobile/sessions/phone'&&req.method()==='DELETE'){
 deleted++;if(fail){fail=false;return route.fulfill({status:503,json:{detail:'Test: Verbindung konnte nicht getrennt werden'}})}mobile[0].revoked=true;data={ok:true};
}
if(p==='/api/auth/mobile'&&req.method()==='POST')data={id:'grant',token:'x'.repeat(43),expires};
if(p==='/api/auth/mobile/grant')data={state:'waiting',check_code:null};
return route.fulfill({json:data});
});
const assert=(v,m)=>{if(!v)throw Error(m)};
await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
await page.goto(ORIGIN+'/?device=phone');
const detail=page.locator('.dw-detail'),list=page.getByRole('complementary',{name:'Meine Geräte'});
await detail.getByRole('heading',{name:'Lumen Mobile',exact:true}).waitFor();
assert(await list.getByRole('button',{name:/Lumen Mobile/}).count()===1,'Mobile missing');
assert(await detail.getByText('Verbunden',{exact:true}).count()===1,'Wrong status');
await detail.getByRole('checkbox',{name:'Alle Notizen',exact:true}).waitFor();
assert(await detail.getByRole('checkbox',{name:'Alle Projekte',exact:true}).count()===0,'Desktop areas offered to mobile');
await detail.getByRole('checkbox',{name:'Alle Drive-Dateien',exact:true}).check();
await detail.getByRole('button',{name:'Datenfreigaben speichern',exact:true}).click();
await detail.getByText('Datenfreigaben gespeichert. Mobile übernimmt sie beim nächsten Abgleich.').waitFor();
assert(await detail.getByRole('button',{name:'Aktionen',exact:true}).count()===0,'Desktop actions on phone');
assert(!requests.some(p=>p.includes('device_id=phone')),'Desktop history queried for mobile');
await page.getByRole('textbox',{name:'Geräte suchen'}).fill('mobile');
assert(await list.getByRole('button',{name:/Arbeitsplatz/}).count()===0,'Search mismatch');
await page.getByRole('textbox',{name:'Geräte suchen'}).fill('');
await list.getByRole('button',{name:/Arbeitsplatz/}).click();await detail.getByRole('heading',{name:'Arbeitsplatz',exact:true}).waitFor();
await list.getByRole('button',{name:/Lumen Mobile/}).click();await detail.getByRole('heading',{name:'Lumen Mobile',exact:true}).waitFor();
for(const width of [390,768,1440]){
 await page.setViewportSize({width,height:1050});
 assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Overflow '+width);
 await page.screenshot({path:'/tmp/lumen-mobile-devices-'+width+'.png',fullPage:true});
}
await page.getByLabel('Sprache / Language').selectOption('en');
await detail.getByText('Connected',{exact:true}).waitFor();await detail.getByRole('button',{name:'Disconnect',exact:true}).waitFor();
await page.getByLabel('Sprache / Language').selectOption('de');
await detail.getByRole('button',{name:'Verbindung trennen',exact:true}).click();await detail.getByRole('button',{name:'Abbrechen',exact:true}).click();assert(deleted===0,'Cancel revoked phone');
await detail.getByRole('button',{name:'Verbindung trennen',exact:true}).click();await detail.getByRole('button',{name:'Jetzt trennen',exact:true}).click();
await detail.getByRole('alert').waitFor();assert(mobile.length===1,'Failure removed phone');
await detail.getByRole('button',{name:'Jetzt trennen',exact:true}).click();await detail.getByText('Getrennt · verwaist',{exact:true}).waitFor();assert(deleted===2,'Unexpected revoke count');assert(await detail.getByRole('checkbox',{name:'Alle Notizen',exact:true}).isDisabled(),'Orphan rights editable');
await page.getByRole('button',{name:'Gerät hinzufügen',exact:true}).click();const dialog=page.getByRole('dialog');
await dialog.getByRole('button',{name:/Lumen Mobile/}).click();await dialog.getByRole('button',{name:'iPhone verbinden',exact:true}).click();
await dialog.getByRole('img',{name:'QR-Code mit der iPhone-Kamera scannen'}).waitFor();
await page.setViewportSize({width:390,height:1050});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'QR overflow');
await dialog.getByRole('button',{name:'Schließen',exact:true}).click();
await page.getByRole('button',{name:'Gerät hinzufügen',exact:true}).click();await dialog.getByRole('button',{name:/Lumen Desktop/}).click();await page.getByRole('dialog').waitFor();
// Mobile-only account must not render the desktop empty state.
desktops=[];mobile=[{id:'phone',created:now,expires}];await page.goto(ORIGIN+'/?device=phone');await detail.getByRole('heading',{name:'Lumen Mobile',exact:true}).waitFor();
mobile=[];await page.goto(ORIGIN+'/?device=phone');await page.getByRole('heading',{name:'Noch kein Gerät verbunden',exact:true}).waitFor();
assert(errors.length===0,errors.join(';'));
return 'PASS: mixed and mobile-only lists, selection, search, DE/EN, 390/768/1440, cancel, revoke failure/retry, add Desktop/Mobile and QR';
}`.replaceAll('ORIGIN',JSON.stringify(origin));
const output=execFileSync('/bin/bash',[cli,'-s=lumen-sync-sicherheit','run-code',code],{encoding:'utf8'});
require('node:fs').writeFileSync('/tmp/lumen-mobile-devices-browser.log',output);
if(output.includes('### Error')||!output.includes('PASS:'))throw Error(output.split('### Ran')[0]);
console.log(output.split('### Ran')[0]);
