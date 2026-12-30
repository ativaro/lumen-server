// Navigate through the app. Only the explicitly requested download may receive a sheet.
async (page, capture) => {
  const origin=new URL(page.url()).origin;
  let missing=true, device=false, savedDevice;
  const pin={host_key:'ssh-ed25519 public',fingerprint:'SHA256:fixture'};
  let cluster=false, supported=true, waiting=false, target=null, checks=0, starts=0, sheets=0, notices=[], locations=false, toggles=0;
  await page.addInitScript(()=>location.protocol!=='about:'&&localStorage.setItem('lumen-language',new URLSearchParams(location.search).get('lang')||'de'));
  await page.route('**/api/**',route=>{
    const req=route.request(), path=new URL(req.url()).pathname;
    if(path==='/api/events/stream')return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    let data=[];
    if(path==='/api/me')data={user:{id:'fixture',name:'Nina Muster',email:'nina@example.test',csrf:'fixture',admin:true}};
    if(path==='/api/status')data={ready:true};
    if(path==='/api/sync-preferences')data={enabled:false,revision:0,profile:{}};
    if(path==='/api/notifications')data={items:[],next:null,unread:0};
    if(path==='/api/health')data={worker:true};
    if(path==='/api/notifications/feed')data={items:notices,next:null,unread:notices.length};
    if(path==='/api/storage')data={targets:[
      {id:'1',name:'Bilder vom NAS',kind:'filesystem',capacity:{state:missing?'unavailable':'ok'}},
      {id:'2',name:'Büro',kind:'filesystem',capacity:{state:missing?'unavailable':'ok'}},
      {id:'3',name:'Schon zurückgeholt',kind:'filesystem',held:true,capacity:{state:'unavailable'}},
      {id:'4',name:'Wolke',kind:'s3',capacity:{state:'unavailable'}},
      {id:'5',name:'Eingebunden',kind:'filesystem',capacity:{state:'ok'}}]};
    if(path==='/api/server-backup'){
      if(req.method()==='POST'){
        const b=req.postDataJSON();
        if(b.action==='inspect')return route.fulfill({json:{count:5,oldest:1609459200,damaged:2}});
        if(b.action==='reconnect'){
          if(b.review.count!==5||b.review.damaged!==2||b.policy.retain_days!==365||b.policy.hour!==3)throw Error('Missing retention review');
          if(b.locations!==true)throw Error('Storage locations not ticked while connecting');
          target={id:b.sheet.repository,name:'Wieder verbunden',policy:b.policy,revision:1,missing:[]};
        }
        if(device&&b.action==='sheet'){
          return route.fulfill({json:{format:2,host:'lumen-'+'1'.repeat(64),key:'2'.repeat(64),repository:target.id,
            target:{...savedDevice,prefix:savedDevice.prefix+'/random'}}});
        }
        if(b.action==='host_key'){
          if(b.address!=='nas.test'||b.port!==2022||JSON.stringify(b).includes('synthetic'))throw Error('Unbound key or early password');
          return route.fulfill({json:pin});
        }
        if(device && b.action==='check' && b.target.kind==='smb'){
          if(b.target.share!=='backups'||b.target.prefix!=='Family photos'||b.target.address!=='nas.test'||b.target.domain!=='LAB'||b.target.port!==445||b.target.secret!==' synthetic '||b.target.host_key)throw Error('Wrong SMB access');
          return route.fulfill({json:{checked:true}});
        }
        if(device && b.action==='check'){
          if(b.target.host_key!==pin.host_key||b.target.prefix!=='/A B'||b.target.access!=='fixture'||b.target.secret!==' synthetic ')throw Error('Device access');
          return route.fulfill({json:{checked:true,free:1200000000000}});
        }
        if(b.action==='check'){checks++;return route.fulfill({json:{checked:true}});}
        if(device&&b.action==='add')savedDevice=b.target;
        if(b.action==='add'){
          if(locations?b.locations!==true:'locations' in b)throw Error('Unexpected storage locations: '+b.locations);
        }
        if(b.action==='add')target={id:'a'.repeat(64),locations:!!b.locations,name:b.name,revision:1,policy:b.policy,missing:[],last:1798416000,last_probe:1798419600,next:1798502400};
        if(b.action==='sheet'){sheets++;return route.fulfill({json:{format:1,host:'lumen-'+'1'.repeat(64),key:'2'.repeat(64),repository:target.id,target:{endpoint:'https://objects.example.test',region:'eu',bucket:'lumen',prefix:'test',secret:'synthetic-private',access:'fixture'}}});}
        if(b.action==='credentials'){
          if(b.access!=='updated'||b.secret!=='replacement'||b.target||b.revision!==target.revision)throw Error('Unexpected change');
          target.confirmed=false;target.revision++;
        }
        if(b.action==='confirm')target.confirmed=true;
        if(b.action==='run')starts++;
        if(b.action==='cancel')target={...target,running:false,phase:'idle'};
        if(b.action==='policy'&&'locations' in b){
          if(b.revision!==target.revision||JSON.stringify(b.policy)!==JSON.stringify(target.policy))throw Error('The switch changed more');
          target.locations=b.locations;toggles++;
        }else if(b.action==='policy'){
          if(b.revision!==1||target.revision!==2)throw Error('Overwrote a concurrent edit');
          target.policy=b.policy;
        }
        if(b.action==='remove')target=null;
      }
      data={devices:device?["sftp","smb"]:[],cluster,available:supported,waiting,targets:target?[target]:[],storage_locations:missing||locations};
    }
    return route.fulfill({json:data});
  });
  const button=name=>page.getByRole('button',{name,exact:true});
  const link=origin+'/?app=settings&section=server-backup';
  page.setDefaultTimeout(12000);
  await page.setViewportSize({width:1440,height:920});
  await page.goto(origin+'/?app=settings');
  await button('Verwaltung').click();
  await page.locator('[data-section=server-backup]:visible').click();
  await page.getByText('Dein Server sichert sich gerade nicht.',{exact:true}).waitFor();
  const panel=page.locator('.backup-page');
  if(!/sichert erst wieder.*Rettungsblatt/.test(await panel.innerText()))throw Error('No warning for a restored server without a destination');
  const folders=panel.locator('.storage-folders');
  await folders.getByText('Bilder vom NAS',{exact:true}).waitFor();
  const text=await folders.innerText();
  if(!text.includes('Büro')||!text.includes('nicht öffnen')||
      /Schon zurückgeholt|Wolke|Eingebunden/.test(text))throw Error('Wrong missing folders: '+text);
  const guide=await folders.getByRole('link',{name:'Anleitung auf Englisch herunterladen'}).getAttribute('href');
  if(!(await(await page.request.get(new URL(guide,page.url()).href)).text()).includes('## Disk, SMB or NFS'))throw Error('The guide is not behind its link');
  for(const theme of ['graphite','atelier'])for(const width of [1440,375]){
    await page.setViewportSize({width,height:920});
    await page.evaluate(t=>{document.documentElement.dataset.theme=t;},theme);
    if(await folders.evaluate(f=>f.scrollWidth>f.clientWidth||f.getBoundingClientRect().right>innerWidth))throw Error('Clipped folder notice');
    if(capture)await capture('folders-'+theme+'-'+width);
  }
  await page.setViewportSize({width:1440,height:920});
  if(capture)await capture('empty');
  missing=false;
  await button('Ziel mit Rettungsblatt verbinden').press('Enter');
  await panel.locator('details[open] > summary').filter({hasText:'Vorhandenes Ziel mit Rettungsblatt verbinden'}).waitFor();
  await page.goto(link);
  await page.getByText('Dein Server sichert sich gerade nicht.',{exact:true}).waitFor();
  if(await folders.count())throw Error('Unexpected warning without external storage');
  // What a restore brought onto the server comes along without any switch.
  await page.getByText('Was gehört zur Sicherung?',{exact:true}).click();
  await page.getByText(/was ein Zurückholen auf diesen Server gebracht hat, ist immer dabei/).waitFor({timeout:4000});
  await button('Ziel hinzufügen').press('Enter');
  await panel.locator('[name=endpoint]').fill('http://nas:9000');
  await panel.getByText(/HTTP-Verbindung zum Speicher ist ungeschützt/).waitFor();
  // What a person reads while creating the key names the list right as the docs do.
  await page.getByText(/den ganzen Bucket auflisten dürfen/).waitFor();
  for(const [name,value] of Object.entries({name:'Familienarchiv',endpoint:'https://objects.example.test',region:'eu',bucket:'lumen',access:'fixture',secret:'synthetic-private'}))
    await page.locator('input[name="'+name+'"]').fill(value);
  await button('Verbindung prüfen').click();
  await button('Speichern').waitFor();
  const zone=await page.evaluate(()=>Intl.DateTimeFormat().resolvedOptions().timeZone);
  if(await page.locator('select[name=hour]').inputValue()!=='3')throw Error('Wrong backup hour');
  await page.getByText(zone,{exact:true}).waitFor();
  await page.getByText('Während eines Updates startet keine Serversicherung.',{exact:true}).waitFor();
  const along=page.getByRole('checkbox',{name:'Dateien aus Speicherorten mitsichern'});
  if(await along.count())throw Error('Switch without a storage location');
  await page.locator('[name=bucket]').fill('lumen2');
  await button('Verbindung prüfen').click();
  await button('Speichern').click();
  await button('Jetzt sichern').waitFor();
  if(sheets||checks!==2)throw Error('Sheet sent automatically or check lost');
  target.gaps=true;target.missing=['Familien-NAS'];
  // Both kinds of gap: something is gone, or something is damaged.
  await page.getByText('In der Sicherung fehlt etwas oder ist beschädigt. Was fehlt, sichere zusätzlich.').waitFor();
  await page.getByText('Solange es Lücken gibt, löscht Lumen keine alten Stände.').waitFor();
  target.gaps=false;target.missing=[];
  // The service says why a run failed; the page repeats that and does not guess storage or access.
  target.failed=true;target.error='Die Installation hat sich während der Sicherung geändert.';
  await page.getByText(target.error).waitFor();
  if(await page.getByText(/Prüfe den Speicherplatz/).count())throw Error('Guessed a reason');
  target.failed=false;target.error='';
  // While only the clean-up runs, no backup is running: that would stand above "finished".
  target.running=true;target.phase='retention';
  await page.getByText('Lumen räumt alte Stände auf …',{exact:true}).waitFor();
  if(await page.getByText('Sicherung läuft.',{exact:true}).count())throw Error('Clean-up shown as a running backup');
  target.running=false;target.phase='';
  // What no snapshot holds is said with what to do about it; it is no gap.
  target.left=['apns','proton'];
  await page.getByText('Die Proton-Verbindung kommt nicht mit. Verbinde Proton nach dem Zurückholen neu.',{exact:true}).waitFor();
  await page.getByText('Die APNs-Einrichtung für mobile Mitteilungen kommt nicht mit. Richte sie nach dem Zurückholen neu ein.',{exact:true}).waitFor();
  if(await page.getByText(/In der Sicherung fehlt/).count())throw Error('Left out counted as a gap');
  await button('Jetzt sichern').click();
  const file=page.waitForEvent('download');
  await button('Rettungsblatt herunterladen').click();
  const downloaded=await file;
  if(!downloaded.suggestedFilename().endsWith('.json')||sheets!==1||starts!==1)throw Error('Explicit download or backup failed');
  await page.evaluate(()=>{window.print=()=>{const text=document.querySelector('.backup-print')?.textContent;window.sheetPrinted=text?.includes('synthetic-private')&&text.includes('Wer dieses Blatt hat, kann alles lesen. Bewahre es nicht beim Server auf.');};});
  await button('Drucken').click();
  await page.waitForFunction(()=>window.sheetPrinted&&!document.querySelector('.backup-print'));
  if(sheets!==2)throw Error('Unexpected sheet request');
  const confirmation=page.getByRole('checkbox',{name:/getrennt/});
  await confirmation.click();await confirmation.waitFor({state:'detached'});
  await button('Zeitplan ändern').click();
  target.revision++;target.name='Geändert';
  await page.getByText('Geändert',{exact:true}).waitFor();
  await page.locator('[name=retain_days]').fill('45');
  await button('Speichern').click();
  await button('Zeitplan ändern').waitFor();
  if(target.policy.retain_days!==45)throw Error('Policy not applied');
  // With a storage location the destination shows its switch, off for one that was set up without it.
  if(await along.count())throw Error('Switch without a storage location');
  locations=true;
  await along.waitFor();
  if(await along.isChecked())throw Error('A destination from before must stay off');
  // Its gap list says why the storage locations are in it, and only while the switch is off.
  target.gaps=true;target.missing=['Familien-NAS'];
  const why=page.getByText('Die Dateien aus Speicherorten fehlen, solange „Dateien aus Speicherorten mitsichern“ aus ist.',{exact:true});
  await why.waitFor();
  await along.click();
  await page.waitForFunction(()=>document.querySelector('.backup-page [name=locations]').checked);
  await along.click();
  await page.waitForFunction(()=>!document.querySelector('.backup-page [name=locations]').checked);
  await along.click();
  await page.waitForFunction(()=>document.querySelector('.backup-page [name=locations]').checked);
  if(toggles!==3||!target.locations)throw Error('Switch not saved');
  if(await why.count())throw Error('The reason stayed after switching on');
  // An open form holds the revision it was filled for: the switch would make its save fail.
  await button('Zeitplan ändern').click();
  if(!await along.isDisabled())throw Error('The switch stays live beside an open form');
  await button('Abbrechen').click();
  if(await along.isDisabled())throw Error('The switch stayed locked');
  target.gaps=false;target.missing=[];
  await page.getByText('Das Ziel braucht dafür Platz. Was dort einmal gespeichert ist, räumt Lumen noch nicht wieder ab.',{exact:true}).waitFor();
  for(const theme of ['graphite','atelier'])for(const width of [1440,390,375]){
    await page.setViewportSize({width,height:920});
    await page.evaluate(t=>{document.documentElement.dataset.theme=t;window.scrollTo(0,0)},theme);
    await page.waitForTimeout(350);
    if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth||[...document.querySelectorAll('.backup-page button')].some(b=>b.getBoundingClientRect().right>innerWidth+1)))throw Error('Clipped backup action');
    if(capture)await capture(theme+'-'+width);
  }
  if(await page.evaluate(()=>[document.body.innerText,JSON.stringify(localStorage),JSON.stringify(sessionStorage)].join(' ').includes('synthetic-private')))throw Error('Credentials retained');
  await button('Zugang ändern').click();
  await page.locator('[name=access]').fill('updated');
  await page.locator('[name=secret]').fill('replacement');
  await button('Speichern').click();
  await confirmation.waitFor();
  if(target.policy.retain_days!==45||target.confirmed)throw Error('Lost settings or retained confirmation');
  await button('Ziel entfernen').click();
  await page.getByText(/Die Kopien beim Anbieter bleiben erhalten/).waitFor();
  await button('Abbrechen').click();
  if(!target)throw Error('Cancellation removed a destination');
  await button('Ziel entfernen').click();
  await button('Ziel entfernen').click();
  await page.getByText('Dein Server sichert sich gerade nicht.',{exact:true}).waitFor();
  await button('Ziel hinzufügen').click();
  await page.locator('.backup-page summary').first().click();
  const saved=await downloaded.createReadStream();
  const chunks=[];for await(const chunk of saved)chunks.push(chunk);
  const sheet={name:'sheet.json',mimeType:'application/json',buffer:Buffer.concat(chunks)};
  const file2=page.locator('.backup-page input[type=file]');
  await file2.setInputFiles(sheet);
  await button('Stände prüfen').click();
  await page.getByText(/5 Stände/).waitFor();
  await page.getByText(/2021/).waitFor();
  await page.getByText('Beschädigte Stände, sie bleiben erhalten: 2').waitFor();
  const days=page.locator('details [name=retain_days]');
  if(await days.inputValue()!=='30')throw Error('Default duration');
  await days.fill('365');
  const connect=button('Verbinden');
  if(await connect.isEnabled()||target)throw Error('Premature activation');
  const reviewed=page.getByRole('checkbox',{name:/Aufbewahrung/});
  await reviewed.click();
  // Another sheet, unreadable or typed by hand, takes the review, the tick and the button of the previous one.
  const gone=async why=>{if(await connect.count()||await reviewed.count()||await page.getByText(/5 Stände/).count())throw Error(why);};
  await file2.setInputFiles({name:'broken.json',mimeType:'application/json',buffer:Buffer.from('{}')});
  await page.getByText(/ist kein Rettungsblatt/).waitFor();
  await gone('Review survived an unreadable sheet');
  if(await button('Stände prüfen').count())throw Error('Previous sheet survived an unreadable one');
  await file2.setInputFiles(sheet);
  await button('Stände prüfen').click();
  await reviewed.click();
  await button('Angaben abtippen').click();
  await gone('Review survived switching to typing');
  const typed=name=>page.locator('details [name='+name+']');
  for(const [name,value] of Object.entries({endpoint:'https://objects.example.test',region:'eu',bucket:'lumen',prefix:'test',access:'fixture',secret:'synthetic',
    host:'lumen-'+'1'.repeat(64),repository:'a'.repeat(64),key:'2'.repeat(64)}))
    await typed(name).fill(value);
  await button('Weiter').click();
  await button('Stände prüfen').click();
  await reviewed.click();
  await typed('bucket').fill('other');
  await gone('Review survived a changed entry');
  await button('Datei auswählen').click();
  await file2.setInputFiles(sheet);
  await button('Stände prüfen').click();
  if(await days.inputValue()!=='30'||await reviewed.isChecked())throw Error('Duration or tick survived');
  await days.fill('365');
  await reviewed.click();
  await connect.click();
  await page.getByText('Wieder verbunden',{exact:true}).waitFor();
  cluster=true;
  target={...target,phase:'quota',policy:{...target.policy,enabled:true},running:false};
  await page.goto(link);
  await page.getByText("Gesamten Server sichern und mit Docker zurückholen",{exact:true}).waitFor();
  await page.getByText(/frische Installation mit Docker\. In einem Cluster/).waitFor();
  await page.getByText(/Kontingent/).waitFor();
  await page.getByText(/Lumen versucht es erneut/).waitFor();
  if(capture)await capture('cluster');
  target={...target,policy:{...target.policy,enabled:false}};
  await page.goto(link);
  await page.getByText(/Kontingent/).waitFor();
  if(await page.getByText(/Lumen versucht es erneut/).count())throw Error('Retry promised while paused');
  target={...target,policy:{...target.policy,enabled:true},phase:'ready',failed:true,late:true,error:'Die Gerätesicherung läuft nicht auf dem Knoten von Lumen oder ist nicht bereit.'};
  await page.goto(link);
  await page.getByText(/Die Gerätesicherung läuft/).waitFor();
  await page.getByText(/Die Sicherung ist überfällig/).waitFor();
  supported=false;waiting=true;
  await page.goto(link);
  await page.getByText(/Der Update-Dienst antwortet gerade nicht/).waitFor();
  await page.getByText(/Hilft das nicht, muss nachsehen, wer den Cluster betreut\./).waitFor();
  if(await page.locator('.backup-page').getByText(/sudo|Docker/).count())throw Error('Local command in cluster');
  supported=true;waiting=false;
  target={...target,failed:false,late:false,phase:'db',running:true};
  await page.goto(link);
  await button('Sicherung abbrechen').click();
  await button('Jetzt sichern').waitFor();
  cluster=false;
  supported=false;
  await page.goto(link);
  await page.getByText('Für die Serversicherung fehlt der Update-Dienst.').waitFor();
  if(await page.locator('.backup-page button').count())throw Error('Action without service');
  waiting=true;
  await page.goto(link);
  await page.getByText(/Die Sicherung braucht den Update-Dienst/).waitFor();
  await page.getByText('sudo /srv/lumen/lumen updates start',{exact:true}).waitFor();
  waiting=false;
  supported=true;target=null;
  await page.goto(link+'&lang=en');
  await page.setViewportSize({width:375,height:920});
  await button('Add destination').click();
  await button('Check connection').waitFor();
  for(const [name,value] of Object.entries({name:'Archive',endpoint:'https://objects.example.test',region:'eu',bucket:'lumen',access:'fixture',secret:'synthetic-private'}))
    await page.locator('input[name="'+name+'"]').fill(value);
  await button('Check connection').click();
  const include=page.getByRole('checkbox',{name:'Include files from storage locations'});
  await include.waitFor();
  if(!await include.isChecked())throw Error('A new destination starts with it ticked');
  if(await page.evaluate(()=>document.documentElement.scrollWidth>innerWidth))throw Error('Clipped new destination');
  await include.scrollIntoViewIfNeeded();
  if(capture)await capture('add-375');
  await button('Save').click();
  await button('Back up now').waitFor();
  if(!target.locations)throw Error('Not sent with the new destination');
  // A damaged file is a gap with its own sentence, in both languages.
  target={id:'a'.repeat(64),name:'Lumen',revision:1,policy:{enabled:true,hour:3,zone:'UTC',retain_days:30,warn_hours:36},gaps:true,
    missing:['Beschädigt, kommt beschädigt zurück: Reiseplan.pdf (app/files/x)']};
  await page.goto(link+'&lang=en');
  await page.getByText('Damaged, comes back damaged: Reiseplan.pdf (app/files/x)',{exact:true}).waitFor();
  await page.getByText('Something is missing or damaged in this backup. Back up what is missing separately.').waitFor();
  // What the server words about its backups and a restore follows the interface language; the destination keeps its name.
  notices=[['server-backup:'+target.id+':untidy','Die Serversicherung ist fertig, alte Stände sind noch nicht aufgeräumt.','Ziel „Familienarchiv“. Bitte die Serversicherung prüfen.'],
    ['server-restored:address','Bitte die Hauptadresse prüfen','Links und Anmeldungen benutzen wieder die Hauptadresse vom Zeitpunkt der Sicherung. Führt sie nicht mehr zu diesem Server, öffne Einstellungen → Verwaltung → Serveradressen und wähle bei der Adresse, unter der du gerade bist, „Zur Hauptadresse machen“.']]
    .map(([source_key,title,body],i)=>({id:i+1,task_id:null,title,body,source_key,origin:{},created:'2026-01-01T00:00:00Z',kind:'problem',read:false,archived:false,snoozed_until:null,state_revision:1,attention:true,proactive:false}));
  await page.goto(origin+'/?app=notifications&lang=en');
  for(const said of ['The server backup is done, old snapshots are not cleaned up yet.','Destination “Familienarchiv”. Please check the server backup.',
    'Please check the main address',/choose “Make main address” next to the address you are using now/])
    await page.getByText(said).waitFor();
  device=true;cluster=false;target=null;locations=true;
  for(const lang of ['de','en'])for(const width of [375,1320]){
    const en=lang==='en';
    await page.setViewportSize({width,height:900});
    await page.goto(link+'&lang='+lang);
    await button(en?'Add destination':'Ziel hinzufügen').click();
    const form=page.locator('.backup-page > section > form');
    await form.locator('[name=kind]').selectOption('sftp');
    await form.locator('[name=address]').fill('sftp://fixture@nas.test:2022/A%20B');
    await button(en?'Read host key':'Geräteschlüssel lesen').click();
    await form.getByText(/SHA256:fixture/).waitFor();
    if(await form.locator('[name=secret]').count())throw Error('Early password');
    await form.getByRole('checkbox').check();
    await form.locator('[name=secret]').fill(' synthetic ');
    await button(en?'Check connection':'Verbindung prüfen').click();
    await form.getByText(en?'Free: 1.2 TB':'Frei: 1,2 TB').waitFor();
    if(!await form.locator('[name=locations]').isChecked())throw Error('Default locations');
    if(await form.evaluate(e=>e.scrollWidth>e.clientWidth+1))throw Error('Device fields overflow');
    await form.locator('[name=port]').fill('22');
    if(await form.locator('[name=secret],[name=locations]').count())throw Error('Stale host key');
    await form.locator('[name=address]').fill(en?'smb://nas.test/backups/Family%20photos':'\\\\nas.test\\backups\\Family photos');
    if(await form.locator('[name=kind]').inputValue()!=='smb')throw Error('Network address');
    await form.locator('[name=domain]').fill('LAB');
    await form.locator('[name=access]').fill('fixture');
    await form.locator('[name=secret]').fill(' synthetic ');
    await button(en?'Check connection':'Verbindung prüfen').click();
    await form.locator('[name=locations]').waitFor();
    if(await form.getByText(/^(Free|Frei):/).count())throw Error('Invented capacity');
    if(await form.evaluate(e=>e.scrollWidth>e.clientWidth+1))throw Error('Share fields overflow');
    await button(en?'Save':'Speichern').click();
    await page.evaluate(()=>{
      window.print=()=>{window.devicePrint=document.querySelector('.backup-print').textContent;};
      const original=URL.createObjectURL;
      URL.createObjectURL=blob=>{void blob.text().then(text=>{window.deviceJSON=text;});return original.call(URL,blob);};
    });
    await button(en?'Print':'Drucken').click();
    await button(en?'Download recovery sheet':'Rettungsblatt herunterladen').click();
    await page.waitForFunction(()=>window.devicePrint&&window.deviceJSON);
    const copies=await page.evaluate(()=>[window.devicePrint,window.deviceJSON]);
    for(const text of copies)if(text.includes('synthetic')||!text.includes('backups')||!text.includes('Family photos/random')
      ||!text.includes(en?'The device password is not on this sheet.':'Das Passwort des Geräts steht nicht hier.'))throw Error('Unsafe or incomplete device sheet');
    target=null;
  }
  await page.goto('about:blank');
}
