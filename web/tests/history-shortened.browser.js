// A run whose conversation the engine shortened says so in one quiet sentence at its result, the same in the
// conversation, under a Code turn and in her own window beside a chat ("Nur ich"); a run without it says nothing.
// An earlier Code turn keeps its sentence at its answer. A copy names the page that could not be read.
// A run that found no AI offers the way to set one up, in the same three places; the phone app names the place.
// Mocked API; no model is reached; 1440 and 375 px, light and dark.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  page.setDefaultTimeout(10000);
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  const said = 'Das war für das gewählte Modell zu viel auf einmal. Lumen hat einen Teil zusammengefasst und kann dabei Einzelheiten übersehen haben.';
  const id = '40000000-0000-4000-8000-000000000001', chat = '60000000-0000-4000-8000-000000000002', entry = '11111111-1111-4111-8111-111111111111';
  const user = { id: '30000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic', admin: false };
  const created = new Date(Date.now() - 600000).toISOString();
  const answer = 'Die drei Angebote unterscheiden sich vor allem bei der Lieferzeit. Das zweite ist am günstigsten.';
  const missing = 'Bitte zuerst eine KI-Anbindung einrichten und ein Modell auswählen.';
  let shortened = true, unset = false;
  const task = () => ({ id, conversation_id: id, title: 'Angebote vergleichen', conversation_title: 'Angebote vergleichen', prompt: 'Vergleiche die drei Angebote.', result: answer, kind: 'assistant',
    state: 'completed', error: null, can_write: true, revision: 1, created,
    attachments: [{ id: entry, kind: 'file', title: 'Angebot.pdf', revision: 1, mode: 'copy', evidence: { pages_unreadable: [2] } }], engine_trace: shortened ? { shortened: true } : {},
    ...(unset ? { state: 'failed', result: null, error: missing, engine_trace: { provider: { state: 'setup' } } } : {}) });
  const run = () => ({ task: id, key: 'k1', message: null, created, state: 'completed', question: 'Vergleiche die drei Angebote.', result: answer, steps: 0, waiting: 0, proposals: 0, woken: false,
    about: null, cards: [], sent: true, engine_trace: shortened ? { shortened: true } : {},
    ...(unset ? { state: 'failed', result: null, error: missing, engine_trace: { provider: { state: 'setup' } } } : {}) });
  const member = { id: user.id, since: 0, read: 0, delivered: 0 };
  const earlier = '40000000-0000-4000-8000-000000000000', ours = turn => 'msg_' + turn.replaceAll('-', '');
  const message = (mid, role, text, parentID) => ({ info: { id: mid, role, parentID, time: { created: 1 } }, parts: [{ id: 'part_' + mid, type: 'text', text }] });
  const room = { id: chat, kind: 'group', name: 'Einkauf', icon: 'house', muted: false, unread: 0, members: [member], last: null };
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  await page.addInitScript(() => {
    localStorage.setItem('lumen-language', 'de');
    const theme = new URLSearchParams(location.search).get('theme');
    if (theme) localStorage.setItem('lumen-appearance', theme);
  });
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url()), path = url.pathname, send = json => route.fulfill({ json });
    if (path.endsWith('/events/stream') || path.endsWith('/events')) return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (path === '/api/me') return send({ user, can_create: true });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ enabled: false });
    if (path === '/api/tasks') return send([task()]);
    if (path === '/api/tasks/' + id) return send(task());
    if (path === '/api/conversations') return send({ items: [task()], next: null });
    if (path === '/api/notifications') return send({ items: [], next: null, unread: 0 });
    if (path === '/api/chats') return send({ chats: [room], names: { [user.id]: 'Anna' } });
    if (path === '/api/chats/' + chat) return send({ ...room, admin: false, messages: [], marks: [], reactions: [], links: [], names: { [user.id]: 'Anna' }, pins: [], older: false, more: false, runs: [run()] });
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    const project = { id: entry, kind: 'code', title: 'Angebotsrechner', description: '', definition: {}, revision: 1, archived: false, favorite: false, last_task: null, project_id: null };
    if (path === '/api/code-library') return send({ items: [project], next: null });
    if (path === '/api/code-library/' + entry) return send(project);
    if (path.endsWith('/runtime/models')) return send(unset ? { items: [], selected: '' } : { items: [{ id: 'fixture/model', name: 'Prüfmodell' }], selected: 'fixture/model' });
    if (path.endsWith('/runtime/execution')) return send({ available: false, items: [] });
    if (path.endsWith('/runtime/status')) return send({ head: 'a'.repeat(40), changes: false, mode: 'build', ports: {} });
    if (path.endsWith('/runtime/open')) return send({ ready: true });
    if (path.endsWith('/runtime/turns')) return send({ items: [{ ...task(), session_id: 'ses_fixture' }, { ...task(), id: earlier, session_id: 'ses_fixture', shortened }] });
    if (path.endsWith('/engine/session')) return send([{ id: 'ses_fixture', title: 'Angebotsrechner', time: { created: 1, updated: 1 } }]);
    if (path.endsWith('/message')) return send([message(ours(earlier), 'user', 'Lies die Angebote.'), message('msg_first', 'assistant', 'Gelesen.', ours(earlier)),
      message(ours(id), 'user', 'Vergleiche die drei Angebote.'), message('msg_fixture', 'assistant', answer, ours(id))]);
    if (path.endsWith('/engine/permission') || path.endsWith('/engine/question')) return send([]);
    if (['/api/acts', '/api/services', '/api/services/mcp', '/api/documents', '/api/files', '/api/managed-devices', '/api/desktop-actions', '/api/calendar/overview'].includes(path) || path.endsWith('/tools') || path.endsWith('/tool-approvals') || path.endsWith('/history') || path.endsWith('/proposals')) return send([]);
    return send({ items: [], sources: [], changes: [] });
  });
  const views = {
    gespraech: async theme => { await page.goto(`${origin}/?app=conversations&task=${id}&theme=${theme}`); await page.locator('.conversation-message--assistant').first().waitFor(); },
    code: async theme => { await page.goto(`${origin}/?app=code&entry=${entry}&theme=${theme}`); await page.locator('.cs-transcript').getByText(answer).waitFor(); },
    'nur-ich': async theme => {
      await page.goto(`${origin}/?app=chat&chat=${chat}&theme=${theme}`);
      await page.getByRole('button', { name: 'Lumen öffnen' }).click();
      await page.locator('.ch-side[aria-label=Lumen]').getByText(unset ? missing : answer).waitFor();
    },
  };
  for (const [name, open] of Object.entries(views)) {
    for (const width of [1440, 375]) {
      for (const theme of ['atelier', 'midnight']) {
        await page.setViewportSize({ width, height: width < 500 ? 780 : 900 });
        await open(theme);
        const note = page.getByText(said, { exact: true });
        // In Code each of the two shortened turns has its own.
        await note.nth(name === 'code' ? 1 : 0).waitFor();
        assert(await note.count() === (name === 'code' ? 2 : 1), `${name}: the sentence stands ${await note.count()} times`);
        await note.first().scrollIntoViewIfNeeded();
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `${name}: wider than the window at ${width}`);
        await screenshot?.(`${name}-${width}-${theme}`);
        if (name === 'gespraech') assert(await page.getByText('Nicht gelesen, Seite: 2').count() === 1, `${name}: the page that was not read is not named`);
      }
    }
    shortened = false;
    await open('atelier');
    assert(await page.getByText(said, { exact: true }).count() === 0, `${name}: said without a shortening`);
    shortened = true;
  }
  unset = true;
  const way = page.getByRole('link', { name: 'KI verbinden' });
  for (const [name, open] of Object.entries(views)) {
    for (const width of [1440, 390]) {
      await page.setViewportSize({ width, height: width < 500 ? 844 : 900 });
      await open('atelier');
      await way.first().waitFor();
      assert(await way.count() === 1, `${name}: ${await way.count()} ways to the AI settings`);
      assert(await way.getAttribute('href') === '/?app=settings&section=provider', `${name}: the way leads elsewhere`);
      assert(await way.getAttribute('target') === null, `${name}: the browser stays in its tab`);
      await way.scrollIntoViewIfNeeded();
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `${name}: wider than the window at ${width}`);
      await screenshot?.(`ai-${name}-${width}-atelier`);
    }
  }
  // Only the window of Chat opens a link in the browser: the other windows of Lumen Desktop name the place.
  const place = page.getByText('Die KI verbindest du im Browser unter Einstellungen → KI und Modelle.', { exact: true });
  Object.assign(user, { desktop_app: 'code', capabilities: ['code'] });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`${origin}/?app=code&entry=${entry}&presentation=desktop`);
  await page.locator('.cs-transcript').getByText(answer).waitFor();
  await place.or(way).first().waitFor();
  assert(await way.count() === 0, 'A window of Code offers a link that opens nothing');
  await screenshot?.('ai-desktop-code');
  // A window of Lumen Desktop has no settings: those of Chat open in the browser.
  Object.assign(user, { desktop_app: 'chat', capabilities: ['chat'] });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(`${origin}/?app=chat&chat=${chat}&presentation=desktop`);
  await page.getByRole('button', { name: 'Lumen öffnen' }).click();
  await way.waitFor();
  assert(await way.getAttribute('target') === '_blank', 'The desktop window keeps the settings inside');
  delete user.desktop_app;
  // The phone app may not change the AI: it names the place.
  await page.goto(`${origin}/?app=conversations&task=${id}&presentation=mobile`);
  await place.waitFor();
  assert(await way.count() === 0, 'The phone app links to settings it may not change');
  assert(errors.length === 0, 'Page errors: ' + errors.join(' | '));
}
