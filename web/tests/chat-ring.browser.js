async page => {
  // A call rings with two answers, „Annehmen“ and „Ablehnen“ (the ringing ends and who calls is told): German and
  // English, 1280 and 375 px, in front of another open chat. Going in by „Annehmen“ is in chat-call.
  // Mocked API, no server.
  const origin = new URL(page.url()).origin;
  const theme = process.env.THEME || 'graphite';
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [], later = [], other = [];
  const person = (id, name) => ({ id: '40000000-0000-4000-8000-00000000000' + id, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + id, admin: false });
  const anna = person(1, 'Anna'), mira = person(2, 'Mira');
  const moving = '60000000-0000-4000-8000-000000000001', canteen = '60000000-0000-4000-8000-000000000002', call = '80000000-0000-4000-8000-000000000001';
  const names = { [anna.id]: 'Anna', [mira.id]: 'Mira' };
  const members = [anna, mira].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0 }));
  const chats = [
    { id: moving, kind: 'direct', name: '', icon: '', muted: false, unread: 0, members, last: null },
    { id: canteen, kind: 'group', name: 'Kantine', icon: 'house', muted: false, unread: 0, members, last: null },
  ];
  let ringing = true;
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(theme => { try { localStorage.setItem('lumen-language', sessionStorage.getItem('test-language') || 'de'); if (theme) localStorage.setItem('lumen-appearance', theme); } catch {} }, theme);
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats, names });
    const room = chats.find(chat => path === '/api/chats/' + chat.id);
    if (room && method === 'GET') return send({ ...room, admin: false, messages: [], marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: [] });
    if (path === '/api/meetings') return send({ on: true, meetings: [{ id: call, chat: moving, title: '', starts: null, created: new Date().toISOString(), by: mira.id, host: false, key: 'k', script: true,
      ring: ringing ? { seconds: 45, from: 'Mira', quiet: false } : null }] });
    if (path === '/api/meetings/' + call + '/later' && method === 'POST') { later.push(request.postDataJSON()); ringing = false; return send({}); }
    if (path === '/api/notifications/feed') {
      const notice = { id: 1, title: 'Mira ruft an', body: '', source_key: 'meeting:' + call, created: new Date().toISOString(), kind: 'message',
        origin: { kind: 'chat', id: moving, meeting: call }, read: false, archived: false, resolved: false, snoozed_until: null, state_revision: 1 };
      return send({ items: [notice, { ...notice, id: 2, title: 'Verpasster Anruf von Ben' },
        { ...notice, id: 3, title: 'Ben ruft an', kind: 'reminder', source_key: null, origin: null },
        { ...notice, id: 4, title: 'Verpasste Besprechung von Kim' }], next: null });
    }
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (path === '/api/calendar/overview') return send([]);
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions', '/api/acts'].includes(path)) return send([]);
    // That the answer was in view is told; it reads no message.
    if (method !== 'GET' && !(path.endsWith('/read') && request.postDataJSON().shown)) other.push(method + ' ' + path);
    return send({});
  });
  const wide = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const words = { de: { accept: 'Annehmen', decline: 'Ablehnen' }, en: { accept: 'Accept', decline: 'Decline' } };
  const results = {};
  for (const language of ['de', 'en']) {
    const w = words[language];
    await page.evaluate(value => sessionStorage.setItem('test-language', value), language);
    for (const [label, size] of [['1280', { width: 1280, height: 860 }], ['375', { width: 375, height: 780 }]]) {
      const one = results[language + '-' + label] = {};
      await page.setViewportSize(size);
      const ring = page.getByRole('alertdialog');
      const open = async () => {
        ringing = true; later.length = 0;
        // Another chat is open when it rings (on a phone, its list).
        await page.goto(origin + '/?app=chat' + (size.width > 760 ? '&chat=' + canteen : ''));
        await ring.waitFor({ timeout: 15000 });
      };
      await open();
      // Two answers, both inside the card and the page.
      const buttons = await ring.getByRole('button').allInnerTexts();
      assert(JSON.stringify(buttons) === JSON.stringify([w.accept, w.decline]), 'two answers: ' + JSON.stringify(buttons));
      const fit = await page.evaluate(() => {
        const box = document.querySelector('.ring').getBoundingClientRect();
        return [...document.querySelectorAll('.ring button')].map(b => { const r = b.getBoundingClientRect(); return { text: b.textContent, inside: r.left >= box.left - 1 && r.right <= box.right + 1 && r.bottom <= box.bottom + 1, cut: b.scrollWidth - b.clientWidth, height: Math.round(r.height) }; });
      });
      one.fit = fit.map(b => b.text + ' ' + b.height).join(' · ');
      assert(fit.every(b => b.inside && b.cut <= 0) && await wide() <= 0, 'the answers fit: ' + JSON.stringify(fit));
      if (size.width < 600) assert(fit.every(b => b.height >= 40), 'a finger can hit them: ' + JSON.stringify(fit));
      await page.locator('.ch-page').waitFor();
      await page.waitForTimeout(400);
      if (process.env.BILDER) await page.screenshot({ path: process.env.BILDER + '/' + theme + '-klingeln-' + language + '-' + label + '.png' });

      // „Ablehnen“: the ringing ends and who calls is told.
      await ring.getByRole('button', { name: w.decline, exact: true }).click();
      await ring.waitFor({ state: 'detached' });
      await page.waitForTimeout(300);
      assert(later.length === 1 && later[0].declined === true, 'a no: ' + JSON.stringify(later));
    }
  }
  // English list: the call names come from Lumen, the reminder in the same words is hers.
  await page.goto(origin + '/?app=notifications');
  const titles = page.locator('.notification-card h2');
  await titles.nth(3).waitFor();
  const shown = await titles.allTextContents();
  for (const title of ['Mira is calling', 'Missed call from Ben', 'Ben ruft an', 'Missed meeting from Kim']) assert(shown.includes(title), 'Notice titles: ' + shown);
  assert(!other.length, 'no other write: ' + other);
  assert(!errors.length, 'page errors: ' + errors);
  return results;
}
