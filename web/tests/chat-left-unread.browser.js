async (page, screenshot) => {
  // „Als ungelesen markieren“ (rust: `left_unread`, migration 489): from the menu of a message and from the info of the
  // chat, and back. The list and the number at „Chat & Meet“ count the chat as one, „Was braucht mich?“ does not ask for
  // it; the browser says with each read that she has the chat open, and takes the mark away when she opens it again.
  // Mocked API, no server; German and English, 1440 and 390 px.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  const check = (value, message) => { if (!value) throw Error(message); };
  const anna = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic' };
  const ben = { id: '40000000-0000-4000-8000-000000000002', name: 'Ben' };
  const names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const members = [anna, ben].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0 }));
  const message = { id: '70000000-0000-4000-8000-000000000001', seq: 5, sender: ben.id, text: 'Kommst du am Freitag?', note: null, about: null, created: new Date().toISOString() };
  const id = '60000000-0000-4000-8000-000000000001';
  let row, posts, language = 'de', thread;
  await page.addInitScript(() => addEventListener('lumen-unread', event => { window.unreadSum = event.detail; }));
  await page.route('**/api/**', route => {
    const request = route.request(), path = new URL(request.url()).pathname.slice(4), method = request.method(), send = json => route.fulfill({ json });
    if (path === '/me') return send({ user: anna, can_create: true });
    if (path === '/chats' && method === 'GET') return send({ chats: [row], names });
    if (path === '/chats/' + id && method === 'GET') return send({ ...row, admin: false, messages: thread ?? [message], ...thread && { threads: [{ thread: 5, count: thread.length, first: message }] }, marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: [] });
    if (path === '/chats/' + id + '/read' && method === 'POST') {
      const body = request.postDataJSON();
      posts.push(body);
      // As the server does it: she says so, or a read that does not say she has the chat open.
      if (body.unread) row = { ...row, left_unread: true, by_hand: true, unread: 1 };
      else if (body.unread === false || !body.stays) row = { ...row, left_unread: false, by_hand: false, unread: 0 };
      return send({ id });
    }
    if (path === '/meetings') return send({ on: false, meetings: [] });
    if (path === '/status') return send({ ready: true });
    if (path === '/health') return send({ worker: true });
    if (path === '/sync-preferences') return send({ profile: { language, appearance: 'graphite' }, enabled: false, revision: 0 });
    if (path === '/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/notifications/feed', '/code-library', '/conversations', '/project-collections'].includes(path)) return send({ items: [], next: null });
    return send([]);
  });
  const words = {
    de: { leave: 'Als ungelesen markieren', read: 'Als gelesen markieren', left: 'Als ungelesen markiert.', done: 'Als gelesen markiert.', actions: /^Aktionen:/, info: /Info öffnen: Ben/, count: '1 ungelesen' },
    en: { leave: 'Mark as unread', read: 'Mark as read', left: 'Marked as unread.', done: 'Marked as read.', actions: /^Actions:/, info: /Open info: Ben/, count: '1 unread' },
  };
  for (const [lang, width] of [['de', 1440], ['en', 1440], ['de', 390], ['en', 390]]) {
    const name = `${lang}-${width}`, say = words[lang], phone = width < 500;
    language = lang;
    row = { id, kind: 'direct', name: '', icon: '', muted: false, unread: 0, left_unread: false, by_hand: false, mentioned: false, last: message, members };
    posts = [];
    await page.setViewportSize({ width, height: phone ? 800 : 900 });
    await page.goto(origin + '/__start');
    await page.evaluate(async lang => { localStorage.setItem('lumen-language', lang); localStorage.setItem('lumen-appearance', 'graphite'); await Promise.all((await indexedDB.databases()).map(kept => new Promise(done => { const gone = indexedDB.deleteDatabase(kept.name); gone.onsuccess = gone.onerror = done; }))); }, lang);
    await page.goto(origin + '/?app=chat');
    const chat = page.locator('.ch-list .ch-rows button').filter({ hasText: 'Ben' });
    const count = chat.locator('.ch-count');
    await chat.click();
    // Opening reads, and says that she has the chat open; there was nothing to take away.
    await page.waitForTimeout(500);
    check(posts.length && posts.every(body => body.stays === true && body.seq === 5), name + ': opening sent ' + JSON.stringify(posts));
    posts = [];
    await page.getByRole('button', { name: say.actions }).first().click();
    const inMenu = page.locator('.ch-menu').getByRole('button', { name: say.leave, exact: true });
    await inMenu.waitFor({ timeout: 5000 });
    await inMenu.scrollIntoViewIfNeeded();
    await screenshot?.(name + '-menue');
    await inMenu.click();
    await page.getByRole('status').filter({ hasText: say.left }).waitFor({ timeout: 5000 });
    check(JSON.stringify(posts) === '[{"unread":true}]', name + ': the menu sent ' + JSON.stringify(posts));
    await page.waitForFunction(() => window.unreadSum === 1, null, { timeout: 5000 });
    // The info of the chat: the way back and again.
    await page.locator('.ch-head').getByRole('button', { name: say.info }).click();
    const side = page.locator('.ch-side');
    await side.getByRole('button', { name: say.read, exact: true }).click();
    await page.waitForFunction(() => window.unreadSum === 0, null, { timeout: 5000 });
    check(JSON.stringify(posts.at(-1)) === '{"seq":5}', name + ': „gelesen“ sent ' + JSON.stringify(posts.at(-1)));
    await side.getByRole('button', { name: say.leave, exact: true }).click();
    await side.getByRole('button', { name: say.read, exact: true }).waitFor({ timeout: 5000 });
    await screenshot?.(name + '-info');
    check(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), name + ': wider than the screen');
    // She stays in the chat: nothing takes the mark away, and no line says that something there is new.
    posts = [];
    await page.waitForTimeout(500);
    check(!posts.some(body => body.unread === false || body.seq !== undefined && !body.stays), name + ': the mark went by itself ' + JSON.stringify(posts));
    // Away and back to the list: one, without a sentence about something new.
    await page.goto(origin + '/?app=chat');
    await count.waitFor({ timeout: 8000 });
    check((await count.textContent()).trim() === '1' && await count.getAttribute('aria-label') === say.count, name + ': the list counts ' + await count.textContent());
    check(!await page.locator('.ch-foryou').count(), name + ': „Was braucht mich?“ asks for it');
    await screenshot?.(name + '-liste');
    // Opening it takes it away.
    posts = [];
    await chat.click();
    await page.waitForFunction(() => window.unreadSum === 0, null, { timeout: 8000 });
    check(posts.filter(body => body.unread === false).length === 1, name + ': opening sent ' + JSON.stringify(posts));
  }
  // A thread of a group is no opening of the chat: going in and back leaves her mark, opening the chat again takes it.
  language = 'de';
  const answer = { ...message, id: '70000000-0000-4000-8000-000000000002', seq: 6, text: 'Ja, bis dann.', thread: 5, reply: message.id };
  for (const width of [1440, 390]) {
    const name = 'thread-' + width, say = words.de;
    row = { id, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, unread: 0, left_unread: false, by_hand: false, mentioned: false, last: answer, members: members.map(member => ({ ...member, read: 6 })) };
    thread = [message, answer];
    await page.setViewportSize({ width, height: width < 500 ? 800 : 900 });
    await page.goto(origin + '/__start');
    await page.evaluate(async () => { localStorage.setItem('lumen-language', 'de'); await Promise.all((await indexedDB.databases()).map(kept => new Promise(done => { const gone = indexedDB.deleteDatabase(kept.name); gone.onsuccess = gone.onerror = done; }))); });
    await page.goto(origin + '/?app=chat');
    const chat = page.locator('.ch-list .ch-rows button').filter({ hasText: 'Gartenhaus' });
    await chat.click();
    await page.getByRole('button', { name: say.actions }).first().click();
    await page.locator('.ch-menu').getByRole('button', { name: say.leave, exact: true }).click();
    await page.waitForFunction(() => window.unreadSum === 1, null, { timeout: 5000 });
    posts = [];
    const title = page.locator('.ch-head h2');
    const whole = page.waitForResponse(response => response.url().includes('thread=5'));
    await page.locator('.ch-stream .ch-thread').click();
    await whole;
    await page.waitForTimeout(500);
    check(await title.innerText() === 'Faden' && !posts.some(body => body.unread === false), name + ': the thread took the mark ' + JSON.stringify(posts));
    await page.getByRole('button', { name: 'Zurück zum Chat', exact: true }).click();
    await page.locator('.ch-stream .ch-thread').waitFor({ timeout: 5000 });
    await page.waitForTimeout(500);
    check(!posts.some(body => body.unread === false), name + ': going back took the mark ' + JSON.stringify(posts));
    await page.goto(origin + '/?app=chat');
    posts = [];
    await chat.click();
    await page.waitForFunction(() => window.unreadSum === 0, null, { timeout: 8000 });
    await page.waitForTimeout(300);
    check(posts.filter(body => body.unread === false).length === 1, name + ': opening again sent ' + JSON.stringify(posts));
  }
}
