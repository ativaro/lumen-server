// A saved source can leave the first page of allowed notes, lose permission, or disappear.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  page.setDefaultTimeout(6000);
  const row = {id:'routine',name:'Wochenplan',prompt:'Sieh nach, was ansteht.',kind:'assistant',trigger:'interval',
    interval_minutes:60,timezone:'Europe/Zurich',source_ids:['blocked','gone','later'],service_refs:[],enabled:false,
    revision:1,can_write:true,senders:[],cron:'0 9 * * *'};
  let saved;
  await page.route('**/api/**', route => {
    const request = route.request(), path = new URL(request.url()).pathname;
    const send = json => route.fulfill({json});
    if (path === '/api/me') return send({user:{id:'test',name:'Test',csrf:'test'},can_create:true});
    if (path === '/api/sync-preferences') return send({profile:{language:'de'},enabled:false,revision:0});
    if (path === '/api/events/stream') return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    if (path === '/api/automation-budget') return send({used:0,remaining:1000,limit:1000,max_limit:1000,revision:1});
    if (path === '/api/chats') return send({chats:[],names:{}});
    if (path === '/api/code-library' || path === '/api/project-collections') return send({items:[],next:null});
    if (path === '/api/routines') return send([row]);
    if (path === '/api/routines/routine' && request.method() === 'PUT') {
      saved = request.postDataJSON().source_ids;
      if (saved.some(id => id !== 'later')) return route.fulfill({status:403,json:{}});
      return send({...row,source_ids:saved,revision:2});
    }
    if (path === '/api/documents') return send([{id:'fresh',title:'Einkauf',ai_allowed:true}]);
    if (path === '/api/documents/blocked') return send({id:'blocked',title:'Finanzen',ai_allowed:false});
    if (path === '/api/documents/later') return send({id:'later',title:'Jahresplan',ai_allowed:true});
    if (path === '/api/documents/gone') return route.fulfill({status:404,json:{}});
    if (path === '/api/notifications' || path === '/api/conversations') return send({items:[],next:null,unread:0});
    return send([]);
  });
  await page.goto(origin + '/?app=routines');
  const main = page.locator('#main-content');
  for (const name of ['Öffnen','Bearbeiten']) await main.getByRole('button',{name,exact:true}).click();
  const box = name => main.getByRole('checkbox',{name});
  await box('Einkauf').waitFor();
  const blocked = box(/Finanzen.*Für Lumen gesperrt/), gone = box(/Notiz gelöscht oder nicht mehr verfügbar/);
  await blocked.waitFor({timeout:3000});
  for (const check of [blocked,gone,box('Jahresplan')]) {
    if (!await check.isChecked()) throw Error('Missing selection');
  }
  await blocked.scrollIntoViewIfNeeded();
  if (screenshot) await screenshot('notes');
  for (const check of [blocked,gone]) {
    await check.uncheck();
    if (await check.count() && await check.isEnabled()) throw Error('Unavailable note can be selected again');
  }
  await main.getByRole('button',{name:'Nur speichern, pausiert'}).click();
  await main.getByRole('button',{name:'Fertig, zur Routine'}).waitFor();
  if (saved.join() !== 'later') throw Error('Changed the remaining sources: ' + saved);
}
