async page => {
  // Small gaps of Chat: a card waiting for her permission leaves Lumen's input usable; the meeting button comes back
  // with the connection; the input has the focus and Escape closes menu and side view; no lone „0“ under a voice message
  // that waits. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const id = n => '70000000-0000-4000-8000-' + String(n).padStart(12, '0');
  const anna = { id: id(1), name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic', admin: false };
  const ben = id(2), names = { [anna.id]: 'Anna', [ben]: 'Ben' }, errors = [], asked = [];
  const members = [{ id: anna.id, since: 0, read: 1, delivered: 2 }, { id: ben, since: 0, read: 2, delivered: 2 }];
  const say = (n, seq) => ({ id: id(n * 100 + seq), seq, sender: ben, text: 'Nachricht ' + seq, note: null, about: null, created: new Date().toISOString() });
  const chat = (n, name) => ({ id: id(n * 10), kind: 'group', name, icon: 'house', muted: false, unread: 0, members, messages: [say(n, 1), say(n, 2)] });
  const chats = [chat(1, 'Umzug'), chat(2, 'Garten')];
  let runs = [], meetings = false;
  page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(() => {
    localStorage.setItem('lumen-language', 'de');
    navigator.mediaDevices.getUserMedia = async () => {
      const context = new AudioContext(), tone = context.createOscillator(), stream = context.createMediaStreamDestination();
      tone.connect(stream); tone.start(); await context.resume();
      return stream.stream;
    };
  });
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats') return send({ chats: chats.map(({ messages, ...row }) => ({ ...row, last: messages.at(-1) })), names });
    const one = chats.find(row => path === '/api/chats/' + row.id);
    if (one) return send({ ...one, admin: false, marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, changed: [],
      runs: one === chats[0] ? runs : [], messages: url.searchParams.get('after') ? [] : one.messages });
    if (path.endsWith('/lumen')) { asked.push(request.postDataJSON().prompt); return send({ task: id(900) }); }
    if (path.endsWith('/read')) return send({});
    if (path.endsWith('/tool-approvals')) return send([]);
    if (path === '/api/meetings') return meetings ? send({ on: true, meetings: [] }) : route.abort();
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections', '/api/chats/things'].includes(path)) return send({ items: [], next: null });
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions', '/api/acts', '/api/calendar/overview'].includes(path)) return send([]);
    return send({});
  });
  const list = page.locator('.ch-list'), field = page.locator('.ch-composer textarea'), side = page.locator('#ch-side');
  const rest = () => page.waitForTimeout(500);
  const pick = async name => { await list.locator('.ch-rows button', { hasText: name }).click(); await field.waitFor(); await rest(); };
  const focused = () => page.evaluate(() => document.activeElement === document.querySelector('.ch-composer textarea'));
  const start = async () => { await page.goto(origin + '/?app=chat'); await list.locator('.ch-rows button').first().waitFor(); };
  const picture = name => page.screenshot({ path: 'output/playwright/klick-' + name + '.png' });

  const failed = [], done = {};
  const point = async (name, work) => {
    try { await page.setViewportSize({ width: 1440, height: 900 }); await work(); done[name] = 'ok'; }
    catch (error) { failed.push(name + ': ' + String(error.message).split('\n')[0]); }
  };

  await point('6 Besprechung nach Funkloch', async () => {
    meetings = false; await start(); await pick('Umzug');
    const button = page.getByRole('button', { name: 'Besprechung starten', exact: true });
    assert(!await button.count(), 'Knopf ohne Antwort des Servers');
    meetings = true;
    await button.waitFor({ timeout: 15000 });
  });
  await point('5 Karte wartet, Feld geht', async () => {
    runs = [{ task: id(901), key: id(902), message: null, created: new Date().toISOString(), state: 'waiting_approval', question: 'Schick Ben die Liste', waiting: 1, result: null }];
    await start(); await pick('Umzug');
    assert(await page.locator('.ch-new button').isEnabled(), '„Was ist passiert?“ an der Linie ist grau');
    await page.getByRole('button', { name: 'Lumen öffnen, etwas wartet auf dich', exact: true }).click();
    const panel = page.getByRole('textbox', { name: 'Nachricht an Lumen' });
    await panel.fill('Und wann geht es los?'); await rest();
    await picture('5-feld-pc');
    assert(await page.getByRole('button', { name: 'An Lumen senden', exact: true }).isEnabled(), 'Senden ist grau, solange eine Karte wartet');
    assert(await side.getByRole('button', { name: 'Was braucht mich?', exact: true }).isEnabled(), 'die Satzknöpfe sind grau');
    asked.length = 0;
    await page.getByRole('button', { name: 'An Lumen senden', exact: true }).click(); await rest();
    assert(asked.length === 1, 'die Frage ging nicht hinaus');
    runs = [];
  });
  await point('9 Fokus im Feld', async () => {
    await start(); await pick('Umzug');
    assert(await focused(), 'nach dem Öffnen hat das Schreibfeld keinen Fokus');
    await pick('Garten');
    assert(await focused(), 'nach dem Wechsel hat das Schreibfeld keinen Fokus');
  });
  await point('9 Esc Seitenleiste', async () => {
    await start(); await pick('Umzug');
    for (const open of [() => page.locator('.ch-who').click(), () => page.getByRole('button', { name: 'Aus Lumen', exact: true }).click(), () => page.getByRole('button', { name: 'Lumen öffnen', exact: true }).click()]) {
      await open(); await side.waitFor();
      await page.keyboard.press('Escape'); await rest();
      assert(!await side.count(), 'Esc schließt die Seitenleiste nicht');
      assert(await focused(), 'nach Esc ist der Fokus nicht im Feld');
    }
  });
  await point('9 Esc Menü', async () => {
    await start(); await pick('Umzug');
    await page.locator('.ch-more').first().click(); await page.locator('.ch-menu').waitFor();
    await page.keyboard.press('Escape'); await rest();
    assert(!await page.locator('.ch-menu').count(), 'Esc schließt das Menü nicht');
    assert(await focused(), 'nach Esc ist der Fokus nicht im Feld');
  });
  await point('9 Fokus nach Dialog', async () => {
    await start(); await pick('Umzug');
    await page.locator('.ch-more').first().click();
    await page.locator('.ch-menu').getByRole('button', { name: 'Daraus anlegen', exact: true }).click();
    await page.locator('dialog.ch-dialog').waitFor(); await rest();
    await page.keyboard.press('Escape'); await rest();
    assert(!await page.locator('dialog.ch-dialog').count(), 'der Dialog blieb');
    assert(await focused(), 'nach dem Dialog ist der Fokus weg');
  });
  await point('10 keine einsame 0', async () => {
    await start(); await pick('Umzug');
    await page.getByRole('button', { name: 'Sprachnachricht aufnehmen', exact: true }).click();
    await page.getByRole('timer').waitFor(); await page.waitForTimeout(1500);
    // Another chat ends the recording; it waits in its own.
    await pick('Garten'); await pick('Umzug');
    await page.locator('.ch-waiting').waitFor();
    await picture('10-sprachnachricht-pc');
    const lone = await page.locator('.ch-composer').evaluate(form => [...form.childNodes].some(node => node.nodeType === 3 && node.textContent.trim() === '0'));
    assert(!lone, 'unter der Sprachnachricht steht eine „0“');
  });
  assert(!errors.length, 'page errors: ' + errors);
  assert(!failed.length, 'ROT ' + failed.length + ': ' + failed.join(' || '));
  return Object.keys(done).join(', ');
}
