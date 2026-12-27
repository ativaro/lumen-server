async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const assert = (value, message) => { if (!value) throw Error(message); };
  page.setDefaultTimeout(5000);
  await page.unrouteAll({ behavior: 'wait' });
  const errors = [], asked = [];
  page.on('pageerror', error => errors.push(error.message));
  page.on('request', request => { if (request.resourceType() === 'image') asked.push(request.url()); });
  const id = '40000000-0000-4000-8000-000000000001';
  const [file, photo, locked] = [1, 2, 3].map(n => '50000000-0000-4000-8000-00000000000' + n);
  const preview = '/api/files/' + file + '/content?preview=true';
  const shot = '/api/photos/' + photo + '/preview';
  // What a tool hands out (`picture`), what a model writes by itself, and what must never be loaded.
  const result = 'Hier sind deine Bilder.\n\n'
    + `![](${preview})[Diagramm.png](/?app=reader&file=${file})\n\n`
    + `![](${shot})[Meer.heic](/?app=reader&file=${photo})\n\n`
    + `![Ohne Vorschauangabe](/api/files/${file}/content)\n\n`
    + `![Gesperrt](/api/files/${locked}/content?preview=true)\n\n`
    // The finished reference of a tool for a file whose preview this view may not load (a window of Lumen Desktop).
    + `![](/api/files/${locked}/content?preview=true)[Plan.png](/?app=reader&file=${locked})\n\n`
    + 'Fremd: ![Zähler](https://fremd.example/zaehlt.png?q=geheim) ![Ohne Schema](//fremd.example/x.png) '
    + `![Andere Route](/api/me) ![Mit Zusatz](${preview}&x=1) ![Daten](data:image/png;base64,iVBORw0KGgo=)\n\n`
    + '[![verlinkt](https://fremd.example/in.png)](https://seite.example/)';
  const task = { id, conversation_id: id, title: 'Bilder', conversation_title: 'Bilder', prompt: 'Zeig mir die Bilder',
    result, kind: 'assistant', state: 'completed', error: null, can_write: true, revision: 1, created: '2026-12-26T10:00:00Z', attachments: [] };
  const picture = color => ({ contentType: 'image/svg+xml', body: `<svg xmlns="http://www.w3.org/2000/svg" width="640" height="400"><rect width="640" height="400" fill="${color}"/><circle cx="320" cy="200" r="110" fill="#fff" opacity=".5"/></svg>` });
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url()), path = url.pathname;
    const send = json => route.fulfill({ json });
    if (path === '/api/files/' + file + '/content') return route.fulfill(picture('#3d6fb4'));
    if (path === shot) return route.fulfill(picture('#2e8b73'));
    if (path === '/api/files/' + locked + '/content') return route.fulfill({ status: 403, json: { detail: 'Dieser Bereich ist nicht freigegeben.' } });
    if (path === '/api/me') return send({ user: { id: '30000000-0000-4000-8000-000000000001', name: 'Lumen QA', email: 'fixture@example.test', csrf: 'synthetic', admin: false }, can_create: true });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/tasks') return send([task]);
    if (path === '/api/tasks/' + id) return send(task);
    if (path === '/api/tasks/' + id + '/sources') return send({ items: [], unavailable: 0, remembered: [] });
    if (path === '/api/conversations') return send({ items: [task], next: null });
    if (path === '/api/notifications') return send({ items: [], next: null, unread: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (path === '/api/acts' || path.endsWith('/tools') || path.endsWith('/history') || path.endsWith('/proposals')) return send([]);
    return send({ items: [], sources: [], changes: [] });
  });
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto(origin + '/?app=conversations&task=' + id);
  const answer = page.locator('.conversation-message--assistant .answer');
  await answer.getByRole('link', { name: 'Gesperrt', exact: true }).waitFor();

  await page.waitForFunction(locked => !document.querySelector(`.conversation-message--assistant .answer img[src*="${locked}"]`), locked);
  // Only the previews of this Lumen are pictures, and each is shown.
  const pictures = answer.locator('img');
  assert(JSON.stringify(await pictures.evaluateAll(all => all.map(img => img.getAttribute('src')))) === JSON.stringify([preview, shot, preview]),
    'Pictures: ' + JSON.stringify(await pictures.evaluateAll(all => all.map(img => img.getAttribute('src')))));
  await page.waitForFunction(() => [...document.querySelectorAll('.conversation-message--assistant .answer img')].every(img => img.complete && img.naturalWidth > 0));
  // Tapping a picture opens its file: a photo of the library in Photos, every other in the Reader.
  const opens = await pictures.evaluateAll(all => all.map(img => img.closest('a')?.getAttribute('href')));
  assert(JSON.stringify(opens) === JSON.stringify(['/?app=reader&file=' + file, '/?app=photos&photo=' + photo, '/?app=reader&file=' + file]), 'Opens: ' + JSON.stringify(opens));
  assert(await pictures.first().evaluate(img => img.closest('a').getAttribute('aria-label')) === 'Bild', 'A picture without words needs a name');
  assert(await answer.getByRole('link', { name: 'Diagramm.png', exact: true }).getAttribute('href') === '/?app=reader&file=' + file, 'The name under the picture stays');
  // One that may not be seen is a link, never a broken picture.
  assert(await answer.getByRole('link', { name: 'Gesperrt', exact: true }).getAttribute('href') === '/?app=reader&file=' + locked, 'Locked file');
  // Where it has no words of its own, the name link below it says it all: no second link „Bild“ glued in front.
  const plan = answer.locator('p').filter({ has: page.getByRole('link', { name: 'Plan.png', exact: true }) });
  await page.waitForFunction(() => [...document.querySelectorAll('.conversation-message--assistant .answer p')]
    .some(p => p.textContent.endsWith('Plan.png') && !p.querySelector('img')));
  assert(await plan.textContent() === 'Plan.png' && await plan.locator('a').count() === 1, 'Blocked picture: ' + await plan.innerHTML());
  // Every other address is a link with its words and is never loaded.
  for (const [name, href] of [['Zähler', 'https://fremd.example/zaehlt.png?q=geheim'], ['Ohne Schema', '//fremd.example/x.png'],
    ['Andere Route', '/api/me'], ['Mit Zusatz', preview + '&x=1'], ['verlinkt', 'https://seite.example/']]) {
    assert(await answer.getByRole('link', { name, exact: true }).getAttribute('href') === href, 'Link ' + name);
  }
  assert(await answer.getByText('Daten').count() === 1 && await answer.getByRole('link', { name: 'Daten', exact: true }).count() === 0, 'A data address is only its words');
  assert(await answer.locator('a a').count() === 0, 'A link inside a link');
  const foreign = asked.filter(url => !url.startsWith(origin) && !url.startsWith('data:'));
  assert(!foreign.length, 'A foreign address was loaded: ' + foreign.join(', '));
  const api = asked.map(url => url.slice(origin.length)).filter(url => url.startsWith('/api/'));
  assert(api.every(url => url === preview || url === shot || url === '/api/files/' + locked + '/content?preview=true'), 'Loaded: ' + api.join(', '));

  for (const theme of ['glass', 'graphite', 'atelier', 'midnight']) for (const width of [1440, 390]) {
    await page.evaluate(t => document.documentElement.dataset.theme = t, theme);
    await page.setViewportSize({ width, height: 1000 });
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'Horizontal overflow ' + theme + '/' + width);
    assert(await pictures.evaluateAll(all => all.every(img => {
      const box = img.getBoundingClientRect(), own = img.closest('.answer').getBoundingClientRect();
      return box.width > 100 && box.height <= 341 && box.left >= own.left - 1 && box.right <= own.right + 1;
    })), 'Picture outside the answer ' + theme + '/' + width);
    await page.locator('.conversation-transcript').evaluate(view => view.scrollTop = 0);
    await page.screenshot({ path: 'output/playwright/answer-pictures-' + theme + '-' + width + '.png', fullPage: true, animations: 'disabled' });
  }
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.locator('.conversation-transcript').evaluate(view => view.scrollTop = view.scrollHeight);
  await page.screenshot({ path: 'output/playwright/answer-pictures-links.png', animations: 'disabled' });
  await page.locator('.conversation-transcript').evaluate(view => view.scrollTop = 0);
  await pictures.first().click();
  await page.waitForURL(url => url.searchParams.get('app') === 'reader' && url.searchParams.get('file') === file);
  assert(!errors.length, errors.join('\n'));
  return { passed: true, apiMocked: true, pictures: 3 };
}
