async page => {
  // Lumen writes in a chat while she reads there: whoever stands at the end stays there and is not taken to Lumen's box
  // above the newest messages; who has scrolled up a little is left alone; the box says what a half answer waits for; a
  // run that failed counts as seen only once the line that says so was in view; a picture that comes later moves nobody.
  const assert = (ok, text) => { if (!ok) throw new Error(text); };
  const origin = new URL(page.url()).origin, errors = [];
  page.on('pageerror', error => errors.push(String(error)));
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const anna = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 's', admin: false };
  const ben = { id: '40000000-0000-4000-8000-000000000002', name: 'Ben', email: 'ben@test.invalid', csrf: 't', admin: false };
  const chat = '60000000-0000-4000-8000-000000000002', names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const created = new Date(Date.now() - 600000).toISOString(), task = '90000000-0000-4000-8000-000000000001';
  const message = n => ({ id: '70000000-0000-4000-8000-0000000' + (10000 + n), seq: n, sender: n === 20 ? anna.id : ben.id, text: 'Nachricht ' + n, note: null, about: null, created });
  let count, run, earlier, later = [], full = 0, tails = 0;
  const shown = [], picture = {};
  const room = () => ({ id: chat, kind: 'group', name: 'Kantine', icon: 'house', muted: false, unread: 0, members: [anna, ben].map(row => ({ id: row.id, since: 0, read: 99, delivered: 99 })), last: message(count) });
  await page.addInitScript(() => {
    localStorage.setItem('lumen-language', 'de');
    const Real = window.EventSource;
    window.EventSource = function (url, options) {
      if (!String(url).startsWith('/api/events/stream')) return new Real(url, options);
      return window.eventsOfChat = Object.assign(new EventTarget(), { close() {} });
    };
    // With `late` set, a size is told only after the page has gone on: who stopped watching by then is told nothing.
    // Browsers differ in which comes first, this renderer or the page's own tidying up.
    const Sizes = window.ResizeObserver;
    window.ResizeObserver = class {
      constructor(told) { this.real = new Sizes((...seen) => window.late ? setTimeout(() => this.on && told(...seen), 50) : told(...seen)); }
      observe(target) { this.on = true; this.real.observe(target); }
      unobserve(target) { this.real.unobserve(target); }
      disconnect() { this.on = false; this.real.disconnect(); }
    };
  });
  await page.route('**/api/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname, method = request.method();
    const send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [room()], names });
    if (path === '/api/tasks/' + task) {
      const bytes = new TextEncoder().encode(run.result), n = Number(new URL(request.url()).searchParams.get('progress'));
      tails++;
      return send({ id: task, state: run.state, prefix: Buffer.from(await crypto.subtle.digest('SHA-256', bytes.slice(0, n))).toString('hex'), result: new TextDecoder().decode(bytes.slice(n)) });
    }
    // As the server lists them: `result` is a finished answer, the text of any other run comes as `written`.
    const listed = row => row.state === 'completed' || !row.result ? row : { ...row, result: null, written: row.result };
    if (path === '/api/chats/' + chat && method === 'GET') return full++, send({ ...room(), admin: false, messages: Array.from({ length: count }, (_, i) => message(i + 1)), marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: [...earlier, run, ...later].map(listed) });
    if (path.endsWith('/read') && method === 'POST') { const { shown: answer } = request.postDataJSON(); if (answer) shown.push(answer.state); return send({ id: chat }); }
    if (path === '/api/files/80000000-0000-4000-8000-000000000001/content') { await picture.waits; return route.fulfill({ contentType: 'image/svg+xml', body: '<svg xmlns="http://www.w3.org/2000/svg" width="300" height="240"><rect width="300" height="240"/></svg>' }); }
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    return send([]);
  });
  const lines = n => Array.from({ length: n }, (_, i) => 'Zeile ' + (i + 1) + ' der Antwort.').join('\n\n');
  const words = n => Array.from({ length: n * 30 }, (_, i) => 'Wort' + (i + 1)).join(' ');
  const open = async (after, patch, place = '.ch-stream') => {
    count = 20 + after;
    // In her column a long answer stands above this one.
    earlier = place === '.ch-stream' ? [] : [{ task: task.replace(/1$/, '2'), key: 'k0', message: null, created, state: 'completed', question: null, result: Array(60).fill('Früher gesagt.').join('\n\n'), steps: 0, waiting: 0, woken: false, about: null, cards: [] }];
    run = { task, key: 'k1', message: place === '.ch-stream' ? message(20).id : null, created, state: 'running', question: null, result: null, steps: 0, waiting: 0, woken: false, about: null, cards: [], ...patch };
    await page.goto(origin + '/?app=chat&chat=' + chat);
    if (place !== '.ch-stream') await page.getByRole('button', { name: 'Lumen öffnen' }).click();
    await page.locator(place).getByText('Lumen', { exact: false }).first().waitFor({ timeout: 10000 });
    await page.waitForTimeout(500);
  };
  const now = async patch => {
    Object.assign(run, patch);
    await page.evaluate(id => window.eventsOfChat.onmessage({ data: JSON.stringify({ kind: 'task.changed', payload: { id } }) }), task);
    const last = run.result?.split('\n\n').at(-1);
    if (last && !last.startsWith('![')) await page.getByText(last, { exact: true }).first().waitFor({ state: 'attached', timeout: 5000 });
    await page.waitForTimeout(250);
  };
  const below = (place = '.ch-stream') => page.evaluate(place => { const box = document.querySelector(place); return Math.round(box.scrollHeight - box.scrollTop - box.clientHeight); }, place);
  const up = (by, place = '.ch-stream') => page.evaluate(([by, place]) => { document.querySelector(place).scrollTop -= by; }, [by, place]);
  // The first thing in view, and where it stands: what she is reading.
  const reads = (place = '.ch-stream') => page.evaluateHandle(place => {
    const box = document.querySelector(place), top = box.getBoundingClientRect().top;
    return [...box.querySelectorAll('[data-message],.ch-turn')].find(row => row.getBoundingClientRect().bottom > top);
  }, place);
  const stands = row => row.evaluate(row => Math.round(row.getBoundingClientRect().top));
  const results = {};
  for (const [width, height] of [[1440, 900], [390, 844]]) {
    await page.setViewportSize({ width, height });
    // Others went on writing below her question and she reads there: each new line leaves her where she is, the end too.
    for (const after of [25, 8, 0]) {
      await open(after, { result: lines(1) });
      assert(await below() <= 1, 'Not opened at the end');
      const at = [];
      for (const n of [2, 3, 60]) { await now({ result: lines(n) }); at.push(await below()); }
      await now({ state: 'completed' }); at.push(await below());
      assert(at.every(far => far <= 1), `${after} messages below, ${width}: taken from the end: ${at}`);
    }
    // A little way up is not the end, whether Lumen writes in view or above it.
    for (const [after, place] of [[0, '.ch-stream'], [25, '.ch-stream'], [0, '.ch-sidebody']]) {
      await open(after, { result: lines(1) }, place);
      await up(40, place);
      await page.waitForTimeout(100);
      const row = await reads(place), from = await stands(row);
      for (const n of [2, 5]) {
        await now({ result: lines(n) });
        assert(await stands(row) === from, `${place}, ${after} messages below, ${width}: moved by ${await stands(row) - from} although she scrolled up`);
      }
    }
    // In her own column she sees the words come, until the answer fills it: then its beginning stays to be read.
    await open(0, { result: lines(1) }, '.ch-sidebody');
    for (const n of [2, 3]) { await now({ result: lines(n) }); assert(await below('.ch-sidebody') <= 12, 'The column does not follow the answer at ' + width); }
    for (const n of [12, 24, 36]) await now({ result: lines(n) });
    const top = await page.evaluate(() => document.querySelector('.ch-sidebody > .ch-turn:last-of-type').getBoundingClientRect().top - document.querySelector('.ch-sidebody').getBoundingClientRect().top);
    assert(Math.abs(top) <= 12, `The beginning of the answer left the column at ${width}: ${top}`);
    // A picture has no height until it is there.
    let ready;
    picture.waits = new Promise(done => { ready = done; });
    await open(0, { result: 'Hier ist es.\n\n![Bild](/api/files/80000000-0000-4000-8000-000000000001/content)' });
    const before = await page.evaluate(() => document.querySelector('.ch-stream').scrollHeight);
    ready();
    await page.waitForFunction(before => document.querySelector('.ch-stream').scrollHeight > before, before, { timeout: 5000 }).catch(() => assert(false, 'The picture took no room'));
    for (let i = 0; i < 30 && await below() > 1; i++) await page.waitForTimeout(100);
    assert(await below() <= 1, 'The picture took her from the end: ' + await below());
    picture.waits = new Promise(done => { ready = done; });
    await open(25, { result: 'Hier ist es.\n\n![Bild](/api/files/80000000-0000-4000-8000-000000000001/content)' });
    await up(100);
    await page.waitForTimeout(100);
    const row = await reads(), from = await stands(row), tall = await page.evaluate(() => document.querySelector('.ch-stream').scrollHeight);
    // It loads lazily, and Firefox would not fetch one this far above the view: what is checked is that its room moves nobody.
    await page.locator('.ch-stream .answer img').evaluate(img => { img.loading = 'eager'; });
    ready();
    await page.waitForFunction(tall => document.querySelector('.ch-stream').scrollHeight > tall, tall, { timeout: 5000 }).catch(() => assert(false, 'The picture above took no room'));
    await page.waitForTimeout(400);
    assert(await stands(row) === from, `The picture above moved her by ${await stands(row) - from} at ${width}`);
    // A long answer she folds and opens again shows its beginning.
    await open(0, { result: lines(60), state: 'completed' });
    const summary = page.locator('.ch-stream .ch-lumen > summary');
    await summary.click();
    await page.waitForTimeout(200);
    await summary.click();
    await page.waitForTimeout(400);
    const begins = await summary.evaluate(line => Math.round(line.getBoundingClientRect().top - line.closest('.ch-stream').getBoundingClientRect().top));
    assert(begins >= 0 && begins <= 12, `Opened again, the answer does not show its beginning at ${width}: ${begins}`);
    // Lumen still writes her first question while her second one stands below it. Only the words grow, in place, and the
    // page fetches no more than those: whoever stands at the end stays there, who has scrolled up a little is left alone.
    later = [{ task: task.replace(/1$/, '3'), key: 'k2', message: message(21).id, created, state: 'completed', question: null, result: 'Kurz: ja.', steps: 0, waiting: 0, woken: false, about: null, cards: [] }];
    const write = async n => {
      run.result = words(n);
      await page.evaluate(id => window.eventsOfChat.onmessage({ data: JSON.stringify({ kind: 'task.changed', payload: { id, progress: true } }) }), task);
      await page.getByText(run.result, { exact: true }).waitFor({ state: 'attached', timeout: 5000 });
      await page.waitForTimeout(250);
    };
    await open(1, { result: words(1) });
    assert(await below() <= 1, 'Not opened at the end');
    const reads0 = full, tails0 = tails, far = [];
    for (const n of [2, 3, 4]) { await write(n); far.push(await below()); }
    assert(full === reads0 && tails - tails0 >= 3, `Not only the new words at ${width}: ${full - reads0} full reads, ${tails - tails0} short ones`);
    assert(far.every(px => px <= 1), `A newer box below the writing one, ${width}: taken from the end: ${far}`);
    await up(40);
    await page.waitForTimeout(100);
    // What she reads begins in the writing box or above it: that stays where it is, whatever grows further down.
    const writing = page.locator('.ch-stream .ch-lumen').first(), was = await stands(writing);
    for (const n of [5, 6]) { await write(n); assert(await stands(writing) === was, `The growing words moved her by ${await stands(writing) - was} although she scrolled up, ${width}`); }
    // The same in her column, where the second question waits for the first one's answer.
    later = [{ ...later[0], message: null, state: 'queued', question: 'Und noch etwas?', result: null }];
    await open(0, { result: words(1) }, '.ch-sidebody');
    // Also where the browser does not hold the view itself (no scroll anchoring).
    await page.addStyleTag({ content: '.ch-sidebody { overflow-anchor: none }' });
    const column = [];
    for (const n of [2, 3, 4]) { await write(n); column.push(await below('.ch-sidebody')); }
    // Its last words come with the news that it is done, and that writing is over before their size is told.
    await page.evaluate(() => { window.late = true; });
    await now({ state: 'completed', result: words(7) }); column.push(await below('.ch-sidebody'));
    assert(column.every(px => px <= 12), `A newer question below the writing answer, ${width}: taken from the end of the column: ${column}`);
    later = [];
    results[width] = true;
  }
  await page.setViewportSize({ width: 1440, height: 900 });
  // Words are there already, but it is not done: what it waits for stands below them.
  for (const [patch, label] of [[{ state: 'waiting_approval', waits_for_part: true }, 'Wartet, bis die Arbeit fertig ist'], [{ state: 'paused' }, 'Angehalten'], [{ state: 'waiting_device' }, 'Wartet auf Desktop']]) {
    await open(0, { result: 'Ich lasse das prüfen.' });
    await now(patch);
    await page.locator('.ch-lumen').getByRole('status').filter({ hasText: label }).waitFor({ timeout: 3000 }).catch(async () => assert(false, 'Looks finished: ' + (await page.locator('.ch-lumen').innerText()).split(/\n+/).join(' | ')));
  }
  // It failed after many words, and the line that says so is below what she sees.
  await open(0, { result: lines(60) });
  await up(900);
  shown.length = 0;
  await now({ state: 'failed', error: 'Die Engine ist abgebrochen.' });
  const failed = page.locator('.ch-lumen').getByRole('status').filter({ hasText: 'Fehlgeschlagen' });
  assert(await failed.evaluate(line => line.getBoundingClientRect().top > document.querySelector('.ch-stream').getBoundingClientRect().bottom), 'The line is in view already');
  await page.waitForTimeout(500);
  assert(!shown.length, 'Counted as seen before she saw that it failed: ' + shown);
  await failed.scrollIntoViewIfNeeded();
  for (let i = 0; i < 30 && !shown.length; i++) await page.waitForTimeout(100);
  assert(shown[0] === 'failed', 'Never counted as seen: ' + shown);
  // Its half answer stays, is not offered to be taken over, and why it failed stands there once.
  const box = page.locator('.ch-lumen');
  assert(await box.getByText('Zeile 60 der Antwort.', { exact: true }).count() === 1, 'The half answer is gone');
  assert(await box.getByText('Die Engine ist abgebrochen.').count() === 1, 'The reason does not stand once: ' + await box.getByText('Die Engine ist abgebrochen.').count());
  assert(!await box.getByRole('button', { name: 'Übernehmen' }).count(), 'A half answer can be taken over');
  // She asks twice and reads what Lumen writes to the first: done, that box stays open and counts as read.
  const second = { task: task.replace(/1$/, '3'), key: 'k2', message: message(21).id, created, state: 'queued', question: null, result: null, steps: 0, waiting: 0, woken: false, about: null, cards: [] };
  const first = page.locator('.ch-stream .ch-lumen').first(), isOpen = () => first.evaluate(box => box.open);
  later = [second];
  await open(1, { result: words(1) });
  assert(await isOpen(), 'The writing box is folded');
  shown.length = 0;
  await now({ state: 'completed' });
  assert(await isOpen(), 'Done, the box she was reading folded away');
  for (let i = 0; i < 30 && !shown.includes('completed'); i++) await page.waitForTimeout(100);
  assert(shown.includes('completed'), 'Never counted as read: ' + shown);
  // One she folded herself stays folded.
  await open(1, { result: words(1) });
  await first.locator('summary').click();
  await now({ state: 'completed' });
  assert(!await isOpen(), 'The box she folded opened again');
  // One that was done before she came is folded, and so is one that was done as the newest, once she asks again.
  await open(1, { result: words(1), state: 'completed' });
  assert(!await isOpen(), 'An older box that was done stands open');
  later = [];
  await open(1, { result: words(1) });
  await now({ state: 'completed' });
  later = [second];
  // With nothing at work the page reads again for what happens in the chat only.
  await page.evaluate(() => window.eventsOfChat.onmessage({ data: JSON.stringify({ kind: 'chat.message', payload: {} }) }));
  await page.locator('.ch-stream .ch-lumen').nth(1).waitFor({ timeout: 5000 });
  assert(!await isOpen(), 'The box that was done as the newest did not fold');
  later = [];
  assert(!errors.length, 'Page errors: ' + errors.join('; '));
  return { passed: true, results };
}
