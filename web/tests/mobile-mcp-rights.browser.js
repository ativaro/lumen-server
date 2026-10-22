async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const assert = (ok, message) => { if (!ok) throw Error(message); };
  const id = '60000000-0000-4000-8000-000000000001';
  let areas = ['tasks', 'vault_sync', 'notes'], revision = 1, saves = 0;
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  await page.route('**/api/**', route => {
    const request = route.request(), path = new URL(request.url()).pathname;
    const send = json => route.fulfill({ json });
    if (path === '/api/me') return send({ user: { id: '30000000-0000-4000-8000-000000000001', name: 'Lumen QA', email: 'fixture@example.test', csrf: 'synthetic', admin: false }, can_create: true });
    if (path === '/api/devices') return send([{ id, name: 'Lumen Mobile', kind: 'mobile', capabilities: areas, revoked: false, created: '2026-10-22T10:00:00Z' }]);
    if (path === '/api/managed-devices' || path === '/api/desktop-actions') return send([]);
    if (path === '/api/devices/' + id + '/data-access') {
      if (request.method() === 'PUT') {
        const body = request.postDataJSON();
        assert(body.revision === revision, 'Save must include current revision');
        areas = body.areas; revision++; saves++;
      }
      return send({ areas, revision, revoked: false });
    }
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    return send({});
  });
  await page.goto(origin + '/?app=devices&device=' + id);
  const service = page.getByRole('checkbox', { name: 'Freigegebene Dienstzugänge', exact: true });
  await service.waitFor();
  assert(!await service.isChecked(), 'Existing phone must not be silently opted in');
  assert(!await page.getByRole('checkbox', { name: 'Alle Drive-Dateien', exact: true }).isChecked(), 'Drive opt-out changed');
  await service.check();
  await page.getByRole('button', { name: 'Datenfreigaben speichern', exact: true }).click();
  await page.getByRole('status').filter({ hasText: 'Datenfreigaben gespeichert.' }).waitFor();
  assert(saves === 1 && areas.includes('services') && !areas.includes('drive'), 'Service grant must preserve other choices');
  const images = [];
  for (const theme of ['graphite', 'glass', 'atelier', 'midnight']) for (const width of [1120, 390]) {
    await page.evaluate(t => document.documentElement.dataset.theme = t, theme);
    await page.setViewportSize({ width, height: 1080 });
    await service.scrollIntoViewIfNeeded();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'Horizontal overflow');
    const path = 'ui-mobile-mcp-' + theme + '-' + width + '.png';
    await page.screenshot({ path, fullPage: true, animations: 'disabled' }); images.push(path);
  }
  await service.uncheck();
  await page.getByRole('button', { name: 'Datenfreigaben speichern', exact: true }).click();
  await page.getByRole('status').filter({ hasText: 'Datenfreigaben gespeichert.' }).waitFor();
  assert(saves === 2 && !areas.includes('services') && !areas.includes('drive'), 'Opt-out did not persist');
  assert(errors.length === 0, errors.join('\n'));
  return { passed: true, apiMocked: true, currentRevisionSaves: saves, otherOptOutsPreserved: true, errors, images };
}
