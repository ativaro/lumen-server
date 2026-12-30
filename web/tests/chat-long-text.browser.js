async (page, screenshot) => {
  // Words too long for one message (chat-long-text): pasted or taken over from Lumen they wait below the input as a text
  // file, and the page says so; where nothing can be attached (a change, a guest) they are not put in, and the page says
  // that. Nothing is cut without a word. Lumen's column takes any length: a question to Lumen has none of its own, only a
  // message has. Also: „@Lumen“ for her alone takes no attachment
  // along, and that is said. The input stands as soon as the list has the chat: what is dragged or pasted in before the chat
  // itself is there (a phone with a poor connection) is attached too, and goes with a chat that turns out to be gone.
  // Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  const check = (value, message) => { if (!value) throw Error(message); };
  const anna = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic' };
  const ben = { id: '40000000-0000-4000-8000-000000000002', name: 'Ben' };
  const names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const room = '60000000-0000-4000-8000-000000000001', task = '80000000-0000-4000-8000-000000000001', again = '80000000-0000-4000-8000-000000000002';
  const members = [anna, ben].map(row => ({ id: row.id, since: 0, read: 1, delivered: 1 }));
  const head = { id: room, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, members };
  const own = { id: '70000000-0000-4000-8000-000000000001', seq: 1, sender: anna.id, text: 'Der Plan steht.', note: null, about: null, created: new Date().toISOString() };
  const long = 'Protokollzeile mit Zahlen 4711.\n'.repeat(300);
  const posted = [], sizes = {}, files = [], questions = [];
  // Two chats whose answer is held back until `answer()`; `gone` then says that there is no such chat.
  const slow = '60000000-0000-4000-8000-000000000003', gone = '60000000-0000-4000-8000-000000000004';
  const row = id => ({ ...head, id, unread: 0, last: own });
  let listed = [row(room)], answer, held;
  let away = false;
  const earlyPosts = [];
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write'], { origin });
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  await page.route('**/api/**', route => {
    const request = route.request(), path = new URL(request.url()).pathname.slice(4), method = request.method(), send = json => route.fulfill({ json });
    if (path === '/me') return send({ user: anna, can_create: true });
    if (path === '/chats') return send({ chats: listed, names });
    if (path === '/chats/' + slow + '/messages') { earlyPosts.push(request.postDataJSON()); return route.abort('internetdisconnected'); }
    if (path === '/chats/' + slow) return held.then(() => send({ ...head, id: slow, admin: false, messages: [own], reactions: [], links: [], names, pins: [], older: false, more: false, runs: [] }).catch(() => {}));
    if (path === '/chats/' + gone) return held.then(() => route.fulfill({ status: 404, json: { detail: 'Diesen Chat gibt es nicht.' } }));
    if (path === '/chats/' + room) return send({ ...head, admin: false, messages: [own], reactions: [], links: [], names, pins: [], older: false, more: false,
      runs: [{ task, key: 'k', message: null, created: own.created, state: 'completed', question: 'Schreib das aus.', result: long },
        // Its steps are done: nothing to take over, so the one „Übernehmen“ stays the long answer's.
        { task: '90000000-0000-4000-8000-00000000000d', key: 'm', message: null, created: own.created, state: 'completed', question: 'Trag es ein.', result: 'Erledigt, so wie du es erlaubt hast.', done: true },
        { task: again, key: 'l', message: null, created: own.created, state: 'failed', question: 'Und das?', revision: 1 }] });
    if (path === `/tasks/${again}/rerun`) return route.fulfill({ status: 409, json: { detail: 'Gerade nicht möglich.' } });
    if (path === `/chats/${room}/messages` && method === 'POST') { posted.push(request.postDataJSON()); return send({ seq: 1 + posted.length }); }
    if (path === `/chats/${room}/lumen` && method === 'POST') { questions.push(request.postDataJSON()); return send({ task }); }
    const upload = path.match(/^\/drive\/uploads\/([^/]+)(\/finish)?$/);
    if (upload) {
      if (upload[2]) return send({ id: upload[1], version: 1, name: files.at(-1).name });
      if (method === 'PUT') return send({ id: upload[1], offset: sizes[upload[1]], size: sizes[upload[1]] });
      const body = request.postDataJSON();
      files.push(body); sizes[upload[1]] = body.size;
      return send({ id: upload[1], offset: 0, size: body.size });
    }
    if (path === '/guest/chat') return away ? route.abort('failed') : send({ name: 'Gartenhaus', by: 'Anna', you: 'Carla', meeting: false, script: false, messages: [] });
    if (path === '/meetings') return send({ on: false, meetings: [] });
    if (path === '/status') return send({ ready: true });
    if (path === '/health') return send({ worker: true });
    if (path === '/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path.endsWith('/events/stream')) return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/code-library', '/conversations', '/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/acts', '/tasks', '/services', '/services/mcp', '/documents', '/managed-devices', '/desktop-actions'].includes(path)) return send([]);
    return send({});
  });
  const main = page.locator('#main-content'), field = main.getByRole('textbox', { name: 'Nachricht', exact: true });
  const waiting = main.locator('.ch-waiting'), said = main.getByText('Der Text ist zu lang für eine Nachricht. Er hängt als Textdatei an.');
  const column = page.getByRole('complementary', { name: 'Lumen' });
  const paste = async (target, words) => {
    await page.evaluate(words => navigator.clipboard.writeText(words), words);
    await target.focus();
    await page.keyboard.press('Control+V');
  };
  const drop = () => waiting.getByRole('button', { name: 'Anhang entfernen' }).click().then(() => waiting.waitFor({ state: 'detached' }));

  // Before the chat itself is there.
  const stage = main.locator('.ch-stage');
  const keptFor = id => page.evaluate(id => new Promise((ok, no) => {
    const open = indexedDB.open('lumen-chat-picked');
    open.onerror = () => no(open.error);
    open.onsuccess = () => {
      const ask = open.result.transaction('picked').objectStore('picked').getAllKeys();
      ask.onsuccess = () => { open.result.close(); ok(ask.result.some(key => key.endsWith('/' + id))); };
    };
  }), id);
  const early = async id => {
    listed = [row(id)]; held = new Promise(ok => { answer = ok; });
    await page.goto(origin + '/?app=chat&chat=' + id);
    await field.fill('Das Protokoll: ');
    check(await main.getByRole('button', { name: /^Anhängen/ }).isDisabled(), 'The chat is there already');
    await field.evaluate((element, words) => {
      const dragged = new DataTransfer(), copied = new DataTransfer();
      dragged.setData('text/plain', words);
      element.dispatchEvent(new DragEvent('drop', { dataTransfer: dragged, bubbles: true, cancelable: true }));
      copied.items.add(new File(['Hecke schneiden'], 'Hecke.txt', { type: 'text/plain' }));
      element.dispatchEvent(Object.defineProperty(new Event('paste', { bubbles: true, cancelable: true }), 'clipboardData', { value: copied }));
    }, long);
    for (let turn = 0; turn < 100 && await waiting.count() < 2; turn++) await page.waitForTimeout(50);
    check(await waiting.count() === 2 && await said.count() === 1, 'Dragged and pasted in before the chat is there: ' + await waiting.count() + ' wait');
    for (let turn = 0; turn < 100 && !await keptFor(id); turn++) await page.waitForTimeout(50);
    check(await keptFor(id), 'Not kept on the device');
    // The place for a file shows that it takes one.
    await stage.evaluate(element => {
      const data = new DataTransfer();
      data.items.add(new File(['x'], 'x.txt'));
      element.dispatchEvent(new DragEvent('dragover', { dataTransfer: data, bubbles: true, cancelable: true }));
    });
    await main.locator('.ch-stage.drop').waitFor({ timeout: 5000 });
  };
  await page.setViewportSize({ width: 390, height: 844 });
  listed = [{ ...row(slow), guests: true }]; held = new Promise(ok => { answer = ok; });
  await page.goto(origin + '/?app=chat&chat=' + slow);
  await field.fill('Vor dem Verlauf');
  await main.locator('.ch-loading').waitFor({ state: 'detached' });
  await field.press('Enter');
  const stream = main.locator('.ch-stream');
  await stream.locator('.ch-held').waitFor({ timeout: 5000 });
  await stream.getByRole('button', { name: 'Ändern' }).click();
  await field.fill('Neue Worte');
  await main.getByRole('button', { name: 'Speichern' }).click();
  await stream.getByText('Neue Worte').waitFor();
  await stream.getByRole('button', { name: 'Verwerfen' }).click();
  await field.evaluate(element => {
    Object.defineProperty(navigator, 'onLine', { value: false, configurable: true });
    window.dispatchEvent(new Event('offline'));
    const copied = new DataTransfer();
    copied.items.add(new File(['Hecke'], 'Hecke.txt', { type: 'text/plain' }));
    element.dispatchEvent(Object.defineProperty(new Event('paste', { bubbles: true, cancelable: true }), 'clipboardData', { value: copied }));
  });
  await main.getByText(/Gäste sehen angehängte Dateien/).waitFor();
  await stream.getByText('Du kannst schon schreiben. Der Verlauf kommt, sobald du wieder Netz hast.').waitFor();
  await field.fill('Mit Anhang');
  await main.locator('.ch-send').click();
  await stream.getByText('Mit Anhang').waitFor();
  await stream.getByText('Hecke.txt').waitFor();
  await stream.getByRole('button', { name: 'Verwerfen' }).click();
  check(!await stream.locator('article').count(), 'still in the outbox');
  check(earlyPosts[0]?.text === 'Vor dem Verlauf', 'Enter did not send');
  const releaseOld = answer;
  await early(slow);
  releaseOld();
  answer();
  await main.locator('.ch-stream').getByText('Der Plan steht.').waitFor({ timeout: 5000 });
  check(await waiting.count() === 2 && (await waiting.allInnerTexts()).join(' ').includes('Hecke.txt') && await said.count() === 1
    && await field.inputValue() === 'Das Protokoll: ', 'After the chat came: ' + await waiting.allInnerTexts());
  await screenshot?.('frueh');
  await early(gone);
  listed = [];
  answer();
  await main.getByText('Du gehörst nicht mehr zu „Gartenhaus“.').waitFor({ timeout: 5000 });
  check(!await field.count() && !await waiting.count(), 'The gone chat stays on the screen');
  for (let turn = 0; turn < 100 && await keptFor(gone); turn++) await page.waitForTimeout(50);
  check(!await keptFor(gone), 'Its files stay on the device');
  listed = [row(room)];

  for (const [width, height, name] of [[1440, 900, 'breit'], [390, 844, 'schmal']]) {
    await page.setViewportSize({ width, height });
    await page.goto(origin + '/?app=chat&chat=' + room);
    await main.locator('.ch-stream').getByText('Der Plan steht.').waitFor();

    // Short words go into the input as ever.
    await field.fill('Hier: ');
    await paste(field, 'kurz');
    check(await field.inputValue() === 'Hier: kurz' && !await waiting.count(), name + ': a short paste');

    // Long ones become a file; what she wrote stays.
    await field.fill('Das Protokoll: ');
    await paste(field, long);
    await said.waitFor({ timeout: 5000 });
    check(await field.inputValue() === 'Das Protokoll: ', name + ': the input after a long paste: ' + (await field.inputValue()).length);
    check(/Text \d{4}-\d\d-\d\d \d\d\.\d\d\.\d\d\.txt/.test(await waiting.innerText()), name + ': the file waits: ' + await waiting.innerText());
    check(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), name + ': sideways');
    await screenshot?.(name + '-datei');

    // „@Lumen“ for her alone takes the file with her question: nobody in the chat is said to read it then.
    await field.fill('@Lumen fass das zusammen');
    const composer = main.locator('.ch-composer'), readers = composer.getByText('Alle im Chat und ihr Lumen können das lesen.', { exact: false });
    await composer.getByText('Nur du siehst die Frage und die Antwort.').waitFor({ timeout: 5000 });
    check(!await readers.count() && !await composer.getByText('Der Anhang geht nicht mit.', { exact: false }).count(), name + ': said under a file for her own question');
    await main.getByRole('button', { name: 'Nur ich' }).click();
    await readers.waitFor({ timeout: 5000 });
    await main.getByRole('button', { name: 'Nur ich' }).click();

    // Dropped onto the input: the same as pasted.
    await field.fill('Das Protokoll: ');
    await field.evaluate((element, words) => {
      const data = new DataTransfer();
      data.setData('text/plain', words);
      element.dispatchEvent(new DragEvent('drop', { dataTransfer: data, bubbles: true, cancelable: true }));
    }, long);
    for (let turn = 0; turn < 100 && await waiting.count() < 2; turn++) await page.waitForTimeout(50);
    check(await waiting.count() === 2 && await field.inputValue() === 'Das Protokoll: ', name + ': a long drop');
    await waiting.getByRole('button', { name: /entfernen/ }).last().click();

    // Sent: the words, and the whole text as its file.
    await field.fill('Das Protokoll: ');
    posted.length = 0; files.length = 0;
    await main.getByRole('button', { name: 'Senden', exact: true }).click();
    for (let turn = 0; turn < 100 && !posted.length; turn++) await page.waitForTimeout(50);
    check(posted[0]?.text.trim() === 'Das Protokoll:' && !!posted[0].file && files[0].size === long.length, name + ': sent: ' + JSON.stringify([posted[0]?.text, files[0]?.size]));
    check(!await said.count(), name + ': the sentence stays without its file');

    // „Übernehmen“ of a long answer: the same.
    await field.fill('Dazu:');
    await main.getByRole('button', { name: 'Lumen öffnen' }).click();
    await column.getByRole('button', { name: 'Übernehmen' }).click();
    await said.waitFor({ timeout: 5000 });
    check(await field.inputValue() === 'Dazu:', name + ': taken over: ' + (await field.inputValue()).length);
    await drop();

    // Lumen's column takes it whole: a question has no length of its own.
    if (!await column.count()) await main.getByRole('button', { name: 'Lumen öffnen' }).click();
    // A refused „Erneut versuchen“ is said in the column too.
    await column.getByRole('button', { name: 'Erneut versuchen' }).click();
    await column.getByRole('alert').filter({ hasText: 'Gerade nicht möglich.' }).waitFor({ timeout: 5000 });
    const ask = column.getByRole('textbox', { name: 'Nachricht an Lumen' });
    await ask.fill('Was heisst ');
    await paste(ask, long);
    await paste(ask, long.repeat(60));
    const whole = (await ask.inputValue()).length;
    check(whole === 'Was heisst '.length + 61 * long.length && !await column.getByRole('alert').filter({ hasText: 'zu lang' }).count(), name + ': a long paste into the column: ' + whole);
    // What stands there goes, with what the page writes under it.
    questions.length = 0;
    await column.getByRole('button', { name: 'An Lumen senden' }).click();
    for (let turn = 0; turn < 100 && !questions.length; turn++) await page.waitForTimeout(50);
    check(questions[0]?.prompt.length > whole && questions[0].prompt.includes('(Gefragt im Chat „Gartenhaus“'), name + ': the full question: ' + questions[0]?.prompt.length);
    await screenshot?.(name + '-spalte');
    await column.getByRole('button', { name: 'Nebenansicht schließen' }).click();

    // A change of a sent message takes no file either.
    await field.fill('');
    await main.locator('.ch-stream').getByText('Der Plan steht.').hover();
    await main.locator('.ch-message .ch-more').first().click();
    await main.getByRole('button', { name: 'Ändern', exact: true }).click();
    await paste(field, long);
    await main.getByRole('alert').filter({ hasText: 'zu lang' }).waitFor({ timeout: 5000 });
    check(await field.inputValue() === 'Der Plan steht.' && !await waiting.count(), name + ': cut into the change: ' + (await field.inputValue()).length);
    await main.getByRole('button', { name: 'Ändern abbrechen' }).click();
  }

  // A guest cannot attach: told, not cut.
  await page.goto(origin + '/gast#a.b.c');
  const guest = page.getByRole('textbox', { name: 'Nachricht', exact: true });
  // Once the connection is back the guest is not told for ever that there is none.
  await guest.waitFor();
  away = true;
  const lost = page.getByRole('alert').filter({ hasText: 'Keine Verbindung' });
  await lost.waitFor({ timeout: 9000 });
  away = false;
  await lost.waitFor({ state: 'detached', timeout: 9000 });
  await guest.fill('Hallo ');
  await paste(guest, long);
  await page.getByRole('alert').filter({ hasText: 'zu lang' }).waitFor({ timeout: 5000 });
  check(await guest.inputValue() === 'Hallo ', 'Cut into the guest\'s input: ' + (await guest.inputValue()).length);
  await screenshot?.('gast');
}
