// No provider, no mailbox. An ended sign-in in the mail view, from a push link and from the notice leads to the new one.
async (page, capture = async () => {}) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const id = '71000000-0000-4000-8000-000000000011';
  const account = { id, title: 'Mein Outlook', address: 'fixture@example.test', username: 'fixture@example.test', auth_provider: 'microsoft', imap_target: '', smtp_target: '', preferences: {}, revision: 1, sign_in_ended: true };
  const notice = { id: 7, task_id: null, title: 'Dein Microsoft-Postfach braucht eine neue Anmeldung', body: '„Mein Outlook“ wird erst nach einer neuen Anmeldung wieder abgeglichen. Alles Bisherige bleibt erhalten.', source_key: 'account-sign-in:mail:' + id + ':1', created: '2026-12-24T09:00:00Z', kind: 'problem', origin: { kind: 'inbox_account', id, item_ref: 'mail' }, source_current: true, resolved: false, read: false, archived: false, snoozed_until: null, state_revision: 1, attention: false, proactive: false };
  // A mailbox of the former Google sign-in and the one notice about it.
  const restingId = '71000000-0000-4000-8000-000000000012';
  const resting = { ...account, id: restingId, title: 'Mein Gmail', address: 'fixture@gmail.com', auth_provider: 'google' };
  const moved = { ...notice, id: 8, title: 'Google wird jetzt anders verbunden', body: 'Betroffen: „Mein Gmail“.', source_key: 'account-sign-in:google-moved', origin: { kind: 'inbox_account', id: restingId, item_ref: 'mail' } };
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname, send = json => route.fulfill({ json });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': test\n\n' });
    if (path === '/api/me') return send({ user: { id: 'test', name: 'Test', email: 'test@example.invalid', csrf: 'synthetic', admin: false }, can_create: true });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/inbox/accounts') return send([account, resting]);
    if (path === '/api/inbox/accounts/' + restingId + '/settings') return send(resting);
    if (path === '/api/services/directory') return send({ redirect: '', may_allow: false, entries: [] });
    if (path === '/api/inbox/accounts/' + id + '/settings') return send(account);
    if (path === '/api/inbox/oauth/providers') return send([{ id: 'microsoft', configured: true, redirect_uri: '' }]);
    if (path === '/api/inbox/preferences') return send({});
    if (path === '/api/conversations') return send({ items: [], next: null });
    // What the server answers for a mailbox whose sign-in has ended.
    if (path === '/api/inbox/accounts/' + id + '/messages') return route.fulfill({ status: 424, json: { detail: 'Die Anmeldung wurde beendet. Unter Inbox → Konten neu anmelden.' } });
    if (path === '/api/inbox/labels') return send({ items: [] });
    if (path === '/api/notifications/feed') return send({ items: [notice, moved], next: null });
    if (path === '/api/notifications/8') return send(moved);
    if (path === '/api/notifications/7') return send(notice);
    return send([]);
  });
  const banner = page.getByText('Die Anmeldung wurde beendet. Dieses Postfach wird erst nach einer neuen Anmeldung wieder abgeglichen.');
  const editor = page.getByText('Die Anmeldung wurde beendet. Melde dich neu an; danach gleicht Lumen von selbst weiter ab.');
  const signIn = page.getByRole('button', { name: 'Mit Microsoft anmelden', exact: true });
  const look = async name => {
    for (const theme of ['graphite', 'atelier']) for (const width of [1440, 390]) {
      await page.setViewportSize({ width, height: 900 });
      await page.evaluate(value => { document.documentElement.dataset.theme = value; return document.fonts.ready; }, theme);
      if (await page.evaluate(() => document.documentElement.scrollWidth > innerWidth)) throw Error('Overflow: ' + name + ' ' + width);
      await capture(name + '-' + theme + '-' + width);
    }
    await page.setViewportSize({ width: 1440, height: 900 });
  };
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  await page.setViewportSize({ width: 1440, height: 900 });

  await page.goto(origin + '/?app=inbox');
  await banner.waitFor();
  await look('mail');
  await page.getByRole('button', { name: 'Neu anmelden', exact: true }).first().click();
  await editor.waitFor();
  await signIn.waitFor();
  await look('editor');

  await page.goto(origin + '/?app=inbox&account=' + id + '&sign_in=mail');
  await editor.waitFor();

  await page.goto(origin + '/?app=notifications');
  await page.getByText(notice.title).first().click();
  await look('notice');
  await page.getByRole('button', { name: 'Neu anmelden', exact: true }).first().click();
  await editor.waitFor();

  await page.goto(origin + '/?app=notifications');
  await page.getByText(moved.title).first().click();
  await page.getByRole('button', { name: 'Neu verbinden', exact: true }).first().click();
  await page.getByText('mit demselben Google-Konto', { exact: false }).waitFor();
  await look('resting-pane');
  if (errors.length) throw Error('Browser error: ' + errors.join(','));
}
