async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const assert = (value, message) => { if (!value) throw Error(message); };
  page.setDefaultTimeout(5000);
  await page.unrouteAll({ behavior: 'wait' });
  page.removeAllListeners('pageerror'); page.removeAllListeners('dialog');
  const errors = [], writes = [], images = [], dialogs = [];
  const id = '40000000-0000-4000-8000-000000000001', file='50000000-0000-4000-8000-000000000001';
  let task = { id, conversation_id: id, title: 'Ein klarer Überblick', conversation_title: 'Ein klarer Überblick',
    prompt: 'Welche Aufgaben sind heute wichtig?', result: 'Ich prüfe deine Aufgaben.', kind: 'assistant', state: 'running',
    error: null, can_write: true, revision: 1, created: '2026-10-22T10:24:00Z', attachments: [] };
  let tools = [{ id: 'step-1', name: 'lumen_tasks_list', label: 'Aufträge prüfen', state: 'started', error: null }];
  const memory = { id: '60000000-0000-4000-8000-000000000001', title: 'Reisevorlieben', revision: 1 };
  const correction = { ...memory, title: 'Korrektur', revision: 3, id: '60000000-0000-4000-8000-000000000002', undo: '70000000-0000-4000-8000-000000000002' };
  let forgotten = false, restored = false;
  let holdCancel = false, releaseCancel;
  page.on('pageerror', error => errors.push(error.message));
  page.on('dialog', async dialog => { dialogs.push(dialog.message()); await dialog.dismiss(); });
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  await page.route('**/api/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname;
    const send = json => route.fulfill({ json });
    if (path === '/api/tasks/' + id + '/sources') {
      return send({ items: [], unavailable: 0, remembered: task.state === 'completed' ? [ ...(!forgotten ? [memory] : []), ...(!restored ? [correction] : []) ] : [] });
    }
    if (path === '/api/proposals/' + correction.undo + '/undo' && request.method() === 'POST') {
      restored = true;
      return send({ ok: true });
    }
    if (path === '/api/documents/' + memory.id && request.method() === 'DELETE') {
      assert(new URL(request.url()).search === '?revision=1', 'Undo must forget only the displayed version');
      forgotten = true;
      return send({ok: true});
    }
    if (!['GET', 'HEAD'].includes(request.method())) writes.push({ path, body: request.postDataJSON() });
    if (path === '/api/me') return send({ user: { id: '30000000-0000-4000-8000-000000000001', name: 'Lumen QA', email: 'fixture@example.test', csrf: 'synthetic', admin: false }, can_create: true });
    if(path==='/api/files/'+file)return send({id:file,name:'Prüfquelle.md',mime:'text/markdown',version:1,size:30});
    if(path==='/api/files/'+file+'/content')return route.fulfill({body:'# Prüfquelle\n\nEin belegter Satz.',contentType:'text/markdown'});
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/drive/browse') return send({ items: [], folders: [], matches: [], next_offset: null });
    if (path === '/api/files-storage') return send({ used: 0, limit: 1, files: 0, application: 0 });
    if (path === '/api/photos/settings') return send({ supported_mimes: [], libraries: [] });
    if (path === '/api/tasks/' + id + '/cancel') { if (holdCancel) await new Promise(resolve => releaseCancel = resolve); task = { ...task, state: 'cancelled', revision: task.revision + 1 }; return send(task); }
    if (path === '/api/tasks' && request.method() === 'POST') {
      assert(['completed', 'failed', 'cancelled', 'interrupted'].includes(task.state), 'Follow-up requires a terminal parent');
      task = { ...task, prompt: request.postDataJSON().prompt, result: '', state: 'running', revision: task.revision + 1 }; return send(task);
    }
    if (path === '/api/acts') return send([]);
    if (path === '/api/tasks') return send([task]);
    if (path === '/api/tasks/' + id) return send(task);
    if (path.endsWith('/tools')) return send(tools);
    if (path.endsWith('/history') || path.endsWith('/proposals')) return send([]);
    if (path === '/api/conversations') return send({ items: [task], next: null });
    if (path === '/api/notifications') return send({ items: [], next: null, unread: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/vault/assistant/requests', '/api/vault/assistant/catalogue', '/api/services', '/api/documents', '/api/files', '/api/translate/pdf'].includes(path)) return send([]);
    return send({ items: [], sources: [], changes: [] });
  });
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto(origin + '/?app=conversations&task=' + id);
  const input = page.getByRole('textbox', { name: 'Nachricht an Lumen', exact: true });
  await page.locator('.conversation-current-turn').waitFor();
  assert(await input.isVisible(), 'Composer must remain visible while Lumen answers');
  await page.locator('.conversation-message--user').waitFor();
  await page.getByRole('button', { name: 'Antwort stoppen', exact: true }).waitFor();
  const steps = page.getByRole('complementary', { name: 'Arbeitsschritte', exact: true });
  await steps.getByText('Aufträge prüfen', { exact: false }).first().waitFor();
  assert(await steps.getByRole('list', { name: 'Werkzeugverlauf' }).isVisible(), 'Live steps must be visible without a second disclosure');
  await page.screenshot({ path: 'output/playwright/dialog-streaming.png', fullPage: true, animations: 'disabled' });
  await input.fill('Mein Entwurf');
  await input.press('Enter');
  assert(writes.length === 0, 'Enter during a running answer must preserve the draft');
  task = { ...task, result: 'Hier ist dein Überblick.\n\n| Aufgabe | Stand |\n|---|---|\n| Unterlagen prüfen | Offen |\n\n- [x] Posteingang prüfen\n- [ ] Termin vorbereiten', state: 'completed', revision: 2 };
  tools = [{ ...tools[0], state: 'completed' }];
  await page.getByRole('button', { name: 'Nachricht senden', exact: true }).waitFor({ timeout: 7000 });
  assert(await input.inputValue() === 'Mein Entwurf', 'Streaming refresh must preserve the draft');
  await page.locator('.conversation-message--assistant table').waitFor();
  assert(await page.locator('.conversation-message--assistant input[type=checkbox]').count() === 2, 'Rich answer rendering lost');
  const remembered = page.getByRole('link', { name: 'Gemerkt: Reisevorlieben' });
  await remembered.waitFor();
  assert(await remembered.getAttribute('href') === '?app=memory&document=' + memory.id, 'Open the saved memory');
  assert(!await page.getByText('Einmal erlauben', { exact: true }).count(), 'No approval for a saved memory');
  const change = page.getByRole('link', { name: 'Gemerkt: Korrektur' });
  await change.waitFor();
  await page.locator('.conversation-memory').filter({has: change}).getByRole('button', {name:'Zurücknehmen'}).click();
  await page.locator('.conversation-memory').filter({has: remembered}).getByRole('button', {name:'Zurücknehmen'}).waitFor();
  assert(restored && !forgotten, 'Undo a correction must not delete a memory');
  await page.locator('.conversation-memory').filter({has: remembered}).getByRole('button', { name: 'Zurücknehmen' }).click();
  await remembered.waitFor({state:'detached'});
  assert(forgotten, 'Undo used the existing forget route');
  await page.getByRole('button', { name: 'Antwort kopieren', exact: true }).click();
  await page.getByRole('button', { name: 'Kopiert', exact: true }).waitFor();
  const more = page.locator('.conversation-more');
  await more.locator('summary').click();
  assert(await more.getByRole('button', { name: 'Als Anleitung speichern …', exact: true }).isVisible(), 'Learning action lost');
  assert(await more.getByRole('button', { name: 'Als Werkzeug speichern', exact: true }).isVisible(), 'Save tool action lost');
  await more.locator('summary').press('Escape');
  assert(await more.getAttribute('open') === null, 'Escape must close message actions');
  task = { ...task, title: 'Mein Tag, etwas klarer', conversation_title: 'Mein Tag, etwas klarer', prompt: 'Was steht heute noch an?',
    result: 'In deinen Notizen sind noch **zwei Punkte** offen:\n\n- [ ] Den Projektentwurf durchsehen\n- [ ] Die Einkaufsliste ergänzen\n\nFür den Entwurf hast du dir etwa 20 Minuten vorgenommen.', revision: 3 };
  await page.getByRole('heading', { name: task.title, exact: true }).waitFor({ timeout: 7000 });
  await page.locator('.conversation-transcript').evaluate(view => view.scrollTop = 0);
  await page.setViewportSize({ width: 1024, height: 812 });
  await page.waitForFunction(()=>{const nav=document.querySelector('.header-navigation>.panorama-apps'),current=nav?.querySelector('[aria-current]');return current&&current.getBoundingClientRect().left>=nav.getBoundingClientRect().left-1&&current.getBoundingClientRect().right<=nav.getBoundingClientRect().right+1;});
  assert(await page.getByRole('navigation',{name:'Hauptnavigation',exact:true}).evaluate(nav => {
    const box = nav.getBoundingClientRect(), current = nav.querySelector('[aria-current]').getBoundingClientRect();
    return current.left >= box.left - 1 && current.right <= box.right + 1;
  }), 'Active app must remain inside the header navigation at 1024px');
  await page.screenshot({ path: 'output/playwright/dialog-reference-1024.png', fullPage: true, animations: 'disabled' });
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.screenshot({ path: 'output/playwright/dialog-steps.png', fullPage: true, animations: 'disabled' });
  await page.getByRole('button', { name: 'Arbeitsschritte', exact: true }).click();
  assert(!await steps.isVisible(), 'Steps toggle must close sidebar');
  for (const theme of ['graphite', 'glass', 'atelier', 'midnight']) for (const width of [1440, 390]) {
    await page.evaluate(t => document.documentElement.dataset.theme = t, theme);
    await page.setViewportSize({ width, height: 1000 });
    assert(await input.isVisible(), 'Composer hidden in ' + theme + '/' + width);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'Horizontal overflow in ' + theme + '/' + width);
    const bubbles = await page.evaluate(() => {
      const user = document.querySelector('.conversation-message--user').getBoundingClientRect();
      const answer = document.querySelector('.conversation-message--assistant').getBoundingClientRect();
      return { user: user.x, answer: answer.x, userWidth: user.width, answerWidth: answer.width, available: document.querySelector('.conversation-transcript').clientWidth };
    });
    assert(bubbles.user > bubbles.answer, 'User and Lumen messages must have distinct alignment');
    assert(bubbles.userWidth < bubbles.available && bubbles.answerWidth < bubbles.available, 'Bubbles touch both transcript edges');
    const path = 'output/playwright/dialog-' + theme + '-' + width + '.png';
    await page.screenshot({ path, fullPage: true, animations: 'disabled' }); images.push(path);
  }
  await page.getByRole('button', { name: 'Arbeitsschritte', exact: true }).click();
  assert(await steps.isVisible(), 'Narrow steps panel unavailable');
  await steps.getByRole('button', { name: 'Schließen', exact: true }).click();
  const previous=task.result;
  task={...task,result:'[Quelle öffnen](/?app=reader&file='+file+')\n\n'+('Absatz zum Lesen.\n\n'.repeat(120)),revision:task.revision+1};
  const source=page.getByRole('link',{name:'Quelle öffnen',exact:true});await source.waitFor({timeout:7000});
  await input.fill('Entwurf vor Quellenöffnung');
  await page.evaluate(()=>window.__r18instance='same-document');
  await page.locator('.conversation-transcript').hover();await page.mouse.wheel(0,-300);
  await source.focus();const reading=await page.locator('.conversation-transcript').evaluate(n=>n.scrollTop);
  await source.press('Enter');
  await page.getByRole('heading',{name:'Lumen Reader',exact:true}).waitFor();
  assert(await page.evaluate(()=>window.__r18instance)==='same-document','Source link reloaded app');
  await page.getByRole('button',{name:'Zurück zum Gespräch',exact:true}).click();await input.waitFor();
  assert(await input.inputValue()==='Entwurf vor Quellenöffnung','Source return lost draft');
  assert(Math.abs(await page.locator('.conversation-transcript').evaluate(n=>n.scrollTop)-reading)<2,'Source return lost reading position');
  task={...task,result:previous,revision:task.revision+1};
  await input.fill('Eine Zeile');
  await input.dispatchEvent('keydown', { key: 'Enter', isComposing: true });
  assert(writes.length === 0, 'IME confirmation must not send a message');
  await input.press('Shift+Enter'); await input.type('Zweite Zeile');
  assert((await input.inputValue()).includes('\n'), 'Shift+Enter must add a line');
  await input.press('Enter');
  await page.getByRole('button', { name: 'Antwort stoppen', exact: true }).waitFor();
  assert(writes.length === 1 && writes[0].path === '/api/tasks', 'Enter must send once');
  await input.fill('Nach dem Stopp behalten');
  await page.getByRole('button', { name: 'Antwort stoppen', exact: true }).click();
  await page.getByRole('button', { name: 'Nachricht senden', exact: true }).waitFor();
  assert(await input.inputValue() === 'Nach dem Stopp behalten', 'Stop erased the draft');
  assert(writes.length === 2 && writes[1].path.endsWith('/cancel'), 'Stop must use the existing cancellation API once');
  await input.press('Enter');
  await page.getByRole('button', { name: 'Antwort stoppen', exact: true }).waitFor();
  assert(writes.length === 3 && writes[2].body.parent_id === id, 'Stopped conversation must continue with its preserved parent');
  holdCancel = true;
  await page.getByRole('button', { name: 'Antwort stoppen', exact: true }).click();
  await page.getByRole('button', { name: 'Neues Gespräch', exact: true }).click();
  await page.getByRole('heading', { name: 'Neues Gespräch', exact: true }).waitFor();
  releaseCancel();
  await page.getByRole('button', { name: 'Nachricht senden', exact: true }).waitFor();
  assert(await page.locator('.conversation-current-turn').count() === 0, 'Late cancellation must not reopen the old conversation');
  assert(await input.inputValue() === '', 'New conversation unexpectedly gained the old draft');
  for (const width of [320, 900]) {
    await page.setViewportSize({ width, height: 720 });
    assert(await input.isVisible(), 'Composer missing at ' + width);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'Narrow overflow at ' + width);
  }
  task = { ...task, can_write: false, state: 'completed', result: 'Eine Antwort mit Leserechten' };
  await page.goto(origin + '/?app=conversations&task=' + id);
  await page.getByText(task.result, { exact: true }).waitFor();
  assert(await input.count() === 0, 'Read-only conversation gained a composer');
  assert(!await steps.isVisible(), 'Narrow initial view must start with steps closed');
  assert(errors.length === 0, errors.join('\n'));
  assert(dialogs.length === 0, 'Task updates must not ask to discard the draft: ' + dialogs.join(', '));
  return { passed: true, apiMocked: true, draftAndStop: true, richAnswers: true, actions: true, themeCases: images.length, errors, images };
}
