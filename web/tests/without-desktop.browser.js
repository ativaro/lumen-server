// A server used from the browser alone: ZIP download in Drive, one storage for photos and vault, and no sentence
// that expects Lumen Desktop.
async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Private loopback only');
  page.setDefaultTimeout(8000);
  await page.goto('about:blank');
  await page.unrouteAll({behavior:'wait'});
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  const assert = (ok, message) => { if (!ok) throw Error(message); };
  const now = '2026-10-19T10:00:00Z';
  const file = (id, name) => ({id, family:id, name, mime:'text/plain', can_write:false, folder_id:'trip', size:400, version:1, revision:1, current:true, trashed:false, favorite:false, created:now, updated:now});
  const files = [file('a','Grüße aus Zürich.txt'), file('b','Packliste.txt')];
  const folders = [{id:'trip',name:'Reise nach Zürich',parent_id:null,revision:1,trashed:false,can_write:true,count:2}];
  const target = {id:'local-data',name:'Lumen Server',kind:'local',checked_at:now,files:2,devices:0,budget_bytes:5e10,reserve_bytes:1e9,reserve_percent:5,encryption_enabled:false,capacity:{used:800,budget:5e10,state:'ok',dedicated:false}};
  // The destination every installation starts with: nothing can be stored there any more (kind rest).
  const old = {...target,id:'local-backup',name:'Lokaler Sicherungsspeicher',kind:'rest',files:0,capacity:{state:'legacy',dedicated:false}};
  let setup = false, own = [], full = false, kept = 0, desktop = false, shared = false;
  const made = [];
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url()), p = url.pathname, json = value => route.fulfill({json:value});
    if(p==='/api/events/stream' || p==='/api/desktop/events/stream') return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if(p==='/api/me') return json({user:{id:'u',name:'Synthetic',email:'one@test.invalid',csrf:'x',admin:true,...(desktop?{desktop_app:'photos',capabilities:['photos']}:{})},can_create:true,installation_pending:setup});
    if(p==='/api/installation') return json({revision:1,step:2,completed:false});
    if(p==='/api/sync-preferences') return json({enabled:false,revision:1,profile:{language:'de',appearance:'graphite'}});
    if(p==='/api/drive/browse') return json({items:files,folders,next_offset:null,can_empty:false,matches:[]});
    if(p==='/api/files-storage') return json({used:800,limit:100000,files:800,application:0});
    // The library of a project whose folder was deleted.
    const project = {id:'p1',can_manage:true,enabled:true,auto_analysis:true,folder_id:'gone',revision:1,available:false};
    if(p==='/api/photos/settings') return json(url.searchParams.has('library_id') ? project
      : {supported_mimes:[],libraries:shared?[project]:[],can_create:!shared});
    if(p==='/api/storage') return json({targets:[target,{...target,id:'nas',name:'NAS',kind:'filesystem',capacity:{...target.capacity,dedicated:true}},{...old,devices:kept}],
      classes:{data:'local-data',photos:own.includes('photos')?'nas':'local-data',app_data:'local-data',vault:own.includes('vault')?'nas':'local-data',backup:'local-backup'},roots:[]});
    // No AI yet: the setup step before the storage was skipped.
    if(p==='/api/provider') return json({configured:false,verified_at:null,provider:'',base_url:'',model:'',has_key:false});
    if(p==='/api/file-folders') { if(route.request().method()==='POST') { made.push(route.request().postDataJSON()); return json({id:'f1',name:'Fotos',parent_id:null,can_write:true}); } return json([]); }
    if(p==='/api/vault/storage') return json(full?{ready:false,configured:true,state:'full',name:'Lumen Server',legacy:0,admin:false}
      :{ready:true,configured:true,state:'ok',name:'Lumen Server',legacy:0,admin:true,one_storage:true});
    // A download the server refuses: the app must stay.
    if(p==='/api/files-zip') return route.fulfill({status:404,json:{detail:'Datei nicht gefunden.'}});
    if(p==='/api/vault/personal/versions') return json([]);
    if(p==='/api/memory/review') return json({available:0,pending:0,enabled:false,items:[],waiting:0,proposals:[]});
    if(p==='/api/chats/linked') return json({places:[],chats:[],names:{}});
    if(p==='/api/notifications') return json({items:[],unread:0,next:null});
    if(p==='/api/conversations') return json({items:[],next:null});
    if(p==='/api/context/sources') return json({items:[],next_offset:null});
    if(p==='/api/persona') return json({presets:[],profile:{}});
    return json([]);
  });
  await page.addInitScript(() => localStorage.setItem('lumen-language','de'));
  const look = async name => {
    for (const [size, width, height] of [['wide',1440,1000], ['narrow',390,844]]) for (const theme of ['graphite','atelier']) {
      await page.setViewportSize({width,height});
      await page.evaluate(async theme => { document.documentElement.dataset.theme = theme;
        await Promise.race([new Promise(r=>setTimeout(r,2000)), Promise.all(document.getAnimations().filter(a => a.effect?.getComputedTiming().iterations !== Infinity).map(a => a.finished.catch(() => {})))]); }, theme);
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), name + ' ' + size + ' scrolls sideways');
      await page.screenshot({path:'output/playwright/without-desktop-' + name + '-' + theme + '-' + size + '.png'});
    }
    await page.setViewportSize({width:1440,height:1000});
  };
  const sees = text => page.getByText(text,{exact:false}).first().waitFor();
  const gone = async text => assert(await page.getByText(text,{exact:false}).count()===0, 'still shown: ' + text);

  await page.setViewportSize({width:1440,height:1000});
  await page.goto(origin+'/?app=files&folder=trip');
  const drive = page.getByRole('region',{name:'Lumen Drive',exact:true});
  const folder = drive.getByRole('link',{name:'Ordner als ZIP herunterladen'});
  assert(await folder.getAttribute('href')==='/api/files-zip?folder=trip','folder download address');
  const stays = async link => {
    const before = page.url();
    assert(await link.getAttribute('download')==='','a refused download must not replace the app');
    await link.click();
    await page.waitForTimeout(700);
    assert(page.url()===before,'the download left the app: ' + page.url());
    await folder.waitFor();
  };
  await stays(folder);
  const select = name => drive.locator('.lf-row').filter({hasText:name}).getByRole('checkbox').check();
  await select('Grüße aus Zürich.txt');
  const bar = drive.locator('.lf-selection');
  assert(await bar.getByRole('link',{name:'Herunterladen'}).getAttribute('href')==='/api/files/a/content','one file downloads as it is');
  await select('Packliste.txt');
  const chosen = bar.getByRole('link',{name:'Als ZIP herunterladen'});
  assert(await chosen.getAttribute('href')==='/api/files-zip?file=a&file=b','two files as ZIP');
  await stays(chosen);
  // Phone and half a window: the folder's name keeps the width, its buttons stand below it.
  for (const width of [390, 600]) {
    await page.setViewportSize({width,height:844});
    const head = await drive.locator('.lf-title h1').boundingBox(), button = await folder.boundingBox();
    assert(head.height < 45, 'folder name broken into lines at ' + width + ': ' + head.height);
    assert(button.y > head.y + head.height, 'buttons still beside the folder name at ' + width);
  }
  await look('drive');

  await page.goto(origin+'/?app=settings&section=storage');
  await sees('Ohne Sicherung gibt es keine zweite Kopie.');
  await page.getByText('Zuordnung ändern').click();
  await gone('Separat vom Drive-Speicher');
  const choices = await page.getByRole('combobox',{name:'Standardziel für Tresore'}).locator('option').allTextContents();
  assert(choices.includes('Lumen Server') && choices.includes('NAS'),'the vault may use normal storage: ' + choices);
  assert(!(await page.getByRole('combobox',{name:'Standardziel für Gerätesicherungen'}).locator('option').allTextContents()).includes('Lumen Server'),'backups need their own');
  // A new installation has no earlier backup destination: the empty one is not shown, and backups are not set up.
  await gone('Bisheriges Sicherungsziel');
  await gone('Lokaler Sicherungsspeicher');
  const backups = page.locator('.storage-purpose-summary div').filter({hasText:'Gerätesicherungen'});
  assert((await backups.innerText()).includes('Noch nicht eingerichtet'), 'Backups are said to be set up: ' + await backups.innerText());
  assert(await page.getByRole('combobox',{name:'Standardziel für Gerätesicherungen'}).inputValue()!=='local-backup', 'The old destination is offered');
  await page.getByText('Zuordnung ändern').click();
  await page.getByText('Ohne Sicherung').scrollIntoViewIfNeeded();
  await look('storage');
  // The note names what lies on the storage of Drive.
  for (const [elsewhere, note] of [[['vault'],'Drive und Photos liegen auf demselben Speicher.'],
      [['photos'],'Drive und Tresore liegen auf demselben Speicher.'], [['photos','vault'],null]]) {
    own = elsewhere;
    await page.goto(origin+'/?app=settings&section=storage');
    await sees('Hier speichert Lumen neue Daten');
    if (note) await sees(note); else await gone('keine zweite Kopie');
  }
  own = [];
  // Where backups really lie there, it stays, under its true name.
  kept = 1;
  await page.goto(origin+'/?app=settings&section=storage');
  await sees('Bisheriges Sicherungsziel · nur Wiederherstellung');
  kept = 0;

  // Lumen Mobile: one heading, the button on its own line, and the honest word about the app.
  for (const [section, open] of [['security', async () => {}], ['devices', async () => {
      await page.getByRole('button',{name:'Gerät hinzufügen'}).click();
      await page.getByRole('button',{name:'Lumen Mobile'}).click(); }]]) {
    await page.goto(origin+'/?app=settings&section=' + section);
    await open();
    const connect = page.getByRole('button',{name:'iPhone verbinden'});
    await connect.waitFor();
    assert(await page.getByRole('heading',{name:'Lumen Mobile verbinden'}).count()===1, section + ': the heading stands twice');
    const word = page.getByText('Die iPhone-App gibt es derzeit nur in einem geschlossenen Test.',{exact:false});
    await word.waitFor();
    for (const width of [1440, 390]) {
      await page.setViewportSize({width,height:width<500?844:1000});
      const button = await connect.boundingBox(), above = await word.boundingBox(), below = await page.getByText('Der Code ist zwei Minuten gültig',{exact:false}).boundingBox();
      assert(button.y >= above.y + above.height && below.y >= button.y + button.height, section + ' ' + width + ': the button does not stand on its own line');
    }
    await connect.scrollIntoViewIfNeeded();
    await look('mobile-' + section);
  }

  // Photos without a folder: one is made right here.
  await page.goto(origin+'/?app=settings&section=photos');
  await page.getByRole('button',{name:'Ordner „Fotos“ erstellen'}).click();
  const folderChoice = page.getByRole('combobox',{name:'Verzeichnis in Lumen Drive'});
  await page.waitForFunction(()=>document.querySelector('.photo-settings select')?.value==='f1');
  assert(made.length===1 && made[0].name==='Fotos' && made[0].parent_id===null, 'Folder asked for: ' + JSON.stringify(made));
  assert((await folderChoice.locator('option:checked').innerText())==='Fotos', 'The new folder is not chosen');
  await page.getByRole('checkbox',{name:'Photos aktivieren'}).check();
  assert(await page.getByRole('button',{name:'Speichern',exact:true}).isEnabled(), 'Nothing to save');
  await look('photos');
  // A window of Lumen Desktop may not make folders, and a project's library takes none of her own: both say where to.
  const make = page.getByRole('button',{name:'Ordner „Fotos“ erstellen'}), elsewhere = page.getByText('Erstelle zuerst einen Ordner in Lumen Drive.');
  desktop = true;
  await page.goto(origin+'/?app=photos&presentation=desktop');
  await elsewhere.or(make).first().waitFor();
  assert(await make.count()===0 && await elsewhere.count()===1, 'A window of Lumen Desktop offers a folder it may not make');
  await look('photos-desktop');
  desktop = false; shared = true;
  await page.goto(origin+'/?app=settings&section=photos');
  await elsewhere.or(make).first().waitFor();
  assert(await make.count()===0 && await elsewhere.count()===1, 'A project library offers a folder of her own');
  shared = false;
  assert(made.length===1, 'Folders asked for: ' + JSON.stringify(made));

  await page.goto(origin+'/?app=vault');
  await sees('Dein Tresor liegt auf demselben Speicher wie deine Dateien.');
  await sees('Hast du schon einen Tresor in Lumen Desktop?');
  await gone('Richte zuerst');
  await page.getByText('Dein Tresor liegt').scrollIntoViewIfNeeded();
  await look('vault');

  // A full storage is set up: nobody is told to set one up.
  full = true;
  await page.goto(origin+'/?app=vault');
  const locked = page.locator('.vault-locked');
  await locked.getByText('Speicher voll – Schreiben pausiert').waitFor();
  await sees('Die Serververwaltung muss wieder Platz schaffen.');
  await gone('Richte zuerst');
  await gone('zusätzlichen Speicher einrichten');
  await gone('Verbinde ein Datenvolume');
  await sees('Bestehende Tresore kannst du weiterhin lesen und exportieren.');
  await page.getByText('Die Serververwaltung muss wieder').scrollIntoViewIfNeeded();
  await look('vault-full');
  full = false;

  await page.goto(origin+'/?app=memory');
  await sees('Was Lumen über dich wissen darf');
  await look('memory');

  await page.goto(origin+'/?app=settings&section=general');
  await sees('Nutzt du Lumen Desktop, wählst du dort');
  await page.getByText('Nutzt du Lumen Desktop').scrollIntoViewIfNeeded();
  await look('general');

  setup = true;
  await page.goto(origin+'/');
  await sees('Geräte sind optional.');
  await sees('Für Lumen selbst genügt der Browser.');
  // A step that was skipped carries its number, not a check mark.
  const stepsShown = page.locator('.installation-setup aside ol li');
  await stepsShown.nth(1).locator('svg').waitFor();
  assert(await stepsShown.nth(0).locator('svg').count()===0 && (await stepsShown.nth(0).innerText()).includes('1'), 'A skipped step is checked off');
  await look('setup');
  assert(errors.length===0, errors.join('\n'));
  return {passed:true};
}
