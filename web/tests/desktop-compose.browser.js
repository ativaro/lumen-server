async page => {
  const assert = (ok, message) => { if (!ok) throw Error(message); };
  const origin = new URL(page.url()).origin, calls = [], errors = [], dialogs = [];
  const actor = '74000000-0000-4000-8000-000000000001';
  const device = '74000000-0000-4000-8000-000000000002';
  const text = 'Bitte sende mir die Unterlagen zum Workshop.';
  let status = 200, account = actor, app = 'compose';
  page.setDefaultTimeout(12000);
  page.on('pageerror', error => errors.push(error.message));
  page.on('dialog', async dialog => { dialogs.push(dialog.type()); await dialog.dismiss(); });
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  await page.route('**/api/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname;
    calls.push({ path, method: request.method(), authorization: Boolean(request.headers().authorization) });
    if (path === '/api/me' && request.method() === 'GET') {
      return route.fulfill({ status, json: status === 200 ? {
        user: { id: account, device_id: device, device_kind: 'desktop', desktop_app: app,
          capabilities: ['translate'], name: 'Alex', email: 'compose@test.invalid', admin: false, csrf: 'fixture' },
        can_create: false,
      } : { detail: 'Anmeldung erforderlich.' } });
    }
    return route.fulfill({ status: 403, json: { detail: 'Fixture: dieser Appweg bleibt gesperrt.' } });
  });
  const isolated = async () => {
    assert(calls.every(call => call.path === '/api/me' && call.method === 'GET' && !call.authorization),
      'Compose requested a write, global service, or native Authorization');
    assert(await page.locator('.server-nav,.panorama-apps,.panorama-rail,.account-menu,.statusbar,.conversation-page-host').count() === 0,
      'Embedded Compose mounted global navigation or a conversation consumer');
    assert(await page.evaluate(() => typeof window.qt === 'undefined' && typeof window.QWebChannel === 'undefined'),
      'A renderer/native bridge is present');
    const url = new URL(page.url());
    assert([...url.searchParams.keys()].every(key => ['app', 'presentation'].includes(key)) && !url.hash,
      'Unexpected credential/object query in app URL');
  };
  await page.goto(origin + '/?app=translate&presentation=desktop');
  await page.getByRole('heading', { name: 'Lumen Compose', exact: true }).waitFor();
  const input = page.getByRole('textbox', { name: 'Text', exact: true });
  const submit = page.getByRole('button', { name: 'Mit Lumen bearbeiten', exact: true });
  await input.fill(text);
  assert(await submit.isDisabled(), 'Read-only Compose session enables the closed job path');
  for (const mode of ['Umformulieren', 'Korrigieren', 'Übersetzen']) {
    const button = page.getByRole('button', { name: mode, exact: true });
    await button.click();
    assert(await button.getAttribute('aria-pressed') === 'true', 'Existing mode selection failed: ' + mode);
    assert(await input.inputValue() === text, 'Mode selection discarded the draft');
    assert(await submit.isDisabled(), 'Mode selection enables a closed job path');
    assert(await page.getByRole('combobox', { name: 'Zielsprache', exact: true }).count() === (mode === 'Übersetzen' ? 1 : 0),
      'Existing language field differs from selected mode');
  }
  await page.getByRole('button', { name: 'Übersetzen', exact: true }).focus();
  await page.keyboard.press('Tab');
  assert(await page.getByRole('button', { name: 'Umformulieren', exact: true }).evaluate(node => node === document.activeElement),
    'Keyboard navigation does not follow the existing modes');
  assert(await page.evaluate(() => {
    const style = getComputedStyle(document.activeElement);
    return style.outlineStyle !== 'none' || style.boxShadow !== 'none';
  }), 'Keyboard focus is not visible');
  const images = [], measurements = [];
  for (const theme of ['graphite', 'atelier']) for (const width of [1000, 640]) {
    await page.evaluate(theme => { document.documentElement.dataset.theme = theme; }, theme);
    await page.setViewportSize({ width, height: 720 });
    await page.evaluate(() => document.fonts.ready);
    const measure = await page.evaluate(() => {
      const heading = document.querySelector('.page-title h1'), content = document.querySelector('.embedded-app .content');
      const title = getComputedStyle(heading), area = getComputedStyle(content), body = getComputedStyle(document.body);
      return { width: innerWidth, height: innerHeight, horizontalOverflow: document.documentElement.scrollWidth > innerWidth,
        titleSize: title.fontSize, titleWeight: title.fontWeight, padding: area.padding,
        panelPadding: getComputedStyle(document.querySelector('.translate-columns .panel')).padding,
        background: body.backgroundColor, text: body.color, font: body.fontFamily,
        productionFontLoaded: [...document.fonts].some(font => font.family.replaceAll('"', '') === 'DM Sans' && font.weight === '400' && font.status === 'loaded') };
    });
    assert(!measure.horizontalOverflow && measure.productionFontLoaded, 'Layout/font failure: ' + theme + ' ' + width);
    assert(measure.titleSize === '26px', 'Shared Panorama heading size drifted');
    assert(measure.padding === (width < 760 ? '16px' : '24px'), 'Shared embedded spacing drifted');
    await isolated();
    const path = 'output/playwright/desktop-compose/compose-' + theme + '-' + width + '.png';
    await page.screenshot({ path, fullPage: true, animations: 'disabled' });
    images.push(path); measurements.push({ theme, ...measure });
  }
  status = 503;
  await page.getByRole('status').filter({ hasText: 'Verbindung unterbrochen' }).waitFor();
  assert(await input.inputValue() === text && await submit.isDisabled(), 'Interruption changes draft or job gate');
  status = 200;
  await page.getByRole('status').filter({ hasText: 'Verbindung unterbrochen' }).waitFor({ state: 'detached' });
  assert(await input.inputValue() === text && await submit.isDisabled(), 'Metadata reconnect changes draft or job gate');
  await input.fill('');
  status = 403;
  await page.getByRole('alert').filter({ hasText: 'Anmeldung erforderlich.' }).waitFor();
  assert(await page.locator('.translate-columns,input[type=password]').count() === 0, 'Revocation retains app or enables login');
  status = 200;
  await page.reload(); await page.getByRole('heading', { name: 'Lumen Compose', exact: true }).waitFor();
  account = '74000000-0000-4000-8000-000000000003';
  await page.getByRole('alert').filter({ hasText: 'Anmeldung erforderlich.' }).waitFor();
  assert(await page.locator('.translate-columns').count() === 0, 'Account change retains previous Compose UI');
  account = actor; app = 'notes'; await page.reload();
  await page.getByRole('alert').filter({ hasText: 'Anmeldung erforderlich.' }).waitFor();
  await isolated();
  assert(!errors.length && !dialogs.length, 'Page errors or unexpected dialogs: ' + [...errors, ...dialogs].join('; '));
  return { passed: true, apiMocked: true, actualComponent: 'web/src/translate.tsx', readonly: true,
    jobS2Closed: true, nativeHostOrRealAuthTested: false, images, measurements, apiCalls: calls };
}
