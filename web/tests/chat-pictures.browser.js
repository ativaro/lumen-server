async (page, screenshot) => {
  // Pictures of a chat, stepped through in the viewer of Photos (arrow keys, buttons, a swipe): those of the messages
  // the chat holds, in their order, also one of the Drive its sender lets be read there; out of „Geteiltes“ those of
  // that list, with the way to the message. Name and „Speichern“ are those of the picture shown.
  // Mocked API, no server; German and English, 1440 and 390 px.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  const check = (value, message) => { if (!value) throw Error(message); };
  const anna = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic' };
  const ben = { id: '40000000-0000-4000-8000-000000000002', name: 'Ben' };
  const names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const members = [anna, ben].map(row => ({ id: row.id, since: 0, read: 9, delivered: 9 }));
  const room = '60000000-0000-4000-8000-000000000001', thing = '71000000-0000-4000-8000-000000000001';
  const at = minutes => new Date(Date.now() - minutes * 60000).toISOString();
  const say = (seq, sender, text, more) => ({ id: '70000000-0000-4000-8000-00000000000' + seq, seq, sender: sender.id, text, note: null, about: null, created: at(20 - seq), ...more });
  const file = (name, mime) => ({ name, mime, size: 4096 });
  const messages = [
    say(1, ben, '', { file: file('Garten.png', 'image/png') }),
    say(2, anna, '', { file: file('Plan.pdf', 'application/pdf') }),
    say(3, ben, '', { withdrawn: at(15) }),
    say(4, ben, 'Die Masse dazu'),
    say(5, anna, '', { file: file('Zaun.webp', 'image/webp') }),
  ];
  // Of Ben's two Drive pictures she may see one; the other is a locked card without name.
  const drive = { kind: 'file', id: thing, title: 'Dach.jpg', mime: 'image/jpeg', read: true, size: 4096 };
  const links = [{ message: messages[3].id, how: 'shared', ...drive }, { message: messages[3].id, how: 'shared', locked: true }];
  const entry = (message, more) => ({ id: message.id, seq: message.seq, sender: message.sender, created: message.created, file: null, links: [], ...more });
  const shared = [entry(messages[4], { file: messages[4].file }), entry(messages[3], { links: [drive, { locked: true }] }), entry(messages[1], { file: messages[1].file }), entry(messages[0], { file: messages[0].file })];
  const chat = { id: room, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, unread: 0, members, last: messages[4] };
  const cellar = { ...chat, id: '60000000-0000-4000-8000-000000000002', name: 'Keller', last: null };
  // Set, Ben has taken his last picture back and the pages are told so.
  let back = false;
  const now = () => back ? messages.map((message, index) => index === 4 ? say(5, anna, '', { withdrawn: at(1) }) : message) : messages;
  const address = { 'Garten.png': `/api/chats/${room}/messages/${messages[0].id}/file`, 'Dach.jpg': `/api/chats/${room}/messages/${messages[3].id}/things/file/${thing}/content`, 'Zaun.webp': `/api/chats/${room}/messages/${messages[4].id}/file` };
  let language = 'de';
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.goto(origin + '/__start');
  const colors = ['#4a7', '#c63', '#36a'], pictures = {};
  for (const [index, name] of Object.keys(address).entries())
    pictures[address[name]] = Buffer.from((await page.evaluate(([color, name]) => { const c = document.createElement('canvas'); c.width = 800; c.height = 600; const x = c.getContext('2d'); x.fillStyle = color; x.fillRect(0, 0, 800, 600); x.fillStyle = '#fff'; x.font = '64px sans-serif'; x.fillText(name, 60, 320); return c.toDataURL('image/png'); }, [colors[index], name])).split(',')[1], 'base64');
  await page.route('**/api/**', route => {
    const request = route.request(), full = new URL(request.url()).pathname, path = full.slice(4), method = request.method(), send = json => route.fulfill({ json });
    if (pictures[full]) return route.fulfill({ contentType: 'image/png', body: pictures[full] });
    if (path === '/me') return send({ user: anna, can_create: true });
    if (path === '/chats' && method === 'GET') return send({ chats: [chat, cellar], names });
    if (path === '/chats/' + room && method === 'GET') return send({ ...chat, admin: false, messages: now(), changed: back ? [now()[4]] : [], marks: [], reactions: [], links, names, pins: [], older: false, more: false, runs: [] });
    if (path === '/chats/' + cellar.id && method === 'GET') return send({ ...cellar, admin: false, messages: [], marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: [] });
    if (path === `/chats/${room}/shared`) return send({ messages: back ? shared.slice(1) : shared, names, more: false });
    if (path.endsWith('/read') && method === 'POST') return send({ id: 'ok' });
    if (path === '/meetings') return send({ on: false, meetings: [] });
    if (path === '/status') return send({ ready: true });
    if (path === '/health') return send({ worker: true });
    if (path === '/sync-preferences') return send({ profile: { language, appearance: 'graphite' }, enabled: false, revision: 0 });
    if (path === '/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: 'retry: 300\n' + (back ? `data: ${JSON.stringify({ kind: 'chat.changed', payload: { id: room } })}\n\n` : ': fixture\n\n') });
    if (['/notifications/feed', '/code-library', '/conversations', '/project-collections'].includes(path)) return send({ items: [], next: null });
    return send([]);
  });
  const words = {
    de: { view: 'Bildansicht', save: 'Speichern', close: 'Schließen', prev: 'Vorheriges Foto', next: 'Nächstes Foto', show: 'Im Chat zeigen', info: /Gruppeninfo öffnen/, shared: 'Geteiltes' },
    en: { view: 'Picture view', save: 'Save', close: 'Close', prev: 'Previous photo', next: 'Next photo', show: 'Show in chat', info: /Open group info/, shared: 'Shared' },
  };
  for (const [lang, width] of [['de', 1440], ['en', 1440], ['de', 390], ['en', 390]]) {
    const name = `${lang}-${width}`, say = words[lang], phone = width < 500;
    language = lang;
    await page.setViewportSize({ width, height: phone ? 800 : 900 });
    await page.goto(origin + '/__start');
    await page.evaluate(async lang => { localStorage.setItem('lumen-language', lang); localStorage.setItem('lumen-appearance', 'graphite'); await Promise.all((await indexedDB.databases()).map(kept => new Promise(done => { const gone = indexedDB.deleteDatabase(kept.name); gone.onsuccess = gone.onerror = done; }))); }, lang);
    await page.goto(origin + '/?app=chat&chat=' + room);
    const view = page.locator('dialog.photo-lightbox');
    // Which picture stands there, what it counts and what „Speichern“ takes.
    const shows = async (file, count, where) => {
      await view.locator(`img.photo-lightbox-image[alt="${file}"]`).waitFor({ timeout: 5000 });
      const save = view.getByRole('link', { name: say.save });
      check(await save.getAttribute('href') === address[file] && await save.getAttribute('download') === file, `${name} ${where}: „Speichern“ is not of ${file}`);
      check((await view.locator('header strong').textContent()) === file, `${name} ${where}: the name is not ${file}`);
      check((await view.locator('header span').textContent()) === count, `${name} ${where}: counts ${await view.locator('header span').textContent()}, not ${count}`);
    };
    // From the message: the pictures of the chat in their order, without the taken-back and the locked one.
    await page.locator('.ch-picture img[alt="Dach.jpg"]').click();
    await shows('Dach.jpg', '2 / 3', 'chat');
    await page.keyboard.press('ArrowRight');
    await shows('Zaun.webp', '3 / 3', 'arrow right');
    check(await view.getByRole('button', { name: say.next }).isDisabled(), name + ': steps past the last picture');
    await view.getByRole('button', { name: say.prev }).click();
    await shows('Dach.jpg', '2 / 3', 'button back');
    // A swipe to the right leads to the one before, as in Photos.
    const stage = await view.locator('.photo-lightbox-stage').boundingBox();
    const [x, y] = [stage.x + stage.width / 2, stage.y + stage.height / 2];
    // Stays inside the narrow window: what is let go outside it, Firefox does not take as the end of the press.
    await page.mouse.move(x, y); await page.mouse.down(); await page.mouse.move(x + 150, y, { steps: 8 }); await page.mouse.up();
    await shows('Garten.png', '1 / 3', 'swipe');
    await page.waitForTimeout(400);
    await screenshot?.(name + '-chat');
    check(!await view.getByRole('button', { name: say.show }).count(), name + ': „Im Chat zeigen“ inside the chat');
    await view.getByRole('button', { name: say.close, exact: true }).click();
    check(!await view.count(), name + ': does not close');
    // Out of „Geteiltes“: that list's pictures, newest first, and on to the message of the one shown.
    await page.locator('.ch-head').getByRole('button', { name: say.info }).click();
    const list = page.locator('.ch-side .lk-in');
    await list.getByText(say.shared, { exact: true }).click();
    await list.getByRole('button', { name: /Zaun\.webp/ }).click();
    await shows('Zaun.webp', '1 / 3', 'shared');
    await page.keyboard.press('ArrowRight');
    await shows('Dach.jpg', '2 / 3', 'shared, next');
    await page.waitForTimeout(400);
    await screenshot?.(name + '-geteiltes');
    await view.getByRole('button', { name: say.show }).click();
    check(!await view.count(), name + ': the viewer stays over the message');
    await page.waitForFunction(wanted => document.activeElement?.dataset.message === wanted, messages[3].id, { timeout: 5000 });
    // On the phone the info made way for the message; the list is one step back.
    check(await page.locator('.ch-side').count() === (phone ? 0 : 1), name + ': the info beside the chat');
    // What is no picture still leads straight to its message.
    if (!phone) {
      await list.getByRole('button', { name: /Plan\.pdf/ }).click();
      await page.waitForFunction(wanted => document.activeElement?.dataset.message === wanted, messages[1].id, { timeout: 5000 });
      check(!await view.count(), name + ': a PDF opens the viewer');
    }
    check(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), name + ': wider than the screen');
    // Another chat takes this one's place under the viewer (a Mitteilung, „Zurück“ of the phone): the viewer goes with its
    // chat and does not come back by itself.
    const go = id => page.evaluate(id => dispatchEvent(new CustomEvent('lumen-open', { detail: { page: 'chat', jump: { kind: 'chat', id } } })), id);
    const head = title => page.locator('.ch-head').getByText(title, { exact: true }).first().waitFor({ timeout: 5000 });
    const picture = page.locator('.ch-picture img[alt="Dach.jpg"]');
    const gone = async where => { await page.waitForTimeout(500); if (await view.count()) errors.push(`${name}: ${where}`); };
    const fresh = async () => {
      await page.goto(origin + '/?app=chat');
      await page.locator('.ch-rows').getByText('Gartenhaus', { exact: true }).click();
      await picture.waitFor();
    };
    await fresh();
    await picture.click();
    await shows('Dach.jpg', '2 / 3', 'before the other chat');
    await go(cellar.id); await head('Keller');
    await go(room); await head('Gartenhaus'); await picture.waitFor();
    await gone('the viewer springs open again on the way back into the chat');
    await fresh();
    if (phone) {
      await picture.click();
      await shows('Dach.jpg', '2 / 3', 'before „Zurück“');
      await page.goBack();
      await page.locator('.ch-rows').getByText('Gartenhaus', { exact: true }).click();
      await picture.waitFor();
      await gone('the viewer springs open again after „Zurück“');
      await fresh();
    }
    const fromShared = async () => {
      await page.locator('.ch-head').getByRole('button', { name: say.info }).click();
      await list.getByText(say.shared, { exact: true }).click();
      await list.getByRole('button', { name: /Zaun\.webp/ }).click();
      await shows('Zaun.webp', '1 / 3', 'shared again');
    };
    await fromShared();
    await go(cellar.id); await head('Keller');
    await gone('the viewer out of „Geteiltes“ stays over another chat');
    // Taken back while the viewer out of „Geteiltes“ is open: it steps through the list as it is now.
    await fresh();
    await fromShared();
    await page.keyboard.press('ArrowRight');
    await shows('Dach.jpg', '2 / 3', 'before it is taken back');
    back = true;
    await page.waitForFunction(() => document.querySelector('dialog.photo-lightbox header span')?.textContent === '1 / 2', null, { timeout: 8000 })
      .catch(() => errors.push(name + ': a taken-back picture stays in the viewer'));
    back = false;
  }
  check(!errors.length, errors.join('; '));
}
