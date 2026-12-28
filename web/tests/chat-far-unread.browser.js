async page => {
  // More unread than one page holds (more than 50, more than 100): the chat still opens at „Neu ab hier“, reads on
  // downwards like from the middle of the history, and read is only what the page reached from her mark on. German and
  // English, PC and phone. The mocked API pages like the server (`show` in rust/src/chat.rs). No server.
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
    talked = chat(5, 'Besprochen', 130, 42, [41, 42, 43, 44]);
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
    return { id: one.id, kind: one.kind, name: one.name, icon: one.icon, admin: false, muted: false, members: one.members, messages,
      reactions: [], links: [], marks: [], names, pins: [], threads: [], changed: [], runs: one.runs ?? [],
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
  const toEnd = async () => { await stream.evaluate(element => { element.scrollTop = element.scrollHeight; }); await rest(); };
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
      down = deaf = slow = 0; offline = false;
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
          if (i) {
            const before = await top();
            await button(w.newer).click(); await text(one, ends[i - 1] + 1).waitFor({ state: 'attached' }); await rest();
            assert(Math.abs(await top() - before) <= 1, 'Nachladen verschiebt: ' + before + ' -> ' + await top());
            assert(readOf(one).at(-1) === ends[i - 1], 'Nachgeladenes schon gelesen: ' + readOf(one));
          }
          await toEnd();
          await readTo(one, ends[i], 'gelesen bis ' + ends[i] + ' erwartet');
          if (wide && ends[i] < last) { await refresh(); await rest(); assert(await count(one).textContent() === String(last - ends[i]), 'Zahl nach dem Lesen bis ' + ends[i] + ': ' + await count(one).textContent()); }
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
      await refresh(); await rest(); await toEnd();
      assert(await button(w.newer).isVisible() && await mine.count() === 1, 'nicht mehr unter „' + w.newer + '“');
      await picture('lumen-' + label);
      assert(!await card.count(), 'Lumen ist fertig, und unten steht: ' + (await card.allInnerTexts()).join(' '));
      // Still at work: the card shows where the message is, once it is on the page.
      Object.assign(many.runs[0], { state: 'running', sent: false });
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
