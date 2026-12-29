async (page, screenshot) => {
  // A meeting that repeats („jeden Montag“): „Besprechung ansetzen“ with „Wiederholung“ (the calendar's own control) names
  // the first time and sends the rule with the browser's zone; the card says how often; „Absagen“ asks for one time (by
  // its date, the next one filled in) or all still to come; a link of the series opens the time that counts; a meeting
  // held once stays as it was; the word that a time is off reads in her language. German and English, 1440 and 390 px,
  // dark and light. Mocked API, no server: the server's part is in tests/test_chat_meeting_series.py.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [], other = [];
  const person = (id, name) => ({ id: '40000000-0000-4000-8000-00000000000' + id, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + id, admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben');
  const chat = '60000000-0000-4000-8000-000000000001', series = '80000000-0000-4000-8000-000000000001', later = '80000000-0000-4000-8000-000000000002';
  const names = { [anna.id]: 'Anna', [ben.id]: 'Ben' }, members = [anna, ben].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0 }));
  const head = { id: chat, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, unread: 0, members, last: null };
  let meeting = null, notice = null;
  const sent = [];
  const zone = await page.evaluate(() => Intl.DateTimeFormat().resolvedOptions().timeZone);
  const set = (starts, extra = {}) => ({ id: series, chat, title: 'Wochenstart', starts, created: new Date().toISOString(), by: anna.id, host: true, key: series, script: false, ring: null, date: null, answers: { coming: [anna.id], not: [], open: [ben.id] }, series, repeat: 'weekly', recurrence: { interval: 1, weekdays: [], count: null, until: null }, zone, ...extra });
  const one = () => ({ ...set(new Date(Date.now() + 86400000).toISOString()), series: null, repeat: null, recurrence: null, zone: null });
  page.on('pageerror', e => errors.push(e.message));
  // What is copied is kept for the checks.
  await page.addInitScript(() => Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: async text => { window.copied = text; } } }));
  await page.addInitScript(() => { try { localStorage.setItem('lumen-language', sessionStorage.getItem('test-language') || 'de'); localStorage.setItem('lumen-appearance', sessionStorage.getItem('test-theme') || 'glass'); } catch {} });
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const send = (json, status = 200) => route.fulfill({ status, json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [head], names });
    if (path === '/api/chats/' + chat && method === 'GET') return send({ ...head, admin: true, messages: [], marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: [] });
    if (path === '/api/meetings') {
      if (!meeting) return send({ on: true, meetings: [] });
      const wait = Math.ceil((Date.parse(meeting.starts) - Date.now()) / 1000);
      return send({ on: true, meetings: [{ ...meeting, begins_in: wait, ends_in: wait + 1800, waits: wait > 60, on: wait <= 0 }] });
    }
    if (path === '/api/chats/' + chat + '/meetings' && method === 'POST') {
      const body = request.postDataJSON();
      sent.push(body);
      meeting = set(body.starts, { repeat: body.repeat ?? null, recurrence: body.recurrence ?? null, series: body.repeat ? series : null });
      return send({ id: series });
    }
    if (path.startsWith('/api/meetings/') && path.endsWith('/end') && method === 'POST') {
      sent.push(request.postDataJSON());
      return send({ id: series, closed: true });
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
    de: { plan: 'Besprechung ansetzen', set: 'Ansetzen', repeat: 'Wiederholung', every: 'Alle', mo: 'Mo', we: 'Mi', first: 'Das erste Mal:', monday: 'Montag',
      weekly: 'wöchentlich', fortnightly: 'alle 2 Wochen', off: 'Absagen', once: 'Nur ein Mal', all: 'Alle künftigen', date: 'Am',
      told: 'Besprechung in „Gartenhaus“ fällt aus', body: 'findet sie nicht statt.', full: 'wöchentlich: Mo, Mi, 10 Mal', until: 'Mo, bis 31.03.2031', invitation: 'Einladung kopieren', link: 'Gastlink kopieren', everyTime: 'zu jedem Mal', removed: 'kommt damit weiter hinein, bis du ihn erneuerst: in der Besprechung unter „Personen“ mit „Link erneuern“.', begun: 'Dieses Mal hat schon begonnen; es wird nur beendet.', others: 'sofern sie den Chat nicht stumm geschaltet haben' },
    en: { plan: 'Schedule a meeting', set: 'Schedule', repeat: 'Repeat', every: 'All', mo: 'Mon', we: 'Wed', first: 'First time:', monday: 'Montag',
      weekly: 'weekly', fortnightly: 'every 2 weeks', off: 'Cancel meeting', once: 'One time only', all: 'All future ones', date: 'On',
      told: 'The meeting in “Gartenhaus” is called off', body: 'It does not take place on', full: 'weekly: Mon, Wed, 10 times', until: 'Mon, until ', invitation: 'Copy invitation', link: 'Copy guest link', everyTime: 'every time', removed: 'still gets in with it until you renew it: in the meeting, under “People”, with “Renew link”.', begun: 'This time has already begun; it is only ended.', others: 'unless they muted the chat' },
  };
  // Dates and weekdays follow the browser's language (de-CH here), whatever the interface speaks.
  // A Wednesday and the Mondays after it, well ahead of any run.
  const year = new Date().getFullYear() + 1, march = new Date(year, 2, 1);
  const wednesday = new Date(year, 2, 1 + (3 - march.getDay() + 7) % 7);
  const pad = number => String(number).padStart(2, '0'), day = date => `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
  const after = days => { const date = new Date(wednesday); date.setDate(date.getDate() + days); return date; };
  const results = {}, failed = [];
  const part = async (name, run) => { try { await run(); } catch (error) { failed.push(name + ': ' + String(error.message).split('\n')[0]); } };
  // The card of a time that is on, and its „Absagen“.
  const began = new Date(Date.now() - 60000);
  for (const [language, theme] of [['de', 'glass'], ['en', 'atelier'], ['de', 'atelier'], ['en', 'glass']]) {
    const w = words[language];
    await page.evaluate(([l, t]) => { sessionStorage.setItem('test-language', l); sessionStorage.setItem('test-theme', t); }, [language, theme]);
    for (const [label, size] of [['1440', { width: 1440, height: 900 }], ['390', { width: 390, height: 780 }]]) {
      const name = language + '-' + theme + '-' + label, done = results[name] = {};
      meeting = null; notice = null; sent.length = 0;
      await page.setViewportSize(size);
      await page.goto(origin + '/?app=chat&chat=' + chat);
      const plan = page.getByRole('button', { name: w.plan, exact: true }).first();
      await page.locator('.ch-head').waitFor();
      // A narrow header has no room for it: it is in the chat's info too.
      if (!(await plan.isVisible())) await page.locator('.ch-who').click();
      await plan.click();
      const dialog = page.getByRole('dialog');
      await dialog.waitFor();
      await dialog.getByRole('textbox').first().fill('Wochenstart');
      await dialog.locator('input[name=starts]').fill(day(wednesday) + 'T09:00');
      const repeat = dialog.locator('label.ch-field select');
      assert((await repeat.locator('..').innerText()).startsWith(w.repeat), 'Labelled: ' + await repeat.locator('..').innerText());
      await repeat.selectOption('weekly');
      const first = dialog.getByRole('status').filter({ hasText: w.first });
      // Mondays instead of the Wednesday entered: the first time is the Monday after it, and the dialog says that day.
      await dialog.getByRole('checkbox', { name: w.mo, exact: true }).check();
      await dialog.getByRole('checkbox', { name: w.we, exact: true }).uncheck();
      await first.filter({ hasText: w.monday }).waitFor();
      assert((await first.innerText()).includes(String(after(5).getDate())), 'The Monday after: ' + await first.innerText());
      const interval = dialog.getByRole('spinbutton').first();
      await interval.fill('2');
      await first.filter({ hasText: String(after(12).getDate()) }).waitFor();
      done.first = true;
      assert(await wide() <= 0, 'The page does not scroll sideways');
      assert(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth), 'nor the dialog');
      await page.mouse.move(0, 0);
      await page.waitForTimeout(400);
      await screenshot?.('plan-' + name);
      await dialog.getByRole('button', { name: w.set, exact: true }).click();
      await dialog.waitFor({ state: 'detached' });
      const body = sent[0];
      assert(body.repeat === 'weekly' && body.timezone === zone && JSON.stringify(body.recurrence) === JSON.stringify({ interval: 2, weekdays: [0], count: null, until: null }),
        'The rule goes with the browser’s zone: ' + JSON.stringify(body));
      const closing = page.locator('.ch-close');
      if (await closing.isVisible().catch(() => false)) await closing.click();
      const card = page.locator('.ch-meeting');
      await card.getByText(w.fortnightly).waitFor();
      meeting = set(after(5).toISOString());
      await page.goto(origin + '/?app=chat&chat=' + chat);
      await card.getByText(w.weekly).waitFor();
      assert(await wide() <= 0, 'The card does not scroll sideways');
      await page.mouse.move(0, 0);
      await page.waitForTimeout(400);
      await screenshot?.('card-' + name);
      done.card = true;
      // One time: its date is filled in.
      sent.length = 0;
      await card.getByRole('button', { name: w.off, exact: true }).click();
      await dialog.waitFor();
      assert(await dialog.locator('input[name=day]').inputValue() === day(after(5)), 'The next time is filled in: ' + await dialog.locator('input[name=day]').inputValue());
      assert(await dialog.getByRole('radio', { name: w.once, exact: true }).isChecked(), 'One time is the choice at first');
      await page.mouse.move(0, 0);
      await page.waitForTimeout(400);
      await screenshot?.('off-' + name);
      await dialog.locator('input[name=day]').fill(day(after(19)));
      await dialog.getByRole('button', { name: w.off, exact: true }).click();
      await dialog.waitFor({ state: 'detached' });
      assert(JSON.stringify(sent) === JSON.stringify([{ scope: 'once', day: day(after(19)) }]), 'One time by its date: ' + JSON.stringify(sent));
      // All, by keyboard.
      sent.length = 0;
      await card.getByRole('button', { name: w.off, exact: true }).click();
      await dialog.getByRole('radio', { name: w.once, exact: true }).focus();
      await page.keyboard.press('ArrowDown');
      assert(await dialog.getByRole('radio', { name: w.all, exact: true }).isChecked(), 'The arrows go between the two');
      await page.keyboard.press('Enter');
      await dialog.waitFor({ state: 'detached' });
      assert(JSON.stringify(sent) === JSON.stringify([{ scope: 'all' }]), 'All still to come: ' + JSON.stringify(sent));
      done.off = true;
      // A link of the series (its Termin, an older Mitteilung) leads to the time that counts now.
      meeting = set(new Date(Date.now() + 30000).toISOString(), { id: later });
      await page.goto(origin + '/?app=chat&chat=' + chat + '&meeting=' + series);
      await page.locator('.mt-before').waitFor({ timeout: 10000 });
      done.arrive = true;
      // A meeting held once says nothing of it, and „Absagen“ is as it was.
      meeting = one();
      sent.length = 0;
      await page.goto(origin + '/?app=chat&chat=' + chat);
      await card.waitFor();
      assert(!(await card.innerText()).includes(w.weekly), 'No cadence on one held once');
      await card.getByRole('button', { name: w.off, exact: true }).click();
      await dialog.waitFor();
      assert(!await dialog.getByRole('radio').count(), 'No choice of times');
      await dialog.getByRole('button', { name: w.off, exact: true }).click();
      await dialog.waitFor({ state: 'detached' });
      assert(JSON.stringify(sent) === JSON.stringify([{}]), 'As before: ' + JSON.stringify(sent));
      done.once = true;
      notice = { id: 9, title: 'Besprechung in „Gartenhaus“ fällt aus', body: `Am ${pad(after(5).getDate())}.03.${year} um 09:00 findet sie nicht statt.`, source_key: `meeting:${series}:${day(after(5))}`, created: new Date().toISOString(), kind: 'message',
        origin: { kind: 'chat', id: chat, meeting: series, skipped: day(after(5)) }, read: false, archived: false, resolved: false, snoozed_until: null, state_revision: 1, attention: false, proactive: false };
      await page.goto(origin + '/?app=notifications');
      await page.getByText(w.told).first().waitFor();
      assert(await page.getByText(w.body).count(), 'What is off reads in her language');
      await screenshot?.('notice-' + name);
      done.notice = true;
      const absagen = async extra => {
        meeting = set(began.toISOString(), extra);
        sent.length = 0;
        await page.goto(origin + '/?app=chat&chat=' + chat);
        await page.locator('.ch-meeting').getByRole('button', { name: w.off, exact: true }).click({ timeout: 5000 });
        await page.getByRole('dialog').waitFor({ timeout: 5000 });
        return page.getByRole('dialog');
      };
      // All future ones called off: the one that is on still has its series, and „Absagen“ only ends it.
      await part(name + ' all called off', async () => {
        const open = await absagen({ repeat: null, recurrence: null, zone: null });
        assert(!await open.getByRole('radio').count(), 'No choice of times');
        await open.getByRole('button', { name: w.off, exact: true }).click();
        await open.waitFor({ state: 'detached', timeout: 5000 });
        assert(JSON.stringify(sent) === JSON.stringify([{}]), 'It is ended: ' + JSON.stringify(sent));
      });
      await part(name + ' who is told', async () => {
        // Who muted the chat is not told, and the dialog says so.
        meeting = set(after(5).toISOString());
        await page.goto(origin + '/?app=chat&chat=' + chat);
        await page.locator('.ch-meeting').getByRole('button', { name: w.off, exact: true }).click({ timeout: 5000 });
        const open = page.getByRole('dialog');
        await open.waitFor({ timeout: 5000 });
        assert((await open.innerText()).includes(w.others), 'Who is told: ' + await open.innerText());
      });
      await part(name + ' the one that is on', async () => {
        // Its own day is offered, even where a later time is known, and the dialog says that it is only ended.
        const open = await absagen({ next: after(12).toISOString() }), date = open.locator('input[name=day]');
        const there = new Intl.DateTimeFormat('en-CA', { timeZone: zone }).format(began);
        assert(await date.inputValue() === there, 'The card’s own day: ' + await date.inputValue());
        assert((await open.innerText()).includes(w.begun), 'This one has begun: ' + await open.innerText());
        await screenshot?.('begun-' + name);
        await date.fill(day(after(19)));
        assert(!(await open.innerText()).includes(w.begun) && (await open.innerText()).includes(w.others), 'Another day is called off');
        await open.getByRole('button', { name: w.off, exact: true }).click();
        await open.waitFor({ state: 'detached', timeout: 5000 });
        assert(JSON.stringify(sent) === JSON.stringify([{ scope: 'once', day: day(after(19)) }]), 'By its date: ' + JSON.stringify(sent));
      });
      await part(name + ' the date', async () => {
        // A date is asked for one time only, from the card’s day on, in the zone the series is kept in.
        meeting = set(after(5).toISOString(), { zone: 'Pacific/Auckland' });
        await page.goto(origin + '/?app=chat&chat=' + chat);
        await page.locator('.ch-meeting').getByRole('button', { name: w.off, exact: true }).click({ timeout: 5000 });
        const open = page.getByRole('dialog'), date = open.locator('input[name=day]');
        await open.waitFor({ timeout: 5000 });
        assert((await open.innerText()).includes('(Pacific/Auckland)'), 'The zone of the date: ' + await open.innerText());
        const first = new Intl.DateTimeFormat('en-CA', { timeZone: 'Pacific/Auckland' }).format(after(5));
        assert(await date.getAttribute('min') === first, 'Nothing before the card’s day: ' + await date.getAttribute('min'));
        await open.getByRole('radio', { name: w.all, exact: true }).check();
        assert(await date.isDisabled(), 'No date for all future ones');
        await open.getByRole('radio', { name: w.once, exact: true }).check();
        assert(await date.isEnabled(), 'and one again for one time');
      });
      // The guest link of a repeating one is for every time, and what says it was copied says so.
      await part(name + ' the guest link', async () => {
        meeting = set(after(5).toISOString());
        await page.goto(origin + '/?app=chat&chat=' + chat);
        const shown = page.locator('.ch-meeting');
        await shown.getByRole('button', { name: w.link, exact: true }).click({ timeout: 5000 });
        await shown.getByRole('status').filter({ hasText: w.everyTime }).waitFor({ timeout: 5000 });
      });
      // On which days and until when, on the card and in the invitation, also for who has no account.
      await part(name + ' days and end', async () => {
        meeting = set(after(5).toISOString(), { recurrence: { interval: 1, weekdays: [0, 2], count: 10, until: null } });
        await page.goto(origin + '/?app=chat&chat=' + chat);
        const shown = page.locator('.ch-meeting');
        await shown.getByText(w.full).waitFor({ timeout: 5000 });
        await shown.getByRole('button', { name: w.invitation, exact: true }).click({ timeout: 5000 });
        await page.waitForFunction(full => window.copied?.includes(full), w.full, { timeout: 5000 });
        meeting = set(after(5).toISOString(), { recurrence: { interval: 1, weekdays: [0], count: null, until: '2031-03-31' } });
        await page.goto(origin + '/?app=chat&chat=' + chat);
        await shown.getByText(w.until).waitFor({ timeout: 5000 });
      });
      // Who is removed keeps the guest link of a repeating one: said where she removes, and only with such a series.
      await part(name + ' who is removed', async () => {
        for (const repeating of [true, false]) {
          meeting = repeating ? set(after(5).toISOString()) : one();
          await page.goto(origin + '/?app=chat&chat=' + chat);
          await page.locator('.ch-meeting').waitFor({ timeout: 5000 });
          await page.locator('.ch-who').click();
          const info = page.locator('.ch-members').first().locator('..');
          await info.locator('.ch-members').first().waitFor({ timeout: 5000 });
          assert((await info.innerText()).includes(w.removed) === repeating, (repeating ? 'Said: ' : 'Not said: ') + await info.innerText());
          if (repeating) await screenshot?.('removed-' + name);
        }
      });
      // --- parts end
    }
  }
  assert(!failed.length, failed.length + ' parts fail\n' + failed.join('\n'));
  assert(!errors.length, 'No page errors: ' + errors.join('; '));
  assert(!other.length, 'No other writes: ' + other.join('; '));
  return results;
}
