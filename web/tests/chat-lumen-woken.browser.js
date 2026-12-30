async (page, screenshot) => {
  // Her window of Lumen beside a chat ("Nur ich"): she allows what Lumen held there, and without reloading the answer that tells
  // how it went stands below the one that said "waits", as the automatic continuation, without the text Lumen wrote itself;
  // what she allowed can still be taken back there, and her next question goes on from the continuation (`wake::allowed`,
  // `chat::ask`). A change to a note that waits for her yes stands there too, in her Lumen column and in the box under her
  // question, with the card of the conversation: she allows it once and reads there what came of it, without a second clock;
  // a device that may not read changes hears only that something waits. Mocked API; no model is reached; 1280 and 375 px,
  // the change at 1440 and 390 px.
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
  let provider = false, writing;
  const shown = [];
  // `change`: what became of the change each run proposed. A device that may not read them is told no number (`blind`).
  let change = null, blind = false, read = 0, unlisted = 0;
  const made = (n, message, question) => ({ task: '90000000-0000-4000-8000-00000000001' + n, key: 'k1' + n, message, created, state: 'completed', question, result: 'Ich habe eine Änderung an der Liste vorbereitet.',
    steps: blind ? null : 0, waiting: Object.values(change)[n - 1] === 'pending' ? 1 : 0, proposals: blind ? null : 1, woken: false, about: null, cards: [], sent: true });
  const proposal = task => ({ id: 'a' + task.slice(1), task_id: task, document_id: '80000000-0000-4000-8000-000000000001', operation: 'remember', title: 'Einkauf', body: '- Milch\n- Eier',
    before: { kind: 'note', title: 'Einkauf', body: '- Milch', revision: 1 }, created, state: change[task], expired: false, applied_automatically: false });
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
    if (path === '/api/chats/' + chat && method === 'GET') return send({ ...room, admin: false, messages: [say], marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: writing ? [writing] : change ? [made(1, say.id, null), made(2, null, 'Und Salz dazu.')] : provider ? [waiting()] : allowed ? [first(), next] : [first()] });
    const listed = /^\/api\/tasks\/([^/]+)\/proposals$/.exec(path);
    if (listed && change) {
      read++;
      return unlisted === 403 ? route.fulfill({ status: 403, json: { detail: 'Dieser Zugriff ist für diese Sitzung nicht freigegeben.' } }) : send(unlisted ? [] : [proposal(listed[1])]);
    }
    const allow = /^\/api\/proposals\/([^/]+)\/approve$/.exec(path);
    if (allow && method === 'POST') { change['9' + allow[1].slice(1)] = 'applied'; return send({}); }
    if (path === '/api/acts') return send([allowed ? { ...step, state: 'done', can_decide: false, can_undo: true } : step]);
    if (path === '/api/acts/decision' && method === 'POST') { decided.push(request.postDataJSON()); allowed = true; return send({ ...step, state: 'done', can_decide: false, can_undo: true }); }
    if (path.endsWith('/lumen') && method === 'POST') { asked.push(request.postDataJSON()); return send({ task: '90000000-0000-4000-8000-000000000003' }); }
    if (path.endsWith('/read') && method === 'POST') {
      const { shown: answer } = request.postDataJSON();
      if (answer) shown.push(answer);
      return send({ id: chat });
    }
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
  await column.getByText('Wartet auf das Modell').waitFor({ timeout: 5000 }).catch(() => assert(false, 'The column says it works while it waits for the provider'));
  assert(await column.getByText('Lumen arbeitet …').count() === 0, 'Both is said');
  await card.getByRole('button', { name: 'Erlauben', exact: true }).click({ timeout: 5000 }).catch(() => assert(false, 'No yes in the column while the run waits for the provider'));
  for (let i = 0; i < 50 && !decided.length; i++) await page.waitForTimeout(100);
  assert(decided.length === 1 && decided[0].allow === true, 'Her yes: ' + JSON.stringify(decided));
  if (process.env.BILDER) await page.screenshot({ path: process.env.BILDER + '/chat-lumen-wartet.png' });
  for (const width of [1440, 390]) {
    provider = false; blind = false; read = 0;
    change = { '90000000-0000-4000-8000-000000000011': 'pending', '90000000-0000-4000-8000-000000000012': 'pending' };
    await page.setViewportSize({ width, height: width < 500 ? 780 : 900 });
    await page.goto(origin + '/?app=chat&chat=' + chat);
    // The box under her question, then her Lumen column: one card each.
    for (const place of ['.ch-lumen', '.ch-side[aria-label=Lumen]']) {
      if (place !== '.ch-lumen') await page.getByRole('button', { name: 'Lumen öffnen' }).click();
      const here = page.locator(place), yes = here.getByRole('button', { name: 'Einmal erlauben' });
      await here.getByText('Notiz überarbeiten').waitFor({ timeout: 10000 });
      assert(await yes.count() === 1 && await here.getByText('Wartet auf deine Erlaubnis', { exact: true }).count() === 1, 'No card in ' + place);
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'The card makes the page wider at ' + width);
      await yes.scrollIntoViewIfNeeded();
      if (process.env.BILDER) await page.screenshot({ path: process.env.BILDER + '/' + (process.env.THEME || 'glass') + '-karte-' + (place === '.ch-lumen' ? 'kasten-' : 'spalte-') + width + '.png' });
      // By keyboard, as on the card of the conversation.
      await yes.focus();
      await page.keyboard.press('Enter');
      await here.getByText('Übernommen', { exact: true }).waitFor({ timeout: 10000 });
      assert(await yes.count() === 0 && await here.getByRole('button', { name: 'Änderung zurücknehmen' }).count() === 1, 'Not what came of it with its way back in ' + place);
      assert(await here.getByRole('button', { name: 'Gespräch öffnen' }).or(here.getByRole('link', { name: 'Gespräch öffnen' })).count() === 1, 'The way to the conversation is gone in ' + place);
    }
    // No clock of its own: the card reads when the chat does.
    const before = read;
    await page.waitForTimeout(5000);
    assert(read === before && read <= 8, 'The cards poll: ' + before + ' -> ' + read);
    // A device that may not read changes: that something waits, and no card. (The copy of the chat kept on the device may
    // still show for a moment what this session saw before, so the reads are counted from the fresh state on.)
    blind = true;
    change = { '90000000-0000-4000-8000-000000000011': 'pending', '90000000-0000-4000-8000-000000000012': 'pending' };
    await page.goto(origin + '/?app=chat&chat=' + chat);
    const box = page.locator('.ch-lumen');
    await box.getByText('Wartet auf deine Erlaubnis im Browser oder am Handy').waitFor({ timeout: 10000 });
    read = 0;
    await page.waitForTimeout(1000);
    assert(await box.getByRole('button', { name: 'Einmal erlauben' }).count() === 0 && read === 0, 'A card where none can be read');
    // A device that may read the conversations but not what the change is about: it is counted and listed to nobody here,
    // or the window may not ask at all. Either way the box says that it waits, and shows no error.
    for (const refused of [false, true]) {
      blind = false; unlisted = refused ? 403 : 200;
      await page.goto(origin + '/?app=chat&chat=' + chat);
      await box.getByText('Wartet auf deine Erlaubnis im Browser oder am Handy').waitFor({ timeout: 10000 });
      assert(await box.getByRole('button', { name: 'Einmal erlauben' }).count() === 0 && await box.getByRole('alert').count() === 0, 'Not only that it waits: ' + unlisted);
    }
    unlisted = 0;
    change = null;
  }
  // The same words come through a normal chat refresh. The last update can change just the state.
  await page.addInitScript(() => {
    localStorage.setItem('lumen-appearance', sessionStorage.getItem('test-theme') || 'glass');
    const Real = window.EventSource;
    window.EventSource = function (url, options) {
      if (!String(url).startsWith('/api/events/stream')) return new Real(url, options);
      return window.eventsOfChat = Object.assign(new EventTarget(), { close() {} });
    };
  });
  const box = page.locator('.ch-lumen'), words = box.locator('.answer');
  for (const width of [1440, 390]) for (const en of [false, true]) {
    await page.setViewportSize({ width, height: width === 390 ? 844 : 900 });
    await page.evaluate(en => {
      sessionStorage.setItem('test-language', en ? 'en' : 'de');
      sessionStorage.setItem('test-theme', en ? 'atelier' : 'glass');
    }, en);
    const half = en ? 'The train leaves' : 'Der Zug fährt', full = half + (en ? ' tomorrow.' : ' morgen.');
    const take = box.getByRole('button', { name: en ? 'Apply' : 'Übernehmen', exact: true });
    const start = async () => {
      writing = { ...first(), message: say.id, question: null, waiting: 0, steps: 0, state: 'running', result: half };
      await page.goto(origin + '/?app=chat&chat=' + chat);
      await words.getByText(half, { exact: true }).waitFor({ timeout: 7000 });
    };
    const refresh = async patch => {
      Object.assign(writing, patch);
      await page.evaluate(id => window.eventsOfChat.onmessage({ data: JSON.stringify({ kind: 'task.changed', payload: { id } }) }), writing.task);
    };
    shown.length = 0;
    await start();
    assert(!await take.count(), 'An unfinished answer can be taken over');
    const live = box.locator('[aria-live="polite"][aria-atomic="true"]');
    assert(await box.locator('[aria-live="off"] .answer').count() === 1 && await live.count() === 1 && !await live.innerText(), 'The screen reader gets each new word');
    await refresh({ result: full });
    await words.getByText(full, { exact: true }).waitFor({ timeout: 5000 });
    assert(!await take.count() && !shown.some(row => row.state === 'running'), 'Still writing, but already finished or seen');
    await refresh({ state: 'completed' });
    await take.waitFor({ timeout: 5000 });
    assert(await live.locator('.answer').count() === 1 && await words.innerText() === full, 'Missing single final announcement');
    for (const [state, label] of [['cancelled', en ? 'Cancelled' : 'Abgebrochen'], ['failed', en ? 'Failed' : 'Fehlgeschlagen'], ['interrupted', en ? 'Interrupted' : 'Unterbrochen']]) {
      await start();
      await refresh({ state });
      await box.getByRole('status').filter({ hasText: label }).waitFor({ timeout: 5000 });
      assert((await box.innerText()).trim().split(/\s*\n\s*/).join(' ').includes(half + ' ' + label) && !await take.count(), 'Missing state below the partial answer: ' + state);
      if (state === 'cancelled' && screenshot) await screenshot((en ? 'en' : 'de') + '-' + width);
    }
  }
  assert(!errors.length, 'Page errors: ' + errors.join('; '));
  return { passed: true, results };
}
