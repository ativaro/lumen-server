async (page, screenshot) => {
  // „Erneut versuchen“ in the Lumen column of a chat and in the Inbox conversation: at the answer that failed, one press
  // (also a double one) makes one task, the new run stands in the old one's place, and the next question goes on from it.
  // Mocked API; 1440 and 390 px, German and English, Graphite and Atelier.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [], reruns = [], asked = [];
  const anna = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic-1', admin: false };
  const chat = '60000000-0000-4000-8000-000000000002', names = { [anna.id]: 'Anna' };
  const room = { id: chat, kind: 'group', name: 'Kantine', icon: 'house', muted: false, unread: 0, members: [{ id: anna.id, since: 0, read: 0, delivered: 0 }] };
  const created = new Date(Date.now() - 600000).toISOString();
  const run = (n, state, more = {}) => ({ task: '90000000-0000-4000-8000-00000000000' + n, key: 'k' + n, message: null, created, state, question: 'Was braucht mich?', error: null, result: null, steps: 0, waiting: 0, woken: false, about: null, cards: [], revision: null, retried: false, ...more });
  const failed = () => run(1, 'failed', { error: 'Der Auftrag ist gescheitert.', revision: 3, retried: reruns.length > 0 });
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => { try { localStorage.setItem('lumen-language', sessionStorage.getItem('test-language') || 'de'); } catch {} });
  await page.route('**/api/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname, method = request.method();
    const send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [room], names });
    if (path === '/api/chats/' + chat && method === 'GET') return send({ ...room, admin: false, messages: [], marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: reruns.length ? [failed(), run(2, 'queued')] : [failed()] });
    if (/\/api\/tasks\/[^/]+\/rerun$/.test(path) && method === 'POST') { reruns.push({ path, body: request.postDataJSON() }); await new Promise(done => setTimeout(done, 400)); return send({ id: run(2, 'queued').task }); }
    if (path.endsWith('/lumen') && method === 'POST') { asked.push(request.postDataJSON()); return send({ task: '90000000-0000-4000-8000-000000000003' }); }
    if (path.endsWith('/read') && method === 'POST') return send({ id: chat });
    if (path === '/api/acts') return send([]);
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'graphite' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (path === '/api/calendar/overview') return send([]);
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions'].includes(path)) return send([]);
    return send({});
  });
  const words = { de: { open: 'Lumen öffnen', again: 'Erneut versuchen' },
    en: { open: 'Open Lumen', again: 'Try again' } };
  const shot = async name => { if (screenshot) await screenshot(name); };
  const results = [];
  for (const [language, theme] of [['de', 'graphite'], ['en', 'atelier']]) for (const width of [1440, 390]) {
    const t = words[language], height = width < 500 ? 780 : 900, label = language + '-' + theme + '-' + width;
    await page.setViewportSize({ width, height });
    reruns.length = 0; asked.length = 0;
    await page.goto(origin + '/__start');
    await page.evaluate(([l, look]) => { sessionStorage.setItem('test-language', l); localStorage.setItem('lumen-appearance', look); }, [language, theme]);
    await page.goto(origin + '/?app=chat&chat=' + chat);
    await page.getByRole('button', { name: t.open }).click();
    const side = page.locator('.ch-side[aria-label=Lumen]');
    const button = side.getByRole('button', { name: t.again });
    await button.waitFor({ timeout: 10000 });
    await shot(label + '-chat-before');
    await button.dblclick();
    for (let i = 0; i < 60 && await button.count(); i++) await page.waitForTimeout(100);
    assert(await button.count() === 0, label + ': the button stays after the new run is there');
    assert(reruns.length === 1 && reruns[0].path.endsWith(run(1).task + '/rerun') && reruns[0].body.revision === 3 && reruns[0].body.request_id, label + ': one request with the revision: ' + JSON.stringify(reruns));
    assert(await side.locator('.ch-turn').count() === 1, label + ': the failed answer stands beside its repeat: ' + await side.innerText());
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), label + ': wider than the window');
    await shot(label + '-chat-after');

    // The Inbox conversation: the same button, the same route.
    await page.goto(origin + '/tests/inbox-chat.html?fails&scenario=preferences&area=preferences');
    await page.evaluate(look => { document.documentElement.dataset.theme = look; }, theme);
    await page.locator('.li-chat-toggle').click();
    await page.locator('#inbox-lumen-chat textarea').fill('Fasse zusammen');
    await page.locator('#inbox-lumen-chat .li-chat-composer button').click();
    const inbox = page.locator('#inbox-lumen-chat').getByRole('button', { name: t.again });
    await inbox.waitFor({ timeout: 10000 });
    await shot(label + '-inbox-before');
    await inbox.dblclick();
    for (let i = 0; i < 60 && await inbox.count(); i++) await page.waitForTimeout(100);
    assert(await inbox.count() === 0, label + ': the inbox button stays');
    const logged = await page.evaluate(() => JSON.parse(document.getElementById('fixture-log').textContent));
    const again = logged.filter(row => row.path.endsWith('/rerun'));
    assert(again.length === 1 && again[0].body.revision === 2 && again[0].body.request_id, label + ': one rerun from the inbox: ' + JSON.stringify(again));
    await page.locator('#inbox-lumen-chat').getByRole('button', { name: language === 'de' ? 'Antwort kopieren' : 'Copy answer' }).waitFor({ timeout: 10000 });
    await shot(label + '-inbox-after');

    // A card of three steps: on the phone it scrolls with the page alone, not in boxes of its own.
    if (width < 500) {
      await page.goto(origin + '/tests/inbox-chat.html?steps&scenario=preferences&area=preferences');
      await page.evaluate(look => { document.documentElement.dataset.theme = look; }, theme);
      await page.locator('.li-chat-toggle').click();
      await page.locator('#inbox-lumen-chat textarea').fill('Trag die Fristen ein');
      await page.locator('#inbox-lumen-chat .li-chat-composer button').click();
      const card = page.locator('#inbox-lumen-chat .approval-card');
      await card.locator('li').nth(2).waitFor({ timeout: 10000 });
      await page.locator('#inbox-lumen-chat').getByRole('button', { name: language === 'de' ? 'Antwort kopieren' : 'Copy answer' }).waitFor({ timeout: 10000 });
      assert(await card.getByRole('button', { name: language === 'de' ? 'Erlauben' : 'Allow', exact: true }).isEnabled(), label + ': her yes is not ready');
      const fields = await card.locator('li').nth(2).evaluate(el => { const found = []; for (el = el.parentElement; el && el !== document.body && el !== document.documentElement; el = el.parentElement) if (/auto|scroll/.test(getComputedStyle(el).overflowY) && el.scrollHeight > el.clientHeight + 1) found.push(el.classList[0] || el.tagName); return found; });
      assert(!fields.length, label + ': the page is the one field to scroll around the card: ' + fields.join(' | '));
      for (const target of [...await card.locator('li strong').all(), ...await card.locator('.inline-actions button').all()]) {
        await target.scrollIntoViewIfNeeded();
        assert(await target.evaluate(el => { const r = el.getBoundingClientRect(); return el.contains(document.elementFromPoint(r.x + 4, r.y + 4)); }), label + ': a step or button of the inbox card cannot be reached');
      }
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), label + ': the card is wider than the window');
      await shot(label + '-inbox-card');
    }
    results.push(label);
  }
  assert(!errors.length, 'Page errors: ' + errors.join('; '));
  return { passed: true, results };
}
