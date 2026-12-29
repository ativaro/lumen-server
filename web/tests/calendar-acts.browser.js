// The cards of appointments under Heute → Lumen bleibt dran: a new one, a moved meeting and a cancelled day of a series,
// a run taking that move back,
// and in a connected calendar a new one and a change, in words and times, never an id. What each card says is what `calendar_tool::card` hands out. Mocked API, no server.
async (page, screenshot) => {
  const assert = (value, message) => { if (!value) throw Error(message); };
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  const uuid = n => '6295ca30-4a42-4721-9899-' + String(n).padStart(12, '0');
  const time = hour => `2027-01-05T${hour}:00:00+01:00`;
  const training = { title: 'Training', start: time(18), end: time(19), description: '', location: 'Sporthalle', repeat: 'none', timezone: 'Europe/Zurich', reminder_minutes: 0, attendees: [] };
  const step = (id, label, tool, args, card, why) => ({ id, area: 'calendar', title: 'Änderung von Lumen', label, state: 'proposed', asked: true, can_decide: true, error: '', created: '2026-12-28T10:00:00Z', why: [why],
    step: { kind: 'tool', tool, arguments: args, back: 'event' }, names: { appointment: card } });
  const edit = (change) => ({ calendar_id: uuid(1), change });
  const steps = [
    step('a1', 'Termin eintragen', 'lumen_inbox_calendar_propose', { calendar_id: uuid(1), title: 'Vereinsabend', start: time(20), end: time(22) },
      { calendar: 'Verein', shared: true, before: null, after: { title: 'Vereinsabend', start: time(20), end: time(22), location: 'Clubraum', attendees: ['lea@example.test'] }, moves: false }, 'Mail von 11:31'),
    step('a2', 'Termin ändern', 'lumen_inbox_calendar_edit', edit({ event: { id: uuid(2), revision: 2, start: time(19), end: time(20) } }),
      { calendar: 'Privat', shared: false, before: { ...training, title: 'Planung' }, after: { ...training, title: 'Planung', start: time(19), end: time(20) }, moves: true, meeting: true, one: false, series: false, cancel: false },
      'Andere bekommen das mit. Darum erst mit deiner Erlaubnis.'),
    step('a3', 'Termin ändern', 'lumen_inbox_calendar_edit', edit({ event: { id: uuid(3), revision: 1 }, occurrence: '2027-01-05T17:00:00+00:00', cancel: true }),
      { calendar: 'Verein', shared: true, before: training, after: null, moves: false, meeting: false, one: true, series: false, cancel: true }, 'Mail von 11:31'),
    ...[['a4', false, null, { title: 'Elternabend', start: time(19), end: time(21), location: 'Aula', description: '' }],
      // A change names the location as empty, which clears it, and does not name the note, which stays. What stood is
      // there for what it names, where Lumen's reading held it.
      ['a5', true, { title: 'Sprechstunde', start: time(15), end: time(16), location: 'Praxis' }, { title: 'Sprechstunde verschoben', start: time(16), end: time(17), location: '' }],
      ['a6', true, null, { title: 'Arztbesuch', start: time(10), end: time(11), location: '' }]].map(([id, change, before, after]) => {
      const one = step(id, 'Termin im verbundenen Kalender speichern', 'lumen_calendar_propose', { account_id: uuid(4), calendar: '/cal/', title: after.title, start: after.start, end: after.end },
        { calendar: 'Schule', change, before, after }, 'Mail von 11:31');
      one.step.back = false;
      return one;
    }),
  ];
  // Taking the move back (`lumen_code_control`) moves the meeting again: the card says what `calendar_tool::card_back` hands out.
  const back = step('a7', 'Schritt zurücknehmen', 'lumen_code_control', { action: 'undo', step: uuid(5) },
    { calendar: 'Privat', shared: false, before: { ...training, title: 'Planung', start: time(19), end: time(20) }, after: { ...training, title: 'Planung' }, moves: true, meeting: true, one: false, series: false, cancel: false },
    'Andere bekommen das mit. Darum erst mit deiner Erlaubnis.');
  back.step.back = false;
  back.names[uuid(5)] = 'Planung';
  steps.push(back);
  const levels = { levels: ['mail', 'calendar', 'tasks', 'notes', 'files', 'household'].map(area => ({ area, level: 'confirm', highest: area === 'calendar' || area === 'household' ? 'confirm' : 'unasked' })), house_service: null, houses: [], autonomous: false, revision: 3 };
  let language = 'de';
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname, send = json => route.fulfill({ json });
    if (path === '/api/acts/levels') return send(levels);
    if (path === '/api/acts') return send(steps);
    if (path === '/api/notifications/feed' || path === '/api/notifications') return send({ items: [], next: null, unread: 0 });
    if (path === '/api/notifications/count') return send({ unread: 0 });
    if (path === '/api/notifications/delivery') return send({ quiet_from: 22, quiet_until: 7, timezone: 'Europe/Zurich' });
    if (path === '/api/notifications/preferences') return send({ revision: 1, proactive_push: false });
    if (path === '/api/me') return send({ user: { id: uuid(9), name: 'QA', csrf: 'synthetic', admin: false }, can_create: true });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language, appearance: 'system' }, enabled: false, revision: 1 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/routines', '/api/vault/assistant/requests', '/api/vault/assistant/catalogue'].includes(path)) return send([]);
    return send({});
  });
  const said = {
    de: {
      a1: ['Kalender: Verein · gemeinsam', 'Titel: Vereinsabend', 'Ort: Clubraum', 'Teilnehmende (ohne Einladungsversand): lea@example.test', 'Dabei wird niemand benachrichtigt.'],
      a2: ['Kalender: Privat', 'Titel: Planung', '→', 'Die Besprechung im Chat zieht mit um, auch in den Kalendern der anderen.'],
      a3: ['Nur am', 'Titel: Training', 'Er kommt in den Papierkorb des Kalenders.', 'Der Termin fällt auch für die anderen weg', 'Dabei wird niemand benachrichtigt.'],
      a4: ['Das lässt sich nicht zurücknehmen.', 'Kalender: Schule', 'Titel: Elternabend', 'Ort: Aula', 'Dabei wird niemand benachrichtigt.'],
      a5: ['Das lässt sich nicht zurücknehmen.', 'Ändert einen vorhandenen Termin. Was hier nicht steht, bleibt.', 'Titel: Sprechstunde → Sprechstunde verschoben', 'Ort: Praxis → (leer)'],
      a6: ['Der bisherige Stand des Termins ist hier nicht bekannt.', 'Titel: Arztbesuch', 'Ort: (leer)'],
      a7: ['Schritt zurücknehmen', 'Das lässt sich nicht zurücknehmen.', 'Titel: Planung', '→', 'Die Besprechung im Chat zieht mit um, auch in den Kalendern der anderen.'],
    },
    en: {
      a1: ['Calendar: Verein · shared', 'Title: Vereinsabend', 'Nobody is notified.'],
      a2: ['Title: Planung', '→', 'The meeting in the chat moves along, also in the calendars of the others.'],
      a3: ['Only on', 'It goes to the calendar trash.', 'Nobody is notified.'],
      a4: ['This cannot be taken back.', 'Calendar: Schule', 'Title: Elternabend', 'Nobody is notified.'],
      a5: ['This cannot be taken back.', 'Changes an existing event. What is not listed here stays.', 'Title: Sprechstunde → Sprechstunde verschoben', 'Location: Praxis → (empty)'],
      a6: ['What the event said before is not known here.', 'Title: Arztbesuch', 'Location: (empty)'],
      a7: ['Take a step back', 'This cannot be taken back.', 'Title: Planung', '→', 'The meeting in the chat moves along, also in the calendars of the others.'],
    },
  };
  for (const [width, theme] of [[1440, 'graphite'], [390, 'graphite'], [1440, 'atelier'], [390, 'atelier']]) {
    for (language of ['de', 'en']) {
      await page.setViewportSize({ width, height: 1000 });
      await page.evaluate(value => localStorage.setItem('lumen-appearance', value), theme);
      await page.goto(origin + '/?app=home');
      assert(await page.evaluate(() => document.documentElement.dataset.theme) === theme, 'the theme is ' + theme);
      await page.getByRole('button', { name: language === 'en' ? 'Lumen is following up' : 'Lumen bleibt dran' }).click();
      for (const [id, texts] of Object.entries(said[language])) {
        const card = page.locator('#act-' + id);
        await card.waitFor();
        const shown = await card.innerText();
        for (const text of texts) assert(shown.includes(text), `${language} ${id} says: ${text}\n${shown}`);
        assert(!/[0-9a-f]{8}-[0-9a-f]{4}-/.test(shown), `${language} ${id} shows no id\n${shown}`);
        if (id === 'a5') assert(!/bisherige Stand|said before/.test(shown), `what stood is shown, not said to be unknown\n${shown}`);
        if (id === 'a5') assert(!/^(Notiz|Note|Notes):/m.test(shown), `a field not named is not said\n${shown}`);
        if (id === 'a2' || id === 'a7') assert(!shown.includes(language === 'en' ? 'Nobody is notified.' : 'niemand benachrichtigt'), 'never both');
        await card.scrollIntoViewIfNeeded();
        await screenshot?.(`${theme}-${width}-${language}-${id}`);
      }
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `${language} ${width}: no overflow`);
    }
  }
  return 'ok';
}
