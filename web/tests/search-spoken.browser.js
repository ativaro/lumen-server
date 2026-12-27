async (page, screenshot) => {
  // What was said in a meeting is found by the search of the open chat and by the one over all apps, and a press opens the
  // transcript at that very line, also where two were said in the same second; a Mitteilung or a source of Lumen with the
  // line's number does the same. Going through the hits opens nothing. Behind the transcript the chat stays where it stood
  // (one that was not on the page shows its newest), and from a source of Lumen there is a way back to the answer. Mocked
  // API; 1440 and 390 px, German and English, Graphite and Atelier.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [];
  const person = (n, name) => ({ id: '40000000-0000-4000-8000-00000000000' + n, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + n, admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben');
  const chat = '60000000-0000-4000-8000-000000000001', meeting = '80000000-0000-4000-8000-000000000001', names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  // Both have read all there is: a chat opens at its end, not at a line „Neu ab hier“.
  const head = { id: chat, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, members: [anna, ben].map(row => ({ id: row.id, since: 0, read: 1000, delivered: 1000 })) };
  const began = new Date(Date.now() - 3600000), after = seconds => new Date(began.getTime() + seconds * 1000).toISOString();
  const message = (seq, text) => ({ id: '70000000-0000-4000-8000-' + String(seq).padStart(12, '0'), seq, sender: ben.id, text, note: null, about: null, created: after(0) });
  // More than the page holds at once, and the lines stand far before the newest: the stretch around one of them is another.
  const all = [message(1, 'Der Preis steht noch aus'), message(9, 'Bis morgen'), ...Array.from({ length: 240 }, (_, at) => message(100 + at, 'Nachricht ' + at))];
  // What the server answers to a read of the chat: the newest page, the stretch around a number, or what came after one.
  const read = query => {
    const around = query.get('around'), at = query.get('at') ?? (around && all.find(row => row.id === around).seq), since = query.get('after'), to = query.get('to');
    if (at) {
      const down = all.filter(row => row.seq <= +at), up = all.filter(row => row.seq > +at);
      return { messages: [...down.slice(-25), ...up.slice(0, 25)], older: down.length > 25, more: up.length > 25 };
    }
    if (since) return { messages: to ? [] : all.filter(row => row.seq > +since), more: !!to && all.some(row => row.seq > +to) };
    const rows = all.filter(row => row.seq < +(query.get('before') ?? Infinity));
    return { messages: rows.slice(-50), older: rows.length > 50, more: false };
  };
  // Two people in the same second: only the number tells the second line from the first.
  const lines = [{ number: 2, at: after(5), from: 'Anna', words: 'Fangen wir an' }, { number: 3, at: after(70), from: 'Anna', words: 'Was kostet es denn' },
    { number: 4, at: after(70.4), from: 'Ben', words: 'Zum Preis sage ich vierzig Euro je Meter, mit Lieferung und Aufbau am selben Tag' },
    ...Array.from({ length: 30 }, (_, at) => ({ number: 10 + at, at: after(100 + at), from: 'Anna', words: 'Weiter im Text ' + at }))];
  const where = { group: true, name: 'Gartenhaus', icon: 'house', peer: null, chat };
  // A second chat, and what she asked Lumen for herself in each: the answers name lines said in the first one.
  const other = '60000000-0000-4000-8000-000000000002', hallo = { ...message(900, 'Hallo aus der Küche'), seq: 1 };
  const second = { ...head, id: other, name: 'Küche' };
  const source = number => `[${number}](/?app=chat&chat=${chat}&message=${number})`;
  const run = (n, result) => ({ task: '90000000-0000-4000-8000-00000000000' + n, key: 'k' + n, message: null, created: after(0), state: 'completed', question: 'Was wurde zum Preis gesagt?', result,
    steps: 0, waiting: 0, woken: false, about: null, cards: [], sent: true });
  const answered = { [chat]: run(1, 'Ben nennt vierzig Euro je Meter ' + source(4) + '.'), [other]: run(2, 'Gesagt im Gartenhaus ' + source(4) + '.') };
  const hits = [
    { id: '4', seq: 4, sender: ben.id, text: lines[2].words, created: lines[2].at, said: { from: 'Ben', meeting: 'Angebot für den Zaun' }, ...where },
    { ...all[0], lumen: false, file: null, voice: null, links: 0, ...where },
  ];
  let asked = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => localStorage.setItem('lumen-language', sessionStorage.getItem('test-language') || 'de'));
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [{ ...head, unread: 0, last: all.at(-1) }, { ...second, unread: 0, last: hallo }], names });
    const stretch = { admin: false, marks: [], reactions: [], links: [], names, pins: [], older: false, more: false };
    if (path === '/api/chats/' + chat && method === 'GET') {
      const at = url.searchParams.get('at');
      if (at) asked.push(at);
      return send({ ...head, ...stretch, ...read(url.searchParams), runs: [answered[chat]], ...at === '4' ? { spoken: { meeting, line: 4 } } : {} });
    }
    if (path === '/api/chats/' + other && method === 'GET') return send({ ...second, ...stretch, messages: url.searchParams.has('after') ? [] : [hallo], runs: [answered[other]] });
    if (path === '/api/meetings/' + meeting + '/lines') return send({ title: 'Angebot für den Zaun', began: began.toISOString(), ended: after(200), script: true, lines });
    if (path === '/api/search') return send({ groups: [{ app: 'chat', hits, next: null }], names });
    if (path === '/api/chats/people') return send({ people: [] });
    if (path.endsWith('/read')) return send({});
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'graphite' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (path === '/api/calendar/overview') return send([]);
    if (path === '/api/acts') return send([]);
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions'].includes(path)) return send([]);
    return send({});
  });
  const words = { de: { lens: 'In diesem Chat suchen', search: 'Suchen', said: 'Gesagt in „Angebot für den Zaun“', script: 'Mitschrift', close: 'Nebenansicht schließen',
      open: 'Lumen öffnen', source: 'Beleg 4 zeigen', back: 'Zurück zu Lumen' },
    en: { lens: 'Search in this chat', search: 'Search', said: 'Said in “Angebot für den Zaun”', script: 'Transcript', close: 'Close side view',
      open: 'Open Lumen', source: 'Show source 4', back: 'Back to Lumen' } };
  // What stands wrong behind a transcript is told at the end, all of it at once.
  const results = [], wrong = [];
  const check = (value, message) => { if (!value) wrong.push(message); };
  for (const [language, theme] of [['de', 'graphite'], ['en', 'atelier']]) for (const width of [1440, 390]) {
    const t = words[language], label = `${language}-${theme}-${width}`;
    await page.setViewportSize({ width, height: width < 500 ? 780 : 900 });
    await page.goto(origin + '/__start');
    await page.evaluate(([l, look]) => { sessionStorage.setItem('test-language', l); localStorage.setItem('lumen-language', l); localStorage.setItem('lumen-appearance', look); }, [language, theme]);
    await page.goto(origin + '/?app=chat&chat=' + chat);
    const script = page.getByRole('complementary', { name: t.script }), stood = script.locator('li[aria-current=true]');
    const atTheLine = async how => {
      await stood.waitFor({ timeout: 8000 });
      assert((await stood.innerText()).includes('vierzig Euro') && await stood.evaluate(node => node === document.activeElement), label + ': ' + how + ' opens at the very line: ' + await stood.innerText());
    };
    const shut = () => script.getByRole('button', { name: t.close }).click();
    // In the chat: the newest hit was said. Its line stands under the bar, the word keeps the focus, nothing opens.
    await page.locator('.ch-head').getByRole('button', { name: t.lens, exact: true }).click();
    await page.keyboard.type('preis');
    const line = page.locator('.ch-find-said');
    await line.waitFor({ timeout: 8000 });
    const text = await line.innerText();
    assert(text.includes('Ben: Zum Preis') && text.includes(t.said) && await line.locator('mark').count() === 1, label + ': who, the line and the meeting: ' + text);
    await page.waitForTimeout(300);
    assert(await page.getByRole('textbox', { name: t.lens }).evaluate(node => node === document.activeElement) && !await script.count() && !asked.length, label + ': typing opens nothing');
    await page.keyboard.press('Enter');
    await page.locator('.ch-message.found').waitFor();
    assert(!await line.count(), label + ': the older hit is a message');
    await page.keyboard.press('ArrowDown');
    await line.waitFor();
    assert(!await script.count() && !await page.locator('.ch-message.found').count(), label + ': going back to the spoken one opens nothing');
    let fit = await page.evaluate(() => ({ page: document.documentElement.scrollWidth - innerWidth, bar: (bar => bar.scrollWidth - bar.clientWidth)(document.querySelector('.ch-find')) }));
    assert(fit.page <= 0 && fit.bar <= 0, label + ': the bar fits ' + JSON.stringify(fit));
    if (screenshot) await screenshot(label + '-bar');
    await line.click();
    await atTheLine('a press under the bar');
    if (screenshot) await screenshot(label + '-script');
    await shut();
    // Again, after closing it.
    await line.click();
    await atTheLine('a second press');
    await shut();
    // Over all apps.
    await page.keyboard.press('Control+k');
    const dialog = page.getByRole('dialog', { name: t.search });
    await dialog.getByRole('textbox', { name: t.search }).fill('preis');
    const hit = dialog.locator('.sx-hit').first();
    await hit.waitFor({ timeout: 8000 });
    const row = await hit.innerText();
    assert(row.includes('Gartenhaus') && row.includes('Ben: Zum Preis') && row.includes(t.said), label + ': the hit in the window: ' + row);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), label + ': wider than the window');
    if (screenshot) await screenshot(label + '-window');
    await hit.click();
    await atTheLine('the hit of all apps');
    // A Mitteilung and a source of Lumen are addresses with the line's number.
    asked = [];
    await page.goto(origin + '/?app=chat&chat=' + chat + '&message=4');
    await atTheLine('the address');
    assert(asked.includes('4'), label + ': the address asks the chat at the number: ' + asked);
    asked = [];
    // Behind the transcript the chat stands where it stood. Each time the page reads once more while it is open.
    const stream = page.locator('.ch-stream'), newest = page.locator('[data-message="' + all.at(-1).id + '"]');
    const readAgain = () => page.waitForTimeout(500);
    // The first message that shows in the list.
    const top = () => stream.evaluate(node => {
      const edge = node.getBoundingClientRect().top;
      return [...node.querySelectorAll('[data-message]')].find(row => row.getBoundingClientRect().bottom > edge + 4)?.textContent;
    });
    const atTheEnd = async how => {
      await readAgain();
      const now = await stream.evaluate(node => ({ below: Math.round(node.scrollHeight - node.scrollTop - node.clientHeight), high: node.clientHeight }));
      check(await newest.count() && now.high && now.below < 80, label + ': ' + how + ' stands at the newest: ' + JSON.stringify(now) + ' ' + await top());
    };
    const search = async () => {
      await page.keyboard.press('Control+k');
      await dialog.getByRole('textbox', { name: t.search }).fill('preis');
      await dialog.locator('.sx-hit').first().click();
      await atTheLine('the hit of the search');
      await readAgain();
    };
    await shut();
    await atTheEnd('from a Mitteilung');
    const open = async () => { await page.goto(origin + '/?app=chat&chat=' + chat); await newest.waitFor(); };
    await open();
    await search();
    await shut();
    await atTheEnd('after a hit of the search');
    if (screenshot) await screenshot(label + '-behind');
    // Further up in the chat.
    await open();
    await stream.evaluate(node => { node.scrollTop = node.scrollHeight / 2; });
    const stoodAt = await top();
    await search();
    await shut();
    await readAgain();
    check(await top() === stoodAt, label + ': further up the chat stays where it was: ' + stoodAt + ' -> ' + await top());
    // From another chat.
    await page.goto(origin + '/?app=chat&chat=' + other);
    await page.locator('[data-message="' + hallo.id + '"]').waitFor();
    await search();
    await shut();
    await atTheEnd('from another chat');
    // A source of Lumen's answer: its place goes to the transcript, and there is a way back to it.
    const lumen = page.getByRole('complementary', { name: 'Lumen' }), back = page.locator('.ch-backlumen');
    const press = async () => {
      await page.locator('.ch-head').getByRole('button', { name: t.open, exact: true }).click();
      await lumen.getByRole('link', { name: t.source }).click();
      await atTheLine('a source of Lumen');
      await readAgain();
      await shut();
      await readAgain();
    };
    await press();
    const offered = await back.count() === 1;
    check(offered && await back.innerText() === t.back, label + ': after a source of Lumen there is a way back to the answer');
    if (screenshot) await screenshot(label + '-back');
    if (offered) {
      await back.click();
      await lumen.getByRole('link', { name: t.source }).waitFor();
      await atTheEnd('after a source of Lumen');
    }
    // One that leads to another chat: the way back would open that chat's Lumen, so there is none.
    await page.goto(origin + '/?app=chat&chat=' + other);
    await press();
    check(!await back.count(), label + ': no way back in another chat than the one asked in');
    await atTheEnd('a source that leads to another chat');
    asked = [];
    results.push(label);
  }
  assert(!wrong.length, wrong.join('\n'));
  assert(!errors.length, 'Page errors: ' + errors.join('; '));
  return { passed: true, results };
}
