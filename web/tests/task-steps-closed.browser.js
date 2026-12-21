async page => {
  // Her yes, her no or her „Zurücknehmen“ to a card of several steps reaches every step although the page is gone right after
  // the tap (N20-1, N21-2): the first request that leaves the page names all of them, in the order of the card (take back:
  // the newest first), and what the server refuses stops the card where it is and is said as before. Mock API only; nothing is
  // answered before the page leaves, as when it is closed, reloaded or put to sleep in the middle.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const assert = (ok, reason) => { if (!ok) throw Error(reason); };
  // The cases of the page that leaves are all run before the first failure is told.
  const problems = [], soft = (ok, reason) => { if (!ok) problems.push(reason); };
  const id = '43000000-0000-4000-8000-000000000001';
  const task = {id, conversation_id:id, title:'Drei Schritte', kind:'assistant', can_write:true, state:'completed', result:'Das wartet auf dich.', prompt:'Leg alles an.', created:'2026-12-20T12:00:00Z', revision:1, attachments:[]};
  const step = (n, title, state = 'proposed') => ({id:'53000000-0000-4000-8000-00000000000' + n, task_id:id, state, can_decide:state === 'proposed', can_undo:state === 'done', title, why:[], error:'', step:{kind:'note', title, body:''}, names:{}});
  const card = state => [step(3, 'Notiz drei', state), step(2, 'Notiz zwei', state), step(1, 'Notiz eins', state)];
  const ask = {id:'63000000-0000-4000-8000-000000000001', together:true, title:'Nachricht senden?', body:'Bis Samstag!', lines:[], note:'', renewed:'r1'};
  let acts = card('proposed'), asked = [], sent = [], leave = true, refuse = '', refused = 409, late = false, release, tab;
  const named = request => {
    const one = request.path.match(/\/acts\/([0-9a-f-]{36})\/(decision|undo)$/);
    return one ? [one[1]] : request.body.ids ?? [];
  };
  const mock = async (page) => {
    await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
    await page.route('**/api/**', async route => {
      const request = route.request(), pathname = new URL(request.url()).pathname;
      if (request.method() === 'POST' && /\/api\/(acts|tasks)\//.test(pathname)) {
        const body = request.postDataJSON();
        sent.push({path: pathname, body});
        // The page is gone before anything is answered: it is closed at the first request, which is never answered.
        if (leave) { void page.close(); return; }
        // The answer comes late, as when the steps of the card take their time.
        if (late) await new Promise(resolve => { release = resolve; });
        if (refuse && pathname.includes('/acts/')) return route.fulfill({status:refused, json:{detail:refuse}});
        if (pathname.includes('/approvals/tool/')) { asked = []; return route.fulfill({json:{state:'queued'}}); }
        const ids = named({path: pathname, body}), undo = pathname.endsWith('/undo');
        acts = acts.map(row => !ids.includes(row.id) ? row : {...row, state: undo ? 'undone' : body.allow ? 'done' : 'declined', can_decide:false, can_undo:!undo && body.allow});
        return route.fulfill({json:[]});
      }
      if (request.method() !== 'GET') return route.fulfill({status:500, json:{detail:'No other writes'}});
      let json = {items:[], sources:[], changes:[]};
      if (['/api/documents', '/api/files', '/api/services', '/api/vault/assistant/requests', '/api/vault/assistant/catalogue', '/api/translate/pdf'].includes(pathname)
          || ['/tools', '/history', '/proposals'].some(s => pathname.endsWith(s))) json = [];
      if (pathname.endsWith('/tool-approvals')) json = asked;
      if (pathname === '/api/acts') json = acts;
      if (pathname === '/api/notifications') json = {items:[], next:null, unread:0};
      if (pathname === '/api/health') json = {worker:true};
      if (pathname === '/api/me') json = {user:{id:'33000000-0000-4000-8000-000000000001', name:'Lumen QA', email:'fixture@example.test', csrf:'synthetic'}, can_create:true};
      if (pathname === '/api/tasks') json = [task];
      if (pathname === '/api/tasks/' + id) json = task;
      if (pathname === '/api/conversations/' + id) json = task;
      if (pathname === '/api/conversations') json = {items:[task], next:null};
      if (pathname === '/api/events/stream') return route.fulfill({contentType:'text/event-stream', body:': fixture\n\n'});
      return route.fulfill({json});
    });
  };
  const open = async () => {
    tab = await page.context().newPage();
    await mock(tab);
    await tab.setViewportSize({width:1280, height:800});
    await tab.goto(origin + '/?app=conversations&task=' + id);
    return tab;
  };
  const ids = rows => rows.map(row => row.id);
  const wait = async (condition, why) => { for (let i = 0; i < 80 && !condition(); i++) await page.waitForTimeout(100); assert(condition(), why); };

  // The page leaves right after the tap: the one request that left it names every step of the card, in its order.
  for (const [name, button, body] of [['yes', 'Erlauben', true], ['no', 'Nicht jetzt', false]]) {
    acts = card('proposed'); sent = []; leave = true; asked = [];
    const tab = await open();
    await tab.locator('.approval-card').getByRole('button', {name:button, exact:true}).click();
    await wait(() => sent.length > 0, 'No request left the page: ' + name);
    await page.waitForTimeout(300);
    const first = sent.flatMap(request => named(request));
    soft(first.join() === ids(acts.slice().reverse()).join(), `Her ${name} reached ${first.length} of 3 steps before the page left, in the order of the card: ${first.join()} (${JSON.stringify(sent)})`);
    soft(sent.every(request => (request.body.allow ?? body) === body), 'Her ' + name + ' was sent as the other answer');
  }
  // The way back of a done card: the newest first, in the one request that leaves.
  acts = card('done'); sent = []; leave = true;
  {
    const tab = await open();
    await tab.getByRole('button', {name:'Zurücknehmen', exact:true}).click();
    await wait(() => sent.length > 0, 'No request left the page: take back');
    await page.waitForTimeout(300);
    const first = sent.flatMap(request => named(request));
    soft(first.join() === ids(acts).join(), `Taking back reached ${first.length} of 3 steps before the page left, newest first: ${first.join()}`);
    soft(sent.every(request => request.path.endsWith('/undo')), 'Taking back was sent as something else: ' + JSON.stringify(sent));
  }

  // The page stays: her yes decides the steps of the card, and her message goes last, after the steps are answered.
  acts = card('proposed'); sent = []; leave = false; asked = [ask]; refuse = ''; task.state = 'waiting_approval';
  {
    const tab = await open();
    await tab.getByText('Nachricht senden?', {exact:true}).waitFor();
    await tab.locator('.approval-card').getByRole('button', {name:'Erlauben', exact:true}).click();
    await wait(() => sent.some(request => request.path.includes('/approvals/tool/')), 'Her message was not answered');
    assert(sent.at(-1).path.includes('/approvals/tool/') && sent.slice(0, -1).flatMap(named).length === 3, 'Her message is not last: ' + JSON.stringify(sent.map(request => request.path)));
    assert(sent.at(-1).body.allow === true && sent.at(-1).body.renewed === 'r1', 'Her message was answered as: ' + JSON.stringify(sent.at(-1).body));
    await tab.getByText('Erledigt: Notiz eins · Notiz zwei · Notiz drei', {exact:false}).waitFor();
    assert(await tab.locator('.approval-card').count() === 0 && await tab.getByRole('alert').count() === 0, 'The card stays or an error shows after her yes');
    // And back again, all three at once.
    sent = [];
    await tab.getByRole('button', {name:'Zurücknehmen', exact:true}).click();
    await wait(() => sent.length > 0, 'No request for the way back');
    await tab.getByText('Erledigt:', {exact:false}).waitFor({state:'detached'});
    assert(sent.flatMap(named).join() === ids(card('done')).join(), 'Way back: ' + JSON.stringify(sent));
    await tab.close();
  }

  // The card has no clock of its own: its steps may take longer than the 30 seconds one request is given, and nothing says the
  // request took too long while the server is still at work.
  acts = card('proposed'); sent = []; leave = false; asked = []; refuse = ''; late = true; task.state = 'completed';
  {
    const tab = await open();
    await tab.locator('.approval-card').waitFor();
    await tab.clock.install();
    await tab.locator('.approval-card').getByRole('button', {name:'Erlauben', exact:true}).click();
    await wait(() => sent.length > 0 && release, 'The request of the card did not leave');
    await tab.clock.fastForward(45000);
    const alerts = (await tab.getByRole('alert').allInnerTexts()).filter(text => text.includes('dauert zu lange'));
    assert(!alerts.length, 'The card says it took too long while the server is at work: ' + alerts.join(' | '));
    late = false; release();
    await tab.getByText('Erledigt: Notiz eins · Notiz zwei · Notiz drei', {exact:false}).waitFor();
    await tab.close();
  }

  // A step the server refuses stops the card there: the answer of the server is said as it was, the rest of the card stays, and her
  // message is not answered. The same where the server has no work place for the next step (503): the steps before are answered, and
  // she can answer the rest again.
  for (const [status, said] of [[409, 'Dieser Vorschlag ist abgelaufen oder schon entschieden.'], [503, 'Die Lesefreigabe ist gerade beschäftigt. Bitte erneut versuchen.']]) {
    acts = card('proposed'); sent = []; leave = false; asked = [ask]; refuse = said; refused = status; task.state = 'waiting_approval';
    const tab = await open();
    await tab.getByText('Nachricht senden?', {exact:true}).waitFor();
    await tab.locator('.approval-card').getByRole('button', {name:'Erlauben', exact:true}).click();
    await tab.getByRole('alert').getByText(said).waitFor();
    assert(sent.every(request => request.path.includes('/acts/')), status + ': her message was answered after a refused step: ' + JSON.stringify(sent.map(request => request.path)));
    await tab.locator('.approval-card').waitFor();
    assert(await tab.locator('.approval-card li').count() === 4, status + ': the card lost steps');
    assert(await tab.locator('.approval-card').getByRole('button', {name:'Erlauben', exact:true}).isEnabled(), status + ': the card cannot be answered again');
    await tab.close();
  }
  assert(!problems.length, problems.join('\n'));
}
