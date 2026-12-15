async (page, live) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Synthetic loopback fixture required");
  const check = (condition, message) => { if (!condition) throw Error(message); };
  const id = n => '11111111-1111-4111-8111-' + String(n).padStart(12, '0');
  const user = { id: id(1), name: 'Mia', email: 'mia@example.test', csrf: 'test', admin: false };
  const names = { [user.id]: 'Mia', [id(2)]: 'Jan' };
  const room = { id: id(3), kind: 'group', name: 'Planung', icon: 'house',
    members: [1, 2].map(n => ({ id: id(n), since: 0, read: 0, delivered: 0 })) };
  const text = 'Jan Muster\nTermin mit jan@example.test abklären';
  const message = live?.message ?? { id: id(4), seq: 2, sender: id(2), text, note: null, about: null, created: new Date().toISOString() };
  const accounts = live?.accounts ?? [5, 6].map(n => ({ id: id(n), title: 'Konto ' + n, address: 'post' + n + '@example.test', preferences: {} }));
  const links = [], rows = new Map(), writes = [];
  let boxes = accounts;
  await page.addInitScript(() => { localStorage.setItem('lumen-language', 'de'); localStorage.setItem('lumen-appearance', 'graphite'); });
  if (live) {
    page.on('request', req => {
      if (req.method() !== 'POST') return;
      const url = new URL(req.url()), path = url.pathname;
      const kind = ({ '/api/inbox/contacts': 'contact', '/api/inbox/drafts': 'mail_draft', '/api/code-library': 'code' })[path];
      if (kind) writes.push({ kind, body: req.postDataJSON(), operation: url.searchParams.get('operation_id') });
      else if (/\/(approve|turns|made)$/.test(path)) writes.push({ kind: path });
    });
  } else await page.route('**/api/**', async route => {
    const req = route.request(), url = new URL(req.url()), path = url.pathname.slice(4);
    const send = json => route.fulfill({ json });
    if (req.resourceType() === 'eventsource') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (path === '/me') return send({ user, can_create: true });
    if (path === '/status') return send({ ready: true });
    if (path === '/health') return send({ worker: true });
    if (path === '/sync-preferences') return send({ profile: { language: 'de', appearance: 'graphite' }, enabled: false, revision: 0 });
    if (path === '/chats') return send({ chats: [{ ...room, unread: 0, last: message }], names });
    if (path === '/chats/' + room.id) return send({ ...room, messages: [message], links, names, pins: [], reactions: [], runs: [] });
    if (path === '/chats/linked') return send({ chats: [room], names,
      places: links.filter(link => link.kind === url.searchParams.get('kind') && link.id === url.searchParams.get('id'))
        .map(() => ({ how: 'made', chat: room.id, message: message.id, sender: message.sender, text, created: message.created })) });
    if (path === '/meetings') return send({ on: false, meetings: [] });
    if (path === '/inbox/accounts') return send(boxes);
    if (path === '/inbox/oauth/ready' || path === '/vault/assistant/requests') return send([]);
    if (path === '/inbox/chat' && req.method() === 'GET') return send(null);
    const kind = ({ '/inbox/contacts': 'contact', '/inbox/drafts': 'mail_draft', '/code-library': 'code' })[path];
    if (kind && req.method() === 'POST') {
      const body = req.postDataJSON(), title = body.subject || body.name || body.title;
      const row = { ...body, id: body.id || id(8), revision: 1, recipients: [], state: 'pending',
        last_task: null, archived: false, phone: '', organization: '', updated: message.created };
      rows.set(path + '/' + row.id, row);
      links.push({ id: row.id, kind, title, how: 'made', message: body.from_message });
      writes.push({ kind, body, operation: url.searchParams.get('operation_id') });
      return send(row);
    }
    if (rows.has(path)) return send(rows.get(path));
    if (['/inbox/contacts', '/inbox/labels', '/code-library', '/project-collections', '/conversations'].includes(path)) return send({ items: [], next: null });
    if (path.endsWith('/messages')) return send({ messages: [], folders: [], next: null });
    if (path.endsWith('/runtime/models')) return send({ items: [], selected: '' });
    if (path.endsWith('/runtime/open')) return route.fulfill({ status: 409, json: { detail: 'Neues Projekt' } });
    if (path.endsWith('/runtime/execution')) return send({ items: [], available: false });
    if (['/inbox/drafts', '/services', '/tasks', '/documents', '/managed-devices', '/desktop-actions', '/calendar/local',
      '/services/mcp', '/routines', '/devices', '/models', '/notifications', '/inbox/tasks', '/inbox/targets', '/calendar/accounts'].includes(path)) return send([]);
    if (req.method() === 'POST' && /\/(approve|turns|made)$/.test(path)) writes.push({ kind: path });
    return send({});
  });

  async function enter() {
    await page.goto(origin + '/?app=chat');
    await page.getByRole('button', { name: /Planung/ }).first().click();
  }
  const dialog = page.getByRole('dialog', { name: 'Daraus anlegen' });
  const choice = dialog.locator('select').first(), submit = dialog.getByRole('button', { name: 'Anlegen', exact: true });
  async function menu() {
    await page.locator('[data-message="' + message.id + '"] .ch-more').click();
    await page.getByRole('button', { name: 'Daraus anlegen', exact: true }).click();
    await choice.waitFor();
  }
  await enter();
  for (const [kind, label] of [['contact', 'Kontakt'], ['mail_draft', 'Mail-Entwurf'], ['code', 'Code-Projekt']]) {
    await menu();
    check((await choice.locator('option').allTextContents()).includes(label), 'Menü enthält ' + label);
    await choice.selectOption(kind);
    if (kind === 'mail_draft') {
      await dialog.getByLabel('Mailkonto').locator('option').filter({ hasText: 'Konto 6' }).waitFor({ state: 'attached' });
      check(await submit.isDisabled(), 'Mailkonto zuerst auswählen');
      await dialog.getByLabel('Mailkonto').selectOption(accounts[1].id);
    }
    await dialog.locator('input[name=title]').fill('Probe ' + kind);
    await submit.click();
    const chip = kind === 'code' ? 'Code & Automation' : label;
    await page.getByRole('button', { name: chip + ': Probe ' + kind }).click();
    const { body, operation } = writes.find(row => row.kind === kind);
    check(body.from_message === message.id, 'Herkunft ' + kind);
    if (kind === 'contact') check(body.note === text && body.email === 'jan@example.test', 'Kontaktdaten');
    if (kind === 'mail_draft') check(body.body === text && body.account_id === accounts[1].id && !body.recipients?.length, 'Mail-Entwurf');
    if (kind === 'code') check(body.definition.prompt === text && operation, 'Code-Projekt');
    await page.locator('.lk-in summary').filter({ hasText: 'In Chat & Meet' }).first().click();
    await page.getByRole('button', { name: /Planung.*daraus entstanden/ }).click();
    await page.waitForFunction(id => document.activeElement?.getAttribute('data-message') === id, message.id);
  }
  check(writes.map(row => row.kind).join() === 'contact,mail_draft,code', 'Genau die drei Anlegevorgänge');
  await page.setViewportSize({ width: 390, height: 844 });
  for (const count of [0, 1]) {
    if (live) await live.setAccountCount(count);
    else boxes = accounts.slice(0, count);
    await enter();
    await menu();
    await choice.selectOption('mail_draft');
    if (count === 0) {
      await dialog.getByText('Verbinde zuerst ein Mailkonto in Inbox.').waitFor();
      check(await submit.isDisabled(), 'Kein Konto');
    } else {
      const account = dialog.getByLabel('Mailkonto');
      await account.locator('option').filter({ hasText: 'Konto 5' }).waitFor({ state: 'attached' });
      check(await account.inputValue() === accounts[0].id && await submit.isEnabled(), 'Ein Konto');
    }
    check(await dialog.evaluate(e => e.getBoundingClientRect().width <= innerWidth && e.scrollWidth <= e.clientWidth + 1), 'Dialogbreite');
    await dialog.getByRole('button', { name: 'Abbrechen' }).click();
  }
  return { roundTrips: 3, accountCounts: [0, 1, 2], narrowWidth: 390 };
}
