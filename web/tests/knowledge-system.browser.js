async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const id = n => '10000000-0000-4000-8000-00000000000' + n;
  const profile = {id: id(1), title: 'pve-test', kind: 'note', collection: 'Infrastruktur', revision: 2, can_write: true, updated: '2027-01-01T10:00:00Z',
    body: '## Steckbrief\n- Name: pve-test · Zugriff: SSH\n\n## Änderungsprotokoll\n\n### 2027-01-01 09:10 UTC · Geprüft\n\n- Stabilität: in Ordnung · Performance: in Ordnung · Sicherheit: Hinweis\n'};
  const own = {...profile, id: id(2), title: 'Merkzettel', body: 'Eigene Notiz'};
  const system = {id: id(9), name: 'pve-test', tasks: [{id: id(3), name: 'Zustand prüfen', state: 'approved'}, {id: id(4), name: 'Steuern', state: 'draft'}]};
  const asked = [];
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url()), path = url.pathname;
    if (path === '/api/events/stream') return route.fulfill({status: 204});
    if (path === '/api/documents' || path === '/api/note-collections') asked.push(path + ':' + url.searchParams.get('tasks'));
    const value = {
      '/api/me': {user:{id:'test', name:'Probe', admin:true, csrf:'fixture'}, can_create:true},
      '/api/conversations': {items:[],next:null}, '/api/persona': {profile:{},presets:[]},
      '/api/sync-preferences': {enabled:false}, '/api/health': {worker:true}, '/api/notifications': {items:[],unread:0,next:null},
      '/api/note-drafts/tags': {tags:[]}, '/api/chats/linked': {places:[],chats:[],names:{}},
      '/api/note-collections': [{name:'Infrastruktur', count:2, app_tasks:2, can_write:true}],
      '/api/documents': [profile, own], ['/api/documents/' + profile.id]: profile, ['/api/documents/' + profile.id + '/system']: system,
    }[path] ?? [];
    return route.fulfill({json:value});
  });
  await page.setViewportSize({width: 1280, height: 860});
  await page.goto(origin + '/?app=note&note=' + profile.id);
  const tasks = page.getByRole('region', {name: 'Aufgaben'});
  await tasks.waitFor();
  const task = tasks.getByRole('link', {name: 'Zustand prüfen'});
  const app = '/?app=infrastructure&system=' + system.id;
  if (await task.getAttribute('href') !== app + '&note=' + id(3)) throw Error('Aufgabe ohne Verweis in die App');
  if (await tasks.getByRole('link', {name: 'System in der Infrastruktur ansehen'}).getAttribute('href') !== app) throw Error('Verweis auf das System fehlt');
  if (asked.some(row => !row.endsWith(':app'))) throw Error('Notes fragt ohne tasks=app: ' + asked);
  await page.screenshot({path: 'output/playwright/knowledge-system-desktop.png'});
  await page.setViewportSize({width: 390, height: 844});
  await tasks.waitFor();
  const wide = await page.evaluate(() => document.documentElement.scrollWidth);
  if (wide > 390) throw Error('Seitwärts zu breit: ' + wide);
  await tasks.scrollIntoViewIfNeeded();
  await page.screenshot({path: 'output/playwright/knowledge-system-phone.png'});
  // A click leads into the app with the system and its task in the address, and „Zurück“ back to the note.
  await page.setViewportSize({width: 1280, height: 860});
  await task.click();
  await page.waitForURL(url => url.searchParams.get('app') === 'infrastructure' && url.searchParams.get('system') === system.id && url.searchParams.get('note') === id(3));
  await page.goBack();
  await tasks.waitFor();
  return {asked: asked.length};
}
