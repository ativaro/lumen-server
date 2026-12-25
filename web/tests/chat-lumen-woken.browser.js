async page => {
  // Her window of Lumen beside a chat ("Nur ich"): she allows what Lumen held there, and without reloading the answer that tells
  // how it went stands below the one that said "waits", as the automatic continuation, without the text Lumen wrote itself;
  // what she allowed can still be taken back there, and her next question goes on from the continuation (`wake::allowed`,
  // `chat::ask`). Mocked API; no model is reached; 1280 and 375 px.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [], asked = [], decided = [];
  let allowed = false;
  const anna = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic-1', admin: false };
  const ben = { id: '40000000-0000-4000-8000-000000000002', name: 'Ben', email: 'ben@test.invalid', csrf: 'synthetic-2', admin: false };
  const chat = '60000000-0000-4000-8000-000000000002';
  const names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const waits = 'Der Ordner „Chatordner“ wartet auf deine Freigabe. Noch wurde nichts angelegt.';
  const told = 'Der Ordner „Chatordner“ ist angelegt; du findest ihn in Drive.';
  const member = row => ({ id: row.id, since: 0, read: 0, delivered: 0 });
  const created = new Date(Date.now() - 600000).toISOString(), after = new Date(Date.now() - 540000).toISOString();
  const say = { id: '70000000-0000-4000-8000-000000000001', seq: 1, sender: ben.id, text: 'Bitte leg alles ab.', note: null, about: null, created };
  const room = { id: chat, kind: 'group', name: 'Kantine', icon: 'house', muted: false, unread: 0, members: [anna, ben].map(member), last: say };
  let provider = false;
  const first = () => ({ task: '90000000-0000-4000-8000-000000000001', key: 'k1', message: null, created, state: 'completed', question: 'Lies den Chat und leg einen Ordner an.', result: waits, steps: 1, waiting: allowed ? 0 : 1, woken: false, about: null, cards: [] });
  // The same run while it waits for the model provider: her yes is taken already, and the column says what it waits for.
  const waiting = () => ({ ...first(), state: 'queued', result: null, engine_trace: { provider: { state: 'waiting' } } });
  const step = { id: '51000000-0000-4000-8000-000000000001', task_id: '90000000-0000-4000-8000-000000000001', state: 'proposed', can_decide: true, can_undo: false, title: 'Änderung von Lumen', why: [], error: '', names: {}, step: { kind: 'tool', tool: 'lumen_drive_create_folder', arguments: { name: 'Chatordner' } } };
  // What the server lists of the turn that follows her yes: no question (the text Lumen wrote itself is not hers), `woken`.
  const next = { task: '90000000-0000-4000-8000-000000000002', key: 'k2', message: null, created: after, state: 'completed', question: null, result: told, steps: 0, waiting: 0, woken: true, about: null, cards: [] };
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(theme => { try { localStorage.setItem('lumen-language', sessionStorage.getItem('test-language') || 'de'); if (theme) localStorage.setItem('lumen-appearance', theme); } catch {} }, process.env.THEME || '');
  await page.route('**/api/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname, method = request.method();
    const send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [room], names });
    if (path === '/api/chats/' + chat && method === 'GET') return send({ ...room, admin: false, messages: [say], marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: provider ? [waiting()] : allowed ? [first(), next] : [first()] });
    if (path === '/api/acts') return send([allowed ? { ...step, state: 'done', can_decide: false, can_undo: true } : step]);
    if (path === '/api/acts/decision' && method === 'POST') { decided.push(request.postDataJSON()); allowed = true; return send({ ...step, state: 'done', can_decide: false, can_undo: true }); }
    if (path.endsWith('/lumen') && method === 'POST') { asked.push(request.postDataJSON()); return send({ task: '90000000-0000-4000-8000-000000000003' }); }
    if (path.endsWith('/read') && method === 'POST') return send({ id: chat });
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (path === '/api/calendar/overview') return send([]);
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions'].includes(path)) return send([]);
    return send({});
  });
  const results = {};
  for (const width of (process.env.WIDTHS || '1280,375').split(',').map(Number)) {
    const height = width < 500 ? 780 : 900;
    await page.setViewportSize({ width, height });
    asked.length = 0; decided.length = 0; allowed = false;
    await page.goto(origin + '/?app=chat&chat=' + chat);
    await page.getByRole('button', { name: 'Lumen öffnen' }).click();
    const side = page.locator('.ch-side[aria-label=Lumen]');
    // Before her yes: the answer says "waits", the card asks, nothing continues.
    await side.getByText(waits).waitFor({ timeout: 10000 });
    assert(await side.getByText(told).count() === 0 && await side.getByText('Automatisch fortgesetzt', { exact: true }).count() === 0, 'The continuation is there before her yes');
    await side.locator('.approval-card').getByRole('button', { name: 'Erlauben', exact: true }).click();
    // Without a reload the continuation follows.
    await side.getByText(told).waitFor({ timeout: 10000 });
    assert(decided.length === 1 && decided[0].allow === true && decided[0].ids.join() === step.id, 'One yes for the step: ' + JSON.stringify(decided));
    const text = await side.innerText();
    assert(text.indexOf(waits) >= 0 && text.indexOf(waits) < text.indexOf(told), 'The answer is not below the one that said it waits: ' + text);
    // The turn is marked as the automatic continuation it is, once, and carries no question of hers.
    assert(await side.getByText('Automatisch fortgesetzt', { exact: true }).count() === 1, 'The continuation is not marked: ' + text);
    assert(await side.locator('.ch-asked').count() === 1, 'Only her own question is shown as hers: ' + await side.locator('.ch-asked').count());
    // What she allowed can be taken back where she allowed it.
    assert(await side.locator('.task-done').getByRole('button', { name: 'Zurücknehmen' }).count() === 1, 'The way back is gone from the window: ' + text);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'The page is wider than the window at ' + width);
    // Her next question goes on from the answer she reads last.
    await side.getByRole('textbox', { name: 'Nachricht an Lumen' }).fill('Danke dir');
    await side.getByRole('button', { name: 'An Lumen senden' }).click();
    for (let i = 0; i < 50 && !asked.length; i++) await page.waitForTimeout(100);
    assert(asked.length === 1 && asked[0].after === next.task, 'Her next question does not follow the continuation: ' + JSON.stringify(asked));
    results[width] = text.length;
    if (process.env.BILDER) await page.screenshot({ path: process.env.BILDER + '/' + (process.env.THEME || 'glass') + '-chat-lumen-woken-' + width + '.png' });
  }
  provider = true; allowed = false; decided.length = 0;
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto(origin + '/?app=chat&chat=' + chat);
  await page.getByRole('button', { name: 'Lumen öffnen' }).click();
  const column = page.locator('.ch-side[aria-label=Lumen]'), card = column.locator('.approval-card');
  await card.waitFor();
  await column.getByText('Wartet auf den Anbieter').waitFor({ timeout: 5000 }).catch(() => assert(false, 'The column says it works while it waits for the provider'));
  assert(await column.getByText('Lumen arbeitet …').count() === 0, 'Both is said');
  await card.getByRole('button', { name: 'Erlauben', exact: true }).click({ timeout: 5000 }).catch(() => assert(false, 'No yes in the column while the run waits for the provider'));
  for (let i = 0; i < 50 && !decided.length; i++) await page.waitForTimeout(100);
  assert(decided.length === 1 && decided[0].allow === true, 'Her yes: ' + JSON.stringify(decided));
  if (process.env.BILDER) await page.screenshot({ path: process.env.BILDER + '/chat-lumen-wartet.png' });
  assert(!errors.length, 'Page errors: ' + errors.join('; '));
  return { passed: true, results };
}
