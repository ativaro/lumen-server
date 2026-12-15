async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const assert = (ok, reason) => { if (!ok) throw Error(reason); };
  const id = '40000000-0000-4000-8000-000000000001';
  // A long command stays inside its own box: the buttons are in view before the first interaction.
  const decision = {id:'request-1', device:'test-device', device_name:'Prüfrechner', body:Array.from({length:60}, (_, i) => 'echo Zeile ' + i).join('\n')};
  let approvals = [decision];
  let posted;
  const repeat = "30000000-0000-4000-8000-000000000004";
  let task = {id, conversation_id:id, title:'Langer Auftrag. '.repeat(7), kind:'assistant', can_write:true,
    state:'waiting_approval', result:'', prompt:'Langer Auftrag. '.repeat(250), created:'2026-12-02T12:00:00Z', revision:1, attachments:[]};
  await page.unrouteAll({behavior:'wait'});
  await page.addInitScript(() => localStorage.setItem('lumen-language','de'));
  await page.route('**/api/**', route => {
    const pathname = new URL(route.request().url()).pathname;
    if (pathname.endsWith('/approvals/tool/request-2') && route.request().method() === 'POST') {
      posted = route.request().postDataJSON();
      approvals = [];
      return route.fulfill({json: {state: "queued"}});
    }
    if (route.request().method() !== 'GET') throw Error('Display of a pending approval must be read-only');
    let json = {items:[],sources:[],changes:[]};
    if (['/api/documents','/api/files','/api/services','/api/vault/assistant/requests','/api/vault/assistant/catalogue','/api/translate/pdf'].includes(pathname)
        || ['/tools','/history','/proposals'].some(s => pathname.endsWith(s))) json = [];
    if (pathname === '/api/notifications') json = {items:[],next:null,unread:0};
    if (pathname === '/api/health') json = {worker:true};
    if (pathname === '/api/me') json = {user:{id:'30000000-0000-4000-8000-000000000001',name:'Lumen QA',email:'fixture@example.test',csrf:'synthetic'},can_create:true};
    if (pathname === '/api/tasks') json = [task];
    if (pathname === '/api/tasks/' + id) json = task;
    if (pathname === '/api/conversations') json = {items:[task],next:null};
    if (pathname.endsWith('/tool-approvals')) {
      json = approvals.filter(row => !row.repeat || new URL(route.request().url()).searchParams.get("repeat")==="true");
    }
    if (pathname === '/api/events/stream') return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    return route.fulfill({json});
  });
  const yes = page.getByRole('button', {name: 'Für diesen Auftrag erlauben', exact: true});
  const no = page.getByRole('button', {name: 'Ablehnen', exact: true});
  for (const [width, height] of [[1440, 900], [390, 844]]) {
    await page.setViewportSize({width, height});
    await page.goto(origin + '/?app=conversations&task=' + id);
    await yes.waitFor();
    await page.getByRole('button', {name: 'Auftrag abbrechen', exact: true}).waitFor();
    await page.evaluate(() => document.fonts.ready);
    for (const target of [yes, no, page.getByLabel('Befehl', {exact: true})]) {
      assert(await target.evaluate(el => {
        const r = el.getBoundingClientRect(), view = el.closest('.conversation-transcript').getBoundingClientRect();
        return r.top >= view.top && r.bottom <= view.bottom && el.contains(document.elementFromPoint(r.x + r.width/2, r.y + r.height/2));
      }), 'Decision is obscured before first interaction at ' + width);
    }
  }
  const once = page.getByRole('button', {name:"Einmal erlauben", exact:true});
  const body = JSON.stringify({title:"Sommerkonzert", body:"Probe im Saal"});
  approvals = [{id:"request-2", repeat, tool:"lumen_notes_create", body}];
  for (const width of [1440,390]) {
    await page.setViewportSize({width,height:width === 390 ? 844 : 900});
    await page.reload();
    await once.waitFor();
    await page.evaluate(() => document.fonts.ready);
    assert(await yes.count() === 0, "Not a computer approval");
    assert(await page.getByLabel("Neue Angaben").textContent() === body, "Exact arguments");
    await page.getByText(repeat,{exact:true}).waitFor();
    for (const target of [once,no]) {
      assert(await target.evaluate(el => {
        const r=el.getBoundingClientRect(), view=el.closest('.conversation-transcript').getBoundingClientRect();
        return r.top >= view.top && r.bottom <= view.bottom && el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
      }), "Additional action obscured at " + width);
    }
  }
  await once.click();
  await page.getByRole("status").filter({hasText:"Erlaubt."}).waitFor();
  assert(posted?.allow === true && posted.repeat === repeat, "Approval must identify the earlier receipt");
  approvals = [{...decision, body: ''}];
  await page.reload(); await no.waitFor();
  assert(await yes.count() === 0, 'A request without its command must not be approvable');
  approvals = [];
  await page.reload();
  await page.getByRole('link', {name: 'Anfragen und Freigaben'}).waitFor();
  task = {...task, waits_for_part: true};
  await page.reload(); await page.getByText('Wartet auf Teilaufträge', {exact:true}).first().waitFor();
  assert(await page.getByText('Lumen wartet auf deine Entscheidung.', {exact:true}).count() === 0, 'Waiting for a child is not a human decision');
  approvals = [decision];
  task = {...task, waits_for_part:false, can_write:false};
  await page.reload(); await page.getByText(decision.device_name, {exact:false}).first().waitFor();
  assert(await yes.count() === 0 && await no.count() === 0, 'Read-only views expose no decision');
  return {passed:true, mocked:true, widths:[1440,390], withoutCommand:true, serviceLink:true, subtask:true};
}
