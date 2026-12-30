async page => {
  // A job that works for a chat stands in her Lumen window there: its Mitteilung leads to it, the sign at Lumen's button
  // says that it waits for her, she allows it there, her next question goes on from her own conversation and not from
  // the job, and „Antworten“ answers the job on purpose, offered only where nothing follows. Her failed question keeps
  // „Erneut versuchen“ although a job came after it. A follow-up of her question in the chat stands under that question
  // beside its first answer. „Antworten“ stays with her words while the column is shut and over a restart, also once the
  // job is followed; sent, taken back or with nothing typed it is gone, and a sentence prepared afterwards answers no job.
  // Once sent it is off the next words, also while the server still has to answer; refused, it comes back with them.
  // The column opens at what waits for her, however far above the end it stands, also when a later read brings it.
  // Mocked API; no model is reached; 1280 and 390 px.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [], asked = [], decided = [];
  // `early`: the job's state where its card comes only once `late` is done.
  let allowed = false, broken = false, further = false, refuse = false, held = null, newer = 0, unread = false, early = null, late = null;
  const anna = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic-1', admin: false };
  const ben = { id: '40000000-0000-4000-8000-000000000002', name: 'Ben', email: 'ben@test.invalid', csrf: 'synthetic-2', admin: false };
  const chat = '60000000-0000-4000-8000-000000000002';
  const names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const member = row => ({ id: row.id, since: 0, read: 0, delivered: 0 });
  const at = minutes => new Date(Date.now() - minutes * 60000).toISOString();
  const say = { id: '70000000-0000-4000-8000-000000000001', seq: 1, sender: ben.id, text: 'Wir treffen uns Freitag.', note: null, about: null, created: at(12) };
  const room = { id: chat, kind: 'group', name: 'Kantine', icon: 'house', muted: false, unread: 0, members: [anna, ben].map(member), last: say };
  // Her question in the chat, answered once, and its follow-up that waits for her yes.
  const question = { ...say, id: '70000000-0000-4000-8000-000000000002', seq: 2, sender: anna.id, text: '@Lumen frag am Freitag nach', created: at(8) };
  // The minutes of a meeting: the button under them prepares a sentence in Lumen's column.
  const meeting = '70000000-0000-4000-8000-00000000000a';
  const ended = { ...say, id: '70000000-0000-4000-8000-000000000003', seq: 3, sender: anna.id, text: meeting, note: 'meeting', created: at(7) };
  const minutes = { ...ended, id: '70000000-0000-4000-8000-000000000004', seq: 4, lumen: true, note: null, text: 'Entschieden', reply: ended.id,
    quote: { sender: anna.id, lumen: false, text: '', note: 'meeting', meeting } };
  const followed = '90000000-0000-4000-8000-000000000004';
  const own = '90000000-0000-4000-8000-000000000001', job = '90000000-0000-4000-8000-000000000002';
  const older = '90000000-0000-4000-8000-000000000006';
  const run = (task, more) => ({ task, key: task.slice(-12), message: null, about: null, woken: false, cards: [], steps: 0, waiting: 0, question: null, result: null, job: null, aside: false, ...more });
  const runs = () => [
    // An earlier run of the same watch, which the next one follows.
    run(older, { created: at(11), state: 'completed', job: 'Protokoll', aside: true, followed: true, result: 'Noch nichts.' }),
    run(own, { created: at(10), state: 'failed', question: 'Was ist los?', error: 'Der Anbieter war nicht erreichbar.', revision: 2 }),
    run(job, early === 'running' ? { created: at(9), state: 'running', job: 'Protokoll', aside: true, steps: 3, waiting: 3 } : broken ? { created: at(9), state: 'failed', job: 'Protokoll', aside: true, error: 'Der Anbieter war nicht erreichbar.', cards: [{ id: ask.id, created: at(9), title: ask.title, effect: null, state: 'proposed' }] }
      : { created: at(9), state: allowed ? 'completed' : 'waiting_approval', job: 'Protokoll', aside: true, followed: further, result: allowed ? 'Das Protokoll steht im Chat.' : null }),
    run('90000000-0000-4000-8000-000000000005', { created: at(8), state: 'completed', message: question.id, result: 'Ich frage am Freitag nach.' }),
    run(followed, { created: at(2), state: 'waiting_approval', message: question.id, woken: true, result: 'Die Antwort wartet auf deine Erlaubnis.' }),
  ];
  // What the server lists of a question once it has it: answered at once, with the key her page gave it.
  const listed = () => asked.map((body, index) => run('90000000-0000-4000-8000-00000000001' + index, { key: body.key, created: at(1 - index), state: 'completed', question: body.prompt, result: 'Gern.' }));
  // Runs of hers that came after the job; `unread`: an older read, taken while the job still worked.
  const many = () => Array.from({ length: newer }, (_, index) => run('90000000-0000-4000-8000-0000000001' + String(index).padStart(2, '0'), { created: at(5), state: 'completed', question: 'Frage ' + (index + 1), result: 'Antwort.' }));
  const ask = { id: '51000000-0000-4000-8000-000000000001', title: 'Nachricht in „Kantine“ senden?', body: 'Protokoll: Wir treffen uns Freitag.', lines: [] };
  const notice = { id: 7, task_id: job, title: 'Eine Nachricht wartet auf deine Erlaubnis', body: 'Lumen möchte eine Nachricht in „Kantine“ senden.', created: at(9), kind: 'decision', origin: { chat },
    read: false, archived: false, resolved: false, snoozed_until: null, state_revision: 1, attention: true, proactive: false };
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(theme => { try { localStorage.setItem('lumen-language', 'de'); if (theme) localStorage.setItem('lumen-appearance', theme); } catch {} }, process.env.THEME || '');
  await page.route('**/api/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname, method = request.method();
    const send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [room], names });
    if (path === '/api/chats/' + chat && method === 'GET') return send({ ...room, admin: false, messages: [say, question, ended, minutes], marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: [...runs().map(row => unread && row.task === job ? { ...row, state: 'running' } : row), ...many(), ...listed()] });
    if (path === '/api/acts') {
      if (early !== 'running' || !new URL(request.url()).searchParams.get('tasks')?.includes(job)) return send([]);
      await late;
      // Three steps: more than the list of a card shows at once on a large screen.
      return send([1, 2, 3].map(step => ({ id: '52000000-0000-4000-8000-00000000000' + step, task_id: job, area: 'notes', title: 'Notiz anlegen', state: 'proposed', asked: true, can_decide: true, can_undo: true, error: '', created: at(9), why: [], step: { kind: 'note', title: 'Protokoll ' + step, body: 'Wir treffen uns Freitag.\nDie Uhrzeit folgt.\nBitte Stühle mitbringen.' }, names: {} })));
    }
    if (path === '/api/notifications/feed') return send({ items: [notice], next: null });
    if (path === '/api/tasks/' + job + '/tool-approvals') { await late; return send(allowed ? [] : [ask]); }
    if (path === '/api/tasks/' + followed + '/tool-approvals') return send([{ ...ask, id: '51000000-0000-4000-8000-000000000002' }]);
    if (path === '/api/tasks/' + job + '/approvals/tool/' + ask.id && method === 'POST') { decided.push(request.postDataJSON()); allowed = true; return send({ state: 'queued' }); }
    if (path.endsWith('/lumen') && method === 'POST') {
      if (refuse) return route.fulfill({ status: 409, json: { detail: 'Von hier nicht mehr.' } });
      asked.push(request.postDataJSON()); await held; return send({ task: '90000000-0000-4000-8000-000000000003' });
    }
    if (path.endsWith('/read') && method === 'POST') return send({ id: chat });
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (path === '/api/calendar/overview') return send([]);
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions'].includes(path)) return send([]);
    return send({});
  });
  const side = page.locator('.ch-side[aria-label=Lumen]'), field = side.getByRole('textbox', { name: 'Nachricht an Lumen' });
  const sent = async count => { for (let i = 0; i < 50 && asked.length < count; i++) await page.waitForTimeout(100); assert(asked.length === count, 'Asked: ' + JSON.stringify(asked)); return asked[count - 1]; };
  const narrow = async () => assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'The page is wider than the window');
  const shot = async name => process.env.BILDER && await page.screenshot({ path: 'output/playwright/' + (process.env.THEME || 'glass') + '-chat-job-' + name + '.png' });
  for (const width of (process.env.WIDTHS || '1280,390').split(',').map(Number)) {
    await page.setViewportSize({ width, height: width < 500 ? 780 : 900 });
    asked.length = 0; decided.length = 0; allowed = false; broken = true; further = false;
    // A job that failed after it prepared its message still waits for her: the sign stands there too.
    await page.goto(origin + '/?app=chat&chat=' + chat);
    await page.getByRole('button', { name: 'Lumen öffnen, etwas wartet auf dich' }).waitFor({ timeout: 10000 });
    broken = false;
    // The chat alone: Lumen's button says that something waits there.
    await page.goto(origin + '/?app=chat&chat=' + chat);
    await page.getByRole('button', { name: 'Lumen öffnen, etwas wartet auf dich' }).waitFor({ timeout: 10000 });
    await shot('zeichen-' + width);
    // The browser's Mitteilung opens the window itself (`push_background::page`).
    await page.goto(origin + '/?app=chat&chat=' + chat + '&message=lumen');
    await side.locator('.approval-card').waitFor({ timeout: 10000 });
    // So does the Mitteilung in the app.
    await page.goto(origin + '/?app=notifications');
    await page.getByRole('button', { name: 'Anfrage prüfen' }).click();
    await side.getByText('Auftrag „Protokoll“', { exact: true }).last().waitFor({ timeout: 10000 });
    await side.locator('.approval-card').waitFor();
    // Her failed question keeps its way to try again, although a job stands after it now.
    await side.locator('.ch-turn').filter({ hasText: 'Was ist los?' }).getByRole('button', { name: 'Erneut versuchen' }).waitFor({ timeout: 5000 });
    await narrow();
    await shot('karte-' + width);
    // While it waits her input is free, and her next question goes on from her own conversation.
    await field.fill('Und sonst?');
    await side.getByRole('button', { name: 'An Lumen senden' }).click({ timeout: 5000 });
    assert((await sent(1)).after === own, 'The question went on from the job: ' + JSON.stringify(asked));
    assert(await side.getByRole('button', { name: 'Antworten', exact: true }).count() === 0, 'An answer to a job that still waits or is followed');
    await side.locator('.approval-card').getByRole('button', { name: 'Erlauben', exact: true }).click();
    await side.getByText('Das Protokoll steht im Chat.').waitFor({ timeout: 10000 });
    assert(decided.length === 1 && decided[0].allow === true, 'Her yes: ' + JSON.stringify(decided));
    await page.getByRole('button', { name: 'Lumen öffnen', exact: true }).waitFor({ state: 'attached', timeout: 10000 });
    // On purpose she answers the job.
    await side.getByRole('button', { name: 'Antworten', exact: true }).click();
    await side.getByText('Antwort auf „Protokoll“').waitFor();
    await narrow();
    await shot('antwort-' + width);
    await field.fill('Ergänz bitte Ben.');
    const answering = side.getByText('Antwort auf „Protokoll“');
    const shut = () => side.getByRole('button', { name: 'Nebenansicht schließen' }).click();
    const reopen = async () => { await page.getByRole('button', { name: 'Lumen öffnen', exact: true }).click(); await field.waitFor(); };
    // The column shuts (on the phone she must, to look into the chat) and the page starts anew: her words still answer the job.
    await shut();
    await reopen();
    await answering.waitFor({ timeout: 3000 });
    await page.goto(origin + '/?app=chat&chat=' + chat);
    await reopen();
    await answering.waitFor({ timeout: 3000 });
    assert(await field.inputValue() === 'Ergänz bitte Ben.', 'Her words: ' + await field.inputValue());
    await shot('antwort-wieder-' + width);
    await side.getByRole('button', { name: 'An Lumen senden' }).click();
    assert((await sent(2)).after === job, 'The answer is not one to the job: ' + JSON.stringify(asked));
    await answering.waitFor({ state: 'detached', timeout: 5000 });
    const gone = async why => { await reopen(); await page.waitForTimeout(300); assert(!await answering.count(), why); };
    await shut();
    await gone('Sent, the answer is over');
    const answer = () => side.getByRole('button', { name: 'Antworten', exact: true }).click();
    await answer();
    await field.fill('Doch nicht.');
    await side.getByRole('button', { name: 'Antwort abbrechen' }).click();
    await shut();
    await gone('Taken back with the X, the answer is over');
    await field.fill('');
    await answer();
    await shut();
    await gone('Nothing typed, nothing kept');
    // A further turn of the watch follows the job while the column is shut: her words still answer it.
    await answer();
    await field.fill('Und Cleo dazu.');
    await shut();
    further = true;
    await page.goto(origin + '/?app=chat&chat=' + chat);
    await reopen();
    await answering.waitFor({ timeout: 3000 });
    await side.getByRole('button', { name: 'An Lumen senden' }).click();
    assert((await sent(3)).after === job, 'The answer to a followed job: ' + JSON.stringify(asked));
    await answering.waitFor({ state: 'detached', timeout: 5000 });
    further = false;
    // „Antworten“ with nothing typed, then a sentence prepared under the minutes: it answers no job.
    await page.goto(origin + '/?app=chat&chat=' + chat);
    await reopen();
    await answer();
    await shut();
    await page.locator('.ch-mytasks').click();
    await side.getByText('Zum Protokoll · Nachricht 4').waitFor({ timeout: 3000 });
    assert(!await answering.count(), 'The prepared sentence stands as an answer to the job');
    await side.getByRole('button', { name: 'An Lumen senden' }).click();
    assert((await sent(4)).after !== job, 'The prepared sentence went to the job: ' + JSON.stringify(asked));
    // The Mitteilung of the follow-up leads to her question: both boxes stand under it, the follow-up with its card.
    await page.goto(origin + '/?app=chat&chat=' + chat + '&message=2');
    const under = page.locator('.ch-stream');
    await under.getByText('Automatisch fortgesetzt').waitFor({ timeout: 10000 });
    await under.getByText('Ich frage am Freitag nach.').waitFor({ state: 'attached' });
    await under.locator('.approval-card').waitFor();
    assert(await under.locator('.ch-lumen').count() === 2, 'Boxes under her question: ' + await under.locator('.ch-lumen').count());
    await narrow();
    await shot('nachfrage-' + width);
    // She sends the answer, types her next words and shuts the column before the server has answered.
    asked.length = 0; allowed = true;
    await page.goto(origin + '/?app=chat&chat=' + chat);
    await reopen();
    await answer();
    await field.fill('Und die Uhrzeit?');
    let release; held = new Promise(done => release = done);
    await side.getByRole('button', { name: 'An Lumen senden' }).click();
    assert((await sent(1)).after === job, 'The answer is not one to the job: ' + JSON.stringify(asked));
    await field.fill('Und wie wird das Wetter?');
    await shut();
    await gone('Sent and not yet answered, her next words answer the job');
    release(); held = null;
    await page.waitForTimeout(300);
    assert(!await answering.count(), 'The late answer of the server brought the job back');
    await side.getByRole('button', { name: 'An Lumen senden' }).click({ timeout: 5000 });
    assert((await sent(2)).after !== job, 'Her next words went to the job: ' + JSON.stringify(asked));
    // Refused, her words come back as an answer to the job, with the reason.
    await answer();
    await field.fill('Und wer fehlt?');
    refuse = true;
    await side.getByRole('button', { name: 'An Lumen senden' }).click({ timeout: 5000 });
    await side.getByRole('alert').getByText('Von hier nicht mehr.').waitFor({ timeout: 5000 });
    assert(await field.inputValue() === 'Und wer fehlt?', 'Her words after a refusal: ' + await field.inputValue());
    await answering.waitFor({ timeout: 3000 });
    await side.getByRole('button', { name: 'Antwort abbrechen' }).click();
    await field.fill('');
    refuse = false;
    // An old card far above the end: the column opens at it, from a Mitteilung and from Lumen's button.
    asked.length = 0; allowed = false; newer = 20;
    const reread = () => page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
    const sees = async (target, message) => {
      const place = () => target.evaluate(element => { const box = element.closest('.ch-sidebody').getBoundingClientRect(), own = element.getBoundingClientRect(); return own.top >= box.top - 1 && own.bottom <= box.bottom + 1; });
      await target.waitFor({ timeout: 5000 });
      for (let i = 0; i < 30 && !await place(); i++) await page.waitForTimeout(100);
      assert(await place(), message + ' (' + width + ' px)');
    };
    const card = side.locator('.approval-card'), allow = card.getByRole('button', { name: 'Erlauben', exact: true });
    const end = side.locator('.ch-turn').last().getByRole('button', { name: 'Gespräch öffnen' });
    await page.goto(origin + '/?app=chat&chat=' + chat + '&message=lumen');
    await side.getByText('Frage 20').waitFor({ timeout: 10000 });
    await sees(card.getByRole('heading'), 'The column does not open at the waiting card');
    await sees(allow, 'Her yes is out of sight');
    await narrow();
    await shot('alt-' + width);
    // A read that only brings newer runs leaves her at the card.
    newer = 21; await reread();
    await side.getByText('Frage 21').waitFor({ state: 'attached', timeout: 5000 });
    await page.waitForTimeout(300);
    await sees(card.getByRole('heading'), 'A newer run took her from the card');
    // Her own question shows at the end, the card waiting or not.
    await field.fill('Und sonst?');
    await side.getByRole('button', { name: 'An Lumen senden' }).click({ timeout: 5000 });
    await side.getByText('Und sonst?').waitFor({ state: 'attached', timeout: 5000 });
    await sees(end, 'Her own question is out of sight');
    // Opened from an older read, taken while the job worked: it leads to the card once the next read brings it.
    asked.length = 0; unread = true; newer = 20;
    await page.goto(origin + '/?app=chat&chat=' + chat + '&message=lumen');
    await side.getByText('Frage 20').waitFor({ timeout: 10000 });
    await sees(end, 'With nothing waiting the column is not at its end');
    unread = false; await reread();
    await sees(card.getByRole('heading'), 'The card a later read brought is out of sight');
    await sees(allow, 'Her yes is out of sight, later read');
    // After her yes she stays there.
    await allow.click();
    await side.getByText('Das Protokoll steht im Chat.').waitFor({ timeout: 10000 });
    await page.waitForTimeout(300);
    await sees(side.getByText('Das Protokoll steht im Chat.'), 'After her yes the column moved away');
    // Her question waits above a newer answer that fills most of the column, and its card comes after the column went
    // there: it stays at the card, also where the older run still works and only one of its steps waits.
    asked.length = 0; allowed = false; newer = 1;
    for (const state of ['waiting_approval', 'running']) {
      early = state;
      let release; late = new Promise(done => release = done);
      await page.goto(origin + '/?app=chat&chat=' + chat + '&message=lumen');
      await side.getByText('Frage 1', { exact: true }).waitFor({ timeout: 10000 });
      const column = side.locator('.ch-sidebody');
      await page.addStyleTag({ content: `.ch-sidebody > .ch-turn:last-of-type { min-height: ${await column.evaluate(box => box.clientHeight) - 150}px }` });
      await page.waitForTimeout(300);
      assert(await column.evaluate(box => box.scrollHeight - box.scrollTop - box.clientHeight < 24), 'Not at the end before the card comes');
      release();
      await card.getByRole('heading').waitFor({ timeout: 5000 });
      await page.waitForTimeout(300);
      await sees(card.getByRole('heading'), 'The card that came late is out of sight, ' + state);
      // In the phone's sheet the tall card scrolls with the sheet alone, not in a box of its own; her yes stays in view.
      if (width < 500 && state === 'running') {
        const fields = await card.locator('li').nth(2).evaluate(el => { const found = []; for (el = el.parentElement; el; el = el.parentElement) if (/auto|scroll/.test(getComputedStyle(el).overflowY) && el.scrollHeight > el.clientHeight + 1) found.push(el.classList[0] || el.tagName); return found; });
        assert(fields.join() === 'ch-sidebody', 'One field to scroll around the card: ' + fields.join(' | '));
        await sees(allow, 'Her yes is out of sight under a tall card');
      }
      await shot('spaet-' + state + '-' + width);
    }
    early = null; late = null;
    newer = 0;
  }
  assert(!errors.length, 'Page errors: ' + errors.join('; '));
  return { passed: true };
}
