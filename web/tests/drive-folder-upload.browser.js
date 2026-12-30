// Uploading a folder keeps its subfolders: existing Drive folders are reused, missing ones created once,
// existing files wait for one confirmation, and a refused folder is reported without stopping the rest.
async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Private loopback only');
  page.setDefaultTimeout(6000);
  await page.goto('about:blank');
  await page.unrouteAll({behavior:'wait'});
  const errors = [], created = [], begun = [], unknown = [];
  page.on('pageerror', error => errors.push(error.message));
  const assert = (ok, message) => { if (!ok) throw Error(message); };
  const same = (actual, expected, message) => assert(JSON.stringify(actual) === JSON.stringify(expected), message+': '+JSON.stringify(actual));
  const now = '2026-11-23T08:00:00Z';
  const folder = (id, name, parent_id = null) => ({id, name, parent_id, count:0, revision:1, trashed:false, can_write:true});
  const file = (id, name, folder_id) => ({id, family:id, name, mime:'text/plain', size:5, version:1, revision:1, current:true, trashed:false, can_write:true, folder_id, created:now, updated:now});
  const folders = [folder('family','Family'), folder('photos','Fotos','family')];
  const files = [file('strand','strand.txt','photos'), file('alt','alt.txt','photos')];
  const transfers = new Map();
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const body = method === 'POST' ? request.postDataJSON() : null;
    if (path === '/api/me') return route.fulfill({json:{user:{id:'folder-upload-fixture',name:'Synthetic Drive',email:'drive@test.invalid',csrf:'fixture',admin:true},can_create:true}});
    if (path === '/api/chats/linked') return route.fulfill({json:{places:[],chats:[],names:{}}});
    if (path === '/api/drive/browse') return route.fulfill({json:{items:files.filter(f => f.folder_id === url.searchParams.get('folder')),folders,next_offset:null,trash_count:0,matches:[]}});
    if (path === '/api/files' && method === 'GET') return route.fulfill({json:files.filter(f => f.name === url.searchParams.get('name') && f.folder_id === url.searchParams.get('folder'))});
    if (path === '/api/file-folders' && method === 'POST') {
      created.push(body.name+' in '+body.parent_id);
      if (body.name === 'gesperrt') return route.fulfill({status:403,json:{detail:'Dieser Inhalt ist nicht zum Bearbeiten freigegeben.'}});
      const row = folder('new-'+body.name, body.name, body.parent_id); folders.push(row);
      return route.fulfill({json:row});
    }
    const upload = path.match(/^\/api\/drive\/uploads\/([^/]+)(\/finish)?$/);
    if (upload && method === 'POST' && !upload[2]) {
      begun.push(body.name+' in '+body.folder+(body.replaces ? ' replaces '+body.replaces : ''));
      transfers.set(upload[1], body);
      return route.fulfill({json:{id:upload[1],offset:0,size:body.size}});
    }
    if (upload && method === 'PUT') {
      const {size} = transfers.get(upload[1]), from = Number(new URL(route.request().url()).searchParams.get('offset'));
      return route.fulfill({json:{id:upload[1],offset:Math.min(from + 4 * 1024 ** 2, size),size}});
    }
    if (upload && upload[2]) {
      const meta = transfers.get(upload[1]), row = file(meta.replaces ?? 'file-'+files.length, meta.name, meta.folder);
      if (meta.replaces) Object.assign(files.find(f => f.id === meta.replaces), {version:2, revision:2}); else files.push(row);
      return route.fulfill({json:row});
    }
    if (path.startsWith('/api/files/') && method === 'GET') return route.fulfill({json:files.find(f => path.startsWith('/api/files/'+f.id)) ? [] : []});
    if (path === '/api/files-storage') return route.fulfill({json:{used:400,limit:100000,files:400,application:0}});
    if (path === '/api/photos/settings') return route.fulfill({json:{supported_mimes:[],libraries:[],can_create:true}});
    if (path === '/api/events/stream') return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if (path === '/api/notifications') return route.fulfill({json:{items:[],unread:0,next:null}});
    if (path === '/api/conversations') return route.fulfill({json:{items:[],next:null}});
    if (path === '/api/sync-preferences') return route.fulfill({json:{enabled:false,revision:1,profile:{}}});
    if (path === '/api/persona') return route.fulfill({json:{presets:[],profile:{}}});
    if (method !== 'GET') unknown.push(method+' '+path);
    return route.fulfill({json:[]});
  });
  await page.addInitScript(() => {localStorage.clear();localStorage.setItem('lumen-language','de');localStorage.setItem('lumen-appearance','graphite');});
  await page.setViewportSize({width:1440,height:1000});
  await page.goto(origin+'/?app=files');
  const drive = page.getByRole('region',{name:'Lumen Drive',exact:true});
  await drive.locator('.lf-folders').getByRole('button',{name:/^Family/}).click();
  await page.evaluate(() => document.fonts.ready);

  // The existing upload button offers both; no second bar.
  await drive.getByRole('button',{name:'Hochladen',exact:true}).click();
  const menu = page.getByRole('menu',{name:'Hochladen',exact:true});
  same(await menu.getByRole('menuitem').allInnerTexts(), ['Datei hochladen','Ordner hochladen'], 'upload menu');
  await page.screenshot({path:'output/playwright/drive-folder-upload-menu.png'});
  await page.keyboard.press('Escape');
  assert(await menu.count() === 0, 'Escape closes the upload menu');

  // The folder picker hands over files with their relative paths.
  await page.evaluate(paths => {
    const input = document.querySelector('input[webkitdirectory]'), transfer = new DataTransfer();
    for (const path of paths) {
      const picked = new File(['Inhalt '+path], path.split('/').pop(), {type:'text/plain'});
      Object.defineProperty(picked, 'webkitRelativePath', {value:path});
      transfer.items.add(picked);
    }
    input.files = transfer.files;
    input.dispatchEvent(new Event('change', {bubbles:true}));
  }, ['Fotos/strand.txt','Fotos/alt.txt','Fotos/notiz.txt','Fotos/2026/berg.txt','Fotos/2026/roh/see.txt','Fotos/gesperrt/a.txt','Fotos/gesperrt/b.txt']);
  const notice = drive.locator('.lf-notice');
  await notice.filter({hasText:'3 / 7 Dateien hochgeladen.'}).waitFor();
  same(created, ['2026 in photos','roh in new-2026','gesperrt in photos'], 'existing folder reused, each missing folder asked once');
  same(begun, ['notiz.txt in photos','berg.txt in new-2026','see.txt in new-roh'], 'files land in their folders');
  const alert = drive.locator('.lf-main > p.error');
  assert((await alert.innerText()).includes('Fotos/gesperrt/a.txt: Dieser Inhalt ist nicht zum Bearbeiten freigegeben.'), 'a refused folder names its files');
  const conflict = drive.getByRole('region',{name:'Dateikonflikt',exact:true});
  assert((await conflict.innerText()).includes('2 Dateien') && (await conflict.innerText()).includes('Fotos/strand.txt'), 'existing files wait for confirmation');
  await page.screenshot({path:'output/playwright/drive-folder-upload-result.png'});
  await conflict.getByRole('button',{name:'Neue Versionen speichern',exact:true}).click();
  await notice.filter({hasText:'2 / 2 Dateien hochgeladen.'}).waitFor();
  same(begun.slice(3), ['strand.txt in photos replaces strand','alt.txt in photos replaces alt'], 'confirmed files become new versions');
  assert(await conflict.count() === 0, 'conflict resolved');

  // Dropping a folder walks it the same way; directories answer in batches and empty ones are left out.
  created.length = 0; begun.length = 0;
  await page.evaluate(() => {
    const leaf = name => ({isFile:true, isDirectory:false, name, file:ok => ok(new File(['Inhalt '+name], name, {type:'text/plain'}))});
    const tree = (name, ...batches) => ({isFile:false, isDirectory:true, name, createReader:() => ({readEntries:ok => ok(batches.shift() ?? [])})});
    const dropped = tree('Belege', [leaf('a.txt'), tree('Q1', [leaf('b.txt')])], [tree('leer'), leaf('c.txt')]);
    const event = new DragEvent('drop', {bubbles:true, cancelable:true});
    Object.defineProperty(event, 'dataTransfer', {value:{items:[{webkitGetAsEntry:() => dropped}], files:[]}});
    document.querySelector('.lf-main').dispatchEvent(event);
  });
  await notice.filter({hasText:'3 / 3 Dateien hochgeladen.'}).waitFor();
  same(created, ['Belege in family','Q1 in new-Belege'], 'dropped tree, empty folder left out');
  same(begun, ['a.txt in new-Belege','b.txt in new-Q1','c.txt in new-Belege'], 'dropped files land in their folders');
  assert(await drive.locator('.lf-folders').getByRole('button',{name:/^Belege/}).count() === 1, 'new folder shown after the upload');
  await page.screenshot({path:'output/playwright/drive-folder-upload-dropped.png'});

  // Reading and writing a file takes the server longer the larger it is: the page waits the usual 30 s and a second for each MB.
  await page.clock.install();
  let release;
  const held = new Promise(done => release = done);
  await page.route('**/api/drive/uploads/*/finish', async route => { await held; await route.fallback(); });
  const finishing = page.waitForRequest(/\/finish$/);
  await page.evaluate(() => {
    const input = document.querySelector('input[webkitdirectory]'), transfer = new DataTransfer();
    const picked = new File([new Uint8Array(20e6)], 'gross.bin');
    Object.defineProperty(picked, 'webkitRelativePath', {value:'Gross/gross.bin'});
    transfer.items.add(picked);
    input.files = transfer.files;
    input.dispatchEvent(new Event('change', {bubbles:true}));
  });
  await finishing;
  await page.clock.fastForward('00:45');
  release();
  await notice.filter({hasText:'1 / 1 Dateien hochgeladen.'}).waitFor();

  await page.setViewportSize({width:390,height:844});
  assert(await drive.evaluate(e => e.getBoundingClientRect().right <= innerWidth+1), 'no horizontal overflow at 390');
  await page.setViewportSize({width:1440,height:1000});
  await page.getByRole('combobox',{name:'Sprache / Language',exact:true}).selectOption('en');
  await drive.getByRole('button',{name:'Upload',exact:true}).click();
  same(await page.getByRole('menu',{name:'Upload',exact:true}).getByRole('menuitem').allInnerTexts(), ['Upload file','Upload folder'], 'localized upload menu');
  assert(!errors.length, 'no browser errors: '+errors.join('; '));
  assert(!unknown.length, 'only the known write routes: '+unknown.join('; '));
  return {passed:true,folders:folders.length,files:files.length,errors};
}
