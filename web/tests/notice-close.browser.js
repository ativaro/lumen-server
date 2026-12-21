async page => {
  // The cross that closes the notice of an error (`aria-label` "Meldung schließen") is hit with a finger or the mouse on 44 x 44 px,
  // while the cross, the line and the notice stay where they were: the same page without that area is the measure.
  // Mock API only; no model is reached. Maus 1440 and Touch 375 (TOUCH=1: taps instead of clicks), German and English, all four themes.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const assert = (ok, reason) => { if (!ok) throw Error(reason); };
  const unknown = '20000000-0000-4000-8000-000000000099';
  const words = 'Unbekanntes Gespräch: Dieses Gespräch gibt es nicht oder du hast keinen Zugriff darauf. Bitte öffne es noch einmal aus der Liste.';
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.unrouteAll({behavior:'wait'});
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname;
    if (path === '/api/tasks/' + unknown) return route.fulfill({status:404, json:{detail:words}});
    if (path === '/api/events/stream') return route.fulfill({contentType:'text/event-stream', body:': fixture\n\n'});
    let json = [];
    if (path === '/api/me') json = {user:{id:'31000000-0000-4000-8000-000000000001', name:'Lumen QA', email:'fixture@example.test', csrf:'synthetic'}, can_create:true};
    if (path === '/api/health') json = {worker:true};
    if (path === '/api/notifications') json = {items:[], unread:0, next:null};
    if (path === '/api/conversations') json = {items:[], next:null};
    if (path === '/api/sync-preferences') json = {enabled:false};
    if (path === '/api/persona') json = {presets:[], profile:{}};
    return route.fulfill({json});
  });
  const touch = !!process.env.TOUCH;
  // A style sheet made by the page's own script (the page's content security policy forbids a style tag); returns what takes it away.
  const sheet = async css => {
    await page.evaluate(css => { const made = new CSSStyleSheet(); made.replaceSync(css); made.lumenProbe = true; document.adoptedStyleSheets = [...document.adoptedStyleSheets, made]; }, css);
    return () => page.evaluate(() => { document.adoptedStyleSheets = document.adoptedStyleSheets.filter(made => !made.lumenProbe); });
  };
  const notice = page.locator('div.error.notice[role=alert]');
  // What the page looks like around the cross, in numbers (rounded to a hundredth of a pixel).
  const measure = () => notice.evaluate(box => {
    const round = rect => [rect.x, rect.y, rect.width, rect.height].map(value => Math.round(value * 100) / 100);
    const cross = box.querySelector('button'), text = document.createRange();
    text.selectNodeContents(box.firstChild);
    return {box:round(box.getBoundingClientRect()), text:round(text.getBoundingClientRect()), icon:round(cross.querySelector('svg').getBoundingClientRect()), cross:round(cross.getBoundingClientRect()), label:cross.getAttribute('aria-label')};
  });
  const themes = process.env.THEME ? [process.env.THEME] : ['glass', 'graphite', 'atelier', 'midnight'];
  const seen = [];
  for (const language of ['de', 'en']) for (const theme of themes) for (const [width, height] of [[1440, 900], [375, 760]]) {
    const where = `${language} ${theme} ${width}`;
    await page.setViewportSize({width, height});
    await page.addInitScript(([language, theme]) => { localStorage.setItem('lumen-language', language); localStorage.setItem('lumen-appearance', theme); }, [language, theme]);
    await page.goto(origin + '/?app=conversations&task=' + unknown);
    await notice.waitFor({timeout:12000});
    await notice.locator('button').waitFor();
    assert(await notice.locator('button').count() === 1, 'One button in the notice at ' + where);
    const now = await measure();
    assert(now.label === (language === 'de' ? 'Meldung schließen' : 'Dismiss notification'), 'Label of the cross at ' + where + ': ' + now.label);
    // The same page without the layer of the cross that takes the hit: the notice, its line and the cross do not move.
    const takeAway = await sheet('.error.notice > button { position: static !important; } .error.notice > button::after { display: none !important; }');
    const before = await measure();
    if (process.env.BILDER) await notice.screenshot({path:`${process.env.BILDER}/${language}-${theme}-${width}-vorher.png`});
    await takeAway();
    const after = await measure();
    assert(JSON.stringify(after) === JSON.stringify(now), 'The measure changes with the style tag at ' + where);
    if (process.env.BILDER) await notice.screenshot({path:`${process.env.BILDER}/${language}-${theme}-${width}-nachher.png`});
    if (process.env.BILDER) {
      // The area the pointer answers to, drawn (only for the pictures).
      const unmark = await sheet('.error.notice > button::after { outline: 2px dashed #ff00cc; }');
      await page.screenshot({path:`${process.env.BILDER}/${language}-${theme}-${width}-flaeche.png`, clip:{x:0, y:Math.max(0, now.box[1] - 20), width, height:now.box[3] + 40}});
      await unmark();
    }
    for (const part of ['box', 'text', 'icon', 'cross']) assert(JSON.stringify(now[part]) === JSON.stringify(before[part]), `The ${part} moves with the wider hit area at ${where}: ${JSON.stringify(before[part])} -> ${JSON.stringify(now[part])}`);
    assert(now.icon[2] === 16 && now.icon[3] === 16, 'The cross is not 16 px at ' + where + ': ' + now.icon);
    // What answers to a pointer: from the middle of the cross outwards, as far as the cross is what is hit (a quarter of a pixel at a time).
    const [x, y, w, h] = now.icon, middle = [x + w / 2, y + h / 2];
    const extent = await page.evaluate(([cx, cy]) => {
      const hit = (px, py) => document.elementFromPoint(px, py)?.closest('button')?.getAttribute('aria-label') === document.querySelector('div.error.notice[role=alert] > button')?.getAttribute('aria-label');
      const run = (dx, dy) => { let n = 0; while (n < 120 && hit(cx + dx * (n + 1) / 4, cy + dy * (n + 1) / 4)) n++; return n / 4; };
      return {left:run(-1, 0), right:run(1, 0), up:run(0, -1), down:run(0, 1)};
    }, middle);
    seen.push(`${where} ${extent.left + extent.right} x ${extent.up + extent.down}`);
    assert(extent.left + extent.right >= 43.5 && extent.up + extent.down >= 43.5, `Hit area of the cross at ${where}: ${JSON.stringify(extent)}, 44 x 44 are needed`);
    // The cross closes the notice, by the mouse or by a finger, at a corner of that area (every corner in turn).
    const corner = [[-1, -1], [1, -1], [-1, 1], [1, 1]][seen.length % 4];
    const point = [middle[0] + corner[0] * 21, middle[1] + corner[1] * 21];
    if (touch) await page.touchscreen.tap(...point); else await page.mouse.click(...point);
    await notice.waitFor({state:'detached', timeout:4000});
  }
  assert(!errors.length, 'Page errors: ' + errors.join('; '));
  return {passed:true, seen:seen.length, first:seen[0]};
}
