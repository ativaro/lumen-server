// A phone's task list carries only a few fields of each run. Whatever shows one run reads the run itself: from the
// tapped row, through „Zum Gespräch“ and the live refresh, to the command cards and the decision.
async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const assert = (ok, reason) => { if (!ok) throw Error(reason); };
  const uid = n => '40000000-0000-4000-8000-' + String(n).padStart(12, '0');
  const user = '30000000-0000-4000-8000-000000000001';
  const areas = ['device_control', 'notifications', 'tasks'];
  const effect = (id, command) => ({id, device_name: 'Prüfrechner', operation: 'command',
    selection: {action: {operation: 'command', command}}, snapshot: {directory: '/synthetisch/ordner', files: []}});
  const full = (n, title, extra) => ({id: uid(n), conversation_id: uid(n), title, kind: 'assistant', revision: 3, state: 'completed',
    prompt: 'Frage ' + n + ': ' + 'Bitte prüfe die Datei. '.repeat(n === 2 ? 60 : 1), result: 'Antwort ' + n, error: null,
    created: '2026-12-02T12:00:00Z', updated: '2026-12-02T12:01:00Z', actor_id: user, target: 'server', attachments: [],
    can_write: true, can_control: true, waits_for_part: false, waits_for_service: false, has_computer_effects: true, ...extra});
  const tasks = {
    [uid(1)]: full(1, 'Erledigte Handlung'),
    [uid(2)]: full(2, 'Wartende Handlung', {state: 'waiting_approval', result: ''}),
    [uid(3)]: full(3, 'Handlung und Dienstanfrage', {state: 'waiting_approval', result: '', waits_for_service: true}),
    [uid(4)]: full(4, 'Folgebeitrag', {conversation_id: uid(1), parent_id: uid(1), has_computer_effects: false}),
  };
  const filler = Array.from({length: 40}, (_, i) => full(100 + i, 'Älterer Auftrag ' + i, {has_computer_effects: false}));
  // Exactly what the server gives a phone for a row (`Columns::List` and the joined words).
  const row = t => Object.fromEntries(['id', 'title', 'state', 'kind', 'revision', 'conversation_id', 'waits_for_part',
    'waits_for_service', 'can_write', 'can_control'].map(key => [key, t[key]]));
  const decided = new Set(), posted = [], read = [];
  const effects = id => id === uid(1)
    ? {history: [{...effect('c-1', 'cat zahl.txt'), state: 'completed', time: '2026-12-02T12:00:30Z'}], pending: [],
       outputs: [{id: 'c-1', result: {state: 'completed', stdout: 'SYNTHETISCHE-AUSGABE\n', stderr: '', truncated: false}}]}
    : decided.has(id) ? {history: [{...effect('c-' + id.slice(-1), 'wc -l zahl.txt'), state: 'claimed', time: '2026-12-02T12:00:30Z'}], pending: [], outputs: []}
    : id === uid(2) ? {history: [{...effect('c-0', 'ls'), state: 'unknown', time: '2026-12-02T12:00:10Z'}], pending: [{...effect('c-2', 'wc -l zahl.txt'), fingerprint: 'f'.repeat(64)}], outputs: []}
    : {history: [{...effect('c-3', 'head -n 1 zahl.txt'), state: 'completed', time: '2026-12-02T12:00:30Z'}], pending: [], outputs: []};
  await page.unrouteAll({behavior: 'wait'});
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url()), path = url.pathname;
    const id = path.split('/')[3];
    if (route.request().method() === 'POST') {
      assert(path.includes('/approvals/tool/'), 'Unexpected write ' + path);
      posted.push({path, body: route.request().postDataJSON()});
      decided.add(id);
      return route.fulfill({json: {state: 'queued'}});
    }
    if (path === '/api/me') return route.fulfill({json: {user: {id: user, name: 'Lumen QA', email: 'fixture@example.test', csrf: 'synthetic', capabilities: areas, device_id: uid(900), device_kind: 'mobile'}, can_create: true}});
    // The stream ends after its first frame, so the app falls back to reading every few seconds: with list rows.
    if (path === '/api/mobile/events/stream') return route.fulfill({contentType: 'text/event-stream', body: 'event: ready\ndata: ' + JSON.stringify({areas}) + '\n\n'});
    if (path === '/api/tasks') return route.fulfill({json: [...filler.slice(0, 20), ...Object.values(tasks), ...filler.slice(20)].map(row)});
    if (path === '/api/conversations') return route.fulfill({json: {items: [], next: null}});
    // A notice that names a place in an app does so as `item_ref`; `item_id` is only ever a UUID.
    if (path === '/api/notifications/feed') return route.fulfill({json: {next: null, items: ['targets', 'incident:' + uid(7)].map((ref, i) => ({
      id: i + 1, task_id: null, title: 'Hinweis ' + (i + 1), body: 'Synthetisch', kind: 'decision', origin: {kind: 'infrastructure', id: uid(800), item_ref: ref},
      created: '2026-12-02T12:00:00Z', updated: '2026-12-02T12:0' + (5 - i) + ':00Z', read: false, archived: false, resolved: false, snoozed_until: null, state_revision: 1, attention: true}))}});
    if (path === '/api/tasks/' + id && tasks[id]) { read.push(id); return route.fulfill({json: tasks[id]}); }
    if (path.endsWith('/tool-approvals')) return route.fulfill({json: url.searchParams.get('view') === 'effects' ? effects(id) : []});
    if (path === '/api/tasks/' + uid(4) + '/history') return route.fulfill({json: [uid(1), uid(4)].map(x => ({id: x, prompt: tasks[x].prompt, result: tasks[x].result, state: 'completed', waits_for_part: false, has_computer_effects: tasks[x].has_computer_effects}))});
    if (path.endsWith('/sources')) return route.fulfill({json: {items: [], unavailable: 0}});
    if (['/tools', '/history', '/proposals', '/events', '/handoffs', '/devices'].some(end => path.endsWith(end)) || ['/api/documents', '/api/files', '/api/services'].includes(path)) return route.fulfill({json: []});
    return route.fulfill({json: {items: [], next: null, sources: [], changes: [], unread: 0}});
  });
  const detail = page.getByRole('region', {name: 'Auftragsdetails'});
  const cards = scope => scope.getByRole('region', {name: 'Handlungen am Rechner'}).filter({visible: true});
  const list = page.getByRole('region', {name: 'Auftragsliste'});
  const conversation = page.getByRole('region', {name: 'Gespräch', exact: true});
  const box = locator => locator.evaluate(el => { const r = el.getBoundingClientRect(); return {top: r.top, bottom: r.bottom}; });
  const tap = async name => { await list.getByRole('button', {name: new RegExp('^' + name)}).tap(); await detail.getByRole('heading', {name, exact: true}).waitFor(); };
  const shot = async name => { if (page.lumenShot) await page.lumenShot(name); };

  await page.setViewportSize({width: 390, height: 844});
  await page.goto(origin + '/?presentation=mobile&app=tasks');
  await list.waitFor();
  await shot('liste');
  await tap('Erledigte Handlung');
  await cards(detail).getByRole('heading', {name: 'Ausgeführt'}).waitFor();
  await detail.getByText('Antwort 1', {exact: true}).waitFor();
  assert(!(await detail.locator('.task-facts').innerText()).includes('—'), 'Dates of the task are missing');
  const top = (await box(detail)).top;
  assert(top >= -1 && top < 120, 'The details are not in view after the tap: ' + top);
  await shot('nach-tippen');
  await cards(detail).getByText('Befehlsausgabe', {exact: true}).click();
  await cards(detail).locator('pre', {hasText: 'SYNTHETISCHE-AUSGABE'}).waitFor();
  await shot('erledigt');
  const before = read.length;
  await page.waitForTimeout(4800);
  assert(read.length > before, 'The live refresh did not read the task itself');
  await cards(detail).getByRole('heading', {name: 'Ausgeführt'}).waitFor();
  assert(!(await detail.locator('.task-facts').innerText()).includes('—'), 'The live refresh replaced the task with its list row');
  // Tapping the same row again brings its details back into view.
  await list.scrollIntoViewIfNeeded();
  await tap('Erledigte Handlung');
  await page.waitForFunction(() => document.querySelector('.task-center-detail').getBoundingClientRect().top < 120);

  await detail.getByRole('button', {name: 'Zum Gespräch'}).click();
  const own = conversation.locator('.conversation-current-turn .conversation-message--user');
  await own.getByText('Frage 1:').waitFor();
  await cards(conversation).getByRole('heading', {name: 'Ausgeführt'}).waitFor();
  const answer = conversation.locator('.conversation-current-turn .conversation-message--assistant');
  assert((await box(own)).bottom <= (await box(cards(conversation))).top + 1, 'A finished action stands above the own message');
  assert((await box(cards(conversation))).bottom <= (await box(answer)).top + 1, 'A finished action stands below the answer');
  await shot('gespraech-erledigt');

  await page.goto(origin + '/?presentation=mobile&app=tasks');
  await tap('Wartende Handlung');
  await cards(detail).getByRole('heading', {name: 'Befehl am Rechner prüfen'}).waitFor();
  await cards(detail).getByRole('button', {name: 'Einmal erlauben'}).waitFor();
  await cards(detail).getByRole('heading', {name: 'Ausgang unklar'}).waitFor();
  assert(await detail.getByRole('link', {name: 'Anfragen und Freigaben'}).count() === 0, 'A command alone needs no link');
  await cards(detail).getByRole('button', {name: 'Einmal erlauben'}).scrollIntoViewIfNeeded();
  await shot('wartend');
  await detail.getByRole('button', {name: 'Zum Gespräch'}).click();
  const yes = conversation.getByRole('button', {name: 'Einmal erlauben'});
  await yes.waitFor();
  await page.evaluate(() => document.fonts.ready);
  await page.waitForTimeout(300);
  const decision = conversation.getByRole('heading', {name: 'Befehl am Rechner prüfen'});
  assert((await box(decision)).bottom <= (await box(conversation.locator('.conversation-current-turn .conversation-message--user'))).top, 'A waiting decision stands above the long message');
  assert((await box(decision)).top < 844 && (await box(decision)).top >= 0, 'The waiting decision is not in view');
  const old = conversation.getByRole('heading', {name: 'Ausgang unklar'});
  assert((await box(old)).top >= (await box(conversation.locator('.conversation-current-turn .conversation-message--user'))).bottom - 1, 'An earlier action stands above the own message');
  await shot('gespraech-wartend');
  assert(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth) === 0, 'Sideways scrolling at 390 px');
  await yes.click();
  await conversation.getByRole('heading', {name: 'In Arbeit'}).waitFor();
  assert(posted.length === 1 && posted[0].body.allow === true && posted[0].body.fingerprint === 'f'.repeat(64), 'The yes of the phone was not sent once');
  assert(await conversation.getByText('Ausgang unklar').count() === 0, 'A running command is not unclear');
  await shot('gespraech-in-arbeit');

  await page.goto(origin + '/?presentation=mobile&app=tasks');
  await tap('Handlung und Dienstanfrage');
  await detail.getByRole('link', {name: 'Anfragen und Freigaben'}).waitFor();
  await detail.getByRole('button', {name: 'Zum Gespräch'}).click();
  await conversation.getByRole('link', {name: 'Anfragen und Freigaben'}).waitFor();

  await page.goto(origin + '/?presentation=mobile&app=tasks');
  await tap('Folgebeitrag');
  await detail.getByRole('button', {name: 'Zum Gespräch'}).click();
  const earlier = conversation.locator('.conversation-turn');
  await earlier.getByRole('heading', {name: 'Ausgeführt'}).waitFor();
  assert((await box(earlier.locator('.conversation-message--user'))).bottom <= (await box(cards(earlier))).top + 1, 'The earlier action stands above its message');
  await shot('gespraech-folgebeitrag');

  for (const [title, app] of [['Hinweis 1', 'settings'], ['Hinweis 2', 'infrastructure']]) {
    await page.goto(origin + '/?presentation=mobile&app=notifications');
    await page.locator('.notification-card', {hasText: title}).getByRole('button', {name: 'Anfrage prüfen'}).click();
    await page.waitForFunction(app => new URL(location.href).searchParams.get('app') === app, app);
  }

  // Wide view: list and details side by side, nothing jumps.
  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(origin + '/?app=tasks&presentation=mobile');
  await list.getByRole('button', {name: /^Erledigte Handlung/}).click();
  await cards(detail).getByRole('heading', {name: 'Ausgeführt'}).waitFor();
  assert(await page.evaluate(() => window.scrollY) === 0, 'The wide view scrolled');
  await shot('breit-erledigt');
  await list.getByRole('button', {name: /^Wartende Handlung/}).click();
  decided.clear();
  await page.goto(origin + '/?app=tasks&presentation=mobile');
  await list.getByRole('button', {name: /^Wartende Handlung/}).click();
  await cards(detail).getByRole('button', {name: 'Einmal erlauben'}).waitFor();
  await detail.getByRole('button', {name: 'Zum Gespräch'}).click();
  await conversation.getByRole('button', {name: 'Einmal erlauben'}).waitFor();
  await shot('breit-gespraech-wartend');
  return {passed: true, mocked: true, widths: [390, 1440]};
}
