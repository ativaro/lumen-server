async page => {
  // The line under a message says what was made and, after it, the name of this one. The name comes from the step as the server holds it,
  // from wherever it keeps it: the title or name the call was given, or, when the call only carries an id, the name the route hands over
  // for that id (`names`). A step that holds none says the kind alone. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const proof = process.env.LUMEN_PROOF || '', errors = [];
  const person = (id, name) => ({ id: '40000000-0000-4000-8000-00000000000' + id, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + id, admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben');
  const room = '60000000-0000-4000-8000-000000000001', task = '90000000-0000-4000-8000-000000000001';
  const people = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const members = [anna, ben].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0 }));
  const at = seq => new Date(Date.now() - (30 - seq) * 60000).toISOString();
  const messages = [{ id: '70000000-0000-4000-8000-000000000001', seq: 1, sender: ben.id, text: 'Bitte kümmere dich um den Umzug.', note: null, about: null, created: at(1) }];
  const chat = { id: room, kind: 'group', name: 'Umzug Büro', icon: 'house', muted: false, unread: 0, members, last: messages[0] };
  const act = (id, tool, call, names = {}) => ({ id, task_id: task, can_decide: false, can_undo: false, area: 'tasks', title: 'Änderung von Lumen', state: 'done', asked: true, error: '', created: at(20), why: [],
    step: { kind: 'tool', tool, arguments: call, back: false }, names });
  // The server says what each tool is called with the step (`label`, `tool_contract.json`).
  const toolSaid=rows=>rows.map(row=>row.step&&row.step.kind==='tool'?{...row,label:({lumen_bookmarks_save:'Lesezeichen speichern',lumen_drive_copy:'Drive-Datei kopieren',lumen_drive_create_folder:'Drive-Ordner anlegen',lumen_drive_edit:'Datei oder Ordner ändern',lumen_drive_pdf_export:'PDF aus Drive-Dateien erstellen',lumen_house_call:'Im Haus schalten',lumen_inbox_change:'Mail im Postfach ändern',lumen_inbox_contact_archive:'Kontakt-Papierkorb ändern',lumen_inbox_contact_save:'Kontakt speichern',lumen_inbox_organize:'Mail in der Inbox sortieren',lumen_inbox_task_create:'Aufgabe speichern',lumen_notes_create:'Notiz anlegen',lumen_notification_remind:'Erinnerung anlegen',lumen_project_create:'Projekt anlegen',lumen_project_link:'In ein Projekt legen',lumen_project_task_archive:'Aufgabe im Projekt in den Papierkorb legen oder wiederherstellen',lumen_project_task_update:'Aufgabe im Projekt ändern',lumen_project_update:'Projekt ändern',lumen_project_task_create:'Aufgabe in einem Projekt',lumen_project_task_remind:'Erinnerung für eine Aufgabe im Projekt setzen',lumen_project_unlink:'Verknüpfung aus einem Projekt entfernen'})[row.step.tool]}:row);
  const acts = [
    act('s1', 'lumen_notes_create', { title: 'Angebot' }),
    act('s2', 'lumen_inbox_task_create', { name: '  Kartons bestellen  ' }),
    act('s3', 'lumen_notes_create', { resource_id: 'r-1' }, { 'r-1': 'Mietvertrag' }),
    act('s4', 'lumen_notification_remind', { message_id: 'm-1' }, { 'm-1': 'Aufzug klären' }),
    act('s5', 'lumen_notes_create', { text: 'nichts, was ein Name wäre' }),
    act('s6', 'lumen_inbox_task_create', { resource_id: 'r-unbekannt' }, {}),
  ];
  const runs = [{ task, key: 'ra', message: null, about: 1, created: at(21), state: 'completed', steps: acts.length, waiting: 0, question: 'Mach das.', result: 'Erledigt.' }];
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => { localStorage.setItem('lumen-language', sessionStorage.getItem('test-language') || 'de'); });
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname, send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats') return send({ chats: [chat], names: people });
    if (path === '/api/chats/' + room) return send({ ...chat, admin: false, messages, marks: [], reactions: [], links: [], names: people, pins: [], older: false, more: false, runs });
    if (path === '/api/acts') return send(toolSaid(acts));
    if (/^\/api\/tasks\/[^/]+\/tool-approvals$/.test(path)) return send([]);
    if (path.endsWith('/read')) return send({});
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (path === '/api/calendar/overview') return send([]);
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions'].includes(path)) return send([]);
    return send({});
  });
  const wide = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const expected = {
    de: ['Erledigt: Notiz anlegen · Angebot', 'Erledigt: Aufgabe speichern · Kartons bestellen', 'Erledigt: Notiz anlegen · Mietvertrag', 'Erledigt: Erinnerung anlegen · Aufzug klären', 'Erledigt: Notiz anlegen', 'Erledigt: Aufgabe speichern'],
    en: ['Completed: Create note · Angebot', 'Completed: Save task · Kartons bestellen', 'Completed: Create note · Mietvertrag', 'Completed: Create reminder · Aufzug klären', 'Completed: Create note', 'Completed: Save task'],
  };
  const results = {};
  for (const [language, look, size] of [['de', 'glass', { width: 1440, height: 900 }], ['en', 'midnight', { width: 375, height: 780 }], ['de', 'midnight', { width: 375, height: 780 }], ['en', 'glass', { width: 1440, height: 900 }]]) {
    const label = language + '-' + look + '-' + size.width;
    await page.evaluate(([code, theme]) => { sessionStorage.setItem('test-language', code); localStorage.setItem('lumen-language', code); localStorage.setItem('lumen-appearance', theme); }, [language, look]);
    await page.setViewportSize(size);
    await page.goto(origin + '/?app=chat&chat=' + room);
    await page.locator('.lk-made').first().waitFor({ timeout: 15000 });
    const shown = (await page.locator('.lk-made').allInnerTexts()).join('\n').split('\n').map(row => row.trim()).filter(Boolean);
    results[label] = shown;
    for (const line of expected[language]) assert(shown.includes(line), label + ': missing line "' + line + '" in ' + JSON.stringify(shown));
    // No line says an id or the name of a field instead of a name.
    assert(!shown.join('\n').match(/r-1|m-1|r-unbekannt|nichts, was ein Name/), label + ': an id or a text stands where a name belongs: ' + JSON.stringify(shown));
    assert(await wide() <= 0, label + ': overflow ' + await wide());
    if (proof) await page.screenshot({ path: `${proof}/namen-${label}.png` });
  }
  assert(errors.length === 0, 'page errors: ' + errors.join(' | '));
  return results;
}
