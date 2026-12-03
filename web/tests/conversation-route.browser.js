async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const actor = '10000000-0000-4000-8000-000000000001';
  const row = n => ({
    id: '20000000-0000-4000-8000-00000000000'+n,
    conversation_id: '30000000-0000-4000-8000-00000000000'+n,
    artifact_id: '40000000-0000-4000-8000-00000000000'+n,
    actor_id: actor, kind: 'assistant', state: 'completed', revision: 1, can_write: true,
    title: 'Gespräch '+n, conversation_title: 'Gespräch '+n, prompt: 'Frage '+n,
    result: 'Antwort '+n, created: '2026-12-03T08:00:00Z',
  });
  const first = row(1), second = row(2), saved = [first];
  let sends = 0, acknowledge;
  const confirmation = new Promise(resolve => { acknowledge = resolve; });
  let pendingRead, temporarilyUnavailable = false;
  const unavailable = '20000000-0000-4000-8000-000000000099';
  await page.addInitScript(() => localStorage.setItem('lumen-language','de'));
  await page.route('**/api/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname;
    let data = [];
    if (path === '/api/me') data = {user:{id:actor,name:'Test',email:'local@test.invalid',admin:true,csrf:'fixture'},can_create:true};
    if (path === '/api/health') data = {worker:true};
    if (path === '/api/sync-preferences') data = {enabled:false};
    if (path === '/api/persona') data = {presets:[],profile:{}};
    if (path === '/api/notifications') data = {items:[],unread:0,next:null};
    if (path === '/api/conversations') data = {items:saved,next:null};
    if (path.startsWith('/api/conversations/')) data = saved.find(t => path.endsWith('/'+t.conversation_id));
    if (path.endsWith('/sources')) data = {items:[],unavailable:0};
    if (path === '/api/tasks' && request.method() === 'POST') {
      if (++sends !== 1 || request.postDataJSON().prompt !== second.prompt) throw Error('Unexpected submission');
      await confirmation;
      saved.unshift(second);
      data = second;
    }
    if (path === '/api/tasks/'+unavailable) return route.fulfill({status:404,json:{detail:'Unbekanntes Gespräch'}});
    if (temporarilyUnavailable && path === '/api/tasks/'+first.id)
      return route.fulfill({status:503,json:{detail:'Gespräch vorübergehend nicht verfügbar'}});
    for (const item of saved) if (path === '/api/tasks/'+item.id) {
      if (pendingRead && item.id === second.id) await pendingRead;
      data = item;
    }
    for (const item of saved) if (path === '/api/files/'+item.artifact_id+'/content')
      return route.fulfill({contentType:'text/markdown',headers:{'Content-Disposition':'attachment; filename="Ergebnis.md"'},body:item.result});
    await route.fulfill({json:data});
  });
  const current = page.locator('.conversation-page-host:visible .conversation-transcript');
  async function check(item) {
    await current.locator('.answer').getByText(item.result,{exact:true}).waitFor();
    const answers = await current.locator('.conversation-message--assistant .answer').allTextContents();
    const questions = await current.locator('.conversation-message--user').allTextContents();
    if (answers.length !== 1 || questions.length !== 1 || questions[0].trim() !== item.prompt)
      throw Error('Unexpected transcript '+JSON.stringify({answers,questions}));
    const url = new URL(page.url());
    if (url.search !== '?app=conversations&task='+item.id) throw Error('Conversation route missing or incorrect: '+url.search);
    const menu = current.locator('.conversation-more');
    if (!await menu.evaluate(el => el.open)) await menu.locator('summary').click();
    const links = await menu.locator('a[href]').evaluateAll(elements => elements.map(el => el.getAttribute('href')));
    if (links.length !== 1 || links[0] !== '/api/files/'+item.artifact_id+'/content') throw Error('Wrong result link '+links);
  }
  async function empty() {
    await page.getByRole('heading',{name:'Neues Gespräch',exact:true}).waitFor();
    if (new URL(page.url()).search !== '?app=conversations') throw Error('Empty conversation retained task');
  }
  await page.goto(origin+'/?app=conversations');
  await empty();
  const recent = page.getByRole('region',{name:'Letzte Gespräche'});
  await recent.getByRole('button',{name:/Gespräch 1/}).click();
  await check(first);
  await page.reload();
  await check(first);
  await page.getByRole('button',{name:'Neues Gespräch',exact:true}).last().click();
  await empty();
  const input = page.getByRole('textbox',{name:'Nachricht an Lumen',exact:true});
  await input.fill(second.prompt);
  const sending = page.waitForRequest(req => req.method() === 'POST' && new URL(req.url()).pathname === '/api/tasks');
  await input.press('Enter'); await sending;
  try { await empty(); } finally { acknowledge(); }
  await check(second);
  await page.reload();
  await check(second);
  await recent.getByRole('button',{name:/Gespräch 1/}).click();
  await check(first);
  await input.fill('Mein Entwurf');
  const dismissed = page.waitForEvent('dialog').then(dialog => dialog.dismiss());
  await page.evaluate(() => history.back());
  await dismissed;
  await page.waitForURL('**/*task='+first.id);
  if (await input.inputValue() !== 'Mein Entwurf') throw Error('Cancelled navigation lost the draft');
  await input.fill('');
  // A late read for B must not replace A after a quick Back and Forward.
  let release;
  pendingRead = new Promise(resolve => { release = resolve; });
  const started = page.waitForRequest(req => new URL(req.url()).pathname === '/api/tasks/'+second.id);
  await page.goBack(); await started;
  await page.goForward(); await check(first);
  release(); pendingRead = null;
  await page.goBack(); await check(second);
  await page.goBack(); await empty();
  await page.goForward(); await check(second);
  await page.goForward(); await check(first);
  await page.getByRole('button',{name:'Neues Gespräch',exact:true}).last().click();
  await page.reload(); await empty();
  await recent.getByRole('button',{name:/Gespräch 1/}).click();
  await check(first);
  await page.locator('.account-menu summary').click();
  await page.getByRole('button',{name:'Wartung & Diagnose',exact:true}).click();
  await page.waitForURL(origin+'/?app=tasks');
  await page.goBack(); await check(first);
  await page.goto(origin+'/?app=conversations&task='+unavailable);
  await page.getByText('Unbekanntes Gespräch',{exact:true}).first().waitFor();
  if (await current.locator('.answer').count()) throw Error('Unavailable conversation displayed a previous answer');
  await page.getByRole('button',{name:'Meldung schließen'}).click();
  await input.fill('Weiter nach dem Ladefehler');
  await input.fill('');
  await recent.getByRole('button',{name:/Gespräch 1/}).click();
  await check(first);
  temporarilyUnavailable = true;
  await page.reload();
  await page.getByText('Gespräch vorübergehend nicht verfügbar',{exact:true}).first().waitFor();
  await page.getByRole('button',{name:'Meldung schließen'}).click();
  await input.fill('Lokaler Entwurf');
  if (new URL(page.url()).searchParams.get('task') !== first.id) throw Error('Lost conversation address on error');
  temporarilyUnavailable = false;
  await page.reload();
  await check(first);
  const download = page.waitForEvent('download');
  await current.getByRole('link',{name:'Ergebnisdatei herunterladen'}).click();
  const bytes = [];
  const stream = await (await download).createReadStream();
  for await (const chunk of stream) bytes.push(chunk);
  if (Buffer.concat(bytes).toString('utf8') !== first.result) throw Error('Wrong result file after reload');
  await page.getByRole('button',{name:'Neues Gespräch',exact:true}).last().click();
  await empty();
  if (sends !== 1) throw Error('Expected one submission');
  return {passed:true, sends, openedReload:true, sentReload:true, twoConversations:true, backForward:true, emptyReload:true, draftPreserved:true, delayedRead:true, unavailable:true, dismissedErrorUsable:true, downloadedAfterReload:true};
}
