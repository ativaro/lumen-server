async (page, screenshot) => {
  // What a run that failed or was interrupted still holds for her yes stays where she reads: in the chat beside the
  // repeat that replaced it, and on the conversation page at the turn that goes on from it. Mocked API; 1280 and 390 px.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [];
  const anna = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic', admin: false, capabilities: [] };
  const chat = '60000000-0000-4000-8000-000000000002', names = { [anna.id]: 'Anna' };
  const room = { id: chat, kind: 'group', name: 'Kantine', icon: 'house', muted: false, unread: 0, members: [{ id: anna.id, since: 0, read: 0, delivered: 0 }] };
  const created = new Date(Date.now() - 600000).toISOString();
  const id = n => '90000000-0000-4000-8000-00000000000' + n;
  const run = (n, state, more = {}) => ({ task: id(n), key: 'k' + n, message: null, created, state, question: 'Frage ' + n, error: null, result: null, steps: 0, waiting: 0, woken: false, about: null, cards: [], revision: null, retried: false, ...more });
  const step = (task, state, title, more = {}) => ({ id: 'a' + task + title, task_id: id(task), title, why: [], step: { kind: 'tool', tool: 'lumen_notes_create', arguments: { title: 'Zettel', body: 'Text' }, back: 'notes_trash' }, names: {}, state, error: '', can_decide: state === 'proposed', can_undo: false, ...more });
  let steps, answered, held, asks = [];
  const ask = { id: 'card-1', title: 'Nachricht an „Kantine“ senden?', body: 'Komme um acht.', together: true };
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  const task = { id: id(9), conversation_id: id(1), title: 'Sag Bescheid', prompt: 'Mach weiter.', kind: 'assistant', can_write: true, actor_id: anna.id, state: 'completed', result: 'Gern.', created, revision: 1, attachments: [] };
  let turn = task, before = 'failed';
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [room], names });
    if (path === '/api/chats/' + chat && method === 'GET') return send({ ...room, admin: false, messages: [], marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: [
      run(1, 'failed', { error: 'Der Auftrag ist gescheitert.', revision: 3, retried: true, steps: 1, waiting: steps[0].state === 'proposed' ? 1 : 0 }),
      run(2, 'interrupted', { error: 'Ausführung unterbrochen.', retried: true, cards: answered ? [] : [{ id: ask.id, title: ask.title, state: 'proposed', created }] }),
      run(3, 'completed', { result: 'Neu.', steps: 2 }),
    ] });
    if (path.endsWith('/read') && method === 'POST') return send({ id: chat });
    if (path === '/api/acts') return send(steps.filter(row => (url.searchParams.get('tasks') ?? '').split(',').includes(row.task_id)));
    if (path === '/api/acts/decision' && method === 'POST') { held = request.postDataJSON(); steps = steps.map(row => held.ids.includes(row.id) ? { ...row, state: 'done', can_decide: false } : row); return send([]); }
    if (path === '/api/tasks/' + id(2) + '/tool-approvals') return send(answered ? [] : [{ ...ask, together: true }]);
    if (path === '/api/tasks/' + turn.id + '/tool-approvals') return send(asks);
    if (path.endsWith('/approvals/tool/card-1') && method === 'POST') { answered = request.postDataJSON(); return send({ state: 'queued' }); }
    if (path === '/api/tasks') return send([turn]);
    if (path === '/api/tasks/' + turn.id) return send({ ...turn, asks_before: [{ id: id(1), state: before }] });
    if (path === '/api/conversations') return send({ items: [turn], next: null });
    if (path === '/api/conversations/' + turn.conversation_id) return send(turn);
    if (path === '/api/tasks/' + turn.id + '/history') return send(turn.parent_id ? [{ id: turn.parent_id, state: 'failed', prompt: 'Leg den Zettel an.', result: '' }] : []);
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/notifications') return send({ items: [], next: null, unread: 0 });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'graphite' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream' || path === '/api/mobile/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/calendar/overview', '/api/services', '/api/services/mcp', '/api/documents', '/api/files', '/api/managed-devices', '/api/desktop-actions'].includes(path)
      || ['/tools', '/proposals', '/tool-approvals'].some(end => path.endsWith(end))) return send([]);
    return send({ items: [], sources: [], changes: [] });
  });
  const shot = async name => { if (screenshot) await screenshot(name); };
  const failures = [];
  const check = async (name, what) => { try { await what(); } catch (e) { failures.push(name + ': ' + e.message.split('\n')[0]); } };
  for (const width of [1280, 390]) {
    await page.setViewportSize({ width, height: width < 500 ? 780 : 900 });
    steps = [step(1, 'proposed', 'Notiz anlegen'), step(3, 'undo_failed', 'Mail markieren', { error: 'Das Postfach hat nicht eindeutig geantwortet.' }), step(3, 'uncertain', 'Mail ablegen')];
    answered = held = undefined;

    await check(width + ' chat', async () => {
      await page.goto(origin + '/?app=chat&chat=' + chat);
      await page.getByRole('button', { name: 'Lumen öffnen' }).click();
      const side = page.locator('.ch-side[aria-label=Lumen]');
      await side.getByText('Frage 3').waitFor({ timeout: 10000 });
      await side.getByText('Soll ich das tun?').waitFor({ timeout: 4000 });
      await side.getByText(ask.title).waitFor({ timeout: 4000 });
      assert(await side.getByRole('button', { name: 'Erneut versuchen' }).count() === 0, 'a replaced run offers to repeat it');
      assert(await side.getByText('Diesen Schritt erlaubst du in Lumen im Browser.').count() === 0, 'the sentence for another screen');
      await shot(width + '-chat-before');
      await side.locator('article', { hasText: ask.title }).getByRole('button', { name: 'Erlauben' }).click();
      await side.getByRole('status').filter({ hasText: 'Erlaubt.' }).waitFor({ timeout: 4000 });
      assert(await side.getByText('Der Auftrag geht weiter', { exact: false }).count() === 0, 'an ended run goes on');
      await side.locator('article', { hasText: 'Notiz anlegen' }).getByRole('button', { name: 'Erlauben' }).click();
      await side.getByText('Erledigt: Notiz anlegen', { exact: false }).waitFor({ timeout: 4000 });
      assert(answered?.allow === true && held?.allow === true, 'sent ' + JSON.stringify([answered, held]));
      await shot(width + '-chat-after');
    });
    await check(width + ' unclear steps', async () => {
      const side = page.locator('.ch-side[aria-label=Lumen]');
      await side.getByText('Unsicher, ob es geklappt hat', { exact: false }).first().waitFor({ timeout: 4000 });
      await side.getByText('Das Postfach hat nicht eindeutig geantwortet.', { exact: false }).waitFor({ timeout: 4000 });
    });

    // A run that simply ended its answer holds its step too; the apps on the computer and the phone show this page.
    for (const [name, more, state = 'failed', shown = ''] of [['repeat', { rerun_of: id(1) }], ['follow-up', { parent_id: id(1) }], ['follow-up in the app', { parent_id: id(1) }, 'completed', '&presentation=mobile']]) await check(width + ' conversation after ' + name, async () => {
      steps = [step(1, 'proposed', 'Notiz anlegen')]; held = undefined; turn = { ...task, ...more }; before = state;
      await page.goto(origin + '/?app=conversations&task=' + turn.id + shown);
      await page.getByText('Gern.').first().waitFor({ timeout: 10000 });
      await page.getByText('Soll ich das tun?').waitFor({ timeout: 4000 });
      await page.getByText('Aus einem früheren Lauf').waitFor({ timeout: 4000 });
      await shot(width + '-' + name.replace(/ /g, '-') + '-before');
      await page.getByRole('button', { name: 'Erlauben', exact: true }).click();
      await page.getByText('Erledigt: Notiz anlegen', { exact: false }).waitFor({ timeout: 4000 });
      assert(held?.allow === true, 'nothing sent');
      assert(await page.getByText('Diesen Schritt erlaubst du in Lumen im Browser.').count() === 0, 'the sentence for another screen under a card she can answer');
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'wider than the window');
      await shot(width + '-' + name.replace(/ /g, '-') + '-after');
    });

    // A run can go from waiting straight to failed while she looks: what it asked holds no longer.
    await check(width + ' waiting, then failed', async () => {
      steps = []; asks = [ask]; before = 'completed'; turn = { ...task, state: 'waiting_approval', result: null };
      await page.goto(origin + '/?app=conversations&task=' + turn.id);
      await page.getByText(ask.title).waitFor({ timeout: 10000 });
      asks = []; turn = { ...turn, state: 'failed', error: 'Die Projektbindung konnte nicht erneut bestätigt werden.', revision: 2 };
      await page.getByText(turn.error).first().waitFor({ timeout: 20000 });
      await page.getByText(ask.title).waitFor({ state: 'detached', timeout: 4000 });
      await shot(width + '-waiting-then-failed');
    });
  }
  if (errors.length) failures.push('Page errors: ' + errors.join('; '));
  assert(!failures.length, failures.join(' || '));
  return { passed: true, mocked: true, widths: [1280, 390] };
}
