async (page, screenshot) => {
  // A run that holds or made 500 changes: the card names every one (the server's list without the run's own filter holds
  // only the newest fifty), stays short enough to use, „Erlauben“ and „Zurücknehmen“ take all of them, and what could not
  // be taken back is said. Mock API only; no model is reached.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const assert = (ok, reason) => { if (!ok) throw Error(reason); };
  const id = '42000000-0000-4000-8000-000000000001';
  const task = {id, conversation_id:id, title:'500 Notizen', kind:'assistant', can_write:true, state:'completed', result:'', prompt:'Leg 500 Notizen an.', created:'2026-12-26T09:00:00Z', revision:1, attachments:[]};
  const all = 500, changed = 3;
  const step = n => ({id:'52000000-0000-4000-8000-' + String(n).padStart(12, '0'), task_id:id, state:'proposed', can_decide:true, can_undo:false, title:'Änderung von Lumen', label:'Notiz anlegen', why:[], error:'', names:{}, step:{kind:'tool', tool:'lumen_notes_create', arguments:{title:'Notiz ' + n}}});
  let acts = Array.from({length:all}, (_, n) => step(all - n));
  let decided = [], undone = [];
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.unrouteAll({behavior:'wait'});
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url()), pathname = url.pathname;
    if (route.request().method() === 'POST' && pathname === '/api/acts/decision') {
      decided = route.request().postDataJSON().ids;
      acts = acts.map(row => ({...row, state:'done', can_decide:false, can_undo:true}));
      return route.fulfill({json:acts});
    }
    if (route.request().method() === 'POST' && pathname === '/api/acts/undo') {
      undone = route.request().postDataJSON().ids;
      // As the server answers: the oldest three were changed since, they stay; all the others are taken back.
      const kept = new Set(acts.slice(-changed).map(row => row.id));
      acts = acts.map(row => kept.has(row.id) ? row : {...row, state:'undone', can_undo:false});
      return route.fulfill({status:409, json:{detail:'Ein Teil wurde zurückgenommen. Anderes wurde inzwischen geändert; Zurücknehmen würde etwas Neueres überschreiben, darum bleibt es so.'}});
    }
    let json = {items:[], sources:[], changes:[]};
    if (['/api/documents', '/api/files', '/api/services', '/api/vault/assistant/requests', '/api/vault/assistant/catalogue', '/api/translate/pdf'].includes(pathname)
        || ['/tools', '/proposals', '/tool-approvals'].some(s => pathname.endsWith(s))) json = [];
    // As the server answers: without the run's filter the newest fifty, and what waits for her yes besides.
    if (pathname === '/api/acts') json = url.searchParams.get('tasks')?.split(',').includes(id) ? acts : acts.filter((row, place) => place < 50 || row.state === 'proposed');
    if (pathname === '/api/notifications') json = {items:[], next:null, unread:0};
    if (pathname === '/api/health') json = {worker:true};
    if (pathname === '/api/me') json = {user:{id:'32000000-0000-4000-8000-000000000001', name:'Lumen QA', email:'fixture@example.test', csrf:'synthetic'}, can_create:true};
    if (pathname === '/api/tasks') json = [task];
    if (pathname === '/api/tasks/' + id) json = task;
    if (pathname === '/api/tasks/' + id + '/history') json = [task];
    if (pathname === '/api/conversations') json = {items:[task], next:null};
    if (pathname === '/api/events/stream') return route.fulfill({contentType:'text/event-stream', body:': fixture\n\n'});
    return route.fulfill({json});
  });
  const card = page.locator('.approval-card'), line = page.locator('p', {hasText:/^Erledigt:/});
  for (const [width, height] of [[1280, 800], [375, 760]]) {
    await page.setViewportSize({width, height});
    acts = Array.from({length:all}, (_, n) => step(all - n));
    await page.goto(origin + '/?app=conversations&task=' + id);
    await card.waitFor();
    await card.getByText('Notiz 500', {exact:false}).first().waitFor();
    assert(await card.locator('li').count() === all, 'The card names ' + await card.locator('li').count() + ' of ' + all);
    const box = await card.boundingBox();
    // A wide window keeps the list in its field; on a phone every step stands on the page before „Erlauben“.
    if (width > 760) assert(box.height <= height, `The card of ${all} steps is ${Math.round(box.height)} px high at ${width}×${height}`);
    else assert(await card.locator('ul.approval-steps').evaluate(list => list.scrollHeight <= list.clientHeight + 1), 'The list scrolls in a box of its own at ' + width);
    assert((await card.innerText()).includes('Änderungen: 500'), 'The card does not say how many wait');
    // Cut off: by its own box where it has one; words in a line have none (no width to compare), there they stay inside their row.
    assert(await card.locator('li > strong').first().evaluate(title => title.getBoundingClientRect().height >= 14 && (title.clientWidth ? title.scrollWidth <= title.clientWidth + 1 : title.getBoundingClientRect().right <= title.parentElement.getBoundingClientRect().right + 1)), 'A title is not readable');
    if (screenshot) await screenshot('500-wartet-' + width);
    await card.getByRole('button', {name:'Nicht jetzt', exact:true}).scrollIntoViewIfNeeded();
    if (screenshot) await screenshot('500-knoepfe-' + width);
    await card.getByRole('button', {name:'Erlauben', exact:true}).click();
    await line.waitFor();
    assert(decided.length === all, 'Allowed ' + decided.length + ' of ' + all);
    assert((await line.innerText()).replace(/\s+/g, ' ') === 'Erledigt: Notiz anlegen (500×) Zurücknehmen', 'Done line: ' + (await line.innerText()).slice(0, 200));
    assert((await line.boundingBox()).height <= 120, 'The done line is ' + Math.round((await line.boundingBox()).height) + ' px high');
    if (screenshot) await screenshot('500-erledigt-' + width);
    await line.getByRole('button', {name:'Zurücknehmen', exact:true}).click();
    await page.getByRole('alert').filter({hasText:'Ein Teil wurde zurückgenommen.'}).waitFor();
    assert(undone.length === all, 'Taken back ' + undone.length + ' of ' + all);
    // What could not be taken back is what still stands there.
    await page.getByText('Erledigt: Notiz anlegen (3×)', {exact:false}).waitFor();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'Wider than the window');
    if (screenshot) await screenshot('500-nicht-alles-' + width);
  }
  assert(!errors.length, 'Page errors: ' + errors.join('; '));
  return {passed:true};
}
