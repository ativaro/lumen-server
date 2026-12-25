async page => {
  // The chat window of the desktop (`presentation=desktop`, the session of the chat app alone) and the changes Lumen holds
  // for her yes: where the device holds `tasks` the card asks in the window and a yes, a no and „Zurücknehmen“ reach
  // `/api/acts`; where it does not, the window says that something waits and offers nothing to press. 1280 and 375. Mocked
  // API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [], sent = [];
  const anna = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic-1', admin: false,
    device_id: '50000000-0000-4000-8000-000000000001', device_kind: 'desktop', desktop_app: 'chat', capabilities: ['chat'] };
  const ben = { id: '40000000-0000-4000-8000-000000000002', name: 'Ben' };
  const chat = '60000000-0000-4000-8000-000000000001', names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const head = { id: chat, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, members: [anna, ben].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0 })) };
  const now = Date.now(), at = seq => new Date(now - (30 - seq) * 60000).toISOString();
  const messages = [{ id: '70000000-0000-4000-8000-000000000001', seq: 1, sender: ben.id, text: 'Zement ist bestellt.', note: null, about: null, created: at(1) }];
  const task = '90000000-0000-4000-8000-000000000001';
  const folder = id => ({ id, task_id: task, can_decide: true, area: 'files', title: 'Änderung von Lumen', label: 'Ordner anlegen', state: 'proposed', asked: true, error: '', created: at(20), why: [], step: { kind: 'tool', tool: 'lumen_drive_create_folder', arguments: { name: 'Ablage' } } });
  let acts = [], runs = [], barred = false;
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => { localStorage.setItem('lumen-language', 'de'); });
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [{ ...head, unread: 0, last: messages.at(-1) }], names });
    if (path === '/api/chats/' + chat && method === 'GET') return send({ ...head, admin: false, messages, marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs });
    if (path === '/api/acts' && method === 'GET') return barred ? route.fulfill({ status: 403, json: { detail: 'Dieser Bereich ist für dieses Gerät nicht freigegeben.' } }) : send(acts);
    const decision = path.match(/^\/api\/acts\/(decision|undo)$/);
    if (decision && method === 'POST') {
      const body = request.postDataJSON() ?? {};
      for (const id of body.ids) sent.push([id, decision[1], body.allow]);
      acts = acts.map(row => !body.ids.includes(row.id) ? row : decision[1] === 'undo' ? { ...row, state: 'undone', can_undo: false }
        : { ...row, can_decide: false, state: body.allow ? 'done' : 'declined', can_undo: body.allow });
      return send({});
    }
    if (path === '/api/tasks/' + task + '/tool-approvals') return send([]);
    if (path === '/api/chats/' + chat + '/read') return send({});
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream' || path === '/api/desktop/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions'].includes(path)) return send([]);
    return send({});
  });
  const wide = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const side = () => page.locator('.ch-side[aria-label=Lumen]');
  // What she answers is given the way the device gives them: by tap on a touch device, by click otherwise.
  const press = async locator => (await page.evaluate(() => navigator.maxTouchPoints > 0)) ? locator.tap() : locator.click();
  const open = async () => {
    await page.goto(origin + '/?app=chat&chat=' + chat + '&presentation=desktop');
    await page.locator('.ch-stream .ch-bubble').first().waitFor();
    await press(page.getByRole('button', { name: 'Lumen öffnen' }));
  };
  const results = {};
  for (const [label, size] of [['1280', { width: 1280, height: 860 }], ['375', { width: 375, height: 780 }]]) {
    const one = results[label] = {};
    sent.length = 0;
    await page.setViewportSize(size);
    // The device holds `tasks`: a change waits in the card; her yes, then „Zurücknehmen“.
    barred = false; acts = [folder('a1')];
    runs = [{ task, key: 'r1', message: null, created: at(21), state: 'completed', steps: 1, waiting: 1, question: 'Leg einen Ordner an.' }];
    await open();
    await page.getByRole('heading', { name: 'Soll ich das tun?' }).waitFor();
    assert((await side().innerText()).includes('Name: Ablage'), 'the card says what it would do');
    assert((await side().innerText()).includes('Ordner anlegen') && !(await side().innerText()).includes('Änderung von Lumen'), 'the card names the tool as she reads it');
    assert(await page.getByText('Wartet auf deine Erlaubnis im Browser oder am Handy').count() === 0, 'no hint where the card stands');
    one.cardOverflow = await wide();
    await press(page.getByRole('button', { name: 'Erlauben', exact: true }));
    await page.getByRole('button', { name: /^Zurücknehmen/ }).waitFor();
    assert(JSON.stringify(sent) === JSON.stringify([['a1', 'decision', true]]), 'her yes reached the step: ' + JSON.stringify(sent));
    await press(page.getByRole('button', { name: /^Zurücknehmen/ }));
    await page.waitForTimeout(250);
    assert(JSON.stringify(sent.at(-1)) === JSON.stringify(['a1', 'undo', undefined]), 'her way back reached the step: ' + JSON.stringify(sent));
    // Her no.
    sent.length = 0; acts = [folder('a2')];
    runs = [{ task, key: 'r2', message: null, created: at(22), state: 'completed', steps: 1, waiting: 1, question: 'Leg noch einen an.' }];
    await open();
    await press(page.getByRole('button', { name: 'Nicht jetzt' }));
    await page.waitForTimeout(250);
    assert(JSON.stringify(sent) === JSON.stringify([['a2', 'decision', false]]), 'her no reached the step: ' + JSON.stringify(sent));
    // The device holds no `tasks`: the window reads no steps, says that one waits, and offers nothing to press.
    sent.length = 0; barred = true;
    runs = [{ task, key: 'r3', message: null, created: at(23), state: 'completed', steps: null, waiting: 1, question: null, result: null }];
    await open();
    await page.getByText('Wartet auf deine Erlaubnis im Browser oder am Handy').waitFor();
    assert(await page.getByRole('button', { name: 'Erlauben', exact: true }).count() === 0 && sent.length === 0, 'nothing to press without the right');
    one.barredOverflow = await wide();
    assert(one.cardOverflow <= 0 && one.barredOverflow <= 0, 'no sideways scrolling: ' + JSON.stringify(one));
  }
  assert(errors.length === 0, 'page errors: ' + errors.join('; '));
  return { results, errors };
}
