async (page, screenshot) => {
  // The card of a question a connected service asks in the middle of a call: the service's words, its options exactly as it
  // gives them, nothing chosen for her, her values in the answer. Glass and Midnight, 1440 and 375. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [], answers = [];
  const person = (id, name) => ({ id: '40000000-0000-4000-8000-00000000000' + id, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + id, admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben');
  const chat = '60000000-0000-4000-8000-000000000001', task = '90000000-0000-4000-8000-000000000001';
  const names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const members = [anna, ben].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0 }));
  const head = { id: chat, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, members };
  const now = Date.now(), at = seq => new Date(now - (30 - seq) * 60000).toISOString();
  const messages = [{ id: '70000000-0000-4000-8000-000000000001', seq: 1, sender: ben.id, text: 'Schickst du Kim den Stand?', note: null, about: null, created: at(1) }];
  // As `mcp_questions::card` writes it; the service writes its own words in English here.
  const card = { id: 'ask1', title: '„Post“ fragt nach', code: 'markdown',
    body: 'Send this message?\n\n**To:** kim@example.test\n**Subject:** Stand\n\nDer Zement ist angekommen. ![x](https://pixel.invalid/p.png) [Regeln](https://rules.invalid/a) [Anruf](tel:000) <b>roh</b>',
    lines: [{ label: 'Aufruf', text: 'send_message' }, { label: 'subject', text: 'Stand' }, { label: 'to', text: 'kim@example.test' },
      { label: 'Send this message?', text: '', field: { at: 0, name: 'approval_choice', type: 'choice', label: 'Send this message?', required: true, options: [
        { value: 'ALLOW_ONCE', label: 'Allow once' }, { value: 'ALLOW_TOOL_ALWAYS', label: 'Always allow this tool' }, { value: 'DENY_ONCE', label: "Don't allow" }] } }],
    note: 'Die Frage stammt vom Dienst, nicht von Lumen. Ohne deine Antwort bleibt der Aufruf aus.' };
  let open = true;
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => { const query = new URLSearchParams(location.search); localStorage.setItem('lumen-language', query.get('lang') || 'de'); const theme = query.get('theme'); if (theme) localStorage.setItem('lumen-appearance', theme); });
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [{ ...head, unread: 0, last: messages.at(-1) }], names });
    if (path === '/api/chats/' + chat && method === 'GET') return send({ ...head, admin: false, messages, marks: [], reactions: [], links: [], names, pins: [], older: false, more: false,
      runs: [{ task, key: 'r1', message: null, created: at(20), state: 'waiting_approval', steps: 0, waiting: 0, question: 'Schick Kim den Stand.' }] });
    if (path === '/api/tasks/' + task + '/tool-approvals') return send(open ? [card] : []);
    if (path === '/api/tasks/' + task + '/approvals/tool/ask1') { const body = request.postDataJSON(); answers.push(body); open = false; return send({ state: body.allow ? 'queued' : 'declined' }); }
    if (path === '/api/chats/' + chat + '/read') return send({});
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (path === '/api/calendar/overview') return send([]);
    if (path === '/api/calendar/search') return send({ items: [], next: null, total: 0, complete: true });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/acts', '/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions'].includes(path)) return send([]);
    return send({});
  });
  const results = {};
  for (const lang of ['de', 'en']) for (const theme of ['glass', 'midnight']) for (const size of [{ width: 1440, height: 900 }, { width: 375, height: 780 }]) {
    open = true;
    const label = lang + '-' + theme + '-' + size.width;
    const words = lang === 'de' ? { open: 'Lumen öffnen', send: 'Antwort senden', later: 'Nicht jetzt', sent: 'Antwort gesendet. Der Auftrag geht weiter.', declined: 'Abgelehnt.' }
      : { open: 'Open Lumen', send: 'Send answer', later: 'Not now', sent: 'Answer sent. The task continues.', declined: 'Declined.' };
    await page.setViewportSize(size);
    await page.goto(origin + '/?app=chat&chat=' + chat + '&theme=' + theme + '&lang=' + lang);
    await page.getByRole('button', { name: words.open }).click();
    const box = page.locator('.approval-card'), send = box.getByRole('button', { name: words.send, exact: true });
    await send.waitFor();
    // The service's Markdown is shown as text of the card: nothing to follow, nothing to load, nothing hidden.
    const said = box.locator('div.words');
    const shown = await said.innerText();
    assert(!shown.includes('**') && shown.includes('To: kim@example.test\nSubject: Stand'), label + ': ' + shown);
    assert(shown.includes('Regeln (https://rules.invalid/a)') && shown.includes('Anruf (tel:000)') && shown.includes('<b>roh</b>'), label + ': ' + shown);
    assert(await said.locator('a, img, b').count() === 0, label + ': no link, picture or HTML of the service');
    assert(await box.getByRole('radio').count() === 3, label + ': all options of the service');
    assert(await box.locator('input:checked').count() === 0, label + ': nothing chosen for her');
    for (const option of ['Allow once', 'Always allow this tool', "Don't allow"]) assert(await box.getByRole('radio', { name: option }).count() === 1, label + ': ' + option);
    const before = answers.length;
    await send.click();
    assert(answers.length === before && await send.isVisible(), label + ': nothing goes out without a choice');
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    assert(overflow === 0, label + ': no sideways scroll');
    await box.getByRole('radio', { name: 'Allow once' }).check();
    await box.evaluate(el => el.scrollIntoView({ block: 'end' }));
    await screenshot?.('question-' + label);
    if (size.width > 1000) {
      // The whole card in one picture.
      await page.setViewportSize({ width: size.width, height: 1300 });
      await box.evaluate(el => el.scrollIntoView({ block: 'start' }));
      await screenshot?.('card-' + label);
      await page.setViewportSize(size);
    }
    await send.click();
    await page.getByText(words.sent).waitFor();
    assert(JSON.stringify(answers.at(-1)) === JSON.stringify({ allow: true, values: [{ approval_choice: 'ALLOW_ONCE' }] }), label + ': ' + JSON.stringify(answers.at(-1)));
    open = true;
    await page.reload();
    await page.getByRole('button', { name: words.open }).click();
    await box.getByRole('button', { name: words.later, exact: true }).click();
    await page.getByText(words.declined).waitFor();
    assert(JSON.stringify(answers.at(-1)) === JSON.stringify({ allow: false }), label + ': ' + JSON.stringify(answers.at(-1)));
    results[label] = 'ok';
  }
  assert(!errors.length, 'page errors: ' + errors.join(' | '));
  return results;
}
