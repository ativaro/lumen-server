async page => {
  // What Lumen did at a message she asked it about („Mach das“): the steps of those runs stand as lines under that message,
  // with „Zurücknehmen“ while there is a way back. A step of another run, a declined one, and a
  // window that may not read the steps show nothing. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const proof = process.env.LUMEN_PROOF || '', errors = [], undone = [];
  const person = (id, name) => ({ id: '40000000-0000-4000-8000-00000000000' + id, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + id, admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben');
  const moving = '60000000-0000-4000-8000-000000000001';
  const names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const members = [anna, ben].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0 }));
  const now = Date.now(), at = seq => new Date(now - (30 - seq) * 60000).toISOString();
  const say = (seq, text) => ({ id: '70000000-0000-4000-8000-00000000000' + seq, seq, sender: ben.id, text, note: null, about: null, created: at(seq) });
  const messages = [say(1, 'Der Aufzug ist ab Montag frei.'), say(2, 'Das Angebot brauche ich bis Freitag.'), say(3, 'Wer bestellt die Kartons?')];
  const chat = { id: moving, kind: 'group', name: 'Umzug Büro', icon: 'house', muted: false, unread: 0, members, last: messages[2] };
  const [a, b, c] = ['90000000-0000-4000-8000-000000000001', '90000000-0000-4000-8000-000000000002', '90000000-0000-4000-8000-000000000003'];
  // What each step is about: its line says the kind and, after it, the name of this one.
  const named = { n1: 'Angebot', n2: 'Kartons bestellen', n3: 'Angebot nachfassen', n4: 'Aufzug klären', n5: 'Abgelehnte Aufgabe', n6: 'Angebot', n7: 'Mietvertrag', n8: 'Lange her' };
  const act = (id, task, tool, state, extra = {}) => ({ id, task_id: task, can_decide: state === 'proposed', can_undo: state === 'done', area: 'tasks', title: 'Änderung von Lumen', state, asked: true, error: '', created: at(20),
    why: [], step: { kind: 'tool', tool, arguments: { title: named[id] }, back: state !== 'failed' }, names: {}, ...extra });
  // The server says what each tool is called with the step (`label`, `tool_contract.json`).
  const toolSaid=rows=>rows.map(row=>row.step&&row.step.kind==='tool'?{...row,label:({lumen_bookmarks_save:'Lesezeichen speichern',lumen_drive_copy:'Drive-Datei kopieren',lumen_drive_create_folder:'Drive-Ordner anlegen',lumen_drive_edit:'Datei oder Ordner ändern',lumen_drive_pdf_export:'PDF aus Drive-Dateien erstellen',lumen_house_call:'Im Haus schalten',lumen_inbox_change:'Mail im Postfach ändern',lumen_inbox_contact_archive:'Kontakt-Papierkorb ändern',lumen_inbox_contact_save:'Kontakt speichern',lumen_inbox_organize:'Mail in der Inbox sortieren',lumen_inbox_task_create:'Aufgabe speichern',lumen_notes_create:'Notiz anlegen',lumen_notification_remind:'Erinnerung anlegen',lumen_project_create:'Projekt anlegen',lumen_project_link:'In ein Projekt legen',lumen_project_task_archive:'Aufgabe im Projekt in den Papierkorb legen oder wiederherstellen',lumen_project_task_update:'Aufgabe im Projekt ändern',lumen_project_update:'Projekt ändern',lumen_project_task_create:'Aufgabe in einem Projekt',lumen_project_task_remind:'Erinnerung für eine Aufgabe im Projekt setzen',lumen_project_unlink:'Verknüpfung aus einem Projekt entfernen'})[row.step.tool]}:row);
  let acts = [], runs = [], barred = false, language = 'de';
  const fill = () => {
    undone.length = 0;
    runs = [
      { task: a, key: 'ra', message: null, about: 2, created: at(21), state: 'completed', steps: 2, waiting: 1, question: 'Mach das.', result: 'Ich habe etwas vorbereitet.' },
      { task: b, key: 'rb', message: null, about: 3, created: at(22), state: 'completed', steps: 3, waiting: 0, question: 'Mach das.', result: 'Das war nicht ganz klar.' },
      { task: c, key: 'rc', message: null, about: null, created: at(23), state: 'completed', steps: 1, waiting: 0, question: 'Was braucht mich?', result: 'Nichts.' },
    ].map(run => barred ? { ...run, steps: undefined } : run);
    acts = [
      act('n1', a, 'lumen_notes_create', 'done'),
      act('n7', a, 'lumen_notes_create', 'done'),
      act('n2', a, 'lumen_inbox_task_create', 'proposed'),
      act('n3', b, 'lumen_notification_remind', 'failed', { error: 'Die Fälligkeit liegt in der Vergangenheit.' }),
      act('n4', b, 'lumen_notes_create', 'uncertain'),
      act('n5', b, 'lumen_inbox_task_create', 'declined'),
      act('n8', b, 'lumen_notes_create', 'proposed', { expired: true, can_decide: false }),
      act('n6', c, 'lumen_notes_create', 'done'),
    ].reverse();
  };
  fill();
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => {
    localStorage.setItem('lumen-language', sessionStorage.getItem('test-language') || 'de');
      });
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [chat], names });
    if (path === '/api/chats/' + moving && method === 'GET') return send({ ...chat, admin: false, messages, marks: [], reactions: [], links: undone.length ? [] : [{ message: messages[1].id, how: 'made', kind: 'note', id: '80000000-0000-4000-8000-000000000001', title: 'Angebot' }], names, pins: [], older: false, more: false, runs });
    // As the server answers: without the runs' own filter only the newest steps (two here, fifty there).
    if (path === '/api/acts') return barred ? route.fulfill({ status: 403, json: { detail: 'Dafür fehlt das Recht.' } }) : send(toolSaid(url.searchParams.get('tasks') ? acts.filter(row => url.searchParams.get('tasks').split(',').includes(row.task_id)) : acts.slice(0, 2)));
    const taken = path.match(/^\/api\/acts\/(n\d)\/undo$/);
    if (taken && method === 'POST') {
      undone.push(taken[1]);
      acts = acts.map(row => row.id === taken[1] ? { ...row, state: 'undone', can_undo: false } : row);
      return send(acts.find(row => row.id === taken[1]));
    }
    if (/^\/api\/tasks\/[^/]+\/tool-approvals$/.test(path)) return send([]);
    if (path.endsWith('/read')) return send({});
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language, appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (path === '/api/calendar/overview') return send([]);
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions'].includes(path)) return send([]);
    return send({});
  });
  const lines = async () => (await page.locator('.lk-made').allInnerTexts()).map(row => row.replace(/\n/g, ' | '));
  const wide = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const results = {};
  await page.evaluate(() => localStorage.setItem('lumen-appearance', 'glass'));
  for (const [label, size] of [['1440', { width: 1440, height: 900 }], ['375', { width: 375, height: 780 }]]) {
    const one = results[label] = {};
    undone.length = 0; barred = false; fill();
    await page.setViewportSize(size);
    await page.goto(origin + '/?app=chat&chat=' + moving);
    await page.getByText('Das Angebot brauche ich bis Freitag.').first().waitFor({ timeout: 15000 });
    // Under the second message: what was done, with its way back, and what waits for her yes.
    await page.getByText('Erledigt: Notiz anlegen').first().waitFor({ timeout: 8000 });
    const shown = await lines();
    one.lines = shown;
    assert(shown.length === 2, 'two messages carry lines: ' + JSON.stringify(shown));
    assert(shown[0] === 'Notes: Angebot | Erledigt: Notiz anlegen · Angebot | Zurücknehmen | Erledigt: Notiz anlegen · Mietvertrag | Zurücknehmen | Wartet auf deine Erlaubnis: Aufgabe speichern · Kartons bestellen', 'lines of message 2: ' + shown[0]);
    // Under the third: a step that failed, one of which she cannot know; the declined one says nothing.
    assert(shown[1] === 'Nicht gelungen: Erinnerung anlegen · Angebot nachfassen | Unsicher, ob es geklappt hat: Notiz anlegen · Aufzug klären | Abgelaufen: Notiz anlegen · Lange her', 'lines of message 3: ' + shown[1]);
    // A step that ran out did nothing: it looks like the others that did nothing.
    assert(await page.getByText('Abgelaufen: Notiz anlegen · Lange her').evaluate(line => getComputedStyle(line).borderTopStyle) === 'dashed', 'an expired line looks made');
    // The first message and the run that was about none carry nothing.
    assert(!(await page.locator('.lk-made').allInnerTexts()).join().includes('Abgelehnte'), 'no line leaks');
    assert(await page.locator('[data-message="70000000-0000-4000-8000-000000000001"] .lk-made, [data-message="70000000-0000-4000-8000-000000000001"] + .lk-made').count() === 0, 'the first message carries none');
    assert(await wide() <= 0, 'overflow ' + await wide());
    if (proof) await page.screenshot({ path: `${proof}/nachricht-${label}-de-glass.png` });
    // Taking it back: the same call as the card of the run; the line says so and the button is gone.
    // Two steps are told apart by their names, for a reader of the screen: two notes taken back stay two different lines.
    await page.getByRole('button', { name: 'Zurücknehmen: Notiz anlegen · Angebot', exact: true }).click();
    await page.getByText('Zurückgenommen: Notiz anlegen · Angebot', { exact: true }).waitFor({ timeout: 8000 });
    assert(undone.length === 1 && undone[0] === 'n1', 'taken back: ' + undone);
    await page.getByRole('button', { name: 'Zurücknehmen: Notiz anlegen · Mietvertrag', exact: true }).click();
    await page.getByText('Zurückgenommen: Notiz anlegen · Mietvertrag', { exact: true }).waitFor({ timeout: 8000 });
    assert(undone.join() === 'n1,n7', 'both taken back: ' + undone);
    one.undone = (await lines())[0];
    assert(one.undone === 'Zurückgenommen: Notiz anlegen · Angebot | Zurückgenommen: Notiz anlegen · Mietvertrag | Wartet auf deine Erlaubnis: Aufgabe speichern · Kartons bestellen', 'two taken back are told apart: ' + one.undone);
    assert(await page.getByRole('button', { name: /^Zurücknehmen/ }).count() === 0, 'nothing left to take back');
    // A window that may not read the steps shows none, and says nothing of it.
    barred = true; fill();
    await page.goto(origin + '/?app=chat&chat=' + moving);
    await page.getByText('Das Angebot brauche ich bis Freitag.').first().waitFor({ timeout: 15000 });
    await page.waitForTimeout(400);
    assert((await lines()).join('|') === 'Notes: Angebot', 'a window without the right shows the mark of the note, no step line: ' + (await lines()));
    barred = false;
  }
  // English and the other theme, with pictures for the look.
  language = 'en';
  await page.evaluate(() => sessionStorage.setItem('test-language', 'en'));
  results.english = {};
  for (const theme of ['glass', 'midnight']) for (const size of [{ width: 1440, height: 900 }, { width: 375, height: 780 }]) {
    fill();
    await page.evaluate(value => localStorage.setItem('lumen-appearance', value), theme);
    await page.setViewportSize(size);
    await page.goto(origin + '/?app=chat&chat=' + moving);
    await page.getByText('Waiting for your permission: Save task · Kartons bestellen').waitFor({ timeout: 15000 });
    const shown = await lines(), name = theme + '-' + size.width;
    results.english[name] = shown;
    assert(shown[0] === 'Notes: Angebot | Completed: Create note · Angebot | Take back | Completed: Create note · Mietvertrag | Take back | Waiting for your permission: Save task · Kartons bestellen', 'English lines: ' + shown[0]);
    assert(shown[1].includes('Did not work: ') && shown[1].includes('Not sure it worked: ') && shown[1].includes('Expired: '), 'English lines of message 3: ' + shown[1]);
    assert(await wide() <= 0, name + ' overflow ' + await wide());
    if (proof) await page.screenshot({ path: `${proof}/nachricht-${size.width}-en-${theme}.png` });
  }
  // The same in German and in Midnight, for the pictures.
  language = 'de';
  await page.evaluate(() => sessionStorage.setItem('test-language', 'de'));
  for (const size of [{ width: 1440, height: 900 }, { width: 375, height: 780 }]) {
    fill();
    await page.evaluate(() => localStorage.setItem('lumen-appearance', 'midnight'));
    await page.setViewportSize(size);
    await page.goto(origin + '/?app=chat&chat=' + moving);
    await page.getByText('Wartet auf deine Erlaubnis: Aufgabe speichern · Kartons bestellen').waitFor({ timeout: 15000 });
    assert((await lines())[0] === 'Notes: Angebot | Erledigt: Notiz anlegen · Angebot | Zurücknehmen | Erledigt: Notiz anlegen · Mietvertrag | Zurücknehmen | Wartet auf deine Erlaubnis: Aufgabe speichern · Kartons bestellen' && await wide() <= 0, 'German Midnight lines or overflow');
    if (proof) await page.screenshot({ path: `${proof}/nachricht-${size.width}-de-midnight.png` });
  }
  // A step done in part does not say done, and says what did not work.
  fill();
  acts = acts.map(row => row.id === 'n1' ? { ...row, error: 'Nicht gelungen:\n„Freitag“: Geplante und gesendete Nachrichten bleiben, wie sie sind.' } : row);
  await page.goto(origin + '/?app=chat&chat=' + moving);
  const part = page.getByText('Teilweise erledigt: Notiz anlegen · Angebot. Nicht gelungen: „Freitag“: Geplante und gesendete Nachrichten bleiben, wie sie sind.');
  await part.waitFor({ timeout: 15000 });
  assert(await wide() <= 0, 'overflow with a step done in part ' + await wide());
  if (proof) await page.screenshot({ path: `${proof}/nachricht-375-teilweise.png` });
  assert(errors.length === 0, 'page errors: ' + errors.join(' | '));
  return results;
}
