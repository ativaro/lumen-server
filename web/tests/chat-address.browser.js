async page => {
  // „Zurück“ on a phone leads from a chat to the chat list first, and a reload opens the same chat; on a PC „Zurück“
  // stays as it was. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const id = n => '70000000-0000-4000-8000-' + String(n).padStart(12, '0');
  const anna = { id: id(1), name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic', admin: false };
  const ben = id(2), names = { [anna.id]: 'Anna', [ben]: 'Ben' }, errors = [];
  const members = [anna.id, ben].map(member => ({ id: member, since: 0, read: 3, delivered: 3 }));
  const say = (n, seq, text, more) => ({ id: id(n * 100 + seq), seq, sender: ben, text, note: null, about: null, created: new Date().toISOString(), ...more });
  const chat = (n, name) => ({ id: id(n * 10), kind: 'group', name, icon: 'house', muted: false, unread: 0, members, messages: [say(n, 1, 'Erste in ' + name), say(n, 2, 'Zweite in ' + name), say(n, 3, 'Antwort im Faden', { thread: 1 })] });
  const chats = [chat(1, 'Umzug'), chat(2, 'Garten')];
  page.on('pageerror', error => errors.push(error.message));
  // The empty page before Chat, where „Zurück“ leads out.
  await page.route(origin + '/__start', route => route.fulfill({ contentType: 'text/html', body: '<link rel="icon" href="data:,">' }));
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url()), path = url.pathname, send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats') return send({ chats: chats.map(({ messages, ...row }) => ({ ...row, last: messages.at(-1) })), names });
    const one = chats.find(row => path === '/api/chats/' + row.id);
    if (one) return send({ ...one, admin: false, marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: [], changed: [],
      messages: url.searchParams.get('after') ? [] : one.messages, threads: [{ thread: 1, count: 1, first: one.messages[0] }] });
    if (path.endsWith('/read')) return send({});
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections', '/api/chats/things'].includes(path)) return send({ items: [], next: null });
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions', '/api/acts', '/api/calendar/overview'].includes(path)) return send([]);
    return send({});
  });
  const list = page.locator('.ch-list'), stream = page.locator('.ch-stream'), title = () => page.locator('.ch-head h2').textContent();
  const rest = () => page.waitForTimeout(700);
  const at = () => new URL(page.url()).searchParams;
  const back = async () => { await page.goBack(); await rest(); };
  const pick = async name => { await list.locator('.ch-rows button', { hasText: name }).click(); await stream.waitFor(); await rest(); };
  const onList = async () => await list.isVisible() && !await stream.isVisible() && at().get('app') === 'chat' && !at().get('chat');
  const left = () => !page.url().includes('app=chat');
  const start = async (query = '') => { await page.goto(origin + '/__start').catch(() => {}); await page.goto(origin + '/?app=chat' + query); await page.locator('.ch-page').waitFor(); await page.waitForTimeout(1500); };

  const failed = [], done = {};
  const point = async (name, size, work) => {
    try { await page.setViewportSize(size); await work(); done[name] = 'ok'; }
    catch (error) { failed.push(name + ': ' + String(error.message).split('\n')[0]); }
  };
  const pc = { width: 1440, height: 900 }, phone = { width: 390, height: 844 };

  await point('Zurück führt zur Liste, dann hinaus', phone, async () => {
    await start(); await pick('Umzug');
    await back(); assert(await onList(), 'Zurück führt nicht zur Liste: ' + page.url());
    await pick('Garten'); assert(await title() === 'Garten', 'falscher Chat');
    await back(); assert(await onList(), 'nach dem zweiten Chat nicht die Liste: ' + page.url());
    await back(); assert(left(), 'Zurück von der Liste führt nicht hinaus: ' + page.url());
  });
  await point('Knopf zur Liste, danach hinaus', phone, async () => {
    await start(); await pick('Umzug');
    await page.getByRole('button', { name: 'Zurück zur Chatliste', exact: true }).click(); await rest();
    assert(await onList(), 'der Knopf führt nicht zur Liste: ' + page.url());
    await back(); assert(left(), 'nach dem Knopf steckt Zurück noch in Chat: ' + page.url());
  });
  await point('Neuladen öffnet denselben Chat', phone, async () => {
    await start(); await pick('Garten');
    await page.reload(); await stream.waitFor({ timeout: 8000 }); await rest();
    assert(await title() === 'Garten', 'nach dem Neuladen nicht derselbe Chat');
    await back(); assert(await onList(), 'nach dem Neuladen führt Zurück nicht zur Liste: ' + page.url());
    await back(); assert(left(), 'nach dem Neuladen bleibt Zurück hängen: ' + page.url());
  });
  await point('Von außen in einen Chat', phone, async () => {
    await start('&chat=' + chats[0].id); await stream.waitFor();
    await back(); assert(await onList(), 'Zurück führt nicht zur Liste: ' + page.url());
    await back(); assert(left(), 'dann nicht hinaus: ' + page.url());
  });
  await point('Faden, Chat, Liste', phone, async () => {
    await start(); await pick('Umzug');
    await page.locator('.ch-thread').click(); await page.getByRole('heading', { name: 'Faden' }).waitFor(); await rest();
    await back(); assert(await title() === 'Umzug', 'Zurück aus dem Faden führt nicht in den Chat');
    await back(); assert(await onList(), 'dann nicht zur Liste: ' + page.url());
  });
  await point('Mitteilung über der Liste', phone, async () => {
    const show = () => page.evaluate(id => window.dispatchEvent(new CustomEvent('lumen-open', { detail: { page: 'chat', jump: { kind: 'chat', id } } })), chats[0].id);
    await start(); await show(); await stream.waitFor(); await rest();
    await back(); assert(await onList(), 'Zurück führt nicht zur Liste: ' + page.url());
    await back(); assert(left(), 'ein leerer Schritt nach der Mitteilung: ' + page.url());
  });
  await point('PC: Neuladen ja, kein neuer Schritt', pc, async () => {
    await start();
    const steps = await page.evaluate(() => history.length);
    await pick('Umzug'); await pick('Garten');
    assert(await page.evaluate(() => history.length) === steps, 'am PC entsteht ein Schritt je Chat');
    await page.reload(); await stream.waitFor({ timeout: 8000 }); await rest();
    assert(await title() === 'Garten', 'nach dem Neuladen nicht derselbe Chat');
    await back(); assert(left(), 'am PC führt Zurück nicht mehr hinaus: ' + page.url());
  });
  await point('PC: Faden offen, anderer Chat', pc, async () => {
    await start(); await pick('Umzug');
    await page.locator('.ch-thread').click(); await page.getByRole('heading', { name: 'Faden' }).waitFor(); await rest();
    await pick('Garten');
    assert(await title() === 'Garten' && at().get('chat') === chats[1].id, 'die Adresse nennt nicht den gezeigten Chat: ' + page.url());
  });
  assert(!errors.length, 'page errors: ' + errors);
  assert(!failed.length, 'ROT ' + failed.length + ': ' + failed.join(' || '));
  return Object.keys(done).join(', ');
}
