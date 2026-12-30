async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const assert = (ok, reason) => { if (!ok) throw Error(reason); };
  const id = '40000000-0000-4000-8000-000000000001';
  const routine = '60000000-0000-4000-8000-000000000001', note = '60000000-0000-4000-8000-000000000002';
  const task = {id, conversation_id:id, title:'Morgens früher', kind:'assistant', can_write:true, state:'completed', result:'', prompt:'Sag mir das früher.', created:'2026-12-17T12:00:00Z', revision:1, attachments:[]};
  const prompt = 'Sag um halb sieben, was heute ansteht. ' + 'Nenne jeden Termin mit seiner Uhrzeit. '.repeat(12) + 'Ende des Auftrags.';
  const step = {id:'50000000-0000-4000-8000-000000000001', task_id:id, state:'proposed', can_decide:true, title:'Von Lumen ausgeführt', label:'Routine bearbeiten', why:[], error:'',
    step:{kind:'tool', tool:'lumen_routine_edit', arguments:{id:routine, revision:2, prompt, trigger:'schedule', cron:'30 6 * * *', source_ids:[note], enabled:true}},
    names:{[routine]:'Morgenüberblick', [note]:'Wochenplan'}};
  // Ending a wake of another conversation: the card says that it ends, not that something is switched off.
  const wake = '60000000-0000-4000-8000-000000000003';
  const ending = {...step, id:'50000000-0000-4000-8000-000000000002',
    step:{kind:'tool', tool:'lumen_routine_edit', arguments:{id:wake, revision:1, end:true}}, names:{[wake]:'Pakete prüfen'}};
  // Switching on without saying what: the server names the stored text and start beside the routine (`<id>:<field>`).
  const on = (number, name, stored, args = {}) => {
    const target = '60000000-0000-4000-8000-00000000001' + number;
    return {...step, id:'50000000-0000-4000-8000-00000000001' + number, step:{kind:'tool', tool:'lumen_routine_edit', arguments:{id:target, revision:1, ...args, enabled:true}},
      names:{[target]:name, ...Object.fromEntries(Object.entries(stored).map(([key, value]) => [target + ':' + key, value]))}};
  };
  // A command that looks first stands word for word.
  const command = 'curl -fsS https://example.org/preise | grep -c "9 CHF" | tee ~/.lumen-keep/preise';
  const stored = on(0, 'Wochenschluss', {prompt, trigger:'schedule', cron:'0 16 * * 5', timezone:'Europe/Zurich', check_claim:'Jede Rechnung steht in der Tabelle.', check_command:command});
  // Starts in words: days of the week or of the month at one time of day; anything else stands as written.
  const starts = [['30 7 * * 1,3,5', 'Montags, Mittwochs, Freitags, 07:30'], ['0 10 * * 6-7', 'Samstags, Sonntags, 10:00'],
    ['0 9 1,15 * *', 'Monatlich am Tag 1, 15, 09:00'], ['*/15 * * * *', '*/15 * * * *'], ['0 9 1 * 1', '0 9 1 * 1']];
  const worded = starts.map(([cron], index) => on(index + 1, 'Start ' + index, {}, {trigger:'schedule', cron, timezone:null}));
  // All that starts, in words: the filters, the chosen notes, the chat or mailbox, the handed services.
  const inbox = '60000000-0000-4000-8000-000000000004', room = '60000000-0000-4000-8000-000000000005';
  const mail = on(6, 'Neue Rechnung', {trigger:'mail.received', senders:'@firma.example, Anna', mail_account:inbox, source_ids:'Wochenplan', service_refs:'Haus', prompt:'Lege sie ab.'});
  mail.names[inbox] = 'Privatpost';
  const talk = on(7, 'Gartenfrage', {trigger:'chat.message', words:'Schlauch, Regen', chat_id:room, only_new:'true', once:'true', prompt:'Antworte.'});
  talk.names[room] = 'Garten';
  // A wake that waits for a computer or a command says so in words.
  const waiting = [on(8, 'Rechnerwecken', {trigger:'computer.back'}), on(9, 'Befehlswecken', {trigger:'command.done'})];
  const steps = [step, ending, stored, ...worded, mail, talk, ...waiting];
  // The list of routines says the same start in the same words.
  const listed = {id:'60000000-0000-4000-8000-000000000020', name:'Wochenrückblick', prompt:'Fasse die Woche zusammen.', kind:'assistant', trigger:'schedule', interval_minutes:1440, cron:'0 16 * * 5', timezone:'Europe/Zurich',
    source_ids:[], service_refs:[], enabled:true, revision:1, next_run:null, project_error:'', can_write:true, event_key:false, event_last:null, last_run:null, code_entry_id:null};
  await page.unrouteAll({behavior:'wait'});
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  await page.route('**/api/**', route => {
    const pathname = new URL(route.request().url()).pathname;
    let json = {items:[], sources:[], changes:[]};
    if (['/api/documents', '/api/files', '/api/services', '/api/vault/assistant/requests', '/api/vault/assistant/catalogue', '/api/translate/pdf'].includes(pathname)
        || ['/tools', '/history', '/proposals', '/tool-approvals'].some(s => pathname.endsWith(s))) json = [];
    if (pathname === '/api/acts') json = steps;
    if (pathname === '/api/routines') json = [listed];
    if (pathname === '/api/inbox/accounts') json = [];
    if (pathname === '/api/chats') json = {chats:[], names:{}};
    if (pathname === '/api/automation-budget') json = {used:0, remaining:1, limit:1, max_limit:1, revision:1};
    if (pathname === '/api/notifications/delivery') json = {quiet_from:22, quiet_until:7, timezone:'Europe/Zurich'};
    if (pathname === '/api/code-library') json = {items:[], next:null};
    if (pathname === '/api/notifications') json = {items:[], next:null, unread:0};
    if (pathname === '/api/health') json = {worker:true};
    if (pathname === '/api/me') json = {user:{id:'30000000-0000-4000-8000-000000000001', name:'Lumen QA', email:'fixture@example.test', csrf:'synthetic'}, can_create:true};
    if (pathname === '/api/tasks') json = [task];
    if (pathname === '/api/tasks/' + id) json = task;
    if (pathname === '/api/conversations') json = {items:[task], next:null};
    if (pathname === '/api/events/stream') return route.fulfill({contentType:'text/event-stream', body:': fixture\n\n'});
    return route.fulfill({json});
  });
  for (const [width, height] of [[1280, 800], [390, 844]]) {
    await page.setViewportSize({width, height});
    await page.goto(origin + '/?app=conversations&task=' + id);
    const words = page.locator('.approval-card .words');
    await words.nth(steps.length - 1).waitFor();
    const texts = await words.allInnerTexts();
    const [text, end] = ['Morgenüberblick', 'Pakete prüfen'].map(name => texts.find(t => t.includes(name)) || '');
    for (const line of ['Routine: Pakete prüfen', 'Wecken beenden: ja'])
      assert(end.includes(line), width + ': the card misses “' + line + '” in ' + end);
    assert(!end.includes(wake) && !end.includes('Eingeschaltet'), width + ': the ending card says it wrong: ' + end);
    // The routine, its sources and its start in words, the new text whole.
    for (const line of ['Routine: Morgenüberblick', 'Auftrag: ' + prompt, 'Auslöser: Zeitplan', 'Zeitplan: Täglich, 06:30', 'Quellen: Wochenplan', 'Eingeschaltet: ja'])
      assert(text.includes(line), width + ': the card misses “' + line.slice(0, 60) + '” in ' + text);
    assert(!text.includes(routine) && !text.includes(note), width + ': the card shows a number: ' + text);
    const whole = texts.find(t => t.includes('Wochenschluss')) || '';
    for (const line of ['Routine: Wochenschluss', 'Auftrag: ' + prompt, 'Auslöser: Zeitplan', 'Zeitplan: Freitags, 16:00', 'Zeitzone: Europe/Zurich', 'Soll gelten: Jede Rechnung steht in der Tabelle.', 'Vorher nachsehen: ' + command, 'Eingeschaltet: ja'])
      assert(whole.includes(line), width + ': the card that switches on misses “' + line.slice(0, 60) + '” in ' + whole);
    const rules = [['Neue Rechnung', ['Auslöser: Bei neuer Mail', 'Absender: @firma.example, Anna', 'Postfach: Privatpost', 'Quellen: Wochenplan', 'Dienste: Haus', 'Auftrag: Lege sie ab.']],
      ['Gartenfrage', ['Auslöser: Wenn in einem Chat geschrieben wird', 'Nur beim nächsten Mal: ja', 'Nur wenn es Neues gibt: ja', 'Stichworte: Schlauch, Regen', 'Chat: Garten', 'Auftrag: Antworte.']]];
    for (const [name, lines] of rules) {
      const card = texts.find(t => t.includes(name)) || '';
      for (const line of lines) assert(card.includes(line), width + ': the card misses “' + line + '” in ' + card);
      assert(!card.includes(inbox) && !card.includes(room), width + ': the card shows a number: ' + card);
    }
    for (const [name, said] of [['Rechnerwecken', 'Sobald der Rechner wieder da ist'], ['Befehlswecken', 'Sobald der Befehl fertig ist']])
      assert((texts.find(t => t.includes(name)) || '').includes('Auslöser: ' + said), width + ': the card misses “' + said + '”');
    starts.forEach(([, said], index) => {
      const card = texts.find(t => t.includes('Start ' + index)) || '';
      for (const line of ['Zeitplan: ' + said + '\n', 'Zeitzone: deine Zeitzone'])
        assert(card.includes(line), width + ': the card misses “' + line + '” in ' + card);
    });
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), width + ': wider than the window');
    // The card lists its steps newest first: each picture is found by the name on it.
    if (screenshot) for (const [picture, name] of [['wecken', 'Pakete prüfen'], ['aendern', 'Morgenüberblick'], ['einschalten', 'Wochenschluss'], ['start', 'Start 2'], ['mail', 'Neue Rechnung']]) {
      await words.filter({hasText:name}).scrollIntoViewIfNeeded(); await screenshot('routine-karte-' + picture + '-' + width);
    }
    await page.goto(origin + '/?app=routines');
    await page.locator('#main-content').getByText('Freitags, 16:00').first().waitFor();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), width + ': the list is wider than the window');
    if (screenshot) await screenshot('routine-liste-' + width);
  }
}
