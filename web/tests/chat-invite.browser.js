async (page, screenshot) => {
  // The invitation to a set meeting: a button on its bar opens a mail draft in the Inbox with the subject, the day, the
  // time with its zone and the guest link; she addresses and sends it. The same words again are the same draft. Without
  // a mail account, and in a window that has no Inbox, the same text is copied. A meeting that is running has no time
  // to name and no invitation. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [], drafts = [], saved = new Map();
  const person = (id, name) => ({ id: '40000000-0000-4000-8000-00000000000' + id, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + id, admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben');
  const chatId = '60000000-0000-4000-8000-000000000001';
  const names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const members = [anna, ben].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0 }));
  const head = { id: chatId, kind: 'group', name: 'Umzug Büro', icon: 'house', muted: false, members };
  const messages = [{ id: '70000000-0000-4000-8000-000000000001', seq: 1, sender: ben.id, text: 'Der Aufzug ist geklärt.', note: null, about: null, created: new Date(Date.now() - 600000).toISOString() }];
  const main_address = 'https://main.invalid';
  const meeting = { main_address, id: 'a0000000-0000-4000-8000-000000000001', chat: chatId, title: 'Dachsanierung', starts: '2027-01-12T17:30:00Z', created: new Date().toISOString(), by: ben.id, host: false, key: 'synthetic-guest-key', script: false, recording: false, date: null };
  const running = { ...meeting, id: 'a0000000-0000-4000-8000-000000000002', title: '', starts: null };
  const account = (n, more) => ({ id: '50000000-0000-4000-8000-00000000000' + n, title: 'Konto ' + n, address: 'konto' + n + '@test.invalid', preferences: {}, revision: 1, ...more });
  let accounts = [account(1), account(2)], refusing = false, desktop = false, broken = false, live = false, reads = 0;
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => {
    localStorage.setItem('lumen-language', 'de');
    localStorage.setItem('lumen-appearance', sessionStorage.getItem('test-theme') || 'graphite');
    window.copied = [];
    Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: async text => { window.copied.push(text); } } });
  });
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const send = json => route.fulfill({ json }), barred = () => route.fulfill({ status: 403, json: { detail: 'Dafür fehlt das Recht.' } });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: desktop ? { ...anna, desktop_app: 'chat', capabilities: ['chat'] } : anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [{ ...head, unread: 0, last: messages.at(-1) }], names });
    if (path === '/api/chats/' + chatId) return send({ ...head, admin: false, messages, marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: [] });
    if (path === '/api/meetings') return send({ on: true, hears: true, meetings: [meeting, running] });
    if (path === '/api/inbox/accounts') { reads++; return desktop ? barred() : broken ? route.fulfill({ status: 500, json: { detail: 'Gerade nicht möglich.' } }) : send(accounts); }
    if (path === '/api/inbox/preferences') return desktop ? barred() : send({ default_account: account(2).id });
    if (path === '/api/inbox/drafts' && method === 'POST') {
      const body = request.postDataJSON();
      drafts.push(body);
      if (refusing) return route.fulfill({ status: 500, json: { detail: 'Gerade nicht möglich.' } });
      saved.set(body.id, { ...body, to: [], cc: [], bcc: [], attachments: [], revision: 1, updated: new Date().toISOString() });
      return send(saved.get(body.id));
    }
    if (path.startsWith('/api/inbox/drafts/')) return send(saved.get(path.split('/').at(-1)));
    if (path.endsWith('/read')) return send({});
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    // Once `live`, each connection says that a chat changed, and the page connects again soon.
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: live ? 'retry: 500\ndata: {"kind":"chat.changed"}\n\n' : ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/acts', '/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions', '/api/calendar/overview', '/api/inbox/drafts', '/api/inbox/messages'].includes(path)) return send([]);
    return send({});
  });
  const bar = page.locator('.ch-meeting.set'), button = name => bar.getByRole('button', { name, exact: true });
  const open = async (query = '') => { await page.goto(origin + '/?' + query + 'app=chat&chat=' + chatId); await bar.waitFor(); };

  await page.setViewportSize({ width: 1440, height: 900 });
  await open();
  assert(!await page.locator('.ch-meeting:not(.set)').getByRole('button', { name: 'Per Mail einladen' }).count(), 'a running meeting names no time');
  // Refused, she hears it and stays; asked again it is the same draft.
  refusing = true;
  await button('Per Mail einladen').click();
  await page.getByRole('alert').filter({ hasText: 'Gerade nicht möglich.' }).waitFor();
  refusing = false;
  // By the keyboard.
  await button('Per Mail einladen').focus();
  await page.keyboard.press('Enter');
  await page.waitForFunction(() => location.search.includes('app=inbox'));
  assert(drafts.length === 2 && drafts[0].id === drafts[1].id, 'the same draft: ' + drafts.map(d => d.id));
  const draft = drafts[1];
  assert(Object.keys(draft).sort().join() === 'account_id,body,id,subject', 'the draft as the Inbox takes it: ' + Object.keys(draft));
  assert(draft.account_id === account(2).id, 'her default account: ' + draft.account_id);
  assert(draft.subject === 'Einladung: Dachsanierung', draft.subject);
  assert(/Wann: Dienstag, 12\. Januar 2027.*\d\d:30 (MEZ|GMT|UTC)/.test(draft.body), 'day, time and zone: ' + draft.body);
  assert(draft.body.includes(main_address + '/gast#synthetic-guest-key'), 'the guest link: ' + draft.body);
  // The Inbox opens it as a draft of hers, with the words in it.
  await page.getByRole('textbox', { name: 'Betreff', exact: true }).waitFor();
  assert(await page.getByRole('textbox', { name: 'Betreff', exact: true }).inputValue() === draft.subject, 'the draft is open');
  await screenshot('1440-graphite-draft');

  // No mail account: the same words are copied.
  accounts = [];
  await open();
  drafts.length = 0;
  await button('Einladung kopieren').click();
  await bar.getByRole('status').filter({ hasText: 'Einladung kopiert.' }).waitFor();
  assert((await page.evaluate(() => window.copied)).at(-1) === draft.body && !drafts.length, 'the same text, copied');

  // The chat window of the desktop has no Inbox: copied there too.
  accounts = [account(1)]; desktop = true;
  await open('presentation=desktop&');
  await button('Einladung kopieren').waitFor();
  desktop = false;

  // Her signature stands under the mail as under any new one of hers; a bridge account names its sender with it.
  const drafting = async more => {
    accounts = [account(2, more)];
    drafts.length = 0;
    await open();
    await button('Per Mail einladen').click();
    for (let turn = 0; turn < 60 && !drafts.length; turn++) await page.waitForTimeout(100);
    return drafts[0];
  };
  const signed = await drafting({ preferences: { signature: 'Anna Muster\nUmzüge' } });
  assert(signed.body.endsWith('/gast#synthetic-guest-key\n\nAnna Muster\nUmzüge'), 'her signature: ' + signed.body);
  assert(!('from_address' in signed), 'a sender for an account that has one address: ' + signed.from_address);
  const bridged = await drafting({ preferences: { bridge: { senders: ['anna@test.invalid', 'buero@test.invalid'], default: 'buero@test.invalid' } } });
  assert(bridged.from_address === 'buero@test.invalid', 'her sender: ' + bridged.from_address);

  // A read of the mail accounts that failed is made again with the meetings; one that worked is not.
  accounts = [account(2)];
  broken = true;
  await open();
  await button('Einladung kopieren').waitFor();
  broken = false; live = true;
  await button('Per Mail einladen').waitFor({ timeout: 15000 }).catch(() => { throw Error('the accounts are never read again'); });
  const before = reads;
  await page.waitForTimeout(2500);
  assert(reads === before, 'read again and again: ' + (reads - before));
  live = false;

  for (const [width, height] of [[1440, 900], [375, 780]]) for (const theme of ['graphite', 'atelier']) {
    await page.evaluate(theme => sessionStorage.setItem('test-theme', theme), theme);
    await page.setViewportSize({ width, height });
    await open();
    await button('Per Mail einladen').waitFor();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), 'no overflow at ' + width);
    await screenshot(`${width}-${theme}-bar`);
  }
  // The fullest bar: who invited, with a transcript, on the narrowest window.
  meeting.host = true; meeting.script = true;
  await open();
  await button('Per Mail einladen').waitFor();
  assert(await bar.getByRole('button').count() === 5 && await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), 'five buttons fit');
  await screenshot('375-atelier-bar-host');
  assert(!errors.length, 'page errors: ' + errors.join(' | '));
  return 'passed';
}
