async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const assert = (ok, message) => { if (!ok) throw Error(message); };
  const errors = [], writes = [], requests = [], images = [];
  let desktop = false;
  page.on('pageerror', error => errors.push(error.message));
  page.on('response', response => {
    if (/\.woff2?(?:\?|$)/.test(response.url()) && response.status() >= 400) errors.push('Font response ' + response.status());
  });
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  await page.route('**/api/**', route => {
    const request = route.request(), path = new URL(request.url()).pathname;
    requests.push(path);
    if (!['GET', 'HEAD'].includes(request.method())) writes.push(request.method() + ' ' + path);
    const send = json => route.fulfill({ json });
    if (path === '/api/me') return send({ user: {
      id: '30000000-0000-4000-8000-000000000001', name: 'Lumen QA', email: 'fixture@example.test', csrf: 'synthetic', admin: false,
      ...(desktop ? { desktop_app: 'code', capabilities: ['code'], device_id: '60000000-0000-4000-8000-000000000001' } : {}),
    }, can_create: true });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/chats') return send({ chats: [], names: {} });
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/notifications/count') return send({ unread: 0, next_change: null });
    if (path === '/api/automation-budget') return send({ used: 0, limit: 1000000, revision: 0 });
    if (path === '/api/persona') return send({ profile: { preset: '', traits: {}, note: '' }, revision: 0, presets: [], fields: [] });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'graphite' }, enabled: false, revision: 0 });
    if (path === '/api/notifications/preferences') return send({ proactive_push: false, revision: 0 });
    if (path === '/api/conversations' || path === '/api/code-library') return send({ items: [], next: null });
    if (path === '/api/project-collections') return send({ items: [], next_offset: null });
    if (path === '/api/notifications') return send({ items: [], next: null, unread: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/tasks', '/api/routines', '/api/services', '/api/documents', '/api/devices', '/api/managed-devices', '/api/desktop-actions', '/api/vault/assistant/requests', '/api/vault/assistant/catalogue'].includes(path)) return send([]);
    return send({});
  });

  await page.setViewportSize({ width: 1440, height: 1080 });
  await page.goto(origin + '/?app=routines');
  const main = page.locator('#main-content');
  await main.getByRole('heading', { name: 'Routinen', exact: true }).waitFor();
  assert(await page.evaluate(async () => { await document.fonts.ready; return [...document.fonts].every(font => font.status !== 'error'); }), 'App typography failed to load');
  const global = page.getByRole('navigation', { name: 'Hauptnavigation', exact: true });
  const globalLabels = (await global.getByRole('button').allTextContents()).map(text => text.trim());
  assert(!globalLabels.includes('Geräte'), 'Devices belong in Settings');
  assert(!globalLabels.includes('Routinen'), 'Routinen must not be a separate global app');
  assert(await global.getByRole('button', { name: 'Code & Automation', exact: true }).getAttribute('aria-current') === 'page', 'Routinen deep link must select Code & Automation');
  const code = main.getByRole('navigation', { name: 'Code & Automation', exact: true });
  assert(await code.getByRole('button', { name: 'Routinen', exact: true }).getAttribute('aria-current') === 'page', 'Routinen section not selected');
  await code.getByRole('button', { name: 'Sammlung', exact: true }).click();
  await main.getByRole('heading', { name: 'Automationen', exact: true }).waitFor();
  assert(new URL(page.url()).searchParams.get('app') === 'code', 'Sammlung route changed');
  assert(await main.getByRole('navigation', { name: 'Sammlungsbereiche', exact: true }).getByRole('button', { name: 'Zeitpläne & Routinen', exact: true }).count()===0, 'Duplicate routine navigation');
  await code.getByRole('button', { name: 'Routinen', exact: true }).focus();
  await page.keyboard.press('Enter');
  await main.getByRole('heading', { name: 'Routinen', exact: true }).waitFor();
  await page.goBack();
  await main.getByRole('heading', { name: 'Automationen', exact: true }).waitFor();
  await page.goForward();
  await main.getByRole('heading', { name: 'Routinen', exact: true }).waitFor();
  assert(await main.getByRole('button', { name: 'Neue Routine', exact: true }).isVisible(), 'Routine creation became unreachable');

  await page.getByRole('button', { name: 'Einstellungen', exact: true }).click();
  await main.getByRole('navigation', { name: 'Einstellungsgruppen', exact: true }).getByRole('button', { name: 'Verbindungen und Geräte', exact: true }).click();
  await main.getByRole('navigation', { name: 'Einstellungen', exact: true }).getByRole('button', { name: 'Geräte', exact: true }).click();
  await main.getByRole('heading', { name: 'Deine Geräte.', exact: true }).waitFor();
  assert(await main.locator('.settings-layout').isVisible(), 'Devices must open inside Settings');
  assert(await global.isVisible(), 'Settings must keep the app navigation available');
  await page.locator('.server-nav .panorama-menu').click();
  const overflow = page.getByRole('navigation', { name: 'Alle Apps', exact: true });
  assert(await overflow.getByRole('button', { name: 'Geräte', exact: true }).count() === 0, 'Devices returned as a standalone app');
  assert(await overflow.getByRole('button', { name: 'Routinen', exact: true }).count() === 0, 'Overflow resurrects separate Routinen');
  assert(await page.locator('.panorama-rail-footer').getByRole('button', { name: 'Geräte', exact: true }).count() === 0, 'Devices footer duplicates primary entry');
  await page.locator('.app-catalog-link').click();
  await main.getByRole('heading', { name: 'Deine Apps', exact: true }).waitFor();
  assert(await main.locator('.server-apps').getByRole('button', { name: /^Geräte/ }).count() === 0, 'Device settings must not duplicate an app');
  assert(await main.locator('.server-apps').getByRole('button', { name: /^Routinen/ }).count() === 0, 'Catalogue resurrects separate Routinen');

  await page.goto(origin + '/?app=routines');
  await main.getByRole('heading', { name: 'Routinen', exact: true }).waitFor();
  for (const theme of ['graphite', 'glass', 'atelier', 'midnight']) for (const width of [1440, 390]) {
    await page.evaluate(t => document.documentElement.dataset.theme = t, theme);
    await page.setViewportSize({ width, height: 1080 });
    assert(await global.getByRole('button', { name: 'Code & Automation', exact: true }).isVisible(), 'Active app hidden at ' + width);
    assert(await code.getByRole('button', { name: 'Routinen', exact: true }).isVisible(), 'Internal Routinen hidden at ' + width);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'Horizontal overflow in ' + theme + '/' + width);
    const path = 'output/playwright/code-navigation-' + theme + '-' + width + '.png';
    await page.screenshot({ path, fullPage: true, animations: 'disabled' }); images.push(path);
  }
  await page.locator('.server-nav .panorama-menu').click();
  await overflow.getByRole('button', { name: 'Code & Automation', exact: true }).click();
  await main.getByRole('heading', { name: 'Automationen', exact: true }).waitFor();

  const adaptive = [];
  for (const width of [320, 390, 1024, 1440, 1920, 2560]) {
    await page.setViewportSize({ width, height: 1080 });
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    const geometry = await global.evaluate(nav => {
      const current = nav.querySelector('[aria-current]'), icon = current.querySelector('.lumen-app-icon');
      return { widths: [...nav.querySelectorAll('button')].filter(b=>!b.hidden).map(b=>b.getBoundingClientRect().width),
        font: parseFloat(getComputedStyle(current).fontSize), icon: icon.getBoundingClientRect().width,
        height: current.getBoundingClientRect().height, overflow: document.documentElement.scrollWidth > innerWidth };
    });
    assert(!geometry.overflow && geometry.font >= 14 && geometry.icon >= 23 && geometry.height === 44 && new Set(geometry.widths).size === 1, 'Navigation became too small: ' + JSON.stringify({ width, ...geometry }));
    assert(width !== 2560 || geometry.widths.length === 10, 'Wide header should show every app');
    adaptive.push({ width, ...geometry });
    if ([1440, 2560].includes(width)) await page.screenshot({ path: 'output/playwright/navigation-roomy-' + width + '.png', fullPage: true, animations: 'disabled' });
  }

  desktop = true;
  const beforeDesktop = requests.length;
  await page.goto(origin + '/?app=code&presentation=desktop');
  await main.getByRole('heading', { name: 'Automationen', exact: true }).waitFor();
  assert(await page.getByRole('navigation', { name: 'Hauptnavigation', exact: true }).count() === 0, 'Embedded app gained a global app bar');
  assert(await main.getByRole('navigation', { name: 'Code & Automation', exact: true }).count() === 0, 'Embedded Code gained unauthorized standalone Routines');
  await main.getByRole('navigation', { name: 'Sammlungsbereiche', exact: true }).getByRole('button', { name: 'Werkzeuge', exact: true }).click();
  await main.getByRole('heading', { name: 'Werkzeuge', exact: true }).waitFor();
  assert(!requests.slice(beforeDesktop).includes('/api/routines'), 'Embedded Code called a route outside its authorized app capability');
  assert(writes.length === 0, 'Navigation unexpectedly wrote data: ' + writes.join(', '));
  assert(errors.length === 0, errors.join('\n'));
  return { passed: true, apiMocked: true, legacyDeepLink: true, keyboardAndHistory: true, devicesInSettings: true, noGlobalRoutines: true, desktopCapabilityUnchanged: true, browserCases: images.length, adaptive, writes, errors, images };
}
