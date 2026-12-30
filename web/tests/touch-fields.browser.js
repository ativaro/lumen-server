async page => {
  // Where a finger types, no field has letters below 16 px: Safari on an iPhone zooms the page into such a field as soon as
  // it gets the cursor. The titles that are bigger keep their size, and nothing runs out to the side. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  const assert = (ok, text) => { if (!ok) throw Error(text); };
  const context = await page.context().browser().newContext({ viewport: { width: 390, height: 844 }, hasTouch: true, serviceWorkers: 'block' });
  const p = await context.newPage(), errors = [], small = [], seen = {};
  // A part still loading when the next step opens a new page is cut off, which Firefox and Safari call an error.
  p.on('pageerror', error => { if (!/error loading dynamically imported module|Importing a module script failed/.test(error.message)) errors.push(error.message); });
  p.setDefaultTimeout(15000);
  const anna = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 's', admin: false };
  const chat = '60000000-0000-4000-8000-000000000002', created = new Date().toISOString();
  const room = { id: chat, kind: 'group', name: 'Kantine', icon: 'house', muted: false, unread: 0, members: [{ id: anna.id, since: 0, read: 0, delivered: 0 }], last: null };
  const notes = [];
  // What Lumen may do by itself („Lumen bleibt dran“): at first no connection with tools, as on a new installation.
  const levels = { levels: ['mail', 'calendar', 'tasks', 'notes', 'files', 'household'].map(area => ({ area, level: 'confirm', highest: 'confirm' })), house_service: null, houses: [], autonomous: false, revision: 1 };
  let signedIn = false;
  await p.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  await p.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname.slice(4), send = json => route.fulfill({ json });
    if (path === '/status') return send({ ready: true });
    if (!signedIn) return route.fulfill({ status: 401, json: { detail: 'Anmeldung erforderlich.' } });
    if (path === '/me') return send({ user: anna, can_create: true });
    if (path === '/chats') return send({ chats: [room], names: { [anna.id]: 'Anna' } });
    if (path === '/chats/' + chat) return send({ ...room, admin: false, messages: [], marks: [], reactions: [], links: [], names: { [anna.id]: 'Anna' }, pins: [], older: false, more: false, runs: [] });
    if (path === '/health') return send({ worker: true });
    if (path === '/acts/levels') return send(levels);
    if (path === '/notifications/feed' || path === '/notifications') return send({ items: [], next: null, unread: 0 });
    if (path === '/notifications/count') return send({ unread: 0 });
    if (path === '/notifications/delivery') return send({ quiet_from: 22, quiet_until: 7, timezone: 'Europe/Zurich' });
    if (path === '/notifications/preferences') return send({ revision: 1, proactive_push: false });
    if (path === '/meetings') return send({ on: false, meetings: [] });
    if (path === '/sync-preferences') return send({ profile: { language: 'de', appearance: 'graphite' }, enabled: false, revision: 0 });
    if (path === '/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/code-library', '/conversations', '/project-collections'].includes(path)) return send({ items: [], next: null });
    if (path === '/note-drafts/tags') return send({ tags: [], body: '' });
    if (path === '/documents') {
      if (route.request().method() === 'POST') notes.push({ id: '50000000-0000-4000-8000-000000000001', can_write: true, title: 'Neue Notiz', body: '', revision: 1, confirmed: true, kind: 'note', collection: '', ai_allowed: true, ai_override: null, updated: created, tags: [], checklist: { done: 0, total: 0, open: [] } });
      return send(route.request().method() === 'POST' ? notes[0] : notes);
    }
    return send([]);
  });
  // Every field a person types into or chooses in that shows right now, with its letters.
  const fields = () => p.evaluate(() => [...document.querySelectorAll('input:not([type=checkbox]):not([type=radio]):not([type=range]):not([type=file]):not([type=hidden]), textarea, select, [contenteditable=true]')]
    .filter(field => field.checkVisibility())
    .map(field => ({ name: field.getAttribute('aria-label') || field.getAttribute('placeholder') || field.name || field.className, size: parseFloat(getComputedStyle(field).fontSize) })));
  async function look(where, field) {
    await p.locator(field).first().waitFor();
    seen[where] = await fields();
    assert(seen[where].length, 'No field seen: ' + where);
    small.push(...seen[where].filter(row => row.size < 16).map(row => `${where}: ${row.name} ${row.size}`));
    // The words a choice shows are not cut off by its field (the narrow one in the header has the least room).
    const cut = await p.evaluate(() => [...document.querySelectorAll('.nav-tools select, .auth-form select')].filter(select => select.checkVisibility()).map(select => {
      const style = getComputedStyle(select), draw = document.createElement('canvas').getContext('2d');
      draw.font = `${style.fontSize} ${style.fontFamily}`;
      return { words: select.selectedOptions[0].textContent, over: Math.ceil(draw.measureText(select.selectedOptions[0].textContent).width - (select.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight))) };
    }).filter(row => row.over > 0));
    assert(!cut.length, `${where}: cut off in its field: ${JSON.stringify(cut)}`);
    const over = await p.evaluate(() => document.documentElement.scrollWidth - innerWidth);
    assert(over <= 0, `${where} runs out to the side by ${over} px`);
  }
  await p.goto(origin + '/');
  assert(await p.evaluate(() => matchMedia('(pointer: coarse)').matches), 'The browser does not take this for a finger');
  await look('sign-in', '.auth-form input[name=email]');
  signedIn = true;
  await p.goto(origin + '/?app=conversations');
  await look('conversations', '.composer textarea');
  await p.goto(origin + '/?app=chat&chat=' + chat);
  await look('chat', '.ch-composer textarea');
  await p.goto(origin + '/?app=files');
  await look('files', '.lf-search input');
  await p.goto(origin + '/?app=note');
  await p.getByRole('button', { name: 'Neue Notiz' }).first().click();
  await look('note', '.title-input');
  const title = await p.locator('.title-input').evaluate(field => parseFloat(getComputedStyle(field).fontSize));
  assert(title > 20, 'The title of a note lost its size: ' + title);
  // The narrowest phone: the choice of a connection stands beside its word only where both fit, with a long name too.
  await p.setViewportSize({ width: 360, height: 780 });
  for (const where of ['follow-up without a connection', 'follow-up with a long connection name']) {
    await p.goto(origin + '/?app=home');
    await p.getByRole('button', { name: 'Lumen bleibt dran' }).click();
    await look(where, '.watch-house select');
    levels.houses = [{ id: '70000000-0000-4000-8000-000000000003', title: 'Haussteuerung im Keller, in der Werkstatt und im Gartenhaus' }];
    levels.house_service = levels.houses[0].id;
  }
  await context.close();
  assert(!small.length, 'Safari would zoom into: ' + small.join('; '));
  assert(!errors.length, 'Page errors: ' + errors.join('; '));
  return { passed: true, fields: Object.fromEntries(Object.entries(seen).map(([where, rows]) => [where, rows.length])) };
}
