async (page, screenshot) => {
  // A hit inside a shared file: the search of the open chat names the file and shows the passage under its bar, the search
  // over all apps shows them under the message; a press leads to the message. Mocked API; 1440 and 390 px, German and
  // English, Graphite and Atelier.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [];
  const person = (n, name) => ({ id: '40000000-0000-4000-8000-00000000000' + n, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + n, admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben');
  const chat = '60000000-0000-4000-8000-000000000001', names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const head = { id: chat, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, members: [anna, ben].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0 })) };
  const at = new Date(Date.now() - 3600000).toISOString();
  const message = (seq, text, file) => ({ id: '70000000-0000-4000-8000-' + String(seq).padStart(12, '0'), seq, sender: ben.id, text, note: null, about: null, created: at, ...file ? { file } : {} });
  const all = [message(1, 'Hier der Plan', { name: 'Lieferplan.pdf', size: 1200, mime: 'application/pdf' }), message(2, '', { name: 'Angebot mit einem sehr langen Dateinamen für die Zementlieferung 2026.txt', size: 90, mime: 'text/plain' })];
  const passage = '… die Lieferung Quittengelee kommt am Dienstag zwischen acht und zehn Uhr an die Baustelle, bitte jemanden zum Entladen einteilen …';
  const hits = [
    { ...all[1], chat, lumen: false, voice: null, links: 0, group: true, name: 'Gartenhaus', icon: 'house', peer: null, found: { item: 11, kind: 'file', title: all[1].file.name, text: passage } },
    { ...all[0], chat, lumen: false, voice: null, links: 0, group: true, name: 'Gartenhaus', icon: 'house', peer: null, found: { item: 11, kind: 'file', title: 'Lieferplan.pdf', text: passage, page: 3 } },
  ];
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => localStorage.setItem('lumen-language', sessionStorage.getItem('test-language') || 'de'));
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [{ ...head, unread: 0, last: all[1] }], names });
    if (path === '/api/chats/' + chat && method === 'GET') return send({ ...head, admin: false, messages: all, marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: [] });
    if (path === '/api/search') return send({ groups: [{ app: 'chat', hits, next: null }], names });
    if (path === '/api/chats/people') return send({ people: [] });
    if (path === '/api/chats/' + chat + '/read') return send({});
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'graphite' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (path === '/api/calendar/overview') return send([]);
    if (path === '/api/acts') return send([]);
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions'].includes(path)) return send([]);
    return send({});
  });
  const words = { de: { lens: 'In diesem Chat suchen', page: 'Seite 3', search: 'Suchen' }, en: { lens: 'Search in this chat', page: 'Page 3', search: 'Search' } };
  const results = [];
  for (const [language, theme] of [['de', 'graphite'], ['en', 'atelier']]) for (const width of [1440, 390]) {
    const t = words[language], label = `${language}-${theme}-${width}`;
    await page.setViewportSize({ width, height: width < 500 ? 780 : 900 });
    await page.goto(origin + '/__start');
    await page.evaluate(([l, look]) => { sessionStorage.setItem('test-language', l); localStorage.setItem('lumen-language', l); localStorage.setItem('lumen-appearance', look); }, [language, theme]);
    await page.goto(origin + '/?app=chat&chat=' + chat);
    await page.locator('.ch-head').getByRole('button', { name: t.lens, exact: true }).click();
    await page.keyboard.type('quittengelee');
    const line = page.locator('.ch-find-found');
    await line.getByText('Angebot mit einem sehr langen').waitFor({ timeout: 8000 });
    assert((await line.innerText()).includes('Quittengelee') && await line.locator('mark').count() === 1, label + ': the passage with the word marked: ' + await line.innerText());
    await page.keyboard.press('Enter');
    await line.getByText('Lieferplan.pdf').waitFor();
    assert((await line.innerText()).includes(t.page), label + ': the page of the passage: ' + await line.innerText());
    const fit = await page.evaluate(() => ({ page: document.documentElement.scrollWidth - innerWidth, bar: (bar => bar.scrollWidth - bar.clientWidth)(document.querySelector('.ch-find')) }));
    assert(fit.page <= 0 && fit.bar <= 0, label + ': the bar fits ' + JSON.stringify(fit));
    if (screenshot) await screenshot(label + '-chat');
    await page.keyboard.press('Escape');
    await page.keyboard.press('Control+k');
    const dialog = page.getByRole('dialog', { name: t.search });
    await dialog.getByRole('textbox', { name: t.search }).fill('quittengelee');
    await dialog.locator('.sx-hit').nth(1).waitFor({ timeout: 8000 });
    const rows = await dialog.locator('.sx-hit').allInnerTexts();
    assert(rows[0].includes('Angebot mit') && rows[0].includes('Quittengelee') && rows[1].includes('Lieferplan.pdf') && rows[1].includes(t.page), label + ': the hits in the window: ' + JSON.stringify(rows));
    // The file of a message that is nothing but the file is named once.
    assert(rows[0].split('Angebot mit').length === 2, label + ': the name stands twice: ' + rows[0]);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), label + ': wider than the window');
    if (screenshot) await screenshot(label + '-window');
    await dialog.locator('.sx-hit').nth(1).click();
    await page.locator('.ch-message').first().waitFor();
    assert(new URL(page.url()).searchParams.get('chat') === chat, label + ': the press leads to the chat: ' + page.url());
    results.push(label);
  }
  assert(!errors.length, 'Page errors: ' + errors.join('; '));
  return { passed: true, results };
}
