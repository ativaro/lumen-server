async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const notes = ['Erster Eintrag', 'Verlinkter Eintrag'].map((title, index) => ({
    id: '10000000-0000-4000-8000-00000000000' + index, title, body: 'Gespeicherter Text',
    kind: 'note', collection: '', revision: 1, can_write: true, updated: '2026-12-03T10:00:00Z'
  }));
  let confirmations = 0;
  const writes = [];
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  const rounds = 6;
  page.on('dialog', dialog => { confirmations++; return dialog.dismiss(); });
  await page.route('**/api/**', route => {
    const req = route.request(), path = new URL(req.url()).pathname;
    if (req.method() !== 'GET' && path !== '/api/note-drafts/tags') {
      const value = req.postDataJSON(), note = notes.find(item => path === '/api/documents/' + item.id);
      writes.push(value.title);
      Object.assign(note, {title: value.title, body: value.body, revision: note.revision + 1});
      return route.fulfill({json: note});
    }
    if (path === '/api/events/stream') return route.fulfill({status: 204});
    const value = {
      '/api/me': {user:{id:'test', name:'Probe', admin:true, csrf:'fixture'}, can_create:true},
       '/api/conversations': {items:[],next:null}, '/api/persona': {profile:{},presets:[]},
      '/api/sync-preferences': {enabled:false}, '/api/health': {worker:true}, '/api/notifications': {items:[],unread:0,next:null},
      '/api/note-drafts/tags': {tags:[]}, '/api/chats/linked': {places:[],chats:[],names:{}}, '/api/documents': notes, ['/api/documents/' + notes[1].id]: notes[1]
    }[path] ?? [];
    return route.fulfill({json:value});
  });
  await page.goto(origin + '/?app=note');
  const title = page.getByRole('textbox', {name:'Notiztitel'});
  await title.waitFor();
  // An ordinary source link exercises the app's real navigation and browser history.
  await page.evaluate(href => {
    const link = document.createElement('a');
    link.href = href; link.textContent = 'Quellverweis der Probe'; document.body.prepend(link);
  }, '/?app=note&note=' + notes[1].id);
  await page.getByRole('link', {name:'Quellverweis der Probe'}).click();
  const isTitle = name => page.waitForFunction(name => document.querySelector('[aria-label="Notiztitel"]')?.value === name, name);
  await isTitle(notes[1].title);
  await title.fill('Ungesicherter Titel');
  // "Zum Inhalt" and back stays on the same entry: no question, no reload, the draft stays.
  await page.evaluate(() => document.querySelector('.skip-link').click());
  await page.goBack();
  await page.waitForTimeout(500);
  if (confirmations || await title.inputValue() !== 'Ungesicherter Titel') throw Error('Zurück von "Zum Inhalt" fragt oder verliert den Entwurf: '+confirmations);
  // "Zurück" right after typing asks nothing: the note saves itself, also when it is left at once.
  for (let round = 1; round <= rounds; round++) {
    const name = 'Ungesicherter Titel ' + round;
    await title.fill(name);
    await page.goBack();
    await page.waitForURL(url => !url.searchParams.has('note'));
    await page.waitForFunction(() => !document.querySelector('[aria-label="Notiztitel"]'));
    for (let step = 0; step < 50 && !writes.includes(name); step++) await page.waitForTimeout(100);
    if (!writes.includes(name)) throw Error('Beim Verlassen nicht gespeichert in Runde ' + round + ': ' + writes);
    await page.goForward();
    await isTitle(name);
  }
  await page.goBack();
  await page.waitForURL(url => !url.searchParams.has('note'));
  await title.waitFor({state:'hidden'});
  await Promise.all([
    page.waitForResponse(r => new URL(r.url()).pathname === '/api/documents'),
    page.evaluate(() => window.dispatchEvent(new Event('focus')))
  ]);
  if (await title.isVisible()) throw Error('Der geschlossene Editor erscheint bei der Aktualisierung erneut');
  await page.goForward();
  await isTitle(notes[1].title);
  if (confirmations) throw Error('Unerwartete Rückfrage: ' + confirmations);
  return {confirmations, writes: writes.length, forward:await title.inputValue()};
}
