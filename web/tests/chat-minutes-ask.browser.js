async (page, screenshot) => {
  // Under the minutes a button puts a sentence about them into Lumen's column ("Nur ich"). She changes and sends it
  // herself: the tap starts nothing, what she typed stays, and a refused send keeps words and reference. The reference
  // belongs to that draft: it survives a reload, a sentence button does not take it along, and the suggestion is
  // added once to an existing draft. Mocked API; no model is reached; 1280 and 390 px.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [], asked = [];
  let refuse = false, outside = false;
  const anna = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic-1', admin: false };
  const ben = { id: '40000000-0000-4000-8000-000000000002', name: 'Ben', email: 'ben@test.invalid', csrf: 'synthetic-2', admin: false };
  const chat = '60000000-0000-4000-8000-000000000002', meeting = '70000000-0000-4000-8000-00000000000a';
  const names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const at = minutes => new Date(Date.now() - minutes * 60000).toISOString();
  const ended = { id: '70000000-0000-4000-8000-000000000001', seq: 1, sender: anna.id, text: meeting, note: 'meeting', about: null, created: at(12) };
  const minutes = { id: '70000000-0000-4000-8000-000000000002', seq: 2, sender: anna.id, lumen: true, text: 'Entschieden\n- Ben bestellt die Ziegel [00:05]', note: null, about: null, created: at(10), reply: ended.id,
    quote: { sender: anna.id, lumen: false, text: '', note: 'meeting', meeting } };
  // A second meeting with its minutes.
  const later = { ...ended, id: '70000000-0000-4000-8000-000000000003', seq: 3, text: '70000000-0000-4000-8000-00000000000b', created: at(8) };
  const newer = { ...minutes, id: '70000000-0000-4000-8000-000000000004', seq: 4, created: at(6), reply: later.id, quote: { ...minutes.quote, meeting: later.text } };
  const room = { id: chat, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, unread: 0, members: [anna, ben].map(row => ({ id: row.id, since: 0, read: 4, delivered: 4 })), last: newer };
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(theme => { try { localStorage.setItem('lumen-language', 'de'); if (theme) localStorage.setItem('lumen-appearance', theme); } catch {} }, process.env.THEME || '');
  await page.route('**/api/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname, method = request.method();
    const send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [room], names });
    const runs = asked.map((body, index) => ({ task: '90000000-0000-4000-8000-00000000001' + index, key: body.key, message: null, about: null, woken: false, cards: [], steps: 0, waiting: 0, job: null, aside: false,
      created: at(1), state: 'completed', question: body.prompt, result: 'Gern.' }));
    if (path === '/api/chats/' + chat && method === 'GET') return send({ ...room, admin: false, messages: outside ? [later, newer] : [ended, minutes, later, newer], marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs });
    if (path.endsWith('/lumen') && method === 'POST') {
      // Answered late, so that she can write on meanwhile.
      if (refuse) { refuse = false; await page.waitForTimeout(700); return route.fulfill({ status: 409, json: { detail: 'Gerade nicht möglich.' } }); }
      asked.push(request.postDataJSON()); return send({ task: '90000000-0000-4000-8000-000000000003' });
    }
    if (path.endsWith('/read') && method === 'POST') return send({ id: chat });
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/calendar/overview', '/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions', '/api/acts'].includes(path)) return send([]);
    return send({});
  });
  const sentence = 'Leg aus dem Protokoll an, was mich betrifft: Aufgaben, Termine und Mail-Entwürfe. Frag am Freitag nach, was noch offen ist.';
  const button = page.locator('.ch-mytasks').first(), second = page.locator('.ch-mytasks').last();
  const lumen = () => page.getByRole('button', { name: 'Lumen öffnen' }).click();
  const side = page.locator('.ch-side[aria-label=Lumen]'), field = side.getByRole('textbox', { name: 'Nachricht an Lumen' });
  const about = side.getByText('Zum Protokoll · Nachricht 2');
  const shut = () => side.getByRole('button', { name: 'Nebenansicht schließen' }).click();
  const sent = async count => { for (let i = 0; i < 50 && asked.length < count; i++) await page.waitForTimeout(100); assert(asked.length === count, 'Asked: ' + JSON.stringify(asked)); return asked[count - 1]; };
  for (const width of (process.env.WIDTHS || '1280,390').split(',').map(Number)) {
    await page.setViewportSize({ width, height: width < 500 ? 780 : 900 });
    asked.length = 0;
    await page.goto(origin + '/?app=chat&chat=' + chat);
    await page.evaluate(() => { for (const key of Object.keys(localStorage)) if (key.startsWith('lumen:chat-')) localStorage.removeItem(key); });
    await page.reload();
    await button.click();
    await field.waitFor();
    await page.waitForTimeout(500);
    assert(!asked.length, width + ': something started at the tap: ' + JSON.stringify(asked));
    assert((await button.textContent()).trim() === 'Auftrag vorbereiten', width + ': the button: ' + await button.textContent());
    assert(await field.inputValue() === sentence, width + ': the sentence: ' + await field.inputValue());
    await about.waitFor();
    assert(await field.evaluate(element => element.scrollHeight <= element.clientHeight + 1), width + ': she does not see the whole sentence');
    assert(await field.evaluate(element => element === document.activeElement), width + ': the cursor is not in the sentence');
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), width + ': the page is wider than the window');
    await screenshot?.('auftrag-' + width);
    // The page starts anew: sentence and reference are still there, together.
    await page.reload();
    await lumen();
    assert(await field.inputValue() === sentence, width + ': the sentence is gone after a reload');
    await about.waitFor({ timeout: 5000 });
    // A sentence button asks its own question and leaves both.
    await side.getByRole('button', { name: 'Was braucht mich?' }).click();
    const other = await sent(1);
    assert(other.about === undefined && !other.prompt.includes('Nachricht Nummer'), width + ': the reference went along: ' + JSON.stringify(other));
    await side.getByText('Gern.').waitFor();
    assert(await field.inputValue() === sentence && await about.count() === 1, width + ': the sentence lost its reference');
    // What she typed stays, with the column open and closed.
    await field.fill('Nur die Aufgaben.');
    if (width > 760) { await button.click(); assert(await field.inputValue() === 'Nur die Aufgaben.', width + ': written over while open'); }
    await shut();
    await button.click();
    assert(await field.inputValue() === 'Nur die Aufgaben.', width + ': written over: ' + await field.inputValue());
    // Refused: words and reference stay.
    refuse = true;
    await side.getByRole('button', { name: 'An Lumen senden' }).click();
    await side.getByRole('alert').filter({ hasText: 'Gerade nicht möglich.' }).waitFor();
    assert(await field.inputValue() === 'Nur die Aufgaben.', width + ': the words are gone');
    await about.waitFor();
    await field.press('Enter');
    const body = await sent(2);
    assert(body.about === 2 && body.prompt.startsWith('Nur die Aufgaben.\n\n(') && body.prompt.includes('Es geht um Nachricht Nummer 2.') && body.prompt.includes('Die Antwort sehe nur ich.'), width + ': ' + JSON.stringify(body));
    await side.getByText('Gern.').first().waitFor();
    assert(await field.inputValue() === '' && !await about.count(), width + ': the reference is used up');
    // Empty again: the sentence comes anew, moves to the minutes she taps last while untouched, and goes as it stands.
    await shut();
    await button.click();
    assert(await field.inputValue() === sentence, width + ': the sentence does not come back');
    await shut();
    await second.click();
    await field.press('Enter');
    const moved = await sent(3);
    assert(moved.about === 4 && moved.prompt.startsWith(sentence + '\n\n('), width + ': not the newer minutes: ' + JSON.stringify(moved));
    // An existing draft keeps even its spaces. Reopening the same suggestion does not duplicate it.
    const draft = 'Was gibt es Neues?  ', combined = draft + '\n\n' + sentence;
    await field.fill(draft);
    await shut();
    await button.click();
    assert(await field.inputValue() === combined, width + ': the suggestion is missing or overwrote her words: ' + await field.inputValue());
    await about.waitFor({ timeout: 3000 });
    await shut();
    await button.click();
    await screenshot?.('entwurf-' + width);
    outside = true;
    await page.reload();
    await page.waitForFunction(() => document.querySelectorAll('.ch-mytasks').length === 1);
    await lumen();
    assert(await field.inputValue() === combined && asked.length === 3, width + ': lost, repeated or already sent');
    await about.waitFor({ timeout: 3000 });
    await field.press('Enter');
    const combinedRequest = await sent(4);
    assert(combinedRequest.about === 2 && combinedRequest.prompt.startsWith(combined + '\n\n('), width + ': ' + JSON.stringify(combinedRequest));
    outside = false;
    await page.reload();
    await page.waitForFunction(() => document.querySelectorAll('.ch-mytasks').length === 2);
    await lumen();
    // Refused while she already writes something else: those words are not hung on the minutes.
    await shut();
    await button.click();
    await about.waitFor();
    refuse = true;
    await field.press('Enter');
    await field.fill('Etwas anderes.');
    await side.getByRole('alert').filter({ hasText: 'Gerade nicht möglich.' }).waitFor();
    assert(await field.inputValue() === 'Etwas anderes.', width + ': written over after a refusal: ' + await field.inputValue());
    assert(!await about.count(), width + ': her new words are hung on the minutes');
    // The refused question stays above with its own words, until she discards it.
    await side.locator('.ch-asked', { hasText: sentence }).last().waitFor();
    await side.getByRole('button', { name: 'Verwerfen' }).click();
    // Emptied and put away, the reference goes with the sentence: no later words are about the minutes.
    await field.fill('');
    await shut();
    await button.click();
    await about.waitFor();
    await field.fill('');
    await shut();
    await lumen();
    await field.waitFor();
    assert(!await about.count(), width + ': an emptied draft keeps its reference');
  }
  assert(!errors.length, 'Page errors: ' + errors.join(' | '));
  return 'filled, changed and sent by her';
}
