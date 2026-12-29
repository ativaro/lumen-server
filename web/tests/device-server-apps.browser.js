async page => {
  const origin=new URL(page.url()).origin;
  if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Private loopback fixture required');
  const assert=(value,message)=>{if(!value)throw Error(message);};
  await page.addInitScript(()=>{localStorage.setItem('lumen-language','de');
    Object.defineProperty(navigator,'clipboard',{value:{writeText:async text=>{window.copied=text;}}});});
  // The address offers the public root of the server's own authority; the answer waits until the test lets it go.
  let own=true,release;const held=new Promise(resolve=>{release=resolve;});
  await page.route('**/lumen-server-ca.crt',async route=>{
    if(!own)return route.fulfill({status:404,body:''});
    await held;return route.fulfill({body:'-----BEGIN CERTIFICATE-----\nTUlJ+synth/etic\nQ0VSVA==\n-----END CERTIFICATE-----\n'});
  });
  const ask='Verbindungsanfrage erstellen',needs='Braucht Lumen Desktop 1.2.0-280 oder neuer.';
  const id='60000000-0000-4000-8000-000000000001';let areas=[],paired=null;
  const desktop={id,name:'Lumen Test Desktop',kind:'desktop',capabilities:['tasks'],revoked:false,last_seen:null,created:'2026-10-21T10:00:00Z'};
  let device=desktop;
  await page.unroute('**/api/**');
  await page.route('**/api/**',route=>{
    const request=route.request(),path=new URL(request.url()).pathname,method=request.method();
    const send=json=>route.fulfill({json});
    if(path==='/api/me')return send({user:{id:'30000000-0000-4000-8000-000000000001',name:'Lumen QA',email:'synthetic@invalid.test',admin:false,csrf:'synthetic'},can_create:true});
    if(path==='/api/devices')return send([device]);
    if(path==='/api/devices/'+id+'/disconnection')return send({id,name:device.name,revoked:device.revoked,capabilities:device.capabilities,
      backup:{state:'undecided',kind:'local',bytes:0,objects:0,active_recoveries:0}});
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
  assert(await dialog.getByRole('button',{name:ask,exact:true}).isDisabled(),'A link could be made before the certificate was known');
  release();
  await dialog.getByRole('button',{name:ask,exact:true}).click();
  for(let i=0;!paired&&i<30;i++)await page.waitForTimeout(20);
  assert(['code','translate','media','tasks'].every(key=>paired.capabilities.includes(key)),'Pairing omitted selected app scopes');
  await page.setViewportSize({width:1440,height:1100});await page.screenshot({path:'output/playwright/audio-studio/device-app-grants.png',fullPage:true});
  const link=dialog.getByRole('link',{name:'In Lumen Desktop öffnen'});
  const href=await link.getAttribute('href'),sent=new URL(href).searchParams;
  assert(sent.get('ca')==='TUlJ+synth/eticQ0VSVA=='&&sent.get('server')===origin&&sent.get('code')==='x'.repeat(44),'Link lacks the certificate: '+href);
  await dialog.getByRole('button',{name:'Verbindungslink kopieren',exact:true}).click();
  assert(await page.evaluate(()=>window.copied)===href,'Copy and open differ');
  await dialog.getByText(needs,{exact:true}).waitFor();
  await page.screenshot({path:'output/playwright/audio-studio/pairing-own-certificate.png'});
  await page.setViewportSize({width:390,height:844});
  await page.screenshot({path:'output/playwright/audio-studio/pairing-own-certificate-narrow.png'});
  // With a public certificate the link stays as it was, and no version is named.
  own=false;await page.setViewportSize({width:1440,height:1100});await page.goto(origin+'/?app=devices&device='+id);
  await page.getByRole('button',{name:'Gerät hinzufügen',exact:true}).click();
  await page.getByRole('button',{name:'Lumen Desktop Computer verbinden',exact:true}).click();
  await dialog.getByRole('button',{name:ask,exact:true}).click();
  const plain=await link.getAttribute('href');
  assert([...new URL(plain).searchParams.keys()].join()==='server,id,code','Link changed without a certificate: '+plain);
  assert(!await dialog.getByText(needs,{exact:true}).count(),'Version named without a certificate');
  // Lumen Desktop drops what it kept of unsent chat messages when its connection ends: both ways there say so.
  const lost='Noch nicht gesendete Chat-Nachrichten und Chat-Entwürfe auf diesem Gerät gehen dabei verloren.';
  const removal=async shown=>{
    await page.goto(origin+'/?app=devices&device='+id);
    await page.getByRole('button',{name:'Gerät entfernen',exact:true}).click();
    await dialog.getByRole('button',{name:'Entfernen und Daten behalten',exact:true}).waitFor();
    assert(await dialog.getByText(lost,{exact:true}).count()===(shown?1:0),'Removal of '+device.name+' says '+(shown?'nothing':'it')+' about unsent messages');
    await dialog.getByRole('button',{name:'Abbrechen',exact:true}).click();
  };
  await removal(true);
  await page.getByRole('button',{name:'Verbindung',exact:true}).click();
  await page.getByRole('button',{name:'Verbindung trennen',exact:true}).click();
  await dialog.getByText(lost,{exact:true}).waitFor();
  await dialog.getByRole('button',{name:'Abbrechen',exact:true}).click();
  // Already disconnected it went with the disconnection, and an iPhone loses nothing of the kind here.
  device={...desktop,name:'Getrennter Desktop',revoked:true};await removal(false);
  device={...desktop,name:'Lumen Mobile',kind:'mobile',capabilities:[]};await removal(false);
  return {passed:true,apiMocked:true,areas,pairedCapabilities:paired.capabilities};
}
