async page => {
  // A select field is drawn by the page, not by the browser: its own colour inside and its own arrow, the same in every
  // browser. Safari's own field is a grey box with its own size, whatever the style sheet says. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  const assert = (ok, text) => { if (!ok) throw Error(text); };
  await page.unroute('**/api/**');
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname.slice(4), send = json => route.fulfill({ json });
    if (path === '/me') return send({ user: { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 's', admin: false }, can_create: true });
    if (path === '/status') return send({ ready: true });
    if (path === '/health') return send({ worker: true });
    if (path === '/meetings') return send({ on: false, meetings: [] });
    if (path === '/chats') return send({ chats: [], names: {} });
    if (path === '/sync-preferences') return send({ profile: { language: 'de', appearance: 'graphite' }, enabled: false, revision: 0 });
    if (path === '/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    return send([]);
  });
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  await page.setViewportSize({ width: 1440, height: 900 });
  const found = [];
  for (const theme of ['graphite', 'atelier']) {
    await page.evaluate(theme => localStorage.setItem('lumen-appearance', theme), theme);
    await page.goto(origin + '/?app=settings&look=' + theme);
    await page.locator('.settings-overview .settings-row select').first().waitFor();
    for (const field of await page.locator('select:visible').all()) {
      const shot = (await field.screenshot({ animations: 'disabled', scale: 'css' })).toString('base64');
      const seen = await field.evaluate(async (select, shot) => {
        const picture = await createImageBitmap(new Blob([Uint8Array.from(atob(shot), c => c.charCodeAt(0))], { type: 'image/png' }));
        const canvas = document.createElement('canvas'), draw = canvas.getContext('2d', { willReadFrequently: true });
        canvas.width = picture.width; canvas.height = picture.height;
        draw.drawImage(picture, 0, 0);
        const at = (x, y) => [...draw.getImageData(x, y, 1, 1).data].slice(0, 3);
        const far = (a, b) => Math.max(...a.map((v, i) => Math.abs(v - b[i])));
        // Inside the field and clear of its words: the middle, just under the border.
        const inside = at(Math.floor(picture.width / 2), 3);
        // Where the page draws its arrow: 5 to 20 px from the right edge, around the middle.
        let arrow = 0;
        for (let x = picture.width - 20; x < picture.width - 5; x++)
          for (let y = Math.floor(picture.height / 2) - 4; y <= Math.ceil(picture.height / 2) + 4; y++) if (far(at(x, y), inside) > 40) arrow++;
        // The colour the style sheet asks for, as the canvas draws it; a see-through field has none to compare with.
        draw.clearRect(0, 0, 1, 1); draw.fillStyle = getComputedStyle(select).backgroundColor; draw.fillRect(0, 0, 1, 1);
        const asked = draw.getImageData(0, 0, 1, 1).data;
        return { name: select.getAttribute('aria-label') || select.closest('label')?.textContent.slice(0, 20) || select.className, off: asked[3] < 250 ? 0 : far(inside, at(0, 0)), arrow };
      }, shot);
      found.push({ theme, ...seen });
    }
  }
  assert(found.length >= 4, 'Too few fields seen: ' + JSON.stringify(found));
  const own = found.filter(row => row.off > 6);
  assert(!own.length, 'Drawn in the browser\'s own colour: ' + JSON.stringify(own));
  const bare = found.filter(row => row.arrow < 4);
  assert(!bare.length, 'Without an arrow: ' + JSON.stringify(bare));
  // A locked field can be told from a free one: else the person taps it and nothing happens.
  // The element itself, not the locator: that one would move on to the next free field once this one is locked.
  const field = await page.locator('.settings-overview .settings-row select:enabled').first().elementHandle();
  const free = await field.screenshot({ animations: 'disabled' });
  await field.evaluate(select => { select.disabled = true; });
  assert(!free.equals(await field.screenshot({ animations: 'disabled' })), 'A locked select field looks like a free one');
  return { passed: true, fields: found.length };
}
