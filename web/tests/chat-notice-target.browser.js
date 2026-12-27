async page => {
  // The Mitteilung about new messages of a chat (`origin.new`, `message=new`) opens it at „Neu ab hier“, also where the
  // chat is open already and she stands at its end; no message is looked for by that word. What this device remembers of
  // the chat does not show first: no frame stands anywhere else on the way to the line; where the read fails it shows
  // after all. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  const check = (value, message) => { if (!value) throw Error(message); };
  const anna = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic' };
  const ben = { id: '40000000-0000-4000-8000-000000000002', name: 'Ben' };
  const names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const chat = '60000000-0000-4000-8000-000000000001';
  const at = seq => new Date(Date.now() - (90 - seq) * 60000).toISOString();
  const messages = Array.from({ length: 60 }, (_, index) => ({ id: '70000000-0000-4000-8000-0000000000' + String(index + 1).padStart(2, '0'),
    seq: index + 1, sender: ben.id, text: 'Nachricht ' + (index + 1), note: null, about: null, created: at(index + 1) }));
  const room = { id: chat, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, unread: 40, last: messages.at(-1),
    members: [{ id: anna.id, since: 0, read: 20, delivered: 20 }, { id: ben.id, since: 0, read: 60, delivered: 60 }] };
  const notice = { id: 7, title: 'Neue Nachricht in „Gartenhaus“', body: 'Von Ben', created: at(60), kind: 'message',
    origin: { kind: 'chat', id: chat, item_ref: '60', item_id: messages.at(-1).id, new: true }, read: false, archived: false,
    resolved: false, snoozed_until: null, state_revision: 1, attention: true, proactive: false };
  const sought = [];
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  await page.route('**/api/**', route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname.slice(4), method = request.method(), send = json => route.fulfill({ json });
    if (path === '/me') return send({ user: anna, can_create: true });
    if (path === '/chats' && method === 'GET') return send({ chats: [room], names });
    if (path === '/chats/' + chat && method === 'GET') {
      if (url.searchParams.has('around')) sought.push(url.search);
      return send({ ...room, admin: false, messages: url.searchParams.has('after') ? [] : messages, marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: [] });
    }
    if (path.endsWith('/read') && method === 'POST') return send({ id: chat });
    if (path === '/notifications/feed') return send({ items: [notice], next: null });
    if (path === '/meetings') return send({ on: false, meetings: [] });
    if (path === '/status') return send({ ready: true });
    if (path === '/health') return send({ worker: true });
    if (path === '/sync-preferences') return send({ profile: { language: 'de', appearance: 'graphite' }, enabled: false, revision: 0 });
    if (path === '/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/code-library', '/conversations', '/project-collections'].includes(path)) return send({ items: [], next: null });
    return send([]);
  });
  const stream = page.locator('.ch-stream'), line = page.locator('.ch-new');
  const atLine = () => page.waitForFunction(() => {
    const mark = document.querySelector('.ch-new'), list = document.querySelector('.ch-stream');
    return mark && list && Math.abs(mark.getBoundingClientRect().top - list.getBoundingClientRect().top) < 40;
  }, null, { timeout: 8000 });
  for (const width of [1440, 375]) {
    await page.setViewportSize({ width, height: width < 500 ? 780 : 900 });
    // The browser's Mitteilung opens the address of `push_background::page`.
    await page.goto(origin + '/?app=chat&chat=' + chat + '&message=new');
    await line.waitFor({ timeout: 10000 });
    await atLine().catch(() => { throw Error(width + ': not at „Neu ab hier“'); });
    // The chat is open and she stands at its end: the same Mitteilung again leads back to the line.
    await stream.evaluate(element => { element.scrollTop = element.scrollHeight; });
    await page.evaluate(id => dispatchEvent(new CustomEvent('lumen-open', { detail: { page: 'chat', jump: { kind: 'chat', id, task: 'new' } } })), chat);
    await atLine().catch(() => { throw Error(width + ': an open chat stays where it was'); });
    // The one in the app.
    await page.goto(origin + '/?app=notifications');
    await page.getByRole('button', { name: 'Öffnen', exact: true }).first().click();
    await atLine().catch(() => { throw Error(width + ': the Mitteilung in the app does not lead to the line'); });
    check(!sought.length, width + ': sought a message: ' + sought);
    check(!await page.getByText('Nachricht nicht mehr da').count(), width + ': says a message is gone');
  }

  // With a remembered copy and an answer that takes a while: every frame on the way is recorded.
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const other = '60000000-0000-4000-8000-000000000002';
  const many = Array.from({ length: 80 }, (_, index) => ({ id: '70000000-0000-4000-8000-0000000001' + String(index + 1).padStart(2, '0'),
    seq: index + 1, sender: ben.id, text: 'Zeile ' + (index + 1) + ' .', note: null, about: null, created: at(index + 1) }));
  let total, read, broken;
  const head = (id, name) => ({ id, kind: 'group', name, icon: 'house', muted: false, members: [{ id: anna.id, since: 0, read, delivered: read }, { id: ben.id, since: 0, read: total, delivered: total }] });
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname.slice(4), method = request.method(), send = json => route.fulfill({ json });
    const more = { admin: false, marks: [], reactions: [], links: [], names, pins: [], runs: [] };
    if (path === '/me') return send({ user: anna, can_create: true });
    if (path === '/chats' && method === 'GET') return send({ names, chats: [{ ...head(chat, 'Gartenhaus'), unread: total - read, last: many[total - 1] }, { ...head(other, 'Keller'), unread: 0, last: { ...many[0], text: 'Keller' } }] });
    if (path === '/chats/' + other) return send({ ...head(other, 'Keller'), ...more, messages: [{ ...many[0], text: 'Keller' }], older: false, more: false });
    if (path === '/chats/' + chat && method === 'GET') {
      if (broken) return route.abort('connectionrefused');
      await new Promise(done => setTimeout(done, 400));
      const after = url.searchParams.get('after'), shown = many.slice(0, total);
      return send({ ...head(chat, 'Gartenhaus'), ...more, messages: after ? shown.filter(row => row.seq > Number(after)) : shown.slice(-50), older: true, more: false, changed: [] });
    }
    if (path === '/chats/' + chat + '/read') { read = Math.max(read, request.postDataJSON().seq); return send({ id: chat }); }
    if (path === '/meetings') return send({ on: false, meetings: [] });
    if (path === '/status') return send({ ready: true });
    if (path === '/health') return send({ worker: true });
    if (path === '/sync-preferences') return send({ profile: { language: 'de', appearance: 'graphite' }, enabled: false, revision: 0 });
    if (path === '/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/notifications/feed', '/code-library', '/conversations', '/project-collections'].includes(path)) return send({ items: [], next: null });
    return send([]);
  });
  // What stands in the history: nothing, the line at its top, or else the first message one can see there.
  const record = () => page.evaluate(() => {
    const now = () => {
      const list = document.querySelector('.ch-stream'), rows = [...list?.querySelectorAll('article') ?? []];
      if (!rows.length || !list.clientHeight) return 'leer';
      const box = list.getBoundingClientRect(), mark = list.querySelector('.ch-new');
      if (mark && Math.abs(mark.getBoundingClientRect().top - box.top) < 40) return 'Linie';
      return rows.find(row => row.getBoundingClientRect().bottom > box.top + 8)?.textContent.match(/Zeile \d+|Keller/)?.[0] ?? '?';
    };
    window.seen = [now()];
    const frame = () => { const state = now(); if (window.seen.at(-1) !== state) window.seen.push(state); window.watching = requestAnimationFrame(frame); };
    frame();
  });
  const recorded = () => page.evaluate(() => { cancelAnimationFrame(window.watching); return window.seen; });
  const tell = () => page.evaluate(id => dispatchEvent(new CustomEvent('lumen-open', { detail: { page: 'chat', jump: { kind: 'chat', id, task: 'new' } } })), chat);
  const choose = async (name, width) => {
    if (width < 500) await page.locator('.ch-head .ch-back').click();
    await page.locator('.ch-rows button', { hasText: name }).click();
  };
  const bottom = () => page.waitForFunction(() => { const list = document.querySelector('.ch-stream'); return list?.querySelector('article') && list.scrollHeight - list.scrollTop - list.clientHeight < 2; });
  const wrong = [];
  for (const width of [1440, 375]) {
    total = 40; read = 40; broken = false;
    await page.setViewportSize({ width, height: width < 500 ? 780 : 900 });
    await page.goto(origin + '/__start');
    await page.evaluate(async () => { await Promise.all((await indexedDB.databases()).map(kept => new Promise(done => { const gone = indexedDB.deleteDatabase(kept.name); gone.onsuccess = gone.onerror = done; }))); });
    await page.goto(origin + '/?app=chat&chat=' + chat);
    await bottom(); await page.waitForTimeout(600);
    const way = async (label, start) => {
      await record(); await tell(); await atLine().catch(() => { wrong.push(width + ' ' + label + ': never at the line'); });
      await page.waitForTimeout(200);
      const states = await recorded(), between = states.filter(state => state !== start && state !== 'leer' && state !== 'Linie');
      if (between.length || states.at(-1) !== 'Linie') wrong.push(width + ' ' + label + ': ' + states.join(' > '));
    };
    // Open already, and she reads in the middle of it.
    total = 60;
    await page.evaluate(() => { const list = document.querySelector('.ch-stream'), row = [...list.querySelectorAll('article')].find(row => row.textContent.includes('Zeile 11 .')); list.scrollTop += row.getBoundingClientRect().top - list.getBoundingClientRect().top; });
    await page.waitForTimeout(200);
    await way('open', 'Zeile 11');
    // Another chat is open, this one is remembered up to 60.
    await page.waitForTimeout(600);
    await choose('Keller', width); await page.getByRole('log').getByText('Keller').waitFor(); await page.waitForTimeout(600);
    total = 80; read = 60;
    await way('other', 'Keller');
    // Without an answer the copy of this device shows after all.
    await choose('Keller', width); await page.getByRole('log').getByText('Keller').waitFor();
    broken = true;
    await tell();
    await page.getByRole('log').getByText('Zeile 80 .', { exact: true }).waitFor({ timeout: 8000 }).catch(() => { wrong.push(width + ' broken: the copy does not show'); });
  }
  check(!wrong.length, wrong.join(' || '));
}
