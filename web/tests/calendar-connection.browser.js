// No provider, no server. A Google calendar is chosen among her own service connections; Lumen offers no own Google
// sign-in for it, and an account of the former one says what to do. Graphite and Atelier, 1440 and 375.
async (page, capture = async () => {}) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const former = { id: '71000000-0000-4000-8000-000000000021', title: 'Alter Kalender', provider: 'google', address: 'fixture@example.test', target_id: null, path: '', revision: 1, checked_at: null, connection_error: '', sign_in_ended: true };
  const current = { id: '71000000-0000-4000-8000-000000000022', title: 'Mein Kalender', provider: 'google', address: '', service_id: '72000000-0000-4000-8000-000000000001', target_id: null, path: '', revision: 1, checked_at: '2026-12-24T09:00:00Z', connection_error: '' };
  const connections = [
    { id: current.service_id, title: 'Google Kalender', enabled: true, program: null, credential_source: 'stored' },
    { id: '72000000-0000-4000-8000-000000000002', title: 'Aus dem Tresor', enabled: true, program: null, credential_source: 'vault' },
  ];
  const errors = [], linked = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.route('**/api/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname, send = json => route.fulfill({ json });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': test\n\n' });
    if (path === '/api/me') return send({ user: { id: 'test', name: 'Test', email: 'test@example.invalid', csrf: 'synthetic', admin: false }, can_create: true });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/inbox/oauth/providers') return send([{ id: 'microsoft', configured: true, redirect_uri: '' }]);
    if (path === '/api/calendar/accounts/connection') { linked.push(request.postDataJSON()); return send({ ...current, id: linked.at(-1).id }); }
    if (path === '/api/calendar/accounts') return send([former, linked.length ? {...current,id:linked.at(-1).id,read_check:{state:"ok",count:2}} : current]);
    if (path === '/api/services/mcp') return send(connections);
    if (path === '/api/inbox/preferences') return send({});
    if (path === '/api/conversations') return send({ items: [], next: null });
    return send([]);
  });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const look = async name => {
    for (const theme of ['graphite', 'atelier']) for (const width of [1440, 375]) {
      await page.setViewportSize({ width, height: 900 });
      await page.evaluate(value => { document.documentElement.dataset.theme = value; return document.fonts.ready; }, theme);
      await page.waitForTimeout(400);
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'Overflow: ' + name + ' ' + theme + ' ' + width);
      await capture(name + '-' + theme + '-' + width);
    }
    await page.setViewportSize({ width: 1440, height: 900 });
  };
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  await page.setViewportSize({ width: 1440, height: 900 });
  const button = name => page.getByRole('button', { name, exact: true });
  const choice = page.getByLabel('Google-Kalender über einen Dienstzugang');

  // The account of the former sign-in: what to do, her connections, no sign-in of Lumen with Google.
  await page.goto(origin + '/?app=inbox&area=accounts');
  const old = page.locator('.li-row', { hasText: former.title });
  await old.getByRole('button', { name: 'Neu verbinden', exact: true }).waitFor();
  assert(await old.getByRole('button', { name: /Abgleichen|Verbindung prüfen/ }).count() === 0, 'a resting calendar is asked nothing');
  await look('row');
  await page.goto(origin + '/?app=inbox&account=' + former.id + '&sign_in=calendar');
  await page.getByText('Verbinde den Kalender hier neu, mit demselben Google-Konto.', { exact: false }).waitFor();
  await choice.waitFor();
  assert(await choice.locator('option').count() === 2, 'only her own stored connection is offered');
  assert(await button('Mit Google anmelden').count() === 0 && await button('Mit Microsoft anmelden').count() === 0, 'no other sign-in');
  await look('former');
  await choice.selectOption(current.service_id);
  await button('Google-Kalender verbinden').click();
  await page.getByText('Verbunden. 2 Kalender gefunden.').waitFor();
  assert(linked.length === 1 && linked[0].service_id === current.service_id && linked[0].id && linked[0].title, JSON.stringify(linked));
  await look('list');

  // A new calendar: the connection for Google, the provider's sign-in for Microsoft only.
  await button('Konto hinzufügen').click();
  await page.locator('summary', { hasText: 'Kalender verbinden' }).click();
  await choice.waitFor();
  await button('Mit Microsoft anmelden').waitFor();
  assert(await button('Mit Google anmelden').count() === 0, 'no Google sign-in for a calendar');
  await page.locator('.li-connect-details').scrollIntoViewIfNeeded();
  await look('choose');
  assert(!errors.length, 'Browser error: ' + errors.join(','));

  // „Verwalten“ of a calendar over a connection leads to that connection.
  await button('Zur Kontenübersicht').click();
  await page.locator('.li-row', { hasText: current.title }).getByRole('button', { name: 'Verwalten', exact: true }).click();
  await page.waitForURL('**/?app=settings&section=connections&connection=' + current.service_id);
}
