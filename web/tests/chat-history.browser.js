async page => {
  // The history of a chat: read is only what was really in view, an opened chat stands at „Neu ab hier“ (a jump to a
  // message goes first), and whoever is at the end stays there when the input grows. PC and phone. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const id = n => '70000000-0000-4000-8000-' + String(n).padStart(12, '0');
  const anna = { id: id(1), name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic', admin: false };
  const ben = id(2), names = { [anna.id]: 'Anna', [ben]: 'Ben' };
  const at = seq => new Date(Date.now() - (500 - seq) * 1000).toISOString();
  const chats = new Map(), reads = [], errors = [];
  // A list that reaches the page after the history, and a history that still holds an older read mark of hers.
  let listLag = 0, oldRead = 0;
  const say = (chat, sender = ben, text) => {
    const seq = chat.messages.length + 1;
    chat.messages.push({ id: id(chat.n * 1000 + seq), seq, sender, text: text ?? 'Nachricht ' + seq + ' in ' + chat.name, note: null, about: null, created: at(seq) });
  };
  const chat = (n, name, count, read) => {
    const one = { n, id: id(100 + n), kind: 'group', name, icon: 'house', messages: [], members: [{ id: anna.id, since: 0, read, delivered: count }, { id: ben, since: 0, read: count, delivered: count }] };
    chats.set(one.id, one);
    for (let i = 0; i < count; i++) say(one);
    return one;
  };
  const current = chat(1, 'Gelesen', 40, 40), long = chat(2, 'Lange weg', 60, 10), few = chat(3, 'Kurz weg', 12, 10), files = chat(4, 'Anhang', 40, 40), card = chat(5, 'Karte', 40, 39), garden = chat(6, 'Garten', 6, 6);
  for (const seq of [4, 6]) garden.messages[seq - 1].thread = 2;
  const run = one => [{ task: id(901), key: id(902), message: one.messages.at(-1).id, created: at(499), state: 'waiting_approval', question: 'Schick Ben die Liste', waiting: 1, result: null }];
  const row = one => ({ id: one.id, kind: one.kind, name: one.name, icon: one.icon, muted: false, members: one.members, last: one.messages.at(-1),
    unread: one.messages.filter(message => message.seq > one.members[0].read && message.sender !== anna.id).length });
  const room = (one, messages, older, more) => ({ id: one.id, kind: one.kind, name: one.name, icon: one.icon, admin: false, muted: false,
    members: oldRead ? [{ ...one.members[0], read: oldRead }, one.members[1]] : one.members,
    messages, reactions: [], links: [], marks: [], names, pins: [], older, more, changed: [], runs: one === card ? run(one) : [] });
  page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats') {
      const list = { chats: [...chats.values()].map(row), names };
      if (listLag) await new Promise(done => setTimeout(done, listLag));
      return send(list);
    }
    const found = path.match(/^\/api\/chats\/([^/]+)(\/read)?$/), one = found && chats.get(found[1]);
    if (one && found[2]) {
      const { seq } = request.postDataJSON();
      // A run that was shown says so on the same address (`shown`); that reads no message.
      if (seq !== undefined) { reads.push([one.n, seq]); one.members[0].read = Math.max(one.members[0].read, seq); }
      return send({ id: one.id });
    }
    if (one) {
      const after = url.searchParams.get('after'), around = url.searchParams.get('around');
      const thread = Number(url.searchParams.get('thread'));
      const own = thread ? one.messages.filter(message => message.seq === thread || message.thread === thread) : one.messages;
      if (after) return send(room(one, own.filter(message => message.seq > Number(after)), false, false));
      if (around) {
        const i = one.messages.findIndex(message => message.id === around);
        return send(room(one, one.messages.slice(Math.max(0, i - 15), i + 16), i > 15, i + 16 < one.messages.length));
      }
      return send(room(one, own, false, false));
    }
    // What a card asks for comes a moment after it is drawn.
    if (path.endsWith('/tool-approvals')) {
      await new Promise(done => setTimeout(done, 1500));
      return send([{ id: id(950), title: 'E-Mail senden', body: 'Zeile eins\n\nZeile zwei\n\nZeile drei', lines: [{ label: 'An', text: 'ben@test.invalid' }] }]);
    }
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections', '/api/chats/things'].includes(path)) return send({ items: [], next: null });
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions', '/api/acts', '/api/calendar/overview'].includes(path)) return send([]);
    return send({});
  });

  const stream = page.locator('.ch-stream');
  // Reads down to the end, less than a screenful at a time: a dragged scrollbar passes over what lies between.
  const toEnd = () => stream.evaluate(async element => {
    const drawn = () => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
    for (let last = -1; element.scrollTop > last && element.scrollHeight - element.scrollTop - element.clientHeight >= 1;) {
      last = element.scrollTop; element.scrollTop += element.clientHeight * .8; await drawn();
    }
  });
  const gap = () => stream.evaluate(element => element.scrollHeight - element.scrollTop - element.clientHeight);
  const top = () => stream.evaluate(element => element.scrollTop);
  /** Where an element stands, counted from the upper edge of the history, and how high the history is. */
  const where = selector => page.evaluate(selector => {
    const box = document.querySelector('.ch-stream').getBoundingClientRect(), found = document.querySelector(selector)?.getBoundingClientRect();
    return found ? { top: Math.round(found.top - box.top), bottom: Math.round(found.bottom - box.top), height: Math.round(box.height) } : null;
  }, selector);
  const text = (one, seq) => page.locator('.ch-stream article').getByText('Nachricht ' + seq + ' in ' + one.name, { exact: true });
  const readOf = one => reads.filter(([n]) => n === one.n).map(([, seq]) => seq);
  const rest = () => page.waitForTimeout(700);
  const badge = one => page.locator('.ch-rows li', { hasText: one.name }).locator('.ch-count');
  const open = async (one, more = '') => { await page.goto(origin + '/?app=chat&chat=' + one.id + more); await stream.waitFor(); await page.locator('.ch-stream article').first().waitFor(); };
  const refresh = () => page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  const picture = name => page.screenshot({ path: 'output/playwright/klick-' + name + '.png' });
  const newest = page.getByRole('button', { name: 'Zu den neuesten', exact: true });

  const failed = [], done = {};
  const point = async (name, size, work) => {
    try { await page.setViewportSize(size); await work(); done[name] = 'ok'; }
    catch (error) { failed.push(name + ': ' + String(error.message).split('\n')[0]); }
  };
  const pc = { width: 1440, height: 900 }, phone = { width: 390, height: 844 };

  for (const [label, size] of [['pc', pc], ['handy', phone]]) {
    await point('1 oben gelesen ' + label, size, async () => {
      await open(current); await rest();
      reads.length = 0;
      await stream.evaluate(element => { element.scrollTop = 0; }); await rest();
      say(current); const seq = current.messages.length;
      await refresh(); await text(current, seq).waitFor({ state: 'attached', timeout: 8000 }); await rest();
      assert(!readOf(current).includes(seq), 'gelesen, obwohl sie oben steht: ' + readOf(current));
      assert(await newest.isVisible(), 'kein „Zu den neuesten“, obwohl Neues da ist');
      if (label === 'pc') assert(await badge(current).textContent() === '1', 'Zähler in der Liste fehlt');
      await picture('1-oben-' + label);
      await newest.click(); await rest();
      assert(readOf(current).at(-1) === seq, 'am Ende nicht gelesen: ' + readOf(current));
      assert(!await newest.isVisible(), '„Zu den neuesten“ bleibt stehen');
      if (label === 'pc') { await refresh(); await rest(); assert(!await badge(current).count(), 'Zähler bleibt nach dem Lesen'); }
    });
    await point('2 Linie ' + label, size, async () => {
      long.members[0].read = 10; reads.length = 0;
      await open(long); await page.locator('.ch-new').waitFor(); await rest();
      const line = await where('.ch-new');
      await picture('2-linie-' + label);
      assert(line.top >= -5 && line.top < 90, 'nicht bei „Neu ab hier“: ' + JSON.stringify(line));
      assert(!readOf(long).length, 'gelesen, bevor das Ende im Bild war: ' + readOf(long));
      await toEnd(); await rest();
      assert(readOf(long).at(-1) === long.messages.length, 'am Ende nicht gelesen: ' + readOf(long));
    });
    await point('2 Taste Ende ' + label, size, async () => {
      long.members[0].read = 10; reads.length = 0;
      await open(long); await page.locator('.ch-new').waitFor(); await rest();
      const line = await stream.evaluate(element => element.scrollTop);
      await stream.focus(); await page.keyboard.press('End'); await rest();
      assert(await gap() < 2, 'die Taste führt nicht ans Ende: ' + await gap());
      assert(!readOf(long).length, 'Übersprungenes gilt als gelesen: ' + readOf(long));
      await stream.evaluate((element, top) => { element.scrollTop = top; }, line); await rest();
      await toEnd(); await rest();
      assert(readOf(long).at(-1) === long.messages.length, 'danach nicht mehr gelesen: ' + readOf(long));
    });
    await point('2 wenige neue ' + label, size, async () => {
      few.members[0].read = 10; reads.length = 0;
      await open(few); await page.locator('.ch-new').waitFor(); await rest();
      assert(await gap() < 2, 'nicht am Ende, obwohl alles Neue ins Bild passt: ' + await gap());
      assert(readOf(few).at(-1) === 12, 'nicht gelesen, obwohl alles im Bild ist: ' + readOf(few));
    });
    await point('2 Sprung geht vor ' + label, size, async () => {
      long.members[0].read = 10; reads.length = 0;
      await open(long, '&message=' + long.messages[39].id); await text(long, 40).waitFor(); await rest(); await rest();
      const mark = await where('[data-message="' + long.messages[39].id + '"]');
      assert(mark.top >= 0 && mark.bottom <= mark.height, 'die gesuchte Nachricht steht nicht im Bild: ' + JSON.stringify(mark));
    });
    await point('7 Anhang ' + label, size, async () => {
      await open(files); await rest();
      assert(await gap() < 2, 'nicht am Ende: ' + await gap());
      await page.locator('.ch-composer input[type=file]').setInputFiles({ name: 'plan.txt', mimeType: 'text/plain', buffer: Buffer.from('Plan') });
      await page.locator('.ch-waiting').first().waitFor(); await rest();
      await picture('7-anhang-' + label);
      assert(await gap() < 2, 'der Anhang verdeckt die letzte Nachricht: ' + await gap() + ' px');
      // Who reads further up is not moved.
      await stream.evaluate(element => { element.scrollTop -= 300; }); await rest();
      const reading = await top();
      await page.locator('.ch-composer input[type=file]').setInputFiles({ name: 'mehr.txt', mimeType: 'text/plain', buffer: Buffer.from('Mehr') });
      await page.locator('.ch-waiting').nth(1).waitFor(); await rest();
      assert(await top() === reading, 'wer oben liest, wurde verschoben: ' + reading + ' -> ' + await top());
      say(files); const seq = files.messages.length;
      await refresh(); await text(files, seq).waitFor({ state: 'attached', timeout: 8000 }); await rest();
      assert(await top() === reading, 'eine neue Nachricht hat verschoben: ' + reading + ' -> ' + await top());
      // Nothing of this stays for the next size.
      while (await page.locator('.ch-waiting').count()) await page.locator('.ch-waiting button').first().click();
    });
  }
  for (const [label, size] of [['pc', pc], ['handy', phone]]) {
    await point('7 Karte wächst ' + label, size, async () => {
      // One new message: the chat opens at the end, and the card under it grows afterwards.
      card.members[0].read = 39; reads.length = 0;
      await open(card); await page.getByRole('button', { name: 'Erlauben', exact: true }).waitFor(); await rest();
      assert(await gap() < 2, 'die gewachsene Karte steht nicht im Bild: ' + await gap() + ' px');
      assert(readOf(card).at(-1) === 40, 'nicht gelesen, obwohl alles im Bild ist: ' + readOf(card));
    });
  }
  for (const [label, size] of [['pc', pc], ['handy', phone]]) {
    // What she opens herself stays where she tapped, also at the end of the history.
    await point('7 Aufklappen verschiebt nichts ' + label, size, async () => {
      current.members[0].read = current.messages.length;
      await open(current); await rest();
      for (const from of [-6, -3, -1]) {
        const more = page.locator('.ch-stream article').nth(from).locator('.ch-more');
        const top = async () => { await page.waitForTimeout(200); return (await more.boundingBox()).y; };
        // Only as far as it takes to show the menu whole: it then ends where the history ends.
        const asked = async (what, before) => {
          const now = await top(), menu = await page.locator('.ch-menu').boundingBox(), box = await stream.boundingBox();
          const left = box.y + box.height - menu.y - menu.height;
          assert(left > -2 && (Math.abs(now - before) <= 1 || left < 24),
            what + ' verschiebt den Verlauf um ' + Math.round(before - now) + ' px, ' + Math.round(left) + ' px bleiben unter dem Menü (Nachricht ' + from + ')');
          return now;
        };
        await more.scrollIntoViewIfNeeded(); const before = await top();
        await more.click(); const menu = await asked('das Menü', before);
        await page.getByRole('button', { name: 'Mehr Emojis', exact: true }).click();
        assert(Math.abs(await top() - menu) <= 1, 'mehr Emojis verschieben den Verlauf (Nachricht ' + from + ')');
        await more.click(); await stream.evaluate(element => element.scrollTop = element.scrollHeight); await rest();
      }
      card.members[0].read = card.messages.length;
      await open(card); await page.getByRole('button', { name: 'Erlauben', exact: true }).waitFor(); await rest();
      const fold = page.locator('.ch-lumen > summary'), at = () => stream.evaluate(element => element.scrollTop);
      await fold.click(); await rest(); await fold.scrollIntoViewIfNeeded(); await fold.click(); await rest();
      const before = await at();
      await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange'))); await rest();
      assert(Math.abs(await at() - before) <= 1, 'nach dem Aufklappen zieht das Nachladen den Verlauf um ' + Math.round(await at() - before) + ' px');
    });
  }
  await point('2 Linie aus der Liste', pc, async () => {
    // Seen before, then new ones came while another chat stood open: the copy shows first, then the line.
    long.members[0].read = long.messages.length;
    await open(long); await rest(); await page.locator('.ch-rows button', { hasText: few.name }).click(); await rest();
    for (let i = 0; i < 30; i++) say(long);
    reads.length = 0;
    await page.locator('.ch-rows button', { hasText: long.name }).click(); await page.locator('.ch-new').waitFor(); await rest();
    const line = await where('.ch-new');
    assert(line.top >= -5 && line.top < 90, 'nicht bei „Neu ab hier“: ' + JSON.stringify(line));
    assert(!readOf(long).length, 'gelesen, bevor das Ende im Bild war: ' + readOf(long));
  });
  await point('1 Lumen-Blatt am Handy', phone, async () => {
    await open(current); await rest(); reads.length = 0;
    await page.getByRole('button', { name: 'Lumen öffnen', exact: true }).click(); await rest();
    say(current); const seq = current.messages.length;
    await refresh(); await text(current, seq).waitFor({ state: 'attached', timeout: 8000 }); await rest();
    assert(!readOf(current).includes(seq), 'gelesen, obwohl das Lumen-Blatt darüber liegt: ' + readOf(current));
    await page.getByRole('button', { name: 'Nebenansicht schließen', exact: true }).click(); await toEnd(); await rest();
    assert(readOf(current).at(-1) === seq, 'nach dem Schließen nicht gelesen: ' + readOf(current));
  });
  for (const [label, size] of [['pc', pc], ['handy', phone]]) {
    // In a thread only the thread is in view: what waits in the chat stays unread, also while the list is still older.
    await point('1 Faden ' + label, size, async () => {
      const last = () => garden.messages.length;
      const answer = async () => { say(garden); garden.messages.at(-1).thread = 2; await refresh(); await text(garden, last()).waitFor({ timeout: 8000 }); await rest(); };
      garden.members[0].read = last();
      await open(garden); await rest(); await page.locator('.ch-thread[data-thread="2"]').click(); await text(garden, 6).waitFor(); await rest();
      reads.length = 0;
      say(garden); const main = last(); await refresh(); await rest();
      listLag = 300; await answer();
      assert(!readOf(garden).some(seq => seq >= main), 'im Faden als gelesen gemeldet: ' + readOf(garden));
      // A reply alone is still read there, also when the list comes late.
      listLag = 0; garden.members[0].read = last(); await refresh(); await rest(); reads.length = 0;
      listLag = 300; await answer(); listLag = 0;
      assert(readOf(garden).at(-1) === last(), 'die Antwort allein nicht gelesen: ' + readOf(garden));
      // Read elsewhere up to a reply that this history still takes for new: the list's own mark says what waits.
      garden.members[0].read = last(); await refresh(); await rest();
      oldRead = last(); say(garden); garden.messages.at(-1).thread = 2; garden.members[0].read = last(); say(garden); const unseen = last(); reads.length = 0;
      await answer(); oldRead = 0;
      assert(!readOf(garden).some(seq => seq >= unseen), 'mit altem Lesestand als gelesen gemeldet: ' + readOf(garden));
    });
  }
  assert(!errors.length, 'page errors: ' + errors);
  assert(!failed.length, 'ROT ' + failed.length + ': ' + failed.join(' || '));
  return Object.keys(done).join(', ');
}
