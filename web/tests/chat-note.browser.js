async page => {
  // Writing a note together from a chat: the tick under the sentence, the card opens the Notes editor beside the chat
  // (on a phone as the whole page), what another person writes arrives around the cursor, names stand at the lines, and
  // the end is said with what was not saved. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [], posts = [], saves = [];
  let refusals = 0;
  const hung = [];
  const id = n => '70000000-0000-4000-8000-' + String(n).padStart(12, '0');
  const anna = { id: id(1), name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic', admin: false }, ben = id(2);
  const names = { [anna.id]: 'Anna', [ben]: 'Ben' };
  const members = [anna.id, ben].map(row => ({ id: row, since: 0, read: 0, delivered: 0 }));
  const chat = { id: id(3), kind: 'group', name: 'Familie', icon: 'house', muted: false, pinned: false, unread: 0, members };
  const note = id(5), title = 'Einkauf';
  const messages = [];
  // Her tags stand above the text and are never typed away.
  const tags = '---\ntags: [haus]\n---\n';
  const state = { body: tags + '- Milch\n- Brot\n- Salz', revision: 1, marks: [], here: ['Ben'], ended: false, hold: false, gateway: { live: 0, read: 0 } };
  const card = () => ({ message: messages[0].id, how: 'shared', kind: 'note', id: note, title, own: true, mine: true, readable: true, ...!state.ended && { write: true } });
  page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method(), send = json => route.fulfill({ json });
    const shown = () => ({ id: note, title, body: state.body, revision: state.revision, updated: new Date().toISOString(), marks: state.marks });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [{ ...chat, last: messages.at(-1) }], names });
    if (path === '/api/chats/people') return send({ people: [] });
    if (path === '/api/chats/things') return send({ items: [{ kind: 'note', id: note, title, own: true, mine: true }] });
    if (path === '/api/chats/' + chat.id) return send({ ...chat, admin: false, marks: [], reactions: [], links: messages.length ? [card()] : [], names, pins: [], older: false, more: false, runs: [], messages });
    if (path === `/api/chats/${chat.id}/messages` && method === 'POST') {
      posts.push(request.postDataJSON());
      messages.push({ id: id(11), seq: 1, sender: anna.id, text: request.postDataJSON().text, note: null, about: null, key: request.postDataJSON().key, created: new Date().toISOString() });
      return send({ seq: 1 });
    }
    const at = `/api/chats/${chat.id}/messages/${id(11)}/note/${note}`;
    if (path === at + '/live' && state.gateway.live) { state.gateway.live--; return route.fulfill({ status: 502, body: 'update' }); }
    if (path === at && method === 'GET' && state.gateway.read) { state.gateway.read--; return route.fulfill({ status: 502, json: { detail: 'update' } }); }
    if (path === at + '/live' && state.refused) { refusals++; return route.fulfill({ status: 404, json: { detail: 'Nicht mehr.' } }); }
    if (path === at + '/live') return route.fulfill({ contentType: 'text/event-stream', body: 'retry: 100\n\n' + (state.ended
      ? 'event: ended\ndata: {}\n\n' : `event: state\ndata: ${JSON.stringify({ revision: state.revision, here: state.here })}\n\n`) });
    if (path === at) {
      if (state.ended) return route.fulfill({ status: 404, json: { detail: 'Hier kannst du diese Notiz nicht mehr mitschreiben.' } });
      if (method === 'GET') return send(shown());
      const sent = request.postDataJSON();
      saves.push(sent);
      if (state.hold === 'silent') return new Promise(done => hung.push(() => done(route.abort())));
      if (state.hold) return route.fulfill(state.hold === 'gateway' ? { status: 503, body: 'update' } : { status: 503, json: { detail: 'Gerade nicht.' } });
      state.body = sent.body; state.revision++;
      return send(shown());
    }
    if (path.endsWith('/read')) return send({});
    return send([]);
  });

  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(origin + '/?app=chat&chat=' + chat.id);
  await page.getByRole('button', { name: 'Anhängen: etwas aus Lumen oder vom Gerät' }).click();
  await page.getByRole('button', { name: /Einkauf.*an die Nachricht hängen/ }).click();
  const tick = page.getByRole('checkbox', { name: /Mitschreiben/ });
  assert(!await tick.isChecked(), 'The tick starts off');
  await page.getByText('Alle im Chat und ihr Lumen können den Text ändern und löschen.', { exact: false }).waitFor();
  await tick.check();
  await page.getByRole('textbox', { name: 'Nachricht' }).fill('Was fehlt?');
  await page.getByRole('button', { name: 'Senden', exact: true }).click();
  await page.getByRole('button', { name: /Einkauf.*hier mitschreiben/ }).click();
  assert(posts[0].links[0].write === true && posts[0].links[0].read === true, 'Writing goes with the message, and includes reading');
  const editor = page.locator('.ch-write .note-rich-text');
  await editor.locator('li', { hasText: 'Brot' }).waitFor();
  await page.locator('.ch-write').getByText('Auch hier: Ben').waitFor();
  await page.getByRole('button', { name: 'Mitschreiben beenden' }).waitFor();

  // The cursor stands at the end of „Brot“; Ben writes above and below it.
  await editor.locator('li', { hasText: 'Brot' }).locator('p').click();
  await page.keyboard.press('End');
  state.body = tags + '- Eier\n- Milch\n- Brot\n- Salz\n- Mehl'; state.marks = [{ line: '- Mehl', by: 'Ben' }, { line: '- Salz', by: 'Cleo', lumen: true }]; state.revision++;
  await editor.locator('li', { hasText: 'Mehl' }).waitFor();
  await page.keyboard.type(' dunkel');
  await page.locator('.ch-write').getByText('Gespeichert', { exact: true }).waitFor();
  assert(state.body === tags + '- Eier\n- Milch\n- Brot dunkel\n- Salz\n- Mehl', 'Her words stay in her line, her tags as they were: ' + JSON.stringify(state.body));
  assert(saves.at(-1).base.body.includes('- Mehl'), 'She typed on what she saw');
  assert(await editor.locator('li p[data-by="Ben"]').textContent() === 'Mehl', 'Ben stands at his line');
  assert(await editor.locator('li p[data-by="Lumen für Cleo"]').textContent() === 'Salz', 'What Lumen wrote for Cleo says so');

  // The sender ends it while a save has not gone through: said, and the text can be copied.
  state.hold = true;
  await page.keyboard.type(' offen');
  // What the server said stands there, not the sentence about the connection.
  await page.locator('.ch-write').getByText('Nicht gespeichert. Gerade nicht. Lumen versucht es weiter.', { exact: true }).waitFor();
  if (process.env.BILDER) await page.screenshot({ path: `${process.env.BILDER}/notiz-grund.png` });
  // A gateway has no reason of its own: the sentence about the connection, as before.
  state.hold = 'gateway';
  await page.locator('.ch-write').getByText('Nicht gespeichert: keine Verbindung. Lumen versucht es weiter.', { exact: true }).waitFor();
  // No answer in the time the page waits (30 s, shortened here): the connection is there, so that is not said.
  await page.evaluate(() => { const later = window.setTimeout; window.setTimeout = (fn, ms, ...rest) => later(fn, ms === 30000 ? 500 : ms, ...rest); });
  state.hold = 'silent';
  await page.locator('.ch-write').getByText('Nicht gespeichert. Der Server hat nicht rechtzeitig geantwortet. Lumen versucht es weiter.', { exact: true }).waitFor();
  state.ended = true;
  await page.getByRole('heading', { name: 'Mitschreiben beendet' }).waitFor();
  assert((await page.locator('.ch-write textarea').inputValue()).includes('Brot dunkel offen'), 'The unsaved text is offered');

  // On a phone it is the whole page, and „Zurück“ closes it.
  state.ended = false; state.hold = false;
  for (const release of hung.splice(0)) release();
  await page.setViewportSize({ width: 390, height: 844 });
  await page.reload();
  await page.getByRole('button', { name: /Einkauf.*hier mitschreiben/ }).click();
  await editor.locator('li', { hasText: 'Eier' }).waitFor();
  const box = await page.locator('.ch-write').boundingBox();
  assert(box.width === 390 && box.height > 700, 'The editor takes the page: ' + JSON.stringify(box));
  // A gateway answers once, on the stream and on the read (the server is being updated): the stream comes back by itself
  // and the note is read again, though nobody wrote meanwhile.
  state.gateway = { live: 1, read: 1 };
  const unread = page.getByText('Gerade nicht lesbar.');
  await unread.waitFor();
  await unread.waitFor({ state: 'detached', timeout: 9000 });
  await page.goBack();
  await page.locator('.ch-write').waitFor({ state: 'detached' });

  // The stream was not there when it ended: the server refuses it then, the read says why, and the closed stream is not
  // opened again.
  await page.getByRole('button', { name: /Einkauf.*hier mitschreiben/ }).click();
  await editor.locator('li', { hasText: 'Eier' }).waitFor();
  state.ended = state.refused = true;
  await page.getByRole('heading', { name: 'Mitschreiben beendet' }).waitFor();
  await page.waitForTimeout(11000);
  assert(refusals === 1, 'A stream refused after the end is not opened again: ' + refusals);
  assert(!errors.length, 'No page errors: ' + errors.join('\n'));
  return 'note written together from a chat';
}
