async (page, screenshot) => {
  // An archived chat (rust: `/chats/{chat}/archive`) is not in the list but behind „Archiviert“ at its end, counts for no
  // badge and still opens; the switch in its info sends the person's own choice and takes it back. Mocked API, no
  // server; 1440 and 375 px, light and dark.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  const check = (value, message) => { if (!value) throw Error(message); };
  const anna = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic' };
  const ben = { id: '40000000-0000-4000-8000-000000000002', name: 'Ben' };
  const names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const members = [anna, ben].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0 }));
  const at = minutes => new Date(Date.now() - minutes * 60000).toISOString();
  const say = (seq, text) => ({ id: '70000000-0000-4000-8000-00000000000' + seq, seq, sender: ben.id, text, note: null, about: null, created: at(20 - seq) });
  const chat = (digit, name, more) => ({ id: '60000000-0000-4000-8000-00000000000' + digit, kind: 'group', name, icon: 'house', muted: false, unread: 1, last: say(digit, 'Zu ' + name), members, ...more });
  let rows, sent;
  await page.addInitScript(() => {
    localStorage.setItem('lumen-language', 'de');
    addEventListener('lumen-unread', event => { window.unreadSum = event.detail; });
  });
  await page.route('**/api/**', route => {
    const request = route.request(), path = new URL(request.url()).pathname.slice(4), method = request.method(), send = json => route.fulfill({ json });
    if (path === '/me') return send({ user: anna, can_create: true });
    if (path === '/chats' && method === 'GET') return send({ chats: rows, names });
    const room = rows.find(row => path === '/chats/' + row.id);
    if (room && method === 'GET') return send({ ...room, admin: false, messages: [room.last], marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: [] });
    const archive = path.match(/^\/chats\/([^/]+)\/archive$/);
    if (archive && method === 'POST') {
      sent.push(request.postDataJSON());
      rows = rows.map(row => row.id === archive[1] ? { ...row, ...request.postDataJSON() } : row);
      return send({ id: archive[1] });
    }
    if (path.endsWith('/read') && method === 'POST') return send({ id: 'ok' });
    if (path === '/meetings') return send({ on: false, meetings: [] });
    if (path === '/status') return send({ ready: true });
    if (path === '/health') return send({ worker: true });
    if (path === '/sync-preferences') return send({ profile: { language: 'de', appearance: 'graphite' }, enabled: false, revision: 0 });
    if (path === '/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/notifications/feed', '/code-library', '/conversations', '/project-collections'].includes(path)) return send({ items: [], next: null });
    return send([]);
  });
  const list = page.locator('.ch-list'), shelf = list.getByRole('button', { name: /Archiviert/ });
  const row = name => list.locator('.ch-rows button').filter({ hasText: name });
  for (const [theme, width] of [['graphite', 1440], ['atelier', 1440], ['graphite', 375], ['atelier', 375]]) {
    const name = `${theme}-${width}`;
    rows = [chat(1, 'Kantine'), chat(2, 'Altes Projekt', { archived: true, unread: 3 }), chat(3, 'Gartenhaus', { unread: 0 })];
    sent = [];
    await page.setViewportSize({ width, height: width < 500 ? 780 : 900 });
    await page.goto(origin + '/__start');
    await page.evaluate(async look => { localStorage.setItem('lumen-appearance', look); await Promise.all((await indexedDB.databases()).map(kept => new Promise(done => { const gone = indexedDB.deleteDatabase(kept.name); gone.onsuccess = gone.onerror = done; }))); }, theme);
    await page.goto(origin + '/?app=chat');
    await row('Kantine').waitFor({ timeout: 10000 });
    check(!await row('Altes Projekt').count(), name + ': an archived chat stands in the list');
    check(await shelf.getAttribute('aria-expanded') === 'false', name + ': the shelf is open by itself');
    check(await list.locator('.ch-rows button').last().textContent().then(text => text.includes('Archiviert') && text.includes('1')), name + ': „Archiviert“ is not at the end');
    await page.waitForFunction(() => window.unreadSum === 1, null, { timeout: 5000 });
    await screenshot?.(name + '-liste');
    await shelf.click();
    await row('Altes Projekt').click();
    // On a phone the open chat covers the list: asked of the element, not of what is shown.
    check(await page.locator('.ch-shelf').getAttribute('aria-expanded') === 'true', name + ': shut again after opening');
    // The info of the open chat: the switch beside „Stumm“, on a phone as on the desk.
    await page.locator('.ch-head .ch-who').click();
    const side = page.locator('.ch-side');
    await side.getByRole('button', { name: 'Aus dem Archiv holen' }).waitFor({ timeout: 5000 });
    await screenshot?.(name + '-info');
    await side.getByRole('button', { name: 'Aus dem Archiv holen' }).click();
    await side.getByRole('button', { name: 'Archivieren', exact: true }).waitFor({ timeout: 8000 });
    check(JSON.stringify(sent) === '[{"archived":false}]', name + ': sent ' + JSON.stringify(sent));
    await side.getByRole('button', { name: 'Archivieren', exact: true }).click();
    await side.getByRole('button', { name: 'Aus dem Archiv holen' }).waitFor({ timeout: 8000 });
    check(JSON.stringify(sent.at(-1)) === '{"archived":true}', name + ': sent ' + JSON.stringify(sent));
    check(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), name + ': wider than the screen');
    // A link to it opens it although it is not in the list.
    await page.goto(origin + '/?app=chat&chat=' + rows[1].id);
    await page.locator('.ch-head').getByText('Altes Projekt').first().waitFor({ timeout: 8000 });
  }
}
