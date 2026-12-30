async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const assert = (ok, reason) => { if (!ok) throw Error(reason); };
  const id = '40000000-0000-4000-8000-000000000001';
  const task = {id, conversation_id:id, title:'Zwei Schritte', kind:'assistant', can_write:true, state:'running', result:'', prompt:'Leg beides an.', created:'2026-12-17T12:00:00Z', revision:1, attachments:[]};
  const step = (n, title) => ({id:'50000000-0000-4000-8000-00000000000' + n, task_id:id, state:'proposed', can_decide:true, title, why:[], error:'', step:{kind:'note', title, body:''}, names:{}});
  // The server says what each tool is called with the step (`label`, `tool_contract.json`).
  const toolSaid=rows=>rows.map(row=>row.step&&row.step.kind==='tool'?{...row,label:({lumen_bookmarks_save:'Lesezeichen speichern',lumen_drive_copy:'Drive-Datei kopieren',lumen_drive_create_folder:'Drive-Ordner anlegen',lumen_drive_edit:'Datei oder Ordner ändern',lumen_drive_pdf_export:'PDF aus Drive-Dateien erstellen',lumen_house_call:'Im Haus schalten',lumen_inbox_change:'Mail im Postfach ändern',lumen_inbox_contact_archive:'Kontakt-Papierkorb ändern',lumen_inbox_contact_save:'Kontakt speichern',lumen_inbox_organize:'Mail in der Inbox sortieren',lumen_inbox_task_create:'Aufgabe speichern',lumen_notes_create:'Notiz anlegen',lumen_notification_remind:'Erinnerung anlegen',lumen_project_create:'Projekt anlegen',lumen_project_link:'In ein Projekt legen',lumen_project_task_archive:'Aufgabe im Projekt in den Papierkorb legen oder wiederherstellen',lumen_project_task_update:'Aufgabe im Projekt ändern',lumen_project_update:'Projekt ändern',lumen_project_task_create:'Aufgabe in einem Projekt',lumen_project_task_remind:'Erinnerung für eine Aufgabe im Projekt setzen',lumen_project_unlink:'Verknüpfung aus einem Projekt entfernen'})[row.step.tool]}:row);
  let acts = [step(1, 'Notiz eins')];
  const decided = [], undone = [];
  let asked = [], answered, feed = [];
  await page.unrouteAll({behavior:'wait'});
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  await page.route('**/api/**', route => {
    const pathname = new URL(route.request().url()).pathname;
    if (route.request().method() === 'POST' && pathname.endsWith('/decision')) {
      decided.push(...route.request().postDataJSON().ids);
      return route.fulfill({json:{}});
    }
    if (route.request().method() === 'POST' && pathname.endsWith('/undo')) {
      undone.push(...route.request().postDataJSON().ids);
      return route.fulfill({json:{}});
    }
    if (route.request().method() === 'POST' && pathname.includes('/approvals/tool/')) {
      answered = route.request().postData();
      return route.fulfill({json:{state:'queued'}});
    }
    let json = {items:[], sources:[], changes:[]};
    if (['/api/documents', '/api/files', '/api/services', '/api/vault/assistant/requests', '/api/vault/assistant/catalogue', '/api/translate/pdf'].includes(pathname)
        || ['/tools', '/history', '/proposals', '/tool-approvals', '/events', '/devices', '/handoffs'].some(s => pathname.endsWith(s))) json = [];
    if (pathname.endsWith('/tool-approvals')) json = asked;
    if (pathname === '/api/acts') json = toolSaid(acts);
    if (pathname === '/api/notifications') json = {items:[], next:null, unread:0};
    if (pathname === '/api/notifications/feed') json = {items:feed, next:null};
    if (pathname === '/api/health') json = {worker:true};
    if (pathname === '/api/me') json = {user:{id:'30000000-0000-4000-8000-000000000001', name:'Lumen QA', email:'fixture@example.test', csrf:'synthetic'}, can_create:true};
    if (pathname === '/api/tasks') json = [task];
    if (pathname === '/api/tasks/' + id) json = task;
    if (pathname === '/api/conversations') json = {items:[task], next:null};
    if (pathname === '/api/events/stream') return route.fulfill({contentType:'text/event-stream', body:': fixture\n\n'});
    return route.fulfill({json});
  });
  const yes = page.locator('.approval-card').getByRole('button', {name:'Erlauben', exact:true});
  for (const [width, height] of [[1280, 800], [375, 760]]) {
  await page.setViewportSize({width, height});
  Object.assign(task, {state:'running'});
  acts = [step(1, 'Notiz eins')];
  decided.length = 0;
  await page.goto(origin + '/?app=conversations&task=' + id);
  await yes.waitFor();
  // While the run works the card holds the steps it has so far and cannot be pressed (N16-7: a card caught then names one step).
  assert(await page.locator('.approval-card li').count() === 1, 'The card of a run at work names the one step held so far');
  assert(await yes.isDisabled(), 'Allowed while the run still works');
  assert(await page.locator('.approval-card').getByRole('button', {name:'Nicht jetzt'}).isDisabled(), 'Declined while the run still works');
  // Queued but not yet waiting for anything: still at work. Waiting for the model provider: the card is complete for now and
  // the server takes her yes (`wake` tells the run later).
  Object.assign(task, {state:'queued', engine_trace:null});
  await page.reload();
  await yes.waitFor();
  assert(await yes.isDisabled(), 'Allowed while the run is queued for its next turn');
  task.engine_trace = {provider:{state:'waiting'}};
  await page.reload();
  await yes.waitFor();
  await page.waitForFunction(() => [...document.querySelectorAll('.approval-card button')].every(button => !button.disabled), null, {timeout:5000}).catch(() => assert(false, 'No yes while the run waits for the provider'));
  if (screenshot) { await yes.scrollIntoViewIfNeeded(); await screenshot('schritte-wartet-' + width); }
  delete task.engine_trace;
  // All steps collected: one card, one yes for all of them.
  task.state = 'completed';
  acts = [step(2, 'Notiz zwei'), step(1, 'Notiz eins')];
  await page.reload();
  await page.getByText('Notiz zwei', {exact:true}).waitFor();
  assert(await yes.isEnabled(), 'Not allowed to decide after the run ended');
  const named = await page.locator('.approval-card li > strong').allInnerTexts();
  await yes.click();
  for (let i = 0; i < 50 && decided.length < 2; i++) await page.waitForTimeout(100);
  assert(decided.join() === acts.map(row => row.id).reverse().join(), 'Steps decided: ' + decided.join());
  // Her one yes decides exactly the steps the card names, in the order it names them.
  const said = decided.map(id => acts.find(row => row.id === id).title).join();
  assert(named.join() === said, 'The card names ' + named.join() + ' but her yes decided ' + said);
  // A quiet time says once that notices wait; chats that still come through are named.
  // The reason is stored as the two sentences the program writes (`wake::ask_quiet`); the second one is said before her yes too.
  const past = '„Weckt dich“ der Infrastruktur kommt trotzdem.';
  const quiet = (why, except) => ({...step(3, 'Ruhe bis 21.12.'), why:[why, past], step:{kind:'quiet', until:'2026-12-21T08:00:00Z', except}});
  for (const [why, except, shown] of [['Alle Mitteilungen warten bis dahin.', [], false], ['Durch kommen nur Nachrichten aus: Garten', ['g'], true]]) {
    acts = [quiet(why, except)];
    await page.reload();
    const words = page.locator('.approval-card .words');
    await words.waitFor();
    const text = await words.innerText();
    assert(text.includes('Was bis dahin wartet, kommt danach.') && text.includes(why) === shown && text.includes(past) === shown, 'Quiet card: ' + text);
  }
  // What is done: the one button names only what it takes back; what cannot be taken back says so and has no button.
  const done = (n, title, body, can_undo) => ({...step(n, title), state:'done', can_decide:false, can_undo, title, step:body});
  const folder = done(2, 'Änderung von Lumen', {kind:'tool', tool:'lumen_drive_create_folder', arguments:{name:'Ablage'}}, false);
  Object.assign(task, {state:'completed'});
  acts = [folder, done(1, 'Notiz eins', {kind:'note', title:'Notiz eins', body:''}, true)];
  await page.reload();
  const line = page.locator('p', {hasText: /^Erledigt:/});
  await line.waitFor();
  assert((await line.innerText()).replace(/\s+/g, ' ') === 'Erledigt: Notiz eins · Drive-Ordner anlegen Zurücknehmen: Notiz eins', 'Done line: ' + await line.innerText());
  assert(await page.getByText('Drive-Ordner anlegen: Das lässt sich nicht zurücknehmen.', {exact:true}).count() === 1, 'The step without a way back says so');
  assert(!(await page.locator('body').innerText()).includes('lumen_drive_create_folder'), 'No raw tool name');
  undone.length = 0;
  await line.getByRole('button', {name:'Zurücknehmen: Notiz eins', exact:true}).click();
  for (let i = 0; i < 50 && !undone.length; i++) await page.waitForTimeout(100);
  assert(undone.join() === acts[1].id, 'Only the step with a way back is taken back: ' + undone.join());
  acts = [folder];
  await page.reload();
  await page.getByText('Das lässt sich nicht zurücknehmen.', {exact:true}).waitFor();
  assert(await page.getByRole('button', {name:/Zurücknehmen/}).count() === 0, 'No button when nothing can be taken back');
  const consequence='Wartende Schritte, die davon abhingen, wurden abgelehnt.';
  acts = [{...folder, state:'undone', error:consequence}, done(1, 'Unabhängig', {kind:'note', title:'Unabhängig'}, true)];
  await page.reload();
  await line.waitFor();
  assert(await page.getByText('Zurückgenommen · Ablage. ' + consequence,{exact:true}).isVisible(), 'The effect on dependent steps must name the creation taken back');
  if (screenshot) { await line.scrollIntoViewIfNeeded(); await screenshot('abhaengige-' + width); }
  // A step that went through only in part says what did not, and the line does not claim all of it.
  acts = [{...done(1, 'Entwürfe weglegen', {kind:'note', title:'Entwürfe weglegen', body:''}, true),
    error:'Nicht gelungen:\n„Freitag“: Geplante und gesendete Nachrichten bleiben, wie sie sind.'}];
  await page.reload();
  const partly = page.locator('p', {hasText: /^Teilweise erledigt:/});
  await partly.waitFor();
  assert(await page.getByRole('alert').filter({hasText:'„Freitag“: Geplante und gesendete Nachrichten'}).count() === 1, 'What did not work is not said');
  assert(await page.locator('p', {hasText: /^Erledigt:/}).count() === 0, 'A step done in part says done');
  assert(await partly.getByRole('button', {name:/Zurücknehmen/}).count() === 1, 'What did work can be taken back');
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'Partial card wider than the window');
  if (screenshot) { await partly.scrollIntoViewIfNeeded(); await screenshot('erledigt-teilweise-' + width); }
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'Done card wider than the window');
  // The same card with something to take back, at phone width.
  acts = [folder, done(1, 'Notiz eins', {kind:'note', title:'Notiz eins', body:''}, true)];
  await page.reload();
  await line.waitFor();
  await page.setViewportSize({width:375, height:900});
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth) && await line.getByRole('button', {name:'Zurücknehmen: Notiz eins'}).isVisible(), 'Done card at 375 px');
  if (screenshot) { await line.scrollIntoViewIfNeeded(); await screenshot('erledigt-gemischt-375'); }
  // A long title in that line: the button breaks inside its line and stays whole and clickable, at phone width and in a
  // narrow side panel (the chat's side field is 295 px wide at 1440). Every theme.
  const wordy = 'Notiz mit einem sehr langen Titel zum Treffen am Gartenzaun ' + 'Donaudampfschifffahrtsgesellschaftskapitaen'.repeat(2);
  acts = [folder, done(1, wordy, {kind:'note', title:wordy, body:''}, true)];
  await page.reload();
  await line.waitFor();
  const undo = line.getByRole('button', {name:/^Zurücknehmen: Notiz mit einem/});
  const within = () => page.evaluate(() => {
    const row = [...document.querySelectorAll('p')].find(p => p.textContent.startsWith('Erledigt:')), button = row.querySelector('button');
    const a = button.getBoundingClientRect(), b = row.getBoundingClientRect();
    return {fits: a.left >= b.left - 0.5 && a.right <= b.right + 0.5 && row.scrollWidth <= row.clientWidth + 0.5, page: document.documentElement.scrollWidth <= innerWidth, right: Math.round(a.right), edge: Math.round(b.right)};
  });
  for (const [width, panel] of [[375, 0], [1440, 295]]) {
    await page.setViewportSize({width, height:900});
    for (const theme of ['glass', 'graphite', 'atelier', 'midnight']) {
      await page.evaluate(name => document.documentElement.setAttribute('data-theme', name), theme);
      await line.evaluate((row, size) => { row.style.width = size ? size + 'px' : ''; }, panel);
      const seen = await within();
      assert(seen.fits && seen.page && await undo.isVisible(), `Long title in the done line (${theme}, ${width} px${panel ? ', side field ' + panel + ' px' : ''}): ${JSON.stringify(seen)}`);
    }
    if (screenshot) { await line.scrollIntoViewIfNeeded(); await screenshot('erledigt-lang-' + width); }
  }
  await line.evaluate(row => { row.style.width = ''; });
  undone.length = 0;
  await undo.click();
  for (let i = 0; i < 50 && !undone.length; i++) await page.waitForTimeout(100);
  assert(undone.join() === acts[1].id, 'The long button still takes the step back: ' + undone.join());
  await page.evaluate(() => document.documentElement.removeAttribute('data-theme'));
  await page.setViewportSize({width:1440, height:1000});
  acts = [folder];
  // Her message on the same card: it names who reads along without an account, and her yes says which card she saw.
  Object.assign(task, {state:'waiting_approval'});
  acts = [step(1, 'Notiz eins')];
  asked = [{id:'60000000-0000-4000-8000-000000000001', together:true, title:'Nachricht in „Gartenhaus“ senden?', body:'Bis Samstag!', lines:[{label:'Ohne Konto liest mit', text:'Frau Keller'}], note:'Mit deiner Erlaubnis steht genau dieser Text in deinem Namen im Chat, als von Lumen geschrieben.', renewed:'r2'}];
  answered = undefined;
  await page.reload();
  await page.getByText('Ohne Konto liest mit: Frau Keller', {exact:true}).waitFor();
  await page.getByText('Nachricht in „Gartenhaus“ senden?', {exact:true}).waitFor();
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'Card wider than the window');
  await yes.click();
  for (let i = 0; i < 50 && !answered; i++) await page.waitForTimeout(100);
  assert(answered === '{"allow":true,"renewed":"r2"}', 'Message answered: ' + answered);
  asked = [];
  // Two steps of one card, the first with a long text, and one tap allows both: in a wide window at most one scroll field,
  // the list, never one inside it; on a phone none, the page is the one. The card says how many there are.
  Object.assign(task, {state:'completed'});
  const long = Array.from({length:40}, (_, i) => 'Zeile ' + i).join('\n');
  const note = (n, title, body) => ({...step(n, title), label:'Notiz anlegen', step:{kind:'tool', tool:'lumen_notes_create', arguments:{title, body}, back:'note'}});
  acts = [note(2, 'Notiz zwei', 'Kurz'), note(1, 'Notiz eins', long)];
  await page.setViewportSize({width, height});
  await page.reload();
  await page.getByText('Zeile 39', {exact:false}).waitFor();
  if (screenshot) for (const theme of ['atelier', 'graphite']) {
    await page.evaluate(name => document.documentElement.setAttribute('data-theme', name), theme);
    await yes.scrollIntoViewIfNeeded();
    await screenshot('karte-zwei-' + theme + '-' + width);
  }
  await page.evaluate(() => document.documentElement.removeAttribute('data-theme'));
  const scrollers = await page.locator('.approval-card').evaluate(card => [card, ...card.querySelectorAll('*')]
    .filter(el => /auto|scroll/.test(getComputedStyle(el).overflowY) && el.scrollHeight > el.clientHeight + 1).map(el => el.tagName + '.' + el.className));
  assert(scrollers.join() === (width > 760 ? 'UL.approval-steps' : ''), 'Scroll fields of the card at ' + width + ': ' + scrollers.join());
  // With the button in view, the number stands there too: on a phone the top of the card is not.
  await yes.scrollIntoViewIfNeeded();
  const seen = await page.locator('.approval-card').getByText('Änderungen: 2', {exact:true}).evaluate(el => {
    const box = el.getBoundingClientRect();
    return el === document.elementFromPoint(box.x + box.width / 2, box.y + box.height / 2);
  });
  assert(seen, 'The number of steps is not in view beside the button at ' + width);
  // The list scrolls with the keys, so it takes the focus.
  await page.getByRole('list', {name:'Änderungen'}).focus();
  assert(await page.evaluate(() => document.activeElement.matches('ul.approval-steps')), 'The list of steps takes no focus');
  // A routine's run at night: the count is the one open Mitteilung of its waiting steps (`acts::covered`), and a push
  // opens the address of the run. Both lead to the page of the task, which has the card.
  Object.assign(task, {state:'completed', routine_id:'70000000-0000-4000-8000-000000000001', routine_name:'Nachts'});
  acts = [step(2, 'Notiz zwei'), step(1, 'Notiz eins')];
  feed = [{id:7, task_id:id, title:'2 Änderungen warten auf deine Erlaubnis', body:'Lumen schlägt das vor und wartet auf deine Erlaubnis.', kind:'decision', origin:{kind:'task', id}, read:false, archived:false, resolved:false, attention:true, proactive:true, state_revision:1, created:task.created, updated:task.created, snoozed_until:null}];
  for (const way of ['/?app=notifications', '/?app=conversations&task=' + id]) {
    decided.length = 0;
    await page.goto(origin + way);
    if (way.endsWith('notifications')) await page.getByRole('button', {name:'Anfrage prüfen'}).click();
    await page.getByRole('button', {name:'Automation öffnen'}).waitFor();
    await yes.waitFor({timeout:5000}).catch(() => assert(false, 'No yes on the page of the task, from ' + way));
    if (screenshot) for (const theme of ['atelier', 'graphite']) {
      await page.evaluate(name => document.documentElement.setAttribute('data-theme', name), theme);
      await yes.scrollIntoViewIfNeeded();
      await screenshot('auftrag-karte-' + theme + '-' + width);
    }
    await page.evaluate(() => document.documentElement.removeAttribute('data-theme'));
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'Task page wider than the window at ' + width);
    await yes.click();
    for (let i = 0; i < 50 && decided.length < 2; i++) await page.waitForTimeout(100);
    assert(decided.join() === [acts[1].id, acts[0].id].join(), 'Decided from ' + way + ': ' + decided.join());
  }
  delete task.routine_id; delete task.routine_name;
  feed = [];
  }
}
