async (page, screenshot) => {
  // Heute → Lumen bleibt dran → Schritte: the list has no ceiling. A page of fifty (one more tells that there is more), "Mehr
  // laden" asks for fifty more, and the button is gone when everything is there. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [], asked = [];
  const levels = { levels: ['mail', 'calendar', 'tasks', 'notes', 'files', 'household'].map(area => ({ area, level: 'confirm', highest: area === 'calendar' || area === 'household' ? 'confirm' : 'unasked' })), house_service: null, houses: [], autonomous: false, revision: 3 };
  const TOTAL = 120, now = Date.now();
  // Newest first, as the server sends them; the oldest one still waits for her yes.
  const all = Array.from({ length: TOTAL }, (_, index) => ({ id: 'a' + index, area: 'notes', title: 'Schritt ' + (index + 1), state: index === TOTAL - 1 ? 'proposed' : 'declined', asked: true, error: '', can_decide: index === TOTAL - 1,
    created: new Date(now - index * 60000).toISOString(), why: ['Mail von 11:31'], step: { kind: 'tool', tool: 'lumen_notes_create', arguments: { title: 'Notiz ' + (index + 1), body: 'x' }, back: 'note' }, names: {} }));
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url()), path = url.pathname, send = json => route.fulfill({ json });
    if (path === '/api/acts/levels') return send(levels);
    if (path === '/api/acts') {
      // As the server answers: the newest `limit`, and every step that still waits besides.
      const limit = Number(url.searchParams.get('limit') ?? 50); asked.push(limit);
      return send(all.filter((row, index) => index < limit || row.can_decide));
    }
    if (path === '/api/notifications/feed') return send({ items: [], next: null });
    if (path === '/api/notifications/count') return send({ unread: 0 });
    if (path === '/api/vault/assistant/requests' || path === '/api/vault/assistant/catalogue') return send([]);
    if (path === '/api/notifications/delivery') return send({ quiet_from: 22, quiet_until: 7, timezone: 'Europe/Zurich' });
    if (path === '/api/notifications/preferences') return send({ revision: 1, proactive_push: false });
    if (path === '/api/me') return send({ user: { id: '40000000-0000-4000-8000-000000000001', name: 'QA', csrf: 'synthetic', admin: false }, can_create: true });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/routines', '/api/notifications'].includes(path)) return send([]);
    return send({});
  });
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto(origin + '/?app=home');
  await page.getByRole('button', { name: 'Lumen bleibt dran' }).click();
  const main = page.locator('#main-content'), rows = main.locator('article.watch-notice'), more = main.getByRole('button', { name: 'Mehr laden', exact: true });
  await rows.first().waitFor();
  // The 50 newest and the old step that waits; the 51st row only tells that there is more and is not shown yet.
  assert(await rows.count() === 51 && asked.at(-1) === 51, 'first page: ' + await rows.count() + ' rows, asked ' + asked);
  assert(await more.count() === 1, 'there is more to load');
  await screenshot?.('acts-more-1');
  await more.click();
  await page.waitForFunction(count => document.querySelectorAll('#main-content article.watch-notice').length === count, 101);
  assert(asked.at(-1) === 101 && await more.count() === 1, 'second page: asked ' + asked);
  await more.click();
  // Everything is there: all 120 rows, the oldest too, and no button.
  await page.waitForFunction(count => document.querySelectorAll('#main-content article.watch-notice').length === count, 120);
  assert(await more.count() === 0, 'nothing more to load');
  assert(await main.getByText('Titel: Notiz 119').count() === 1, 'the second oldest step is in the list');
  await screenshot?.('acts-more-3');
  assert(!errors.length, 'page errors: ' + errors.join(' | '));
  return { asked };
}
