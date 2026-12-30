// A phone's task list carries only a few fields of each run. Whatever shows one run reads the run itself: from the
// tapped row, through „Zum Gespräch“ and the live refresh, to the decision.
async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const assert = (ok, reason) => { if (!ok) throw Error(reason); };
  const uid = n => '40000000-0000-4000-8000-' + String(n).padStart(12, '0');
  const user = '30000000-0000-4000-8000-000000000001';
  const areas = ['device_control', 'notifications', 'tasks'];
  const request = {id: uid(500), title: 'Befehl auf deinem Rechner erlauben?', code: true, lines: [{label: 'Rechner', text: 'Prüfrechner'}], note: 'Niemand schaut zu, und Lumen hat Fremdes gelesen. Deine Erlaubnis gilt für alle weiteren Befehle und Dateiübertragungen dieses Auftrags, auch auf anderen deiner Rechner.', device: uid(600), device_name: 'Prüfrechner', body: 'systemctl --user restart lumen-watch'};
  const full = (n, title, extra) => ({id: uid(n), conversation_id: uid(n), title, kind: 'assistant', revision: 3, state: 'completed',
    prompt: 'Frage ' + n + ': ' + 'Bitte prüfe die Datei. '.repeat(n === 2 ? 60 : 1), result: 'Antwort ' + n, error: null,
    created: '2026-12-02T12:00:00Z', updated: '2026-12-02T12:01:00Z', actor_id: user, target: 'server', attachments: [],
    can_write: true, can_control: true, waits_for_part: false, waits_for_service: false, ...extra});
  const tasks = {
    [uid(1)]: full(1, 'Erledigter Auftrag'),
    [uid(2)]: full(2, 'Wartende Handlung', {state: 'waiting_approval', result: ''}),
    [uid(3)]: full(3, 'Dienstanfrage', {state: 'waiting_approval', result: '', waits_for_service: true}),
    [uid(4)]: full(4, 'Folgebeitrag', {conversation_id: uid(1), parent_id: uid(1)}),
  };
  const filler = Array.from({length: 40}, (_, i) => full(100 + i, 'Älterer Auftrag ' + i, {}));
  // Exactly what the server gives a phone for a row (`Columns::List` and the joined words).
  const row = t => Object.fromEntries(['id', 'title', 'state', 'kind', 'revision', 'conversation_id', 'waits_for_part',
    'waits_for_service', 'can_write', 'can_control'].map(key => [key, t[key]]));
  const decided = new Set(), posted = [], read = [];
  let held = [];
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
    if (path === '/api/acts') return route.fulfill({json: held});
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
    if (path.endsWith('/tool-approvals')) return route.fulfill({json: id === uid(2) && !decided.has(id) ? [request] : []});
    if (path === '/api/tasks/' + uid(4) + '/history') return route.fulfill({json: [uid(1), uid(4)].map(x => ({id: x, prompt: tasks[x].prompt, result: tasks[x].result, state: 'completed', waits_for_part: false}))});
    if (path.endsWith('/sources')) return route.fulfill({json: {items: [], unavailable: 0}});
    if (['/tools', '/history', '/proposals', '/events', '/handoffs', '/devices'].some(end => path.endsWith(end)) || ['/api/documents', '/api/files', '/api/services'].includes(path)) return route.fulfill({json: []});
    return route.fulfill({json: {items: [], next: null, sources: [], changes: [], unread: 0}});
  });
  const detail = page.getByRole('region', {name: 'Auftragsdetails'});
  const list = page.getByRole('region', {name: 'Auftragsliste'});
  const conversation = page.getByRole('region', {name: 'Gespräch', exact: true});
  const box = locator => locator.evaluate(el => { const r = el.getBoundingClientRect(); return {top: r.top, bottom: r.bottom}; });
  const tap = async name => { await list.getByRole('button', {name: new RegExp('^' + name)}).tap(); await detail.getByRole('heading', {name, exact: true}).waitFor(); };
  const shot = async name => { if (page.lumenShot) await page.lumenShot(name); };

  await page.setViewportSize({width: 390, height: 844});
  await page.goto(origin + '/?presentation=mobile&app=tasks');
  await list.waitFor();
  await shot('liste');
  await tap('Erledigter Auftrag');
  await detail.getByText('Antwort 1', {exact: true}).waitFor();
  assert(!(await detail.locator('.task-facts').innerText()).includes('—'), 'Dates of the task are missing');
  const top = (await box(detail)).top;
  assert(top >= -1 && top < 120, 'The details are not in view after the tap: ' + top);
  await shot('erledigt');
  const before = read.length;
  await page.waitForTimeout(4800);
  assert(read.length > before, 'The live refresh did not read the task itself');
  assert(!(await detail.locator('.task-facts').innerText()).includes('—'), 'The live refresh replaced the task with its list row');
  // Tapping the same row again brings its details back into view.
  await list.scrollIntoViewIfNeeded();
  await tap('Erledigter Auftrag');
  await page.waitForFunction(() => document.querySelector('.task-center-detail').getBoundingClientRect().top < 120);
  await detail.getByRole('button', {name: 'Zum Gespräch'}).click();
  await conversation.locator('.conversation-current-turn .conversation-message--user').getByText('Frage 1:').waitFor();
  await shot('gespraech-erledigt');

  await page.goto(origin + '/?presentation=mobile&app=tasks');
  await tap('Wartende Handlung');
  await detail.getByRole('button', {name: 'Erlauben', exact: true}).waitFor();
  await detail.getByRole('button', {name: 'Zum Gespräch'}).click();
  const yes = conversation.getByRole('button', {name: 'Erlauben', exact: true});
  await yes.waitFor();
  await page.evaluate(() => document.fonts.ready);
  await page.waitForTimeout(300);
  const decision = conversation.getByRole('heading', {name: 'Befehl auf deinem Rechner erlauben?'});
  assert((await box(decision)).top >= (await box(conversation.locator('.conversation-current-turn .conversation-message--user'))).bottom, 'A waiting decision stands below the long message it answers');
  assert((await box(decision)).top < 844 && (await box(decision)).top >= 0, 'The waiting decision is not in view');
  await shot('gespraech-wartend');
  assert(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth) === 0, 'Sideways scrolling at 390 px');
  await yes.click();
  await conversation.getByText('Erlaubt. Der Auftrag geht weiter.').waitFor();
  assert(posted.length === 1 && posted[0].body.allow === true, 'The yes of the phone was not sent once');

  await page.goto(origin + '/?presentation=mobile&app=tasks');
  await tap('Dienstanfrage');
  await detail.getByRole('link', {name: 'Dienstanfrage prüfen'}).first().waitFor();
  await detail.getByRole('button', {name: 'Zum Gespräch'}).click();
  await conversation.getByRole('link', {name: 'Dienstanfrage prüfen'}).first().waitFor();

  await page.goto(origin + '/?presentation=mobile&app=tasks');
  await tap('Folgebeitrag');
  await detail.getByRole('button', {name: 'Zum Gespräch'}).click();
  await conversation.locator('.conversation-turn').getByText('Antwort 1', {exact: true}).waitFor();
  await shot('gespraech-folgebeitrag');

  for (const [title, app] of [['Hinweis 1', 'settings'], ['Hinweis 2', 'infrastructure']]) {
    await page.goto(origin + '/?presentation=mobile&app=notifications');
    await page.locator('.notification-card', {hasText: title}).getByRole('button', {name: 'Anfrage prüfen'}).click();
    await page.waitForFunction(app => new URL(location.href).searchParams.get('app') === app, app);
  }

  // Wide view: list and details side by side, nothing jumps.
  decided.clear();
  await page.setViewportSize({width: 1440, height: 900});
  await page.goto(origin + '/?app=tasks&presentation=mobile');
  await list.getByRole('button', {name: /^Erledigter Auftrag/}).click();
  await detail.getByText('Antwort 1', {exact: true}).waitFor();
  assert(await page.evaluate(() => window.scrollY) === 0, 'The wide view scrolled');
  await shot('breit-erledigt');
  await list.getByRole('button', {name: /^Wartende Handlung/}).click();
  await detail.getByRole('button', {name: 'Erlauben', exact: true}).waitFor();
  await detail.getByRole('button', {name: 'Zum Gespräch'}).click();
  await conversation.getByRole('button', {name: 'Erlauben', exact: true}).waitFor();
  await shot('breit-gespraech-wartend');

  // A finished run whose card is still open (30.12.2026): in view in the phone's app too, and the input she taps stays
  // where it is when the keyboard takes the height.
  held = ['Schreinerei', 'Gärtnerei', 'Elektro'].map((who, i) => ({id: uid(700 + i), task_id: uid(1), state: 'proposed', can_decide: true,
    title: 'Änderung von Lumen', label: 'Erinnerung anlegen', why: [], error: '', names: {},
    step: {kind: 'tool', tool: 'lumen_notification_remind', arguments: {title: who + ' Beispiel bezahlen', due: '2027-01-13T08:00:00Z'}, back: 'reminder'}}));
  await page.setViewportSize({width: 390, height: 844});
  await page.goto(origin + '/?presentation=mobile&app=tasks');
  await tap('Erledigter Auftrag');
  await detail.getByRole('button', {name: 'Zum Gespräch'}).click();
  const heading = conversation.getByRole('heading', {name: 'Soll ich das tun?'});
  await heading.waitFor();
  await page.waitForTimeout(500);
  assert((await box(heading)).top >= 0 && (await box(heading)).bottom <= 844, 'The open card of a finished run is not in view');
  await shot('gespraech-fertig-mit-karte');
  const input = conversation.locator('.conversation-composer textarea');
  await input.scrollIntoViewIfNeeded();
  await input.tap();
  await page.setViewportSize({width: 390, height: 450});
  await page.waitForTimeout(800);
  const field = await box(input);
  assert(field.top >= 0 && field.bottom <= 450, 'The keyboard moved her input out of view: ' + JSON.stringify(field));
  // Nor does an answer that still grows pull her from the input back to the card.
  const kept = (await box(heading)).top;
  await conversation.locator('.conversation-message--assistant').last().evaluate(el => el.style.minHeight = '600px');
  await page.waitForTimeout(800);
  assert(Math.abs((await box(heading)).top - kept) < 2, 'Growing content pulled her from her input back to the card: ' + kept + ' -> ' + (await box(heading)).top);
  return {passed: true, mocked: true, widths: [390, 1440]};
}
