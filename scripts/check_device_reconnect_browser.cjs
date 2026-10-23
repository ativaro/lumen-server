// Synthetic fixtures: never pair, disconnect or remove a personal device.
const {execFileSync} = require('node:child_process');
const cli = process.env.LUMEN_PLAYWRIGHT_CLI, origin = process.env.LUMEN_BROWSER_TEST_URL;
if (!cli || !/^http:\/\/127\.0\.0\.1:\d+$/.test(origin || '')) throw Error('Loopback fixture required');
const code = String.raw`async page => {
 const assert=(ok,message)=>{if(!ok)throw Error(message)}, errors=[], writes=[];
 page.on('pageerror',e=>errors.push(e.message));
 const now=new Date().toISOString();
 const devices=[{id:'desktop-qa',name:'Lumen QA Desktop',kind:'desktop',capabilities:['notes'],created:now,revoked:true},
 {id:'mobile-qa',name:'Lumen Mobile',kind:'mobile',capabilities:['notes'],created:now,revoked:false}];
 let pairing=null, mobile=null, failRemove=true;
 await page.route('**/api/**',async route=>{
  const req=route.request(),url=new URL(req.url()),p=url.pathname,m=req.method();let data=[];
  if(p==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
  if(m!=='GET')writes.push({p,m,body:req.postDataJSON()});
  if(p==='/api/me')data={user:{id:'qa',name:'Lumen QA',email:'qa@test.invalid',admin:false,csrf:'qa'}};
  if(p==='/api/conversations')data={items:[],next:null};
  if(p==='/api/provider')data={configured:false};
  if(p==='/api/security')data={totp:false};
  if(p==='/api/health')data={worker:true};
  if(p==='/api/devices'){assert(!url.searchParams.has('include_removed'),'Removed entries reappear');data=devices;}
  if(p.endsWith('/data-access'))data={areas:['notes'],revision:1,revoked:false};
  if(p.endsWith('/disconnection'))data={...devices[0],backup:{state:'retain',kind:'filesystem',objects:2,bytes:1024,active_recoveries:0}};
  if(p==='/api/device-pairings'&&m==='POST'){assert(req.postDataJSON().target_device_id==='desktop-qa','Lost desktop identity');assert(req.postDataJSON().capabilities.join()==='notes','Permissions expanded');pairing={id:'pair-qa',state:'pending',code:'fixture-code'};data=pairing;}
  if(p==='/api/device-pairings/pair-qa'){data=m==='DELETE'?{ok:true}:pairing;}
  if(p==='/api/auth/mobile'&&m==='POST'){assert(req.postDataJSON().target_device_id==='mobile-qa','Lost mobile identity');mobile={id:'mobile-ticket',token:'fixture-token',expires:new Date(Date.now()+120000).toISOString()};data=mobile;}
  if(p==='/api/auth/mobile/mobile-ticket')data=m==='DELETE'?{ok:true}:{state:'waiting',check_code:null};
  if(p==='/api/devices/desktop-qa'&&m==='DELETE'){
   assert(url.searchParams.get('remove')==='true','Disconnect used as removal');
   if(failRemove){failRemove=false;return route.fulfill({status:503,json:{detail:'Synthetic removal error'}});}
   devices.splice(0,1);data={ok:true};
  }
  return route.fulfill({json:data});
 });
 await page.goto('ORIGIN/?app=devices&device=desktop-qa');
 await page.getByRole('heading',{name:'Deine Geräte.',exact:true}).waitFor();
 await page.getByRole('button',{name:'Verbindung wiederherstellen',exact:true}).click();
 let dialog=page.getByRole('dialog');
 await dialog.getByRole('heading',{name:'Verbindung wiederherstellen',exact:true}).waitFor();
 assert(await dialog.locator('input[name=name]').inputValue()==='Lumen QA Desktop','Existing name lost');
 await dialog.locator('button.primary').click();
 await dialog.getByRole('link',{name:'In Lumen Desktop öffnen',exact:true}).waitFor();
 await page.screenshot({path:'/mnt/data/home/user/Lumen-Development/device-reconnect-20261023/reconnect-desktop-graphite.png'});
 await dialog.getByRole('button',{name:'Anfrage abbrechen',exact:true}).click();
 await page.getByRole('button',{name:'Gerät hinzufügen',exact:true}).click();
 dialog=page.getByRole('dialog');
 await dialog.getByLabel('Bestehendes Gerät wiederverbinden').selectOption('mobile-qa');
 await dialog.getByRole('button',{name:'iPhone verbinden',exact:true}).click();
 await dialog.getByRole('img',{name:'QR-Code mit der iPhone-Kamera scannen'}).waitFor();
 await dialog.getByRole('button',{name:'Abbrechen',exact:true}).click();
 await dialog.getByRole('button',{name:'Schließen',exact:true}).click();
 await page.getByRole('button',{name:'Gerät entfernen',exact:true}).click();
 dialog=page.getByRole('dialog');
 for(const theme of ['graphite','glass','atelier','midnight'])for(const width of [390,1440]){
  await page.setViewportSize({width,height:1080});
  await page.evaluate(theme=>document.documentElement.dataset.theme=theme,theme);
  assert(await dialog.evaluate(e=>e.scrollWidth<=e.clientWidth+1),'Removal dialog overflow');
  await page.screenshot({path:'/mnt/data/home/user/Lumen-Development/device-reconnect-20261023/remove-device-'+theme+'-'+width+'.png'});
 }
 await dialog.getByRole('button',{name:'Abbrechen',exact:true}).click();
 assert(devices.length===2,'Cancel removed device');
 await page.getByRole('button',{name:'Gerät entfernen',exact:true}).click();
 await dialog.getByRole('button',{name:'Entfernen und Daten behalten',exact:true}).click();
 await dialog.getByRole('alert').getByText('Synthetic removal error').waitFor();
 assert(devices.length===2,'Failed removal changed state');
 await dialog.getByRole('button',{name:'Entfernen und Daten behalten',exact:true}).click();
 await dialog.waitFor({state:'hidden'});
 assert(devices.length===1,'Removal failed');
 await page.reload();await page.getByRole('heading',{name:'Deine Geräte.',exact:true}).waitFor();
 await page.waitForFunction(()=>document.querySelectorAll('.dw-device').length===1);
 assert(await page.locator('.dw-device').count()===1,'Removed device returned');
 assert(errors.length===0,errors.join('; '));
 return {passed:true,desktopReconnect:true,mobileReconnect:true,cancel:true,removeRetry:true,persistentRemoval:true,themes:4,widths:[390,1440],errors,writes:writes.length};
}`.replaceAll('ORIGIN',origin);
process.stdout.write(execFileSync('/bin/bash',[cli,'--session','lumen-device-reconnect','run-code',code],{encoding:'utf8',maxBuffer:2*1024*1024}));
