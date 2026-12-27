async page => {
  // Who helps manage a group can be made and taken back (chat-members): "Mitverwalten" for a member, "Nicht mehr
  // mitverwalten" for another manager, neither for oneself. German, 1440 and 375 px. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const person = (id, name) => ({ id: '40000000-0000-4000-8000-00000000000' + id, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + id, admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben'), cleo = person(3, 'Cleo');
  const chat = '60000000-0000-4000-8000-000000000001', names = { [anna.id]: 'Anna', [ben.id]: 'Ben', [cleo.id]: 'Cleo' };
  const admins = new Set([anna.id, ben.id]), asked = [], errors = [];
  const head = () => ({ id: chat, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, members: [anna, ben, cleo].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0, admin: admins.has(row.id) })) });
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  await page.route('**/api/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname, method = request.method();
    const send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [{ ...head(), unread: 0, last: null }], names });
    if (path === '/api/chats/' + chat && method === 'GET') return send({ ...head(), admin: true, messages: [], marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: [] });
    const role = path.match(/\/members\/([0-9a-f-]{36})\/admin$/);
    if (role) {
      asked.push(method + ' ' + names[role[1]]);
      if (method === 'DELETE') admins.delete(role[1]); else admins.add(role[1]);
      return send({ id: chat });
    }
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (path.startsWith('/api/chats/')) return send([]);
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions', '/api/acts', '/api/calendar/overview'].includes(path)) return send([]);
    return send({});
  });
  const main = page.locator('#main-content');
  for (const [label, size] of [['1440', { width: 1440, height: 900 }], ['375', { width: 375, height: 780 }]]) {
    admins.clear(); admins.add(anna.id); admins.add(ben.id); asked.length = 0;
    await page.setViewportSize(size);
    await page.goto(origin + '/?app=chat');
    await main.getByRole('button', { name: /Gartenhaus/ }).first().click();
    await main.getByRole('button', { name: 'Gruppeninfo öffnen: Gartenhaus' }).click();
    const rows = page.locator('.ch-members').first();
    const stop = rows.getByRole('button', { name: 'Ben nicht mehr verwalten lassen', exact: true });
    await stop.waitFor({ timeout: 8000 });
    assert(await rows.getByRole('button', { name: 'Cleo verwalten lassen', exact: true }).count() === 1, label + ': Cleo can be made a manager');
    assert(await rows.getByRole('button', { name: /^Anna/ }).count() === 0, label + ': nothing for oneself');
    await stop.scrollIntoViewIfNeeded();
    const cut = await rows.evaluate(list => Math.max(list.scrollWidth - list.clientWidth, document.documentElement.scrollWidth - innerWidth));
    assert(cut <= 1, label + ': the buttons fit, ' + cut + ' px too wide');
    await page.screenshot({ path: 'output/playwright/chat-members-' + label + '.png' });
    await stop.click();
    await rows.getByRole('button', { name: 'Ben verwalten lassen', exact: true }).waitFor({ timeout: 8000 });
    assert(asked.join() === 'DELETE Ben', label + ': ' + asked);
  }
  assert(!errors.length, 'page errors: ' + errors);
  return 'ok';
}
