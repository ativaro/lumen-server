async page => {
  // The same clock as check_chat_speed, with a long history and no accounts. Count reformatting of
  // an unchanged bubble's timestamp as well: elapsed times on a busy machine are not an assertion.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  const {inPage} = await import(process.cwd() + '/../scripts/check_chat_speed.cjs');
  await page.addInitScript(inPage);
  await page.unrouteAll({behavior: 'ignoreErrors'});
  const id = n => '70000000-0000-4000-8000-' + String(n).padStart(12, '0');
  const me = {id: id(1), name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic'};
  const ben = id(2), names = {[me.id]: me.name, [ben]: 'Ben'};
  const start = Date.now() - 6000000;
  await page.addInitScript(when => {
    localStorage.setItem('lumen-language', 'de');
    const proto = Intl.DateTimeFormat.prototype, format = Object.getOwnPropertyDescriptor(proto, 'format').get;
    window.oldTimes = 0;
    Object.defineProperty(proto, 'format', {get() {
      const original = format.call(this);
      return value => { if (+value === when || +value === when + 1000) window.oldTimes++; return original(value); };
    }});
  }, start + 1000);
  let head, messages, reactions, changed, marks, links;
  // Every tenth carries a mark and shared a note, and the next one quotes it: messages 1 and 2, whose times are counted.
  const message = seq => ({id: id(10000 + seq), seq, sender: ben, text: 'Nachricht ' + seq, created: new Date(start + seq * 1000).toISOString(),
    ...seq % 10 === 2 ? {reply: id(10000 + seq - 1), quote: {sender: ben, text: 'Nachricht ' + (seq - 1)}} : {}});
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url()), path = url.pathname, send = json => route.fulfill({json});
    if (path === '/api/status') return send({ready: true});
    if (path === '/api/me') return send({user: me, can_create: true});
    if (path === '/api/chats') return send({chats: [{...head, unread: 0, last: messages.at(-1)}], names});
    if (path === '/api/chats/' + head.id) return send({...head, names, messages: messages.slice(Number(url.searchParams.get('after'))), changed, marks, reactions, links, pins: [], runs: []});
    if (path === '/api/meetings') return send({on: false, meetings: []});
    if (path === '/api/events/stream') return route.fulfill({contentType: 'text/event-stream', body: ': fixture\n\n'});
    if (path === '/api/sync-preferences') return send({profile: {language: 'de', appearance: 'graphite'}, enabled: false, revision: 0});
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({items: [], next: null});
    if (['/api/tasks', '/api/acts', '/api/services', '/api/documents', '/api/managed-devices', '/api/desktop-actions', '/api/calendar/overview'].includes(path)) return send([]);
    return send({});
  });
  const results = [];
  for (const n of [1000, 5000]) {
    messages = Array.from({length: n}, (_, at) => message(at + 1));
    changed = messages.filter((_, i) => i % 10 === 0);
    for (const row of changed) row.edited = true;
    reactions = messages.filter((_, i) => i % 10 === 1).map(row => ({message: row.id, sign: '👍', who: [ben]}));
    const shared = messages.filter((_, i) => i % 10 === 0);
    marks = shared.map(row => ({message: row.id, label: 'Umzug', own: true}));
    links = shared.map(row => ({message: row.id, how: 'shared', kind: 'note', id: id(50000 + row.seq), title: 'Liste ' + row.seq, read: true}));
    head = {id: id(n), kind: 'group', name: 'Garten', icon: 'house', members: [me.id, ben].map(id => ({id, since: 0, read: n, delivered: n}))};
    await page.goto(origin + '/?app=chat&chat=' + head.id);
    await page.locator('[data-message="' + messages.at(-1).id + '"]').waitFor();
    const field = page.locator('.ch-composer textarea');
    await field.focus();
    if (!await page.evaluate(() => window.oldTimes)) throw Error('Initial draw missing');
    await page.evaluate(() => window.oldTimes = 0);
    const typed = [], received = [];
    for (let turn = 0; turn < 6; turn++) {
      await page.evaluate(() => {
        speed.from = 0;
        speed.wait.key = new Promise(resolve => addEventListener('input', () =>
          requestAnimationFrame(() => setTimeout(() => resolve(performance.timeOrigin + performance.now()))), {once: true}));
      });
      await field.press('x');
      typed.push(await page.evaluate(async () => Math.round(await speed.wait.key - speed.from)));
      // Older edits and reactions are sent on every refresh. Only a different row actually changes.
      changed[1].text = 'Korrektur ' + turn;
      reactions[1].sign = turn % 2 ? '😄' : '✅';
      messages.push(message(messages.length + 1));
      received.push(await page.evaluate(async id => {
        speed.arm('arrival', '[data-message="' + id + '"]');
        const at = performance.timeOrigin + performance.now();
        document.dispatchEvent(new Event('visibilitychange'));
        const end = await speed.wait.arrival;
        if (end <= 0) throw Error('Missing new message');
        return Math.round(end - at);
      }, messages.at(-1).id));
    }
    await page.locator('[data-message="' + changed[1].id + '"]').getByText('Korrektur 5').waitFor();
    await page.locator('[data-message="' + reactions[1].message + '"] .ch-reacts').getByText('😄').waitFor();
    const median = times => times.slice(1).sort((a, b) => a - b)[2];
    results.push({n, type: median(typed), receive: median(received), old: await page.evaluate(() => window.oldTimes)});
  }
  if (results.some(row => row.old)) throw Error('Redrew old messages ' + JSON.stringify(results));
  return JSON.stringify(results);
}
