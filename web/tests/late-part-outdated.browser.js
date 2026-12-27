async page => {
  // The Server was updated under an open page: a part that was not fetched yet is gone for it. Only that part is missing:
  // a calm note stands there, what was typed and chosen stays, and the person reloads when it suits them. Shown for the
  // mail being written (its file chooser) and for Lumen Compose (the reader of a PDF result). Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [], asked = [];
  let leaving = true;
  page.on('pageerror', e => errors.push(e.message));
  page.on('dialog', dialog => { asked.push(dialog.type()); void (leaving ? dialog.accept() : dialog.dismiss()); });
  page.setDefaultTimeout(8000);
  const me = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic', admin: false };
  const account = { id: '41000000-0000-4000-8000-000000000001', title: 'Post', address: 'anna@test.invalid', imap_target: 'imap', smtp_target: 'smtp', preferences: {}, revision: 1, connection_error: '' };
  const job = { id: 'c432b55d-1de9-4bd0-bd0a-fa2bc06b0739', title: 'Brief', kind: 'compose_pdf', state: 'completed', result: null, error: null, created: '2026-01-01T00:00:00Z', revision: 1, generation: 1, original_url: '/api/translate/pdf/c432b55d-1de9-4bd0-bd0a-fa2bc06b0739/original', result_url: '' };
  let updated = false, draft = null;
  await page.addInitScript(() => { try { localStorage.setItem('lumen-language', sessionStorage.getItem('test-language') || 'de'); } catch {} });
  // Exactly the parts that load when first needed, built or from the dev server.
  await page.route(/\/(assets\/(inbox-file-picker|pdf-reader)-[^/]*\.(js|css)|src\/(inbox-file-picker|pdf-reader)\.(tsx|css))(\?[^/]*)?$/, route => updated ? route.fulfill({ status: 404, body: '' }) : route.fallback());
  await page.route('**/api/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname, method = request.method();
    const send = (json, status = 200) => route.fulfill({ status, json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: me, can_create: true });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (path === '/api/inbox/accounts') return send([account]);
    if (path === '/api/inbox/preferences') return send({ revision: 0, notify_mail: false, saved_searches: [], templates: [] });
    if (path.startsWith('/api/inbox/drafts') && method !== 'GET') {
      const body = request.postDataJSON();
      draft = { id: '42000000-0000-4000-8000-000000000001', state: 'pending', attachments: [], ...body, revision: (draft?.revision || 0) + 1 };
      return send(draft);
    }
    if (path.startsWith('/api/inbox/drafts/')) return send(draft);
    if (path === '/api/inbox/drafts') return send(draft ? [draft] : []);
    if (path === '/api/inbox/accounts/' + account.id + '/messages') return send({ messages: [], folders: [{ id: 'INBOX', name: 'INBOX' }], before: null });
    if (path === '/api/translate/pdf') return send([job]);
    if (path === '/api/translate/pdf/' + job.id) return send(job);
    if (path.endsWith('/original')) return route.fulfill({ contentType: 'application/pdf', body: '%PDF-1.4\n%%EOF' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions', '/api/acts'].includes(path)) return send([]);
    return send({ items: [], next: null });
  });
  const note = page.locator('.part-missing');
  const words = { de: { later: 'Später', reload: 'Neu laden' }, en: { later: 'Later', reload: 'Reload' } };

  for (const [language, width] of [['de', 1280], ['en', 375]]) {
    const word = words[language];
    const label = language === 'de' ? { compose: 'Neue Nachricht', to: 'Empfänger', subject: 'Betreff', attach: 'Anhängen' } : { compose: 'New message', to: 'Recipients', subject: 'Subject', attach: 'Attach' };
    updated = false; draft = null;
    await page.setViewportSize({ width, height: 800 });
    await page.goto(origin + '/?app=inbox');
    await page.evaluate(value => { sessionStorage.setItem('test-language', value); localStorage.clear(); }, language);
    await page.reload();
    await page.getByRole('button', { name: label.compose }).first().click();
    const to = page.getByRole('combobox', { name: label.to }).or(page.getByRole('textbox', { name: label.to })).first();
    const subject = page.getByRole('textbox', { name: label.subject });
    await to.fill('ben@test.invalid');
    await subject.fill('Quitten');
    const body = page.locator('.li-compose [contenteditable="true"]').first();
    await body.fill('Die Quitten sind reif.');
    const attach = page.getByRole('button', { name: label.attach });
    // The address turns into a chip once the field is left, so the whole of the writing area is asked for it.
    const kept = async why => {
      const shown = [await page.locator('.li-compose').innerText(), await subject.inputValue(), await body.innerText()];
      assert(shown[0].includes('ben@test.invalid') && shown[1] === 'Quitten' && shown[2].trim() === 'Die Quitten sind reif.', why + ': ' + JSON.stringify(shown));
    };
    updated = true;
    await attach.click();
    await note.waitFor();
    await kept('The mail stays as typed');
    await note.getByRole('button', { name: word.later, exact: true }).click();
    await note.waitFor({ state: 'detached' });
    await kept('The mail stays after "later"');
    await attach.click();
    await note.getByRole('button', { name: word.reload, exact: true }).waitFor();
  }

  updated = false;
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.evaluate(() => sessionStorage.setItem('test-language', 'de'));
  await page.goto(origin + '/?app=translate');
  const text = page.getByRole('textbox', { name: 'Text', exact: true });
  await text.fill('Guten Morgen, die Quitten sind reif.');
  // Before the click: the page may open the one document by itself, and would fetch the part right away.
  updated = true;
  await page.getByRole('button', { name: 'PDF-Dokument', exact: true }).click();
  await page.getByLabel('Dokumentauftrag auswählen').selectOption(job.id);
  await note.first().waitFor();
  await page.getByRole('button', { name: 'Text', exact: true }).click();
  assert(await text.inputValue() === 'Guten Morgen, die Quitten sind reif.', 'The typed text stays');
  // Reloading loses what is typed and not saved, so the browser asks first, whoever reloads.
  asked.length = 0;
  leaving = false;
  await page.evaluate(() => location.reload());
  await page.waitForTimeout(500);
  assert(asked.includes('beforeunload'), 'A reload with typed words asks first: ' + JSON.stringify(asked));
  assert(await text.inputValue() === 'Guten Morgen, die Quitten sind reif.', 'Staying keeps the words');
  assert(errors.length === 0, 'No runtime errors: ' + errors.join('; '));
  await page.unrouteAll({ behavior: 'ignoreErrors' });
}
