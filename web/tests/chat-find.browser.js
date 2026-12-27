async page => {
  // The search of one chat as a bar under its head: the word, "n Treffer", Enter and ↑ to the older hit (up in the chat), Shift+Enter
  // and ↓ to the newer one (down) through the hits in the chat itself, the hit outlined, Escape. Messages older than the page holds
  // are fetched (a stretch around the message), and so is the next page of hits, also when only Enter is pressed. The focus stays in the word. The same search as the one over all apps (`/search?chat=`),
  // no new address in the history. 1440 and 375, German and English, Glass and Midnight. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const proof = process.env.LUMEN_PROOF || '', errors = [], searches = [];
  const person = (id, name) => ({ id: '40000000-0000-4000-8000-00000000000' + id, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + id, admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben');
  const chat = '60000000-0000-4000-8000-000000000001', names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const members = [anna, ben].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0 }));
  const head = { id: chat, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, members };
  const now = Date.now(), at = seq => new Date(now - (61 - seq) * 60000).toISOString();
  // 60 messages: the even ones up to 50 hold "Zement" (25 hits, the newest is number 50), the others do not. Four of
  // those hold a longer and longer beginning of "Fenster", the newest of each beginning further up in the chat.
  const beginnings = { 59: ' Fe', 41: ' Fen', 21: ' Fens', 9: ' Fenster' };
  const all = Array.from({ length: 60 }, (_, index) => {
    const seq = index + 1, hit = seq % 2 === 0 && seq <= 50;
    return { id: '70000000-0000-4000-8000-' + String(seq).padStart(12, '0'), seq, sender: seq % 3 ? ben.id : anna.id, text: hit ? `Zement Lieferung Nr. ${seq}` : `Anderes Thema Nr. ${seq}${beginnings[seq] ?? ''}`, note: null, about: null, created: at(seq) };
  });
  const idOf = seq => all[seq - 1].id;
  const room = (from, to) => ({ ...head, admin: false, messages: all.slice(from - 1, to), marks: [], reactions: [], links: [], names, pins: [], older: from > 1, more: to < all.length, runs: [] });
  let failing = false, stretches = 0;
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => { localStorage.setItem('lumen-language', sessionStorage.getItem('test-language') || 'de'); });
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const send = json => route.fulfill({ json });
    const q = url.searchParams;
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [{ ...head, unread: 0, last: all.at(-1) }], names });
    if (path === '/api/chats/' + chat && method === 'GET') {
      // The newest twelve, or the stretch around one message (by its number or its id), or older ones before a number.
      // What came after the newest one the page has (nothing newer while it shows a stretch from the middle: `to`).
      if (q.has('after')) {
        const edge = Number(q.get('after')), to = q.has('to') ? edge : Math.min(all.length, edge + 12);
        return send({ ...room(edge + 1, to), older: false, more: to < all.length });
      }
      const around = q.get('at') ? Number(q.get('at')) : q.get('around') ? all.find(row => row.id === q.get('around')).seq : 0;
      if (around) { stretches++; return send(room(Math.max(1, around - 6), Math.min(all.length, around + 5))); }
      if (q.get('before')) { const edge = Number(q.get('before')); return send(room(Math.max(1, edge - 12), edge - 1)); }
      return send(room(49, 60));
    }
    if (path === '/api/search') {
      searches.push(url.search);
      if (failing) return route.fulfill({ status: 500, json: { detail: 'Die Suche ist gerade nicht erreichbar.' } });
      assert(q.get('chat') === chat, 'the search of a chat asks for this chat: ' + url.search);
      const word = q.get('q').toLowerCase(), before = q.has('before') ? Number(q.get('before')) : Infinity;
      const found = all.filter(row => row.seq < before && row.text.toLowerCase().includes(word)).reverse();
      const page = found.slice(0, 20).map(row => ({ ...row, chat, lumen: false, file: null, voice: null, links: 0, group: true, name: 'Gartenhaus', icon: 'house', peer: null }));
      return send({ groups: found.length ? [{ app: 'chat', hits: page, next: found.length > 20 ? page.at(-1).seq : null }] : [], names });
    }
    if (path === '/api/chats/people') return send({ people: [] });
    if (path === '/api/chats/' + chat + '/read') return send({});
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (path === '/api/calendar/overview') return send([]);
    if (path === '/api/acts') return send([]);
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions'].includes(path)) return send([]);
    return send({});
  });
  const main = page.locator('#main-content');
  const wide = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const typing = () => page.evaluate(() => document.activeElement?.tagName === 'INPUT' && !!document.activeElement.closest('.ch-find'));
  const found = () => page.locator('.ch-message.found').evaluateAll(rows => rows.map(row => row.innerText.replace(/\s+/g, ' ')));
  // The outlined message stands in the visible part of the chat.
  const seen = () => page.evaluate(() => {
    const row = document.querySelector('.ch-message.found .ch-bubble')?.getBoundingClientRect(), stream = document.querySelector('.ch-stream').getBoundingClientRect();
    return !!row && row.top >= stream.top - 1 && row.bottom <= stream.bottom + 1;
  });
  const standsOn = async (seq, label) => {
    await page.waitForFunction(number => document.querySelector('.ch-message.found')?.innerText.includes(`Nr. ${number}`), seq, { timeout: 8000 }).catch(() => { throw Error(label + ': the hit ' + seq + ' is outlined'); });
    const rows = await found();
    assert(rows.length === 1, label + ': exactly one message outlined ' + JSON.stringify(rows));
    assert(await seen(), label + ': the outlined message is in view');
    assert(await typing(), label + ': the focus stays in the word');
  };
  const results = {};
  const texts = {
    de: { lens: 'In diesem Chat suchen', prev: 'Vorheriger Treffer', next: 'Nächster Treffer', close: 'Suche schließen', many: 'mehr als 20 Treffer', all: '25 Treffer', none: 'Nichts gefunden.', number: 'Nummer', failed: 'Die Suche hat nicht geklappt.', retry: 'Erneut versuchen' },
    en: { lens: 'Search in this chat', prev: 'Previous result', next: 'Next result', close: 'Close search', many: 'More than 20 results', all: 'Results: 25', none: 'Nothing found.', number: 'Number', failed: 'The search did not work.', retry: 'Try again' },
  };
  for (const [language, theme, size] of [['de', 'glass', { width: 1440, height: 900 }], ['de', 'glass', { width: 375, height: 780 }], ['en', 'midnight', { width: 1440, height: 900 }], ['en', 'midnight', { width: 375, height: 780 }]]) {
    const say = texts[language], label = `${language}-${theme}-${size.width}`, one = results[label] = {};
    searches.length = 0; failing = false;
    await page.evaluate(([code, look]) => { sessionStorage.setItem('test-language', code); localStorage.setItem('lumen-language', code); localStorage.setItem('lumen-appearance', look); }, [language, theme]);
    await page.setViewportSize(size);
    await page.goto(origin + '/?app=chat&chat=' + chat);
    await page.locator('.ch-stream').getByText('Anderes Thema Nr. 60').waitFor({ timeout: 15000 });
    const lens = page.locator('.ch-head').getByRole('button', { name: say.lens, exact: true });
    assert(await lens.getAttribute('aria-expanded') === 'false', label + ': the magnifier says the bar is closed');
    assert(await page.locator('.ch-find').count() === 0, label + ': no bar before');
    // The bar opens under the head, the word has the focus; nothing of the all-apps window opens.
    await lens.click();
    const bar = page.getByRole('search', { name: say.lens, exact: true });
    await bar.waitFor();
    assert(await lens.getAttribute('aria-expanded') === 'true' && await typing(), label + ': open, focus in the word');
    assert(await page.locator('dialog[open]').count() === 0, label + ': no dialog');
    const entries = await page.evaluate(() => history.length);
    // A word of one letter asks nothing; a word shows the newest hit at once, with the count.
    await page.keyboard.type('z');
    await page.waitForTimeout(300);
    assert(searches.length === 0, label + ': one letter asks nothing: ' + searches);
    await page.keyboard.type('emen');
    // Every letter asks at once: by the next painted frame the question is out, with no rest before it.
    await page.evaluate(() => { const sent = window.fetch; window.asked = []; window.fetch = (...args) => { window.asked.push(String(args[0])); return sent(...args); }; });
    await page.keyboard.type('t');
    const out = await page.evaluate(() => new Promise(done => requestAnimationFrame(() => done(window.asked))));
    assert(out.some(address => new URLSearchParams(address.split('?')[1]).get('q') === 'zement'), label + ': asked at once: ' + out);
    await page.locator('.ch-find-state', { hasText: say.many }).waitFor({ timeout: 8000 });
    assert(await page.locator('.ch-find-state').innerText().then(text => text.includes(say.many)), label + ': count with more');
    // One question a letter, the last one for the word; what follows counts from there.
    assert(searches.every(row => 'zement'.startsWith(new URLSearchParams(row).get('q'))) && new URLSearchParams(searches.at(-1)).get('q') === 'zement', label + ': the last search is for the word: ' + searches);
    searches.splice(0, searches.length - 1);
    await standsOn(50, label + ' first');
    one.first = await found();
    if (proof) await page.screenshot({ path: `${proof}/suche-${label}.png` });
    // The bar fits the width, all three buttons are in view, and they are as big as a finger needs on a touch screen.
    const fit = await page.evaluate(() => {
      const bar = document.querySelector('.ch-find'), box = element => element.getBoundingClientRect();
      const parts = [...bar.querySelectorAll('input, button')].map(element => box(element));
      return { overflow: document.documentElement.scrollWidth - document.documentElement.clientWidth, barOverflow: bar.scrollWidth - bar.clientWidth, right: Math.max(...parts.map(part => part.right)), width: innerWidth,
        smallest: Math.min(...parts.map(part => Math.min(part.width, part.height))), coarse: matchMedia('(pointer: coarse)').matches };
    });
    one.fit = fit;
    // How the field and a button look, for the comparison with the reference design.
    one.look = await page.evaluate(() => {
      const read = element => { const cs = getComputedStyle(element), box = element.getBoundingClientRect();
        return { height: Math.round(box.height * 10) / 10, font: cs.fontSize, border: cs.borderTopWidth + ' ' + cs.borderTopColor, background: cs.backgroundColor, color: cs.color, radius: cs.borderTopLeftRadius, padding: cs.padding }; };
      return { input: read(document.querySelector('.ch-find input')), button: read(document.querySelector('.ch-find button.ch-panel')), headButton: read(document.querySelector('.ch-head button.ch-panel')), bar: read(document.querySelector('.ch-find')) };
    });
    assert(fit.overflow <= 0 && fit.barOverflow <= 0 && fit.right <= fit.width, label + ': the open bar fits ' + JSON.stringify(fit));
    assert(fit.smallest >= 44, label + ': buttons big enough ' + JSON.stringify(fit));
    // Enter and ↑ go to the older hit (up in the chat), Shift+Enter and ↓ to the newer one (down); the focus never leaves the word.
    await page.keyboard.press('Enter'); await standsOn(48, label + ' enter');
    await page.keyboard.press('ArrowUp'); await standsOn(46, label + ' up');
    await page.keyboard.press('Shift+Enter'); await standsOn(48, label + ' shift+enter');
    await page.keyboard.press('ArrowDown'); await standsOn(50, label + ' down');
    // Enter alone walks through every hit: the twentieth is the last one of the page, one more asks for the next page, and so on to the end.
    for (let seq = 48; seq >= 12; seq -= 2) { await page.keyboard.press('Enter'); await standsOn(seq, label + ' enter-walk ' + seq); }
    assert(!searches.some(row => new URLSearchParams(row).has('before')), label + ': no next page asked before the end of the first');
    await page.keyboard.press('Enter');
    await standsOn(10, label + ' next page by Enter');
    assert(searches.length === 2 && new URLSearchParams(searches.at(-1)).get('before') === '12', label + ': the next page was asked once: ' + searches.join(' '));
    await page.locator('.ch-find-state', { hasText: say.all }).waitFor({ timeout: 8000 });
    // The oldest hit, and one more Enter begins again at the newest; Shift+Enter at the newest goes to the oldest one.
    for (const seq of [8, 6, 4, 2]) { await page.keyboard.press('Enter'); await standsOn(seq, label + ' older ' + seq); }
    await page.keyboard.press('Enter'); await standsOn(50, label + ' round');
    await page.keyboard.press('Shift+Enter'); await standsOn(2, label + ' back round');
    await page.keyboard.press('ArrowDown'); await standsOn(4, label + ' newer 4');
    await page.keyboard.press('ArrowUp'); await standsOn(2, label + ' older 2');
    await page.keyboard.press('ArrowUp'); await standsOn(50, label + ' round again');
    assert(searches.length === 2, label + ': the pages are asked once: ' + searches.length);
    assert(await page.evaluate(() => history.length) === entries, label + ': no address in the history');
    // Keys with the screen reader: names of the three buttons, the number of the hit in the status.
    for (const name of [say.prev, say.next, say.close]) assert(await bar.getByRole('button', { name, exact: true }).count() === 1, label + ': button ' + name);
    one.status = await page.locator('.ch-find-state').evaluate(node => node.textContent);
    assert(one.status.includes(say.number + ' 1'), label + ': the status says which hit: ' + one.status);
    // The buttons do what the keys do: "previous" (↑) to the older hit, "next" (↓) back to the newer one.
    await bar.getByRole('button', { name: say.prev, exact: true }).click(); await page.waitForTimeout(200);
    assert((await found())[0].includes('Nr. 48'), label + ': the button previous (up, older)');
    await bar.getByRole('button', { name: say.next, exact: true }).click(); await page.waitForTimeout(200);
    assert((await found())[0].includes('Nr. 50'), label + ': the button next (down, newer)');
    // No hit; then a word that holds again.
    await page.locator('.ch-find input').fill('zzzz');
    await page.locator('.ch-find-state', { hasText: say.none }).waitFor({ timeout: 8000 });
    assert(await page.locator('.ch-message.found').count() === 0, label + ': nothing outlined without a hit');
    assert(await bar.getByRole('button', { name: say.prev, exact: true }).isDisabled() && await bar.getByRole('button', { name: say.next, exact: true }).isDisabled(), label + ': both off without a hit');
    // One sign is a word too: it is asked, and without a hit that is said.
    await page.locator('.ch-find input').fill('?');
    await page.locator('.ch-find-state', { hasText: say.none }).waitFor({ timeout: 8000 });
    assert(searches.at(-1).includes('q=%3F'), label + ': a single sign is searched: ' + searches.at(-1));
    // The search failed: it says so and asks again on the button.
    failing = true;
    await page.locator('.ch-find input').fill('zement');
    await page.getByText(say.failed).waitFor({ timeout: 8000 });
    failing = false;
    await page.getByRole('button', { name: say.retry, exact: true }).click();
    await standsOn(50, label + ' again');
    if (proof) await page.screenshot({ path: `${proof}/suche-${label}-nach-erneut.png` });
    // Escape closes the bar from a button too, takes the outline away and gives the focus back to the magnifier.
    await bar.getByRole('button', { name: say.next, exact: true }).focus();
    await page.keyboard.press('Escape');
    await page.locator('.ch-find').waitFor({ state: 'detached' });
    assert(await page.locator('.ch-message.found').count() === 0, label + ': no outline after closing');
    assert(await page.evaluate(() => document.activeElement?.getAttribute('aria-controls') === 'ch-find'), label + ': the focus is back on the magnifier');
    assert(await lens.getAttribute('aria-expanded') === 'false', label + ': the magnifier says closed');
    assert(await wide() <= 0, label + ': overflow ' + await wide());
    // Escape in the word closes it as well, and so does the magnifier.
    await lens.click(); await bar.waitFor(); await page.keyboard.press('Escape');
    await page.locator('.ch-find').waitFor({ state: 'detached' });
    await lens.click(); await bar.waitFor(); await lens.click();
    await page.locator('.ch-find').waitFor({ state: 'detached' });
  }
  // A word typed letter by letter: the count follows every letter, the chat moves once, to the newest hit of the word.
  await page.evaluate(() => { sessionStorage.setItem('test-language', 'de'); localStorage.setItem('lumen-language', 'de'); localStorage.setItem('lumen-appearance', 'glass'); });
  const openBar = async () => {
    await page.goto(origin + '/?app=chat&chat=' + chat);
    await page.locator('.ch-stream').getByText('Anderes Thema Nr. 60').waitFor({ timeout: 15000 });
    await page.locator('.ch-head').getByRole('button', { name: texts.de.lens, exact: true }).click();
    await page.getByRole('search', { name: texts.de.lens, exact: true }).waitFor();
  };
  await openBar();
  await page.evaluate(() => {
    window.outlined = [];
    new MutationObserver(() => {
      const number = /Nr\. (\d+)/.exec(document.querySelector('.ch-message.found')?.innerText ?? '')?.[1];
      if (number && window.outlined.at(-1) !== number) window.outlined.push(number);
    }).observe(document.body, { subtree: true, childList: true, attributes: true });
  });
  searches.length = 0; stretches = 0;
  await page.keyboard.type('fenster', { delay: 40 });
  await standsOn(9, 'typed');
  await page.waitForTimeout(500);
  results.typed = { outlined: await page.evaluate(() => window.outlined), stretches, searches: searches.length };
  assert(results.typed.outlined.join() === '9' && stretches === 1, 'the chat moves once, to the hit of the whole word: ' + JSON.stringify(results.typed));
  // Enter before the chat has moved: the bar stands on the newest hit already, so it goes on to the older one, and the move
  // still to come does not pull it back.
  await openBar();
  await page.keyboard.type('zemen');
  await page.evaluate(() => {
    const field = document.querySelector('.ch-find input'), state = () => document.querySelector('.ch-find-state')?.textContent ?? '';
    new MutationObserver((_, watch) => {
      if (field.value !== 'zement' || !state().includes('mehr als')) return;
      watch.disconnect();
      field.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
    }).observe(document.querySelector('.ch-find'), { subtree: true, childList: true, characterData: true });
  });
  // The five letters before are answered and shown, then comes the sixth.
  await standsOn(50, 'five letters');
  await page.locator('.ch-find input').fill('');
  await page.waitForFunction(() => !document.querySelector('.ch-message.found'));
  await page.locator('.ch-find input').fill('zement');
  await standsOn(48, 'quick Enter');
  await page.waitForTimeout(500);
  assert((await found())[0].includes('Nr. 48'), 'quick Enter: nothing pulls it back: ' + await found());
  await page.keyboard.press('Enter'); await standsOn(46, 'Enter after the quick one');
  // The window over all apps stays, and has no chip of a chat any more.
  await page.evaluate(() => { sessionStorage.setItem('test-language', 'de'); localStorage.setItem('lumen-language', 'de'); });
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(origin + '/?app=chat&chat=' + chat);
  await page.locator('.ch-stream').getByText('Anderes Thema Nr. 60').waitFor({ timeout: 15000 });
  await page.getByRole('button', { name: 'Suchen', exact: true }).first().click();
  await page.locator('dialog[open]').waitFor();
  assert(await page.locator('dialog[open] .sx-chip', { hasText: /^In „/ }).count() === 0, 'the window has no chip of one chat');
  assert(errors.length === 0, 'page errors: ' + errors.join(' | '));
  return results;
}
