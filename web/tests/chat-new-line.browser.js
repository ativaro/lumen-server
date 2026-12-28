async page => {
  // The line „Neu ab hier“ carries the button „Was ist passiert?“: the same sentence to Lumen as the button in the Lumen
  // panel, with the first message that was new, asked beside the chat. The line itself stays a separator and holds no
  // control (a reader of the screen skips what is inside a separator); the button is next to it and reachable by keyboard.
  // German and English, 1440 and 375 px. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [], asked = [], other = [];
  const person = (id, name) => ({ id: '40000000-0000-4000-8000-00000000000' + id, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + id, admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben');
  const moving = '60000000-0000-4000-8000-000000000001';
  const names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  // Anna read to message 1. Her own words and a withdrawn message do not count.
  const members = [{ id: anna.id, since: 0, read: 1, delivered: 1 }, { id: ben.id, since: 0, read: 6, delivered: 6 }];
  const now = Date.now(), at = seq => new Date(now - (30 - seq) * 60000).toISOString();
  const say = (seq, text) => ({ id: '70000000-0000-4000-8000-00000000000' + seq, seq, sender: ben.id, text, note: null, about: null, created: at(seq) });
  const messages = [say(1, 'Aufzug geklärt'), { ...say(2, 'Schon unterwegs'), sender: anna.id }, { ...say(3, ''), withdrawn: true },
    say(4, 'Umzugswagen kommt um acht'), say(5, 'Wer bringt die Kisten?'), { ...say(6, 'Ich'), sender: anna.id }];
  const room = { id: moving, kind: 'group', name: 'Umzug Büro', icon: 'house', muted: false, unread: 2, members, last: messages.at(-1) };
  const task = '90000000-0000-4000-8000-000000000001';
  let runs = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(theme => { try { localStorage.setItem('lumen-language', sessionStorage.getItem('test-language') || 'de'); if (theme) localStorage.setItem('lumen-appearance', theme); } catch {} }, process.env.THEME || '');
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [room], names });
    if (path === '/api/chats/' + moving && method === 'GET') return send({ ...room, admin: false, messages, marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs });
    if (path === '/api/chats/' + moving + '/lumen' && method === 'POST') {
      const body = request.postDataJSON();
      asked.push(body.prompt);
      runs = [{ task, key: body.key, message: null, created: new Date().toISOString(), state: 'completed', question: body.prompt, result: 'Das ist passiert.' }];
      return send({ task });
    }
    if (path.endsWith('/read') && method === 'POST') return send({ id: moving });
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (path === '/api/calendar/overview') return send([]);
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions', '/api/acts'].includes(path)) return send([]);
    if (method !== 'GET') other.push(method + ' ' + path);
    return send({});
  });
  const wide = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const words = {
    de: { line: 'Neu ab hier', button: 'Was ist passiert?', since: 'Neu sind für mich die Nachrichten ab Nummer 4.', asked: 'Gefragt im Chat „Umzug Büro“ (Chat-Kennung ' + moving + ').', alone: 'Die Antwort sehe nur ich.', panel: 'Nebenansicht schließen' },
    en: { line: 'New from here', button: 'What happened?', since: 'New for me are the messages from number 4 on.', asked: 'Asked in the chat “Umzug Büro” (chat ID ' + moving + ').', alone: 'Only I see the answer.', panel: 'Close side view' },
  };
  const results = {};
  for (const language of ['de', 'en']) {
    const w = words[language];
    await page.evaluate(value => sessionStorage.setItem('test-language', value), language);
    for (const [label, size] of [['1440', { width: 1440, height: 900 }], ['375', { width: 375, height: 780 }]]) {
      const one = results[language + '-' + label] = {};
      asked.length = 0; runs = [];
      await page.setViewportSize(size);
      await page.goto(origin + '/?app=chat&chat=' + moving);
      const line = page.locator('.ch-new');
      await line.waitFor({ timeout: 15000 });
      // The line is a separator with its words; the button is next to them, not inside.
      assert(await page.locator('[role=separator]:has(button)').count() === 0, 'no control inside a separator');
      assert((await line.locator('[role=separator]').innerText()) === w.line, 'the line says ' + w.line);
      const button = line.getByRole('button', { name: w.button, exact: true });
      assert(await button.count() === 1, 'one button at the line');
      const fit = await page.evaluate(() => {
        const row = document.querySelector('.ch-new').getBoundingClientRect(), b = document.querySelector('.ch-new button').getBoundingClientRect();
        return { inside: b.left >= row.left - 1 && b.right <= row.right + 1, high: Math.round(b.height), room: Math.round(row.width) };
      });
      one.fit = fit;
      assert(fit.inside && await wide() <= 0, 'the button fits: ' + JSON.stringify(fit));
      const shot = suffix => process.env.BILDER && page.screenshot({ path: process.env.BILDER + '/' + (process.env.THEME || 'glass') + '-neu-' + language + '-' + label + suffix + '.png' });
      await shot('');
      // With the mouse it stays small; where the finger is the pointer it is as high as the search bar and the ring buttons beside it: 44 px.
      const high = () => page.evaluate(() => ({ coarse: matchMedia('(pointer: coarse)').matches, high: Math.round(document.querySelector('.ch-new button').getBoundingClientRect().height) }));
      const mouse = await high();
      assert(mouse.high === (mouse.coarse ? 44 : 28), 'the button is ' + (mouse.coarse ? 44 : 28) + ' px high: ' + JSON.stringify(mouse));
      if (!mouse.coarse) {
        const cdp = await page.context().newCDPSession(page);
        await cdp.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 1 });
        one.finger = await high();
        await shot('-touch');
        assert(one.finger.coarse && one.finger.high === 44 && await wide() <= 0, 'under a finger the button is 44 px high: ' + JSON.stringify(one.finger));
        await cdp.send('Emulation.setTouchEmulationEnabled', { enabled: false });
        await cdp.detach();
      }
      // The keyboard reaches it.
      await button.focus();
      assert(await page.evaluate(() => document.activeElement?.textContent), 'the button takes the focus');
      await page.keyboard.press('Enter');
      for (let i = 0; i < 50 && !asked.length; i++) await page.waitForTimeout(100);
      assert(asked.length === 1, 'one sentence: ' + asked);
      const prompt = asked[0];
      one.prompt = prompt;
      assert(prompt.startsWith(w.button) && prompt.includes(w.since) && prompt.includes(w.asked) && prompt.includes(w.alone), 'the sentence with its reference: ' + prompt);
      // The panel shows it and its answer; its own button asks the very same words.
      const side = page.locator('.ch-side[aria-label=Lumen]');
      await side.getByText('Das ist passiert.').waitFor({ timeout: 8000 });
      asked.length = 0; runs = [];
      await side.getByRole('button', { name: w.button, exact: true }).click();
      for (let i = 0; i < 50 && !asked.length; i++) await page.waitForTimeout(100);
      assert(asked.length === 1 && asked[0] === prompt, 'the panel asks the same: ' + asked[0] + ' / ' + prompt);
    }
  }
  assert(!other.length, 'no other write: ' + other);
  assert(!errors.length, 'page errors: ' + errors);
  return results;
}
