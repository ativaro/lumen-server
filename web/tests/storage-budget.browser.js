// The server's own disk has no budget until somebody sets one: used and free instead of a bar, and an empty field.
async (page, capture) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Private loopback only');
  page.setDefaultTimeout(6000);
  const assert = (ok, message) => { if (!ok) throw Error(message); };
  const GiB = 1024 ** 3, NO_BUDGET = 8388607 * GiB;
  const errors = [], saved = [];
  page.on('pageerror', error => errors.push(error.message));
  const target = (id, name, kind, budget, capacity) => ({id, name, kind, budget_bytes:budget, reserve_bytes:10*GiB,
    reserve_percent:10, encryption_enabled:false, files:3, devices:0, checked_at:null, held:false,
    capacity:{budget, dedicated:false, state:'ok', ...capacity}});
  const folder = target('archive', 'Fotoarchiv', 'filesystem', NO_BUDGET, {state:'unavailable'});
  const state = {targets:[
      folder,
      target('local-data', 'Eigene Platte', 'local', NO_BUDGET, {used:5*GiB, free:70*GiB, total:100*GiB, reserve:10*GiB}),
      target('cloud', 'Wolke', 's3', 100*GiB, {used:2*GiB, free:null, total:null, reserve:null})],
    classes:{data:'local-data', photos:'cloud'}, roots:[{id:'nas', name:'NAS'}], external_only:false};
  await page.route('**/api/**', route => {
    const request = route.request(), path = new URL(request.url()).pathname, method = request.method();
    let data = [];
    if (path === '/api/events/stream') return route.fulfill({contentType:'text/event-stream', body:': fixture\n\n'});
    if (path === '/api/me') data = {user:{id:'fixture', name:'Nina Muster', email:'nina@example.test', csrf:'fixture', admin:true}};
    if (path === '/api/status') data = {ready:true};
    if (path === '/api/sync-preferences') data = {enabled:false, revision:0, profile:{}};
    if (path === '/api/notifications') data = {items:[], next:null, unread:0};
    if (path === '/api/storage') data = state;
    if (path.startsWith('/api/storage/targets')) {
      data = {endpoint:'', bucket:'', prefix:'', region:'', root:''};
      if (method !== 'GET') { saved.push([path, request.postDataJSON()]); data = {id:'nas-1', ok:true}; }
    }
    return route.fulfill({json:data});
  });
  await page.addInitScript(() => location.protocol !== 'about:' && localStorage.setItem('lumen-language', 'de'));
  await page.setViewportSize({width:1440, height:1000});
  await page.goto(origin+'/?app=settings');
  await page.getByRole('button', {name:'Verwaltung', exact:true}).click();
  await page.locator('[data-section=storage]:visible').click();
  const card = name => page.locator('.storage-card').filter({hasText:name});
  const own = card('Eigene Platte');
  await own.waitFor();
  const folders = page.locator('.storage-folders');
  await folders.getByText('Fotoarchiv', {exact:true}).waitFor();
  folder.capacity.state = 'ok';
  await card('Fotoarchiv').getByRole('button', {name:'Verbindung prüfen'}).click();
  await card('Fotoarchiv').getByText('Speicher bereit').waitFor();
  assert(!await folders.count(), 'the notice disappears after remounting the folder');
  saved.length = 0;
  const said = await own.locator('.storage-card-usage').innerText();
  assert(said.includes('Belegt') && said.includes('5.0 GiB') && said.includes('Frei') && said.includes('70.0 GiB'), 'used and free: '+said);
  assert(!said.includes('Budget') && await own.locator('meter').count() === 0, 'no bar against a budget nobody set: '+said);
  assert(await card('Wolke').locator('meter').count() === 1, 'a set budget keeps its bar');
  await page.screenshot({path:'output/playwright/storage-budget-cards.png'});

  await own.getByRole('button', {name:'Bearbeiten: Eigene Platte'}).click();
  const editor = page.getByRole('dialog');
  assert(await editor.locator('[name=budget]').inputValue() === '', 'no budget is an empty field');
  await editor.getByText('Leer heißt kein Budget').waitFor();
  await page.screenshot({path:'output/playwright/storage-budget-editor.png'});
  await editor.getByRole('button', {name:'Speichern', exact:true}).click();
  await editor.waitFor({state:'hidden'});
  assert(saved[0][1].budget_bytes === NO_BUDGET, 'saved without a budget: '+JSON.stringify(saved[0]));
  await card('Wolke').getByRole('button', {name:'Bearbeiten: Wolke'}).click();
  assert(await editor.locator('[name=budget]').inputValue() === '100', 'a set budget stands in the field');
  // Nobody measures free space on S3: nothing limits it there, and it may cost money.
  const unbounded = 'Leer heißt kein Budget: Lumen begrenzt die Belegung dort dann nicht.';
  const hint = await editor.innerText();
  assert(hint.includes(unbounded) && !hint.includes('freie Platz'), 'what an empty field means on S3: '+hint);
  await editor.locator('[name=budget]').fill('');
  await editor.getByRole('button', {name:'Speichern', exact:true}).click();
  await editor.waitFor({state:'hidden'});
  assert(saved[1][1].budget_bytes === NO_BUDGET, 'emptied: '+JSON.stringify(saved[1]));

  // A new folder starts without one.
  saved.length = 0;
  await page.getByRole('button', {name:'Speicher hinzufügen'}).click();
  const wizard = page.getByRole('dialog');
  await wizard.getByRole('button', {name:'Weiter'}).click();
  await wizard.locator('[name=name]').fill('Familien-NAS');
  await wizard.locator('[name=root]').selectOption('nas');
  await wizard.getByRole('button', {name:'Weiter'}).click();
  assert(await wizard.locator('input[type=number]').inputValue() === '', 'no budget proposed for a folder');
  await wizard.getByRole('button', {name:'Weiter'}).click();
  await wizard.getByText('Kein Budget', {exact:true}).waitFor();
  await wizard.getByRole('button', {name:'Prüfen und hinzufügen'}).click();
  await wizard.getByText('Der Speicher wurde geprüft und hinzugefügt.').waitFor();
  const limits = saved.find(([path]) => path.endsWith('/limits'));
  assert(limits[1].budget_bytes === NO_BUDGET, 'added without a budget: '+JSON.stringify(limits));
  await wizard.getByRole('button', {name:'Zur Speicherübersicht'}).click();
  await page.getByRole('button', {name:'Speicher hinzufügen'}).click();
  await wizard.getByRole('button', {name:/Cloud \/ S3/}).click();
  await wizard.getByRole('button', {name:'Weiter'}).click();
  await wizard.locator('[name=name]').fill('Archiv');
  const address = wizard.locator('input[name=endpoint]');
  await address.fill('http://nas:9000');
  const warning = wizard.getByText(/HTTP-Verbindung zum Speicher ist ungeschützt/);
  await warning.waitFor();
  assert(!await wizard.getByText('Manuell vorbereiten').count(), 'folder setup is unrelated to S3');
  for (const theme of ['graphite', 'atelier']) for (const width of [1440, 375]) {
    await page.setViewportSize({width, height:920});
    await page.evaluate(t => { document.documentElement.dataset.theme = t; }, theme);
    await warning.scrollIntoViewIfNeeded();
    assert(await wizard.evaluate(d => d.scrollWidth <= d.clientWidth && d.getBoundingClientRect().right <= innerWidth),
      'clipped address form at '+width);
    if (capture) await capture('s3-address-'+theme+'-'+width);
  }
  await address.fill('https://s3.example.test');
  await warning.waitFor({state:'hidden'});
  await wizard.locator('[name=bucket]').fill('archiv');
  await wizard.locator('[name=access_key]').fill('fixture-access');
  await wizard.locator('[name=secret_key]').fill('fixture-secret');
  await wizard.getByRole('button', {name:'Weiter'}).click();
  const proposed = await wizard.innerText();
  assert(await wizard.locator('input[type=number]').inputValue() === '100' && proposed.includes(unbounded)
    && !proposed.includes('freie Platz'), 'S3 proposes a budget and says what leaving it empty means: '+proposed);
  await wizard.getByRole('button', {name:'Weiter'}).click();
  await wizard.getByRole('button', {name:'Prüfen und hinzufügen'}).click();
  await wizard.getByText('Der Speicher wurde geprüft und hinzugefügt.').waitFor();
  assert(saved.some(([path,body]) => path === '/api/storage/targets' && body.endpoint === 'https://s3.example.test'),
    'the typed endpoint reaches the storage API');
  assert(!errors.length, 'no browser errors: '+errors.join('; '));
  return {passed:true};
}
