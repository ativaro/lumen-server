async (page, screenshot) => {
  // A question to Lumen for herself alone stays on the device until the server has it. Refused or cut off, nothing of it
  // goes back into the input everyone reads from: words and files stay together in Lumen's column, over a reload and a
  // change of chat. Each scenario starts with an empty device; all that fail are named. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [];
  const person = (id, name) => ({ id: '40000000-0000-4000-8000-00000000000' + id, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + id, admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben');
  const names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const members = [anna, ben].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0 }));
  const head = { id: '60000000-0000-4000-8000-000000000001', kind: 'group', name: 'Umzug Büro', icon: 'house', muted: false, members };
  const garden = { ...head, id: '60000000-0000-4000-8000-000000000002', name: 'Garten' };
  let asked, posted, uploaded, runs, holds, fail, letGo;
  // Larger than one part of an upload: its second part can be held while the bar stands.
  const part = 4 * 1024 ** 2;
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => {
    localStorage.setItem('lumen-language', sessionStorage.getItem('test-language') || 'de');
    localStorage.setItem('lumen-appearance', sessionStorage.getItem('test-theme') || 'graphite');
  });
  await page.route(origin + '/__blank', route => route.fulfill({ contentType: 'text/html', body: '<link rel="icon" href="data:,">' }));
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    // A request of a page that was loaded anew meanwhile has nobody to answer.
    const send = json => route.fulfill({ json }).catch(() => {});
    const refuse = () => route.fulfill({ status: 500, json: { detail: 'Gerade nicht möglich.' } }).catch(() => {});
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [head, garden].map(chat => ({ ...chat, unread: 0, last: null })), names });
    for (const chat of [head, garden]) {
      if (path === '/api/chats/' + chat.id) await holds.history;
      if (path === '/api/chats/' + chat.id) return send({ ...chat, admin: false, messages: [], marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: chat === head ? runs : [] });
      if (path === '/api/chats/' + chat.id + '/messages' && method === 'POST') {
        if (fail.post) {
          posted.push(request.postDataJSON());
          if (posted.length === 1) return route.fulfill({ status: 200, body: 'not JSON' });
          return refuse();
        }
        posted.push(request.postDataJSON()); return send({ seq: posted.length });
      }
    }
    if (path === '/api/chats/' + head.id + '/lumen') {
      const body = request.postDataJSON();
      await holds.ask;
      if (fail.ask === 'invalid') return route.fulfill({ status: 200, body: 'not JSON' });
      if (fail.ask === 'away') return route.abort('internetdisconnected');
      if (fail.ask) return refuse();
      asked.push(body);
      runs.push({ task: '90000000-0000-4000-8000-0000000000' + String(asked.length).padStart(2, '0'), key: body.key, message: null, created: new Date().toISOString(), state: 'completed', question: body.prompt, result: 'Antwort.' });
      return send({ task: runs.at(-1).task });
    }
    if (path.startsWith('/api/drive/uploads/')) {
      const [, , , , id, step] = path.split('/');
      if (method === 'POST' && !step) {
        const body = request.postDataJSON();
        uploaded.push({ id: '81000000-0000-4000-8000-0000000001' + String(uploaded.length).padStart(2, '0'), name: body.name, size: body.size });
        const row = uploaded.at(-1);
        await holds.upload;
        if (fail.upload === 'away') return route.abort('connectionrefused').catch(() => {});
        if (fail.upload) return refuse();
        return send({ id: row.id, offset: 0, size: row.size });
      }
      const row = uploaded.find(file => file.id === id);
      if (method === 'DELETE') { letGo.push(row.name); await holds.gone; return send({ cancelled: true, completed: false }); }
      if (method === 'PUT') {
        const offset = Number(url.searchParams.get('offset'));
        if (offset > 0) await holds.part;
        return send({ id, offset: Math.min(offset + part, row.size), size: row.size });
      }
      return send({ id, version: 1, name: row.name });
    }
    if (path === '/api/context/sources') return send({ items: [], next_offset: null });
    if (path.endsWith('/read')) return send({});
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' }).catch(() => {});
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/acts', '/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions', '/api/calendar/overview'].includes(path)) return send([]);
    return send({});
  });
  const main = page.locator('#main-content'), column = page.locator('#ch-side');
  const input = main.getByRole('textbox', { name: 'Nachricht', exact: true }), field = column.getByRole('textbox', { name: 'Nachricht an Lumen' });
  const waiting = main.locator('.ch-waiting'), picker = page.locator('.ch-composer input[type=file]');
  const sendIt = () => page.getByRole('button', { name: 'Senden', exact: true }).click();
  const until = async (test, message, ms = 9000) => { const end = Date.now() + ms; while (Date.now() < end) { if (await test()) return; await page.waitForTimeout(50); } throw Error(message); };
  const file = name => ({ name, mimeType: 'text/plain', buffer: Buffer.from(name) });
  const hold = what => { let release; holds[what] = new Promise(done => release = done); return () => { holds[what] = undefined; release(); }; };
  const openColumn = async () => { if (!await column.count()) await page.locator('button[aria-controls=ch-side]').first().click(); await field.waitFor(); };
  const shutColumn = async () => { if (await column.count()) await column.getByRole('button', { name: 'Nebenansicht schließen' }).click(); };
  /** What stands in the column about questions the server does not have. */
  const columnSays = async (...words) => { const text = await column.innerText(); return words.every(word => text.includes(word)); };
  const fresh = async beforeHistory => {
    asked = []; posted = []; uploaded = []; runs = []; holds = {}; fail = {}; letGo = [];
    await page.goto(origin + '/__blank');
    await page.evaluate(async () => {
      localStorage.clear(); sessionStorage.clear();
      for (const { name } of await indexedDB.databases()) await new Promise(done => { const gone = indexedDB.deleteDatabase(name); gone.onsuccess = gone.onerror = gone.onblocked = done; });
    });
    const release = beforeHistory && hold('history');
    await page.goto(origin + '/?app=chat&chat=' + head.id);
    await input.waitFor();
    if (release) { await main.locator('.ch-loading').waitFor({ state: 'detached' }); return release; }
    await page.waitForFunction(() => !document.querySelector('.ch-composer button[aria-label="Sprachnachricht aufnehmen"]')?.disabled);
  };
  const failures = [];
  const scenario = async (name, run) => {
    try { await fresh(); await run(); }
    catch (error) { failures.push(name + ': ' + String(error.message).split('\n')[0]); await screenshot?.('rot-' + name); }
  };
  await page.setViewportSize({ width: 1440, height: 900 });

  const showHistory = await fresh(true);
  fail.ask = 'away';
  await input.fill('@Lumen nur für mich');
  await input.press('Enter');
  await column.getByText(/Wartet auf die Verbindung/).waitFor({ timeout: 5000 });
  assert(await columnSays('nur für mich') && !posted.length && !await main.locator('.ch-stream').getByText(/nur für mich/).count(), 'private question outside the column');
  showHistory();
  await scenario('continue-before-history', async () => {
    const show = await fresh(true);
    await input.fill('@Lumen und zurück?');
    await sendIt();
    await until(() => asked.length, 'private question did not leave');
    show();
    assert(asked[0].continue_latest === true && !asked[0].after, 'previous conversation lost');
  });

  for (const privateQuestion of [true, false]) await scenario('invalid-reply-' + privateQuestion, async () => {
    if (privateQuestion) fail.ask = 'invalid';
    else fail.post = true;
    const text = privateQuestion ? '@Lumen bleibt privat' : 'Bleibt im Ausgang';
    await input.fill(text);
    await sendIt();
    await page.waitForTimeout(500);
    const count = await page.evaluate(async id => (await import('/src/chat.tsx')).unsentCount(id), anna.id);
    assert(count === 1 && posted.length === Number(!privateQuestion), 'lost entry or immediate retry');
    assert((await (privateQuestion ? column : main.locator('.ch-stream')).innerText()).includes(text), 'words lost');
  });

  await scenario('new-words-while-uploading', async () => {
    await picker.setInputFiles(file('Gehalt.txt'));
    await input.fill('@Lumen prüfe meine Abrechnung');
    const release = hold('upload'); fail.upload = true;
    await sendIt();
    await input.fill('Bis gleich, ich komme etwas später');
    release();
    await page.getByRole('alert').filter({ hasText: 'Gerade nicht möglich.' }).first().waitFor();
    assert(!await waiting.count(), 'the private file came back beside the new words');
    assert(await input.inputValue() === 'Bis gleich, ich komme etwas später', 'the new words: ' + await input.inputValue());
    assert(await columnSays('prüfe meine Abrechnung', 'Gehalt.txt', 'Nicht gefragt'), 'the question is not kept in the column: ' + await column.innerText());
    await screenshot?.('1440-graphite-unasked');
    await sendIt();
    await until(() => posted.length === 1, 'the next message');
    assert(!posted[0].file && !posted[0].lumen && !asked.length, 'the next message carries something private: ' + JSON.stringify(posted[0]));
    fail.upload = false;
    await column.getByRole('button', { name: 'Erneut versuchen' }).click();
    await until(() => asked.length === 1, 'asked again');
    assert(asked[0].attachments?.length === 1 && asked[0].attachments[0].kind === 'file', 'with its file: ' + JSON.stringify(asked[0]));
    await until(async () => !await columnSays('Nicht gefragt'), 'still said to be not asked');
    assert(posted.length === 1, 'the question became a message');
  });

  await scenario('reload-while-uploading', async () => {
    await picker.setInputFiles(file('Gehalt.txt'));
    await input.fill('@Lumen was steht drin?');
    const release = hold('upload');
    await sendIt();
    await until(() => uploaded.length === 1, 'the upload');
    // What the device keeps of it holds nothing in the fields of a message: no page, also one from before, sends it to the chat.
    const kept = await page.evaluate(() => new Promise((done, no) => {
      const opening = indexedDB.open('lumen-chat-unsent', 1);
      opening.onupgradeneeded = () => opening.result.createObjectStore('unsent', { keyPath: 'entry.key' });
      opening.onerror = () => no(opening.error);
      opening.onsuccess = () => {
        const get = opening.result.transaction('unsent').objectStore('unsent').getAll();
        get.onsuccess = () => { done(get.result.map(({ entry }) => ({ text: entry.text, attached: entry.attached, links: entry.links, ask: entry.ask ?? null }))); opening.result.close(); };
      };
    }));
    assert(kept.length === 1 && kept[0].text === '' && !kept[0].attached && !kept[0].links.length && kept[0].ask === null, 'kept on the device: ' + JSON.stringify(kept));
    await page.reload();
    await input.waitFor();
    release();
    await until(() => asked.length === 1, 'the question is lost after a reload');
    assert(asked[0].prompt.startsWith('@Lumen was steht drin?') && asked[0].attachments?.length === 1, 'whole: ' + JSON.stringify(asked[0]));
    await page.waitForTimeout(300);
    assert(await input.inputValue() === '' && !await waiting.count() && !posted.length, 'the file stands in the chat input or left as a message');
  });

  await scenario('chat-changed-while-uploading', async () => {
    await picker.setInputFiles(file('Gehalt.txt'));
    await input.fill('@Lumen prüfe das');
    const release = hold('upload'); fail.upload = true;
    await sendIt();
    await shutColumn();
    await page.locator('.ch-list').getByRole('button', { name: /Garten/ }).first().click();
    await page.locator('.ch-head', { hasText: 'Garten' }).waitFor();
    release();
    const row = page.locator('.ch-list').getByRole('button', { name: /Umzug Büro/ }).first();
    await until(async () => (await row.innerText()).includes('Nicht gefragt'), 'the list says nothing of the question that was not asked');
    await row.click();
    await page.locator('.ch-head', { hasText: 'Umzug Büro' }).waitFor();
    await page.waitForTimeout(300);
    assert(await input.inputValue() === '' && !await waiting.count(), 'back in the chat input: ' + await input.inputValue());
    await page.getByRole('button', { name: 'Lumen öffnen, etwas wartet auf dich' }).first().click();
    assert(await columnSays('prüfe das', 'Gehalt.txt', 'Nicht gefragt'), 'the column of its chat: ' + await column.innerText());
  });

  await scenario('another-app-while-uploading', async () => {
    await picker.setInputFiles(file('Gehalt.txt'));
    await input.fill('@Lumen wie ist der Stand?');
    const release = hold('upload'); fail.upload = true;
    await sendIt();
    await until(() => uploaded.length === 1, 'the upload');
    // Another app of Lumen in the same page: nothing of the chat page is there while the upload fails.
    await page.evaluate(() => { window.stays = true; });
    const app = name => page.getByRole('button', { name, exact: true }).or(page.getByRole('link', { name, exact: true })).first();
    await app('Gespräche').click();
    await until(async () => !await page.locator('.ch-composer').count(), 'still in the chat');
    release();
    await page.waitForTimeout(300);
    await app('Chat & Meet').click();
    const row = page.locator('.ch-list').getByRole('button', { name: /Umzug Büro/ }).first();
    await row.waitFor();
    assert(await page.evaluate(() => window.stays === true), 'the page was loaded anew');
    await until(async () => (await row.innerText()).includes('Nicht gefragt'), 'the list says nothing of the question that was not asked');
    if (!await input.count()) await row.click();
    await input.waitFor();
    await page.waitForTimeout(300);
    assert(await input.inputValue() === '' && !await waiting.count(), 'back in the chat input: ' + await input.inputValue());
    await openColumn();
    assert(await columnSays('wie ist der Stand?', 'Gehalt.txt', 'Nicht gefragt'), 'the column of its chat: ' + await column.innerText());
    assert(!asked.length && !posted.length, 'something went out: ' + JSON.stringify([asked, posted]));
  });

  await scenario('connection-gone-while-uploading', async () => {
    await picker.setInputFiles(file('Gehalt.txt'));
    await input.fill('@Lumen prüfe das');
    fail.upload = 'away';
    await sendIt();
    await until(() => columnSays('Wartet auf die Verbindung', 'Gehalt.txt'), 'it does not say that it waits');
    assert(await input.inputValue() === '' && !await waiting.count(), 'back in the chat input');
    fail.upload = false;
    await until(() => asked.length === 1, 'it does not go by itself', 12000);
    assert(!posted.length && asked[0].attachments?.length === 1, 'whole: ' + JSON.stringify(asked[0]));
  });

  await scenario('column-refused-under-a-new-question', async () => {
    await openColumn();
    const clip = column.getByRole('button', { name: 'Kontext anhängen', exact: true });
    const count = () => clip.locator('small').textContent({ timeout: 100 }).catch(() => '0');
    await clip.click();
    await column.locator('dialog.context-dialog input[type=file]').setInputFiles(file('Angebot.txt'));
    await until(async () => await count() === '1', 'attached');
    await field.fill('Frage eins zum Angebot');
    const release = hold('ask'); fail.ask = true;
    const sendThem = column.getByRole('button', { name: 'An Lumen senden', exact: true });
    await sendThem.click();
    await field.fill('Frage zwei, etwas ganz anderes');
    release();
    await column.getByRole('alert').filter({ hasText: 'Gerade nicht möglich.' }).first().waitFor();
    await page.waitForTimeout(200);
    assert(await count() === '0', 'the old attachment hangs on the new question');
    assert(await field.inputValue() === 'Frage zwei, etwas ganz anderes', 'the new words: ' + await field.inputValue());
    assert(await columnSays('Frage eins zum Angebot', 'Angebot.txt', 'Nicht gefragt'), 'question one is gone: ' + await column.innerText());
    assert(!await column.getByRole('button', { name: 'Ändern' }).count(), 'written over what stands in the field');
    fail.ask = false;
    await sendThem.click();
    await until(() => asked.length === 1, 'question two');
    assert(asked[0].prompt.startsWith('Frage zwei') && !('attachments' in asked[0]), 'two: ' + JSON.stringify(asked[0]));
    await column.getByRole('button', { name: 'Ändern' }).click();
    assert(await field.inputValue() === 'Frage eins zum Angebot' && await count() === '1', 'taken back to change it');
    assert(!await columnSays('Nicht gefragt'), 'and it stands there no longer');
  });

  await scenario('more-files-than-a-question-takes', async () => {
    await picker.setInputFiles(Array.from({ length: 21 }, (_, at) => file(`Foto ${at + 1}.txt`)));
    await input.fill('@Lumen sortiere die Fotos');
    await sendIt();
    await page.waitForTimeout(800);
    assert(!uploaded.length && !asked.length, `${uploaded.length} files went into her Drive`);
    await page.getByRole('alert').filter({ hasText: 'Zu viele Anhänge. Bitte zuerst einen Anhang entfernen.' }).first().waitFor({ timeout: 2000 });
    assert(await waiting.count() === 21 && await input.inputValue() === '@Lumen sortiere die Fotos', 'files and words stay');
  });

  await scenario('the-line-says-the-file-goes-along', async () => {
    await picker.setInputFiles(file('Pflanze.txt'));
    await input.fill('@Lumen wie heißt diese Pflanze?');
    const composer = await page.locator('.ch-composer').innerText();
    assert(composer.includes('Der Anhang geht mit zu Lumen und liegt in deinem Drive.'), 'nothing says that the file goes along: ' + composer);
    await screenshot?.('1440-graphite-goes-along');
    await page.setViewportSize({ width: 375, height: 780 });
    await screenshot?.('375-graphite-goes-along');
    await page.setViewportSize({ width: 1440, height: 900 });
  });

  // While a file of the question is on its way it says how far it is, and it can be called off: that file goes, her words
  // and the other attachments stay together in the column, and nothing is asked. German and English, PC and phone.
  const big = name => ({ name, mimeType: 'application/octet-stream', buffer: Buffer.alloc(6 * 1024 ** 2, 7) });
  for (const [language, look, width, words] of [
    ['de', 'graphite', 1440, { bar: 'Hochladen', off: 'Abbrechen', not: 'Nicht gefragt. Abgebrochen.', again: 'Erneut versuchen', works: 'Lumen arbeitet', send: 'Senden', input: 'Nachricht', change: 'Ändern' }],
    ['en', 'atelier', 390, { bar: 'Upload', off: 'Cancel', not: 'Not asked. Cancelled.', again: 'Try again', works: 'Lumen is working', send: 'Send', input: 'Message', change: 'Change' }]]) {
    const tag = language + ' ' + width;
    const look_ = async () => {
      await page.evaluate(([language, look]) => { sessionStorage.setItem('test-theme', look); sessionStorage.setItem('test-language', language); }, [language, look]);
      await page.setViewportSize({ width, height: width < 700 ? 780 : 900 });
      await page.reload();
      await page.getByRole('textbox', { name: words.input, exact: true }).waitFor();
      await page.waitForTimeout(300);
    };
    const box = () => page.getByRole('textbox', { name: words.input, exact: true });
    const send = () => page.getByRole('button', { name: words.send, exact: true }).click();
    const bar = () => column.getByRole('progressbar', { name: words.bar, exact: true });
    const off = () => column.getByRole('button', { name: words.off, exact: true });

    await scenario('called-off-second-of-two ' + tag, async () => {
      await look_();
      await picker.setInputFiles([file('Erstes.txt'), big('Zweites.bin')]);
      await box().fill('@Lumen vergleiche beide');
      const release = hold('part');
      await send();
      await off().waitFor({ timeout: 5000 });
      // Two thirds have left, or all of it and the server's answer is what is held: said in percent either way.
      await until(async () => /(6[67]|99) %/.test(await column.innerText()), 'it does not say how far the file is');
      assert(await bar().count() === 1, 'no bar');
      assert(!await column.getByText(words.works).count(), 'it says Lumen works while the file is on its way');
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), 'overflow');
      await screenshot?.('laedt-' + language + '-' + width + '-' + look);
      // The Drive is slow to let go: the question says at once that it was called off all the same.
      const gone = hold('gone');
      await off().click();
      await column.getByRole('alert').filter({ hasText: words.not }).waitFor({ timeout: 3000 });
      assert(!await bar().count() && !await off().count(), 'bar or button stand while the Drive lets go');
      gone();
      release();
      await page.waitForTimeout(500);
      assert(!asked.length && !posted.length, 'something was asked: ' + JSON.stringify([asked, posted]));
      assert(JSON.stringify(letGo) === '["Zweites.bin"]', 'the Drive still holds the part: ' + letGo);
      assert(await columnSays('vergleiche beide', 'Erstes.txt'), 'words and the other file are gone: ' + await column.innerText());
      assert(!await columnSays('Zweites.bin') && !await bar().count() && !await off().count(), 'the called off file still stands: ' + await column.innerText());
      assert(await box().inputValue() === '' && !await waiting.count(), 'back in the chat input');
      await screenshot?.('abgebrochen-' + language + '-' + width + '-' + look);
      // Also over a reload, and then asked with what is left.
      await page.reload();
      await box().waitFor();
      if (!await column.count()) await page.locator('button[aria-controls=ch-side]').first().click();
      await column.getByRole('button', { name: words.again, exact: true }).click();
      await until(() => asked.length === 1, 'asked again');
      assert(asked[0].attachments?.length === 1 && uploaded.length === 2, 'with the first file alone, not put there again: ' + JSON.stringify([asked[0], uploaded]));
    });

    await scenario('called-off-only-file ' + tag, async () => {
      await look_();
      await picker.setInputFiles(big('Plan.bin'));
      await box().fill('@Lumen was steht im Plan?');
      const release = hold('part');
      await send();
      await off().click();
      await column.getByRole('alert').filter({ hasText: words.not }).waitFor({ timeout: 5000 });
      release();
      await page.waitForTimeout(500);
      assert(!asked.length && !posted.length && !await columnSays('Plan.bin'), 'asked, or the file stays: ' + await column.innerText());
      await column.getByRole('button', { name: words.change, exact: true }).click();
      assert(await column.getByRole('textbox').inputValue() === '@Lumen was steht im Plan?', 'the words cannot be taken back');
    });
  }

  // The picture of a question that was not asked, narrow and light.
  await scenario('picture-narrow', async () => {
    await page.evaluate(() => sessionStorage.setItem('test-theme', 'atelier'));
    await page.setViewportSize({ width: 375, height: 780 });
    await page.reload();
    await input.waitFor();
    await picker.setInputFiles(file('Angebot Dachsanierung Nordseite 2027.txt'));
    await input.fill('@Lumen was kostet das Dach?');
    fail.upload = true;
    await sendIt();
    await column.getByRole('alert').filter({ hasText: 'Nicht gefragt' }).waitFor();
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), 'no overflow at 375');
    await screenshot?.('375-atelier-unasked');
    await page.setViewportSize({ width: 1440, height: 900 });
  });

  assert(!errors.length, 'page errors: ' + errors.join(' | '));
  assert(!failures.length, failures.length + ' rot || ' + failures.join(' || '));
  return 'passed';
}
