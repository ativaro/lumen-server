// Loopback-only fixtures; no personal account or real QR credential is used.
const { execFileSync } = require('node:child_process');
const cli=process.env.LUMEN_PLAYWRIGHT_CLI, origin=process.env.LUMEN_BROWSER_TEST_URL;
if(!cli || !/^http:\/\/127\.0\.0\.1:\d+$/.test(origin||''))throw Error('CLI and loopback fixture required');
const setup="async page => {\n await page.route('**/api/**', async route => {\n  const p=new URL(route.request().url()).pathname; let data=[];\n  if(p==='/api/status') data={ready:true,version:'test',service:'Lumen Server'};\n  if(p==='/api/me') data={user:{id:'fixture',name:'Alex',email:'alex@example.test',csrf:'fixture',admin:false}};\n  if(p==='/api/security')data={two_factor:false};\n  if(p==='/api/health')data={worker:true};\n  if(p==='/api/sync-preferences')data={enabled:false,revision:0,profile:{language:'de',appearance:'graphite'}};\n  if(p==='/api/notifications')data={items:[],next:null,unread:0};\n  if(p==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\\n\\n'});\n  if(p==='/api/auth/mobile') data={id:'fixture',token:'a'.repeat(43),expires:new Date(Date.now()+120000).toISOString()};\n  if(p==='/api/auth/mobile/fixture') data={state:'waiting',check_code:null};\n  await route.fulfill({json:data});\n });\n await page.goto('ORIGIN/?app=settings');\n}";
const check="async page => {\n const assert=(v,m)=>{if(!v)throw Error(m)};\n const card=page.locator('.mobile-login');\n await card.getByRole('img').waitFor();\n assert(await card.getByRole('img').evaluate(img=>img.complete&&img.naturalWidth>0),'QR image not rendered');\n for(const width of [1440,390]) {\n  await page.setViewportSize({width,height:1000});\n  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Horizontal overflow');\n  await card.screenshot({path:'output/playwright/mobile-qr-'+width+'.png'});\n }\n await page.route('**/api/auth/mobile/fixture',r=>r.fulfill({json:{state:'claimed',check_code:'123456'}}));\n await card.getByText('123456',{exact:true}).waitFor();\n assert(await card.getByRole('img').count()===0,'Claimed QR remains visible');\n await page.route('**/api/auth/mobile/fixture/approve',r=>r.fulfill({json:{ok:true}}));\n await card.getByRole('button',{name:'Nummer stimmt \u00b7 Verbindung erlauben',exact:true}).click();\n await card.getByText('Best\u00e4tigt. Anmeldung auf dem iPhone l\u00e4uft \u2026',{exact:true}).waitFor();\n await page.route('**/api/auth/mobile/fixture',r=>r.fulfill({json:{state:'connected',check_code:'123456'}}));\n await page.route('**/api/auth/mobile/sessions',r=>r.fulfill({json:[{id:'fixture',expires:new Date(Date.now()+60000).toISOString()}]}));\n await card.getByRole('heading',{name:'iPhone verbunden',exact:true}).waitFor();\n let cancelledConnected=false;\n await page.route('**/api/auth/mobile/fixture',r=>{ if(r.request().method()==='DELETE')cancelledConnected=true; return r.fulfill({json:{ok:true}}); });\n await card.getByRole('button',{name:'Fertig',exact:true}).click();\n await page.waitForTimeout(100);\n assert(!cancelledConnected,'Finishing revoked completed session');\n await card.getByRole('button',{name:'iPhone verbinden',exact:true}).click();\n await page.route('**/api/auth/mobile/fixture',r=>r.fulfill({status:410,json:{detail:'Code abgelaufen. Bitte erneut starten.'}}));\n await card.getByRole('alert').waitFor();\n assert(await card.getByRole('img').count()===0,'Expired code remains visible');\n await page.setViewportSize({width:1440,height:1000});\n return {passed:true,viewports:[1440,390],checks:['QR rendering','claim','approval','completion without revocation','expiry']};\n}\n";
function run(code) { return execFileSync('bash',[cli,'--session','lumen-qr','run-code',code],{encoding:'utf8',maxBuffer:3000000}); }
run(setup.replaceAll('ORIGIN',origin));
run(`async page => { await page.getByRole('navigation',{name:'Einstellungen',exact:true}).getByRole('button',{name:'Anmeldung und Sicherheit',exact:true}).click(); await page.getByRole('button',{name:'iPhone verbinden',exact:true}).click(); }`);
const result=run(check); console.log(result.split('### Ran Playwright code')[0]);
if(!/"passed"\s*:\s*true/.test(result))process.exitCode=1;

// The browser can lose the status reply even after the phone has exchanged the code.
const pairing=run(`async page => {
  const origin=new URL(page.url()).origin;
  await page.route('**/api/notifications/feed**',r=>r.fulfill({json:{items:[],next:null}}));
  await page.route('**/api/conversations',r=>r.fulfill({json:{items:[],next:null}}));
  await page.route('**/api/system',r=>r.fulfill({json:{unavailable:true}}));
  const phone={id:'phone',name:'Lumen Mobile',kind:'mobile',created:new Date().toISOString(),
    revoked:false,session_active:false,capabilities:['notes']};
  await page.route('**/api/devices',r=>r.fulfill({json:[phone]}));
  await page.route('**/api/devices/phone/data-access',r=>r.fulfill({json:{areas:['notes'],revision:1,revoked:false}}));
  await page.goto(origin+'/?device=phone');
  const detail=page.locator('.dw-detail .dw-status'), list=page.locator('.dw-device small');
  await detail.waitFor();
  const failures=[];
  for(const [language,label] of [['de','Sitzung abgelaufen'],['en','Session expired']]){
    await page.getByLabel('Sprache / Language').selectOption(language);
    await page.waitForFunction(lang=>document.documentElement.lang===lang,language);
    if(await detail.innerText()!==label || !(await list.innerText()).includes(label)) failures.push(label);
  }
  await page.getByLabel('Sprache / Language').selectOption('de');
  await page.getByRole('button',{name:'Verbindung trennen',exact:true}).waitFor();
  const dialog=page.getByRole('dialog');
  let deletes=0, fail=false;
  await page.route('**/api/auth/mobile/fixture',r=>{
    if(r.request().method()==='DELETE'){ deletes++; return r.fulfill({json:{ok:true}}); }
    return fail ? r.fulfill({status:503,json:{detail:'Abruffehler'}}) : r.fulfill({json:{state:'waiting',check_code:null}});
  });
  const start=async()=>{
    await page.getByRole('button',{name:'Gerät hinzufügen',exact:true}).click();
    await dialog.getByRole('button',{name:/Lumen Mobile/}).click();
    await dialog.getByRole('button',{name:'iPhone verbinden',exact:true}).click();
  };
  const close=()=>dialog.getByRole('button',{name:'Schließen',exact:true}).click();
  await start();
  await dialog.getByRole('img').waitFor();
  await close();
  await start();
  await dialog.getByRole('img').waitFor();
  if(deletes) failures.push('DELETE on close');
  const before=deletes;
  await dialog.getByRole('button',{name:'Abbrechen',exact:true}).click();
  await dialog.getByRole('button',{name:'iPhone verbinden',exact:true}).waitFor();
  await close();
  if(deletes!==before+1) failures.push('Expected one explicit DELETE');
  const afterCancel=deletes;
  fail=true;
  await start();
  await dialog.getByRole('alert').waitFor();
  await close();
  await page.goto(origin+'/?app=home');
  await page.locator('.dashboard-overview summary').click();
  const dashboard=page.locator('.dashboard-device small');
  if(!(await dashboard.innerText()).includes('Sitzung abgelaufen')) failures.push('Dashboard');
  if(deletes!==afterCancel) failures.push('DELETE on poll failure');
  if(failures.length) throw Error(failures.join(', '));
  return {passed:true,checks:['expired DE/EN','close','explicit cancel','poll failure','dashboard']};
}`);
console.log(pairing.split('### Ran Playwright code')[0]);
if(!/"passed"\s*:\s*true/.test(pairing))process.exitCode=1;
