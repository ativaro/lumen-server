async page => {
  // Settings → „Outlook und Microsoft 365“: the steps with the server's own redirect address, the two fields, removing,
  // and the server setting that goes first. Light and dark, wide and narrow. Mocked API, nothing leaves the machine.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  const pictures = 'output/playwright';
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (ok, label) => { if (!ok) throw Error(label); };
  const errors = [], writes = [];
  const person = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic', admin: true };
  const redirect = 'https://lumen.example.test/api/inbox/oauth/callback/microsoft';
  let entered = null, server = false;
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/api/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname, method = request.method();
    const send = json => route.fulfill({ json });
    if (path === '/api/inbox/oauth/providers') return send([{ id: 'microsoft', configured: server || !!entered, redirect_uri: redirect, server_setting: server, client_id: entered }]);
    if (path === '/api/inbox/oauth/providers/microsoft') {
      const body = method === 'PUT' ? request.postDataJSON() : null;
      writes.push([method, body]);
      entered = body ? body.client_id : null;
      return send({});
    }
    if (path === '/api/me') return send({ user: person, can_create: true });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'graphite' }, enabled: false, revision: 0 });
    if (path === '/api/notifications/count') return send({ unread: 0, next_change: null });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    return send({});
  });
  const main = page.locator('#main-content');
  const button = name => main.getByRole('button', { name, exact: true });
  const wide = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const address = origin + '/?app=settings&section=microsoft';

  await page.setViewportSize({ width: 1280, height: 1100 });
  await page.goto(address);
  await main.getByText('Noch nicht eingerichtet.', { exact: false }).waitFor();
  assert(await main.getByLabel('Rücksprungadresse').inputValue() === redirect, 'The redirect address of the server is shown');
  for (const theme of ['atelier', 'graphite']) {
    for (const [label, size] of [['breit', { width: 1280, height: 1100 }], ['handy', { width: 390, height: 1500 }]]) {
      await page.setViewportSize(size);
      await page.evaluate(id => localStorage.setItem('lumen-appearance', id), theme);
      await page.reload();
      await button('Speichern').waitFor();
      assert(await wide() <= 0, 'No sideways scroll ' + theme + ' ' + label);
      await page.waitForTimeout(400);
      await page.screenshot({ path: pictures + '/microsoft-' + theme + '-' + label + '.png', fullPage: true });
    }
  }
  await page.setViewportSize({ width: 1280, height: 1100 });
  // Both fields are wanted.
  await button('Speichern').click();
  assert(writes.length === 0, 'Nothing is sent without the values');
  await main.getByLabel('Anwendungs-ID (Client)').fill('00000000-aaaa-bbbb-cccc-000000000001');
  await main.getByLabel('Geheimer Clientschlüssel (Wert)').fill('synthetic~secret_value');
  await button('Speichern').click();
  await main.getByText('Gespeichert.', { exact: true }).waitFor();
  assert(writes.length === 1 && writes[0][0] === 'PUT' && writes[0][1].client_id.endsWith('001') && writes[0][1].client_secret === 'synthetic~secret_value', 'What was entered is sent');
  // Nothing that was not tried is promised.
  await main.getByText('Ob sie stimmen, siehst du', { exact: false }).waitFor();
  await main.getByText('Dann trägst du hier einen neuen ein.', { exact: false }).waitFor();
  assert(await main.getByLabel('Anwendungs-ID (Client)').inputValue() === entered && await main.getByLabel('Geheimer Clientschlüssel (Wert)').inputValue() === '', 'The ID stays, the secret does not');
  // The settings scroll inside the page: the sentence on top is what the picture is for.
  await main.getByText('Ob sie stimmen, siehst du', { exact: false }).scrollIntoViewIfNeeded();
  await page.screenshot({ path: pictures + '/microsoft-eingerichtet.png', fullPage: true });
  page.once('dialog', dialog => void dialog.accept());
  await button('Entfernen').click();
  await main.getByText('Entfernt.', { exact: true }).waitFor();
  assert(writes[1][0] === 'DELETE' && await button('Entfernen').count() === 0, 'Removed again');
  // The server setting goes first: steps stay, no dead fields.
  server = true;
  await page.reload();
  await main.getByText('Die Angaben stehen in der Servereinstellung.', { exact: false }).waitFor();
  assert(await main.locator('input[name=client_id]').count() === 0 && await main.getByLabel('Rücksprungadresse').inputValue() === redirect, 'No fields under a server setting');
  await main.getByText('Dann gehört ein neuer in die Servereinstellung.', { exact: false }).waitFor();
  assert(await main.getByText('Dann trägst du hier', { exact: false }).count() === 0, 'No step names a field that is not there');
  assert(errors.length === 0, errors.join('\n'));
}
