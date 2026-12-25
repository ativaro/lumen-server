async page => {
  // The Server was updated while a chat was open: the meeting's code, not loaded yet, is gone for this page. Opening a
  // meeting then shows a calm note where the meeting would be; "later" leads back to the chat with its words and its chosen
  // file, and a reload brings both back.
  // A member of the chat (German and English, 1280 and 375 px) and a guest of it. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [];
  const person = (id, name) => ({ id: '40000000-0000-4000-8000-00000000000' + id, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + id, admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben');
  const chat = '60000000-0000-4000-8000-000000000001', names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const members = [anna, ben].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0 }));
  const head = { id: chat, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, unread: 0, members, last: null };
  let updated = false;
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => { try { localStorage.setItem('lumen-language', sessionStorage.getItem('test-language') || 'de'); } catch {} });
  // Exactly the meeting's own files, built or from the dev server; `meeting-guest` is the guest page itself.
  await page.route(/\/(assets\/meeting-(?!guest)[^/]*\.(js|css)|src\/meeting\.(tsx|css))(\?[^/]*)?$/, route => updated ? route.fulfill({ status: 404, body: '' }) : route.fallback());
  await page.route('**/api/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname, method = request.method();
    const send = (json, status = 200) => route.fulfill({ status, json });
    if (path === '/api/guest/chat') return send({ name: 'Gartenhaus', by: 'Anna', you: 'Carla', meeting: true, script: false, messages: [] });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [head], names });
    if (path === '/api/chats/' + chat && method === 'GET') return send({ ...head, admin: true, messages: [], marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: [] });
    if (path === '/api/meetings') return send({ on: true, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions', '/api/acts'].includes(path)) return send([]);
    return send({});
  });
  const words = {
    de: { field: 'Nachricht', start: 'Besprechung starten', guest: 'Besprechung', later: 'Später', reload: 'Neu laden' },
    en: { field: 'Message', start: 'Start meeting', guest: 'Meeting', later: 'Later', reload: 'Reload' },
  };
  const typed = 'Ich bringe Brot mit.';
  /** Opens a meeting that cannot load, twice: once left for later, once reloaded. */
  async function outdated(word, button, kept) {
    const field = page.getByRole('textbox', { name: word.field, exact: true }), note = page.locator('.part-missing');
    await field.fill(typed);
    await kept.choose();
    updated = true;
    for (const then of [word.later, word.reload]) {
      await page.getByRole('button', { name: button, exact: true }).click();
      await note.waitFor();
      // The new page has its own files.
      if (then === word.reload) updated = false;
      await note.getByRole('button', { name: then, exact: true }).click();
      if (then === word.later) {
        await note.waitFor({ state: 'detached' });
        assert(await field.inputValue() === typed, 'The words stay');
        assert(!await page.locator('.ch-page[data-meeting]').count(), 'The chat is not laid out as a meeting');
        await kept.check();
      }
    }
    await kept.back(field);
    await field.waitFor();
  }
  for (const language of ['de', 'en']) for (const width of [1280, 375]) {
    updated = false;
    await page.setViewportSize({ width, height: 800 });
    await page.goto(origin + '/?app=chat');
    await page.evaluate(value => { sessionStorage.setItem('test-language', value); indexedDB.deleteDatabase('lumen-chat'); localStorage.clear(); }, language);
    await page.reload();
    await page.getByRole('button', { name: /Gartenhaus/ }).first().click();
    const file = page.getByText('Quittenliste.txt').first();
    const room = page.getByRole('button', { name: /Gartenhaus/ }).first();
    await outdated(words[language], words[language].start, {
      // After the reload the chat is chosen again, if the page does not open it by itself.
      back: async field => { await field.or(room).first().waitFor(); if (!await field.count()) await room.click(); },
      choose: async () => { await page.locator('.ch-composer input[type="file"]').setInputFiles({ name: 'Quittenliste.txt', mimeType: 'text/plain', buffer: Buffer.from('Quitten') }); await file.waitFor(); },
      check: async () => assert(await file.count() === 1, 'The chosen file stays'),
    });
    await file.waitFor();
    assert(await page.getByRole('textbox', { name: words[language].field, exact: true }).inputValue() === typed, 'After the reload the words are back');
    await page.getByRole('textbox', { name: words[language].field, exact: true }).fill('');
  }
  updated = false;
  await page.evaluate(() => sessionStorage.setItem('test-language', 'de'));
  await page.goto(origin + '/gast#synthetic.guest.key');
  await outdated(words.de, words.de.guest, { choose: async () => {}, check: async () => {}, back: async () => {} });
  assert(await page.getByRole('textbox', { name: words.de.field, exact: true }).inputValue() === typed, 'After the reload the guest has the words back');
  assert(errors.length === 0, 'No runtime errors: ' + errors.join('; '));
  await page.unrouteAll({ behavior: 'ignoreErrors' });
}
