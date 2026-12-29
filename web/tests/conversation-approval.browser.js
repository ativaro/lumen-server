async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const assert = (ok, reason) => { if (!ok) throw Error(reason); };
  // The page moves the card into view as the lines around it load; measured in between, it would seem hidden.
  const settled = async check => { for (let i = 0; i < 40; i++) { if (await check()) return true; await page.waitForTimeout(50); } return false; };
  const id = '40000000-0000-4000-8000-000000000001';
  // A long command stays inside its own box: the buttons are in view before the first interaction.
  const decision = {id:'request-1', title:'Befehl auf deinem Rechner erlauben?', code:true, lines:[{label:'Rechner', text:'Prüfrechner'}], note:'Niemand schaut zu, und Lumen hat Fremdes gelesen. Deine Erlaubnis gilt für alle weiteren Befehle und Dateiübertragungen dieses Auftrags, auch auf anderen deiner Rechner.', device:'test-device', device_name:'Prüfrechner', body:Array.from({length:60}, (_, i) => 'echo Zeile ' + i).join('\n')};
  let approvals = [decision];
  let posted;
  const notice = "Die Einladung ist im Chat angekommen. Bei Ben hat der Kalendereintrag nicht geklappt.";
  const repeat = "30000000-0000-4000-8000-000000000004";
  let task = {id, conversation_id:id, title:'Langer Auftrag. '.repeat(7), kind:'assistant', can_write:true,
    state:'waiting_approval', result:'', prompt:'Langer Auftrag. '.repeat(250), created:'2026-12-02T12:00:00Z', revision:1, attachments:[]};
  await page.unrouteAll({behavior:'wait'});
  await page.addInitScript(() => localStorage.setItem('lumen-language','de'));
  await page.route('**/api/**', route => {
    const pathname = new URL(route.request().url()).pathname;
    if (pathname.endsWith('/approvals/tool/meeting') && route.request().method() === 'POST') {
      assert(route.request().postDataJSON().allow === true, 'The meeting needs her explicit permission');
      approvals = [];
      return route.fulfill({json: {state: "queued", notice}});
    }
    if (pathname.endsWith('/approvals/tool/request-2') && route.request().method() === 'POST') {
      posted = route.request().postDataJSON();
      approvals = [];
      return route.fulfill({json: {state: "queued"}});
    }
    if (route.request().method() !== 'GET') throw Error('Display of a pending approval must be read-only');
    let json = {items:[],sources:[],changes:[]};
    if (['/api/acts','/api/documents','/api/files','/api/services','/api/vault/assistant/requests','/api/vault/assistant/catalogue','/api/translate/pdf'].includes(pathname)
        || ['/tools','/history','/proposals','/events','/devices','/handoffs'].some(s => pathname.endsWith(s))) json = [];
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
  const yes = page.getByRole('button', {name: 'Erlauben', exact: true});
  const no = page.getByRole('button', {name: 'Nicht jetzt', exact: true});
  for (const [width, height] of [[1440, 900], [390, 844]]) {
    await page.setViewportSize({width, height});
    await page.goto(origin + '/?app=conversations&task=' + id);
    await yes.waitFor();
    await page.getByRole('button', {name: 'Auftrag abbrechen', exact: true}).waitFor();
    await page.evaluate(() => document.fonts.ready);
    for (const target of [yes, no, page.getByLabel('Befehl auf deinem Rechner erlauben?', {exact: true})]) {
      assert(await settled(() => target.evaluate(el => {
        const r = el.getBoundingClientRect(), view = el.closest('.conversation-transcript').getBoundingClientRect();
        return r.top >= view.top && r.bottom <= view.bottom && el.contains(document.elementFromPoint(r.x + r.width/2, r.y + r.height/2));
      })), 'Decision is obscured before first interaction at ' + width);
    }
    assert(await page.evaluate(() => document.querySelector('.decision-status').getBoundingClientRect().top
      >= document.querySelector('.conversation-message--user').getBoundingClientRect().bottom), 'The question is not above what it asks for at ' + width);
  }
  const body = JSON.stringify({title:"Sommerkonzert", body:"Probe im Saal"});
  approvals = [{id:"request-2", repeat, tool:"lumen_notes_create", body, code:true, title:"Weitere Änderung erlauben?",
    lines:[{label:"Bereits ausgeführt", text:"Notiz anlegen"}],
    note:"Nach der Unterbrechung könnte sich die Änderung wiederholen. Deine Erlaubnis gilt nur für die Angaben oben.\nVorheriger Beleg: " + repeat}];
  for (const width of [1440,390]) {
    await page.setViewportSize({width,height:width === 390 ? 844 : 900});
    await page.reload();
    await yes.waitFor();
    await page.evaluate(() => document.fonts.ready);
    assert(await page.getByLabel("Weitere Änderung erlauben?").textContent() === body, "Exact arguments");
    await page.getByText("Vorheriger Beleg: " + repeat, {exact:true}).waitFor();
    for (const target of [yes,no]) {
      assert(await settled(() => target.evaluate(el => {
        const r=el.getBoundingClientRect(), view=el.closest('.conversation-transcript').getBoundingClientRect();
        return r.top >= view.top && r.bottom <= view.bottom && el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
      })), "Additional action obscured at " + width);
    }
  }
  await yes.click();
  await page.getByRole("status").filter({hasText:"Erlaubt."}).waitFor();
  assert(posted?.allow === true && posted.repeat === repeat, "Approval must identify the earlier receipt");
  approvals = [{id:'meeting', tool:'lumen_chat_write', title:'Besprechung in „Umzug“ ansetzen?', window:true,
    body:'Lumen versucht, den Termin für alle mit Konto einzutragen.', note:'Mit deiner Erlaubnis steht die Besprechung in deinem Namen im Chat.'}];
  await page.reload();
  await yes.click();
  await page.getByRole("status").filter({hasText:notice}).waitFor({timeout:3000});
  // A new group Lumen prepared: who is in it, two of one name told apart, and the first message stand whole.
  const group = 'Mit dir in der Gruppe:\nBen\nDora Weber (Familie, Chat zu zweit)\nDora Weber (kein gemeinsamer Chat)\n\nErste Nachricht:\nHallo zusammen, wir treffen uns am Samstag um zehn am Bahnhof. Bringt bitte etwas zu trinken mit.';
  approvals = [{id:'request-3', tool:'lumen_chat_write', title:'Gruppe „Urlaub“ anlegen?', body:group, window:true,
    note:'Mit deiner Erlaubnis entsteht die Gruppe mit genau diesen Personen, und du verwaltest sie. Die erste Nachricht steht dort in deinem Namen, als von Lumen geschrieben.'}];
  for (const [width, height, size] of [[1440, 900, 'wide'], [390, 844, 'small']]) {
    await page.setViewportSize({width, height});
    await page.reload();
    await yes.waitFor();
    await page.evaluate(() => document.fonts.ready);
    const card = page.getByLabel('Gruppe „Urlaub“ anlegen?', {exact:true});
    assert(await card.textContent() === group, 'The card does not say who is in the group at ' + width);
    assert(await card.evaluate(el => el.scrollWidth <= el.clientWidth && el.scrollHeight <= el.clientHeight), 'The people or the message are cut off at ' + width);
    if (typeof screenshot === 'function') await screenshot('group-' + size);
    // A long card scrolls like any long message; both answers are reachable and not covered there.
    for (const target of [yes, no]) {
      await target.scrollIntoViewIfNeeded();
      assert(await settled(() => target.evaluate(el => {
        const r=el.getBoundingClientRect(), view=el.closest('.conversation-transcript').getBoundingClientRect();
        return r.top >= view.top && r.bottom <= view.bottom && el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
      })), 'The decision about the group cannot be reached at ' + width);
    }
    if (typeof screenshot === 'function') await screenshot('group-' + size + '-answers');
  }
  await page.setViewportSize({width:1440,height:900});
  approvals = [{...decision, body: ''}];
  await page.reload(); await no.waitFor();
  assert(await yes.count() === 0, 'A request without its command must not be approvable');
  approvals = [];
  task = {...task, infrastructure_plans:[repeat], outcomes:[{id:1, title:'Ablage', body:'Zwölf Dateien abgelegt. Bericht erstellen.'}]};
  await page.reload();
  await page.locator('.decision-status').waitFor();
  if (typeof screenshot === 'function') await screenshot('pending');
  const plan = page.getByRole('link', {name:'Plan ansehen',exact:true});
  await plan.waitFor();
  assert(new URL(await plan.getAttribute('href'),origin).searchParams.get('plan')===repeat,'wrong plan');
  assert(await page.getByRole('link', {name:'Dienstanfrage prüfen'}).count()===0,'false service link');
  await page.getByText('Zwölf Dateien abgelegt. Bericht erstellen.',{exact:true}).waitFor();
  const outcomes = page.locator('.conversation-outcomes');
  await page.getByRole('button', {name:'Zur neuesten Nachricht',exact:true}).click();
  await page.waitForFunction(() => {
    const results = document.querySelector('.conversation-outcomes');
    const rect = results?.getBoundingClientRect();
    return rect && document.elementFromPoint(rect.left+rect.width/2, rect.top+rect.height/2)?.closest('.conversation-outcomes');
  });
  if (typeof screenshot === 'function') await screenshot('outcome-small');
  task = {...task, outcomes:[...task.outcomes, {id:2,title:'Bericht',body:'Bericht gespeichert.',final:true}]};
  await page.setViewportSize({width:1440,height:900});
  await page.reload();
  await page.getByText('Bericht gespeichert.',{exact:true}).waitFor();
  assert(await outcomes.locator('li').count()===2,'Reload lost or duplicated outcomes');
  await page.getByRole('button', {name:'Zur neuesten Nachricht',exact:true}).click();
  await page.waitForFunction(() => {
    const results = document.querySelector('.conversation-outcomes');
    const rect = results?.getBoundingClientRect();
    return rect && document.elementFromPoint(rect.left+rect.width/2, rect.top+rect.height/2)?.closest('.conversation-outcomes');
  });
  if (typeof screenshot === 'function') await screenshot('outcome-wide');
  task = {...task, infrastructure_plans:[],waits_for_service:true};
  await page.reload();
  await page.getByRole('link', {name: 'Dienstanfrage prüfen'}).waitFor();
  task = {...task, waits_for_part: true};
  await page.reload(); await page.getByText('Wartet, bis die Arbeit fertig ist', {exact:true}).first().waitFor();
  assert(await page.getByText('Lumen wartet auf deine Entscheidung.', {exact:true}).count() === 0, 'Waiting for work is not a human decision');
  // In the conversation and where the task is looked at it says what it waits for, light and dark, wide and narrow.
  const errors = [];
  page.on('pageerror', error => errors.push(error.stack ?? error.message));
  page.on('console', message => { if (message.type() === 'error') errors.push(message.text()); });
  for (const [theme, look] of [['atelier', 'light'], ['graphite', 'dark']]) {
    await page.evaluate(value => localStorage.setItem('lumen-appearance', value), theme);
    for (const [width, height, size] of [[1440, 900, 'wide'], [390, 844, 'small']]) {
      await page.setViewportSize({width, height});
      await page.goto(origin + '/?app=conversations&task=' + id);
      await page.getByText('Wartet, bis die Arbeit fertig ist', {exact:true}).first().waitFor();
      await page.evaluate(() => document.fonts.ready);
      if (typeof screenshot === 'function') await screenshot('waiting-conversation-' + look + '-' + size);
      await page.goto(origin + '/?app=tasks&task=' + id);
      await page.getByText('Dieser Lauf wartet, bis die angestoßene Arbeit fertig ist, und macht danach selbst weiter.', {exact:true}).waitFor();
      await page.waitForTimeout(1500);
      assert(errors.length === 0, 'The task page broke: ' + errors.join(' | '));
      assert(await page.getByText('Dieser Auftrag wartet auf deine Entscheidung', {exact:false}).count() === 0, 'Waiting for work is not a human decision');
      await page.evaluate(() => document.fonts.ready);
      if (typeof screenshot === 'function') await screenshot('waiting-task-' + look + '-' + size);
    }
  }
  await page.setViewportSize({width:1440,height:900});
  await page.goto(origin + '/?app=conversations&task=' + id);
  approvals = [decision];
  task = {...task, waits_for_part:false, can_write:false};
  await page.reload(); await page.getByText(decision.device_name, {exact:false}).first().waitFor();
  assert(await yes.count() === 0 && await no.count() === 0, 'Read-only views expose no decision');
  // At the answer that failed: the same run once more, under the same key when the first try did not arrive.
  const owner = '30000000-0000-4000-8000-000000000001', next = '40000000-0000-4000-8000-000000000002', reruns = [];
  task = {...task, can_write:true, actor_id:owner, state:'failed', error:'Der Lauf ist abgebrochen.', prompt:'Fasse die Liste zusammen.'};
  await page.route('**/api/tasks/' + id + '/rerun', route => {
    reruns.push(route.request().postDataJSON());
    if (reruns.length === 1) return route.fulfill({status:503, json:{detail:'Gerade nicht erreichbar.'}});
    task = {...task, id:next, state:'queued', error:null};
    return route.fulfill({json:task});
  });
  await page.route('**/api/tasks/' + next, route => route.fulfill({json:task}));
  await page.reload();
  const again = page.locator('.conversation-message--assistant').getByRole('button', {name:'Erneut versuchen', exact:true});
  await again.click();
  await page.getByText('Gerade nicht erreichbar.').waitFor();
  await again.click();
  await again.waitFor({state:'detached'});
  assert(reruns.length === 2 && reruns[0].revision === 1 && reruns[0].request_id === reruns[1].request_id, 'rerun sent ' + JSON.stringify(reruns));
  return {passed:true, mocked:true, widths:[1440,390], withoutCommand:true, serviceLink:true, subtask:true};
}
