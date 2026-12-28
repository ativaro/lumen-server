async page => {
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private loopback fixture required');
  const assert=(value,message)=>{if(!value)throw Error(message);};
  await page.addInitScript(()=>localStorage.setItem('lumen-language','de'));
  const id='60000000-0000-4000-8000-000000000001';let areas=[],paired=null;
  await page.unroute('**/api/**');
  await page.route('**/api/**',route=>{
    const request=route.request(),path=new URL(request.url()).pathname,method=request.method();
    const send=json=>route.fulfill({json});
    if(path==='/api/me')return send({user:{id:'30000000-0000-4000-8000-000000000001',name:'Lumen QA',email:'synthetic@invalid.test',admin:false,csrf:'synthetic'},can_create:true});
    if(path==='/api/devices')return send([{id,name:'Lumen Test Desktop',kind:'desktop',capabilities:['tasks'],revoked:false,last_seen:null,created:'2026-10-21T10:00:00Z'}]);
    if(path==='/api/managed-devices'||path==='/api/desktop-actions')return send([]);
    if(path==='/api/devices/'+id+'/data-access'){
      if(method==='PUT'){const body=request.postDataJSON();areas=body.areas;return send({areas,revision:2,revoked:false});}
      return send({areas,revision:1,revoked:false});
    }
    if(path==='/api/device-pairings'&&method==='POST'){paired=request.postDataJSON();return send({id:'70000000-0000-4000-8000-000000000001',code:'x'.repeat(44)});}
    if(path.startsWith('/api/device-pairings/'))return send({state:'pending'});
    return send({});
  });
  await page.goto(origin+'/?app=devices&device='+id);
  await page.getByRole('button',{name:'Serverdaten',exact:true}).click();
  for(const label of ['Lumen Code','Lumen Compose','Lumen Audio Studio']){
    const checkbox=page.getByRole('checkbox',{name:label,exact:true});await checkbox.waitFor();assert(!await checkbox.isChecked(),'Unexpected existing grant');await checkbox.check();
  }
  await page.getByRole('button',{name:'Datenfreigaben speichern',exact:true}).click();
  for(let i=0;areas.length!==3&&i<30;i++)await page.waitForTimeout(20);
  assert(['code','translate','media'].every(key=>areas.includes(key)),'Save omitted app scopes');
  await page.getByRole('button',{name:'Gerät hinzufügen',exact:true}).click();
  await page.getByRole('button',{name:'Lumen Desktop Computer verbinden',exact:true}).click();
  const dialog=page.getByRole('dialog');
  assert(/Arch Linux.*CachyOS.*KDE Plasma.*Browser/.test(await dialog.innerText())&&
    await dialog.locator('a[href="https://github.com/ativaro/lumen"]').count()===1,'Desktop requirements and installation source');
  for(const label of ['Lumen Code','Lumen Compose','Lumen Audio Studio']){
    const checkbox=dialog.getByRole('checkbox',{name:label,exact:true});await checkbox.waitFor();assert(!await checkbox.isChecked(),'Pairing widened the explicit default');await checkbox.check();
  }
  await dialog.getByRole('checkbox',{name:'Serveraufträge',exact:true}).check();
  await dialog.getByRole('button',{name:'Verbindungsanfrage erstellen',exact:true}).click();
  for(let i=0;!paired&&i<30;i++)await page.waitForTimeout(20);
  assert(['code','translate','media','tasks'].every(key=>paired.capabilities.includes(key)),'Pairing omitted selected app scopes');
  await page.setViewportSize({width:1440,height:1100});await page.screenshot({path:'output/playwright/audio-studio/device-app-grants.png',fullPage:true});
  return {passed:true,apiMocked:true,areas,pairedCapabilities:paired.capabilities};
}
