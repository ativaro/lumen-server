// Synthetic first-use link on the normal sign-in page, including a closed and reopened tab.
async (page, capture) => {
  const origin = new URL(page.url()).origin;
  const token = '1'.repeat(64), id = '3'.repeat(64), other = '4'.repeat(64), asked = [];
  const sheet = {format:1,host:'lumen-'+'a'.repeat(64),key:'b'.repeat(64),repository:'c'.repeat(64),
    target:{endpoint:'https://objects.example.test',bucket:'lumen',region:'eu',prefix:'family',access:'fixture',secret:'synthetic'}};
  let available=false, sentCookie=false;
  let ready = false, running = false, starts = 0, error, empty = true;
  // The key the device offers, and what the last listing was asked with.
  let offered = 'fixture', asked_with;
  await page.addInitScript(()=>location.protocol!=="about:"&&localStorage.setItem('lumen-language',new URLSearchParams(location.search).get('lang')||'de'));
  await page.route('**/api/**',async route=>{
    const req=route.request(), path=new URL(req.url()).pathname;
    if(path==='/api/me') return route.fulfill({status:401,json:{}});
    if(path==='/api/status')return route.fulfill({json:{ready}});
    if(path==='/api/auth/restore') {
      sentCookie ||= !!(await req.allHeaders()).cookie;
      const body=req.postDataJSON();
      if(!available)return route.fulfill({json:{available:false,waiting:true}});
      if(body.token!==token)return route.fulfill({status:403,json:{detail:'Der Einrichtungscode stimmt nicht.'}});
      // Like the server: once accounts exist, it no longer answers. Otherwise the end of a restore raced with the poll.
      if(ready)return route.fulfill({status:409,json:{}});
      if(body.action==='availability')return route.fulfill({json:{available:true,running,error}});
      if(body.action==='host_key'){
        if(JSON.stringify(body).includes('synthetic'))throw Error('Password sent for the key');
        return route.fulfill({json:{host_key:'ssh-ed25519 '+offered,fingerprint:'SHA256:'+offered}});
      }
      if(body.action==='list')asked_with=body.sheet.target;
      if(body.sheet?.format===2 && (body.sheet.target.secret!==' synthetic '||!['nas.test','nas.new'].includes(body.sheet.target.address)))throw Error('Device access missing');
      if(body.sheet?.key!==sheet.key)throw Error('Wrong sheet');
      // Once empty, as a store may answer: the next try lists the snapshots.
      if(body.action==='list'&&empty){empty=false;return route.fulfill({json:[]});}
      if(body.action==='list')return route.fulfill({json:[{id,time:'2026-12-28T02:00:00Z',size:4294967296,missing:1,version:'1.2',compatible:true},
        {id:other,time:'2026-12-27T02:00:00Z',size:4294967296,missing:0,version:'1.2',compatible:true,left:['proton']},
        {id:'5'.repeat(64),time:'2026-12-26T02:00:00Z',size:4294967296,missing:0,version:'1.3',compatible:false}]});
      if(body.action==='details'&&[id,other].includes(body.id)){asked.push(body.id);return route.fulfill({json:body.id===id?['Reiseplan.pdf']:[]});}
      if(body.action!=='restore'||body.id!==id)throw Error('Wrong selection');
      running=true;starts++;return route.fulfill({json:{accepted:true}});
    }
    return route.fulfill({json:[]});
  });
  const url=origin+'/#setup='+token;
  const button=name=>page.getByRole('button',{name,exact:true});
  page.setDefaultTimeout(12000);
  await page.goto('about:blank');
  await page.context().addCookies([{name:'lumen_session',value:'outdated',url:origin}]);
  await page.goto(url);
  await button('Konto erstellen').waitFor();
  if(sentCookie)throw Error('Old session sent');
  const notice=page.getByText('Zum Zurückholen aus einer Sicherung muss der Update-Dienst laufen. Sobald er läuft, erscheint die Auswahl hier.');
  await notice.waitFor();
  // Whoever wants to restore is not told to create an account first.
  await page.getByText('Willst du eine Sicherung zurückholen, dann lege keines an.').waitFor();
  const above=await button('Konto erstellen').boundingBox();
  if((await notice.boundingBox()).y-above.y-above.height<8)throw Error('Notice sticks to the button');
  // Nobody gets stuck here: the command is one tap away and shown only then.
  const command=page.getByText('sudo /srv/lumen/lumen updates start',{exact:true});
  if(await command.isVisible())throw Error('Command shown unasked');
  await page.locator('.restore-wait summary').click();
  await command.waitFor();
  available=true;
  await button('Aus einer Sicherung zurückholen').waitFor();
  for(const theme of ['graphite','atelier']) for(const width of [1440,390]){
    await page.setViewportSize({width,height:920});
    await page.evaluate(t=>{document.documentElement.dataset.theme=t},theme);
    await page.waitForTimeout(350);
    if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth))throw Error('Clipped setup');
    if(capture)await capture('setup-'+theme+'-'+width);
  }
  await button('Aus einer Sicherung zurückholen').press('Enter');
  if(page.url().includes(token))throw Error('Setup fragment remained');
  await button('Angaben abtippen').click();
  for(const [key,value] of Object.entries({...sheet.target,host:sheet.host,key:sheet.key,repository:sheet.repository}))
    await page.locator('input[name="'+key+'"]').fill(value);
  // Typed from paper: 64 characters cannot be checked behind dots.
  for(const key of ['key','secret'])if(await page.locator('input[name="'+key+'"]').evaluate(input=>input.type)!=='text')throw Error('Typed blind: '+key);
  await button('Weiter').click();
  await button('Stände anzeigen').click();
  await page.getByText('Kein lesbarer Stand gefunden. Versuche es noch einmal. Bleibt die Liste leer, prüfe, ob du das richtige Blatt gewählt hast.').waitFor();
  await button('Stände anzeigen').click();
  await page.getByText(/Lücken.*1/).waitFor();
  await page.getByText('Die Proton-Verbindung kommt nicht mit. Verbinde Proton nach dem Zurückholen neu.',{exact:true}).waitFor();
  // A newer snapshot needs a newer server, and an account would make this one refuse the restore: host commands.
  if((await page.locator('.restore-form code').innerText()).split('\n').join('|')!=='check|download|install|link'.split('|').map(s=>'sudo /srv/lumen/lumen '+(s==='link'?s:'updates '+s)).join('|'))throw Error('Host commands');
  await page.getByText(/sudo \/srv\/lumen\/lumen link/).waitFor();
  if(await page.getByText('Reiseplan.pdf').count())throw Error('Unexpected filenames');
  await page.getByRole('radio').first().check();
  await button('Weiter').click();
  await page.getByText('Reiseplan.pdf').waitFor();
  await page.getByText('Das fehlt oder ist beschädigt').waitFor();
  await button('Jetzt zurückholen').waitFor();
  await page.getByText('Fehlen Speicherorte in diesem Stand oder reicht der Platz nicht für ihre Dateien, holt Lumen alles andere zurück. Diese Speicherorte brauchen dann weiter ihren Bucket oder Ordner.',{exact:true}).waitFor();
  if(starts)throw Error('Missing confirmation');
  for(const theme of ['graphite','atelier']) for(const width of [1440,390]){
    await page.setViewportSize({width,height:920});
    await page.evaluate(t=>{document.documentElement.dataset.theme=t;window.scrollTo(0,0)},theme);
    await page.waitForTimeout(350);
    if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth))throw Error('Clipped restore');
    if(capture)await capture(theme+'-'+width);
  }
  await page.goto('about:blank');
  await page.goto(url);
  await button('Aus einer Sicherung zurückholen').click();
  await page.locator('input[type=file]').setInputFiles({name:'sheet.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify(sheet))});
  await button('Stände anzeigen').click();
  await page.getByRole('radio').first().check();
  await button('Weiter').click();
  await button('Jetzt zurückholen').click();
  await page.getByText(/Du kannst .*schließen/).waitFor();
  // It fails after acceptance and the same page starts over: nothing is confirmed for the next snapshot.
  running=false;error='Das Zurückholen wurde unterbrochen. Prüfe das Rettungsblatt und versuche es erneut. Bleibt es dabei, wähle einen anderen Stand.';
  await page.getByRole('alert').filter({hasText:error}).waitFor();
  await page.locator('input[type=file]').setInputFiles({name:'sheet.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify(sheet))});
  await button('Stände anzeigen').click();
  await page.getByRole('radio').nth(1).click();
  if(await button('Jetzt zurückholen').count()||await page.getByText('Reiseplan.pdf').count())throw Error('Confirmation of the first snapshot remained');
  await button('Weiter').click();
  await button('Jetzt zurückholen').waitFor();
  if(!asked.includes(other))throw Error('A snapshot without gaps was not proven');
  await page.getByText(/Es gelten wieder die Passwörter, Wiederherstellungscodes und Geräte vom Zeitpunkt der Sicherung\./).waitFor();
  error=undefined;running=true;
  await page.goto('about:blank');await page.goto(url);
  await page.getByText(/Du kannst .*schließen/).waitFor();
  if(sentCookie)throw Error('Cookie sent');
  if(starts!==1)throw Error('Restore repeated');
  running=false;error='Das Zurückholen wurde unterbrochen. Prüfe das Rettungsblatt und versuche es erneut. Bleibt es dabei, wähle einen anderen Stand.';
  await page.getByRole('alert').filter({hasText:error}).waitFor();
  error=undefined;running=true;
  await page.goto('about:blank');await page.goto(url);
  await page.getByText(/Du kannst .*schließen/).waitFor();
  ready=true;running=false;
  await button('Anmelden').waitFor();
  if(!/sichert erst wieder.*Rettungsblatt/.test(await page.locator('.auth-form').innerText()))throw Error('No warning after restore');
  if(capture)await capture('restored');
  const backup=page.getByRole('link',{name:'Zur Serversicherung'});
  if(await backup.getAttribute('href')!=='/?app=settings&section=server-backup')throw Error('No route to backup settings');
  ready=false;await page.goto(origin+'/?lang=en#setup='+token);
  await page.getByText('If you want to restore a backup, do not create one.').waitFor();
  await button('Restore from a backup').click();
  await button('Enter details manually').waitFor();
  for(const name of ['Destination','Snapshot'])await page.locator('.restore-steps').getByText(name).waitFor();
  await page.locator('input[type=file]').setInputFiles({name:'sheet.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify(sheet))});
  await button('Show snapshots').click();
  await page.getByRole('radio').first().check();
  await button('Next').click();
  await page.getByText('Reiseplan.pdf').waitFor();
  await button('Restore now').click();
  await page.getByText(/close the browser/).waitFor();
  running=false;ready=true;
  await button('Sign in').waitFor();
  if(starts!==2||sentCookie)throw Error('English restore');
  const device={...sheet,format:2,target:{kind:'sftp',address:'nas.test',port:22,prefix:'/test',access:'fixture',host_key:'ssh-ed25519 fixture',fingerprint:'SHA256:fixture'}};
  ready=false;
  for(const lang of ['de','en'])for(const width of [375,1320])for(const protocol of ['sftp','smb']){
    const en=lang==='en';
    await page.setViewportSize({width,height:900});
    await page.goto('about:blank');
    await page.goto(origin+'/?lang='+lang+'#setup='+token);
    await button(en?'Restore from a backup':'Aus einer Sicherung zurückholen').click();
    const loaded=protocol==='sftp'?device:{...device,target:{kind:'smb',address:'nas.test',prefix:'test',access:'fixture',share:'Family',domain:'LAB',port:445}};
    await page.locator('input[type=file]').setInputFiles({name:'device.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify(loaded))});
    const form=page.locator('.restore-form');
    if(protocol==='sftp')await form.getByText('SHA256:fixture').waitFor();
    else if(await form.locator('[name=share]').inputValue()!=='Family')throw Error('Share from sheet');
    const password=form.locator('[name=secret]');
    if(await password.inputValue())throw Error('Password from sheet');
    await password.fill(' synthetic ');
    await button(en?'Next':'Weiter').click();
    await button(en?'Show snapshots':'Stände anzeigen').click();
    await page.getByRole('radio').first().check();
    if(await form.evaluate(e=>e.scrollWidth>e.clientWidth+1))throw Error('Restore overflow');
    // The server is gone, and the device got a new address, folder and key since the sheet: it is still reached, once
    // the person has compared the new key. From the file, and typed from paper without the long public key.
    offered='new';
    for(const way of protocol==='sftp'?['file','typed']:['file']){
      await page.goto('about:blank');
      await page.goto(origin+'/?lang='+lang+'#setup='+token);
      await button(en?'Restore from a backup':'Aus einer Sicherung zurückholen').click();
      if(way==='file')await page.locator('input[type=file]').setInputFiles({name:'device.json',mimeType:'application/json',buffer:Buffer.from(JSON.stringify(loaded))});
      else{
        await button(en?'Enter details manually':'Angaben abtippen').click();
        await form.locator('[name=kind]').selectOption('sftp');
        for(const key of ['host','key','repository'])await form.locator('[name='+key+']').fill(sheet[key]);
        if(await form.locator('input[name=host_key]').count())throw Error('The public key is still to be typed');
      }
      await form.locator('[name=address]').fill('nas.new');
      await form.locator('[name=prefix]').fill('/moved');
      // A new address empties the login, so that no password goes to another device by itself.
      if(way==='typed')await form.locator('[name=access]').fill('fixture');
      await password.fill(' synthetic ');
      await button(en?'Next':'Weiter').click();
      if(protocol==='sftp'){
        await form.getByText('SHA256:new').waitFor();
        if(way==='file')await form.getByText(/SHA256:fixture/).first().waitFor();
        await button(en?'Next':'Weiter').click();
        if(await button(en?'Show snapshots':'Stände anzeigen').count())throw Error('Unconfirmed new key');
        if(await form.evaluate(e=>e.scrollWidth>e.clientWidth+1))throw Error('Key overflow');
        if(capture&&way==='file')await capture('key-'+lang+'-'+width);
        await form.getByRole('checkbox',{name:en?'Confirm host key':'Schlüssel bestätigen'}).check();
        await button(en?'Next':'Weiter').click();
      }
      await button(en?'Show snapshots':'Stände anzeigen').click();
      await page.getByRole('radio').first().waitFor();
      if(asked_with.address!=='nas.new'||asked_with.prefix!=='/moved'||(protocol==='sftp'?asked_with.host_key!=='ssh-ed25519 new'||asked_with.fingerprint!=='SHA256:new':asked_with.share!=='Family'||asked_with.domain!=='LAB'))
        throw Error('Corrected access not used: '+JSON.stringify(asked_with));
    }
    offered='fixture';
  }
}
