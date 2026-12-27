async page => {
  // „Was braucht mich?“ at the top of the chat list: every card has the three sentences of the one way of asking Lumen.
  // „Mach das“ and „Später“ are sentences to Lumen about that chat, with the first message that is new for her; „Erledigt“
  // reads the chat to its newest message and says nothing to Lumen. No ranking, no text per kind of action: the model
  // decides what the new messages need. German and English, 1440 and 375 px, the list at its narrowest (264 px). Mocked API.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [], asked = [], reads = [], other = [], keys = new Set();
  const person = (id, name) => ({ id: '40000000-0000-4000-8000-00000000000' + id, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + id, admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben'), cleo = person(3, 'Cleo');
  const direct = '60000000-0000-4000-8000-000000000001', canteen = '60000000-0000-4000-8000-000000000002';
  const names = { [anna.id]: 'Anna', [ben.id]: 'Ben', [cleo.id]: 'Cleo' };
  const member = row => ({ id: row.id, since: 0, read: 0, delivered: 0 });
  const now = Date.now(), at = seq => new Date(now - (30 - seq) * 60000).toISOString();
  const say = (seq, text) => ({ id: '70000000-0000-4000-8000-00000000000' + seq, seq, sender: ben.id, text, note: null, about: null, created: at(seq) });
  const spoken = { [direct]: [say(1, 'Kannst du mir die Schlüssel bringen?'), say(2, 'Bis heute Abend?')], [canteen]: [say(1, 'Speiseplan'), say(2, 'Anna, magst du Freitag kochen?')] };
  const fresh = () => [
    { id: direct, kind: 'direct', name: '', icon: null, muted: false, unread: 2, members: [anna, ben].map(member), last: spoken[direct].at(-1), call: { sender: ben.id, lumen: false, text: spoken[direct][0].text, file: null, voice: null } },
    { id: canteen, kind: 'group', name: 'Kantine', icon: 'house', muted: false, unread: 2, mentioned: true, members: [anna, ben, cleo].map(member), last: spoken[canteen].at(-1), call: { sender: ben.id, lumen: false, text: spoken[canteen][1].text, file: null, voice: null } },
  ];
  let chats = fresh(), runs = [], keepUnread = false;
  const task = '90000000-0000-4000-8000-000000000001';
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(theme => { try { localStorage.setItem('lumen-language', sessionStorage.getItem('test-language') || 'de'); if (theme) localStorage.setItem('lumen-appearance', theme); } catch {} }, process.env.THEME || '');
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats, names });
    const room = chats.find(chat => path === '/api/chats/' + chat.id);
    if (room && method === 'GET') return send({ ...room, admin: false, messages: spoken[room.id], marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs });
    if (path.endsWith('/lumen') && method === 'POST') {
      const body = request.postDataJSON();
      // As the server does it: the same key again answers its task and asks nothing. A page that left before it knew
      // the question had arrived sends it once more.
      if (keys.has(body.key)) return send({ task });
      keys.add(body.key);
      asked.push({ chat: path.split('/')[3], prompt: body.prompt });
      runs = [{ task, key: body.key, message: null, created: new Date().toISOString(), state: 'completed', question: body.prompt, result: 'Antwort von Lumen.' }];
      return send({ task });
    }
    if (path.endsWith('/read') && method === 'POST') {
      const chat = path.split('/')[3];
      reads.push({ chat, seq: request.postDataJSON().seq });
      // The server counts from what was read.
      const row = chats.find(item => item.id === chat);
      if (row && !keepUnread) { row.unread = 0; row.mentioned = false; }
      return send({ id: chat });
    }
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
  const main = page.locator('#main-content');
  const wide = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const results = {};
  // The page before is gone first: an open chat of it would read the new state, as the server would.
  const again = async change => {
    await page.goto('about:blank');
    asked.length = 0; reads.length = 0; runs = []; chats = fresh(); change?.(chats);
    await page.goto(origin + '/?app=chat');
    await page.locator('.ch-foryou').waitFor({ timeout: 15000 });
  };
  const words = {
    de: { card: 'Was braucht mich?', do: 'Mach das', later: 'Später', done: 'Erledigt', why: 'Warum?', direct: 'Ben', remind: 'Erinnere mich in einer Stunde an diesen Chat.', since: 'Neu sind für mich die Nachrichten ab Nummer 1.', asked: 'Gefragt im Chat „Ben“ (Chat-Kennung ' + direct + ').' },
    en: { card: 'What needs me?', do: 'Do this', later: 'Later', done: 'Completed', why: 'Why?', direct: 'Ben', remind: 'Remind me about this chat in an hour.', since: 'New for me are the messages from number 1 on.', asked: 'Asked in the chat “Ben” (chat ID ' + direct + ').' },
  };
  for (const language of ['de', 'en']) {
    const w = words[language];
    await page.evaluate(value => sessionStorage.setItem('test-language', value), language);
    // 1440 px, 375 px, and 1000 px, where the list is at its narrowest (264 px).
    for (const [label, size] of [['1440', { width: 1440, height: 900 }], ['375', { width: 375, height: 780 }], ['1000', { width: 1000, height: 800 }]]) {
      const one = results[language + '-' + label] = {};
      await page.setViewportSize(size);
      await again();
      const card = page.locator('.ch-foryou');
      assert((await card.locator('h2').innerText()) === w.card, 'heading: ' + await card.locator('h2').innerText());
      assert(await card.locator('li').count() === 2, 'two cards: ' + await card.locator('li').count());
      // Each card names its chat in every button, so that a reader of the screen can tell the three of one kind apart.
      for (const title of ['Ben', 'Kantine'])
        for (const name of [w.do, w.later, w.done])
          assert(await card.getByRole('button', { name: name + ': ' + title, exact: true }).count() === 1, 'a button "' + name + ': ' + title + '"');
      assert(await card.getByRole('button', { name: w.why, exact: true }).count() === 2, 'Warum? stays on both cards');
      // What she is wanted for stands in the card, in a group with who wrote it.
      assert((await card.locator('li .ch-words').allInnerTexts()).join('|') === 'Kannst du mir die Schlüssel bringen?|Ben: Anna, magst du Freitag kochen?', 'the words of the cards: ' + await card.locator('li .ch-words').allInnerTexts());
      // Nothing past the edge of the list or the page; every button as high as a finger needs it on a phone.
      const fit = await page.evaluate(() => {
        const box = document.querySelector('.ch-foryou').getBoundingClientRect();
        const buttons = [...document.querySelectorAll('.ch-foryou button')].map(b => { const r = b.getBoundingClientRect(); return { text: b.textContent, left: r.left, right: r.right, height: Math.round(r.height), cut: b.scrollWidth - b.clientWidth }; });
        return { list: Math.round(document.querySelector('.ch-list').getBoundingClientRect().width), buttons, inside: buttons.every(b => b.left >= box.left - 1 && b.right <= box.right + 1), cut: Math.max(...buttons.map(b => b.cut)), small: Math.min(...buttons.map(b => b.height)) };
      });
      one.list = fit.list; one.smallest = fit.small;
      assert(fit.inside && fit.cut <= 0 && await wide() <= 0, 'the buttons fit: ' + JSON.stringify(fit));
      assert(fit.small >= 28, 'buttons are high enough: ' + fit.small);
      if (label === '1000') assert(fit.list === 264, 'narrowest list: ' + fit.list);
      if (process.env.BILDER) await page.screenshot({ path: process.env.BILDER + '/' + (process.env.THEME || 'glass') + '-braucht-' + language + '-' + label + '.png' });

      // „Mach das“: one sentence to Lumen about this chat, with the first new message; nothing says what the messages need.
      await card.getByRole('button', { name: w.do + ': Ben', exact: true }).click();
      await page.locator('.ch-side[aria-label=Lumen]').waitFor();
      for (let i = 0; i < 50 && !asked.length; i++) await page.waitForTimeout(100);
      assert(asked.length === 1 && asked[0].chat === direct, 'one sentence about the chat: ' + JSON.stringify(asked));
      const prompt = asked[0].prompt;
      one.doPrompt = prompt;
      assert(prompt.includes(w.asked) && prompt.includes(w.since), 'the chat and the first new message: ' + prompt);
      assert(!/Antwort(en)? (schreiben|an)|Aufgabe anlegen|zusag|reply|create a task|accept/i.test(prompt), 'no kind of action is named: ' + prompt);
      assert(!reads.some(row => row.seq === 0), 'nothing was read to zero');

      // „Später“: the sentence of the reminder, same reference.
      await again();
      await card.getByRole('button', { name: w.later + ': Ben', exact: true }).click();
      for (let i = 0; i < 50 && !asked.length; i++) await page.waitForTimeout(100);
      assert(asked.length === 1 && asked[0].prompt.startsWith(w.remind) && asked[0].prompt.includes(direct) && asked[0].prompt.includes(w.since), 'the reminder: ' + JSON.stringify(asked));
      one.laterPrompt = asked[0].prompt;

      // „Warum?“ is as it was.
      await again();
      await card.getByRole('button', { name: w.why, exact: true }).first().click();
      for (let i = 0; i < 50 && !asked.length; i++) await page.waitForTimeout(100);
      assert(asked.length === 1 && asked[0].prompt.startsWith(language === 'de' ? 'Warum braucht mich das?' : 'Why does this need me?'), 'warum: ' + JSON.stringify(asked));

      // „Erledigt“: the chat is read to its newest message, Lumen is not asked, the chat does not open, the card goes.
      await again();
      await card.getByRole('button', { name: w.done + ': Ben', exact: true }).click();
      for (let i = 0; i < 50 && !reads.length; i++) await page.waitForTimeout(100);
      assert(reads.length === 1 && reads[0].chat === direct && reads[0].seq === 2, 'read to the newest message: ' + JSON.stringify(reads));
      // The list reads again when the chat was read: its card is gone, the other one stays.
      await page.waitForFunction(() => document.querySelectorAll('.ch-foryou li').length === 1, null, { timeout: 8000 });
      const left = (await card.locator('li b').allInnerTexts()).join('|');
      assert(left === 'Kantine', 'only the other card stays: ' + left);
      assert(asked.length === 0, 'nothing is said to Lumen: ' + JSON.stringify(asked));
      assert(await page.locator('.ch-page[data-open=true]').count() === 0, 'the chat did not open');

      // The chat of the card is open already (the list stays beside it, not on a phone; its card stays while it is unread): „Später“ still asks, with the same reference.
      if (label !== '375') {
        keepUnread = true;
        await again();
        await main.locator('.ch-rows button', { hasText: 'Bis heute Abend?' }).click();
        await page.locator('.ch-page[data-open=true]').waitFor();
        await page.locator('.ch-foryou li').first().waitFor();
        await page.locator('.ch-foryou').getByRole('button', { name: w.later + ': Ben', exact: true }).click();
        for (let i = 0; i < 50 && !asked.length; i++) await page.waitForTimeout(100);
        keepUnread = false;
        assert(asked.length === 1 && asked[0].chat === direct && asked[0].prompt.startsWith(w.remind) && asked[0].prompt.includes(w.since), 'asked in the chat that is open already: ' + JSON.stringify(asked));
        one.openAlready = true;
      }
    }
  }
  // A message that is only a reference has no words: the card names the thing, as the chat's line does.
  await page.evaluate(() => sessionStorage.setItem('test-language', 'de'));
  for (const [label, size] of [['1440', { width: 1440, height: 900 }], ['375', { width: 375, height: 780 }]]) {
    await page.setViewportSize(size);
    await again(rows => { rows[0].call = { sender: ben.id, lumen: false, text: '', file: null, voice: null, links: 1, link: { kind: 'event', id: task, title: 'Zahnarzt am Freitag' } }; });
    assert((await page.locator('.ch-foryou li').first().locator('.ch-words').allInnerTexts()).join('|') === 'Zahnarzt am Freitag', 'the thing of a bare message stands in its card');
    if (process.env.BILDER) await page.screenshot({ path: process.env.BILDER + '/' + (process.env.THEME || 'glass') + '-braucht-sache-' + label + '.png' });
  }
  assert(!other.length, 'no other write: ' + other);
  assert(!errors.length, 'page errors: ' + errors);
  return results;
}
