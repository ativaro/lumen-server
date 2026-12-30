async (page, screenshot) => {
  // A meeting set for a time is a Termin in the calendar of the chat's members: setting it shows "Termin im Kalender" on
  // the meeting's card, that leads to the Termin, and the Termin leads back to the meeting ("Besprechung öffnen"). Calling
  // the meeting off takes both away. German and English, 1280 and 375 px. At its time the card of a set meeting turns to
  // "hat begonnen" by itself with "Beitreten" as main button, and each way from the Mitteilung about it leads to the
  // entrance (1440 and 390 px). Mocked API, no server: the server's part (who gets a Termin, when it goes, the reminder,
  // who is told at its time) is in tests/test_chat_meeting_dates.py.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [], other = [], sent = [];
  const person = (id, name) => ({ id: '40000000-0000-4000-8000-00000000000' + id, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + id, admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben');
  const chat = '60000000-0000-4000-8000-000000000001', calendar = '61000000-0000-4000-8000-000000000001', names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const members = [anna, ben].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0 }));
  const head = { id: chat, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, unread: 0, members, last: null };
  // The server's side of it, as far as the page can see: one meeting with Anna's Termin, until it is called off.
  let meeting = null, termin = null, notice = null;
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(theme => { try { localStorage.setItem('lumen-language', sessionStorage.getItem('test-language') || 'de'); if (theme) localStorage.setItem('lumen-appearance', theme); } catch {} }, process.env.THEME || '');
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const send = (json, status = 200) => route.fulfill({ status, json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [head], names });
    if (path === '/api/chats/' + chat && method === 'GET') return send({ ...head, admin: true, messages: [], marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: [] });
    if (path === '/api/meetings') return send({ on: true, meetings: meeting ? [{ ...meeting, begins_in: Math.ceil((Date.parse(meeting.starts) - Date.now()) / 1000), date: termin ? { calendar, event: termin.id } : null }] : [] });
    if (path === '/api/chats/' + chat + '/meetings' && method === 'POST') {
      const body = request.postDataJSON();
      sent.push(body);
      meeting = { id: '80000000-0000-4000-8000-000000000001', chat, title: body.title, starts: body.starts, created: new Date().toISOString(), by: anna.id, host: true, key: body.key, script: false, ring: null };
      const start = new Date(body.starts);
      termin = { id: '81000000-0000-4000-8000-000000000001', calendar_id: calendar, title: body.title || 'Besprechung', description: 'Besprechung in „Gartenhaus“. Angesetzt von Anna.',
        start: start.toISOString(), end: new Date(+start + 30 * 60000).toISOString(), location: '', repeat: 'none', timezone: 'Europe/Zurich', reminder_minutes: 1, attendees: [], revision: 1,
        meeting: { chat, id: meeting.id }, can_move_meeting: true };
      if (page.viewportSize().width === 1280) return send({ id: meeting.id });
      return send({ id: meeting.id, calendar_failed: ['Ben'] });
    }
    if (path === '/api/meetings/80000000-0000-4000-8000-000000000001/end' && method === 'POST') { meeting = null; termin = null; return send({}); }
    // The calendar, as the server's calendar API gives it.
    if (path === '/api/calendar/overview' || path === '/api/calendar/local') return send([{ id: calendar, title: 'Kalender', role: 'owner', owner_name: 'Anna', revision: 1, archived: false }]);
    if (path === '/api/calendar/search') return send({ items: termin ? [termin] : [], next: null, total: termin ? 1 : 0 });
    if (path === '/api/calendar/view/' + calendar + '/events' && method === 'GET') return send({ items: termin ? [termin] : [], next: null });
    if (termin && path === '/api/calendar/view/' + calendar + '/events/' + termin.id && method === 'GET') return send(termin);
    if (path === '/api/inbox/preferences/calendar') return send({ view: 'month', visible: null, colors: {}, event_styles: {}, week_start: 'monday', notify_calendar: true, revision: 1 });
    if (path === '/api/inbox/preferences') return send({ revision: 1, week_start: 'monday', calendar: { view: 'month', visible: null, colors: {}, event_styles: {} } });
    if (path === '/api/calendar/proposals' || path === '/api/calendar/accounts' || path === '/api/inbox/accounts' || path === '/api/inbox/recipients') return send([]);
    if (path === '/api/notifications/feed') return send({ items: notice ? [notice] : [], next: null });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions', '/api/acts'].includes(path)) return send([]);
    if (method !== 'GET') other.push(method + ' ' + path);
    return send({});
  });
  const wide = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const words = {
    de: { plan: 'Besprechung ansetzen', set: 'Ansetzen', hint: 'Die Einladung erscheint im Chat. Falls ein Kalendereintrag fehlt, erfährst du es hier.', link: 'Termin im Kalender', back: 'Besprechung öffnen',
      off: 'Absagen', ask: 'Besprechung absagen?', gone: 'auch der Termin im Kalender', title: 'Quittenernte', notice: 'Dieser Termin gehört zu einer Besprechung im Chat.',
      join: 'Beitreten', begun: 'hat begonnen', told: 'Besprechung in „Gartenhaus“ hat begonnen', see: 'Öffnen' },
    en: { plan: 'Schedule a meeting', set: 'Schedule', hint: 'The invitation appears in the chat. You’ll see here if any calendar event could not be added.', link: 'Event in the calendar', back: 'Open meeting',
      off: 'Cancel meeting', ask: 'Cancel the meeting?', gone: 'the event in the calendar too', title: 'Quince harvest', notice: 'This event belongs to a meeting in the chat.',
      join: 'Join', begun: 'has started', told: 'The meeting in “Gartenhaus” has started', see: 'Open' },
  };
  const results = {};
  for (const language of ['de', 'en']) {
    const w = words[language];
    await page.evaluate(value => sessionStorage.setItem('test-language', value), language);
    // With BILDER set (the pictures of the Panorama comparison) also 1440.
    for (const [label, size] of [['1280', { width: 1280, height: 860 }], ['375', { width: 375, height: 780 }], ...(process.env.BILDER ? [['1440', { width: 1440, height: 900 }]] : [])]) {
      const one = results[language + '-' + label] = {};
      meeting = null; termin = null; sent.length = 0;
      await page.setViewportSize(size);
      await page.goto(origin + '/?app=chat&chat=' + chat);
      // 1. Setting it: the dialog says the Termin, the card shows it.
      // A narrow header has no room for it: it is in the chat's info too.
      const plan = page.getByRole('button', { name: w.plan, exact: true }).first();
      await page.locator('.ch-head').waitFor();
      if (!(await plan.isVisible())) await page.locator('.ch-who').click();
      await plan.click();
      const dialog = page.getByRole('dialog');
      await dialog.waitFor();
      assert((await dialog.innerText()).includes(w.hint), 'The dialog explains calendar feedback: ' + await dialog.innerText());
      await dialog.getByRole('textbox').first().fill(w.title);
      // Late today, so it stands in the month the calendar opens with on any day of the year and has not begun whenever this runs (the mock takes any time).
      const day = new Date(), pad = number => String(number).padStart(2, '0');
      await dialog.locator('input[name=starts]').fill(`${day.getFullYear()}-${pad(day.getMonth() + 1)}-${pad(day.getDate())}T23:59`);
      await dialog.getByRole('button', { name: w.set, exact: true }).click();
      if (size.width === 1280) await dialog.waitFor({ state: 'detached', timeout: 4000 });
      else {
        const failed = language === 'de'
          ? 'Die Einladung ist im Chat angekommen. Bei Ben hat der Kalendereintrag nicht geklappt.'
          : 'The invitation arrived in the chat. The calendar event could not be added for Ben.';
        await dialog.getByRole('status').filter({ hasText: failed }).waitFor({ timeout: 3000 });
        assert(!await dialog.locator('form').count() && sent.length === 1, 'invited again or still offering to submit');
        await screenshot?.('calendar-' + language + '-' + label);
        await dialog.getByRole('button', { name: language === 'de' ? 'Schließen' : 'Close', exact: true }).click();
      }
      // On a phone the info covers the chat: closed, it shows the card.
      const closing = page.locator('.ch-close');
      if (await closing.isVisible().catch(() => false)) await closing.click();
      const card = page.locator('.ch-meeting');
      await card.waitFor();
      assert(sent.length === 1 && sent[0].title === w.title && !!sent[0].starts, 'The meeting was sent once with title and time');
      const hint = card.getByRole('button', { name: w.link });
      await hint.waitFor();
      assert(await hint.isVisible(), 'The card shows that a Termin stands in the calendar');
      one.card = true;
      await page.lumenShot?.(language + '-' + label + '-karte');
      assert(await wide() <= 0, 'The page does not scroll sideways with the hint');
      // 2. The hint leads to the Termin; the Termin leads back to the meeting.
      await hint.click();
      const editor = page.getByRole('textbox', { name: language === 'de' ? 'Titel' : 'Title', exact: true });
      await editor.waitFor();
      assert(await editor.inputValue() === w.title, 'The Termin of the meeting opens with the title of the meeting');
      const back = page.getByRole('link', { name: w.back, exact: true });
      await back.waitFor();
      assert((await page.getByText(w.notice).count()) === 1, 'The Termin says it belongs to a meeting');
      assert(await back.getAttribute('href') === '/?app=chat&chat=' + chat + '&meeting=80000000-0000-4000-8000-000000000001', 'The way back leads into the meeting: ' + await back.getAttribute('href'));
      const time = page.locator('.li-event-editor input[type=datetime-local]').first(), was = await time.inputValue();
      const moves = page.getByText(language === 'de' ? 'Die Besprechung im Chat zieht mit um, auch in den Kalendern der anderen.'
        : 'The meeting in the chat moves along, also in the calendars of the others.');
      await time.fill('2099-01-12T18:00');
      assert(await moves.isVisible(), 'The editor explains a shared move');
      await page.locator('.li-time-options summary').click();
      const zone = page.locator('input[list=calendar-timezones]');
      await zone.fill('Europe/Zuric');
      assert(await editor.isVisible() && !await moves.count() && !errors.length, 'An incomplete zone must keep the draft open: ' + errors.join('; '));
      await zone.fill('Europe/Zurich');
      assert(await time.inputValue() === '2099-01-12T18:00' && await moves.isVisible(), 'The draft and hint return with a valid zone');
      await page.locator('.li-time-options summary').click();
      await time.fill(was);
      assert(!await moves.count(), 'No change, no shared move');
      one.termin = true;
      await page.lumenShot?.(language + '-' + label + '-termin');
      // 3. It stands in the calendar views without special handling.
      await page.goto(origin + '/?app=inbox&calendar=' + calendar);
      await page.getByRole('button', { name: new RegExp(w.title) }).first().waitFor();
      one.calendar = true;
      // 4. Calling it off takes the Termin too; the dialog says so.
      await page.goto(origin + '/?app=chat&chat=' + chat);
      await card.getByRole('button', { name: w.off, exact: true }).click();
      const ask = page.getByRole('dialog');
      await ask.waitFor();
      assert((await ask.innerText()).includes(w.gone), 'The dialog says that the Termin goes too: ' + await ask.innerText());
      await ask.getByRole('button', { name: w.off, exact: true }).click();
      await card.waitFor({ state: 'detached' });
      assert(!(await page.getByRole('button', { name: w.link }).count()), 'The hint is gone with the meeting');
      await page.goto(origin + '/?app=inbox&calendar=' + calendar);
      await page.getByRole('button', { name: /Neuer Termin|New event/ }).first().waitFor();
      assert(!(await page.getByRole('button', { name: new RegExp(w.title) }).count()), 'The Termin is gone from the calendar');
      one.gone = true;
    }
  }
  // 5. Its time comes while the chat is open.
  const id = '80000000-0000-4000-8000-000000000002', address = '/?app=chat&chat=' + chat + '&meeting=' + id;
  for (const language of ['de', 'en']) {
    const w = words[language];
    await page.evaluate(value => sessionStorage.setItem('test-language', value), language);
    for (const [label, size] of [['1440', { width: 1440, height: 900 }], ['390', { width: 390, height: 780 }]]) {
      const one = results[language + '-' + label + '-begins'] = {};
      termin = null; notice = null;
      meeting = { id, chat, title: w.title, starts: new Date(Date.now() + 5000).toISOString(), created: new Date().toISOString(), by: anna.id, host: true, key: id, script: false, ring: null };
      await page.setViewportSize(size);
      await page.goto(origin + '/?app=chat&chat=' + chat);
      const card = page.locator('.ch-meeting'), join = card.getByRole('button', { name: w.join, exact: true });
      await card.waitFor();
      assert(!await card.getByText(w.begun, { exact: true }).count() && await join.getAttribute('class') === 'secondary', 'Before its time it has not begun');
      await page.evaluate(() => { window.stayed = true; });
      await card.getByText(w.begun, { exact: true }).waitFor({ timeout: 9000 });
      assert(await join.getAttribute('class') === 'primary' && await page.evaluate(() => window.stayed), 'At its time it turns by itself, "Beitreten" leading');
      assert(await card.getAttribute('class') === 'ch-meeting', 'and looks like one that is on');
      assert(await wide() <= 0, 'The card does not scroll sideways');
      // The buttons fade from one look into the other; the picture is taken after that.
      assert(await join.isEnabled(), 'and can be pressed');
      await page.waitForTimeout(600);
      await screenshot?.('begun-' + language + '-' + label + (process.env.THEME ? '-' + process.env.THEME : ''));
      one.turns = true;
      // The Mitteilung with the page closed opens this address (`push_background::page`).
      const entrance = page.locator('.mt-before');
      await page.goto(origin + address);
      await entrance.waitFor({ timeout: 10000 });
      one.closed = true;
      // With the chat open already the service worker tells the window the address (sw.js).
      await page.goto(origin + '/?app=chat&chat=' + chat);
      await card.waitFor();
      await page.evaluate(url => navigator.serviceWorker.dispatchEvent(new MessageEvent('message', { data: { lumen: 'open', url } })), address);
      await entrance.waitFor({ timeout: 10000 });
      one.open = true;
      // In the app: the server's words in her language, the meeting's own title as it was written.
      notice = { id: 9, title: 'Besprechung in „Gartenhaus“ hat begonnen', body: 'Von der Quitte', source_key: 'meeting:' + id, created: new Date().toISOString(), kind: 'message',
        origin: { kind: 'chat', id: chat, meeting: id, begun: true }, read: false, archived: false, resolved: false, snoozed_until: null, state_revision: 1, attention: false, proactive: false };
      await page.goto(origin + '/?app=notifications');
      await page.getByText(w.told).first().waitFor();
      assert(await page.getByText('Von der Quitte', { exact: true }).count(), 'The title of the meeting is not translated');
      await screenshot?.('notice-' + language + '-' + label + (process.env.THEME ? '-' + process.env.THEME : ''));
      // In English the list's own tab is called "Open" too: the Mitteilung's button comes after it.
      await page.getByRole('button', { name: w.see, exact: true }).last().click();
      await entrance.waitFor({ timeout: 10000 });
      one.list = true;
    }
  }
  assert(!errors.length, 'No page errors: ' + errors.join('; '));
  assert(!other.length, 'No other writes: ' + other.join('; '));
  return results;
}
