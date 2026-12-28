async page => {
  // The title of a quiet time is stored with a German date ("Ruhe bis 20.12.2026 um 08:00", the server has no date rule). The page says date
  // and hour in the region of the browser: in the step list and in the notice of a step taken back, in German and in English,
  // on a wide and a narrow screen. A date that is no date stays as it is. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [];
  const levels = { levels: ['household', 'mail', 'calendar', 'tasks', 'notes', 'files'].map(area => ({ area, level: 'confirm', highest: area === 'calendar' ? 'confirm' : 'unasked' })), house_service: null, houses: [], autonomous: false, revision: 3 };
  const base = { asked: true, error: '', created: '2026-12-19T10:00:00Z', names: {}, area: 'tasks', state: 'done', can_undo: true, why: ['Alle Mitteilungen warten bis dahin.'] };
  // One title per way a date is written: two digits, a day with a zero in front, a month that has a special short form in English, the turn of the year,
  // a late hour, and a date that does not exist.
  const dates = await page.evaluate(() => ['2026-12-20','2027-01-05','2027-09-03','2026-12-31'].map(date =>
    new Date(date + 'T12:00').toLocaleDateString(undefined, {dateStyle:'medium'})));
  const cases = [
    ['Ruhe bis 20.12.2026 um 08:00', 'Quiet until ' + dates[0] + ' at 08:00'],
    ['Ruhe bis 05.01.2027 um 22:30', 'Quiet until ' + dates[1] + ' at 22:30'],
    ['Ruhe bis 03.09.2027 um 07:05', 'Quiet until ' + dates[2] + ' at 07:05'],
    ['Ruhe bis 31.12.2026 um 23:59', 'Quiet until ' + dates[3] + ' at 23:59'],
    ['Ruhe bis 31.02.2026 um 08:00', 'Quiet until 31.02.2026 at 08:00'],
  ];
  const steps = cases.map(([title], index) => ({ ...base, id: 'q' + index, title, step: { kind: 'quiet', until: '2026-12-20T07:00:00Z', except: [], wake: 'w' + index } }));
  const now = new Date().toISOString();
  const notices = [{ id: 1, title: 'Zurückgenommen: Ruhe bis 20.12.2026 um 08:00', body: 'Der alte Stand ist wiederhergestellt.', source_key: 'act:q0' }]
    .map(item => ({ ...item, task_id: null, created: now, read: false, archived: false, snoozed_until: null, state_revision: 0, attention: false, proactive: false, kind: 'result' }));
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => { localStorage.setItem('lumen-language', sessionStorage.getItem('test-language') || 'de'); });
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname, send = json => route.fulfill({ json });
    if (path === '/api/acts/levels') return send(levels);
    if (path === '/api/acts') return send(steps);
    if (path === '/api/notifications/feed') return send({ items: notices, next: null });
    if (path === '/api/notifications') return send({ items: notices, next: null, unread: 1 });
    if (path === '/api/notifications/count') return send({ unread: 1 });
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
  const seen = {};
  for (const [language, look, width, height] of [['en', 'glass', 1440, 1000], ['de', 'midnight', 1440, 1000], ['en', 'midnight', 375, 800], ['de', 'glass', 375, 800]]) {
    const label = language + '-' + look + '-' + width;
    await page.setViewportSize({ width, height });
    await page.evaluate(([code, theme]) => { sessionStorage.setItem('test-language', code); localStorage.setItem('lumen-language', code); localStorage.setItem('lumen-appearance', theme); }, [language, look]);
    await page.goto(origin + '/?app=home');
    await page.getByRole('button', { name: language === 'en' ? 'Lumen is following up' : 'Lumen bleibt dran' }).click();
    const main = page.locator('#main-content');
    const headings = i => language === 'en' ? cases[i][1] : cases[i][0].replace(/\d{2}\.\d{2}\.\d{4}/, date => dates[i] || date);
    for (let index = 0; index < cases.length; index += 1) await main.getByRole('heading', { name: headings(index), exact: true }).waitFor({ timeout: 8000 });
    const text = await main.innerText();
    for (const date of dates) assert(text.includes(date), label + ': missing regional date ' + date);
    seen[label] = (await main.getByRole('heading', { name: /Quiet until|Ruhe bis/ }).allTextContents());
    assert(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth) <= 0, label + ': no sideways scroll');
    await main.getByRole('heading', { name: headings(0), exact: true }).scrollIntoViewIfNeeded();
    if (process.env.LUMEN_PROOF) await page.screenshot({ path: process.env.LUMEN_PROOF + '/datum-' + label + '.png' });
    // The notice of the step taken back: the title in the language, with the date.
    await page.goto(origin + '/?app=notifications');
    const notice = language === 'en' ? 'Taken back: Quiet until ' + dates[0] + ' at 08:00' : 'Zurückgenommen: ' + headings(0);
    await page.locator('#main-content').getByRole('heading', { name: notice, exact: true }).waitFor({ timeout: 8000 });
  }
  assert(!errors.length, 'page errors: ' + errors.join(' | '));
  return seen;
}
