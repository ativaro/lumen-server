async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Private loopback only');
  page.setDefaultTimeout(6000);
  await page.goto('about:blank');
  await page.unrouteAll({behavior:'wait'});
  const errors = [], writes = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('console', message => { if (message.type() === 'error') errors.push(message.text()); });
  const assert = (ok, message) => { if (!ok) throw Error(message); };
  const settleTheme = () => page.evaluate(async () => { await Promise.race([new Promise(r=>setTimeout(r,2000)), Promise.all(document.getAnimations().filter(a => a.effect?.getComputedTiming().iterations !== Infinity).map(a => a.finished.catch(() => {})))]); });
  const folder = (id, name, parent_id = null) => ({id, name, parent_id, count:0, revision:1, trashed:false, can_write:true});
  const folders = [folder('family','Family'), folder('photos','Fotos','family'), folder('year','2026','photos'), folder('budget','Budget','family'), folder('house','Haus','family'), folder('site','Planung und Unterlagen','house'), folder('work','Arbeit'), folder('shared','Geteilte Unterlagen','not-accessible'), {...folder('trash','Gelöschter Ordner'), trashed:true}];
  for (let i = 0; i < 24; i++) folders.push(folder('section-'+i, ['Allgemeine Unterlagen','Dokumente und Verträge','Finanzen und Rechnungen','Renovierung und Sanierung'][i%4]+' '+(i+1),'site'));
  for (let i = 0; i < 8; i++) folders.push(folder('deep-'+i,'Weitere Unterlagen '+(i+1), i ? 'deep-'+(i-1) : 'section-0'));
  const now = '2026-10-23T08:00:00Z';
  const files = [{id:'plan',family:'plan',name:'Raumplan.pdf',mime:'application/pdf',size:400,version:1,revision:1,current:true,trashed:false,can_write:true,folder_id:'site',created:now,updated:now}];
  const chatReads = [];
  await page.route('**/api/**', route => {
    const request = route.request(), path = new URL(request.url()).pathname;
    // The page keeps the chosen language in the account, also while nothing is synchronised.
    if (path === '/api/sync-preferences') return route.fulfill({json:{enabled:false,revision:1,profile:{language:'de'}}});
    if (!['GET','HEAD'].includes(request.method())) { writes.push(path); return route.fulfill({status:500,json:{detail:'No fixture writes'}}); }
    if (path === '/api/me') return route.fulfill({json:{user:{id:'folder-fixture',name:'Synthetic Drive',email:'drive@test.invalid',csrf:'fixture',admin:true},can_create:true}});
    if (path === '/api/chats/linked') { chatReads.push(new URL(request.url()).search); return route.fulfill({json:{places:[],chats:[],names:{}}}); }
    if (path === '/api/drive/browse') return route.fulfill({json:{items:files,folders,next_offset:null,matches:[]}});
    if (path === '/api/files-storage') return route.fulfill({json:{used:400,limit:100000,files:400,application:0}});
    if (path === '/api/photos/settings') return route.fulfill({json:{supported_mimes:['image/jpeg','image/png','image/webp','image/heic','image/heif'],libraries:[],can_create:true}});
    if (path === '/api/events/stream') return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if (path === '/api/notifications') return route.fulfill({json:{items:[],unread:0,next:null}});
    if (path === '/api/conversations') return route.fulfill({json:{items:[],next:null}});
    if (path === '/api/persona') return route.fulfill({json:{presets:[],profile:{}}});
    return route.fulfill({json:[]});
  });
  await page.addInitScript(() => {localStorage.setItem('lumen-language','de');localStorage.setItem('lumen-appearance','graphite');});
  await page.setViewportSize({width:1440,height:1000});
  await page.goto(origin+'/?app=files');
  const drive = page.getByRole('region',{name:'Lumen Drive',exact:true});
  await drive.locator('.lf-folderlink').first().waitFor();
  await page.evaluate(() => document.fonts.ready);
  await settleTheme();
  assert(await page.evaluate(() => [400,500,600].every(weight => document.fonts.check(weight+' 14px "DM Sans"'))), 'actual product fonts loaded');
  const tree = drive.getByRole('navigation',{name:'Ordner'});
  if (!await tree.count()) {
    await page.screenshot({path:'output/playwright/drive-folders-before.png',fullPage:true});
    throw Error('Ordner navigation must start collapsed instead of showing every descendant');
  }
  const select = name => tree.getByRole('button',{name,exact:true});
  const toggle = name => tree.getByRole('button',{name:'Unterordner: '+name,exact:true});
  assert(await tree.locator('.lf-folderlink').count() === 3, 'roots only, including accessible orphan; trash hidden');
  await page.screenshot({path:'output/playwright/drive-folders-after-collapsed.png'});
  await toggle('Family').click();
  assert(await toggle('Family').getAttribute('aria-expanded') === 'true', 'explicit expanded state');
  await toggle('Family').focus(); await page.keyboard.press('Space');
  assert(await select('Haus').count() === 0, 'keyboard collapses branch');
  await page.keyboard.press('Enter');
  await select('Haus').click();
  await select('Planung und Unterlagen').waitFor();
  assert(await select('Haus').getAttribute('aria-current') === 'page', 'folder selection remains distinct from expansion');
  await drive.getByRole('region',{name:'In Chat & Meet',exact:true}).waitFor();
  assert(chatReads.includes('?kind=folder&id=house'), 'the open folder is asked where Chat & Meet names it');
  await drive.locator('.lf-folders').getByRole('button',{name:/Planung und Unterlagen/}).click();
  assert(await select('Planung und Unterlagen').getAttribute('aria-current') === 'page', 'content navigation reveals active branch');
  await select('Allgemeine Unterlagen 1').click();
  for (let i = 1; i <= 8; i++) await select('Weitere Unterlagen '+i).click();
  const deepest = select('Weitere Unterlagen 8');
  assert(await deepest.getAttribute('aria-current') === 'page', 'deepest folder remains reachable');
  assert(await deepest.locator('span').evaluate(e => e.getBoundingClientRect().width) >= 100, 'bounded indentation leaves readable labels');
  await toggle('Family').click();
  await drive.getByRole('button',{name:'Aktualisieren',exact:true}).click();
  assert(await select('Weitere Unterlagen 8').count() === 0, 'refresh preserves a manually collapsed branch');
  assert((await drive.locator('.lf-title h1').innerText()).includes('Weitere Unterlagen 8'), 'collapsing does not change the current folder');
  await drive.getByRole('button',{name:'Meine Dateien',exact:true}).click();
  await select('Family').click(); await select('Haus').click(); await select('Planung und Unterlagen').click();
  await page.screenshot({path:'output/playwright/drive-folders-after-expanded.png'});
  for (const theme of ['glass','graphite','atelier','midnight']) {
    await page.evaluate(theme => {document.documentElement.dataset.theme = theme;},theme);
    await settleTheme();
    await page.evaluate(() => window.scrollTo(0,0));
    await page.mouse.move(0,0);
    await page.screenshot({path:'output/playwright/drive-folders-'+theme+'.png'});
  }
  for (const width of [1024,768,540,390,320]) {
    await page.setViewportSize({width,height:900});
    assert(await drive.evaluate(e => e.getBoundingClientRect().right <= innerWidth+1), 'no horizontal overflow at '+width);
    if (width > 540) {
      assert(await select('Haus').isVisible(), 'folder navigation available at '+width);
      assert(await select('Haus').locator('span').evaluate(e => e.clientWidth) >= 100, 'readable folder at '+width);
    } else {
      assert(!await tree.isVisible(), 'mobile uses the content folder navigation');
      await drive.getByRole('button',{name:'Meine Dateien',exact:true}).click();
      await drive.locator('.lf-folders').getByRole('button',{name:/^Family/}).click();
      assert((await drive.locator('.lf-title h1').innerText()) === 'Family', 'mobile folder navigation');
    }
    await page.screenshot({path:'output/playwright/drive-folders-width-'+width+'.png'});
  }
  await page.setViewportSize({width:1440,height:1000});
  await page.getByRole('combobox',{name:'Sprache / Language',exact:true}).selectOption('en');
  await drive.getByRole('navigation',{name:'Folder',exact:true}).waitFor();
  assert(await drive.getByRole('navigation',{name:'Folder',exact:true}).count() === 1, 'localized folder navigation');
  assert(await drive.getByRole('button',{name:'Subfolders: Family',exact:true}).count() === 1, 'localized disclosure');
  assert(!errors.length, 'no browser errors: '+errors.join('; '));
  assert(!writes.length, 'folder navigation never writes data');
  return {passed:true,folders:folders.length,themes:4,widths:6,writes:0,errors};
}
