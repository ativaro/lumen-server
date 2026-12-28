// Navigate through the app. Only the explicitly requested download may receive a sheet.
async (page, capture) => {
  const origin=new URL(page.url()).origin;
  let supported=true, waiting=false, target=null, checks=0, starts=0, sheets=0;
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
    if(path==='/api/server-backup'){
      if(req.method()==='POST'){
        const b=req.postDataJSON();
        if(b.action==='inspect')return route.fulfill({json:{count:5,oldest:1609459200,damaged:2}});
        if(b.action==='reconnect'){
          if(b.review.count!==5||b.review.damaged!==2||b.policy.retain_days!==365||b.policy.hour!==3)throw Error('Missing retention review');
          target={id:b.sheet.repository,name:'Wieder verbunden',policy:b.policy,revision:1,missing:[]};
        }
        if(b.action==='check'){checks++;return route.fulfill({json:{checked:true}});}
        if(b.action==='add')target={id:'a'.repeat(64),name:b.name,revision:1,policy:b.policy,missing:[],last:1798416000,last_probe:1798419600,next:1798502400};
        if(b.action==='sheet'){sheets++;return route.fulfill({json:{format:1,host:'lumen-'+'1'.repeat(64),key:'2'.repeat(64),repository:target.id,target:{endpoint:'https://objects.example.test',region:'eu',bucket:'lumen',prefix:'test',secret:'synthetic-private',access:'fixture'}}});}
        if(b.action==='credentials'){
          if(b.access!=='updated'||b.secret!=='replacement'||b.target||b.revision!==target.revision)throw Error('Unexpected change');
          target.confirmed=false;target.revision++;
        }
        if(b.action==='confirm')target.confirmed=true;
        if(b.action==='run')starts++;
        if(b.action==='policy'){
          if(b.revision!==1||target.revision!==2)throw Error('Overwrote a concurrent edit');
          target.policy=b.policy;
        }
        if(b.action==='remove')target=null;
      }
      data={available:supported,waiting,targets:target?[target]:[]};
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
  await button('Ziel hinzufügen').press('Enter');
  for(const [name,value] of Object.entries({name:'Familienarchiv',endpoint:'https://objects.example.test',region:'eu',bucket:'lumen',access:'fixture',secret:'synthetic-private'}))
    await page.locator('input[name="'+name+'"]').fill(value);
  await button('Verbindung prüfen').click();
  await button('Speichern').waitFor();
  await page.locator('[name=bucket]').fill('lumen2');
  await button('Verbindung prüfen').click();
  await button('Speichern').click();
  await button('Jetzt sichern').waitFor();
  if(sheets||checks!==2)throw Error('Sheet sent automatically or check lost');
  target.gaps=true;target.missing=['APNs-Einrichtung für mobile Mitteilungen'];
  await page.getByText('Solange etwas fehlt, löscht Lumen keine alten Stände.').waitFor();
  target.gaps=false;target.missing=[];
  // The service says why a run failed; the page repeats that and does not guess storage or access.
  target.failed=true;target.error='Dieser Server nutzt Proton-Dienste. Sichere ihn weiter wie bisher.';
  await page.getByText(target.error).waitFor();
  if(await page.getByText(/Prüfe den Speicherplatz/).count())throw Error('Guessed a reason');
  target.failed=false;target.error='';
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
  for(const theme of ['graphite','atelier'])for(const width of [1440,390]){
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
  supported=false;
  await page.goto(link);
  await page.getByText('Dieser Server sichert sich noch nicht selbst. Die Sicherung wird hier noch von Hand eingerichtet.').waitFor();
  if(await page.locator('.backup-page button').count())throw Error('Action without service');
  waiting=true;
  await page.goto(link);
  await page.getByText(/Die Sicherung braucht den Update-Dienst/).waitFor();
  await page.getByText('sudo /srv/lumen/lumen updates start',{exact:true}).waitFor();
  waiting=false;
  supported=true;target=null;
  await page.goto(link+'&lang=en');
  await button('Add destination').click();
  await button('Check connection').waitFor();
  await page.goto('about:blank');
}
