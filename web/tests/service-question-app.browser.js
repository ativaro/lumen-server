async (page, screenshot) => {
  // A connected service asks in the middle of an app's call. The app here is the notification view: its own „Gelesen“
  // button stands for any write of any app, which does nothing for the card. Her click shows it at once and her answer
  // repeats the very same request; background work opens it from its Mitteilung. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [], sent = [];
  const anna = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic', admin: false };
  const later = '50000000-0000-4000-8000-000000000002';
  const card = id => ({ id, title: '„Post“ fragt nach', code: 'markdown', body: 'Move this message to the trash?',
    lines: [{ label: 'Aufruf', text: 'trash_message' }, { label: 'message', text: 'Stand vom Dienstag' },
      { label: 'Move to trash?', text: '', field: { at: 0, name: 'approval_choice', type: 'choice', label: 'Move to trash?', required: true, options: [
        { value: 'ALLOW_ONCE', label: 'Allow once' }, { value: 'DENY_ONCE', label: "Don't allow" }] } }],
    note: 'Die Frage stammt vom Dienst, nicht von Lumen. Ohne deine Antwort bleibt der Aufruf aus.' });
  const stamp = new Date().toISOString();
  const row = (id, more) => ({ id, task_id: null, title: 'Stand vom Dienstag', body: 'Der Zement ist angekommen.', created: stamp, updated: stamp,
    kind: 'message', resolved: false, read: false, archived: false, snoozed_until: null, state_revision: 1, attention: false, proactive: false, ...more });
  const waiting = row(2, { title: '„Post“ fragt nach', source_key: 'service-question:' + later, kind: 'decision', attention: true,
    body: 'Lumen wartet auf deine Antwort, bevor es weitermacht. Ohne sie bleibt der Aufruf aus. Offen bis 31.12.2026 um 14:00.',
    origin: { kind: 'service_question', id: later } });
  let asking = true, questions = 0;
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => localStorage.setItem('lumen-language', new URLSearchParams(location.search).get('lang') || 'de'));
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const send = (json, status = 200) => route.fulfill({ status, json });
    if (method === 'POST' && (path === '/api/notifications/1' || path.startsWith('/api/service-questions/'))) sent.push([path, request.postData()]);
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/notifications/count') return send({ unread: 2, next_change: null });
    if (path === '/api/notifications/feed') return send({ items: [row(1), waiting], next: null });
    if (path === '/api/notifications/2') return send(waiting);
    if (path === '/api/notifications/1') {
      // As the server answers while the service's question is open (`service_questions::carry`).
      if (asking) return send({ detail: 'Der Dienst fragt nach. Bis zu deiner Antwort ist nichts ausgeführt.', question: card('50000000-0000-4000-8000-00000000001' + ++questions) }, 428);
      asking = true;
      return send(row(1, { read: true, state_revision: 2 }));
    }
    if (path.startsWith('/api/service-questions/')) {
      if (method === 'GET') return send(card(path.split('/').at(-1)));
      const allow = request.postDataJSON().allow;
      if (allow) asking = false;
      return send({ state: allow ? 'answered' : 'declined' });
    }
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: {}, enabled: false, revision: 0 });
    if (path === '/api/calendar/overview') return send([]);
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/acts', '/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions'].includes(path)) return send([]);
    return send({});
  });
  const dialog = page.locator('dialog.service-question'), box = dialog.locator('.approval-card');
  const results = {};
  for (const lang of ['de', 'en']) {
    const words = lang === 'de'
      ? { read: 'Gelesen', send: 'Antwort senden', later: 'Nicht jetzt', close: 'Schließen', review: 'Anfrage prüfen', not: 'Nicht ausgeführt.' }
      : { read: 'Read', send: 'Send answer', later: 'Not now', close: 'Close', review: 'Review request', not: 'Not done.' };
    const click = page.locator('.notification-card').filter({ hasText: 'Der Zement' }).locator('.notification-state-actions button').first();
    await page.setViewportSize({ width: 1440, height: 900 });
    await page.goto(origin + '/?app=notifications&lang=' + lang);
    await click.waitFor();

    // Her click: the same card at once, over the app.
    sent.length = 0;
    await click.click();
    await box.waitFor();
    assert(await box.getByRole('heading').innerText() === '„Post“ fragt nach', lang + ': the card of the question');
    assert(await box.locator('input:checked').count() === 0, lang + ': nothing chosen for her');
    for (const theme of ['atelier', 'graphite']) for (const size of [{ width: 1440, height: 900 }, { width: 390, height: 780 }]) {
      await page.setViewportSize(size);
      await page.evaluate(value => { document.documentElement.dataset.theme = value; }, theme);
      await page.evaluate(() => document.fonts.ready);
      const fits = await dialog.evaluate(el => { const r = el.getBoundingClientRect(); return r.left >= 0 && r.right <= innerWidth && el.scrollWidth <= el.clientWidth; });
      assert(fits, lang + ' ' + theme + ' ' + size.width + ': the card fits');
      await screenshot?.(lang + '-' + theme + '-' + size.width);
    }
    await page.setViewportSize({ width: 1440, height: 900 });
    await box.getByRole('radio', { name: 'Allow once' }).check();
    await box.getByRole('button', { name: words.send, exact: true }).dblclick();
    await dialog.waitFor({ state: 'detached' });
    await page.waitForTimeout(300);
    assert(sent.map(([path]) => path.replace(/[^/]+$/, '')).join(' ') === '/api/notifications/ /api/service-questions/ /api/notifications/', lang + ': one answer, one repeat: ' + JSON.stringify(sent));
    assert(sent[0][1] === sent[2][1] && sent[1][1] === JSON.stringify({ allow: true, values: [{ approval_choice: 'ALLOW_ONCE' }] }), lang + ': the very same request: ' + JSON.stringify(sent));
    assert(await page.locator('.notification-center .error').count() === 0, lang + ': her click went through');

    // „Nicht jetzt“ answers and repeats nothing.
    sent.length = 0;
    await click.click();
    await box.getByRole('button', { name: words.later, exact: true }).click();
    await page.getByRole('alert').filter({ hasText: words.not }).waitFor();
    assert(sent.length === 2 && sent[1][1] === JSON.stringify({ allow: false }), lang + ': ' + JSON.stringify(sent));

    // Putting it away (Escape) says nothing at all: the question stays open.
    sent.length = 0;
    await click.click();
    await box.waitFor();
    await page.keyboard.press('Escape');
    await dialog.waitFor({ state: 'detached' });
    await page.getByRole('alert').filter({ hasText: words.not }).waitFor();
    assert(sent.length === 1, lang + ': ' + JSON.stringify(sent));

    // Background work: her Mitteilung opens the same card.
    sent.length = 0;
    await page.locator('.notification-card').filter({ hasText: 'Post' }).getByRole('button', { name: words.review }).click();
    await box.waitFor();
    await dialog.getByRole('button', { name: words.close, exact: true }).waitFor();
    await box.getByRole('radio', { name: 'Allow once' }).check();
    await box.getByRole('button', { name: words.send, exact: true }).click();
    await dialog.waitFor({ state: 'detached' });
    assert(sent.length === 1 && sent[0][0] === '/api/service-questions/' + later, lang + ': ' + JSON.stringify(sent));

    // So does the address a push message opens.
    await page.goto(origin + '/?app=notifications&notice=2&action=review&lang=' + lang);
    await box.waitFor();
    await dialog.getByRole('button', { name: words.close, exact: true }).click();
    await dialog.waitFor({ state: 'detached' });
    asking = true;
    results[lang] = 'ok';
  }
  assert(!errors.length, 'page errors: ' + errors.join(' | '));
  return results;
}
