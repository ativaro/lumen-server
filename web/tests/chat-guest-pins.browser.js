async (page, screenshot) => {
  // A guest sees what is pinned (rust: `lumen_guest_view`): the newest in the closed line, all with their senders when
  // opened. A tap goes to a message the page holds; one older than what it holds stays in the list, and nothing can be
  // unpinned. Mocked API, no server; 1440 and 375 px, light and dark.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  const check = (value, message) => { if (!value) throw Error(message); };
  const at = minutes => new Date(Date.now() - minutes * 60000).toISOString();
  const lines = Array.from({ length: 40 }, (_, index) => ({ id: 'm' + index, seq: index + 1, from: index % 2 ? 'Ben' : 'Anna', created: at(60 - index),
    text: index === 2 ? 'Treffpunkt ist der Nordeingang um 10 Uhr.' : 'Zeile ' + (index + 1) }));
  const pins = [
    { id: 'm2', from: 'Anna', text: 'Treffpunkt ist der Nordeingang um 10 Uhr.' },
    { id: 'm3', from: 'Ben', lumen: true, text: 'Zusammengefasst: Ben bringt die Leiter mit, Anna die Farbe.' },
    { id: 'older', from: 'Anna', text: '', file: 'Lageplan.pdf' },
  ];
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname.slice(4), send = json => route.fulfill({ json });
    if (path === '/guest/chat') return send({ name: 'Gartenhaus', by: 'Anna', you: 'Carla', meeting: false, script: false, messages: lines, pins });
    if (path === '/status') return send({ ready: true });
    return route.fulfill({ status: 404, json: { detail: 'Not mocked: ' + path } });
  });
  // „Ansehen“ of a member shows the same, in a dialog.
  const anna = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic' };
  const chat = '60000000-0000-4000-8000-000000000001';
  const last = { id: 'n1', seq: 1, sender: anna.id, text: 'Hallo', note: null, about: null, created: at(1) };
  const room = { id: chat, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, unread: 0, last,
    members: [{ id: anna.id, since: 0, read: 1, delivered: 1 }], guests: [{ id: 'g1', name: 'Carla' }] };
  await page.route('**/api/{me,chats,chats/**}', route => {
    const path = new URL(route.request().url()).pathname.slice(4), send = json => route.fulfill({ json });
    if (path === '/me') return send({ user: anna, can_create: true });
    if (path === '/chats') return send({ chats: [room], names: { [anna.id]: 'Anna' } });
    if (path === '/chats/' + chat) return send({ ...room, admin: true, messages: [last], marks: [], reactions: [], links: [], names: { [anna.id]: 'Anna' }, pins: [], older: false, more: false, runs: [] });
    if (path.endsWith('/view')) return send({ name: 'Gartenhaus', by: 'Anna', you: 'Carla', meeting: false, script: false, messages: lines, pins });
    return send({ id: chat });
  });
  for (const [theme, width] of [['graphite', 1440], ['atelier', 1440], ['graphite', 375], ['atelier', 375]]) {
    const name = `${theme}-${width}`;
    await page.setViewportSize({ width, height: width < 500 ? 780 : 900 });
    await page.goto(origin + '/__start');
    await page.evaluate(look => localStorage.setItem('lumen-appearance', look), theme);
    await page.goto(origin + '/gast#a.b.c');
    const bar = page.locator('.ch-pins'), stream = page.locator('.ch-stream');
    await bar.getByText('Treffpunkt ist der Nordeingang', { exact: false }).first().waitFor({ timeout: 8000 });
    await bar.locator('summary').click();
    check(await bar.locator('.ch-pin').count() === 3, name + ': pins');
    check(!await bar.getByRole('button', { name: /Lösen/ }).count(), name + ': a guest can unpin');
    await bar.getByRole('button', { name: /Lumen.*Leiter/ }).waitFor();
    await screenshot?.(name);
    // What the page does not hold: the list stays.
    await bar.getByRole('button', { name: /Lageplan\.pdf/ }).click();
    check(await bar.evaluate(element => element.open), name + ': closed on a pin it cannot show');
    const before = await stream.evaluate(element => element.scrollTop);
    await bar.getByRole('button', { name: /Nordeingang/ }).click();
    check(!await bar.evaluate(element => element.open), name + ': stays open');
    const found = page.locator('[data-id="m2"]');
    check(await found.evaluate(element => { const box = element.getBoundingClientRect(), list = element.parentElement.getBoundingClientRect(); return box.top >= list.top && box.bottom <= list.bottom; }), name + ': the message is not in view');
    check(await stream.evaluate(element => element.scrollTop) < before, name + ': did not move');
    check(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), name + ': wider than the screen');
    await page.goto(origin + '/?app=chat&chat=' + chat);
    await page.locator('.ch-head .ch-who').click();
    await page.locator('.ch-side').getByRole('button', { name: 'So sieht Carla es' }).click();
    const seen = page.locator('dialog.ch-dialog');
    await seen.locator('.ch-pins summary').click();
    check(await seen.locator('.ch-pin').count() === 3, name + ': pins in the dialog');
    await screenshot?.(name + '-ansehen');
    check(await seen.locator('.ch-pin').first().evaluate(element => getComputedStyle(element).flexDirection === 'column' && getComputedStyle(element).textAlign === 'left'), name + ': the dialog styles the pin as a plain button');
  }
}
