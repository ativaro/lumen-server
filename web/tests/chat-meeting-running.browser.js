async (page, screenshot) => {
  // A set meeting whose time has come is the chat's running one (rust: `chat_meetings::running`): while its time lasts,
  // or while somebody is in it, only „Beitreten“ is offered and no „Besprechung starten“ beside it; before and after
  // „starten“ stands there again. The page turns by itself when the time is over.
  // Mocked API, no server; German and English, 1440 and 390 px.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  const check = (value, message) => { if (!value) throw Error(message); };
  const anna = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic' };
  const ben = { id: '40000000-0000-4000-8000-000000000002', name: 'Ben' };
  const names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const members = [anna, ben].map(row => ({ id: row.id, since: 0, read: 1, delivered: 1 }));
  const room = '60000000-0000-4000-8000-000000000001', id = '72000000-0000-4000-8000-000000000001';
  const last = { id: '70000000-0000-4000-8000-000000000001', seq: 1, sender: ben.id, text: 'Bis gleich', note: null, about: null, created: new Date().toISOString() };
  const chat = { id: room, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, unread: 0, members, last };
  // Begins in so many seconds and lasts half an hour, as the server counts it; `on` is the server's word.
  let language = 'de', begins = 0, on = false;
  const meeting = () => {
    const starts = new Date(Date.now() + begins * 1000).toISOString();
    return { id, chat: room, title: 'Bauplan', starts, created: starts, by: ben.id, host: false, key: 'k', script: false, begins_in: begins, ends_in: begins + 1800, on };
  };
  await page.route('**/api/**', route => {
    const request = route.request(), path = new URL(request.url()).pathname.slice(4), method = request.method(), send = json => route.fulfill({ json });
    if (path === '/me') return send({ user: anna, can_create: true });
    if (path === '/chats' && method === 'GET') return send({ chats: [chat], names });
    if (path === '/chats/' + room && method === 'GET') return send({ ...chat, admin: false, messages: [last], marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: [] });
    if (path.endsWith('/read') && method === 'POST') return send({ id: 'ok' });
    if (path === '/meetings') return send({ on: true, hears: false, meetings: [meeting()] });
    if (path === '/status') return send({ ready: true });
    if (path === '/health') return send({ worker: true });
    if (path === '/sync-preferences') return send({ profile: { language, appearance: 'graphite' }, enabled: false, revision: 0 });
    if (path === '/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/notifications/feed', '/code-library', '/conversations', '/project-collections'].includes(path)) return send({ items: [], next: null });
    return send([]);
  });
  const words = { de: { start: 'Besprechung starten', join: 'Beitreten', running: 'Besprechung läuft' }, en: { start: 'Start meeting', join: 'Join', running: 'Meeting in progress' } };
  for (const [lang, width] of [['de', 1440], ['en', 1440], ['de', 390], ['en', 390]]) {
    const name = `${lang}-${width}`, say = words[lang], phone = width < 500;
    language = lang;
    await page.setViewportSize({ width, height: phone ? 800 : 900 });
    const start = page.locator('.ch-head').getByRole('button', { name: say.start, exact: true });
    const join = page.locator('.ch-meeting').getByRole('button', { name: say.join, exact: true });
    const open = async (seconds, inside) => {
      begins = seconds; on = inside;
      await page.goto(origin + '/__start');
      await page.evaluate(async lang => { localStorage.setItem('lumen-language', lang); localStorage.setItem('lumen-appearance', 'graphite'); await Promise.all((await indexedDB.databases()).map(kept => new Promise(done => { const gone = indexedDB.deleteDatabase(kept.name); gone.onsuccess = gone.onerror = done; }))); }, lang);
      await page.goto(origin + '/?app=chat&chat=' + room);
      await join.waitFor({ timeout: 10000 });
    };
    for (const [seconds, inside, running, what] of [[3600, false, false, 'geplant'], [-300, true, true, 'begonnen'], [-2700, false, false, 'vorbei'], [-2700, true, true, 'ueberzogen']]) {
      await open(seconds, inside);
      check(await start.count() === (running ? 0 : 1), `${name} ${what}: „Besprechung starten“ ${running ? 'stands beside it' : 'is missing'}`);
      check((await join.getAttribute('class')) === (running ? 'primary' : 'secondary'), `${name} ${what}: „Beitreten“ is ${await join.getAttribute('class')}`);
      // The list says it too.
      if (!phone) check(await page.locator('.ch-rows').getByText(say.running).count() === (running ? 1 : 0), `${name} ${what}: the list`);
      check(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), `${name} ${what}: wider than the screen`);
      await screenshot?.(name + '-' + what);
    }
    // Its time ends while the page is open, and nobody is there.
    await open(-1797, true);
    check(!await start.count(), name + ': offered before the time is over');
    begins = -1800; on = false;
    await start.waitFor({ timeout: 8000 });
  }
}
