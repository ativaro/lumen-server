async (page, screenshot) => {
  // Files, pictures and long texts in a question to Lumen beside a chat: the column takes them by the picker of a
  // conversation (choose, paste, drop, from the Drive), keeps them with the words over a shut column and a reload, and
  // gets both back when the question is refused; with the column shut meanwhile it stays above, whole. „Nur ich“ in the
  // chat's input takes the waiting files along, and a refused one never comes back into that input; where the chat reads
  // the question too, it goes out after the files it is about. The chat window of the desktop attaches nothing
  // to a question to herself. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [], asked = [], posted = [], uploaded = [], runs = [];
  const person = (id, name) => ({ id: '40000000-0000-4000-8000-00000000000' + id, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + id, admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben');
  const chatId = '60000000-0000-4000-8000-000000000001', task = '90000000-0000-4000-8000-000000000001';
  const names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const members = [anna, ben].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0 }));
  const head = { id: chatId, kind: 'group', name: 'Umzug Büro', icon: 'house', muted: false, members };
  const messages = [{ id: '70000000-0000-4000-8000-000000000001', seq: 1, sender: ben.id, text: 'Der Aufzug ist geklärt.', note: null, about: null, created: new Date(Date.now() - 600000).toISOString() }];
  const drive = { id: '80000000-0000-4000-8000-000000000001', kind: 'file', revision: 3, mode: 'reference', title: 'Grundriss aus Drive.pdf', supported: true, reason: '' };
  let refusing = false, desktop = false, held, releaseUpload;
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => {
    localStorage.setItem('lumen-language', 'de');
    localStorage.setItem('lumen-appearance', sessionStorage.getItem('test-theme') || 'graphite');
  });
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const send = json => route.fulfill({ json }), refuse = () => route.fulfill({ status: 500, json: { detail: 'Gerade nicht möglich.' } });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: desktop ? { ...anna, desktop_app: 'chat', capabilities: ['chat', 'tasks'] } : anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [{ ...head, unread: 0, last: messages.at(-1) }], names });
    if (path === '/api/chats/' + chatId) return send({ ...head, admin: false, messages, marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs });
    if (path === '/api/chats/' + chatId + '/lumen') {
      const body = request.postDataJSON();
      if (held) await held;
      if (refusing) return refuse();
      asked.push(body);
      // Answered at once, so the next question may follow.
      runs.push({ task: task.slice(0, -2) + String(asked.length).padStart(2, '0'), key: body.key, message: null, created: new Date().toISOString(), state: 'completed', question: body.prompt.slice(0, 40), attachments: body.attachments?.map(item => item.id === drive.id ? drive.title : uploaded.find(file => file.id === item.id).name), result: 'Antwort.' });
      return send({ task: runs.at(-1).task });
    }
    if (path === '/api/chats/' + chatId + '/messages') {
      const body = request.postDataJSON();
      posted.push(body);
      const file = uploaded.find(row => row.id === body.file);
      messages.push({ id: '70000000-0000-4000-8000-0000000001' + String(posted.length).padStart(2, '0'), seq: messages.length + 1, sender: anna.id, text: body.text, key: body.key, note: null, about: null, created: new Date().toISOString(),
        ...file && { file: { name: file.name, mime: 'text/plain', size: 1, read: true } } });
      return send({ seq: messages.length });
    }
    if (path.startsWith('/api/drive/uploads/')) {
      const [, , , , id, step] = path.split('/');
      if (method === 'POST' && !step) {
        const body = request.postDataJSON();
        uploaded.push({ id: '81000000-0000-4000-8000-0000000001' + String(uploaded.length).padStart(2, '0'), name: body.name, size: body.size });
        return send({ id: uploaded.at(-1).id, offset: 0, size: body.size });
      }
      const row = uploaded.find(file => file.id === id);
      if (method === 'PUT' && row.name === 'Abbruch.txt') {
        await new Promise(done => releaseUpload = done);
        return route.abort().catch(() => {});
      }
      if (method === 'PUT') return send({ id, offset: row.size, size: row.size });
      return send({ id, version: 1, name: row.name });
    }
    if (path === '/api/context/sources') return send({ items: url.searchParams.get('kind') === 'file' ? [drive] : [], next_offset: null });
    if (path === '/api/context/capability') return send({ ...drive, text: 'Ein Grundriss.' });
    if (path.endsWith('/read')) return send({});
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/acts', '/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions', '/api/calendar/overview'].includes(path)) return send([]);
    return send({});
  });
  const column = page.locator('#ch-side'), field = column.getByRole('textbox', { name: 'Nachricht an Lumen' });
  const clip = column.getByRole('button', { name: 'Kontext anhängen', exact: true });
  const count = () => clip.locator('small').textContent({ timeout: 100 }).catch(() => '0');
  const counts = async (n, message) => {
    for (let turn = 0; turn < 60; turn++) { if (await count() === String(n)) return; await page.waitForTimeout(100); }
    throw Error(message + ': ' + await count());
  };
  const send = () => column.getByRole('button', { name: 'An Lumen senden', exact: true });
  const openColumn = async () => { if (!await column.count()) await page.locator('button[aria-controls=ch-side]').first().click(); await field.waitFor(); };
  const open = async (query = '') => { await page.goto(origin + '/?' + query + 'app=chat&chat=' + chatId); await page.locator('.ch-head').waitFor(); };
  const give = (type, selector, files, text) => page.evaluate(([type, selector, files, text]) => {
    const data = new DataTransfer();
    for (const [name, body, mime] of files) data.items.add(new File([body], name, { type: mime }));
    for (const [mime, body] of text) data.setData(mime, body);
    // Firefox drops the data a made paste is built with, so the event carries it as its own property, in every browser.
    const event = type === 'paste' ? Object.defineProperty(new Event('paste', { bubbles: true, cancelable: true }), 'clipboardData', { value: data })
      : new DragEvent(type, { dataTransfer: data, bubbles: true, cancelable: true });
    document.querySelector(selector).dispatchEvent(event);
    return event.defaultPrevented;
  }, [type, selector, files, text]);

  await page.setViewportSize({ width: 1440, height: 900 });
  await open();
  await openColumn();
  // Choose, by the keyboard: the button has its name, Enter opens the picker, Escape shuts it.
  await clip.focus();
  await page.keyboard.press('Enter');
  const dialog = column.locator('dialog.context-dialog[open]');
  await dialog.waitFor();
  await page.keyboard.press('Escape');
  await dialog.waitFor({ state: 'detached' }).catch(() => {});
  assert(!await dialog.count() && await column.count(), 'Escape shuts the picker and leaves the column');
  await clip.click();
  await dialog.locator('input[type=file]').setInputFiles({ name: 'Angebot.txt', mimeType: 'text/plain', buffer: Buffer.from('Dach: 12000 Euro') });
  await counts(1, 'chosen');
  // Paste a picture into the field, drop a file onto the column (not only onto the field).
  assert(await give('paste', '#ch-side textarea', [['image.png', 'png', 'image/png']], []), 'a pasted picture is taken');
  await counts(2, 'pasted');
  assert(/^Bild \d{4}-\d\d-\d\d /.test(uploaded.at(-1).name), 'a pasted picture says when it came: ' + uploaded.at(-1).name);
  await give('dragover', '#ch-side .ch-sidehead', [['Skizze.txt', 'x', 'text/plain']], []);
  assert(await give('drop', '#ch-side .ch-sidehead', [['Skizze.txt', 'x', 'text/plain']], []), 'a dropped file does not open in the browser');
  await counts(3, 'dropped');
  // Words copied out of a document stay words, also where a picture of them lies beside them.
  assert(!await give('paste', '#ch-side textarea', [['image.png', 'png', 'image/png']], [['text/plain', 'Text'], ['text/html', '<p>Text</p>']]), 'copied words stay words');
  // What is in her Drive already, by the same picker. Enter in its search sends nothing.
  await field.fill('Was fehlt noch?');
  await clip.click();
  await dialog.getByRole('searchbox', { name: 'Quelle suchen' }).press('Enter');
  assert(!asked.length, 'Enter in the search sent the question');
  await dialog.getByRole('button', { name: drive.title, exact: true }).click();
  await dialog.getByRole('button', { name: 'Als Anhang hinzufügen', exact: true }).click();
  await counts(4, 'from the Drive');
  const long = 'Lange eingefügt. '.repeat(1500).trim();
  await field.fill(long);
  await screenshot('1440-graphite-column');
  // Shut and opened, then loaded anew: words and attachments are there.
  await page.locator('button[aria-controls=ch-side]').first().click();
  await openColumn();
  await counts(4, 'after shutting the column');
  await page.reload();
  await page.locator('.ch-head').waitFor();
  await openColumn();
  await counts(4, 'after a reload');
  assert(await field.inputValue() === long, 'the words after a reload');
  // Refused: both come back. Also with the column shut while the server thought.
  refusing = true;
  await send().click();
  await column.getByRole('alert').filter({ hasText: 'Gerade nicht möglich.' }).waitFor();
  await counts(4, 'after a refusal');
  assert(await field.inputValue() === long, 'the words after a refusal');
  let release;
  held = new Promise(done => release = done);
  await send().click();
  await page.locator('button[aria-controls=ch-side]').first().click();
  release(); held = undefined;
  await page.waitForTimeout(400);
  await openColumn();
  await column.getByRole('button', { name: 'Ändern' }).click();
  await counts(4, 'refused while the column was shut');
  assert(await field.inputValue() === long, 'the words refused while the column was shut');
  // Opened again before the answer is there: in the new column it stands above, and is taken back from there.
  held = new Promise(done => release = done);
  await send().click();
  await page.locator('button[aria-controls=ch-side]').first().click();
  await openColumn();
  assert(await field.inputValue() === '' && await count() === '0', 'the words left with the question');
  release(); held = undefined;
  await column.getByRole('button', { name: 'Ändern' }).click();
  await counts(4, 'refused after the column was opened again');
  await page.waitForFunction(length => document.querySelector('#ch-side textarea')?.value.length === length, long.length);
  // Taken: the sources go with the words, as references and nothing else.
  refusing = false;
  await send().click();
  await page.waitForFunction(() => document.querySelector('#ch-side textarea')?.value === '');
  assert(asked.length === 1 && asked[0].prompt.startsWith('Lange eingefügt.') && asked[0].prompt.length > 20000, 'the long text goes whole');
  assert(asked[0].attachments.length === 4 && asked[0].attachments.every(row => Object.keys(row).sort().join() === 'id,kind,mode,revision'), 'sources: ' + JSON.stringify(asked[0].attachments));
  await counts(0, 'after sending');
  const turn = column.locator('.ch-turn').filter({hasText: 'Lange eingefügt.'});
  await turn.getByText('Antwort.', {exact: true}).waitFor();
  for (const name of runs[0].attachments) assert((await turn.textContent()).includes(name), 'missing sent attachment ' + name);
  await screenshot('1440-graphite-sent');
  await page.reload();
  await openColumn();
  await turn.getByText('Antwort.', {exact: true}).waitFor();
  assert((await turn.textContent()).includes(drive.title), 'sent attachment after reload');
  // A question without attachments is sent as before, without the field.
  await field.fill('Und sonst?');
  await send().click();
  await page.waitForFunction(() => document.querySelector('#ch-side textarea')?.value === '');
  assert(asked.length === 2 && !('attachments' in asked[1]), 'no empty field: ' + JSON.stringify(asked[1]));

  // „Nur ich“ from the chat's input: the waiting file goes with the question, into no chat.
  await page.locator('button[aria-controls=ch-side]').first().click();
  const input = page.getByRole('textbox', { name: 'Nachricht', exact: true }), picker = page.locator('.ch-composer input[type=file]');
  await picker.setInputFiles({ name: 'Plan.txt', mimeType: 'text/plain', buffer: Buffer.from('plan') });
  await input.fill('@Lumen was steht drin?');
  const composer = await page.locator('.ch-composer').innerText();
  assert(!composer.includes('Der Anhang geht nicht mit.') && !composer.includes('Alle im Chat und ihr Lumen können das lesen.'), 'said under a file for her question: ' + composer);
  await screenshot('1440-graphite-nur-ich');
  refusing = true;
  const again = column.getByRole('button', { name: 'Erneut versuchen' }), kept = column.locator('.ch-turn', { hasText: 'Plan.txt' });
  await page.getByRole('button', { name: 'Senden', exact: true }).click();
  await kept.getByRole('alert').filter({ hasText: 'Gerade nicht möglich.' }).waitFor();
  assert(await input.inputValue() === '' && !await page.locator('.ch-waiting').count() && !posted.length, 'nothing goes back into the chat input');
  // Asked again and refused again, the file is in her Drive once; over a reload the question stays.
  await again.click();
  await kept.getByRole('alert').waitFor();
  await page.waitForTimeout(400);
  assert(uploaded.filter(row => row.name === 'Plan.txt').length === 1, 'put into the Drive twice');
  await page.reload();
  await page.locator('.ch-head').waitFor();
  await openColumn();
  await kept.getByRole('alert').waitFor();
  assert(!await page.locator('.ch-waiting').count(), 'the file stands in the chat input');
  refusing = false;
  await again.click();
  for (let turn = 0; turn < 40 && asked.length < 3; turn++) await page.waitForTimeout(100);
  assert(asked.length === 3 && asked[2].attachments?.length === 1 && asked[2].attachments[0].kind === 'file' && !posted.length, 'with the question: ' + JSON.stringify(asked[2]) + posted.length);
  await page.reload();
  await page.locator('.ch-head').waitFor();
  await page.waitForTimeout(300);
  assert(!await page.locator('.ch-waiting').count(), 'a file that left does not come back');

  // Everyone reads: the files first, then the words that ask about them.
  await page.getByRole('textbox', { name: 'Nachricht', exact: true }).fill('@Lumen vergleiche beide');
  await page.locator('.ch-composer input[type=file]').setInputFiles([{ name: 'A.txt', mimeType: 'text/plain', buffer: Buffer.from('a') }, { name: 'B.txt', mimeType: 'text/plain', buffer: Buffer.from('b') }]);
  await page.getByRole('button', { name: 'Nur ich', exact: true }).click();
  await page.getByRole('button', { name: 'Senden', exact: true }).click();
  for (let turn = 0; turn < 60 && posted.length < 3; turn++) await page.waitForTimeout(100);
  assert(posted.length === 3, 'three messages: ' + posted.length);
  assert(['A.txt', 'B.txt'].every(name => posted[2].lumen_files?.includes(name) && !posted[2].lumen.includes(name)), 'Only the server may add the names after checking who reads along');
  assert(posted[0].file && !posted[0].lumen && posted[0].read === true && posted[1].file && !posted[1].lumen
    && !posted[2].file && posted[2].text === '@Lumen vergleiche beide' && posted[2].lumen?.startsWith('@Lumen vergleiche beide'), 'files first: ' + JSON.stringify(posted));

  // The question follows the two uploads, even when she cancels one of them.
  await page.getByRole('textbox', { name: 'Nachricht', exact: true }).fill('@Lumen prüfe den Anhang');
  await page.locator('.ch-composer input[type=file]').setInputFiles(['Abbruch.txt', 'Gesendet.txt'].map(name =>
    ({ name, mimeType: 'text/plain', buffer: Buffer.from('data') })));
  await page.getByRole('button', { name: 'Senden', exact: true }).click();
  for (let turn = 0; turn < 60 && !releaseUpload; turn++) await page.waitForTimeout(100);
  assert(releaseUpload, 'first upload never started');
  await page.getByRole('article').filter({hasText: 'Abbruch.txt'}).getByRole('button', {name: 'Abbrechen'}).click();
  releaseUpload();
  for (let turn = 0; turn < 60 && posted.length < 5; turn++) await page.waitForTimeout(100);
  assert(posted.length === 5 && posted[3].file && posted[4].lumen_files?.includes('Gesendet.txt')
    && !posted[4].lumen_files.includes('Abbruch.txt') && !posted[4].lumen.includes('Abbruch.txt'), 'only sent files belong in the question: ' + posted.at(-1)?.lumen);

  // The picture of the column and the picker: both widths, a light and a dark theme.
  for (const [width, height] of [[1440, 900], [375, 780]]) for (const theme of ['graphite', 'atelier']) {
    await page.evaluate(theme => sessionStorage.setItem('test-theme', theme), theme);
    await page.setViewportSize({ width, height });
    await open();
    await openColumn();
    if (!await count().then(n => n !== '0')) await give('drop', '#ch-side .ch-sidehead', [['Angebot Dachsanierung Nordseite 2027.txt', 'x', 'text/plain']], []);
    await counts(1, 'for the picture');
    await field.fill('Was kostet das Dach?');
    const box = await clip.boundingBox();
    assert(box.width >= 44 && box.height >= 44, 'a finger-sized button: ' + JSON.stringify(box));
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), 'no overflow at ' + width);
    await screenshot(`${width}-${theme}-column`);
    await clip.click();
    await dialog.waitFor();
    await screenshot(`${width}-${theme}-picker`);
    await page.keyboard.press('Escape');
  }

  // The chat window of the desktop opens no file: its question attaches none, and a waiting file stays.
  await page.evaluate(() => { localStorage.clear(); sessionStorage.clear(); });
  await page.setViewportSize({ width: 1440, height: 900 });
  desktop = true;
  await open('presentation=desktop&');
  await openColumn();
  assert(!await clip.count(), 'no picker in the chat window of the desktop');
  await page.locator('.ch-composer input[type=file]').setInputFiles({ name: 'Plan.txt', mimeType: 'text/plain', buffer: Buffer.from('plan') });
  await page.getByRole('textbox', { name: 'Nachricht', exact: true }).fill('@Lumen was steht drin?');
  assert((await page.locator('.ch-composer').innerText()).includes('Der Anhang geht nicht mit.'), 'the desktop says so');
  const before = asked.length;
  await page.getByRole('button', { name: 'Senden', exact: true }).click();
  for (let turn = 0; turn < 40 && asked.length === before; turn++) await page.waitForTimeout(100);
  assert(!('attachments' in asked.at(-1)) && await page.locator('.ch-waiting', { hasText: 'Plan.txt' }).count() === 1, 'the file stays: ' + JSON.stringify(asked.at(-1)));
  assert(!errors.length, 'page errors: ' + errors.join(' | '));
  return 'passed';
}
