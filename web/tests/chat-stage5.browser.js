async page => {
  // Stage 5 of Chat & Meet: marks under messages (tick once the project's notes hold them), asking about and ticking off a
  // mark, marking a selection, taking a mark away, the card that asks for her yes and its way back, a source link of an
  // answer, the next appointment in the chat list. 1280 and 375. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [], asked = [], removed = [], decided = [];
  const person = (id, name) => ({ id: '40000000-0000-4000-8000-00000000000' + id, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + id, admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben');
  const chat = '60000000-0000-4000-8000-000000000001', names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const members = [anna, ben].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0 }));
  const head = { id: chat, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, members };
  const now = Date.now(), at = seq => new Date(now - (30 - seq) * 60000).toISOString();
  const say = (seq, who, text, more = {}) => ({ id: '70000000-0000-4000-8000-00000000000' + seq, seq, sender: who.id, text, note: null, about: null, created: at(seq), ...more });
  const messages = [
    say(1, ben, 'Zement ist bestellt, kommt Donnerstag.'),
    say(2, anna, 'Wer holt die Steine?', { key: 'k2' }),
    say(3, ben, 'Ich am Samstag mit dem Anhänger.'),
    say(4, anna, 'Und das Dach schauen wir nächste Woche an.', { key: 'k4' }),
  ];
  const marks = [
    { message: messages[0].id, label: 'Terrasse', own: true },
    { message: messages[1].id, label: 'Terrasse', own: false },
    { message: messages[3].id, label: 'Dach', own: true },
  ];
  const links = [{ message: messages[3].id, how: 'made', kind: 'project', id: '80000000-0000-4000-8000-000000000001', title: 'Haus' }];
  const waitingTask = '90000000-0000-4000-8000-000000000001';
  // The chat of a marked message need not be the one the question stands in.
  const beside = '60000000-0000-4000-8000-000000000009';
  // The server says what each tool is called with the step (`label`, `tool_contract.json`).
  const toolSaid=rows=>rows.map(row=>row.step&&row.step.kind==='tool'?{...row,label:({lumen_bookmarks_save:'Lesezeichen speichern',lumen_drive_copy:'Drive-Datei kopieren',lumen_drive_create_folder:'Drive-Ordner anlegen',lumen_drive_edit:'Datei oder Ordner ändern',lumen_drive_pdf_export:'PDF aus Drive-Dateien erstellen',lumen_house_call:'Im Haus schalten',lumen_inbox_change:'Mail im Postfach ändern',lumen_inbox_contact_archive:'Kontakt-Papierkorb ändern',lumen_inbox_contact_save:'Kontakt speichern',lumen_inbox_organize:'Mail in der Inbox sortieren',lumen_inbox_task_create:'Aufgabe speichern',lumen_notes_create:'Notiz anlegen',lumen_notification_remind:'Erinnerung anlegen',lumen_project_create:'Projekt anlegen',lumen_project_link:'In ein Projekt legen',lumen_project_task_archive:'Aufgabe im Projekt in den Papierkorb legen oder wiederherstellen',lumen_project_task_update:'Aufgabe im Projekt ändern',lumen_project_update:'Projekt ändern',lumen_project_task_create:'Aufgabe in einem Projekt',lumen_project_task_remind:'Erinnerung für eine Aufgabe im Projekt setzen',lumen_project_unlink:'Verknüpfung aus einem Projekt entfernen'})[row.step.tool]}:row);
  let runs = [], acts = [];
  const soon = new Date(now + 20 * 3600_000); soon.setHours(14, 0, 0, 0);
  if (soon.getTime() - now > 24 * 3600_000) soon.setTime(now + 3 * 3600_000);
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => { localStorage.setItem('lumen-language', 'de'); });
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [{ ...head, unread: 0, last: messages.at(-1) }], names });
    if (path === '/api/chats/' + chat && method === 'GET') return send({ ...head, admin: false, messages, marks, reactions: [], links, names, pins: [], older: false, more: false, runs });
    if (path === '/api/chats/' + chat + '/lumen') { const body = request.postDataJSON(); asked.push(body.prompt); runs = [{ task: '91000000-0000-4000-8000-000000000001', key: body.key, message: null, created: new Date().toISOString(), state: 'completed', question: body.prompt, result: 'Zement ist bestellt. Offen ist, wer die Steine holt.' }]; return send({ task: '91000000-0000-4000-8000-000000000001' }); }
    if (path.endsWith('/mark') && method === 'DELETE') { removed.push(path); return send({ id: chat }); }
    if (path === '/api/calendar/overview') return send([{ id: 'a0000000-0000-4000-8000-000000000001', title: 'Haus', role: 'owner', revision: 1, owner_name: 'Anna' }]);
    if (path === '/api/calendar/search') return send({ items: [{ id: 'b', title: 'Bauleiter auf der Baustelle mit einem sehr langen Titel, der umbrechen muss', start: soon.toISOString() }], next: null, total: 1, complete: true });
    if (path === '/api/tasks/' + waitingTask + '/tool-approvals') return send([{ id: 'c1', title: 'Als „Terrasse“ markieren?', together: true, lines: [], note: 'Die Nachrichten bleiben, wo sie sind. Alle Mitglieder des Chats „Gartenhaus“ sehen die Markierung.', body: 'Ben: Zement ist bestellt, kommt Donnerstag.\nBen: Ich am Samstag mit dem Anhänger.', device_name: 'Gartenhaus', expires_at: new Date(now + 3600_000).toISOString() }]);
    if (path === '/api/tasks/' + waitingTask + '/approvals/tool/c1') { decided.push(request.postDataJSON()); return send({}); }
    if (path === '/api/chats/' + chat + '/read') return send({});
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (path === '/api/acts') return send(toolSaid(acts));
    if (['/api/inbox/accounts', '/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions'].includes(path)) return send([]);
    return send({});
  });
  const main = page.locator('#main-content');
  const bubble = text => page.locator('.ch-message').filter({ hasText: text });
  const wide = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const results = {};
  for (const [label, size] of [['1280', { width: 1280, height: 860 }], ['375', { width: 375, height: 780 }]]) {
    const one = results[label] = {};
    asked.length = 0; removed.length = 0; decided.length = 0; runs = [];
    await page.setViewportSize(size);
    await page.goto(origin + '/?app=chat');
    // The appointment card stands in the list of chats.
    const card = main.getByRole('button', { name: /Tippen: Was muss ich wissen/ });
    await card.waitFor({ timeout: 15000 });
    one.card = (await card.innerText()).replace(/\n/g, ' | ');
    one.listOverflow = await wide();
    await main.getByRole('button', { name: /Gartenhaus/ }).first().click();
    await page.locator('.ch-stream .ch-bubble').first().waitFor();
    assert(await page.locator('.ch-mark[title="Gehört zu „Terrasse“"]').count() === 2, 'two messages carry the mark');
    assert(await page.locator('.ch-mark[title="Abgehakt"]').count() === 1, 'the one in the notes of a project is ticked off');
    one.chatOverflow = await wide();
    // A tap on a mark asks what belongs to it; the panel then offers to tick it off.
    await bubble('Zement').getByRole('button', { name: /Terrasse/ }).click();
    await page.getByRole('button', { name: '„Terrasse“ abhaken' }).waitFor();
    assert(asked.at(-1).includes('Was gehört zu „Terrasse“?'), 'asked: ' + asked.at(-1));
    one.panelOverflow = await wide();
    await page.getByRole('button', { name: '„Terrasse“ abhaken' }).click();
    await page.waitForTimeout(200);
    assert(asked.at(-1).includes('Hak „Terrasse“ ab'), 'ticked: ' + asked.at(-1));
    // Marking: select messages, give the name.
    await page.goto(origin + '/?app=chat&chat=' + chat);
    await page.locator('.ch-stream .ch-bubble').first().waitFor();
    await bubble('Steine').locator('button.ch-more').click({ force: true });
    await page.getByRole('button', { name: 'Nachrichten auswählen' }).click();
    await bubble('Anhänger').getByRole('checkbox').check();
    const selection = page.locator('.ch-selection');
    await selection.getByRole('button', { name: 'Anderer Name' }).click();
    await selection.getByRole('textbox', { name: 'Wozu gehört das?' }).fill('Einkauf');
    one.selectionOverflow = await wide();
    await page.keyboard.press('Enter');
    await page.waitForTimeout(250);
    assert(asked.at(-1).includes('Gehört zu „Einkauf“: die Nachrichten Nummer 2, 3.'), 'marking: ' + asked.at(-1));
    // Taking a mark away from the menu of the message; only her own offers it.
    await page.goto(origin + '/?app=chat&chat=' + chat);
    await page.locator('.ch-stream .ch-bubble').first().waitFor();
    await bubble('Steine').locator('button.ch-more').click({ force: true });
    assert(await page.getByRole('button', { name: /Markierung „Terrasse“ entfernen/ }).count() === 0, 'another one’s mark offers no removal');
    await bubble('Steine').locator('button.ch-more').click({ force: true });
    await bubble('Zement').locator('button.ch-more').click({ force: true });
    await page.getByRole('button', { name: /Markierung „Terrasse“ entfernen/ }).click();
    await page.waitForTimeout(250);
    assert(removed.length === 1 && removed[0].endsWith(messages[0].id + '/mark'), 'removed: ' + removed);
    // The card that asks for her yes, and the line that takes it back.
    runs = [{ task: waitingTask, key: 'r1', message: null, created: at(20), state: 'waiting_approval', question: 'Gehört zu „Terrasse“: die Nachrichten Nummer 1, 3.' }];
    await page.goto(origin + '/?app=chat&chat=' + chat);
    await page.getByRole('button', { name: 'Lumen öffnen' }).click();
    await page.getByRole('heading', { name: 'Als „Terrasse“ markieren?' }).waitFor();
    one.approvalOverflow = await wide();
    await page.getByRole('button', { name: 'Erlauben', exact: true }).click();
    await page.waitForTimeout(250);
    assert(decided.length === 1 && decided[0].allow === true, 'decided: ' + JSON.stringify(decided));
    runs = [{ task: waitingTask, key: 'r1', message: null, created: at(20), state: 'completed', question: 'Gehört zu „Terrasse“: die Nachrichten Nummer 1, 3.', result: 'Erledigt. Die Quelle: [Mail vom Bauleiter](/?app=inbox&mail=c0000000-0000-4000-8000-000000000001)', marked: [{ chat: beside, message: messages[0].id }] }];
    await page.goto(origin + '/?app=chat&chat=' + chat);
    await page.getByRole('button', { name: 'Lumen öffnen' }).click();
    await page.getByText('Markiert.').waitFor();
    removed.length = 0;
    await page.locator('.ch-marked').getByRole('button', { name: 'Zurücknehmen' }).click();
    await page.waitForTimeout(250);
    assert(removed.length === 1 && removed[0] === '/api/chats/' + beside + '/messages/' + messages[0].id + '/mark', 'undo in the chat of the message: ' + removed);
    // The source link of an answer opens in the app.
    await page.getByRole('link', { name: 'Mail vom Bauleiter' }).click();
    await page.waitForTimeout(400);
    one.afterSource = new URL(page.url()).search;
    // Ticking off: the card of the held notes shows them whole and as stored, comments and link targets too.
    const note = 'Alte Notiz. '.repeat(20) + '\n\n## Terrasse\n\n**Entschieden**\n\n- Zement kommt Donnerstag [1](/?app=chat&chat=' + chat + '&message=1)\n\n**Offen**\n\n- Wer holt die Steine? [2](/?app=chat&chat=' + chat + '&message=2)\n<!-- unsichtbar, wenn gerendert -->';
    acts = [{ id: 'd1', task_id: waitingTask, can_decide: true, area: 'projects', title: 'Projekt „Haus“ ändern', state: 'proposed', asked: true, error: '', created: at(20), why: [], step: { kind: 'tool', tool: 'lumen_project_update', arguments: { project_id: 'p1', revision: 2, title: 'Haus', notes: note }, back: 'project_update' } },
      // Every other held change waits in the same card, with the call as it was made, and says it has no way back.
      { id: 'd2', task_id: waitingTask, can_decide: true, area: 'files', title: 'Änderung von Lumen', state: 'proposed', asked: true, error: '', created: at(20), why: [], step: { kind: 'tool', tool: 'lumen_drive_create_folder', arguments: { name: 'Ablage' } } }];
    runs = [{ task: waitingTask, key: 'r2', message: null, created: at(21), state: 'waiting_approval', steps: 2, question: 'Hak „Terrasse“ ab.' }];
    await page.goto(origin + '/?app=chat&chat=' + chat);
    await page.getByRole('button', { name: 'Lumen öffnen' }).click();
    const stored = page.locator('.approval-card li', { has: page.locator('strong', { hasText: /^Projekt/ }) }).locator('pre.words');
    await stored.waitFor();
    assert((await stored.textContent()).includes(note), 'the card shows the notes exactly as they are stored');
    await stored.evaluate(box => { box.scrollTop = box.scrollHeight; });
    one.notesOverflow = await wide();
    const general = page.locator('.approval-card', { hasText: 'Drive-Ordner anlegen' }).first();
    await general.waitFor();
    const said = (await general.innerText()).replace(/\s+/g, ' ');
    assert(said.includes('Das lässt sich nicht zurücknehmen.') && said.includes('Name: Ablage'), 'the general step says what it does and that it stays: ' + said);
    assert(!said.includes('lumen_drive_create_folder') && !said.includes('Werkzeug:') && !said.includes('{'), 'no raw tool name and no raw JSON: ' + said);
    one.generalStep = said.slice(0, 200);
    // The same steps once done: the one button names a long title and stays inside the side field (295 px inside at 1440).
    const wordy = 'Notiz mit einem sehr langen Titel zum Treffen am Gartenzaun ' + 'Donaudampfschifffahrtsgesellschaftskapitaen'.repeat(2);
    acts = [{ id: 'e2', task_id: waitingTask, can_decide: false, can_undo: false, area: 'files', title: 'Änderung von Lumen', state: 'done', asked: true, error: '', created: at(20), why: [], step: { kind: 'tool', tool: 'lumen_drive_create_folder', arguments: { name: 'Ablage' } } },
      { id: 'e1', task_id: waitingTask, can_decide: false, can_undo: true, area: 'notes', title: wordy, state: 'done', asked: true, error: '', created: at(20), why: [], step: { kind: 'note', title: wordy, body: '' } }];
    runs = [{ task: waitingTask, key: 'r2b', message: null, created: at(21), state: 'completed', steps: 2, question: 'Leg das an.' }];
    await page.goto(origin + '/?app=chat&chat=' + chat);
    await page.getByRole('button', { name: 'Lumen öffnen' }).click();
    await page.locator('.ch-side[aria-label=Lumen] button', { hasText: /^Zurücknehmen: Notiz mit einem/ }).waitFor();
    one.doneButton = await page.evaluate(() => {
      const side = document.querySelector('.ch-side[aria-label=Lumen]'), body = side.querySelector('.ch-sidebody'), button = [...side.querySelectorAll('button')].find(b => b.textContent.startsWith('Zurücknehmen:'));
      const a = button.getBoundingClientRect(), b = side.getBoundingClientRect();
      return { inside: a.left >= b.left && a.right <= b.right, body: body.scrollWidth <= body.clientWidth, page: document.documentElement.scrollWidth <= innerWidth, side: Math.round(b.width) };
    });
    assert(one.doneButton.inside && one.doneButton.body && one.doneButton.page, 'the long undo button stays inside the side field: ' + JSON.stringify(one.doneButton));
    acts = [];
    // A window that may not read the steps is told that something waits, not "Erledigt".
    runs = [{ task: waitingTask, key: 'r3', message: null, created: at(22), state: 'completed', steps: null, waiting: 1, question: null, result: null }];
    await page.goto(origin + '/?app=chat&chat=' + chat);
    await page.getByRole('button', { name: 'Lumen öffnen' }).click();
    await page.getByText('Wartet auf deine Erlaubnis im Browser oder am Handy').waitFor();
    assert(!(await page.locator('.ch-side[aria-label=Lumen]').innerText()).includes('Erledigt'), 'no Erledigt while a step waits');
    one.waitingHint = true;
    runs = [];

    // The appointment card asks beside the chat.
    asked.length = 0;
    await page.goto(origin + '/?app=chat');
    await card.click();
    await page.waitForFunction(() => document.querySelector('#ch-side textarea')?.value.startsWith('Was muss ich vor meinem Termin am'));
    assert(!asked.length, 'sent by the tap: ' + asked);
    await page.getByRole('button', { name: 'An Lumen senden', exact: true }).click();
    await page.waitForTimeout(500);
    assert(asked.length === 1 && asked[0].startsWith('Was muss ich vor meinem Termin am') && !asked[0].includes('Gartenhaus'), 'next, without the chat: ' + asked);
    one.again = await page.getByRole('button', { name: 'Um 9:30 nochmal zeigen' }).count();
    one.nextOverflow = await wide();
  }
  return { results, errors };
}
