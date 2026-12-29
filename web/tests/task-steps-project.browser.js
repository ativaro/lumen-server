async (page, screenshot) => {
  // One conversation card, with the names supplied by /acts. Each button answers the entire card once.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const assert = (ok, reason) => { if (!ok) throw Error(reason); };
  const key = n => '42000000-0000-4000-8000-' + String(n).padStart(12, '0');
  const id = key(1), project = key(2);
  const task = {id, conversation_id:id, title:'Umzug', kind:'assistant', can_write:true, state:'completed', result:'',
    prompt:'Leg ein Projekt für den Umzug mit zwei Notizen und einer Aufgabe an.', created:new Date().toISOString(), revision:1, attachments:[]};
  const held = (n, label, tool, args, back, names = {}) => ({id:key(n), task_id:id, state:'proposed', can_decide:true,
    can_undo:false, title:'Änderung von Lumen', label, why:[], error:'', names, step:{kind:'tool', tool, arguments:args, back}});
  const steps = [held(2, 'Projekt anlegen', 'lumen_project_create', {title:'Umzug'}, false)];
  for (const [n, title, body] of [[3, 'Kisten', 'Küche zuerst'], [5, 'Übergabe', 'Schlüssel mitnehmen']]) {
    steps.push(held(n, 'Notiz anlegen', 'lumen_notes_create', {title, body}, 'note'));
    steps.push(held(n+1, 'In ein Projekt legen', 'lumen_project_link', {project_id:project, revision:1, kind:'note', resource_id:key(n)},
      'project_link', {[project]:'Umzug', [key(n)]:title}));
  }
  steps.push(held(7, 'Aufgabe anlegen', 'lumen_project_task_create', {project_id:project, title:'Transporter abholen'}, 'project_task', {[project]:'Umzug'}));
  let acts, answers;
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.unrouteAll({behavior:'wait'});
  await page.addInitScript(() => {
    localStorage.setItem('lumen-language', 'de');
    localStorage.setItem('lumen-appearance', new URLSearchParams(location.search).get('theme'));
  });
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url()), pathname = url.pathname;
    if (route.request().method() === 'POST' && pathname === '/api/acts/decision') {
      const answer = route.request().postDataJSON();
      answers.push(answer);
      acts = acts.map(row => ({...row, state:answer.allow ? 'done' : 'declined', can_decide:false, can_undo:answer.allow && !!row.step.back}));
      return route.fulfill({json:[...acts].reverse()});
    }
    let json = {items:[], sources:[], changes:[]};
    if (['/api/documents', '/api/files', '/api/services', '/api/vault/assistant/requests', '/api/vault/assistant/catalogue', '/api/translate/pdf'].includes(pathname)
        || ['/tools', '/proposals', '/tool-approvals'].some(s => pathname.endsWith(s))) json = [];
    if (pathname === '/api/acts') json = acts;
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
  const card = page.locator('.approval-card');
  for (const theme of ['graphite', 'atelier']) for (const [width, height] of [[1440, 900], [375, 812]]) {
    await page.setViewportSize({width, height});
    for (const allow of [true, false]) {
      acts = [...steps].reverse();
      answers = [];
      await page.goto(origin + '/?app=conversations&task=' + id + '&theme=' + theme);
      await card.waitFor();
      const lines = await card.locator('li').allInnerTexts();
      assert(lines.length === steps.length && !lines.join('').includes('42000000-'), lines.join(' '));
      for (const [i, title] of [[2, 'Kisten'], [4, 'Übergabe'], [5, 'Transporter abholen']])
        assert(lines[i].includes('Umzug') && lines[i].includes(title), lines[i]);
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'Sideways scroll');
      if (allow) {
        await card.locator('li').nth(4).evaluate(item => item.scrollIntoView({block:'center', behavior:'instant'}));
        await screenshot?.(theme + '-' + width + '-names');
        await card.getByRole('button', {name:'Erlauben', exact:true}).scrollIntoViewIfNeeded();
        await screenshot?.(theme + '-' + width + '-decision');
      }
      await card.getByRole('button', {name:allow ? 'Erlauben' : 'Nicht jetzt', exact:true}).click();
      await card.waitFor({state:'detached'});
      assert(answers.length === 1 && answers[0].allow === allow && answers[0].ids.join() === steps.map(s => s.id).join(), JSON.stringify(answers));
    }
  }
  assert(!errors.length, errors.join(' '));
}
