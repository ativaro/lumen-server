async (page, screenshot) => {
  // Threads in a group: „Antworten“ quotes in the chat, „Im Faden antworten“ opens the thread. The chat shows one line
  // per thread at its newest answer, the thread takes the chat's place with the same input, „Zurück“ leads to where the
  // chat stood. Phone and desktop width. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [], reads = [], sent = [];
  let offline = false, size = 0;
  const id = n => '70000000-0000-4000-8000-' + String(n).padStart(12, '0');
  const [me, anna, ben, carla] = [901, 902, 903, 904].map(id);
  const names = { [me]: 'Mara', [anna]: 'Anna', [ben]: 'Ben', [carla]: 'Carla' };
  const group = '60000000-0000-4000-8000-000000000001', direct = '60000000-0000-4000-8000-000000000002';
  const now = Date.now(), at = seq => new Date(now - (60 - seq) * 60000).toISOString();
  let messages = [], runs = [];
  const say = (chat, seq, sender, text, to, inThread = true) => {
    const target = to && messages.find(row => row.seq === to);
    const row = { id: id(seq), chat, seq, sender, text, note: null, about: null, created: at(seq), reply: target?.id ?? null,
      // As the database sets it: only in a group, and only where the sender asks or the answered message is in one.
      thread: target && chat === group ? target.thread ?? (inThread ? target.seq : null) : null,
      quote: target ? { sender: target.sender, text: target.text, lumen: false, file: null, voice: null, withdrawn: false } : null };
    messages.push(row);
    return row;
  };
  const members = (read, people) => people.map(person => ({ id: person, since: 0, read: person === me ? read : 0, delivered: 0 }));
  const fill = () => {
    messages = [];
    say(group, 1, anna, 'Wer kommt Samstag zum Streichen?');
    say(group, 2, ben, 'Ich, ab zehn.', 1);
    say(group, 3, carla, 'Ich auch, ich bringe die lange Leiter mit.', 2);
    say(group, 4, carla, 'Am Dienstag wird der Stromzähler getauscht, jemand muss zwischen 8 und 12 da sein.');
    say(group, 5, me, 'Ich bin ab 8 da.', 4);
    say(group, 6, me, 'Dann kaufe ich die Farbe.', 1);
    say(group, 7, ben, 'Hat jemand den Schlüssel für den Schuppen?');
    say(group, 8, ben, 'Nimm gleich zwei Eimer.', 6);
    say(direct, 9, ben, 'Kommst du?');
  };
  const rooms = () => [
    { id: group, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, unread: 1, members: members(7, [me, anna, ben, carla]) },
    { id: direct, kind: 'direct', name: '', icon: '', muted: false, unread: 0, members: members(9, [me, ben]) },
  ].map(room => ({ ...room, last: messages.filter(row => row.chat === room.id).at(-1) }));
  const read = (chat, query) => {
    const number = key => query.has(key) ? Number(query.get(key)) : null;
    const thread = number('thread'), after = number('after');
    const own = messages.filter(row => row.chat === chat);
    const shown = own.filter(row => (!thread || row.seq === thread || row.thread === thread) && (after === null || row.seq > after));
    const threads = [...new Set(own.map(row => row.thread).filter(Boolean))].map(number => ({ thread: number,
      count: own.filter(row => row.thread === number).length, first: own.find(row => row.seq === number) }));
    const pins = own.filter(row => [3, 7].includes(row.seq)).map(row => ({ id: row.id, sender: row.sender, text: row.text }));
    return { ...rooms().find(room => room.id === chat), admin: false, messages: shown, threads, changed: [], reactions: [], links: [], marks: [],
      pins: chat === group ? pins : [], names, older: false, ...after !== null && { more: false }, runs: chat === group ? runs : [] };
  };
  page.on('pageerror', error => errors.push(error.message));
  // A synthetic tone in place of a microphone.
  await page.addInitScript(() => {
    navigator.mediaDevices.getUserMedia = async () => {
      const context = new AudioContext(), tone = context.createOscillator(), stream = context.createMediaStreamDestination();
      tone.connect(stream); tone.start(); await context.resume();
      return stream.stream;
    };
  });
  await page.addInitScript(() => { try { localStorage.setItem('lumen-language', sessionStorage.getItem('test-language') || 'de'); } catch {} });
  await page.context().route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: { id: me, name: 'Mara', email: 'mara@test.invalid', csrf: 'synthetic', admin: false }, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: rooms(), names });
    const chat = path.match(/^\/api\/chats\/(60000000[^/]+)(\/.*)?$/);
    if (chat && !chat[2] && method === 'GET') { reads.push(url.search); return send(read(chat[1], url.searchParams)); }
    if (chat && chat[2] === '/messages' && method === 'POST') {
      // The browser's offline mode does not reach an answered route.
      if (offline) return route.abort('internetdisconnected');
      const body = request.postDataJSON(), seq = 10 + sent.length;
      sent.push(body);
      const row = say(chat[1], seq, me, body.text, messages.find(row => row.id === body.reply_to)?.seq, !!body.in_thread);
      row.key = body.key; row.created = new Date().toISOString();
      return send({ seq });
    }
    if (path.endsWith('/read')) return send({});
    const drive = path.match(/^\/api\/drive\/uploads\/[0-9a-f-]{36}(\/finish)?$/);
    if (drive) {
      if (drive[1]) return send({ id: id(800), name: 'x', version: 1 });
      if (method === 'POST') { size = request.postDataJSON().size; return send({ id: id(801), offset: 0, size }); }
      return send({ id: id(801), offset: size, size });
    }
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    return send([]);
  });

  const stream = page.locator('.ch-stream'), field = page.locator('.ch-composer textarea');
  const bubbles = () => stream.locator('.ch-message .ch-bubble > p').allInnerTexts();
  const lines = () => stream.locator('.ch-thread');
  const until = async (check, message) => {
    for (let i = 0; i < 60; i++) { if (await check()) return; await page.waitForTimeout(100); }
    throw Error(message);
  };
  const flat = async locator => (await locator.innerText()).replace(/\s+/g, ' ');
  const wide = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const title = () => page.locator('.ch-head h2').innerText();
  const inChat = () => until(async () => await title() === 'Gartenhaus' && await lines().count() >= 2, 'the chat again');
  const inThread = () => until(async () => await title() === 'Faden', 'the thread');
  const send = async text => {
    const before = sent.length;
    await field.fill(text);
    await page.locator('.ch-composer .ch-send').click();
    await until(() => sent.length > before, 'sent: ' + text);
    return sent.at(-1);
  };
  const menu = words => stream.getByRole('button', { name: 'Aktionen: ' + words, exact: true }).click();
  const action = async (words, name) => {
    await menu(words);
    await stream.locator('.ch-menu').getByRole('button', { name, exact: true }).click();
  };
  const focused = () => page.evaluate(() => document.activeElement?.matches('.ch-composer textarea'));
  // „Senden“ on what already stands in the input.
  const go = async () => {
    const before = sent.length;
    await page.locator('.ch-composer .ch-send').click();
    await until(() => sent.length > before, 'sent');
    return sent.at(-1);
  };
  const into = (body, number) => body.reply_to === id(number) && body.in_thread === true;
  const quoting = (body, number) => body.reply_to === id(number) && !('in_thread' in body);
  const pin = async words => {
    await page.locator('.ch-pins summary').click();
    await page.locator('.ch-pins .ch-pin', { hasText: words }).click();
  };
  // Nothing of the run before stays: on a page without code, so that nothing holds the device's copy open.
  await page.route(origin + '/__blank', route => route.fulfill({ contentType: 'text/html', body: '<link rel="icon" href="data:,">' }));
  const forget = async language => {
    await page.goto(origin + '/__blank');
    await page.evaluate(async language => {
      for (const { name } of await indexedDB.databases()) await new Promise(done => { const gone = indexedDB.deleteDatabase(name); gone.onsuccess = gone.onerror = done; });
      localStorage.clear(); sessionStorage.clear(); sessionStorage.setItem('test-language', language);
    }, language);
  };
  const sizes = [['375', { width: 375, height: 760 }], ['1440', { width: 1440, height: 900 }]];
  for (const [label, size] of sizes) {
    fill(); sent.length = 0; reads.length = 0;
    await forget('de');
    await page.setViewportSize(size);
    await page.goto(origin + '/?app=chat&chat=' + group);
    await inChat();
    // One line per thread, at its newest answer; the answers themselves are not in the chat.
    assert((await bubbles()).join('|') === [1, 4, 7].map(seq => messages[seq - 1].text).join('|'), label + ': first messages only: ' + await bubbles());
    assert(await lines().count() === 2, label + ': two threads');
    const [meter, painting] = [await flat(lines().nth(0)), await flat(lines().nth(1))];
    assert(meter.startsWith('Du: Ich bin ab 8 da.') && meter.includes('1 Antwort'), label + ': right below its first message no repeat: ' + meter);
    assert(painting.startsWith('↳ Anna: Wer kommt Samstag zum Streichen? Ben: Nimm gleich zwei Eimer. 4 Antworten') && painting.endsWith('neu'), label + ': the newest answer with its words: ' + painting);
    assert(await stream.locator('.ch-replies').allInnerTexts().then(all => all.join() === '4 Antworten'), label + ': the count under the first message');
    // „Neu ab hier“ stands before the line of the unread answer.
    assert(await page.evaluate(() => document.querySelector('.ch-new').nextElementSibling.matches('.ch-thread[data-thread="1"]')), label + ': the new line');
    assert(await wide() <= 0, label + ': nothing wider than the screen');
    await screenshot?.(label + '-chat');

    // The line opens the thread in the chat's place.
    await lines().nth(1).click();
    await inThread();
    await until(async () => (await bubbles()).length === 5, label + ': the thread whole');
    assert(reads.some(query => query.includes('thread=1')), label + ': read by its number: ' + reads);
    assert((await bubbles()).join('|') === [1, 2, 3, 6, 8].map(seq => messages[seq - 1].text).join('|'), label + ': its messages: ' + await bubbles());
    assert(await stream.locator('.ch-quote').count() === 2, label + ': a quote only of an answer, not of the first message');
    assert(await stream.locator('.ch-rule').count() === 1, label + ': the first message stands apart');
    assert(await field.getAttribute('placeholder') === 'Antworten …', label + ': the input says where it goes');
    assert(await page.locator('.ch-pins').count() === 0 && await wide() <= 0, label + ': only the thread');
    await screenshot?.(label + '-faden');
    const first = await send('Ich streiche mit.');
    assert(into(first, 1) && !first.lumen, label + ': written into the thread: ' + JSON.stringify(first));
    await until(async () => (await bubbles()).at(-1) === 'Ich streiche mit.', label + ': shown in the thread');
    assert(await page.locator('.ch-replybar').count() === 0, label + ': no bar for the ordinary case');

    // „Zurück“: the chat as it was, with the line moved on.
    await page.getByRole('button', { name: 'Zurück zum Chat', exact: true }).click();
    await inChat();
    await until(async () => (await flat(lines().last())).includes('Du: Ich streiche mit. 5 Antworten'), label + ': the line has moved on: ' + await flat(lines().last()));

    // Both stand in the menu of a message.
    await menu('Hat jemand den Schlüssel für den Schuppen?');
    const entries = await stream.locator('.ch-menu').getByRole('button').allInnerTexts();
    assert(entries.indexOf('Antworten') >= 0 && entries[entries.indexOf('Antworten') + 1] === 'Im Faden antworten', label + ': side by side: ' + entries);
    await stream.locator('.ch-menu').scrollIntoViewIfNeeded();
    await screenshot?.(label + '-menue');
    // „Antworten“ quotes in the chat.
    const bar = page.locator('.ch-replybar');
    await stream.locator('.ch-menu').getByRole('button', { name: 'Antworten', exact: true }).click();
    assert(await title() === 'Gartenhaus' && await focused() && (await flat(bar)).includes('Schlüssel') && !(await flat(bar)).includes('Im Faden'), label + ': a quote where one is');
    assert(quoting(await send('Meinst du den kleinen?'), 7), label + ': and no thread: ' + JSON.stringify(sent.at(-1)));
    await until(async () => (await bubbles()).at(-1) === 'Meinst du den kleinen?' && await lines().count() === 2, label + ': it stands in the chat');
    // Also the first message of a thread, quoted in the chat, stays in the chat, over a reload as well.
    await action('Wer kommt Samstag zum Streichen?', 'Antworten');
    await field.fill('Wetter passt übrigens.');
    await page.waitForTimeout(300);
    await page.reload();
    await inChat();
    await until(async () => await bar.count() === 1 && await field.inputValue() === 'Wetter passt übrigens.', label + ': the quote after a reload');
    assert(!(await flat(bar)).includes('Im Faden') && quoting(await go(), 1), label + ': still a quote in the chat: ' + JSON.stringify(sent.at(-1)));
    await until(async () => (await flat(lines().first()) + await flat(lines().nth(1))).includes('5 Antworten'), label + ': it counts in no thread');

    // „Im Faden antworten“ opens the thread of the message with the input ready.
    await action('Hat jemand den Schlüssel für den Schuppen?', 'Im Faden antworten');
    await inThread();
    assert(await focused(), label + ': the input has the cursor');
    assert((await bubbles()).join() === 'Hat jemand den Schlüssel für den Schuppen?', label + ': its own thread');
    assert(into(await send('Liegt im Flur.'), 7), label + ': the first answer');
    await until(async () => (await bubbles()).length === 2, label + ': two now');
    // Inside, „Antworten“ quotes in the same thread; there is no second entry.
    await menu('Liegt im Flur.');
    assert(await stream.locator('.ch-menu').getByRole('button', { name: 'Im Faden antworten', exact: true }).count() === 0, label + ': one entry inside');
    await stream.locator('.ch-menu').getByRole('button', { name: 'Antworten', exact: true }).click();
    assert(into(await send('Unter der Matte.'), 10 + sent.findIndex(body => body.text === 'Liegt im Flur.')), label + ': the quote in the thread: ' + JSON.stringify(sent.at(-1)));
    await until(async () => (await bubbles()).length === 3, label + ': three now');
    // The back button of the phone or browser leads back too.
    await page.evaluate(() => history.back());
    await inChat();
    await until(async () => await lines().count() === 3, label + ': a third thread');

    // Half a sentence written in a thread stays bound to it in the chat, also over a reload, and the bar says so.
    await stream.locator('.ch-thread[data-thread="4"]').click();
    await inThread();
    await field.fill('Ich kann auch');
    await page.getByRole('button', { name: 'Zurück zum Chat', exact: true }).click();
    await inChat();
    assert(await field.inputValue() === 'Ich kann auch' && (await flat(bar)).includes('Im Faden') && (await flat(bar)).includes('Am Dienstag'), label + ': the bar says where it goes');
    await page.waitForTimeout(300);
    await page.reload();
    await inChat();
    await until(async () => await bar.count() === 1, label + ': still bound after a reload');
    assert((await flat(bar)).includes('Im Faden') && into(await go(), 4), label + ': and into its thread: ' + JSON.stringify(sent.at(-1)));

    // Without a connection it waits in the thread, stays in sight in the chat, also over a reload, and then goes into
    // the thread.
    await stream.locator('.ch-thread[data-thread="4"]').click();
    await inThread();
    const waiting = stream.getByRole('img', { name: 'unterwegs' });
    offline = true;
    await page.context().setOffline(true);
    await field.fill('Und ich bringe Kaffee.');
    await page.locator('.ch-composer .ch-send').click();
    await until(async () => await waiting.count() === 1, label + ': waits in the thread');
    await page.getByRole('button', { name: 'Zurück zum Chat', exact: true }).click();
    await inChat();
    assert(await waiting.count() === 1 && sent.at(-1).text === 'Ich kann auch', label + ': and in the chat');
    await page.context().setOffline(false);
    await page.reload();
    await inChat();
    await until(async () => await waiting.count() === 1, label + ': kept over a reload');
    offline = false;
    await until(() => sent.at(-1).text === 'Und ich bringe Kaffee.', label + ': goes once back');
    assert(into(sent.at(-1), 4), label + ': still into its thread: ' + JSON.stringify(sent.at(-1)));
    await until(async () => await waiting.count() === 0, label + ': arrived');

    // Looking into a thread takes what was written for the chat nowhere; „Im Faden antworten“ does.
    const kept = page.locator('.ch-waiting');
    const back = async () => { await page.getByRole('button', { name: 'Zurück zum Chat', exact: true }).click(); await inChat(); };
    const intoMeter = async () => { await stream.locator('.ch-thread[data-thread="4"]').click(); await inThread(); };
    await field.fill('Für alle');
    await intoMeter();
    await back();
    assert(await field.inputValue() === 'Für alle' && await bar.count() === 0, label + ': looked only, no bar');
    assert((await send('Für alle')).reply_to === null, label + ': and it goes to the chat');
    await field.fill('Ich frage Ben');
    await action('Hat jemand den Schlüssel für den Schuppen?', 'Im Faden antworten');
    await inThread();
    await back();
    assert((await flat(bar)).includes('Im Faden') && (await flat(bar)).includes('Schlüssel'), label + ': gone in to answer, it stays in the thread');
    await bar.getByRole('button').click();
    await field.fill('');

    // A file picked in a thread, without a word, stays with it over a reload and goes into it.
    await intoMeter();
    await page.locator('.ch-composer input[type=file]').setInputFiles({ name: 'Plan.txt', mimeType: 'text/plain', buffer: Buffer.from('Plan') });
    await until(async () => await kept.count() === 1, label + ': the file waits');
    await page.waitForTimeout(300);
    await page.reload();
    await inChat();
    await until(async () => await bar.count() === 1 && await kept.count() === 1, label + ': file and thread after a reload');
    assert((await flat(bar)).includes('Im Faden') && (await flat(bar)).includes('Am Dienstag'), label + ': the bar says which');
    const filed = await go();
    assert(into(filed, 4) && filed.file, label + ': the file into the thread: ' + JSON.stringify(filed));

    // The row of the thread goes to the end with that answer: a press before it has moved would hit nothing.
    await until(async () => await kept.count() === 0, label + ': the file has arrived');
    // A recording begun in a thread and kept by „Zurück“ belongs to it.
    await intoMeter();
    await page.locator('.ch-composer').getByRole('button', { name: 'Sprachnachricht aufnehmen' }).click();
    await page.getByRole('button', { name: 'Sprachnachricht senden', exact: true }).waitFor();
    await page.waitForTimeout(1200);
    await back();
    await until(async () => await kept.count() === 1, label + ': the recording waits');
    assert((await flat(bar)).includes('Im Faden'), label + ': bound to its thread');
    const spoken = await go();
    assert(into(spoken, 4) && spoken.voice >= 1, label + ': the recording into the thread: ' + JSON.stringify(spoken));

    // Every way to a message: into its thread, and out of it again.
    await pin('lange Leiter');
    await inThread();
    await until(() => page.evaluate(() => document.activeElement?.getAttribute('data-message') === '70000000-0000-4000-8000-000000000003'), label + ': a pinned answer opens its thread there');
    await page.getByRole('button', { name: 'Zurück zum Chat', exact: true }).click();
    await inChat();
    await page.goto(origin + '/?app=chat&chat=' + group + '&message=2');
    await inThread();
    await until(async () => (await bubbles()).includes('Ich, ab zehn.'), label + ': an address of an answer opens its thread');

    // A question to Lumen in a thread says so, and stands there for all.
    await field.fill('@Lumen wer kommt?');
    await field.press('Escape');
    await page.getByRole('button', { name: 'Nur ich', exact: true }).click();
    await page.locator('.ch-composer .ch-send').click();
    await until(() => sent.at(-1)?.text === '@Lumen wer kommt?', label + ': asked');
    assert(into(sent.at(-1), 1) && sent.at(-1).lumen.includes('Gefragt im Faden zu Nachricht Nummer 1.'), label + ': ' + sent.at(-1).lumen);

    // Two people have no threads: „Antworten“ only.
    await page.goto(origin + '/?app=chat&chat=' + direct);
    await until(async () => await title() === 'Ben', label + ': the direct chat');
    await menu('Kommst du?');
    assert(await stream.locator('.ch-menu').getByRole('button', { name: 'Im Faden antworten', exact: true }).count() === 0, label + ': no second entry');
    await stream.locator('.ch-menu').getByRole('button', { name: 'Antworten', exact: true }).click();
    assert(await title() === 'Ben' && await page.locator('.ch-replybar').count() === 1, label + ': a quote, no thread');
    assert(quoting(await send('Ja.'), 9) && await lines().count() === 0, label + ': no line either');
  }
  // English words, in the light theme.
  fill();
  await forget('en');
  await page.evaluate(() => localStorage.setItem('lumen-appearance', 'atelier'));
  await page.setViewportSize(sizes[0][1]);
  await page.goto(origin + '/?app=chat&chat=' + group);
  await until(async () => await lines().count() === 2, 'English chat');
  // A run at work asked in a thread: its box hangs below the thread's line, and in the thread below the question.
  runs = [{ task: id(500), key: id(501), message: id(5), created: at(5), state: 'running', question: 'Wer ist da?' }];
  await page.reload();
  await until(() => page.evaluate(() => !!document.querySelector('.ch-thread[data-thread="4"] + .ch-lumen')), 'the box of a collapsed question');
  await lines().first().click();
  await until(() => page.evaluate(() => !!document.querySelector('.ch-message.own + .ch-lumen')), 'the box in the thread');
  await page.getByRole('button', { name: 'Back to the chat', exact: true }).click();
  await until(async () => await lines().count() === 2, 'English chat after the box');
  runs = [];
  await page.reload();
  await until(async () => await lines().count() === 2 && await stream.locator('.ch-lumen').count() === 0, 'English chat without the run');
  await stream.getByRole('button', { name: 'Actions: Hat jemand den Schlüssel für den Schuppen?', exact: true }).click();
  assert((await stream.locator('.ch-menu').getByRole('button').allInnerTexts()).join('|').includes('Reply|Reply in thread'), 'English menu');
  await stream.getByRole('button', { name: 'Actions: Hat jemand den Schlüssel für den Schuppen?', exact: true }).click();
  assert((await flat(lines().last())).includes('4 replies') && (await flat(lines().last())).endsWith('new'), 'English line: ' + await flat(lines().last()));
  await lines().last().click();
  await until(async () => await title() === 'Thread', 'English thread');
  assert(await field.getAttribute('placeholder') === 'Reply …', 'English input');
  await until(async () => (await bubbles()).length === 5, 'English thread whole');
  await screenshot?.('hell-faden');
  await page.getByRole('button', { name: 'Back to the chat', exact: true }).click();
  await until(async () => await lines().count() === 2, 'English chat again');
  await screenshot?.('hell-chat');
  await page.setViewportSize(sizes[1][1]);
  await page.reload();
  await until(async () => await lines().count() === 2, 'wide and light');
  await screenshot?.('hell-breit-chat');
  await lines().last().click();
  await until(async () => (await bubbles()).length === 5, 'the thread, wide and light');
  await screenshot?.('hell-breit-faden');
  assert(!errors.length, 'page errors: ' + errors);
  return 'ok';
}
