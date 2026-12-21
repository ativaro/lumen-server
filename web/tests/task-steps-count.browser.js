async (page, screenshot) => {
  // After her yes the list of tools of a page that stays open says what became of the step: its count and the card of the
  // steps read the same state, without a reload (N11-4). Once as it is when no turn follows (a project, a conversation she
  // did not begin), once with the turn that tells how it went (`wake::allowed`). Mock API only; no model is reached.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const assert = (ok, reason) => { if (!ok) throw Error(reason); };
  const root = '41000000-0000-4000-8000-000000000001', later = '41000000-0000-4000-8000-000000000002';
  const waits = 'Transcription is waiting for your approval; no job has been created yet. Please approve the pending action in Lumen.';
  const told = 'Fertig: Die Aufnahme wird gerade in Text umgewandelt; du findest ihn in Audio Studio.';
  const wakeText = 'The person allowed what you had prepared, and it was made only now: GEHEIMER-WECKTEXT';
  const held = {id:root, conversation_id:root, title:'Aufnahme', conversation_title:'Aufnahme', kind:'assistant', can_write:true, can_control:true, state:'completed', result:waits, prompt:'Bitte transkribiere die Aufnahme.', created:'2026-12-20T09:00:00Z', revision:1, attachments:[], engine_trace:{automation_origin:[]}, lumens_text:false};
  const woken = {...held, id:later, parent_id:root, state:'completed', result:told, prompt:wakeText, created:'2026-12-20T09:01:00Z', engine_trace:{automation_origin:[], woken:true}, lumens_text:true, revision:2, routine_id:'61000000-0000-4000-8000-000000000001', routine_name:'Aufnahme', routine_enabled:false};
  const step = {id:'51000000-0000-4000-8000-000000000001', task_id:root, state:'proposed', can_decide:true, can_undo:false, title:'Änderung von Lumen', why:[], error:'', names:{}, step:{kind:'tool', tool:'lumen_drive_create_folder', arguments:{name:'Aufnahmen'}}};
  let allowed = false, follow = false;
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.unrouteAll({behavior:'wait'});
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  // What the server says of the call that held the change: complete itself, the change by its own state (`task_api::tools`).
  const call = () => ({id:'71000000-0000-4000-8000-000000000001', name:'lumen_drive_create_folder', label:'Drive-Ordner anlegen', state:'completed', error:null, source:'server', step: allowed ? 'done' : 'proposed', created:'2026-12-20T09:00:30Z'});
  await page.route('**/api/**', route => {
    const pathname = new URL(route.request().url()).pathname;
    if (route.request().method() === 'POST' && pathname.endsWith('/decision')) {
      allowed = true;
      return route.fulfill({json:{...step, state:'done', can_decide:false}});
    }
    if (route.request().method() !== 'GET') return route.fulfill({status:500, json:{detail:'No other writes'}});
    let json = {items:[], sources:[], changes:[]};
    if (['/api/documents', '/api/files', '/api/services', '/api/vault/assistant/requests', '/api/vault/assistant/catalogue', '/api/translate/pdf'].includes(pathname)
        || ['/proposals', '/tool-approvals'].some(s => pathname.endsWith(s))) json = [];
    if (pathname === '/api/tasks/' + root + '/tools') json = [call()];
    if (pathname === '/api/tasks/' + later + '/tools') json = [];
    if (pathname === '/api/acts') json = [allowed ? {...step, state:'done', can_decide:false} : step];
    if (pathname === '/api/notifications') json = {items:[], next:null, unread:0};
    if (pathname === '/api/health') json = {worker:true};
    if (pathname === '/api/me') json = {user:{id:'31000000-0000-4000-8000-000000000001', name:'Lumen QA', email:'fixture@example.test', csrf:'synthetic'}, can_create:true};
    const turn = allowed && follow ? woken : held;
    if (pathname === '/api/tasks') json = allowed && follow ? [woken, held] : [held];
    if (pathname === '/api/tasks/' + root) json = held;
    if (pathname === '/api/tasks/' + later) json = woken;
    if (pathname === '/api/tasks/' + root + '/history') json = [held];
    if (pathname === '/api/tasks/' + later + '/history') json = [held, woken];
    if (pathname === '/api/conversations/' + root) json = turn;
    if (pathname === '/api/conversations') json = {items:[turn], next:null};
    if (pathname === '/api/events/stream') return route.fulfill({contentType:'text/event-stream', body:': fixture\n\n'});
    return route.fulfill({json});
  });
  const yes = page.locator('.approval-card').getByRole('button', {name:'Erlauben', exact:true});
  const listed = () => page.locator('.tool-activity ol li small').allInnerTexts().then(lines => lines.join(' | '));
  const seen = {};
  for (const [width, height] of [[1280, 800], [375, 760]]) {
    for (follow of [false, true]) {
      await page.setViewportSize({width, height});
      allowed = false;
      await page.goto(origin + '/?app=conversations&task=' + root);
      await yes.waitFor();
      // Where the page is narrow the steps open on one tap and cover the card; wide they are open beside it.
      const toggle = page.getByRole('button', {name:'Arbeitsschritte', exact:true});
      const shown = async open => { if (await toggle.getAttribute('aria-expanded') !== String(open)) await toggle.click(); };
      await shown(true);
      await page.waitForFunction(() => /Wartet auf Erlaubnis: 1/.test(document.querySelector('.tool-activity ol')?.textContent || ''), null, {timeout:8000})
        .catch(async () => { throw Error('Before her yes the list does not say that the step waits (' + width + (follow ? ', turn follows' : ', page stays') + '): ' + await page.locator('.tool-activity').allInnerTexts() + ' / ' + (await page.locator('main').innerText()).slice(0, 300)); });
      if (width < 1001) await shown(false);
      await yes.click();
      await page.locator('.approval-card').waitFor({state:'detached', timeout:8000});
      await shown(true);
      // The list reads the steps again: what was held is made now, and no part of the page still says it waits.
      if (follow) await page.getByText('Automatisch fortgesetzt', {exact:true}).waitFor({timeout:8000});
      const text = () => page.evaluate(() => [...document.querySelectorAll('.tool-activity ol')].map(list => list.textContent).join(' | '));
      if (!follow) await page.waitForFunction(() => /Ausgeführt: 1/.test(document.querySelector('.tool-activity ol')?.textContent || ''), null, {timeout:5000}).catch(() => {});
      const lists = await text();
      seen[width + (follow ? '-follow' : '-stays')] = lists;
      assert(!/Wartet auf Erlaubnis/.test(lists), 'After her yes a list still says it waits (' + width + (follow ? ', turn follows' : ', page stays') + '): ' + lists);
      if (!follow) assert(/Ausgeführt: 1/.test(lists), 'The list does not say what became of the step (' + width + '): ' + lists);
    }
  }
  assert(!errors.length, 'Page errors: ' + errors.join('; '));
  return {passed:true, seen};
}
