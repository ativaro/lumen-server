async (page, screenshot) => {
  // The title of a notice and of a step is stored as the program writes it (German) and said in the language the person
  // reads: Heute → Lumen bleibt dran → Schritte, the card of a quiet time, and the notice of a step. A title stored in
  // English by an older version stays readable in both languages. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  const us = await page.context().browser().newContext({locale:'en-US',timezoneId:'America/New_York'});
  try {
    await check(page, screenshot);
    await check(await us.newPage());
  } finally { await us.close(); }

  async function check(page, screenshot) {
  let chosen;
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [];
  const levels = { levels: ['mail', 'calendar', 'tasks', 'notes', 'files', 'household'].map(area => ({ area, level: 'confirm', highest: area === 'calendar' || area === 'household' ? 'confirm' : 'unasked' })), house_service: null, houses: [], autonomous: false, revision: 3 };
  const base = { asked: true, error: '', created: '2026-12-19T10:00:00Z', names: {} };
  const WHY = ['Durch kommen nur Nachrichten aus: Umzug', '„Weckt dich“ der Infrastruktur kommt trotzdem.'];
  const steps = [
    { ...base, id: 'q1', area: 'tasks', title: 'Ruhe bis 20.12.2026 um 08:00', state: 'proposed', can_decide: true, why: WHY, step: { kind: 'quiet', until: '2026-12-20T07:00:00Z', except: ['c1'], wake: 'w1' } },
    { ...base, id: 'q2', area: 'tasks', title: 'Ruhe bis 21.12.2026 um 09:30', state: 'done', can_undo: true, why: ['Alle Mitteilungen warten bis dahin.', WHY[1]], step: { kind: 'quiet', until: '2026-12-21T08:30:00Z', except: [], wake: 'w2' } },
    // What an older version stored for an English account: it stays as it was, in both languages.
    { ...base, id: 'q3', area: 'tasks', title: 'Quiet until 19.12.2026 at 07:00', state: 'declined', why: ['All notices wait until then.'], step: { kind: 'quiet', until: '2026-12-19T06:00:00Z', except: [], wake: 'w3' } },
  ];
  // A step that went through only in part: what did not is said line by line in the card, as many lines as one call may
  // name (fifty), and its notice says in one sentence that it is so.
  const many = (first, line, last) => [first, ...Array.from({ length: 50 }, line), last].join('\n');
  const stayed = many('Nicht gelungen:', (_, i) => `„Entwurf ${i + 1}“: Geplante und gesendete Nachrichten bleiben, wie sie sind.`, 'Nicht gefunden.');
  const STAYED = { de: stayed, en: many('Did not work:', (_, i) => `“Entwurf ${i + 1}”: Scheduled and sent messages stay as they are.`, 'Not found.') };
  const PARTLY = { de: 'Nur zum Teil erledigt. Was nicht gelungen ist, steht beim Schritt.', en: 'Only partly done. The step says what did not work.' };
  steps.push({ ...base, id: 'p1', area: 'mail', title: 'Entwürfe weglegen', state: 'done', can_undo: true, why: [], error: stayed,
    step: { kind: 'tool', tool: 'lumen_trash', arguments: { action: 'trash', items: [{ kind: 'mail_draft', id: 'd1', revision: 1 }] }, back: 'bin' } });
  const now = new Date().toISOString();
  const notices = [
    { id: 1, title: 'Änderung von Lumen', body: 'Mit deiner Erlaubnis erledigt.', source_key: 'act:q1' },
    { id: 2, title: 'Zurückgenommen: Ruhe bis 20.12.2026 um 08:00', body: 'Der alte Stand ist wiederhergestellt.', source_key: 'act:q2' },
    { id: 3, title: 'Ruhe bis 20.12.2026 um 08:00', body: 'Ruhe bis 21.12.2026 um 09:30', source_key: 'note:own-words' },
    // A request that waits for her yes: the others that wait and the time it lapses are written as the server writes them (`taskexec.rs`).
    { id: 4, title: 'Eine Einladung wartet auf deine Erlaubnis', body: 'Lumen möchte einen Gast in „Gartenhaus“ einladen und 2 weitere. Offen bis 26.12.2026, 14:03; ohne deine Erlaubnis kommt niemand dazu. Sieh dir im Auftrag in Lumen im Browser an, was der Gast sehen würde.', source_key: 'task-approval:t4' },
    { id: 5, title: 'Entwürfe weglegen', body: PARTLY.de, source_key: 'act:p1' },
  ].map(item => ({ ...item, task_id: null, created: now, read: false, archived: false, snoozed_until: null, state_revision: 0, attention: false, proactive: false, kind: 'result' }));
  page.on('pageerror', e => errors.push(e.message));
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname, send = json => route.fulfill({ json });
    if (path === '/api/acts/levels') return send(levels);
    if (path === '/api/acts') return send(steps);
    if (path === '/api/notifications/feed') return send({ items: notices, next: null });
    if (path === '/api/notifications') return send({ items: notices, next: null, unread: 3 });
    if (path === '/api/notifications/count') return send({ unread: 3 });
    if (path === '/api/notifications/delivery') return send({ quiet_from: 22, quiet_until: 7, timezone: 'Europe/Zurich' });
    if (path === '/api/notifications/preferences') return send({ revision: 1, proactive_push: false });
    if (path === '/api/me') return send({ user: { id: '40000000-0000-4000-8000-000000000001', name: 'QA', csrf: 'synthetic', admin: false }, can_create: true });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: chosen, appearance: 'glass' }, enabled: false, revision: 1 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/routines', '/api/vault/assistant/requests', '/api/vault/assistant/catalogue'].includes(path)) return send([]);
    return send({});
  });
  await page.setViewportSize({ width: 1440, height: 1000 });
  const [first, second, until] = await page.evaluate(() => [20,21,26].map(day =>
    new Date(2026,11,day).toLocaleDateString(undefined,{dateStyle:'medium'})));
  const [eight, nine, two] = await page.evaluate(() => ['08:00','09:30','14:03'].map(time =>
    new Date('2026-12-20T' + time).toLocaleTimeString(undefined,{timeStyle:'short'})));
  const texts = {
    de: { quiet: 'Ruhe bis ' + first + ' um ' + eight, done: 'Ruhe bis ' + second + ' um ' + nine, only: 'Durch kommen nur Nachrichten aus: Umzug', all: 'Alle Mitteilungen warten bis dahin.', alarm: '„Weckt dich“ der Infrastruktur kommt trotzdem.', change: 'Änderung von Lumen', back: 'Zurückgenommen: Ruhe bis ' + first + ' um ' + eight, why: 'Warum?' },
    en: { quiet: 'Quiet until ' + first + ' at ' + eight, done: 'Quiet until ' + second + ' at ' + nine, only: 'Only messages from these get through: Umzug', all: 'All notices wait until then.', alarm: 'An Infrastructure alarm set to “Wakes you” still comes through.', change: 'Change by Lumen', back: 'Taken back: Quiet until ' + first + ' at ' + eight, why: 'Why?' },
  };
  for (const language of ['en', 'de']) {
    const say = texts[language];
    chosen = language;
    await page.goto(origin + '/?app=home');
    await page.getByRole('button', { name: language === 'en' ? 'Lumen is following up' : 'Lumen bleibt dran' }).click();
    const main = page.locator('#main-content');
    // The step list: the title, and the two sentences of the reason, each in the language she reads.
    await main.getByRole('heading', { name: say.quiet, exact: true }).waitFor();
    await main.getByRole('heading', { name: say.done, exact: true }).waitFor();
    const card = main.locator('article', { has: page.getByRole('heading', { name: say.quiet, exact: true }) });
    await card.locator('summary').click();
    // A step that waited says its stored reasons and no level of its own: the level is said only for a step that ran at once.
    const reasons = await card.locator('.watch-why li').allTextContents();
    assert(JSON.stringify(reasons) === JSON.stringify([say.only, say.alarm]), language + ': reasons ' + JSON.stringify(reasons));
    const other = main.locator('article', { has: page.getByRole('heading', { name: say.done, exact: true }) });
    await other.locator('summary').click();
    assert((await other.locator('.watch-why li').allTextContents())[0] === say.all, language + ': the reason of the step that waits for nobody');
    // The words follow the chosen language, the date stays in the region of this browser.
    if (language === 'en') assert((await main.innerText()).includes(first), 'browser date in the English list');
    // A title an older version stored in English stays as it is.
    assert(await main.getByRole('heading', { name: 'Quiet until 19.12.2026 at 07:00', exact: true }).count() === 1, language + ': the older title stays');
    await screenshot?.('acts-language-' + language);
    const part = main.locator('article', { hasText: 'Entwurf 50' });
    assert((await part.locator('.chip').innerText()) === (language === 'en' ? 'Partly done' : 'Teilweise erledigt'), language + ': the chip of a step done in part ' + await part.locator('.chip').innerText());
    assert((await part.locator('p.preserve-lines').innerText()) === STAYED[language], language + ': what did not work reads ' + await part.locator('p.preserve-lines').innerText());
    await part.scrollIntoViewIfNeeded();
    await screenshot?.('acts-language-partly-' + language);
    await page.setViewportSize({ width: 375, height: 900 });
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), language + ': no overflow with a step done in part');
    await part.scrollIntoViewIfNeeded();
    await screenshot?.('acts-language-partly-' + language + '-375');
    await page.setViewportSize({ width: 1440, height: 1000 });
    // The notices of the steps.
    await page.goto(origin + '/?app=notifications');
    await main.getByRole('heading', { name: say.change, exact: true }).waitFor();
    assert(await main.getByRole('heading', { name: say.back, exact: true }).count() === 1, language + ': the notice of a step taken back');
    // The request that waits is said whole in her language, with the number of the others and the time in her way of writing it.
    const waits = language === 'en'
      ? { title: 'An invitation is waiting for your permission', body: 'Lumen wants to invite a guest to “Gartenhaus” and 2 more. Open until ' + until + ' at ' + two + '; without your permission nobody is added.' }
      : { title: 'Eine Einladung wartet auf deine Erlaubnis', body: 'Lumen möchte einen Gast in „Gartenhaus“ einladen und 2 weitere. Offen bis ' + until + ' um ' + two + '; ohne deine Erlaubnis kommt niemand dazu.' };
    await main.getByRole('heading', { name: waits.title, exact: true }).waitFor();
    assert((await main.innerText()).includes(waits.body), language + ': the waiting request reads ' + (await main.innerText()).slice(0, 600));
    assert((await main.innerText()).includes(PARTLY[language]), language + ': the notice of a step done in part reads ' + (await main.innerText()).slice(0, 900));
    // For the pictures: the page with the waiting request at both widths (nothing is cut off), then back to the wide window.
    for (const width of [1440, 375]) {
      await page.setViewportSize({ width, height: 1000 });
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), language + ': no overflow at ' + width);
      await main.getByRole('heading', { name: waits.title, exact: true }).evaluate(heading => heading.scrollIntoView({ block: 'start' }));
      await screenshot?.('acts-language-notice-' + language + '-' + width);
    }
    await page.setViewportSize({ width: 1440, height: 1000 });
    // What another source wrote stays whatever the language is: the key of the notice tells the program's own words.
    assert(await main.getByRole('heading', { name: notices[2].title, exact: true }).count() === 1, language + ': the title of another source is not translated');
    assert(await main.getByText(notices[2].body, {exact:true}).count() === 1, language + ': the original note text stays');
  }
  assert(!errors.length, 'page errors: ' + errors.join(' | '));
  }
}
