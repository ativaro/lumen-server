async (page, screenshot) => {
  // The card of a meeting set for a time says who is coming and takes "Ich komme" or "Ich komme nicht": counts, the names
  // behind them, two buttons that say which is pressed, the keyboard, the time sent back as it was read, a refusal that
  // brings the new time, a calendar that could not follow. Before the reminder minute every way to the meeting ends at
  // this card; from then on at the entrance. Who set it has no buttons, and none are there once it began. German and
  // English, 1440 and 390 px, dark and light. Mocked API, no server: the server's part is in
  // tests/test_chat_meeting_answers.py.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [], other = [];
  const person = (id, name) => ({ id: '40000000-0000-4000-8000-00000000000' + id, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + id, admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben'), cleo = person(3, 'Cleo');
  const chat = '60000000-0000-4000-8000-000000000001', id = '80000000-0000-4000-8000-000000000001', names = { [anna.id]: 'Anna', [ben.id]: 'Ben', [cleo.id]: 'Cleo' };
  const members = [anna, ben, cleo].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0 }));
  const head = { id: chat, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, unread: 0, members, last: null };
  const address = '/?app=chat&chat=' + chat + '&meeting=' + id;
  // The server's side, as far as the page can see it.
  let me = ben, meeting = null, notice = null, refuse = false, fails = false;
  const sent = [];
  const set = (ahead, extra = {}) => ({ id, chat, title: 'Quittenernte', starts: new Date(Date.now() + ahead).toISOString().replace('Z', '123+00:00'), created: new Date().toISOString(), by: anna.id, host: me === anna, key: id, script: false, ring: null, date: null, answers: { coming: [anna.id], not: [], open: [ben.id, cleo.id] }, ...extra });
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => { try { localStorage.setItem('lumen-language', sessionStorage.getItem('test-language') || 'de'); localStorage.setItem('lumen-appearance', sessionStorage.getItem('test-theme') || 'glass'); } catch {} });
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const send = (json, status = 200) => route.fulfill({ status, json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: me, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [head], names });
    if (path === '/api/chats/' + chat && method === 'GET') return send({ ...head, admin: me === anna, messages: [], marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: [] });
    if (path === '/api/meetings') {
      if (!meeting) return send({ on: true, meetings: [] });
      const wait = Math.ceil((Date.parse(meeting.starts) - Date.now()) / 1000);
      return send({ on: true, meetings: [{ ...meeting, begins_in: wait, ends_in: wait + 1800, waits: wait > 60, on: wait <= 0 }] });
    }
    if (path === '/api/meetings/' + id + '/answer' && method === 'POST') {
      const body = request.postDataJSON();
      sent.push(body);
      if (refuse) {
        meeting = set(48 * 3600000);
        return send({ detail: 'Die Besprechung wurde verschoben. Sieh dir die neue Zeit an und antworte dann.' }, 409);
      }
      for (const side of ['coming', 'not', 'open']) meeting.answers[side] = meeting.answers[side].filter(person => person !== me.id);
      meeting.answers[body.coming ? 'coming' : 'not'].push(me.id);
      return send(fails ? { id, calendar_failed: true } : { id });
    }
    if (path === '/api/notifications/feed') return send({ items: notice ? [notice] : [], next: null });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: {}, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (path === '/api/inbox/preferences') return send({ revision: 1, week_start: 'monday' });
    if (path === '/api/inbox/accounts') return send([]);
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions', '/api/acts'].includes(path)) return send([]);
    if (method !== 'GET') other.push(method + ' ' + path);
    return send({});
  });
  const wide = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const words = {
    de: { yes: 'Ich komme', no: 'Ich komme nicht', group: 'Deine Antwort', counts: (a, b, c) => `Kommt: ${a} · Nicht: ${b} · Offen: ${c}`,
      coming: 'Kommt: Anna', open: 'Offen: Ben, Cleo', moved: 'Die Besprechung wurde verschoben.', calendar: 'Deine Antwort gilt. Der Kalendereintrag hat nicht geklappt.',
      declined: 'Ben kommt nicht zur Besprechung in „Gartenhaus“', see: 'Öffnen' },
    en: { yes: 'I’m coming', no: 'I’m not coming', group: 'Your answer', counts: (a, b, c) => `Coming: ${a} · Not coming: ${b} · No answer: ${c}`,
      coming: 'Coming: Anna', open: 'No answer: Ben, Cleo', moved: 'The meeting was moved.', calendar: 'Your answer counts. The calendar entry could not be changed.',
      declined: 'Ben isn’t coming to the meeting in “Gartenhaus”', see: 'Open' },
  };
  const results = {};
  for (const [language, theme] of [['de', 'glass'], ['en', 'atelier'], ['de', 'atelier'], ['en', 'glass']]) {
    const w = words[language];
    await page.evaluate(([l, t]) => { sessionStorage.setItem('test-language', l); sessionStorage.setItem('test-theme', t); }, [language, theme]);
    for (const [label, size] of [['1440', { width: 1440, height: 900 }], ['390', { width: 390, height: 780 }]]) {
      const name = language + '-' + theme + '-' + label, one = results[name] = {};
      me = ben; refuse = false; fails = false; sent.length = 0; notice = null;
      meeting = set(24 * 3600000);
      await page.setViewportSize(size);
      await page.goto(origin + '/?app=chat&chat=' + chat);
      const card = page.locator('.ch-meeting');
      await card.waitFor();
      const summary = card.locator('summary'), group = card.getByRole('group', { name: w.group, exact: true });
      const yes = group.getByRole('button', { name: w.yes, exact: true }), no = group.getByRole('button', { name: w.no, exact: true });
      await summary.filter({ hasText: w.counts(1, 0, 2) }).waitFor();
      assert(await yes.getAttribute('aria-pressed') === 'false' && await no.getAttribute('aria-pressed') === 'false', 'Not answered: neither is pressed');
      await summary.click();
      await card.getByText(w.coming, { exact: true }).waitFor();
      await card.getByText(w.open, { exact: true }).waitFor();
      one.names = true;
      // The keyboard: from the counts to the two buttons, one after the other.
      await summary.focus();
      await page.keyboard.press('Tab');
      assert(await yes.evaluate(node => node === document.activeElement), 'Tab leads from the counts to "Ich komme"');
      await page.keyboard.press('Tab');
      assert(await no.evaluate(node => node === document.activeElement), 'and on to "Ich komme nicht"');
      const starts = meeting.starts;
      await page.keyboard.press('Enter');
      await summary.filter({ hasText: w.counts(1, 1, 1) }).waitFor();
      assert(await no.getAttribute('aria-pressed') === 'true' && await yes.getAttribute('aria-pressed') === 'false', 'Her answer is the pressed one');
      assert(JSON.stringify(sent) === JSON.stringify([{ coming: false, starts }]), 'The time goes back as it was read: ' + JSON.stringify(sent));
      // She changes it.
      await yes.click();
      await summary.filter({ hasText: w.counts(2, 0, 1) }).waitFor();
      assert(await yes.getAttribute('aria-pressed') === 'true' && await no.getAttribute('aria-pressed') === 'false', 'and changes until it begins');
      assert(await wide() <= 0, 'The card does not scroll sideways');
      await page.mouse.move(0, 0);
      await page.waitForTimeout(600);
      await screenshot?.('card-' + name);
      one.answers = true;
      fails = true;
      await no.click();
      await card.getByRole('status').filter({ hasText: w.calendar }).waitFor();
      fails = false;
      one.calendar = true;
      // Moved meanwhile: refused, and the card shows the new time.
      const before = await card.innerText();
      refuse = true;
      await yes.click();
      await page.getByRole('alert').filter({ hasText: w.moved }).waitFor();
      await summary.filter({ hasText: w.counts(1, 0, 2) }).waitFor();
      assert(await card.innerText() !== before && await yes.getAttribute('aria-pressed') === 'false' && await no.getAttribute('aria-pressed') === 'false', 'The refusal brings the meeting as it stands now');
      await page.mouse.move(0, 0);
      await page.waitForTimeout(600);
      await screenshot?.('moved-' + name);
      refuse = false;
      one.moved = true;
      // Before the reminder minute the way ends at the card: from the address and from the Mitteilung.
      await page.goto(origin + address);
      await card.waitFor();
      await page.waitForTimeout(700);
      assert(!await page.locator('.mt-before').count(), 'Before it, no entrance');
      one.early = true;
      // In the minute before, at the entrance.
      meeting = set(30000);
      await page.goto(origin + address);
      await page.locator('.mt-before').waitFor({ timeout: 10000 });
      one.entrance = true;
      // Once it began, no buttons; who set it never has any.
      meeting = set(-60000);
      await page.goto(origin + '/?app=chat&chat=' + chat);
      await card.waitFor();
      await summary.waitFor();
      assert(!await group.count(), 'No answering once it began');
      me = anna;
      meeting = set(24 * 3600000);
      await page.goto(origin + '/?app=chat&chat=' + chat);
      await card.waitFor();
      await summary.filter({ hasText: w.counts(1, 0, 2) }).waitFor();
      assert(!await group.count(), 'Who set it has no answer buttons');
      one.organizer = true;
      // The word that somebody is not coming: said in her language, the meeting's title as it was written.
      notice = { id: 9, title: 'Ben kommt nicht zur Besprechung in „Gartenhaus“', body: 'Von Quitten und Äpfeln', source_key: 'meeting:' + id, created: new Date().toISOString(), kind: 'message',
        origin: { kind: 'chat', id: chat, meeting: id, declined: ben.id }, read: false, archived: false, resolved: false, snoozed_until: null, state_revision: 1, attention: false, proactive: false };
      await page.goto(origin + '/?app=notifications');
      await page.getByText(w.declined).first().waitFor();
      assert(await page.getByText('Von Quitten und Äpfeln', { exact: true }).count(), 'The title of the meeting stays as it was written');
      await screenshot?.('notice-' + name);
      await page.getByRole('button', { name: w.see, exact: true }).last().click();
      await card.waitFor();
      await page.waitForTimeout(700);
      assert(!await page.locator('.mt-before').count(), 'It opens the chat with the card, not the entrance');
      one.notice = true;
    }
  }
  assert(!errors.length, 'No page errors: ' + errors.join('; '));
  assert(!other.length, 'No other writes: ' + other.join('; '));
  return results;
}
