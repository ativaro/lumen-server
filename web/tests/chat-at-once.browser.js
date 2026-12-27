async page => {
  // Chat & Meet at the start of a visit on a device that has its copy: the list and a chat of it stand before the
  // server has answered for the list, and its answer then replaces them. „Was braucht mich?“ waits for that answer, so
  // that no card of the copy goes again and moves the list; without a connection it stands from the copy. A name only the
  // copy knows goes with the answer. The page's idle work (which also reads the copy, when it gets to it) is held back,
  // so that it is the Chat app that reads it; in the last visit it runs, in another app. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [];
  const person = (id, name) => ({ id: '40000000-0000-4000-8000-00000000000' + id, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + id, admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben');
  const chat = '60000000-0000-4000-8000-000000000001', names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const head = { id: chat, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, members: [anna, ben].map(row => ({ id: row.id, since: 0, read: 1, delivered: 1 })) };
  const message = { id: '70000000-0000-4000-8000-000000000001', seq: 1, sender: ben.id, text: 'Zement kommt Freitag', note: null, about: null, created: new Date().toISOString() };
  const direct = { ...head, id: '60000000-0000-4000-8000-000000000002', kind: 'direct', name: '', icon: null, members: [anna, ben].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0 })) };
  // What the server has: the group's name, the unread of the direct chat, and whether Ben's account is still on.
  let name, unread, known, hold, release, offline = false;
  const serve = now => ({ name, unread, known } = { name: head.name, unread: 2, known: names, ...now });
  const silent = () => { hold = new Promise(done => { release = done; }); };
  serve();
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => {
    localStorage.setItem('lumen-language', 'de');
    if (!sessionStorage.getItem('test-idle')) window.requestIdleCallback = () => 0;
    if (sessionStorage.getItem('test-offline')) Object.defineProperty(navigator, 'onLine', { get: () => false, configurable: true });
  });
  await page.route('**/api/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname, send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (offline && path.startsWith('/api/chats')) return route.abort('internetdisconnected');
    if (path === '/api/chats' && request.method() === 'GET') { await hold; return send({ chats: [{ ...direct, unread, last: message }, { ...head, name, unread: 0, last: message }], names: known }); }
    const open = [head, direct].find(row => path === '/api/chats/' + row.id);
    if (open) { await hold; return send({ ...open, name: open === head ? name : '', admin: false, messages: [message], marks: [], reactions: [], links: [], names: known, pins: [], older: false, more: false, runs: [] }); }
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/acts', '/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions', '/api/calendar/overview'].includes(path)) return send([]);
    return send({});
  });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(origin + '/?app=chat&chat=' + chat);
  await page.locator('.ch-stream').getByText(message.text).waitFor({ timeout: 30000 });
  // The copy of the list and of the chat is written right after they are read.
  await page.waitForTimeout(1500);

  const rows = page.locator('.ch-rows button'), card = page.locator('.ch-foryou');
  const group = rows.filter({ hasText: 'Gartenhaus' }), top = async () => Math.round((await group.boundingBox()).y);
  await card.waitFor({ timeout: 10000 }).catch(() => { throw Error('the unread direct chat has no card'); });

  // Without a connection the card stands from the copy, with the names of the copy.
  offline = true;
  await page.evaluate(() => sessionStorage.setItem('test-offline', '1'));
  await page.goto(origin + '/?app=chat');
  assert(!await page.evaluate(() => navigator.onLine), 'the device calls itself offline');
  await card.waitFor({ timeout: 10000 }).catch(() => { throw Error('without a connection the card of the copy does not come'); });
  assert((await group.innerText()).includes('Ben'), 'without a connection the copy names Ben: ' + await group.innerText());
  offline = false;
  await page.evaluate(() => sessionStorage.removeItem('test-offline'));

  // The next visit: the server holds its answers. Meanwhile the direct chat was read elsewhere, Ben's account was
  // turned off and the group has another name.
  serve({ name: 'Gartenhaus neu', unread: 0, known: { [anna.id]: 'Anna' } });
  silent();
  await page.goto(origin + '/?app=chat');
  await group.waitFor({ timeout: 10000 }).catch(() => { throw Error('the list of the device does not stand while the server is silent'); });
  await page.waitForTimeout(500);
  const before = { card: await card.count(), top: await top(), text: await group.innerText() };
  assert(!before.text.includes('neu') && before.text.includes('Ben'), 'the server has not answered yet: ' + before.text);
  assert(!before.card, 'a card of the copy stands before the server has answered');
  await group.click();
  await page.locator('.ch-stream').getByText(message.text).waitFor({ timeout: 10000 }).catch(() => { throw Error('the chat of the device does not stand while the server is silent'); });
  release();
  await page.locator('.ch-rows button', { hasText: 'Gartenhaus neu' }).waitFor({ timeout: 10000 }).catch(() => { throw Error('the answer of the server does not replace the copy'); });
  assert(!await card.count() && await top() === before.top, 'the answer moves the list: ' + before.top + ' to ' + await top());
  assert((await group.innerText()).includes('Abgeschaltetes Konto'), 'the name of the copy stays: ' + await group.innerText());

  // The same after the idle work of the page has read the copy while another app was open.
  serve();
  await page.goto(origin + '/?app=chat');
  await card.waitFor({ timeout: 10000 });
  await page.waitForTimeout(1500);
  await page.evaluate(() => sessionStorage.setItem('test-idle', '1'));
  serve({ name: 'Gartenhaus neu', unread: 0, known: { [anna.id]: 'Anna' } });
  silent();
  await page.goto(origin + '/');
  await page.locator('.panorama-apps button', { hasText: 'Chat & Meet' }).waitFor({ timeout: 15000 });
  await page.waitForTimeout(3000);
  await page.locator('.panorama-apps button', { hasText: 'Chat & Meet' }).click();
  await group.waitFor({ timeout: 10000 });
  await page.waitForTimeout(500);
  assert(!await card.count(), 'from another app: a card of the copy stands before the server has answered');
  assert((await group.innerText()).includes('Ben'), 'from another app: the copy names Ben: ' + await group.innerText());
  release();
  await page.locator('.ch-rows button', { hasText: 'Gartenhaus neu' }).waitFor({ timeout: 10000 });
  assert(!await card.count() && (await group.innerText()).includes('Abgeschaltetes Konto'), 'from another app: the answer does not replace the copy: ' + await group.innerText());
  assert(!errors.length, errors.join(' | '));
  return { passed: true };
}
