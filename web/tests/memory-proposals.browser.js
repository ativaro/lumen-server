// „Gedächtnis-Einträge prüfen“: the open proposals for the memory stand in the dialog on the card of the task view, with
// „Einmal erlauben“ and „Ablehnen“, at 1440 and 390 pixels. A proposal for an older state says so on its own card.
// A guide says that it is one, new or changed.
async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const assert = (ok, reason) => { if (!ok) throw Error(reason); };
  const stale = 'Der Gedächtnis-Eintrag wurde seit diesem Vorschlag geändert, gelöscht oder Lumen entzogen. Er lässt sich nicht mehr erlauben. Lehne ihn ab und bitte Lumen bei Bedarf um einen neuen.';
  const row = (id, task, title, body, extra = {}) => ({id, task_id: task, operation: 'remember', document_id: null, title, body, before: {},
    created: '2026-12-04T07:15:00Z', state: 'pending', expired: false, applied_automatically: false, ...extra});
  const dentist = row('p-zahnarzt', 't-gespraech', 'Zahnarzt', 'Mein Zahnarzt ist Dr. Quellmann in Winterthur. Termine mache ich am liebsten am frühen Morgen, weil die Praxis dann pünktlich ist.');
  const router = row('p-router', 't-routine', 'Router', 'Der Router steht jetzt im Arbeitszimmer.', {document_id: 'm-router',
    before: {kind: 'memory', title: 'Router', body: 'Der Router steht im Flur.', revision: 2}});
  const bike = row('p-fahrrad', 't-routine', 'Fahrrad', '', {operation: 'forget', document_id: 'm-fahrrad',
    before: {kind: 'memory', title: 'Fahrrad', body: 'Das Fahrrad steht im Keller.', revision: 1}});
  const steps = 'Gilt, wenn aus Notizen zum Umzug ein Projekt mit Aufgaben entstehen soll.\n1. Notizen suchen und lesen.\n2. Projekt anlegen.\n3. Aufgaben nach Fälligkeit ordnen, ohne Fälligkeit zuletzt.';
  const guide = row('p-anleitung', 't-gespraech', 'Aus Umzugsnotizen ein Projekt machen', steps, {memory_meta: {kind: 'solution'}});
  // A change that does not name the kind: the entry it changes is a guide.
  const better = row('p-anleitung-neu', 't-routine', 'Wochenplan aus Notizen', steps + '\n4. Am Ende die offenen Punkte nennen.', {document_id: 'm-plan-anleitung', memory_meta: {},
    before: {kind: 'memory', memory_kind: 'solution', title: 'Wochenplan aus Notizen', body: steps, revision: 3}});
  const unconfirmed = {id: 'm-sync', revision: 1, title: 'Kaffee', body: 'Ich trinke ihn ohne Zucker.', memory_meta: {}};
  // The same card at a task: a note proposal, allowed and taken back.
  const task = {id: '40000000-0000-4000-8000-000000000003', conversation_id: '40000000-0000-4000-8000-000000000003', title: 'Plan kürzen', kind: 'assistant',
    can_write: true, watched: false, state: 'completed', result: 'Vorschlag liegt bereit.', prompt: 'Kürze den Plan.', created: '2026-12-04T12:00:00Z',
    revision: 2, generation: 1, attachments: [], can_control: true, waits_for_part: false, waits_for_service: false,
    routine_id: '40000000-0000-4000-8000-000000000009', routine_name: 'Plan-Wache'};
  const note = row('p-notiz', task.id, 'Plan', 'Kurz gefasst.', {document_id: 'm-plan', before: {kind: 'note', title: 'Plan', body: 'Lang gefasst.', revision: 4}});
  // A long note with a line added at its end: the card shows the change, the whole text on request.
  const lines = Array.from({length: 400}, (_, at) => 'Zeile ' + (at + 1) + ' der Packliste').join('\n');
  const long = row('p-lang', task.id, 'Packliste', lines + '\nSchlafsack', {document_id: 'm-lang', before: {kind: 'note', title: 'Packliste', body: lines, revision: 7}});
  let longNote = false;
  let proposals, posted;
  await page.unrouteAll({behavior: 'wait'});
  await page.addInitScript(() => { if (!localStorage.getItem('lumen-language')) localStorage.setItem('lumen-language', 'de'); });
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url()), pathname = url.pathname, method = route.request().method();
    if (pathname.startsWith('/api/proposals/')) {
      const id = pathname.split('/')[3], action = method === 'DELETE' ? 'declined' : pathname.split('/')[4];
      posted.push([id, action]);
      if (id === router.id && action === 'approve') return route.fulfill({status: 409, json: {detail: stale}});
      if (id === note.id) note.state = action === 'approve' ? 'applied' : 'undone';
      proposals = proposals.filter(item => item.id !== id);
      return route.fulfill({json: {ok: true}});
    }
    if (method !== 'GET') return route.fulfill({json: {}});
    let json = {items: [], sources: [], changes: [], next: null, unread: 0};
    if (['/history', '/events', '/handoffs', '/devices', '/tools'].some(end => pathname.endsWith(end))) json = [];
    if (['/api/documents', '/api/files', '/api/services', '/api/note-collections', '/api/vault/assistant/requests', '/api/vault/assistant/catalogue', '/api/translate/pdf'].includes(pathname)) json = [];
    if (pathname === '/api/tasks') json = [task];
    if (pathname === '/api/tasks/' + task.id) json = task;
    if (pathname === '/api/tasks/' + task.id + '/proposals') json = [longNote ? long : note];
    if (pathname.endsWith('/tool-approvals')) json = url.searchParams.get('view') === 'effects' ? {history: [], pending: [], outputs: []} : [];
    if (pathname === '/api/documents') json = [{id: 'm-router', kind: 'memory', title: 'Router', body: 'Der Router steht im Flur.', revision: 3, confirmed: true, updated: '2026-12-04T07:00:00Z', created: '2026-12-01T07:00:00Z', collection: '', tags: [], memory_meta: {}}];
    if (pathname === '/api/health') json = {worker: true};
    if (pathname === '/api/me') json = {user: {id: '30000000-0000-4000-8000-000000000001', name: 'Lumen QA', email: 'fixture@example.test', csrf: 'synthetic'}, can_create: true};
    if (pathname === '/api/memory/preferences') json = {enabled: true, learn: true, solutions: true, automatic: false, revision: 1};
    if (pathname === '/api/memory/search-status') json = {mode: 'ready'};
    if (pathname === '/api/memory/review') {
      const full = url.searchParams.get('include_items') !== 'false';
      json = {available: 1, pending: 1, enabled: true, items: full ? [unconfirmed] : [], waiting: proposals.length, proposals: full ? proposals : []};
    }
    if (pathname === '/api/events/stream') return route.fulfill({contentType: 'text/event-stream', body: ': fixture\n\n'});
    return route.fulfill({json});
  });
  const shot = async name => { if (page.lumenShot) await page.lumenShot(name); };
  const reachable = async (target, why, touch = 44) => {
    await target.scrollIntoViewIfNeeded();
    assert(await target.evaluate((el, touch) => {
      const r = el.getBoundingClientRect();
      return r.height >= touch && r.left >= 0 && r.right <= window.innerWidth && el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2));
    }, touch), why);
  };
  const narrow = dialog => dialog.evaluate(el => el.scrollWidth <= el.clientWidth && document.documentElement.scrollWidth <= window.innerWidth);
  for (const [width, height] of [[1440, 900], [390, 844]]) {
    await page.setViewportSize({width, height});
    proposals = [dentist, router, bike, guide, better]; posted = [];
    await page.goto(origin + '/?app=memory');
    await page.getByText('5 Vorschläge warten auf deine Erlaubnis', {exact: true}).waitFor();
    await page.evaluate(() => document.fonts.ready);
    await shot('seite-' + width);
    const preferences = page.locator('.knowledge-memory-resources').filter({hasText: 'Lernen & Freigaben'});
    await preferences.getByText('Lernen & Freigaben', {exact: true}).click();
    await preferences.getByText('Einzelne Freigaben anpassen', {exact: true}).click();
    await preferences.getByRole('checkbox', {name: 'Aus Gesprächen lernen'}).waitFor();
    assert(await preferences.getByRole('checkbox').count() === 4, 'Expected master switch and three settings');
    assert(await narrow(preferences), 'Memory settings overflow at ' + width);
    await shot('lernen-' + width);
    await preferences.getByText('Lernen & Freigaben', {exact: true}).click();
    await page.getByRole('button', {name: 'Gedächtnis-Einträge prüfen', exact: true}).click();
    const dialog = page.getByRole('dialog', {name: 'Gedächtnis-Einträge prüfen', exact: true});
    const cards = dialog.locator('.proposals article');
    await cards.nth(4).waitFor();
    assert(await cards.count() === 5, 'Not every open proposal stands in the dialog');
    for (const [index, heading] of ['Für Lumen merken', 'Gedächtnis-Eintrag aktualisieren', 'Gedächtnis-Eintrag vergessen', 'Anleitung speichern', 'Anleitung ändern'].entries()) {
      const card = cards.nth(index);
      await card.getByRole('heading', {name: heading}).waitFor();
      await card.getByText('Wartet auf deine Erlaubnis', {exact: true}).waitFor();
      await reachable(card.getByRole('button', {name: 'Einmal erlauben', exact: true}), 'Allow is out of reach at ' + width);
      await reachable(card.getByRole('button', {name: 'Ablehnen', exact: true}), 'Decline is out of reach at ' + width);
    }
    assert(await narrow(dialog), 'Something scrolls sideways at ' + width);
    // The steps of a guide stand line by line.
    assert(await cards.nth(3).locator('.proposal-text').last().evaluate(el => getComputedStyle(el).whiteSpace === 'pre-wrap' && el.innerText.split('\n').length === 4), 'The steps of a guide run together at ' + width);
    await cards.nth(3).scrollIntoViewIfNeeded();
    await shot('anleitung-' + width);
    await cards.nth(4).scrollIntoViewIfNeeded();
    await shot('anleitung-aendern-' + width);
    await dialog.evaluate(el => el.scrollTop = 0);
    await shot('dialog-' + width);
    if (width === 1440) {
      for (const theme of ['glass', 'atelier', 'midnight']) {
        await page.evaluate(name => document.documentElement.dataset.theme = name, theme);
        await shot('dialog-' + width + '-' + theme);
      }
      await page.evaluate(() => document.documentElement.dataset.theme = 'graphite');
    }
    // The older state: the reason stands on that card and stays while the list is polled.
    await cards.nth(1).getByRole('button', {name: 'Einmal erlauben', exact: true}).click();
    await cards.nth(1).getByRole('alert').getByText(stale, {exact: true}).waitFor();
    await cards.nth(1).getByRole('alert').scrollIntoViewIfNeeded();
    assert(await narrow(dialog), 'The reason makes the dialog scroll sideways at ' + width);
    await shot('veraltet-' + width);
    await cards.nth(1).getByRole('button', {name: 'Ablehnen', exact: true}).click();
    await dialog.getByText('Abgelehnt.', {exact: true}).waitFor();
    await cards.nth(1).getByRole('heading', {name: 'Gedächtnis-Eintrag vergessen'}).waitFor();
    assert(await dialog.getByRole('alert').count() === 0, 'The reason of the declined card stayed');
    await cards.nth(0).getByRole('button', {name: 'Einmal erlauben', exact: true}).click();
    await dialog.getByText('Erlaubt.', {exact: true}).waitFor();
    for (const heading of ['Gedächtnis-Eintrag vergessen', 'Anleitung speichern', 'Anleitung ändern']) {
      await cards.nth(0).getByRole('heading', {name: heading}).waitFor();
      await cards.nth(0).getByRole('button', {name: 'Einmal erlauben', exact: true}).click();
    }
    await dialog.getByText('Keine Vorschläge warten auf deine Erlaubnis.', {exact: true}).waitFor();
    await dialog.evaluate(el => el.scrollTop = 0);
    await shot('leer-' + width);
    assert(JSON.stringify(posted) === JSON.stringify([['p-router', 'approve'], ['p-router', 'declined'], ['p-zahnarzt', 'approve'], ['p-fahrrad', 'approve'], ['p-anleitung', 'approve'], ['p-anleitung-neu', 'approve']]), 'Wrong decisions ' + JSON.stringify(posted));
    await dialog.getByRole('button', {name: 'Schließen', exact: true}).click();
    await dialog.waitFor({state: 'hidden'});
  }
  // At the task the card decides and takes back as before.
  for (const [width, height] of [[1440, 900], [390, 844]]) {
    await page.setViewportSize({width, height});
    note.state = 'pending'; proposals = []; posted = [];
    await page.goto(origin + '/?app=tasks');
    await page.getByRole('region', {name: 'Auftragsliste'}).getByRole('button', {name: /^Plan kürzen/}).click();
    const card = page.locator('.proposals article', {has: page.getByRole('heading', {name: 'Notiz überarbeiten'})});
    await card.getByText('Wartet auf deine Erlaubnis', {exact: true}).waitFor();
    // The task view keeps its own button heights.
    await reachable(card.getByRole('button', {name: 'Ablehnen', exact: true}), 'Decline is out of reach at the task at ' + width, 0);
    await card.scrollIntoViewIfNeeded();
    await shot('auftrag-' + width);
    await card.getByRole('button', {name: 'Einmal erlauben', exact: true}).click();
    await card.getByRole('button', {name: 'Änderung zurücknehmen', exact: true}).click();
    await card.getByText('Zurückgenommen', {exact: true}).waitFor();
    assert(JSON.stringify(posted) === JSON.stringify([['p-notiz', 'approve'], ['p-notiz', 'undo']]), 'Wrong decisions at the task ' + JSON.stringify(posted));
  }
  longNote = true;
  for (const [width, height] of [[1440, 900], [390, 844]]) {
    await page.setViewportSize({width, height});
    await page.goto(origin + '/?app=tasks');
    await page.getByRole('region', {name: 'Auftragsliste'}).getByRole('button', {name: /^Plan kürzen/}).click();
    const card = page.locator('.proposals article', {has: page.getByRole('heading', {name: 'Notiz überarbeiten'})});
    const texts = () => card.locator('.proposal-text').allInnerTexts();
    await card.getByRole('button', {name: 'Ganzen Text zeigen', exact: true}).waitFor();
    assert(JSON.stringify(await texts()) === JSON.stringify(['…\nZeile 399 der Packliste\nZeile 400 der Packliste', '…\nZeile 399 der Packliste\nZeile 400 der Packliste\nSchlafsack']),
      'The card does not show the change of a long note at ' + width + ': ' + JSON.stringify(await texts()).slice(0, 300));
    await card.scrollIntoViewIfNeeded();
    await shot('lange-notiz-' + width);
    await card.getByRole('button', {name: 'Ganzen Text zeigen', exact: true}).click();
    assert(JSON.stringify(await texts()) === JSON.stringify([lines, lines + '\nSchlafsack']), 'Not the whole text at ' + width);
    await card.getByRole('button', {name: 'Nur die Änderung zeigen', exact: true}).click();
    assert((await texts())[0].startsWith('…'), 'The short view does not come back at ' + width);
  }
  longNote = false;
  // English.
  proposals = [router, guide, better]; posted = [];
  await page.evaluate(() => localStorage.setItem('lumen-language', 'en'));
  await page.setViewportSize({width: 390, height: 844});
  await page.goto(origin + '/?app=memory');
  await page.getByText('3 suggestions are waiting for your permission', {exact: true}).waitFor();
  await page.getByRole('button', {name: 'Review memories', exact: true}).click();
  const dialog = page.getByRole('dialog', {name: 'Review memories', exact: true});
  await dialog.getByRole('heading', {name: 'Save guide'}).waitFor();
  await dialog.getByRole('heading', {name: 'Update guide'}).waitFor();
  await dialog.getByRole('button', {name: 'Allow once', exact: true}).first().click();
  await dialog.getByText('The memory was changed, deleted or withdrawn from Lumen since this suggestion. It can no longer be allowed. Decline it and ask Lumen for a new one if needed.', {exact: true}).waitFor();
  await shot('veraltet-390-en');
  return {passed: true, mocked: true, widths: [1440, 390]};
}
