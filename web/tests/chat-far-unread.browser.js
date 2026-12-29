async page => {
  // More unread than one page holds (more than 50, more than 100): the chat still opens at „Neu ab hier“, reads on
  // downwards like from the middle of the history, and read is only what the page reached from her mark on. Whoever reads
  // to the end of what is there gets the next messages by themselves, without the page moving; the button stays for the
  // keyboard and for a read that failed. German and English, PC and phone. The mocked API pages like the server (`show`
  // in rust/src/chat.rs). No server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const id = n => '80000000-0000-4000-8000-' + String(n).padStart(12, '0');
  const anna = { id: id(1), name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic', admin: false };
  const ben = id(2), names = { [anna.id]: 'Anna', [ben]: 'Ben' }, meeting = id(3);
  const at = seq => new Date(Date.now() - (900 - seq) * 1000).toISOString();
  const chats = new Map(), reads = [], opened = [], errors = [];
  // Which reads of one chat fail: all of them, or only those around a number.
  let down = 0, deaf = 0, slow = 0, offline = false;
  // Reads for the next page below a stretch (`after` without `to`), also the refused ones.
  let further = 0;
  // A read for more below a stretch held back until released, by chat: `next` page or `read` of what is there.
  let gate = {};
  const say = (chat, sender = ben, text) => {
    const seq = chat.number = chat.number + 1;
    chat.messages.push({ id: id(chat.n * 1000 + seq), seq, sender, text: text ?? 'Nachricht ' + seq + ' in ' + chat.name, note: null, about: null, created: at(seq) });
  };
  // `spoken`: numbers that went to lines said in a meeting (one numbering), so no message has them.
  const chat = (n, name, count, read, spoken = []) => {
    const one = { n, id: id(100 + n), kind: 'group', name, icon: 'house', number: 0, spoken, messages: [], members: [{ id: anna.id, since: 0, read, delivered: count }, { id: ben, since: 0, read: count, delivered: count }] };
    chats.set(one.id, one);
    while (one.number < count) { if (spoken.includes(one.number + 1)) one.number++; else say(one); }
    return one;
  };
  const few = chat(1, 'Wenig', 30, 20), exact = chat(2, 'Genau', 80, 30), many = chat(3, 'Reise', 115, 40), lots = chat(4, 'Umzug', 300, 40),
    talked = chat(5, 'Besprochen', 130, 42, [41, 42, 43, 44]),
    // Opened by one step only: the device holds no longer stretch of it.
    other = chat(6, 'Garten', 115, 40),
    // All of its unread ones are on the newest page, and more than a screenful of them.
    pulled = chat(7, 'Gezogen', 70, 30);
  many.messages.find(message => message.seq === 50).thread = 45;

  const row = one => ({ id: one.id, kind: one.kind, name: one.name, icon: one.icon, muted: false, members: one.members, last: one.messages.at(-1),
    unread: one.messages.filter(message => message.seq > one.members[0].read && message.sender !== anna.id).length });
  // `show`: 50 of the latest or before a number, 200 after one, or 25 up to and 25 after one.
  const show = (one, query) => {
    const number = name => query.has(name) ? Number(query.get(name)) : null;
    const thread = number('thread'), after = number('after'), to = number('to'), before = number('before');
    const all = thread ? one.messages.filter(message => message.seq === thread || message.thread === thread) : one.messages;
    const around = query.has('around') ? one.messages.find(message => message.id === query.get('around')).seq : number('at');
    let messages, older, more;
    if (around !== null) {
      const upTo = all.filter(message => message.seq <= around), above = all.filter(message => message.seq > around);
      messages = [...upTo.slice(-25), ...above.slice(0, 25)]; older = upTo.length > 25; more = above.length > 25;
    } else if (after !== null) {
      const above = all.filter(message => message.seq > after);
      messages = to === null ? above.slice(0, 200) : []; more = to === null ? above.length > 200 : all.some(message => message.seq > to);
    } else {
      const below = all.filter(message => message.seq < (before ?? Infinity));
      messages = below.slice(-50); older = below.length > 50;
    }
    const spoken = number('at') !== null && one.spoken.includes(number('at'));
    // A reference comes only with the range asked for, as on the server: a read for more, up to `to` or to the end.
    const lower = number('from') ?? messages[0]?.seq ?? 0, upper = to ?? (after !== null ? one.number : messages.at(-1)?.seq ?? 0);
    const links = (one.links ?? []).filter(link => link.seq >= lower && link.seq <= upper)
      .map(link => ({ message: id(one.n * 1000 + link.seq), how: 'shared', kind: 'note', id: id(900000 + link.seq), title: link.title, read: true }));
    return { id: one.id, kind: one.kind, name: one.name, icon: one.icon, admin: false, muted: false, members: one.members, messages,
      reactions: [], links, marks: [], names, pins: [], threads: [], changed: one.changed ?? [], runs: one.runs ?? [],
      ...older !== undefined && { older }, ...more !== undefined && { more }, ...spoken && { spoken: { meeting, line: number('at') } } };
  };

  page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(() => localStorage.setItem('lumen-language', sessionStorage.getItem('test-language') || 'de'));
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method(), send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats') return send({ chats: [...chats.values()].map(row), names });
    const found = path.match(/^\/api\/chats\/([^/]+)(\/read|\/messages)?$/), one = found && chats.get(found[1]);
    if (one && method === 'GET' && !found[2] && url.searchParams.has('after') && !url.searchParams.has('to')) further++;
    if (one && offline) return route.abort('connectionrefused');
    if (one && found[2] === '/read') {
      const { seq } = request.postDataJSON();
      reads.push([one.n, seq]); one.members[0].read = Math.max(one.members[0].read, Math.min(seq, one.number));
      return send({ id: one.id });
    }
    if (one && found[2]) {
      const body = request.postDataJSON();
      say(one, anna.id, body.text); one.messages.at(-1).key = body.key;
      if (body.in_thread) one.messages.at(-1).thread = one.messages.find(m => m.id === body.reply_to).seq;
      if (!row(one).unread) one.members[0].read = one.number;
      // As the server: a question to everyone starts a run under the message's own key, and every read answers it.
      if (body.lumen) one.runs = [{ task: id(999), key: body.key, message: one.messages.at(-1).id, created: new Date().toISOString(), state: 'running', question: body.lumen }];
      return send({ seq: one.number });
    }
    if (one && method === 'GET') {
      opened.push([one.n, url.search]);
      if (down === one.n || deaf === one.n && url.searchParams.has('at')) return route.abort('connectionrefused');
      if (slow === one.n) await new Promise(done => setTimeout(done, 900));
      if (url.searchParams.has('after')) await gate[one.n + (url.searchParams.has('to') ? ' read' : ' next')];
      const wanted = url.searchParams.get('around');
      if (wanted && !one.messages.some(message => message.id === wanted)) return route.fulfill({ status: 404, json: { detail: 'Diese Nachricht gibt es nicht.' } });
      return send(show(one, url.searchParams));
    }
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: await page.evaluate(() => sessionStorage.getItem('test-language') || 'de'), appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections', '/api/chats/things'].includes(path)) return send({ items: [], next: null });
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions', '/api/acts', '/api/calendar/overview'].includes(path)) return send([]);
    return send({});
  });

  const stream = page.locator('.ch-stream');
  const rest = () => page.waitForTimeout(600);
  const refresh = () => page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  /** Reads down to the end of what is there, less than a screenful at a time; answers where she stands at that
      moment, before anything more comes. */
  const toEnd = async () => {
    const at = await stream.evaluate(async element => {
      const drawn = () => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
      // Not past what was there at the start; the view may grow meanwhile, as when a button below it goes.
      for (let end = element.scrollHeight, last = -1; element.scrollTop > last && element.scrollTop + element.clientHeight < end - 1;) {
        last = element.scrollTop;
        element.scrollTop += Math.min(element.clientHeight * .8, end - element.clientHeight - last); await drawn();
      }
      return element.scrollTop;
    });
    await rest(); return at;
  };
  /** As a dragged scrollbar or a very wide swipe: what lies between is never drawn on the screen. */
  const drag = async to => { await stream.evaluate((element, to) => { element.scrollTop = to ?? element.scrollHeight; }, to); await rest(); };
  const gap = () => stream.evaluate(element => element.scrollHeight - element.scrollTop - element.clientHeight);
  const top = () => stream.evaluate(element => element.scrollTop);
  /** Where „Neu ab hier“ stands, and what follows it. */
  const line = () => page.evaluate(() => {
    const box = document.querySelector('.ch-stream'), mark = box?.querySelector('.ch-new');
    return mark ? { top: Math.round(mark.getBoundingClientRect().top - box.getBoundingClientRect().top), next: mark.nextElementSibling.textContent } : null;
  });
  const atLine = async (one, seq) => {
    await page.locator('.ch-new').waitFor({ timeout: 8000 }); await rest();
    const found = await line();
    assert(found.next.includes('Nachricht ' + seq + ' in ' + one.name), '„Neu ab hier“ steht nicht vor ' + seq + ': ' + found.next.slice(0, 60));
    assert(found.top >= -5 && found.top < 90, 'nicht bei „Neu ab hier“: ' + found.top);
  };
  const text = (one, seq) => page.locator('.ch-stream article').getByText('Nachricht ' + seq + ' in ' + one.name, { exact: true });
  const readOf = one => reads.filter(([n]) => n === one.n).map(([, seq]) => seq);
  /** Said as read up to here: at once on an idle machine, after 3 to 5 s on one four times slower, so it waits for it. */
  const readTo = async (one, seq, what) => {
    for (let i = 0; i < 100 && readOf(one).at(-1) !== seq; i++) await page.waitForTimeout(100);
    assert(readOf(one).at(-1) === seq, what + ': ' + readOf(one));
  };
  const around = one => opened.filter(([n, query]) => n === one.n && query.startsWith('?at='));
  const count = one => page.locator('.ch-rows li', { hasText: one.name }).locator('.ch-count');
  const fresh = (one, read) => { one.members[0].read = read; reads.length = 0; opened.length = 0; };
  const open = async (one, more = '') => { await page.goto(origin + '/?app=chat&chat=' + one.id + more); await page.locator('.ch-stream article').first().waitFor({ timeout: 8000 }); };

  const failed = [], done = [];
  const point = async (name, language, size, work) => {
    try {
      await page.setViewportSize(size);
      await page.evaluate(value => sessionStorage.setItem('test-language', value), language);
      down = deaf = slow = 0; offline = false; gate = {};
      await work(); done.push(name);
    } catch (error) { failed.push(name + ': ' + String(error.message).split('\n')[0]); }
  };
  const pc = { width: 1440, height: 900 }, phone = { width: 390, height: 844 };
  const words = { de: { newest: 'Zu den neuesten', newer: 'Neuere Nachrichten laden' }, en: { newest: 'To the newest', newer: 'Load newer messages' } };
  const button = name => page.getByRole('button', { name, exact: true });
  const unreachable = page.locator('.ch-composer [role=alert]');
  const picture = name => process.env.BILDER && page.screenshot({ path: 'output/playwright/fern-' + name + '.png' });

  for (const [language, label, size] of [['de', 'pc', pc], ['en', 'pc', pc], ['de', 'handy', phone], ['en', 'handy', phone]]) {
    const w = words[language], tag = language + ' ' + label, wide = label === 'pc';
    // 75 and 260 unread. `ends`: how far the page reaches after opening and after each „Load newer“.
    for (const [one, ends] of [[many, [65, 115]], [lots, [65, 265, 300]]]) {
      await point('1 ' + one.name + ' ' + tag, language, size, async () => {
        const last = one.number, waiting = () => String(last - Math.max(one.members[0].read, 40));
        fresh(one, 40);
        await open(one); await atLine(one, 41);
        await picture(one.n + '-linie-' + language + '-' + label);
        assert(!readOf(one).length, 'gelesen schon beim Öffnen: ' + readOf(one));
        assert(around(one).length === 1, 'nicht genau ein Ausschnitt: ' + around(one).length);
        assert(await button(w.newest).isVisible(), 'kein „' + w.newest + '“');
        if (wide) assert(await count(one).textContent() === waiting(), 'Zahl vor dem Lesen: ' + await count(one).textContent());
        for (let i = 0; i < ends.length; i++) {
          const at = await toEnd();
          await readTo(one, ends[i], 'gelesen bis ' + ends[i] + ' erwartet');
          if (ends[i] === last) break;
          // The next ones come by themselves, below what she reads: nothing moves, and what came is not read yet.
          await text(one, ends[i] + 1).waitFor({ state: 'attached', timeout: 4000 }); await rest();
          assert(Math.abs(await top() - at) <= 1, 'Nachladen verschiebt: ' + at + ' -> ' + await top());
          assert(readOf(one).at(-1) === ends[i], 'Nachgeladenes schon gelesen: ' + readOf(one));
          if (wide) { await refresh(); await rest(); assert(await count(one).textContent() === String(last - ends[i]), 'Zahl nach dem Lesen bis ' + ends[i] + ': ' + await count(one).textContent()); }
        }
        await picture(one.n + '-ende-' + language + '-' + label);
        assert(!await button(w.newer).count() && !await button(w.newest).count(), 'am Ende noch „neuere“');
        if (wide) { await refresh(); await rest(); assert(!await count(one).count(), 'Zähler bleibt'); }
      });
    }
    await point('2 kein zweiter Aufruf ' + tag, language, size, async () => {
      for (const [one, read] of [[few, 20], [exact, 30]]) {
        fresh(one, read);
        await open(one); await page.locator('.ch-new').waitFor(); await rest();
        assert((await line()).next.includes('Nachricht ' + (read + 1) + ' in ' + one.name), one.name + ': Linie falsch: ' + (await line()).next.slice(0, 60));
        const own = opened.filter(([n]) => n === one.n);
        assert(!around(one).length && own.filter(([, query]) => !query).length === 1, one.name + ': zu viele Aufrufe: ' + JSON.stringify(own));
      }
    });
  }

  for (const [language, label, size] of [['de', 'pc', pc], ['en', 'handy', phone]]) {
    const w = words[language], tag = language + ' ' + label;
    await point('3 Neuladen und „Zu den neuesten“ ' + tag, language, size, async () => {
      const last = many.number;
      fresh(many, 40);
      await open(many); await atLine(many, 41); await toEnd();
      await readTo(many, 65, 'erster Ausschnitt');
      reads.length = 0;
      await page.reload(); await atLine(many, 66);
      assert(!readOf(many).length, 'nach dem Neuladen gelesen: ' + readOf(many));
      await button(w.newest).click(); await text(many, last).waitFor(); await rest();
      assert(await gap() < 2, 'nicht am Ende: ' + await gap());
      assert(!readOf(many).length, 'beim Sprung übersprungene Nachrichten gelesen: ' + readOf(many));
      assert(!await button(w.newest).count(), '„' + w.newest + '“ bleibt');
    });
    await point('4 Neues während des Lesens ' + tag, language, size, async () => {
      fresh(many, 40);
      await open(many); await atLine(many, 41);
      const before = await top();
      say(many); const seq = many.number;
      await refresh(); await rest(); await rest();
      assert(await top() === before, 'verschoben: ' + before + ' -> ' + await top());
      assert(!readOf(many).length, 'gelesen: ' + readOf(many));
      assert(!await text(many, seq).count(), 'die neue Nachricht hängt hinter der Mitte');
      if (label === 'pc') assert(await count(many).textContent() === String(row(many).unread), 'Zahl: ' + await count(many).textContent());
    });
    await point('5 oben senden ' + tag, language, size, async () => {
      fresh(many, 40);
      await open(many); await atLine(many, 41);
      await page.locator('.ch-composer textarea').fill('Ich komme, ' + tag);
      await page.locator('.ch-composer .ch-send').click();
      await page.locator('.ch-stream article', { hasText: 'Ich komme, ' + tag }).waitFor(); await rest();
      assert(await gap() < 2, 'die eigenen Worte stehen nicht im Bild: ' + await gap());
      assert(!readOf(many).length && many.members[0].read === 40, 'Schreiben hat den Rest gelesen: ' + readOf(many));
    });
    await point('5b oben ohne Netz senden ' + tag, language, size, async () => {
      const said = 'Ohne Netz, ' + tag, mine = page.locator('.ch-stream article', { hasText: said });
      fresh(many, 40);
      await open(many); await atLine(many, 41);
      offline = true;
      await page.locator('.ch-composer textarea').fill(said);
      await page.locator('.ch-composer .ch-send').click();
      await mine.locator('.ch-held').waitFor({ timeout: 8000 });
      assert(await gap() < 2, 'die wartenden Worte stehen nicht im Bild: ' + await gap());
      assert(!readOf(many).length, 'beim Senden gelesen');
      await picture('ohne-netz-' + label);
      offline = false;
      await page.evaluate(() => dispatchEvent(new Event('online')));
      for (let i = 0; i < 40 && !many.messages.some(message => message.text === said); i++) await page.waitForTimeout(250);
      await refresh(); await rest();
      assert(many.messages.filter(message => message.text === said).length === 1, 'nicht genau einmal gesendet');
      assert(await mine.count() === 1 && await mine.isVisible(), 'die eigenen Worte sind nicht zu sehen: ' + await mine.count());
      assert(!await mine.locator('.ch-held').count(), 'gesendet und noch als wartend gezeigt');
      assert(!readOf(many).length && many.members[0].read === 40, 'beim Verbinden gelesen');
      await picture('wieder-netz-' + label);
      assert(!await unreachable.count(), 'wieder verbunden, und der Fehler vom Sprung bleibt: ' + await unreachable.allInnerTexts());
    });
    await point('6 Faden ' + tag, language, size, async () => {
      fresh(many, 40);
      await open(many); await atLine(many, 41);
      await page.locator('.ch-thread[data-thread="45"]').click(); await text(many, 50).waitFor(); await rest();
      assert(!readOf(many).length, 'im Faden gelesen, obwohl mehr wartet: ' + readOf(many));
      await page.locator('.ch-composer textarea').fill('Im Faden ' + tag);
      await page.locator('.ch-composer .ch-send').click();
      await page.locator('.ch-stream article', { hasText: 'Im Faden ' + tag }).waitFor();
      await rest();
      assert(!readOf(many).length && many.members[0].read === 40, 'im Faden beim Antworten gelesen');
      await page.goBack(); await page.locator('.ch-thread[data-thread="45"]').waitFor(); await rest();
      assert(!readOf(many).length, 'nach dem Faden gelesen: ' + readOf(many));
      await toEnd();
      await readTo(many, 65, 'nach dem Faden bis 65');
    });
    await point('7 Sprung geht vor ' + tag, language, size, async () => {
      fresh(lots, 40);
      const target = lots.messages.find(message => message.seq === 90);
      await open(lots, '&message=' + target.id); await text(lots, 90).waitFor(); await rest();
      const seen = await text(lots, 90).boundingBox(), box = await stream.boundingBox();
      assert(seen.y >= box.y && seen.y + seen.height <= box.y + box.height, 'das Ziel steht nicht im Bild');
      assert(!around(lots).length, 'beim Sprung noch ein Ausschnitt: ' + JSON.stringify(around(lots)));
      assert(!await page.locator('.ch-new').count(), '„Neu ab hier“ mitten im Ungelesenen: ' + (await line())?.next.slice(0, 40));
      await toEnd();
      assert(!readOf(lots).length, 'ab der Mitte als gelesen gemeldet, was darüber nie im Bild war: ' + readOf(lots));
      await text(lots, 116).waitFor({ state: 'attached', timeout: 4000 });
      assert(!readOf(lots).length, 'nach dem Sprung Nachgeladenes als gelesen gemeldet: ' + readOf(lots));
    });
    await point('8 Nummer von Gesprochenem ' + tag, language, size, async () => {
      fresh(talked, 42);
      await open(talked); await atLine(talked, 45);
      assert(around(talked).length === 1, 'kein Ausschnitt');
      assert(await page.locator('.ch-page').getAttribute('data-side') === 'false', 'die Mitschrift ging auf');
    });
    await point('9 Kopie auf dem Gerät ' + tag, language, size, async () => {
      // Another chat first: the list puts the newest page of every other one aside, of `many` again as it has news.
      say(many); fresh(many, 40); fresh(few, 20);
      await open(few);
      for (let i = 0; i < 40 && !opened.some(([n, query]) => n === many.n && !query); i++) await page.waitForTimeout(250);
      assert(opened.some(([n, query]) => n === many.n && !query), 'die Liste hat den Chat nicht beiseitegelegt');
      await rest();
      const choose = async () => {
        if (label === 'handy') await page.locator('.ch-head .ch-back').click();
        await page.locator('.ch-rows button', { hasText: many.name }).click();
      };
      // Without a connection the copy shows, and nothing counts as read.
      down = many.n;
      await choose(); await text(many, many.number).waitFor(); await rest(); await rest();
      assert(!readOf(many).length, 'ohne Netz gelesen: ' + readOf(many));
      // The latest page works again, the stretch not yet: no hot loop, and nothing read.
      down = 0; deaf = many.n; opened.length = 0;
      await refresh(); await page.waitForTimeout(1500);
      assert(around(many).length >= 1 && around(many).length <= 3, 'Versuche in 1,5 s: ' + around(many).length);
      assert(!readOf(many).length, 'ohne Ausschnitt gelesen: ' + readOf(many));
      deaf = 0;
      await refresh(); await atLine(many, 41);
      assert(!readOf(many).length, 'gelesen: ' + readOf(many));
    });
  }
  // The button stays where it is needed: reached with the keyboard it is not taken away by the scroll that shows it, and
  // a read that failed is not asked again and again.
  for (const [language, label, size] of [['de', 'pc', pc], ['en', 'handy', phone]]) {
    const w = words[language], tag = language + ' ' + label;
    await point('13 Knopf mit der Tastatur ' + tag, language, size, async () => {
      fresh(lots, 40);
      await open(lots); await atLine(lots, 41);
      further = 0;
      await page.locator('.ch-composer textarea').focus();
      const onButton = () => page.evaluate(name => document.activeElement?.textContent === name, w.newer);
      for (let i = 0; i < 4 && !await onButton(); i++) await page.keyboard.press('Shift+Tab');
      assert(await onButton(), 'Knopf mit der Tastatur nicht erreicht');
      await rest(); await rest();
      assert(!further, 'unter der Tastatur nachgeladen: ' + further);
      await page.keyboard.press('Enter');
      await text(lots, 66).waitFor({ state: 'attached', timeout: 4000 });
      assert(further === 1, 'nicht genau einmal geladen: ' + further);
    });
    await point('14 Nachladen ohne Netz ' + tag, language, size, async () => {
      fresh(lots, 40);
      await open(lots); await atLine(lots, 41);
      offline = true; further = 0;
      await toEnd(); await rest(); await rest(); await rest();
      assert(further === 1, 'ohne Netz nicht genau ein Versuch: ' + further);
      assert(await button(w.newer).count() === 1, 'der Knopf ist weg');
      offline = false;
      await stream.evaluate(element => { element.scrollTop -= 200; }); await rest();
      await toEnd();
      await text(lots, 66).waitFor({ state: 'attached', timeout: 4000 });
    });
  }
  for (const [language, label, size] of [['de', 'pc', pc], ['en', 'handy', phone]]) {
    const tag = language + ' ' + label;
    const held = key => { let release; gate[key] = new Promise(done => release = done); return release; };
    await point('15 Lesen während des Nachladens ' + tag, language, size, async () => {
      fresh(many, 40); many.links = [{ seq: 70, title: 'Karte 70' }];
      const next = held(many.n + ' next');
      let read = () => {};
      const card = page.locator('.ch-stream button.lk-card', { hasText: 'Karte 70' });
      const reading = () => opened.filter(([n, query]) => n === many.n && query.includes('&to=65')).length;
      try {
        await open(many); await atLine(many, 41); await toEnd();
        await readTo(many, 65, 'bis zum Ende des Ausschnitts');
        await rest();
        // A read that begins while the next ones are still on their way, and answers after them.
        read = held(many.n + ' read');
        const before = reading();
        await refresh();
        for (let i = 0; i < 40 && reading() === before; i++) await page.waitForTimeout(100);
        assert(reading() === before + 1, 'kein Lesen neben dem Nachladen: ' + JSON.stringify(opened));
        next(); await card.waitFor({ state: 'attached', timeout: 4000 });
        read(); await rest();
        assert(await card.count() === 1, 'das frühere Lesen nimmt die nachgeladene Karte weg');
      } finally { next(); read(); delete many.links; }
    });
    await point('16 Nachladen unterwegs, anderer Chat ' + tag, language, size, async () => {
      fresh(lots, 40); other.members[0].read = 40;
      const next = held(lots.n + ' next');
      try {
        await open(lots); await atLine(lots, 41); further = 0; await toEnd();
        assert(further === 1, 'nicht unterwegs: ' + further);
        if (label === 'handy') await page.locator('.ch-head .ch-back').click();
        await page.locator('.ch-rows button', { hasText: other.name }).click();
        await text(other, 41).waitFor(); await atLine(other, 41); await toEnd();
        await text(other, 66).waitFor({ state: 'attached', timeout: 4000 });
        next(); await rest();
        assert(await text(other, 66).count() === 1 && !await page.locator('.ch-stream article', { hasText: 'in ' + lots.name }).count(), 'die späte Antwort des anderen Chats steht da');
      } finally { next(); }
    });
  }
  // Read is what stood on the screen. Dragged or swiped over what waits, nothing is read; read down with the wheel
  // or with „Page down“, all of it is, and what was passed over before counts once it has stood there.
  for (const [language, label, size] of [['de', 'pc', pc], ['en', 'handy', phone]]) {
    const tag = language + ' ' + label;
    await point('17 gezogen ist nicht gelesen ' + tag, language, size, async () => {
      for (const by of ['wheel', 'PageDown']) {
        fresh(pulled, 30);
        await open(pulled); await atLine(pulled, 31);
        const line = await top(), tall = await stream.evaluate(element => element.clientHeight);
        await drag(line + 2 * tall);
        assert(!readOf(pulled).length && await gap() > 24, 'weit gewischt: ' + readOf(pulled));
        await drag();
        assert(await gap() < 2 && !readOf(pulled).length, 'ans Ende gezogen und als gelesen gemeldet: ' + readOf(pulled));
        say(pulled); await refresh(); await rest();
        assert(await gap() < 2 && !readOf(pulled).length, 'mit der nächsten Nachricht doch gelesen: ' + readOf(pulled));
        await drag(line);
        await stream.focus(); await stream.hover();
        for (let i = 0; i < 60 && await gap() > 1; i++) {
          if (by === 'wheel') await page.mouse.wheel(0, tall * .8); else await page.keyboard.press('PageDown');
          await page.waitForTimeout(250);
        }
        await readTo(pulled, pulled.number, 'mit ' + by + ' gelesen');
      }
    });
    // Another chat in between, and what stood before says nothing any more: a reply the thread's line hides may
    // have been changed to name her meanwhile, and waits until it stands again.
    await point('18 anderer Chat dazwischen ' + tag, language, size, async () => {
      const hidden = many.messages.find(message => message.seq === 48);
      const go = one => page.evaluate(id => dispatchEvent(new CustomEvent('lumen-open', { detail: { page: 'chat', jump: { kind: 'chat', id } } })), one.id);
      try {
        hidden.thread = 45; fresh(many, 40);
        await open(many); await atLine(many, 41);
        await page.locator('.ch-thread[data-thread="45"]').click(); await text(many, 48).waitFor(); await rest();
        await page.goBack(); await page.locator('.ch-thread[data-thread="45"]').waitFor(); await rest();
        await go(few); await text(few, 30).waitFor(); await rest();
        Object.assign(hidden, { edited: true, mentions: [anna.id] });
        await go(many); await atLine(many, 41);
        await toEnd();
        assert(!readOf(many).length, 'ungesehen geändert und doch gelesen: ' + readOf(many));
      } finally { delete hidden.thread; delete hidden.edited; delete hidden.mentions; }
    });
  }
  // A reply read long ago and then changed to name her, hidden behind its thread's line: it holds nothing back. What
  // is new after it is read at the end of the chat, and without anything new the chat still says what she has read.
  for (const [language, label, size] of [['de', 'pc', pc], ['en', 'handy', phone]]) {
    await point('19 alte Antwort mit ihrem Namen ' + language + ' ' + label, language, size, async () => {
      const [old, later] = [few.messages[8], few.messages[9]];
      try {
        Object.assign(old, { thread: 5, edited: true, mentions: [anna.id] }); later.thread = 5;
        for (const unread of [5, 0]) {
          fresh(few, few.number - unread);
          await open(few); await rest(); await toEnd();
          await readTo(few, few.number, unread ? 'Neues bleibt ungelesen' : 'die Mitteilung wird nicht erledigt');
        }
      } finally { delete old.thread; delete old.edited; delete old.mentions; delete later.thread; }
    });
  }
  // A thread opens at the first unread answer, as a chat opens at „Neu ab hier“: with more than a screenful of new ones,
  // and with more than one page of them. „Zurück“ finds the chat as it was. With nothing new it opens at its end.
  const grown = chat(8, 'Ast', 40, 10), deep = chat(9, 'Krone', 90, 10);
  for (const [one, root] of [[grown, 3], [deep, 5]]) for (const message of one.messages) if (message.seq > 10) message.thread = root;
  for (const [language, label, size] of [['de', 'pc', pc], ['en', 'handy', phone]]) {
    for (const [one, root] of [[grown, 3], [deep, 5]]) {
      await point('20 Faden beim Ungelesenen ' + one.name + ' ' + language + ' ' + label, language, size, async () => {
        const thread = page.locator(`.ch-stream .ch-thread[data-thread="${root}"]`);
        fresh(one, 10);
        await open(one); await page.locator('.ch-new').waitFor(); await rest();
        const before = await line(), at = await top();
        await thread.click();
        await atLine(one, 11); await picture('faden-' + one.n + '-' + label);
        assert(!readOf(one).length, 'gelesen schon beim Öffnen: ' + readOf(one));
        // Back before the server has answered: the chat stays where it was.
        await page.goBack(); await thread.waitFor(); await rest();
        assert((await line())?.next === before.next && Math.abs(await top() - at) < 2, 'Chat nicht wie vorher: ' + at + ' -> ' + await top());
        slow = one.n;
        await thread.click(); await page.locator(`.ch-stream article`).first().waitFor(); await page.goBack(); await thread.waitFor();
        await page.waitForTimeout(2500);
        assert(Math.abs(await top() - at) < 2, 'späte Antwort verschiebt den Chat: ' + at + ' -> ' + await top());
        slow = 0;
        await thread.click(); await atLine(one, 11);
        for (let i = 0; i < 5 && readOf(one).at(-1) !== one.number; i++) await toEnd();
        await readTo(one, one.number, 'im Faden gelesen');
        await page.goBack(); await thread.waitFor(); await rest();
        assert((await line())?.next === before.next, 'Linie des Chats nach dem Faden: ' + JSON.stringify(await line()));
        // Nothing new: at its end, without a line.
        fresh(one, one.number);
        // Not `open`: of all the newest answers of the deep one the chat shows one line, and no message.
        await page.goto(origin + '/?app=chat&chat=' + one.id); await thread.waitFor(); await rest(); await toEnd(); await thread.click(); await rest(); await rest();
        assert(!await page.locator('.ch-new').count() && await gap() < 2, 'ohne Neues nicht am Ende: ' + await gap());
      });
    }
  }
  // A thread shows at once what the page holds of it. Who scrolls there before the server has answered keeps what she
  // reads in its place; who does not lands at her first unread answer (20). The deep one holds all of its thread here:
  // near its end the newest page of the thread has what she reads, further up only the one around where she has read.
  for (const [language, label, size] of [['de', 'pc', pc], ['en', 'handy', phone]]) {
    for (const [one, root] of [[grown, 3], [deep, 5]]) {
      for (const seq of [null, 20]) {
        await point('23 im Faden weitergerollt ' + one.name + ' ' + (seq ?? 'unten') + ' ' + language + ' ' + label, language, size, async () => {
          fresh(one, 10);
          await open(one); await page.locator('.ch-new').waitFor(); await rest();
          slow = one.n;
          await page.locator(`.ch-stream .ch-thread[data-thread="${root}"]`).click();
          await page.locator('.ch-stream article', { hasText: 'Nachricht 11 in ' + one.name }).waitFor({ state: 'attached' });
          await page.waitForTimeout(200);
          const at = await stream.evaluate((element, wanted) => {
            const view = () => element.getBoundingClientRect();
            element.scrollTop = wanted ? element.scrollTop + element.querySelector(`[data-message="${wanted}"]`).getBoundingClientRect().top - view().top
              : element.scrollHeight - element.clientHeight - 200;
            const row = [...element.querySelectorAll('[data-message]')].find(row => row.getBoundingClientRect().bottom > view().top);
            return { id: row.dataset.message, y: row.getBoundingClientRect().top - view().top };
          }, seq && id(one.n * 1000 + seq));
          assert(!await page.locator('.ch-new, .ch-older').count(), 'der Server hat schon geantwortet');
          await page.locator('.ch-new, .ch-older').first().waitFor({ state: 'attached' }); await rest();
          const now = await stream.evaluate((element, id) => element.querySelector(`[data-message="${id}"]`)?.getBoundingClientRect().top - element.getBoundingClientRect().top, at.id);
          assert(Math.abs(now - at.y) < 2, 'versetzt: ' + at.y + ' -> ' + now);
          assert(!readOf(one).length, 'übersprungen und doch gelesen: ' + readOf(one));
        });
      }
    }
  }
  // What arrives at once while she stands at the end: the page follows only so far that the first one she has not seen
  // stays in view, on a page she looks at and on a hidden one. A little leaves her at the end, and what she writes too.
  const wave = chat(10, 'Welle', 30, 30);
  /** How far below the top of the history a message stands. */
  const below = seq => page.locator('.ch-stream article', { hasText: 'Nachricht ' + seq + ' in Welle' }).evaluate(element => Math.round(element.getBoundingClientRect().top - element.closest('.ch-stream').getBoundingClientRect().top));
  const online = async () => { await page.evaluate(() => dispatchEvent(new Event('online'))); await text(wave, wave.number).waitFor({ state: 'attached' }); };
  for (const [language, label, size] of [['de', 'pc', pc], ['en', 'handy', phone]]) {
    for (const hidden of [false, true]) {
      await point('21 Mitlaufen ' + (hidden ? 'verdeckt ' : 'sichtbar ') + language + ' ' + label, language, size, async () => {
        wave.messages.length = wave.number = 30; fresh(wave, 30);
        await open(wave); await rest(); await toEnd();
        say(wave); await refresh(); await rest();
        assert(await gap() < 2, 'wenig Neues: nicht am Ende: ' + await gap());
        await readTo(wave, 31, 'wenig Neues nicht gelesen');
        const first = wave.number + 1;
        if (hidden) await page.evaluate(() => Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' }));
        // All at once on the page she looks at; on the hidden one in small reads that together exceed a screen.
        for (let i = 1; i <= 30; i++) { say(wave); if (hidden && i % 3 === 0) await online(); }
        if (!hidden) await online();
        await rest();
        if (hidden) await page.evaluate(() => { delete document.visibilityState; document.dispatchEvent(new Event('visibilitychange')); });
        await rest();
        const at = await below(first);
        assert(at >= -5 && at < 90, 'die erste neue steht nicht im Bild: ' + at);
        assert(await gap() > 24 && readOf(wave).at(-1) === 31, 'Ungesehenes gelesen: ' + readOf(wave));
        await picture('welle-' + label);
        // The keyboard of a phone takes room, and more arrives: what she reads stays where it is.
        const stood = await top();
        await page.setViewportSize({ width: size.width, height: size.height - 320 }); await rest();
        say(wave); await online(); await rest();
        assert(await top() === stood, 'verschoben: ' + stood + ' -> ' + await top());
        await page.setViewportSize(size); await rest();
        await page.locator('.ch-composer textarea').fill('Bin dabei, ' + language);
        await page.locator('.ch-composer .ch-send').click();
        await page.locator('.ch-stream article', { hasText: 'Bin dabei' }).waitFor(); await rest();
        assert(await gap() < 2, 'die eigenen Worte stehen nicht im Bild: ' + await gap());
      });
    }
  }
  // Also a read that brings nothing new, only a longer one (an edit, the words of a recording), passes over none.
  for (const [language, label, size] of [['de', 'pc', pc], ['en', 'handy', phone]]) {
    await point('22 verdeckt gewachsen ' + language + ' ' + label, language, size, async () => {
      wave.messages.length = wave.number = 30; fresh(wave, 30);
      try {
        await open(wave); await rest(); await toEnd();
        await page.evaluate(() => Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' }));
        for (let i = 0; i < 3; i++) say(wave);
        await online(); await rest();
        wave.changed = [{ ...wave.messages.at(-1), text: 'lang '.repeat(1500), edited: true }];
        await page.evaluate(() => dispatchEvent(new Event('online')));
        await page.locator('.ch-stream article', { hasText: 'lang lang' }).waitFor(); await rest();
        await page.evaluate(() => { delete document.visibilityState; document.dispatchEvent(new Event('visibilitychange')); });
        await rest();
        const at = await below(31);
        assert(at >= -5 && at < 90, 'die erste neue steht nicht im Bild: ' + at);
      } finally { delete wave.changed; }
    });
  }
  // On a phone the info takes the place of the chat before the server has answered: it still lands at the line.
  await point('10 Info vor der Antwort', 'de', phone, async () => {
    say(many); fresh(many, 40); fresh(few, 20);
    await open(few);
    for (let i = 0; i < 40 && !opened.some(([n, query]) => n === many.n && !query); i++) await page.waitForTimeout(250);
    await rest();
    slow = many.n;
    await page.locator('.ch-head .ch-back').click();
    await page.locator('.ch-rows button', { hasText: many.name }).click();
    await text(many, many.number).waitFor();
    await page.locator('.ch-head .ch-who').click();
    await page.waitForTimeout(2500);
    assert(!readOf(many).length, 'ungesehen gelesen: ' + readOf(many));
    await page.getByRole('button', { name: 'Nebenansicht schließen', exact: true }).click();
    await atLine(many, 41);
    assert(!readOf(many).length, 'gelesen: ' + readOf(many));
  });
  // What the server answered about a jump stays said, also after the next read that works.
  await point('11 Sprung ins Leere', 'de', pc, async () => {
    fresh(few, 30);
    await open(few, '&message=' + id(424242));
    await rest(); await refresh(); await rest();
    assert((await unreachable.allInnerTexts()).join() === 'Diese Nachricht gibt es nicht.', 'nicht gesagt: ' + await unreachable.allInnerTexts());
  });
  // From the middle, without a connection, „@Lumen“ to everyone: the stand-in card must not go on saying „Lumen arbeitet …“
  // below the gap. Once the message is stored, its card is where the message is, as for every other one.
  for (const [language, label, size] of [['de', 'pc', pc], ['en', 'handy', { width: 375, height: 812 }]]) {
    await point('12 oben ohne Netz Lumen fragen ' + language + ' ' + label, language, size, async () => {
      const w = words[language], said = '@Lumen wann geht es los, ' + label + '?';
      const mine = page.locator('.ch-stream article', { hasText: said }), card = page.locator('.ch-stream .ch-lumen');
      delete many.runs; fresh(many, 40);
      await open(many); await atLine(many, 41);
      await page.locator('.ch-composer textarea').fill(said);
      // „Nur ich“ is remembered per chat: off for this question.
      const alone = page.locator('.ch-asking button');
      if (await alone.getAttribute('aria-pressed') === 'true') await alone.click();
      assert(await alone.getAttribute('aria-pressed') === 'false', '„Nur ich“ noch an');
      offline = true;
      await page.locator('.ch-composer .ch-send').click();
      await mine.locator('.ch-held').waitFor({ timeout: 8000 });
      assert(!await card.count(), 'wartet auf die Verbindung, und Lumen arbeitet schon');
      await picture('lumen-ohne-netz-' + label);
      offline = false;
      await page.evaluate(() => dispatchEvent(new Event('online')));
      for (let i = 0; i < 40 && !many.runs; i++) await page.waitForTimeout(250);
      // Lumen is done and its answer stands in the chat: no card says anything any more.
      Object.assign(many.runs[0], { state: 'completed', sent: true });
      await refresh(); await rest();
      assert(await button(w.newer).count() === 1 && await mine.count() === 1, 'nicht mehr unter „' + w.newer + '“');
      await picture('lumen-' + label);
      assert(!await card.count(), 'Lumen ist fertig, und unten steht: ' + (await card.allInnerTexts()).join(' '));
      // Still at work: the card shows where the message is, once it is on the page.
      Object.assign(many.runs[0], { state: 'running', sent: false });
      // The read that failed without a connection is not asked again by itself while she stays at the end: the button does it.
      for (let i = 0; i < 5 && await button(w.newer).count(); i++) { await button(w.newer).click(); await rest(); }
      await toEnd();
      assert(await mine.count() === 1 && await card.count() === 1 && await card.locator('[role=status]').isVisible(), 'beim Nachladen nicht einmal mit Karte: ' + await mine.count() + '/' + await card.count());
      await picture('lumen-geladen-' + label);
    });
  }
  assert(!errors.length, 'page errors: ' + errors);
  assert(!failed.length, 'ROT ' + failed.length + ' von ' + (failed.length + done.length) + ': ' + failed.join(' || '));
  return done.length + ' Schritte grün';
}
