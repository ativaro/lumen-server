async page => {
  // What Lumen made or asked at a message she asked it about („Mach das“) beyond the steps of `acts`: the cards of the run (a message
  // to send, messages to mark, a guest to let in) stand as lines under that message, with „Zurücknehmen“ where her yes can be taken
  // back (marks); what it made (a reminder, a contact) leads back by a chip, and a reader who may not read the message sees only a
  // locked chip. The page of Mitteilungen shows where a reminder came from. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const proof = process.env.LUMEN_PROOF || '', errors = [], taken = [];
  const person = (id, name) => ({ id: '40000000-0000-4000-8000-00000000000' + id, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + id, admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben');
  const moving = '60000000-0000-4000-8000-000000000001', run = '90000000-0000-4000-8000-000000000001', key = '80000000-0000-4000-8000-000000000001';
  const names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const members = [anna, ben].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0 }));
  const now = Date.now(), at = seq => new Date(now - (30 - seq) * 60000).toISOString();
  const say = (seq, text) => ({ id: '70000000-0000-4000-8000-00000000000' + seq, seq, sender: ben.id, text, note: null, about: null, created: at(seq) });
  const messages = [say(1, 'Der Aufzug ist ab Montag frei.'), say(2, 'Das Angebot brauche ich bis Freitag.'), say(3, 'Wer bestellt die Kartons?'),
    { ...say(4, 'Bis Samstag, Ben!'), sender: anna.id, lumen: true }];
  const chat = { id: moving, kind: 'group', name: 'Umzug Büro', icon: 'house', muted: false, unread: 0, members, last: messages[3] };
  const card = (id, state, title, effect, extra = {}) => ({ id, state, created: at(20 + Number(id.slice(-1))), title, effect, sent: null, ...extra });
  let runs = [], links = [], language = 'de', barred = false, withdrawn = [];
  const fill = () => {
    taken.length = 0; withdrawn.length = 0;
    // Two marks she allowed (still standing, each with its own way back), one she took back, a message sent (it stands, so it can be
    // withdrawn), a guest let in, and one that waits.
    runs = [{ task: run, key: 'ra', message: null, about: 2, created: at(21), state: 'completed', steps: 0, waiting: 1, question: 'Mach das.', result: 'Erledigt.',
      marked: [{ chat: moving, message: messages[1].id }, { chat: moving, message: messages[2].id }],
      cards: barred ? null : [
        card('c1', 'done', '', { line: { what: 'Markieren', subject: 'Angebot' }, marked: [messages[1].id], label: 'Angebot' }),
        card('c2', 'done', '', { line: { what: 'Markieren', subject: 'Kartons' }, marked: [messages[2].id], label: 'Kartons' }),
        card('c3', 'undone', '', { line: { what: 'Markieren', subject: 'Alt' }, marked: [], label: 'Alt' }),
        card('c4', 'done', '', { line: { what: 'Nachricht senden', subject: 'Bis Samstag, Ben!' } }, { sent: { chat: moving, message: messages[3].id } }),
        card('c5', 'done', '', { line: { what: 'Gast einladen', subject: 'Lea' } }),
        card('c6', 'proposed', 'Als „Terrasse“ markieren?', null),
      ] }];
    links = [
      { message: messages[1].id, how: 'made', kind: 'reminder', id: key, title: 'Angebot prüfen', due: new Date(now + 3 * 86400000).toISOString() },
      { message: messages[1].id, how: 'made', kind: 'contact', id: '80000000-0000-4000-8000-000000000002', title: 'Mara Beispiel' },
      { message: messages[2].id, how: 'made', locked: true },
    ];
  };
  fill();
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => localStorage.setItem('lumen-language', sessionStorage.getItem('test-language') || 'de'));
  // A reminder that is not due yet: it stands under „Später“, and the chip opens the page there.
  const reminder = { id: 7, task_id: null, title: 'Angebot prüfen', body: '', kind: 'reminder', reminder_key: key, created: new Date(now).toISOString(), read: false, archived: false, resolved: false,
    snoozed_until: new Date(now + 3 * 86400000).toISOString(), state_revision: 0, attention: true, proactive: false };
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [chat], names });
    if (path === '/api/chats/' + moving && method === 'GET') return send({ ...chat, admin: false, marks: [], reactions: [], links, names, pins: [], older: false, more: false, runs,
      messages: messages.map(one => withdrawn.includes(one.id) ? { ...one, text: '', withdrawn: true } : one) });
    const mark = path.match(/^\/api\/chats\/[^/]+\/messages\/([^/]+)\/mark$/);
    if (mark && method === 'DELETE') {
      // Only the card that marked this message is taken back, and only its mark leaves the run.
      taken.push(mark[1]);
      runs = runs.map(row => ({ ...row, marked: row.marked.filter(one => one.message !== mark[1]),
        cards: row.cards.map(one => one.effect?.marked?.includes(mark[1]) ? { ...one, state: 'undone' } : one) }));
      return send({});
    }
    const gone = path.match(/^\/api\/chats\/[^/]+\/messages\/([^/]+)$/);
    if (gone && method === 'DELETE') {
      withdrawn.push(gone[1]);
      runs = runs.map(row => ({ ...row, cards: row.cards.map(one => one.sent?.message === gone[1] ? { ...one, state: 'undone', sent: null } : one) }));
      return send({ id: moving });
    }
    if (path === '/api/chats/linked') return send({ chats: [chat], names, places: url.searchParams.get('id') === key
      ? [{ how: 'made', chat: moving, message: messages[1].id, sender: ben.id, text: messages[1].text, created: messages[1].created }] : [] });
    if (path === '/api/acts') return send([]);
    if (/^\/api\/tasks\/[^/]+\/tool-approvals$/.test(path)) return send([]);
    if (path.endsWith('/read')) return send({});
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language, appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (path === '/api/notifications/feed') return send({ items: url.searchParams.get('view') === 'later' ? [reminder] : [], next: null });
    if (path === '/api/notifications') return send({ items: [reminder], next: null, unread: 1 });
    if (path === '/api/notifications/delivery') return send({ revision: 1, modes: {}, timezone: 'Europe/Zurich', quiet_from: 22, quiet_until: 7, digest_hour: 8 });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (path === '/api/calendar/overview') return send([]);
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions'].includes(path)) return send([]);
    return send({});
  });
  const lines = async () => (await page.locator('.lk-made').allInnerTexts()).map(row => row.replace(/\n/g, ' | '));
  const wide = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  // The chips and the „Zurücknehmen“ buttons under a message: 32 px for the mouse (unchanged), 44 px where a finger is the pointer or the page is as narrow as a phone, like the other buttons of the page.
  const heights = () => page.evaluate(() => ({ coarse: matchMedia('(pointer: coarse)').matches, phone: innerWidth <= 760,
    all: [...document.querySelectorAll('.lk-made a, .lk-made button')].map(one => Math.round(one.getBoundingClientRect().height)) }));
  const fingers = async (name, shot) => {
    const mouse = await heights();
    assert(mouse.all.length >= 4, name + ': chips and buttons are there: ' + JSON.stringify(mouse));
    const want = mouse.coarse || mouse.phone ? 44 : 32;
    assert(mouse.all.every(high => high === want), name + ': ' + (mouse.coarse ? 'touch' : 'mouse') + ' view is ' + want + ' px: ' + JSON.stringify(mouse));
    if (mouse.coarse) return { [name + '-height']: mouse.all };
    const cdp = await page.context().newCDPSession(page);
    await cdp.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 1 });
    const finger = await heights();
    assert(finger.coarse && finger.all.length === mouse.all.length && finger.all.every(high => high === 44) && await wide() <= 0, name + ': under a finger 44 px, no overflow: ' + JSON.stringify(finger) + ' ' + await wide());
    if (shot) await page.screenshot({ path: shot });
    await cdp.send('Emulation.setTouchEmulationEnabled', { enabled: false });
    await cdp.detach();
    return { [name + '-height']: { mouse: mouse.all, finger: finger.all } };
  };
  const results = {};
  // The page of Mitteilungen with the reminder (not due yet: under „Später“), its block „In Chat & Meet“ open, for the pictures and the width.
  const notices = async name => {
    await page.goto(origin + '/?app=notifications');
    await page.getByRole('button', { name: language === 'en' ? 'Later' : 'Später', exact: true }).click();
    await page.getByRole('heading', { name: 'Angebot prüfen', exact: true }).waitFor({ timeout: 15000 });
    // One word for the thing: the chip under the message and the card on this page both say reminder.
    const kind = language === 'en' ? 'Reminder' : 'Erinnerung';
    const said = (await page.locator('.notification-intent').first().innerText()).split('\n')[0].trim();
    assert(said === kind, name + ' kind on the card: ' + said);
    await page.locator('.lk-in summary').click();
    await page.locator('.lk-in .lk-card').first().waitFor({ timeout: 8000 });
    assert(await wide() <= 0, name + ' notifications overflow ' + await wide());
    if (proof) await page.screenshot({ path: `${proof}/rueck-notifications-${name}.png` });
  };
  await page.evaluate(() => localStorage.setItem('lumen-appearance', 'glass'));
  for (const [label, size] of [['1440', { width: 1440, height: 900 }], ['375', { width: 375, height: 780 }]]) {
    const one = results[label] = {};
    barred = false; fill();
    await page.setViewportSize(size);
    await page.goto(origin + '/?app=chat&chat=' + moving);
    await page.getByText('Das Angebot brauche ich bis Freitag.').first().waitFor({ timeout: 15000 });
    await page.getByText('Erledigt: Nachricht senden · Bis Samstag, Ben!').waitFor({ timeout: 8000 });
    const shown = await lines();
    one.lines = shown;
    assert(shown.length === 2, 'two messages carry lines: ' + JSON.stringify(shown));
    // The chips lead back from the made things (the app, then the thing), the lines say what her yes did and what waits for it.
    assert(shown[0].startsWith('Erinnerung: Angebot prüfen | Kontakt: Mara Beispiel | '), 'chips of message 2: ' + shown[0]);
    assert(shown[0].endsWith('Erledigt: Markieren · Angebot | Zurücknehmen | Erledigt: Markieren · Kartons | Zurücknehmen | Zurückgenommen: Markieren · Alt | Erledigt: Nachricht senden · Bis Samstag, Ben! | Zurücknehmen | Erledigt: Gast einladen · Lea | Wartet auf deine Erlaubnis: Als „Terrasse“ markieren'), 'lines of message 2: ' + shown[0]);
    // Of what she may not read there is only the lock: no kind, no name.
    assert(shown[1] === 'Daraus wurde etwas angelegt, das hier nicht zu sehen ist', 'locked chip of message 3: ' + shown[1]);
    assert(await page.locator('.lk-made .locked').count() === 1, 'one lock');
    assert(await wide() <= 0, 'overflow ' + await wide());
    if (proof) await page.screenshot({ path: `${proof}/rueck-${label}-de-glass.png` });
    Object.assign(one, await fingers(label + '-de-glass', proof && `${proof}/rueck-${label}-de-glass-touch.png`));
    await notices(label + '-de-glass'); await page.goto(origin + '/?app=chat&chat=' + moving);
    await page.getByText('Erledigt: Nachricht senden · Bis Samstag, Ben!').waitFor({ timeout: 8000 });
    // Taking a mark back is the way of the run's own „Zurücknehmen“, for this mark only: the line says so and its button is gone,
    // the other mark of the run stands with its own.
    await page.getByRole('button', { name: 'Zurücknehmen: Markieren · Angebot', exact: true }).click();
    await page.getByText('Zurückgenommen: Markieren · Angebot', { exact: true }).waitFor({ timeout: 8000 });
    assert(taken.length === 1 && taken[0] === messages[1].id, 'only that mark taken back: ' + taken);
    assert(await page.getByRole('button', { name: 'Zurücknehmen: Markieren · Kartons', exact: true }).count() === 1, 'the other mark keeps its way back');
    assert(await page.getByRole('button', { name: 'Zurücknehmen: Markieren · Angebot', exact: true }).count() === 0, 'its own button is gone');
    // A message sent is withdrawn like any message of hers (with the same question); the line follows.
    await page.getByRole('button', { name: 'Zurücknehmen: Nachricht senden · Bis Samstag, Ben!', exact: true }).click();
    await page.getByRole('dialog').getByRole('button', { name: 'Zurücknehmen', exact: true }).click();
    await page.getByText('Zurückgenommen: Nachricht senden · Bis Samstag, Ben!', { exact: true }).waitFor({ timeout: 8000 });
    assert(withdrawn.length === 1 && withdrawn[0] === messages[3].id, 'message withdrawn: ' + withdrawn);
    // A window that may not read her conversations has no lines of cards.
    barred = true; fill();
    await page.goto(origin + '/?app=chat&chat=' + moving);
    await page.getByText('Das Angebot brauche ich bis Freitag.').first().waitFor({ timeout: 15000 });
    await page.waitForTimeout(400);
    assert(!(await lines()).join().includes('Nachricht senden'), 'no card line without the right');
    barred = false;
  }
  // Where the reminder lives: the chip opens Mitteilungen where it is (not due yet: „Später“), and the page leads back to the message.
  fill();
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(origin + '/?app=chat&chat=' + moving);
  await page.locator('.lk-made').getByText('Erinnerung: Angebot prüfen').click();
  await page.getByRole('heading', { name: 'Angebot prüfen', exact: true }).waitFor({ timeout: 15000 });
  assert(await page.getByRole('button', { name: 'Später', exact: true }).getAttribute('aria-pressed') === 'true', 'the page opens under „Später“');
  await page.getByText('In Chat & Meet').first().waitFor({ timeout: 8000 });
  await page.getByText('In Chat & Meet').first().click();
  await page.getByText(/daraus entstanden/).first().waitFor({ timeout: 8000 });
  assert((await page.locator('.lk-in').first().innerText()).includes('Gruppe Umzug Büro'), 'the reminder names the chat it came from');
  // English and the other theme, with pictures for the look.
  language = 'en';
  await page.evaluate(() => sessionStorage.setItem('test-language', 'en'));
  results.english = {};
  for (const theme of ['glass', 'midnight']) for (const size of [{ width: 1440, height: 900 }, { width: 375, height: 780 }]) {
    fill();
    await page.evaluate(value => localStorage.setItem('lumen-appearance', value), theme);
    await page.setViewportSize(size);
    await page.goto(origin + '/?app=chat&chat=' + moving);
    await page.getByText('Completed: Send message · Bis Samstag, Ben!').waitFor({ timeout: 15000 });
    const shown = await lines(), name = theme + '-' + size.width;
    results.english[name] = shown;
    assert(shown[0].startsWith('Reminder: Angebot prüfen | Contact: Mara Beispiel | ') && shown[0].endsWith('Completed: Mark · Angebot | Take back | Completed: Mark · Kartons | Take back | Taken back: Mark · Alt | Completed: Send message · Bis Samstag, Ben! | Take back | Completed: Invite guest · Lea | Waiting for your permission: Als „Terrasse“ markieren'), 'English lines: ' + shown[0]);
    assert(shown[1] === 'Something was made from this; it cannot be shown here', 'English lock: ' + shown[1]);
    assert(await wide() <= 0, name + ' overflow ' + await wide());
    if (proof) await page.screenshot({ path: `${proof}/rueck-${size.width}-en-${theme}.png` });
    Object.assign(results.english, await fingers(name, proof && `${proof}/rueck-${size.width}-en-${theme}-touch.png`));
    await notices(size.width + '-en-' + theme);
  }
  language = 'de';
  await page.evaluate(() => sessionStorage.setItem('test-language', 'de'));
  for (const size of [{ width: 1440, height: 900 }, { width: 375, height: 780 }]) {
    fill();
    await page.evaluate(() => localStorage.setItem('lumen-appearance', 'midnight'));
    await page.setViewportSize(size);
    await page.goto(origin + '/?app=chat&chat=' + moving);
    await page.getByText('Erledigt: Nachricht senden · Bis Samstag, Ben!').waitFor({ timeout: 15000 });
    assert(await wide() <= 0, 'German Midnight overflow');
    if (proof) await page.screenshot({ path: `${proof}/rueck-${size.width}-de-midnight.png` });
    await notices(size.width + '-de-midnight');
  }
  assert(errors.length === 0, 'page errors: ' + errors.join(' | '));
  return results;
}
