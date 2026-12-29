// `screenshot(name)` is optional.
async (page, screenshot) => {
  // Heute → Lumen bleibt dran, five small things a review found: the reason under „Warum?“ is the real one of the step (not a level
  // guessed from `asked`), a long word of a title breaks instead of widening the page at 375 px, the line of the house begins like its
  // neighbours, and the reason an area is never offered „ohne Rückfrage“ stands as text under the buttons (not only in a `title`, which a
  // finger cannot read). Mocked API, no server; every check is collected, so a red run lists all of them.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const problems = [], errors = [];
  const check = (value, message) => { if (!value) problems.push(message); };
  const WHY = {
    foreign: 'Dieser Auftrag hat Fremdes gelesen, etwa Nachrichten, Mails oder Webseiten. Darum erst mit deiner Erlaubnis.',
    level: 'Für diesen Bereich ändert Lumen nur mit deiner Erlaubnis.',
    noWay: 'Diese Änderung lässt sich nicht zurücknehmen. Darum erst mit deiner Erlaubnis.',
  };
  const say = {
    de: { foreign: WHY.foreign, level: WHY.level, noWay: WHY.noWay, own: 'Stufe für Notizen: ohne Rückfrage.', house: 'Haus', calendar: 'Kalender', mail: 'Mail', suffix: 'Lumen bleibt dran',
      onlyCalendar: 'Siehst du zu und hat Lumen nichts Fremdes gelesen, steht der Termin meist sofort im Kalender; sonst trägt ihn erst deine Erlaubnis ein.', onlyHouse: 'Im Haus lässt sich nichts zurücknehmen, darum schaltet Lumen dort nur mit deiner Erlaubnis.', connection: 'Verbindung', first: 'Im Haus schalten', never: 'ohne Rückfrage' },
    en: { foreign: 'This task has read content from others, such as messages, mails or web pages. So it needs your permission first.', level: 'For this area Lumen only changes things with your permission.',
      noWay: 'This change cannot be taken back. So it needs your permission first.', own: 'Level for Notes: without asking.', house: 'House', calendar: 'Calendar', mail: 'Mail', suffix: 'Lumen is following up',
      onlyCalendar: 'While you are watching and Lumen has read no content from others, the event is usually in the calendar at once; otherwise it is only added with your permission.', onlyHouse: 'Nothing in the house can be taken back, so Lumen switches there only with your permission.', connection: 'Connection', first: 'Switch things in the house', never: 'without asking' },
  };
  // A title nobody wrote for the page: one word of 220 letters, as an old step of a kind Lumen no longer makes can carry.
  const LONG = 'Langertitel'.repeat(20), LONGERROR = 'https://beispiel.example/' + 'abschnitt'.repeat(25);
  const levels = { levels: ['mail', 'calendar', 'tasks', 'notes', 'files', 'household'].map(area => ({ area, level: area === 'calendar' || area === 'household' ? 'confirm' : 'unasked', highest: area === 'calendar' || area === 'household' ? 'confirm' : 'unasked' })),
    house_service: null, houses: [{ id: 'h1', title: 'Home Assistant' }], autonomous: true, revision: 3 };
  const tool = (name, args, back) => ({ kind: 'tool', tool: name, arguments: args, back });
  const step = (id, area, state, asked, why, body, more = {}) => ({ id, area, title: 'Änderung von Lumen', state, asked, error: '', created: '2026-12-19T10:00:00Z', why, step: body, names: {},
    can_decide: state === 'proposed', can_undo: state === 'done' && body.back !== false, ...more });
  const contact = name => tool('lumen_inbox_contact_save', { contact: { revision: 0, name, email: 'mara@example.test' } }, false);
  const steps = [
    // Waited although the level of its area is „ohne Rückfrage“: for foreign content, and for a tool without a way back.
    step('r1', 'mail', 'proposed', true, [WHY.foreign], contact('Mara Eins')),
    step('r2', 'mail', 'proposed', true, [WHY.noWay], contact('Mara Zwei')),
    // Waited for the level of its area: the one sentence says it.
    step('r3', 'notes', 'proposed', true, [WHY.level], tool('lumen_notes_create', { title: 'Notiz Drei' }, 'note')),
    // Done at once: the level is why it ran.
    step('r4', 'notes', 'done', false, [], tool('lumen_notes_create', { title: 'Notiz Vier' }, 'note')),
    // An old step of a kind Lumen no longer makes, with a title and an error that have no break.
    step('r5', 'tasks', 'proposed', true, ['Mail von 11:31'], { kind: 'task', title: LONG }, { title: 'Aufgabe „' + LONG + '“ anlegen', can_decide: false }),
    step('r6', 'tasks', 'failed', true, [], tool('lumen_notes_create', { title: 'Notiz Sechs' }, 'note'), { error: LONGERROR }),
  ];
  // Mein Tag: what the program wrote about an old step (its title carries the word) is a notice like any other.
  const now = new Date().toISOString();
  const notices = [
    { id: 1, title: 'Zurückgenommen: Aufgabe „' + LONG + '“ anlegen', body: 'Der alte Stand ist wiederhergestellt.', kind: 'result', attention: false, source_key: 'act:r5' },
    { id: 2, title: 'Aufgabe „' + LONG + '“ anlegen', body: 'Lumen schlägt das vor und wartet auf deine Erlaubnis.', kind: 'decision', attention: true, source_key: 'act:r5b' },
  ].map(item => ({ ...item, task_id: null, created: now, read: false, archived: false, snoozed_until: null, state_revision: 0, proactive: true }));
  page.on('pageerror', e => errors.push(e.message));
  await page.route('**/api/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname, send = json => route.fulfill({ json });
    if (path === '/api/acts/levels') {
      if (request.method() === 'PUT') { const body = request.postDataJSON(); if ('house_service' in body) levels.house_service = body.house_service; levels.revision++; }
      return send(levels);
    }
    if (path === '/api/acts') return send(steps);
    if (path === '/api/notifications/feed') return send({ items: notices, next: null });
    if (path === '/api/notifications/count') return send({ unread: notices.length });
    if (path === '/api/notifications/delivery') return send({ quiet_from: 22, quiet_until: 7, timezone: 'Europe/Zurich' });
    if (path === '/api/notifications/preferences') return send({ revision: 1, proactive_push: false });
    if (path === '/api/me') return send({ user: { id: '40000000-0000-4000-8000-000000000001', name: 'QA', csrf: 'synthetic', admin: false }, can_create: true });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/routines', '/api/vault/assistant/requests', '/api/vault/assistant/catalogue'].includes(path)) return send([]);
    return send({});
  });
  const reasons = card => card.locator('.watch-why li').allTextContents();
  const open = async card => { await card.scrollIntoViewIfNeeded(); const details = card.locator('details.watch-why'); if (!await details.evaluate(d => d.open)) await details.locator('summary').click(); };
  for (const language of ['de', 'en']) {
    const w = say[language];
    levels.house_service = null; levels.revision = 3;
    await page.evaluate(code => localStorage.setItem('lumen-language', code), language);
    for (const width of [1440, 375]) {
      const label = language + '-' + width;
      await page.setViewportSize({ width, height: width === 375 ? 900 : 1000 });
      await page.goto(origin + '/?app=home');
      await page.getByRole('button', { name: w.suffix }).click();
      const main = page.locator('#main-content');
      await main.locator('article.watch-notice').first().waitFor();
      const card = text => main.locator('article.watch-notice').filter({ hasText: text });
      // 2. The reason under „Warum?“: the sentence the server stored for why it waited, and no level the step did not wait for.
      const [foreign, noWay, level, own] = [card('Mara Eins'), card('Mara Zwei'), card('Notiz Drei'), card('Notiz Vier')];
      for (const one of [foreign, noWay, level, own]) await open(one);
      check(JSON.stringify(await reasons(foreign)) === JSON.stringify([w.foreign]), label + ': a step that waited for foreign content says only that: ' + JSON.stringify(await reasons(foreign)));
      check(JSON.stringify(await reasons(noWay)) === JSON.stringify([w.noWay]), label + ': a step without a way back says only that: ' + JSON.stringify(await reasons(noWay)));
      check(JSON.stringify(await reasons(level)) === JSON.stringify([w.level]), label + ': a step that waited for its level says it once: ' + JSON.stringify(await reasons(level)));
      check(JSON.stringify(await reasons(own)) === JSON.stringify([w.own]), label + ': a step done at once says the level it ran at: ' + JSON.stringify(await reasons(own)));
      await foreign.scrollIntoViewIfNeeded();
      await screenshot?.('warum-' + label);
      // 3. No word of a title or an error widens the page, the card or its heading.
      const fit = await main.evaluate(e => ({ page: document.documentElement.scrollWidth, view: innerWidth, cards: [...e.querySelectorAll('article.watch-notice')].filter(a => a.scrollWidth > a.clientWidth + 1).length,
        inner: [...e.querySelectorAll('article.watch-notice h3, article.watch-notice p')].filter(a => a.scrollWidth > a.clientWidth + 1).length }));
      check(fit.page <= fit.view && fit.cards === 0 && fit.inner === 0, label + ': nothing is wider than the window: ' + JSON.stringify(fit));
      // 4. The house line begins like the lines of its neighbours (a capital letter), before and after a connection is chosen.
      const lines = async () => main.locator('.watch-level').evaluateAll(rows => rows.map(row => [row.querySelector('h3').textContent, row.querySelector('small').textContent]));
      for (const [name, line] of await lines()) check(/^\p{Lu}/u.test(line), label + ': the line of ' + name + ' begins with a capital: ' + line);
      await main.getByRole('combobox', { name: new RegExp('^' + w.connection) }).selectOption('h1');
      await page.waitForFunction(() => document.querySelector('.watch-level select')?.value === 'h1');
      const houseLine = (await lines()).find(([name]) => name === w.house)[1];
      check(/^\p{Lu}/u.test(houseLine) && houseLine.includes('Home Assistant') && houseLine.includes(w.first), label + ': the house line with a connection: ' + houseLine);
      await main.getByRole('combobox', { name: new RegExp('^' + w.connection) }).selectOption('');
      // 5. The reason „ohne Rückfrage“ is not offered stands as text under the buttons of the row, for a finger as for a mouse.
      for (const [name, text] of [[w.calendar, w.onlyCalendar], [w.house, w.onlyHouse]]) {
        const row = main.locator('.watch-level').filter({ has: page.getByRole('heading', { name, exact: true }) });
        await row.scrollIntoViewIfNeeded();
        const seen = await row.evaluate((e, wanted) => {
          const hint = [...e.querySelectorAll('small')].find(s => s.textContent.trim() === wanted), group = e.querySelector('.watch-seg');
          const never = [...group.querySelectorAll('button')].pop(), described = never.getAttribute('aria-describedby');
          const box = hint?.getBoundingClientRect(), under = group.getBoundingClientRect();
          return { shown: !!hint && box.width > 0 && box.height > 0 && getComputedStyle(hint).visibility === 'visible', below: !!hint && box.top >= under.bottom - 1, inside: !!hint && box.left >= 0 && box.right <= innerWidth,
            describes: !!hint && !!described && document.getElementById(described) === hint, disabled: never.disabled };
        }, text);
        check(seen.shown && seen.below && seen.inside && seen.describes && seen.disabled, label + ': ' + name + ' tells why it is never „' + w.never + '“, as text under its buttons: ' + JSON.stringify(seen));
      }
      // The rows that can be set to „ohne Rückfrage“ say no such thing.
      check(await main.locator('.watch-level').filter({ has: page.getByRole('heading', { name: w.mail, exact: true }) }).locator('small').count() === 1, label + ': a row that offers the level has no reason of this kind');
      await screenshot?.('lumen-bleibt-dran-' + label);
      if (width === 375) {
        await main.locator('article.watch-notice').filter({ hasText: LONG.slice(0, 40) }).first().scrollIntoViewIfNeeded();
        await screenshot?.('schritte-lang-' + label);
      }
    }
  }
  // 3. Mein Tag (the notices of Heute) with the same long word: nothing reaches beyond the window at 375 px either.
  for (const language of ['de', 'en']) {
    await page.evaluate(code => localStorage.setItem('lumen-language', code), language);
    await page.setViewportSize({ width: 375, height: 900 });
    await page.goto(origin + '/?app=home');
    const day = page.locator('#main-content');
    await day.getByText(LONG.slice(0, 40)).first().waitFor();
    const fit = await day.evaluate(e => ({ page: document.documentElement.scrollWidth, view: innerWidth,
      beyond: [...e.querySelectorAll('*')].filter(el => [...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim()) && el.getBoundingClientRect().right > innerWidth + 1).length }));
    check(fit.page <= fit.view && fit.beyond === 0, language + '-375: Mein Tag with a long word in a notice: ' + JSON.stringify(fit));
    await screenshot?.('mein-tag-lang-' + language + '-375');
  }
  // With a finger: the same text, shown without any hover (pointer: coarse, no hover).
  const cdp = await page.context().newCDPSession(page);
  await cdp.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 1 });
  await page.evaluate(code => localStorage.setItem('lumen-language', code), 'de');
  await page.setViewportSize({ width: 375, height: 900 });
  await page.goto(origin + '/?app=home');
  await page.getByRole('button', { name: say.de.suffix }).click();
  await page.locator('#main-content .watch-level').last().waitFor();
  const touch = await page.evaluate(() => ({ coarse: matchMedia('(pointer: coarse)').matches, text: document.querySelector('#main-content').innerText }));
  check(touch.coarse, 'the finger is emulated');
  check(touch.text.includes(say.de.onlyHouse) && touch.text.includes(say.de.onlyCalendar), 'under a finger both reasons can be read on the page');
  await cdp.send('Emulation.setTouchEmulationEnabled', { enabled: false });
  await cdp.detach();
  check(errors.length === 0, 'no page errors: ' + errors.join('; '));
  if (problems.length) throw Error(problems.length + ' checks red:\n' + problems.join('\n'));
  return 'ok';
}
