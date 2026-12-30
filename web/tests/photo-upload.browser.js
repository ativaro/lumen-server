// Uploading to Photos goes the way of Drive: many files, a few at once; what is there already is skipped, one failure
// does not stop the rest, calling it off keeps what arrived, what has arrived shows while the rest goes on without the
// view jumping, and the line outlives the page she is on.
async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Private loopback only');
  page.setDefaultTimeout(10000);
  const assert = (ok, message) => { if (!ok) throw Error(message); };
  const same = (actual, expected, message) => assert(JSON.stringify(actual) === JSON.stringify(expected), message+': '+JSON.stringify(actual));
  const wait = ms => new Promise(done => setTimeout(done, ms));
  const until = async (check, message, ms = 10000) => { for (const end = Date.now()+ms; !(await check());) { assert(Date.now() < end, 'waited for: '+message); await wait(50); } };
  const errors = [], unknown = [];
  page.on('pageerror', error => errors.push(error.message));
  const png = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/Z1sAAAAASUVORK5CYII=', 'base64');

  // ── A library behind the API ──────────────────────────────────────────────
  let library = [], folders = [], transfers = new Map(), begun = [], deleted = [], put = 0, open = new Set(), most = 0;
  let rules = {}, canWrite = true, slow = 0, serial = 0, feedReads = [], thumbnailIds = [], settingsReads = 0, posted = [], listDelay = 0, calledOff = 0, libs = null;
  const own = {id:null, scope:'personal', personal:true, folder_id:'lib', folder_name:'Fotos', enabled:true, available:true, auto_analysis:false, revision:1, can_manage:true, can_write:true};
  const team = {...own, id:'project', scope:'project', personal:false, folder_id:'team', folder_name:'Team'};
  page.on('requestfailed', request => { if (new URL(request.url()).pathname === '/api/photos') calledOff++; });
  // `hold`: finishing this file takes until it is released, and every other request of an upload is told "busy" meanwhile.
  let gate = null;
  const hold = name => { const held = {name, busy:false}; held.started = new Promise(go => held.start = go); held.done = new Promise(end => held.release = end); return gate = held; };
  const busy = {detail:'Der Server ist gerade ausgelastet.'};
  const reset = (older = 0) => {
    gate = null;
    folders = [{id:'lib', name:'Fotos', parent_id:null, count:0, revision:1, trashed:false, can_write:true}];
    libs = null; library = []; transfers = new Map(); begun = []; posted = []; listDelay = 0; deleted = []; put = 0; open = new Set(); most = 0; rules = {}; slow = 0; feedReads = []; thumbnailIds = [];
    for (let i = 0; i < older; i++) add('alt-'+String(i).padStart(3,'0')+'.jpg', 'x'+i, '2025-'+String(12-Math.floor(i/40)).padStart(2,'0')+'-15T10:00:00');
  };
  function add(name, sha, time, folder = 'lib') {
    const base = name.replace(/(\.[^.]*)$/, ''), end = name.slice(base.length);
    let free = name;
    for (let n = 2; library.some(p => p.folder_id === folder && p.name === free); n++) free = base+' ('+n+')'+end;
    const id = '00000000-0000-4000-8000-'+String(++serial).padStart(12,'0');
    library.push({id, family:id, name:free, sha, mime:'image/jpeg', revision:1, favorite:false, folder_id:folder, trashed:false, can_write:true,
      size:10, created:time, display_time:time, version:1, width:1, height:1, ready:true, processed_at:time, metadata:null, task:null});
    return library[library.length-1];
  }
  const sorted = () => [...library].sort((a,b) => b.display_time.localeCompare(a.display_time) || b.id.localeCompare(a.id));
  const handler = async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const json = (value, status = 200) => route.fulfill({status, json:value}).catch(() => {});
    if (path === '/api/me') return json({user:{id:'photo-upload-fixture', name:'Synthetic Photos', email:'photos@test.invalid', csrf:'fixture', admin:true}, can_create:true});
    if (path === '/api/auth/logout') return json({});
    if (path === '/api/photos/settings') { settingsReads++; return json({enabled:true, available:true, supported_mimes:[], can_create:true,
      libraries:libs ?? [{...own, can_write:canWrite}]}); }
    if (path === '/api/photos/formats') return json({accept:'.jpg,.png,.heic,.mp4', formats:[{extension:'.jpg', mime:'image/jpeg'}, {extension:'.png', mime:'image/png'}, {extension:'.heic', mime:'image/heic'}, {extension:'.mp4', mime:'video/mp4'}]});
    if (path === '/api/photos') {
      // The cursor names the last file of a page, as the server does: what comes in meanwhile shifts nothing.
      const all = sorted().filter(p => p.trashed === (url.searchParams.get('trash') === 'true') && (url.searchParams.get('favorites') !== 'true' || p.favorite)), after = url.searchParams.get('after'), month = url.searchParams.get('month'), from = after ? all.findIndex(p => p.id === after) + 1 : month ? all.findIndex(p => p.display_time.slice(0,7) <= month) : 0, months = [];
      feedReads.push(Date.now());
      for (const photo of all) { const month = photo.display_time.slice(0,7); if (months.at(-1)?.month === month) months.at(-1).count++; else months.push({month, count:1}); }
      const answer = {items:all.slice(from, from+100), previous_cursor:month && from ? all[from].id : null, next_cursor:from+100 < all.length ? all[from+99].id : null, processor_ready:true, ...(url.searchParams.has('months') ? {months} : {})};
      if (listDelay) await wait(listDelay);
      return json(answer);
    }
    const one = library.find(p => !p.trashed && path === '/api/photos/'+p.id);
    if (one) return json(one);
    if (/^\/api\/photos\/[0-9a-f-]{36}$/.test(path)) return json({detail:'Foto nicht gefunden.'}, 404);
    if (/^\/api\/photos\/[^/]+\/labels$/.test(path)) return json({caption:'', rating:0, revision:1, updated:null});
    if (/^\/api\/photos\/discover\/photo\//.test(path)) return json({analysis:null, faces:[]});
    if (path === '/api/photos/thumbnails') {
      const form = new FormData();
      for (const id of url.searchParams.getAll('ids')) { thumbnailIds.push(id); form.append(id, new Blob([png], {type:'image/png'}), 'thumbnail'); }
      const response = new Response(form);
      return route.fulfill({contentType:response.headers.get('content-type'), body:Buffer.from(await response.arrayBuffer())}).catch(() => {});
    }
    if (/^\/api\/photos\/[^/]+\/(thumbnail|preview)$/.test(path)) return route.fulfill({contentType:'image/png', body:png});
    if (path === '/api/photos/collections') return json({library:library.length, favorites:0, trash:0});
    if (path === '/api/photos/albums' || path === '/api/photos/places') return json({items:[], next_cursor:null});
    if (path === '/api/file-folders' && method === 'GET') return json(folders);
    if (path === '/api/file-folders' && rules.folders) return json({detail:'Dieser Zugriff ist für diese Sitzung nicht freigegeben.'}, 403);
    if (path === '/api/file-folders') {
      const body = request.postDataJSON(), row = {id:'f'+folders.length, name:body.name, parent_id:body.parent_id, count:0, revision:1, trashed:false, can_write:true};
      posted.push(body.name+' in '+body.parent_id);
      if (rules.folderBusy-- > 0) return json({detail:'Der Server ist gerade ausgelastet.'}, 503);
      const taken = folders.some(f => f.name === body.name && f.parent_id === body.parent_id);
      if (!taken) folders.push(row);
      // `elsewhere`: another window made it just before this one asked.
      return taken || rules.elsewhere ? json({detail:'Ein Ordner mit diesem Namen ist bereits vorhanden.'}, 409) : json(row);
    }
    const upload = path.match(/^\/api\/drive\/uploads\/([^/]+)(\/finish)?$/);
    if (upload) {
      const [, id, finish] = upload;
      if (method === 'DELETE') { deleted.push(id); transfers.delete(id); open.delete(id); return json({}); }
      if (method === 'POST' && !finish) {
        const body = request.postDataJSON(); begun.push(body);
        const rule = rules[body.name] || rules['*'];
        if (rule && rule.times-- > 0) return json({detail:rule.detail}, rule.status);
        if (gate && body.name !== gate.name) { await gate.started; if (gate.busy) return json(busy, 503); }
        const found = body.unless_there && library.find(p => p.sha === body.sha256);
        if (found) return json({existing:{id:found.id, name:found.name}});
        transfers.set(id, {...body, offset:0}); open.add(id); most = Math.max(most, open.size);
        return json({id, offset:0, size:body.size});
      }
      const transfer = transfers.get(id);
      if (!transfer) return json({detail:'Übertragung nicht gefunden.'}, 404);
      if (method === 'PUT') {
        put++; await wait(slow || 15);
        transfer.offset += request.postDataBuffer()?.length ?? 0;
        return json({id, offset:transfer.offset, size:transfer.size});
      }
      if (rules.noFinish) return json(busy, 503);
      if (gate && transfer.name === gate.name) { gate.busy = true; gate.start(); await gate.done; gate.busy = false; }
      open.delete(id); transfers.delete(id);
      return json(add(transfer.name, transfer.sha256, '2026-12-29T10:'+String(serial%60).padStart(2,'0')+':00', transfer.folder));
    }
    if (path === '/api/events/stream') return route.fulfill({contentType:'text/event-stream', body:': fixture\n\n'});
    if (path === '/api/drive/browse') return json({items:[], folders, next_offset:null, trash_count:0, matches:[]});
    if (path === '/api/files-storage') return json({used:0, limit:100000, files:0, application:0});
    if (path === '/api/chats/linked') return json({places:[], chats:[], names:{}});
    if (path === '/api/notifications') return json({items:[], unread:0, next:null});
    if (path === '/api/conversations') return json({items:[], next:null});
    if (path === '/api/sync-preferences') return json({enabled:false, revision:1, profile:{}});
    if (path === '/api/persona') return json({presets:[], profile:{}});
    if (method !== 'GET') unknown.push(method+' '+path);
    return json([]);
  };
  await page.goto('about:blank');
  await page.unrouteAll({behavior:'wait'});
  await page.route('**/api/**', handler);
  await page.addInitScript(() => {
    localStorage.clear(); localStorage.setItem('lumen-language', 'de'); localStorage.setItem('lumen-appearance', 'graphite');
    const streams = [];
    window.EventSource = class extends EventTarget {
      static CONNECTING = 0; static OPEN = 1; static CLOSED = 2; readyState = 0;
      constructor(url) { super(); this.url = url; streams.push(this); setTimeout(() => { this.readyState = 1; this.onopen?.(new Event('open')); }, 0); }
      close() { this.readyState = 2; }
    };
    window.__emit = (kind, payload = {}) => { for (const stream of streams) if (stream.readyState === 1) stream.onmessage?.({data:JSON.stringify({kind, payload})}); };
  });
  const line = page.locator('.photos-upload'), now = line.locator('.photos-upload-now');
  const button = page.getByRole('button', {name:'Hochladen', exact:true});
  const photos = async () => {
    await page.goto(origin+'/?app=photos'); await page.getByRole('heading', {name:'Alle Fotos', exact:true}).waitFor();
    // Until the formats are read the button is off, and what is put into its field goes nowhere.
    if (canWrite) await until(() => button.isEnabled(), 'the upload is ready');
  };
  /** Through the button, the menu and the file dialog of the browser. */
  const choose = async files => {
    await button.click();
    const [chooser] = await Promise.all([page.waitForEvent('filechooser'), page.getByRole('menuitem', {name:'Fotos und Videos wählen'}).click()]);
    await chooser.setFiles(files.map(([name, text]) => ({name, mimeType:'application/octet-stream', buffer:Buffer.from(text)})));
  };
  const finished = async text => {
    try { await until(async () => await now.count() === 1 && await line.getByRole('button', {name:'Meldung schließen'}).count() === 1 && (await now.innerText()).includes(text), text, 30000); }
    catch { throw Error('waited for the summary "'+text+'", shown: '+(await line.count() ? await line.innerText() : 'no line')); }
  };
  const leaving = () => page.evaluate(() => { const event = new Event('beforeunload', {cancelable:true}); window.dispatchEvent(event); return event.defaultPrevented; });
  const many = (count, prefix) => Array.from({length:count}, (_, i) => [prefix+String(i).padStart(3,'0')+'.jpg', prefix+' picture '+i]);

  // ── Many files: there already, twice the same name, one refused, one time busy ───────────
  reset();
  await page.setViewportSize({width:1440, height:1000});
  await photos();
  const sha = await page.evaluate(async text => Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text))), byte => byte.toString(16).padStart(2,'0')).join(''), 'held before');
  add('vorhanden.jpg', sha, '2025-03-01T10:00:00');
  rules = {'kaputt.jpg':{status:422, detail:'Die Datei ist beschädigt.', times:1}, 'besetzt.jpg':{status:503, detail:'Der Server ist gerade ausgelastet.', times:1}};
  slow = 40;
  await button.focus(); await page.keyboard.press('Enter');
  same(await page.getByRole('menu', {name:'Hochladen', exact:true}).getByRole('menuitem').allInnerTexts(), ['Fotos und Videos wählen', 'Ordner wählen'], 'the keyboard opens the choice');
  await page.keyboard.press('Escape');
  await choose([...many(60, 'berg'), ['anders.jpg','held before'], ['zweimal.jpg','one'], ['zweimal.jpg','two'], ['kaputt.jpg','broken'], ['besetzt.jpg','busy'], ['Handy.HEIC','from a phone'], ['notiz.txt','words'], ['._berg.jpg','resource fork']]);
  await until(async () => await line.count() === 1 && /\d+ von 66/.test(await now.innerText()), 'the line says how far it is');
  assert(await line.getByRole('progressbar', {name:'Fortschritt beim Hochladen'}).count() === 1, 'a bar with a name');
  assert(await leaving(), 'the browser warns while something is open');
  await page.screenshot({path:'output/playwright/photo-upload-running.png'});
  await finished('64 hinzugefügt');
  same(await now.innerText(), '64 hinzugefügt · 1 schon da · 1 nicht hochgeladen · 2 andere Dateien übersprungen', 'the summary');
  assert((await line.getByRole('status').innerText()).includes('64 hinzugefügt'), 'the screen reader hears the end');
  assert(!await leaving(), 'no warning once it is done');
  assert(most >= 2 && most <= 3, 'a few at once, not all: '+most);
  assert(begun.every(b => b.folder === 'lib' && b.numbered === true && b.unless_there === true), 'into the library, names numbered, asked first');
  assert(begun.find(b => b.name === 'Handy.HEIC').mime === 'image/heic', 'the type by the list of the server');
  same(library.filter(p => p.name.startsWith('zweimal')).map(p => p.name).sort(), ['zweimal (2).jpg', 'zweimal.jpg'], 'the same name is no error');
  same([begun.filter(b => b.name === 'besetzt.jpg').length, library.some(p => p.name === 'besetzt.jpg')], [2, true], 'busy is tried again');
  await line.getByText('Gründe anzeigen').click();
  assert((await line.innerText()).includes('Die Datei ist beschädigt.') && (await line.innerText()).includes('kaputt.jpg'), 'each file not uploaded with its reason');
  await page.screenshot({path:'output/playwright/photo-upload-done.png'});
  const before = begun.length;
  await line.getByRole('button', {name:'Nicht hochgeladene erneut versuchen'}).click();
  await finished('1 hinzugefügt');
  same(begun.slice(before).map(b => b.name), ['kaputt.jpg'], 'only those not uploaded are tried again');
  await line.getByRole('button', {name:'Meldung schließen'}).click();
  assert(await line.count() === 0, 'the line can be closed');

  // ── Called off, then the same chosen again: only what is missing goes over ──
  reset();
  await photos();
  slow = 400;
  const thirty = many(30, 'see');
  await choose(thirty);
  await until(() => library.length >= 4, 'the first files arrived');
  await line.getByRole('button', {name:'Abbrechen', exact:true}).click();
  await finished('Abgebrochen.');
  await wait(900);
  const arrived = library.length;
  assert(arrived < 30 && deleted.length >= 1, 'calling off stops the rest and lets the open transfers go: '+arrived+'/'+deleted.length);
  same(await now.innerText(), 'Abgebrochen. '+arrived+' hinzugefügt · '+(30-arrived)+' nach dem Abbrechen nicht mehr hochgeladen', 'honest after calling off');
  slow = 0; put = 0;
  await choose(thirty);
  await finished('schon da');
  same(await now.innerText(), (30-arrived)+' hinzugefügt · '+arrived+' schon da', 'only the missing ones');
  same([put, library.length], [30-arrived, 30], 'nothing went over twice');

  // ── No room for one file is no reason to leave the others out ──────────────
  for (const [status, detail] of [[507, 'Es sind zu viele oder zu große Übertragungen zugleich offen.'], [413, 'Speicherlimit erreicht.']]) {
    reset();
    await photos();
    rules = {'gross.jpg':{status, detail, times:1000}};
    await choose([['gross.jpg','too large '+status], ...many(20, 'klein')]);
    await finished('hinzugefügt');
    same(await now.innerText(), '20 hinzugefügt · 1 nicht hochgeladen', status+' stops only its own file');
    same(begun.filter(b => b.name === 'gross.jpg').length, 1, 'and it is not sent again by itself');
  }

  // ── What hits every file stops the run once ────────────────────────────────
  reset();
  await photos();
  rules = {'*':{status:507, detail:'Der Speicher ist voll.', times:1000}};
  await choose(many(40, 'voll'));
  await finished('nicht hochgeladen');
  same(await now.innerText(), '0 hinzugefügt · 40 nicht hochgeladen', 'every file is accounted for');
  assert(begun.length <= 12, 'a full store is not asked forty times: '+begun.length);
  await line.getByText('Gründe anzeigen').click();
  same(await line.locator('details p').allInnerTexts(), ['Der Speicher ist voll.'], 'one reason');

  // ── A large file says which one and how far ────────────────────────────────
  reset();
  await photos();
  slow = 300;
  await page.evaluate(() => {
    const input = document.querySelector('.photos-upload-choose input[type=file]:not([webkitdirectory])'), transfer = new DataTransfer();
    transfer.items.add(new File([new Uint8Array(24 * 1024 * 1024)], 'urlaub.mp4', {type:'video/mp4'}));
    input.files = transfer.files; input.dispatchEvent(new Event('change', {bubbles:true}));
  });
  await until(async () => await line.count() === 1 && /urlaub\.mp4 · [1-9]\d* %/.test(await now.innerText()), 'name and share of a large file', 20000);
  await finished('1 hinzugefügt');

  // ── A folder, chosen or dropped: subfolders stay, other files are counted ──
  reset();
  await photos();
  await page.evaluate(paths => {
    const input = document.querySelector('.photos-upload-choose input[webkitdirectory]'), transfer = new DataTransfer();
    for (const path of paths) {
      const picked = new File(['content '+path], path.split('/').pop(), {type:'image/jpeg'});
      Object.defineProperty(picked, 'webkitRelativePath', {value:path});
      transfer.items.add(picked);
    }
    input.files = transfer.files; input.dispatchEvent(new Event('change', {bubbles:true}));
  }, ['Reise/a.jpg', 'Reise/b.jpg', 'Reise/Tag 2/c.jpg', 'Reise/liste.csv']);
  await finished('3 hinzugefügt');
  same(await now.innerText(), '3 hinzugefügt · 1 andere Datei übersprungen', 'a folder');
  same(folders.slice(1).map(f => f.name+' in '+f.parent_id), ['Reise in lib', 'Tag 2 in f1'], 'the folders are made once below the library');
  same(begun.map(b => b.name+' in '+b.folder).sort(), ['a.jpg in f1', 'b.jpg in f1', 'c.jpg in f2'], 'files land in their folders');
  const prevented = await page.evaluate(() => {
    const leaf = name => ({isFile:true, isDirectory:false, name, file:ok => ok(new File(['dropped '+name], name))});
    const tree = (name, ...batches) => ({isFile:false, isDirectory:true, name, createReader:() => ({readEntries:ok => ok(batches.shift() ?? [])})});
    const data = {types:['Files'], items:[{webkitGetAsEntry:() => tree('Kamera', [leaf('d.jpg'), leaf('e.jpg')])}], files:[]};
    return ['dragover', 'drop'].map(type => {
      const event = new DragEvent(type, {bubbles:true, cancelable:true});
      Object.defineProperty(event, 'dataTransfer', {value:data});
      document.querySelector('.photos-content').dispatchEvent(event);
      return event.defaultPrevented;
    });
  });
  same(prevented, [true, true], 'the browser does not open what is dropped');
  await finished('2 hinzugefügt');
  same(begun.slice(3).map(b => b.name+' in '+b.folder).sort(), ['d.jpg in f3', 'e.jpg in f3'], 'a dropped folder');

  // The Photos window of a desktop may see folders but not make them: everything lands in the library itself.
  reset(); rules = {folders:true};
  await photos();
  await page.evaluate(() => {
    const input = document.querySelector('.photos-upload-choose input[webkitdirectory]'), transfer = new DataTransfer();
    const picked = new File(['flat'], 'f.jpg', {type:'image/jpeg'});
    Object.defineProperty(picked, 'webkitRelativePath', {value:'Reise/f.jpg'});
    transfer.items.add(picked); input.files = transfer.files; input.dispatchEvent(new Event('change', {bubbles:true}));
  });
  await finished('1 hinzugefügt');
  same(begun.map(b => b.name+' in '+b.folder), ['f.jpg in lib'], 'flat where folders may not be made');

  // ── A folder the server was too busy to make, or that was made elsewhere meanwhile, holds nothing up ──
  const pick = paths => page.evaluate(paths => {
    const input = document.querySelector('.photos-upload-choose input[webkitdirectory]'), transfer = new DataTransfer();
    for (const path of paths) {
      const picked = new File(['content '+path], path.split('/').pop(), {type:'image/jpeg'});
      Object.defineProperty(picked, 'webkitRelativePath', {value:path});
      transfer.items.add(picked);
    }
    input.files = transfer.files; input.dispatchEvent(new Event('change', {bubbles:true}));
  }, paths);
  const trip = ['Reise/a.jpg', 'Reise/b.jpg', 'Reise/c.jpg', 'Reise/d.jpg', 'Reise/Tag 2/e.jpg'];
  reset(); rules = {folderBusy:1};
  await photos();
  await pick(trip);
  await until(() => posted.filter(p => p === 'Reise in lib').length === 2, 'a folder the server was busy for is asked for again', 8000);
  await finished('5 hinzugefügt');
  same(await now.innerText(), '5 hinzugefügt', 'one busy answer for a folder costs no file');
  reset(); rules = {elsewhere:true};
  await photos();
  await pick(trip);
  await finished('hinzugefügt');
  same(await now.innerText(), '5 hinzugefügt', 'a folder made elsewhere meanwhile costs no file');
  same(begun.map(b => b.name+' in '+b.folder).sort(), ['a.jpg in f1', 'b.jpg in f1', 'c.jpg in f1', 'd.jpg in f1', 'e.jpg in f2'], 'and is used');
  same(posted, ['Reise in lib', 'Tag 2 in f1'], 'without being asked for again');

  // ── What arrives shows while the rest goes on, and the view does not jump ──
  reset(360);
  await photos();
  await page.locator('.photos-card').first().waitFor();
  const scrolled = () => page.evaluate(() => {
    const card = [...document.querySelectorAll('.photos-card')].find(c => c.getBoundingClientRect().top >= 0);
    return card && {name:card.textContent, top:Math.round(card.getBoundingClientRect().top)};
  });
  for (let i = 0; i < 6; i++) { await page.mouse.wheel(0, 900); await wait(150); }
  await until(async () => (await page.locator('.photos-month-jump select option').count()) > 3 && !!(await scrolled()), 'scrolled into the library');
  await wait(800);
  const view = await scrolled(), seen = thumbnailIds.length;
  // New ones above, as an upload brings them; events come without a pause, as during a long run.
  const emit = setInterval(() => { add('neu-'+serial+'.jpg', 'new'+serial, '2026-12-29T12:00:00'); page.evaluate(() => window.__emit('file.created', {id:'x'})).catch(() => {}); }, 120);
  const started = Date.now(), reads = feedReads.length;
  await until(() => feedReads.length > reads, 'the list is read again while events keep coming', 7000);
  assert(Date.now() - started >= 3000, 'and not for every single one');
  await wait(5000);
  clearInterval(emit);
  await wait(1500);
  const after = await scrolled();
  assert(after && after.name === view.name && Math.abs(after.top - view.top) <= 2, 'the same photo stays where it was: '+JSON.stringify([view, after]));
  assert(thumbnailIds.length - seen < 40, 'the pictures already there are not fetched anew: '+(thumbnailIds.length - seen));
  await page.screenshot({path:'output/playwright/photo-upload-scrolled.png'});

  // ── A list that takes longer than the events are apart is still read to its end ──
  reset(360);
  await photos();
  await page.locator('.photos-card').first().waitFor();
  const down = async () => {
    for (let i = 0; i < 6; i++) { await page.mouse.wheel(0, 900); await wait(150); }
    await until(async () => (await page.locator('.photos-month-jump select option').count()) > 3 && !!(await scrolled()), 'scrolled into the library');
    await wait(800);
    return scrolled();
  };
  const where = await down();
  listDelay = 1800; calledOff = 0;
  const upload = setInterval(() => { add('spaet-'+serial+'.jpg', 'late'+serial, '2026-12-29T12:00:00'); page.evaluate(() => window.__emit('file.created', {id:'x'})).catch(() => {}); }, 120);
  try { await until(async () => await page.locator('.photos-month-jump option[value="2026-12"]').count() > 0, 'new photos show while events keep coming', 22000); }
  finally { clearInterval(upload); }
  same(calledOff, 0, 'no list being read is called off for a new file');
  const there = await scrolled();
  assert(there && there.name === where.name && Math.abs(there.top - where.top) <= 2, 'and the view stays: '+JSON.stringify([where, there]));

  // A folder made on the way takes no one's access away: the pictures there stay.
  reset(360);
  await photos();
  await page.locator('.photos-card').first().waitFor();
  const held = await down(), fetched = thumbnailIds.length;
  await page.evaluate(() => window.__emit('folder.created', {id:'neu'}));
  await wait(2000);
  same([thumbnailIds.length - fetched, await scrolled()], [0, held], 'a new folder fetches no picture anew and moves nothing');

  // ── While pictures still wait for their preview, the line that says so stays, and nothing moves up and down ──
  const stays = async selector => {
    await page.evaluate(selector => {
      window.__tops = [];
      const frame = () => {
        const node = document.querySelector(selector);
        window.__tops.push(node ? Math.round(node.getBoundingClientRect().top) : null);
        window.__frame = requestAnimationFrame(frame);
      };
      frame();
    }, selector);
    const events = setInterval(() => { page.evaluate(() => window.__emit('file.created', {id:'x'})).catch(() => {}); }, 120);
    await wait(10000);
    clearInterval(events);
    await wait(1000);
    return page.evaluate(() => { cancelAnimationFrame(window.__frame); return [...new Set(window.__tops)]; });
  };
  for (const down_ of [false, true]) {
    reset(360);
    library.forEach((photo, index) => { if (index % 3 === 0) { photo.ready = false; photo.processed_at = null; } });
    await photos();
    await page.locator('.photos-card').first().waitFor();
    const selector = down_ ? '.photos-card[aria-label="'+(await down()).name.split('.jpg')[0]+'.jpg"]' : '.photos-grid-pane';
    await page.getByText('Vorschauen werden im Hintergrund erstellt …').waitFor();
    listDelay = 300;
    const tops = await stays(selector);
    assert(tops.length === 1, (down_ ? 'further down' : 'at the top')+' the list does not move while it is read again: '+JSON.stringify(tops));
  }

  // ── At the top the list does not grow with everything that arrives ─────────
  reset(360);
  await photos();
  await page.locator('.photos-card').first().waitFor();
  await wait(800);
  const burst = async () => {
    const reads = feedReads.length;
    for (let i = 0; i < 800; i++) add('viele-'+serial+'.jpg', 'many'+serial, '2026-12-29T13:00:00');
    await page.evaluate(() => window.__emit('file.created', {id:'x'}));
    await page.locator('.photos-card[aria-label^="viele-"]').first().waitFor();
    await wait(1500);
    return feedReads.length - reads;
  };
  const pages = await burst();
  assert(pages <= 2, 'a page or two are read, not all that came in: '+pages);

  // But what she has open stays, though it was at the end of what was read.
  reset(360);
  await photos();
  await page.locator('.photos-card').first().click();
  const box = page.getByRole('dialog', {name:'Photos – Bildansicht'});
  for (let i = 2; i <= 96; i++) { await page.keyboard.press('ArrowRight'); await box.getByText(i+' / 100+', {exact:true}).waitFor(); }
  const openName = await box.locator('header strong').innerText();
  await burst();
  assert(await box.count() === 1 && await box.locator('header strong').innerText() === openName, 'the open photo stays open: '+openName);
  await page.keyboard.press('Escape');

  // Nor one she opens at the end while the list, several pages long, is still being read anew.
  reset(360);
  await photos();
  await page.locator('.photos-card').first().waitFor();
  const last = page.locator('.photos-card[aria-label="alt-320.jpg"]');
  const wheel = async by => { await page.mouse.wheel(0, by); await wait(200); };
  await page.mouse.move(720, 500);
  await until(async () => { await wheel(100000); return await last.count() === 1; }, 'all pages are there', 20000);
  await wheel(-100000); await wait(800);
  listDelay = 1000;
  const asked = feedReads.length;
  for (let i = 0; i < 80; i++) add('dazu-'+serial+'.jpg', 'more'+serial, '2026-12-29T14:00:00');
  await page.evaluate(() => window.__emit('file.created', {id:'x'}));
  await until(() => feedReads.length === asked + 2, 'the second page is asked for, the first was judged at the top');
  await wheel(100000);
  await last.click();
  await until(async () => await page.locator('.photos-month-jump option[value="2026-12"]').count() === 1, 'the new reading is shown', 20000);
  await wait(500);
  same(await box.count() === 1 && await box.locator('header strong').innerText(), 'alt-320.jpg', 'a photo opened during a long reading stays open');
  await page.keyboard.press('Escape');

  // The reading that looks for finished previews keeps it, too: photos can be there before the event that says so.
  reset(360);
  library.forEach((photo, index) => { if (index % 3 === 0) { photo.ready = false; photo.processed_at = null; } });
  await photos();
  await page.locator('.photos-card').first().waitFor();
  await page.mouse.move(720, 500);
  await until(async () => { await wheel(100000); return await last.count() === 1; }, 'all pages are there', 20000);
  await last.click();
  await page.getByText('Vorschauen werden im Hintergrund erstellt …').waitFor();
  const looked = feedReads.length;
  for (let i = 0; i < 80; i++) add('leise-'+serial+'.jpg', 'quiet'+serial, '2026-12-29T15:00:00');
  await until(() => feedReads.length >= looked + 4, 'the previews are looked for', 15000);
  await wait(500);
  same(await box.count() === 1 && await box.locator('header strong').innerText(), 'alt-320.jpg', 'looking for previews leaves the open photo open');
  await page.keyboard.press('Escape');

  // ── Further down in the month the new ones go into, the same photo stays in the first row ──
  const firstRow = () => page.evaluate(() => {
    let parent = document.querySelector('.photos-grid').parentElement;
    while (parent && parent !== document.body && !/auto|scroll/.test(getComputedStyle(parent).overflowY)) parent = parent.parentElement;
    const edge = parent && parent !== document.body ? parent.getBoundingClientRect().top + parent.clientTop : 0;
    const seen = [...document.querySelectorAll('.photos-card')].map(card => ({name:card.getAttribute('aria-label'), box:card.getBoundingClientRect()})).filter(card => card.box.bottom > edge + 1);
    const top = Math.min(...seen.map(card => card.box.top));
    return seen.filter(card => Math.abs(card.box.top - top) < 1).map(card => ({name:card.name, top:Math.round(card.box.top - edge)}));
  });
  for (const [width, height] of [[1440, 1000], [390, 844]]) {
    reset();
    for (let i = 0; i < 360; i++) add('juni-'+String(i).padStart(3,'0')+'.jpg', 'june'+width+'-'+i, '2025-06-15T10:00:00');
    await page.setViewportSize({width, height});
    await photos();
    await page.locator('.photos-card').first().waitFor();
    await page.mouse.move(width / 2, height / 2);
    for (let i = 0; i < 6; i++) await wheel(900);
    await wait(800);
    const before = await firstRow();
    assert(13 % before.length && before[0].name !== 'juni-359.jpg', 'scrolled, and thirteen new ones do not fill whole rows: '+before.length);
    for (let batch = 1; batch <= 20; batch++) {
      for (let i = 0; i < 13; i++) add('neu-'+serial+'.jpg', 'more'+serial, '2025-06-20T10:00:00');
      await page.evaluate(() => window.__emit('file.created', {id:'x'}));
      await page.locator('.photos-month-jump option').filter({hasText:'('+(360 + 13 * batch)+')'}).waitFor({state:'attached'});
      await wait(100);
    }
    const after = await firstRow(), kept = after.find(card => card.name === before[0].name);
    assert(kept && Math.abs(kept.top - before[0].top) <= 2, width+': after twenty times thirteen new ones the same photo is in the first row: '+JSON.stringify([before[0], after]));
  }
  await page.setViewportSize({width:1440, height:1000});

  // ── An arrow key while the list is being read anew is not lost ─────────────
  reset(130);
  await photos();
  await page.locator('.photos-card').first().click();
  for (let i = 2; i <= 100; i++) { await page.keyboard.press('ArrowRight'); await box.getByText(i+' / 100+', {exact:true}).waitFor(); }
  same(await box.locator('header strong').innerText(), 'alt-100.jpg', 'the last loaded photo');
  listDelay = 1000;
  const reading = feedReads.length;
  add('dazu.jpg', 'dazu', '2026-12-29T16:00:00');
  await page.evaluate(() => window.__emit('file.created', {id:'x'}));
  await until(() => feedReads.length > reading, 'the list is being read');
  await page.keyboard.press('ArrowRight');
  await until(async () => await box.locator('header strong').innerText() === 'alt-099.jpg', 'the key is answered once the list is there');
  await page.keyboard.press('Escape');

  // ── It goes on while she is elsewhere in Lumen ─────────────────────────────
  reset();
  await photos();
  slow = 300;
  await choose(many(9, 'weiter'));
  const app = async name => {
    await page.getByRole('button', {name:'Alle Apps', exact:true}).click();
    await page.getByRole('navigation', {name:'Alle Apps'}).getByRole('button', {name}).click();
  };
  await app('Drive');
  await page.getByRole('region', {name:'Lumen Drive', exact:true}).waitFor();
  await until(() => library.length === 9, 'all arrived while she was in Drive', 20000);
  await app('Photos');
  await finished('9 hinzugefügt');

  // ── Who may not add has no button, and a drop goes nowhere ─────────────────
  reset(); canWrite = false;
  await photos();
  await page.locator('.photos-nav').waitFor();
  assert(await button.count() === 0, 'no button without the right to add');
  assert(await page.evaluate(() => {
    const event = new DragEvent('drop', {bubbles:true, cancelable:true});
    Object.defineProperty(event, 'dataTransfer', {value:{types:['Files'], items:[], files:[new File(['z'], 'z.jpg')]}});
    document.querySelector('.photos-content').dispatchEvent(event);
    return event.defaultPrevented;
  }), 'the browser stays in Lumen');
  await wait(300);
  same(begun.length, 0, 'nothing is sent');
  canWrite = true;

  // ── Narrow, light and dark, English ────────────────────────────────────────
  reset(12);
  rules = {'b.jpg':{status:422, detail:'Die Datei ist beschädigt.', times:1}};
  await page.setViewportSize({width:390, height:844});
  await photos();
  await choose([['a.jpg','1'], ['b.jpg','2'], ['ein sehr langer Dateiname von der Kamera mit Datum und Ort 2026-12-29 17.55.12.jpg','3']]);
  await finished('2 hinzugefügt');
  await line.getByText('Gründe anzeigen').click();
  const fits = () => page.evaluate(() => ({wide:document.documentElement.scrollWidth <= innerWidth,
    small:[...document.querySelectorAll('.photos-upload button, .photos-upload-choose button')].filter(b => b.getBoundingClientRect().height < 44).length}));
  same(await fits(), {wide:true, small:0}, 'at 390 nothing sticks out and the buttons can be hit');
  await page.screenshot({path:'output/playwright/photo-upload-phone.png'});
  await page.evaluate(() => { document.documentElement.dataset.theme = 'atelier'; });
  await page.screenshot({path:'output/playwright/photo-upload-phone-light.png'});
  await page.setViewportSize({width:1440, height:1000});
  await page.screenshot({path:'output/playwright/photo-upload-wide-light.png'});
  await page.getByRole('combobox', {name:'Sprache / Language', exact:true}).selectOption('en');
  await page.locator('.photos-upload-now').filter({hasText:'2 added · 1 not uploaded'}).waitFor();
  assert(await page.getByRole('button', {name:'Upload', exact:true}).count() === 1, 'English button');
  await page.getByRole('combobox', {name:'Sprache / Language', exact:true}).selectOption('de');

  // The cases below all run, so that one run names every one that fails.
  const wrong = [];
  const check = async (name, run) => { try { await run(); } catch (error) { wrong.push(name+': '+error.message.split('\n')[0]); } };
  const nav = name => page.locator('.photos-nav').getByRole('button', {name}).click();

  // ── A library of a project is named where she uploads into it; other views name no target and take only her own ──
  const shared = page.locator('.photos-upload-choose').getByText('Sichtbar für Mitglieder dieses Projekts.', {exact:true});
  const into = page.getByRole('combobox', {name:'Hochladen in'});
  const dropped = name => page.evaluate(name => {
    const data = {types:['Files'], items:[], files:[new File(['dropped '+name], name, {type:'image/jpeg'})]};
    return ['dragover', 'drop'].map(type => {
      const event = new DragEvent(type, {bubbles:true, cancelable:true});
      Object.defineProperty(event, 'dataTransfer', {value:data});
      document.querySelector('.photos-content').dispatchEvent(event);
      return event.defaultPrevented;
    });
  }, name);
  const favorites = async () => { await nav(/^Favoriten/); await page.getByRole('heading', {name:'Favoriten', exact:true}).waitFor(); };
  await check('only the library of a project', async () => {
    reset(3); libs = [team];
    await photos();
    same([await shared.count(), await into.count()], [1, 0], 'one target, and the page says who sees it');
    await page.screenshot({path:'output/playwright/photo-upload-project.png'});
    await page.setViewportSize({width:390, height:844});
    assert(await shared.isVisible() && await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'said on a phone, too');
    await page.screenshot({path:'output/playwright/photo-upload-project-phone.png'});
    await page.setViewportSize({width:1440, height:1000});
    await favorites();
    same(await dropped('privat.jpg'), [true, true], 'the browser stays in Lumen');
    await wait(700);
    same(begun.map(b => b.folder), [], 'a view that names no target does not put it into the project');
  });
  await check('a chosen project library', async () => {
    reset(3); libs = [own, team];
    await photos();
    same([await into.inputValue(), await shared.count()], ['lib', 0], 'her own is the target, and nothing to say about it');
    await into.selectOption('team');
    assert(await shared.count() === 1, 'the page says who sees it');
    await page.screenshot({path:'output/playwright/photo-upload-two.png'});
    await favorites();
    await dropped('privat.jpg');
    await finished('1 hinzugefügt');
    same(begun.map(b => b.folder), ['lib'], 'dropped where no target shows, it lands in her own');
    await nav(/^Alle Fotos/);
    same([await into.inputValue(), await shared.count()], ['team', 1], 'and "Alle Fotos" has her choice as before');
  });

  // ── On a phone a tile without a picture keeps its name, a finished one stays a picture ──
  await check('names on the phone', async () => {
    reset(3);
    Object.assign(add('Ein sehr langer Dateiname von der Kamera mit Datum und Ort 2026-12-29 17.55.12.mp4', 'video', '2026-12-30T10:00:00'), {ready:false, processed_at:null, mime:'video/mp4'});
    add('weggeworfen mit einem ebenfalls sehr langen Namen aus dem Urlaub.jpg', 'thrown away', '2026-12-30T09:00:00').trashed = true;
    await page.setViewportSize({width:390, height:844});
    await photos();
    // Per tile: without a picture? is the name there? is it inside its tile?
    const named = () => page.locator('.photos-card').evaluateAll(cards => cards.map(card => {
      const name = card.querySelector('strong').getBoundingClientRect(), tile = card.getBoundingClientRect();
      return [card.classList.contains('is-unready'), name.height > 0, name.height > 0 && name.bottom <= tile.bottom + 1 && name.right <= tile.right + 1].map(Number).join('');
    }));
    const look = async name => {
      for (const theme of ['graphite', 'atelier']) {
        await page.evaluate(theme => { document.documentElement.dataset.theme = theme; }, theme);
        await wait(400); // the colours fade over
        await page.locator('.photos-grid').screenshot({path:'output/playwright/photo-upload-names-'+name+'-'+theme+'.png'});
      }
    };
    await page.locator('.photos-card').nth(3).waitFor();
    await look('all');
    same(await named(), ['111', '000', '000', '000'], 'the tile without a picture is named');
    await nav(/^Papierkorb/);
    await page.locator('.photos-card[aria-label^="weggeworfen"]').waitFor();
    await look('trash');
    same(await named(), ['111'], 'and so is one in the trash');
  });
  await page.setViewportSize({width:1440, height:1000});

  // ── A photo gets its capture date while she looks at it, has it picked or stands at it, and moves to that month ──
  const move = (name, time) => { library.find(p => p.name === name).display_time = time; };
  const remove = name => library.splice(library.findIndex(p => p.name === name), 1);
  const changed = () => page.evaluate(() => window.__emit('file.created', {id:'x'}));
  /** Says that something changed, and waits for the list that has this month. */
  const told = async month => { await changed(); await page.locator('.photos-month-jump option[value="'+month+'"]').waitFor({state:'attached'}); await wait(600); };
  const tile = index => page.locator('.photos-card').nth(index);
  const nameOf = index => tile(index).getAttribute('aria-label');
  const select = () => page.getByRole('button', {name:'Mehrere auswählen'}).click();
  const picked = async () => Number.parseInt(await page.locator('.photo-bulk p').first().innerText());
  const viewed = async () => await box.count() === 1 ? box.locator('header strong').innerText() : 'nothing is open';
  const wholeList = async () => {
    await page.mouse.move(720, 500);
    await until(async () => { await wheel(100000); return await page.locator('.photos-card[aria-label="alt-320.jpg"]').count() === 1; }, 'all pages are there', 20000);
  };
  const newest = async () => { reset(360); add('neu.jpg', 'neu', '2026-12-29T10:00:00'); await photos(); await page.locator('.photos-card[aria-label="neu.jpg"]').waitFor(); };

  await check('the open photo moves past what is loaded', async () => {
    await newest();
    await tile(0).click();
    await box.getByText('1 / 100+', {exact:true}).waitFor();
    move('neu.jpg', '2020-01-01T10:00:00');
    await told('2020-01');
    same(await viewed(), 'neu.jpg', 'it stays open');
  });
  await check('a picked photo moves past what is loaded', async () => {
    await newest();
    await select();
    await tile(0).click(); await tile(1).click();
    move('neu.jpg', '2020-01-01T10:00:00');
    await told('2020-01');
    same(await picked(), 2, 'both stay picked');
    // Really gone: that shows once all of the list is there.
    remove('neu.jpg');
    await wholeList();
    await changed();
    await until(async () => await picked() === 1, 'what is gone drops out where all of the list is there');
  });
  for (const how of ['open', 'picked']) await check('the reading for previews moves the '+how+' photo past what is loaded', async () => {
    reset(360);
    library.forEach((photo, index) => { if (index % 3 === 0) { photo.ready = false; photo.processed_at = null; } });
    add('neu.jpg', 'neu', '2026-12-29T10:00:00');
    await photos();
    await page.getByText('Vorschauen werden im Hintergrund erstellt …').waitFor();
    if (how === 'picked') await select();
    await tile(0).click();
    // No event: the reading that looks for previews finds it moved.
    move('neu.jpg', '2020-01-01T10:00:00');
    await page.locator('.photos-month-jump option[value="2020-01"]').waitFor({state:'attached'});
    await wait(600);
    same(how === 'picked' ? await picked() : await viewed(), how === 'picked' ? 1 : 'neu.jpg', 'it stays');
  });
  await check('after a jump the list goes on upwards', async () => {
    reset(360);
    await photos();
    await page.locator('.photos-month-jump select').selectOption('2025-05');
    await page.getByRole('heading', {name:'Mai 2025', exact:true}).waitFor();
    await select();
    const name = await nameOf(0);
    await tile(0).click(); await tile(1).click();
    move(name, '2026-12-01T10:00:00');
    await told('2026-12');
    same(await picked(), 2, 'the one above the month she jumped to stays picked');
  });
  await check('where all of the list is there, what is gone is gone', async () => {
    reset(12);
    await photos();
    await tile(11).waitFor();
    await select();
    const name = await nameOf(0);
    await tile(0).click(); await tile(1).click();
    remove(name);
    await changed();
    await until(async () => await picked() === 1, 'it drops out of the choice');
  });
  await check('a deleted open photo closes', async () => {
    reset(360);
    await photos();
    const name = await nameOf(0);
    await tile(0).click(); await box.waitFor();
    remove(name);
    await changed();
    await box.waitFor({state:'detached'});
  });
  await check('no month stands twice while the list is read', async () => {
    reset(360);
    await photos();
    const name = await nameOf(2);
    await tile(2).click(); await box.waitFor();
    await page.evaluate(() => {
      window.__twice = [];
      new MutationObserver(() => {
        const months = [...document.querySelectorAll('.photos-grid h3')].map(h => h.textContent);
        if (new Set(months).size < months.length) window.__twice.push(months.join(', '));
      }).observe(document.body, {subtree:true, childList:true, characterData:true});
    });
    listDelay = 1500;
    move(name, '2024-01-01T10:00:00');
    await told('2024-01');
    same(await page.evaluate(() => window.__twice.slice(0, 1)), [], 'each month once');
    same(await viewed(), name, 'and the photo stays open');
  });
  await check('the photo that holds the view moves to another month', async () => {
    reset(360);
    await photos();
    await page.locator('.photos-card').first().waitFor();
    await page.mouse.move(720, 500);
    for (let i = 0; i < 6; i++) await wheel(900);
    await wait(800);
    const holds = async (month, label) => {
      const before = await firstRow();
      move(before[0].name, month+'-01T10:00:00');
      await told(month);
      const after = await firstRow(), next = after.find(card => card.name === before[1].name);
      assert(next && Math.abs(next.top - before[1].top) <= 2, label+': the next one in sight holds the view: '+JSON.stringify([before.slice(0, 2), after.slice(0, 2)]));
    };
    await holds('2026-12', 'first change');
    // Now the view is held by one photo from reading to reading: that one moves.
    add('dazu.jpg', 'dazu', '2026-11-29T10:00:00');
    await told('2026-11');
    await holds('2026-10', 'the held one');
  });

  // ── What is gone or has left the view does not stay open or picked, although the list goes on ──
  const happened = kind => page.evaluate(kind => window.__emit(kind, {id:'x'}), kind);
  /** As with another tab in front or the window down. */
  const hide = hidden => page.evaluate(hidden => {
    if (hidden) Object.defineProperty(document, 'hidden', {value:true, configurable:true}); else delete document.hidden;
    document.dispatchEvent(new Event('visibilitychange'));
  }, hidden);
  for (const event of ['file.trashed', 'drive.share_changed']) await check('gone while the tab is hidden, told by '+event, async () => {
    reset(360);
    await photos();
    const name = await nameOf(0);
    await tile(0).click(); await box.waitFor(); await wait(500);
    await hide(true);
    remove(name);
    await happened(event);
    await box.waitFor({state:'detached'});
  });

  // ── A new date within the month moves a photo, too ──
  const reread = async () => { const before = feedReads.length; await changed(); await until(() => feedReads.length > before, 'the list is read'); await wait(800); };
  await check('the photo that holds the view moves within its month', async () => {
    reset();
    for (let i = 0; i < 90; i++) add('dez-'+String(i).padStart(2,'0')+'.jpg', 'dez'+i, '2026-12-20T'+String(23 - Math.floor(i/60)).padStart(2,'0')+':'+String(59 - i%60).padStart(2,'0')+':00');
    await photos();
    await page.locator('.photos-card').first().waitFor();
    await page.mouse.move(720, 500);
    await wheel(900);
    await wait(800);
    for (const label of ['first change', 'the held one']) {
      const before = await firstRow();
      move(before[0].name, '2026-12-01T00:00:00'); // the end of its month
      await reread();
      const after = await firstRow(), next = after.find(card => card.name === before[1].name);
      assert(next && Math.abs(next.top - before[1].top) <= 2, label+': the next one in sight holds the view: '+JSON.stringify([before.slice(0, 2), after.slice(0, 2)]));
    }
  });
  await check('the open photo with a new date is not drawn anew in its old place', async () => {
    reset();
    const late = add('spaet.jpg', 'late', '2026-12-29T10:00:00');
    Object.assign(late, {ready:false, processed_at:null, mime:'video/mp4'});
    add('mitte.jpg', 'middle', '2026-12-15T10:00:00');
    await photos();
    await tile(0).click(); await box.waitFor(); await wait(500);
    listDelay = 3000;
    Object.assign(late, {ready:true, processed_at:late.created, display_time:'2026-12-01T10:00:00'});
    const read = page.waitForResponse(response => response.url().endsWith('/api/photos/'+late.id));
    await changed(); await read; await wait(500);
    same(await page.locator('.photos-card').evaluateAll(cards => cards.map(card => card.getAttribute('aria-label')+(card.classList.contains('is-unready') ? ' (old)' : ''))),
      ['spaet.jpg (old)', 'mitte.jpg'], 'until the list is there');
    await until(async () => await nameOf(0) === 'mitte.jpg', 'the list puts it where it belongs');
  });

  // ── What is picked and no longer there ──
  const favored = async () => { reset(360); library.forEach(photo => photo.favorite = true); await photos(); await favorites(); await tile(0).waitFor(); await select();
    const names = [await nameOf(0), await nameOf(1)]; await tile(0).click(); await tile(1).click(); return names; };
  const jumpTo = async (month, title) => { await page.locator('.photos-month-jump select').selectOption(month); await page.getByRole('heading', {name:title, exact:true}).waitFor(); };
  await check('a picked photo deleted elsewhere drops out while the list goes on', async () => {
    await newest();
    await select();
    await tile(0).click(); await tile(1).click();
    remove('neu.jpg');
    await happened('file.trashed');
    await until(async () => await picked() === 1, 'it drops out of the choice');
  });
  await check('a picked photo taken out of the favorites drops out', async () => {
    const names = await favored();
    library.find(p => p.name === names[0]).favorite = false;
    await changed();
    await until(async () => await picked() === 1, 'it drops out of the choice');
  });
  await check('a picked photo that moved within what is loaded and then left the view drops out', async () => {
    const names = await favored();
    move(names[0], '2025-12-01T10:00:00');
    await changed();
    await until(async () => await nameOf(0) === names[1], 'it moved');
    await wait(500);
    same(await picked(), 2, 'moved is still picked');
    library.find(p => p.name === names[0]).favorite = false;
    await changed();
    await until(async () => await picked() === 1, 'it drops out of the choice');
  });
  await check('where all of the view is there, a picked photo that got a date and left it drops out', async () => {
    // As in "Ohne Aufnahmedatum": the date itself takes the photo out of the view.
    reset(12); library.forEach(photo => photo.favorite = true);
    await photos(); await favorites(); await tile(11).waitFor(); await select();
    const name = await nameOf(0);
    await tile(0).click(); await tile(1).click();
    move(name, '2020-01-01T10:00:00');
    library.find(p => p.name === name).favorite = false;
    await changed();
    await until(async () => await picked() === 1, 'it drops out of the choice');
  });
  await check('out of sight after a jump: what is there stays picked, what is gone does not', async () => {
    reset(360);
    await photos();
    await select();
    const name = await nameOf(0);
    await tile(0).click();
    await jumpTo('2025-05', 'Mai 2025');
    await tile(0).click();
    await reread();
    same(await picked(), 2, 'above the month she jumped to stays picked');
    remove(name);
    await happened('file.trashed');
    await until(async () => await picked() === 1, 'gone is gone there, too');
  });
  await check('in the trash, which has no read of its own, the place decides', async () => {
    reset(360); library.forEach(photo => photo.trashed = true);
    await photos(); await nav(/^Papierkorb/); await tile(0).waitFor(); await select();
    const name = await nameOf(0);
    await tile(0).click(); await tile(1).click();
    remove(name);
    await happened('file.deleted');
    await until(async () => await picked() === 1, 'gone is gone');
    await jumpTo('2025-05', 'Mai 2025');
    await reread();
    same(await picked(), 1, 'the one above the month she jumped to stays picked');
  });

  // ── While one file is being finished the server keeps her waiting: the rest of the run waits, too ──
  // The pauses of the run a hundred times as fast. Theirs is a promise's own resolver; time limits of requests stay.
  const quick = () => page.evaluate(() => {
    const real = window.setTimeout; window.__pauses = [];
    window.setTimeout = (done, ms, ...rest) => {
      if ([1000, 3000, 10000, 30000].includes(ms) && String(done).includes('[native code]')) { window.__pauses.push(ms); ms /= 100; }
      return real(done, ms, ...rest);
    };
  });
  await check('a long finish does not end the run', async () => {
    reset(); const held = hold('lang.jpg');
    await photos(); await quick();
    await choose([['lang.jpg','long'], ['a.jpg','1'], ['b.jpg','2'], ['c.jpg','3'], ['d.jpg','4']]);
    await until(() => held.busy, 'the large one is being finished');
    await wait(2500); // longer than all the pauses together, 0.44 s as fast as here
    held.release();
    await finished('hinzugefügt');
    same(await now.innerText(), '5 hinzugefügt', 'every file arrived');
    const pauses = await page.evaluate(() => window.__pauses);
    assert(pauses.includes(30000) && pauses.length < 40, 'and the pauses grow as before: '+pauses.join());
  });
  await check('calling off works while it waits', async () => {
    reset(); const held = hold('lang.jpg');
    await photos(); await quick();
    await choose([['lang.jpg','long again'], ['a.jpg','5'], ['b.jpg','6']]);
    await until(() => held.busy && begun.length >= 9, 'the others try again and again');
    await line.getByRole('button', {name:'Abbrechen', exact:true}).click();
    await wait(600);
    const asked = begun.length;
    await wait(1000);
    same(begun.length, asked, 'no further try');
    held.release();
    await finished('Abgebrochen.');
    same(await now.innerText(), 'Abgebrochen. 1 hinzugefügt · 2 nach dem Abbrechen nicht mehr hochgeladen', 'and the summary says so');
  });
  await check('busy with nothing being finished still ends the run', async () => {
    reset(); rules = {'*':{status:503, detail:'Der Server ist gerade ausgelastet.', times:1000}};
    await photos(); await quick();
    await choose(many(10, 'voll'));
    await finished('nicht hochgeladen');
    same(await now.innerText(), '0 hinzugefügt · 10 nicht hochgeladen', 'every file is accounted for');
    assert(begun.length <= 15, 'and not asked without end: '+begun.length);
    // The file whose own finishing is refused is not being finished any more: it does not excuse itself.
    reset(); rules = {noFinish:true};
    await photos(); await quick();
    await choose([['allein.jpg','alone']]);
    await finished('nicht hochgeladen');
    same(await page.evaluate(() => window.__pauses), [1000, 3000, 10000, 30000], 'four tries more, as before');
  });

  // ── What starts to be dragged on the page is not hers to upload ──
  /** A picture let go on Photos; `from`: where on this page the drag began, or none for a picture of another page. */
  const dragged = from => page.evaluate(from => {
    const data = new DataTransfer();
    if (from) document.querySelector(from).dispatchEvent(new DragEvent('dragstart', {bubbles:true, dataTransfer:data}));
    data.items.add(new File(['a copy'], 'kopie.jpg', {type:'image/jpeg'})); // what a browser adds for a picture
    return ['dragover', 'drop'].map(type => {
      const event = new DragEvent(type, {bubbles:true, cancelable:true, dataTransfer:data});
      document.querySelector('.photos-content').dispatchEvent(event);
      return event.defaultPrevented;
    });
  }, from);
  await check('a picture of the page let go on it', async () => {
    reset(3);
    await photos();
    await page.locator('.photos-card img').first().waitFor();
    for (const from of ['.photos-card img', 'body']) {
      same(await dragged(from), [true, true], 'the browser stays in Lumen');
      await wait(400);
      same([begun.length, await line.count()], [0, 0], 'the copy of what began at '+from+' is not taken');
    }
    // A real drag carries the mark, too. This browser of the tests adds no file to a picture; a real one does.
    await page.evaluate(() => { window.__types = []; document.addEventListener('dragover', event => window.__types.push(event.dataTransfer.types.join()), true); });
    await page.locator('.photos-card img').first().dragTo(page.locator('.photos-section-title h2'));
    const types = await page.evaluate(() => window.__types.at(-1));
    assert(types?.split(',').includes('application/x-lumen-own'), 'a tile dragged with the mouse is marked: '+types);
    // A picture of another page began to be dragged elsewhere: taken as before, also after the refused ones.
    await dragged(null);
    await finished('1 hinzugefügt');
  });

  // ── Signing out ends it ────────────────────────────────────────────────────
  reset();
  await photos();
  slow = 500;
  await choose(many(30, 'ende'));
  await until(() => begun.length >= 2, 'it runs');
  await page.locator('.account-popover').locator('xpath=..').locator('summary').click();
  await page.getByRole('button', {name:'Abmelden', exact:true}).click();
  await wait(1500);
  const sent = begun.length;
  await wait(2000);
  same([begun.length, await line.count()], [sent, 0], 'nothing goes on after signing out');
  assert(!await leaving(), 'and nothing is open any more');

  assert(!wrong.length, wrong.join(' || '));
  assert(!errors.length, 'no browser errors: '+errors.join('; '));
  assert(!unknown.length, 'only the known write routes: '+unknown.join('; '));
  return {passed:true, errors};
}
