async page => {
  const assert = (ok, message) => { if (!ok) throw Error(message); };
  const origin = new URL(page.url()).origin, calls = [], errors = [], dialogs = [];
  const actor = '74000000-0000-4000-8000-000000000001';
  const device = '74000000-0000-4000-8000-000000000002';
  const text = 'Bitte sende mir die Unterlagen zum Workshop.';
  let status = 200, account = actor, app = 'compose', writable = false, submitStatus = 200, readStatus = 200, lastTask, waiting;
  const taskId = '74000000-0000-4000-8000-000000000004';
  page.setDefaultTimeout(12000);
  page.on('pageerror', error => errors.push(error.message));
  page.on('dialog', async dialog => { dialogs.push(dialog.type()); await dialog.dismiss(); });
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  await page.route('**/api/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname;
    calls.push({ path, method: request.method(), authorization: Boolean(request.headers().authorization),
      body: request.method() === 'POST' ? request.postDataJSON() : undefined });
    if (path === '/api/me' && request.method() === 'GET') {
      return route.fulfill({ status, json: status === 200 ? {
        user: { id: account, device_id: device, device_kind: 'desktop', desktop_app: app,
          capabilities: ['translate'], name: 'Alex', email: 'compose@test.invalid', admin: false, csrf: 'fixture' },
        can_create: writable,
      } : { detail: 'Anmeldung erforderlich.' } });
    }
    if (writable && path === '/api/translate' && request.method() === 'POST') {
      lastTask = {id:taskId, state:'queued', revision:1, result:null, kind:'text_transform'};
      return route.fulfill({ status:submitStatus, json:submitStatus === 200 ? lastTask : {detail:'Synthetic delivery uncertainty'} });
    }
    if (writable && path === '/api/tasks/' + taskId && request.method() === 'GET') {
      return route.fulfill({ status:readStatus, json:readStatus === 200 ? {...lastTask, state:'completed',
        result:'Synthetic result [file](/api/files/forbidden/content)', artifact_id:'forbidden'} : {detail:'Synthetic read revoked'},
        ...(waiting ? { json:{...lastTask, state:'running', engine_trace:{provider:waiting}} } : {}) });
    }
    if (path === '/api/desktop/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    return route.fulfill({ status: 403, json: { detail: 'Fixture: dieser Appweg bleibt gesperrt.' } });
  });
  const session = call => call.method === 'GET' && ['/api/me', '/api/desktop/events/stream'].includes(call.path);
  const isolated = async () => {
    assert(calls.every(call => !call.authorization && (session(call) ||
      (writable && ((call.path === '/api/translate' && call.method === 'POST') || (call.path === '/api/tasks/' + taskId && call.method === 'GET'))))),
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
  assert(calls.every(session), 'Read-only case made a job request');
  app = 'compose'; writable = true; await page.reload();
  await page.getByRole('heading', {name:'Lumen Compose', exact:true}).waitFor();
  for (const mode of ['Übersetzen', 'Umformulieren', 'Korrigieren']) {
    await page.getByRole('button', {name:mode, exact:true}).click();
    await input.fill(text + ' ' + mode);
    await submit.click();
    await page.locator('.translation-result .answer').filter({hasText:'Synthetic result'}).waitFor();
    assert(await page.getByRole('button', {name:'Auftrag öffnen', exact:true}).count() === 0 &&
      await page.locator('.translation-result a').count() === 0, 'Embedded result exposed a generic task or file action');
  }
  const posts = calls.filter(call => call.path === '/api/translate');
  assert(posts.length === 3 && new Set(posts.map(call => call.body.idempotency_key)).size === 3,
    'Distinct confirmed input did not use one operation key per request');
  assert(posts.map(call => call.body.mode).join(',') === 'translate,rewrite,correct', 'Existing modes changed request semantics');
  submitStatus = 503;
  await input.fill('Delivery confirmation lost'); await submit.click();
  await page.getByRole('alert').filter({hasText:'Die Bestätigung ist unklar.'}).waitFor();
  assert(await submit.isDisabled() && await input.inputValue() === 'Delivery confirmation lost', 'Uncertain delivery did not retain draft and stop sends');
  await input.fill('Changed uncertain input');
  await page.getByRole('button', {name:'Umformulieren', exact:true}).click();
  await page.waitForTimeout(1700);
  assert(await submit.isDisabled() && calls.filter(call => call.path === '/api/translate').length === 4,
    'Uncertain delivery generated another operation or retry');
  submitStatus = 200; readStatus = 403;
  // The page asks before a reload while text stands in it, and not a moment after the field was emptied.
  await input.fill(''); await page.reload();
  await page.getByRole('heading', {name:'Lumen Compose', exact:true}).waitFor();
  await input.fill('Known ID subsequently revoked'); await submit.click();
  await page.getByRole('alert').filter({hasText:'Synthetic read revoked'}).waitFor();
  assert(await page.locator('.translation-result .answer').count() === 0 && await submit.isDisabled(), 'Revoked known ID retained result or send authority');
  // While the model does not answer, the running task says why and when it is asked again: a sentence the server marks
  // as Lumen's own stands as itself, the provider's words as theirs (engine_trace.provider).
  readStatus = 200;
  const away = 'Dein Rechner ist gerade nicht erreichbar. Ist er an, sieh in Lumen Desktop unter „Befehle auf diesem Rechner“ nach dem Haken für das KI-Modell.';
  for (const [name, note, said] of [['pc', {quote:null, lumen:away}, away], ['anbieter', {quote:'Overloaded'}, 'Der Modellanbieter schreibt: „Overloaded“']]) {
    waiting = {state:'waiting', until:new Date(Date.now() + 120000).toISOString(), ...note};
    await input.fill(''); await page.reload();
    await page.getByRole('heading', {name:'Lumen Compose', exact:true}).waitFor();
    await input.fill('Grüezi'); await submit.click();
    const shown = page.locator('.translation-result .provider-note');
    await shown.getByText(said, {exact:false}).waitFor();
    assert((await shown.innerText()).includes('Nächster Versuch:'), 'No next attempt: ' + await shown.innerText());
    assert(name !== 'pc' || !/Modellanbieter|Wartet auf/.test(await shown.innerText()), 'Lumen’s sentence is put in the provider’s mouth');
    const path = 'output/playwright/desktop-compose/waits-' + name + '.png';
    await page.screenshot({ path, fullPage:true, animations:'disabled' }); images.push(path);
  }
  await isolated();
  assert(!errors.length && !dialogs.length, 'Page errors or unexpected dialogs: ' + [...errors, ...dialogs].join('; '));
  return { passed: true, apiMocked: true, actualComponent: 'web/src/translate.tsx', readonlyCasePreserved: true,
    narrowPostAndKnownIdRead: true, noTaskListOrReopen: true, nativeHostOrRealAuthTested: false, images, measurements, apiCalls: calls };
}
