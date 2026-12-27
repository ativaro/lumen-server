// A file dropped or pasted while a voice message is being recorded hangs on the message as at other times, and the
// recording goes on. Sent, both go; discarded, the file stays; both are still there after a reload, also after one (or a
// crash) while the recording runs. Signing out leaves nothing; with a full store the recording comes before the file.
// Mocked API, a tone instead of a microphone, no server.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  const assert = (value, message) => { if (!value) throw Error(message); };
  const person = (id, name) => ({ id: '40000000-0000-4000-8000-00000000000' + id, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + id, admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben');
  const names = { [anna.id]: anna.name, [ben.id]: ben.name };
  const member = row => ({ id: row.id, since: 0, read: 0, delivered: 0 });
  const kitchen = '60000000-0000-4000-8000-000000000001';
  const head = { id: kitchen, kind: 'group', name: 'Küche', icon: 'house', muted: false, members: [anna, ben].map(member) };
  const garden = { ...head, id: '60000000-0000-4000-8000-000000000002', name: 'Garten', unread: 0, last: null };
  const posted = [], sizes = {};
  let count = 0;
  await page.addInitScript(() => {
    localStorage.setItem('lumen-language', 'de');
    navigator.mediaDevices.getUserMedia = async () => {
      const context = new AudioContext(), tone = context.createOscillator(), stream = context.createMediaStreamDestination();
      tone.connect(stream); tone.start(); await context.resume();
      return stream.stream;
    };
  });
  await page.route('**/api/**', route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method(), send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [{ ...head, unread: 0, last: null }, garden], names });
    for (const chat of [head, garden]) {
      if (path === '/api/chats/' + chat.id) return send({ ...chat, admin: false, messages: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: [] });
      if (path === '/api/chats/' + chat.id + '/messages' && method === 'POST') { posted.push(request.postDataJSON()); return send({ seq: 100 + posted.length }); }
    }
    const drive = path.match(/^\/api\/drive\/uploads(?:\/([0-9a-f-]{36})(\/finish)?)?$/);
    if (drive && method === 'POST' && !drive[2]) {
      const meta = request.postDataJSON(), session = '90000000-0000-4000-8000-0000000000' + String(++count).padStart(2, '0');
      sizes[session] = meta.size;
      return send({ id: session, offset: 0, size: meta.size });
    }
    if (drive?.[2]) return send({ id: '80000000-0000-4000-8000-0000000000' + drive[1].slice(-2), name: 'x', version: 1 });
    if (drive) return send({ id: drive[1], offset: sizes[drive[1]], size: sizes[drive[1]] });
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions', '/api/acts'].includes(path)) return send([]);
    return send({});
  });
  const main = page.locator('#main-content'), stage = page.locator('.ch-stage'), timer = main.locator('.ch-rec');
  const rows = main.locator('.ch-waiting'), mic = main.getByRole('button', { name: 'Sprachnachricht aufnehmen' }).and(page.locator(':enabled'));
  const until = async (test, message, ms = 6000) => { const end = Date.now() + ms; while (Date.now() < end) { if (await test()) return; await page.waitForTimeout(40); } throw Error('Timed out: ' + message); };
  const open = async () => { await page.goto(origin + '/?app=chat'); await main.getByRole('button', { name: /Küche/ }).first().click(); await timer.or(mic).or(rows).first().waitFor(); };
  const seconds = async () => Number((await timer.innerText()).split(':').at(-1));
  const record = async () => { await mic.click(); await until(async () => await seconds() >= 1, 'one second recorded'); };
  const drop = name => stage.evaluate((element, name) => {
    const transfer = new DataTransfer();
    transfer.items.add(new File(['dropped ' + name], name, { type: 'text/plain' }));
    element.dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: transfer }));
  }, name);
  // Ctrl+V reaches what has the focus.
  const paste = name => page.evaluate(name => {
    const transfer = new DataTransfer();
    transfer.items.add(new File(['pasted ' + name], name, { type: 'text/plain' }));
    document.activeElement.dispatchEvent(new ClipboardEvent('paste', { bubbles: true, cancelable: true, clipboardData: transfer }));
  }, name);
  const listed = async () => (await rows.allInnerTexts()).join(' ');
  const has = async (...wanted) => { const text = await listed(); return wanted.every(part => text.includes(part)); };
  const button = name => main.getByRole('button', { name, exact: true });

  for (const [width, height, size] of [[1280, 900, 'breit'], [390, 844, 'schmal']]) {
    await page.setViewportSize({ width, height });
    posted.length = 0;
    await open();
    await record();
    const at = await seconds();
    await drop('Plan.txt');
    await rows.first().waitFor({ timeout: 3000 });
    await paste('Bild.txt');
    await until(() => has('Plan.txt', 'Bild.txt'), 'dropped and pasted while recording');
    await until(async () => await seconds() > at, 'the recording goes on');
    assert(!await main.getByRole('alert').count(), 'No error: ' + await main.getByRole('alert').allInnerTexts());
    await screenshot?.(size + '-aufnahme');
    // Sent: the voice message and each file.
    await button('Sprachnachricht senden').click();
    await until(() => posted.length === 3, 'voice and two files sent: ' + JSON.stringify(posted));
    assert(posted[0].voice >= 1 && posted[1].file && posted[2].file, 'Voice first, then the files: ' + JSON.stringify(posted));
    await open(); await mic.waitFor();
    assert(!await rows.count(), 'Nothing is left of what was sent');

    // Discarded: the file stays, also after a reload.
    await record();
    await drop('Bleibt.txt');
    await rows.first().waitFor({ timeout: 3000 });
    await button('Verwerfen').click();
    await timer.waitFor({ state: 'detached' });
    assert(await has('Bleibt.txt') && !await has('Sprachnachricht'), 'The file without the recording');
    await open(); await rows.first().waitFor();
    assert(await has('Bleibt.txt'), 'Kept over a reload');
    await rows.getByRole('button', { name: 'Anhang entfernen' }).click();
    await mic.waitFor();

    // Another chat while recording: both wait, also after a reload.
    await record();
    await drop('Liste.txt');
    await rows.first().waitFor({ timeout: 3000 });
    if (width < 800) await button('Zurück zur Chatliste').click();
    await main.getByRole('button', { name: /Garten/ }).first().click();
    await mic.waitFor();
    assert(!await rows.count(), 'Stays in its chat');
    await open(); await rows.first().waitFor();
    assert(await has('Sprachnachricht', 'Liste.txt'), 'Recording and file kept: ' + await listed());
    await screenshot?.(size + '-wartet');
    await rows.getByRole('button', { name: /entfernen/ }).first().click();
    await rows.getByRole('button', { name: /entfernen/ }).first().click();
    await mic.waitFor();

    // Reloaded while it runs, as after a crash: the recording and the files are there, in this order.
    await record();
    await drop('Plan.txt');
    await paste('Bild.txt');
    await drop('Weg.txt');
    await until(() => has('Plan.txt', 'Bild.txt', 'Weg.txt'), 'three files while recording');
    await rows.getByRole('button', { name: 'Weg.txt entfernen' }).click();
    await until(async () => await seconds() >= 2, 'two seconds recorded');
    await open(); await rows.first().waitFor();
    const kept = await rows.allInnerTexts();
    assert(kept.length === 3 && /Sprachnachricht 0:0[1-9]/.test(kept[0]) && kept[1].includes('Plan.txt') && kept[2].includes('Bild.txt'), 'After a reload while recording: ' + JSON.stringify(kept));
    await screenshot?.(size + '-nach-neuladen');
    posted.length = 0;
    await button('Senden').click();
    await until(() => posted.length === 3, 'voice and two files sent: ' + JSON.stringify(posted));
    assert(posted[0].voice >= 1 && posted[1].file && posted[2].file, 'Voice first, then the files: ' + JSON.stringify(posted));
    assert(Object.values(sizes).slice(-2).join() === [ 'dropped Plan.txt'.length, 'pasted Bild.txt'.length ].join(), 'The files as they were: ' + Object.values(sizes));
    await open(); await mic.waitFor();
    assert(!await rows.count(), 'Nothing is left of what was sent');

    // A full store: the file gives way, the recording goes on being kept.
    await page.evaluate(() => {
      const { put, delete: remove } = IDBObjectStore.prototype, files = new Set();
      IDBObjectStore.prototype.put = function (value, key) {
        // While a file lies there, no further piece of the recording fits.
        if (value?.pcm && files.size) throw new DOMException('full', 'QuotaExceededError');
        if (value?.file) files.add(key);
        return put.apply(this, arguments);
      };
      IDBObjectStore.prototype.delete = function (key) {
        for (const held of files) if (key instanceof IDBKeyRange ? key.includes(held) : key === held) files.delete(held);
        return remove.apply(this, arguments);
      };
    });
    await record();
    await drop('Voll.txt');
    await until(() => has('Voll.txt'), 'the file hangs on it all the same');
    await until(async () => await seconds() >= 4, 'four seconds recorded');
    await open(); await rows.first().waitFor();
    assert(/Sprachnachricht 0:0[3-9]/.test((await rows.allInnerTexts())[0]), 'A full store cut the recording: ' + await listed());
    for (let left = await rows.count(); left; left--) await rows.getByRole('button', { name: /entfernen/ }).first().click();
    await mic.waitFor();

    // Full as the recording ends (a change of chat): the recording is kept without the file.
    await page.evaluate(() => {
      const put = IDBObjectStore.prototype.put;
      IDBObjectStore.prototype.put = function (value) {
        if (value?.voice && value.more?.length) throw new DOMException('full', 'QuotaExceededError');
        return put.apply(this, arguments);
      };
    });
    await record();
    await drop('Ende.txt');
    await until(() => has('Ende.txt'), 'a file as the recording ends');
    if (width < 800) await button('Zurück zur Chatliste').click();
    await main.getByRole('button', { name: /Garten/ }).first().click();
    await mic.waitFor();
    await open(); await rows.first().waitFor({ timeout: 3000 });
    assert(await has('Sprachnachricht') && !await has('Ende.txt'), 'A full store at the end: ' + await listed());
    await rows.getByRole('button', { name: /Anhang entfernen/ }).click();
    await mic.waitFor();

    // Too large to be kept on the device: the recording is kept without it.
    await record();
    await stage.evaluate(element => {
      const transfer = new DataTransfer();
      transfer.items.add(new File([new Uint8Array(65 * 1024 ** 2)], 'Film.bin'));
      element.dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: transfer }));
    });
    await until(() => has('Film.bin'), 'the large file while recording');
    if (width < 800) await button('Zurück zur Chatliste').click();
    await main.getByRole('button', { name: /Garten/ }).first().click();
    await mic.waitFor();
    await open(); await rows.first().waitFor({ timeout: 3000 });
    assert(await has('Sprachnachricht') && !await has('Film.bin'), 'Beside a large file: ' + await listed());
    await rows.getByRole('button', { name: /Anhang entfernen/ }).click();
    await mic.waitFor();

    // One too large beside a small one: what fits stays, also over a reload while the recording runs.
    await record();
    await drop('Klein.txt');
    await stage.evaluate(element => {
      const transfer = new DataTransfer();
      transfer.items.add(new File([new Uint8Array(65 * 1024 ** 2)], 'Film.bin'));
      element.dispatchEvent(new DragEvent('drop', { bubbles: true, cancelable: true, dataTransfer: transfer }));
    });
    await until(() => has('Klein.txt', 'Film.bin'), 'a small and a large file while recording');
    await open(); await rows.first().waitFor();
    assert(await has('Sprachnachricht', 'Klein.txt') && !await has('Film.bin'), 'A small one beside a large one: ' + await listed());
    for (let left = await rows.count(); left; left--) await rows.getByRole('button', { name: /entfernen/ }).first().click();
    await mic.waitFor();

    // „Abmelden“ while recording: nothing of it stays on the device.
    await record();
    await drop('Privat.txt');
    await until(() => has('Privat.txt'), 'a file while recording');
    await until(async () => await seconds() >= 2, 'two seconds recorded');
    const left = await page.evaluate(async id => {
      await (await import('/src/chat.tsx')).signedOut(id);
      await new Promise(done => setTimeout(done, 1000));
      const db = await new Promise(done => { const opening = indexedDB.open('lumen-chat-picked'); opening.onsuccess = () => done(opening.result); });
      return new Promise(done => { const all = db.transaction('picked').objectStore('picked').getAllKeys(); all.onsuccess = () => done(all.result); });
    }, anna.id);
    assert(await timer.count() === 0 && !left.length, 'Left after „Abmelden“: ' + JSON.stringify(left));
  }
}
