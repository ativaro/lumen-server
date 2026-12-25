async page => {
  // The iPhone app shows one view. A card or a link of a chat takes its place and „Zurück zum Chat“ leads back to the chat
  // with its unsent words; a link to this server never leaves the view, a guest link does. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const proof = process.env.LUMEN_PROOF || '', errors = [];
  const id = n => '70000000-0000-4000-8000-' + String(n).padStart(12, '0');
  const anna = { id: id(1), name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic', admin: false,
    device_kind: 'mobile', device_id: id(9), capabilities: ['chat', 'tasks', 'notes', 'services'] };
  const names = { [anna.id]: 'Anna', [id(2)]: 'Ben' };
  const members = [anna.id, id(2)].map(member => ({ id: member, since: 0, read: 0, delivered: 0 }));
  const say = (seq, text) => ({ id: id(10 + seq), seq, sender: id(2), text, note: null, about: null, created: new Date().toISOString() });
  const messages = [say(1, 'Die Notiz zum Umzug'), say(2, `Schau hier: ${origin}/?app=settings&section=connections#service-requests`),
    say(3, `Als Gast: ${origin}/gast#einladung`),
    say(4, `Nebenan: ${origin}/?app=chat&chat=${id(5)}`)];
  const chat = { id: id(3), kind: 'group', name: 'Umzug Büro', icon: 'house', muted: false, unread: 0, members, last: messages[2] };
  const next = { ...chat, id: id(5), name: 'Gartenhaus', last: say(5, 'Der Zaun steht') };
  const links = [{ message: messages[0].id, how: 'shared', kind: 'note', id: id(4), title: 'Umzugsliste' }];
  let language = 'de';
  page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(() => localStorage.setItem('lumen-language', sessionStorage.getItem('test-language') || 'de'));
  await page.context().route('**/api/**', async route => {
    const url = new URL(route.request().url()), path = url.pathname, send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats') return send({ chats: [chat, next], names });
    if (path === '/api/chats/' + next.id) return send({ ...next, admin: false, marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: [], messages: [next.last] });
    if (path === '/api/chats/' + chat.id) return send({ ...chat, admin: false, marks: [], reactions: [], links, names, pins: [], older: false, more: false, runs: [], messages });
    if (path.endsWith('/read')) return send({});
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language, appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    return send([]);
  });
  // The opened page loads its own code and data first.
  const shot = async name => { if (proof) { await page.waitForTimeout(2500); await page.screenshot({ path: `${proof}/iphone-${name}-${language}.png` }); } };
  const draft = () => page.locator('.ch-composer textarea');

  for (language of ['de', 'en']) {
    const word = (german, english) => language === 'de' ? german : english;
    const back = () => page.getByRole('button', { name: word('Zurück zum Chat', 'Back to the chat'), exact: true });
    await page.setViewportSize({ width: 390, height: 844 });
    await page.goto(origin + '/?app=chat&presentation=mobile&chat=' + chat.id);
    await page.evaluate(value => { sessionStorage.setItem('test-language', value); window.sameDocument = true; }, language);
    await page.reload();
    await draft().waitFor();
    await page.evaluate(() => { window.sameDocument = true; });
    await draft().fill('Noch nicht gesendet');
    assert(await back().count() === 0, 'a way back stands on the chat itself');
    await shot('chat');

    // A card takes the place of the chat; the way back keeps the words.
    await page.getByRole('button', { name: /Umzugsliste/ }).click();
    await back().waitFor();
    assert(new URL(page.url()).searchParams.get('app') === 'note', 'the card did not open its page: ' + page.url());
    await shot('card');
    await back().click();
    await draft().waitFor();
    assert(await draft().inputValue() === 'Noch nicht gesendet', 'the way back lost the words');
    assert(await back().count() === 0, 'the way back stays on the chat');

    // A link to this server, written for a new window and with a fragment: in this view, without a reload.
    const tabs = page.context().pages().length;
    await page.getByRole('link', { name: /app=settings/ }).click();
    await back().waitFor();
    const at = new URL(page.url());
    assert(page.context().pages().length === tabs, 'the link opened a new window');
    assert(at.searchParams.get('presentation') === 'mobile' && at.searchParams.get('app') === 'settings' && at.hash === '#service-requests', 'wrong address: ' + at.href);
    assert(await page.evaluate(() => window.sameDocument === true), 'the link reloaded the page');
    await shot('link');
    await back().click();
    await draft().waitFor();

    // A guest link is not a page of the app: it opens as any link.
    const [popup] = await Promise.all([page.context().waitForEvent('page'), page.getByRole('link', { name: /gast#/ }).click()]);
    assert(new URL(popup.url() === 'about:blank' ? origin + '/gast' : popup.url()).pathname === '/gast', 'guest link: ' + popup.url());
    await popup.close();

    // A link to another chat changes the chat in place: the chat stays the view, so there is nothing to go back to.
    await page.getByRole('link', { name: /app=chat&chat=/ }).click();
    await page.locator('.ch-stream').getByText('Der Zaun steht').waitFor();
    assert(page.context().pages().length === tabs && await page.evaluate(() => window.sameDocument === true), 'the chat link left the view');
    assert(await back().count() === 0, 'a way back stands on the other chat');
  }
  assert(!errors.length, errors.join('\n'));
  return 'PASS: a card and an own link open in the phone view and lead back to the chat with its words; a guest link does not; a link to another chat changes the chat';
}
