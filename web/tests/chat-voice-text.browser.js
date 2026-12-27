async (page, screenshot) => {
  // The text of a voice message (rust/src/chat_said.rs) under its player: written, long and folded, silent, on its way,
  // failed with a new try, not asked yet with „Als Text“. Where the server has no speech recognition nothing new is
  // offered. A guest reads the words under the file. The words stand in the chat list, in quotes and above the input
  // instead of the length of the recording; a search hit shows them; the search of the chat unfolds them. A read of newer
  // messages names the ones without words, and only those come again. Playing that fails keeps the words. Mocked API,
  // no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  const check = (value, message) => { if (!value) throw Error(message); };
  const anna = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic' };
  const ben = { id: '40000000-0000-4000-8000-000000000002', name: 'Ben' };
  const names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const room = '60000000-0000-4000-8000-000000000001';
  const members = [anna, ben].map(row => ({ id: row.id, since: 0, read: 6, delivered: 6 }));
  const head = { id: room, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, members };
  const file = { name: 'Sprachnachricht.m4a', mime: 'audio/mp4', size: 4096 };
  const short = 'Ich bringe morgen die Leiter mit, falls es nicht regnet.';
  const long = 'Also pass auf, das wird etwas länger. '.repeat(18).trim();
  const silent = 'Keine Sprache erkannt.';
  // A preview of the server holds the spoken words in `text`.
  const preview = { sender: ben.id, text: short, file, voice: 14 };
  let speech = true, rows, asked, bare;
  const fresh = () => {
    asked = [];
    bare = [];
    rows = [{ text: short }, { text: long }, { text: '' }, { waiting: true }, { failed: true }, {}].map((said, at) => ({
      id: '70000000-0000-4000-8000-00000000000' + (at + 1), seq: at + 1, sender: (at % 2 ? anna : ben).id, text: '', note: null,
      about: null, created: new Date().toISOString(), file, voice: 14, said }));
    rows.push({ id: '70000000-0000-4000-8000-000000000007', seq: 7, sender: anna.id, text: 'Danke!', note: null, about: null,
      created: new Date().toISOString(), reply: rows[0].id, quote: preview });
    // An answer to a message that still waits: the quote has no words yet.
    rows.push({ id: '70000000-0000-4000-8000-000000000008', seq: 8, sender: anna.id, text: 'Und das?', note: null, about: null,
      created: new Date().toISOString(), reply: rows[3].id, quote: { sender: ben.id, text: '', file, voice: 14 } });
  };
  // The device keeps a copy of the chat. Where the rows start over, it goes too: on a server written words do not
  // turn back into none.
  const startOver = async () => {
    await page.goto(origin + '/__start');
    await page.evaluate(async () => Promise.all((await indexedDB.databases()).map(kept => new Promise(done => {
      const gone = indexedDB.deleteDatabase(kept.name);
      gone.onsuccess = gone.onerror = done;
    }))));
    fresh();
  };
  await page.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
  await page.route('**/api/**', route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname.slice(4), send = json => route.fulfill({ json });
    if (path === '/me') return send({ user: anna, can_create: true });
    if (path === '/chats') return send({ chats: [{ ...head, unread: 0, last: { ...preview, id: rows[0].id, seq: 1, created: rows[0].created } }], names });
    if (path === '/chats/people') return send({ people: [ben] });
    if (path === '/search') return send({ names, groups: [{ app: 'chat', next: null, hits: [{ ...preview, id: rows[1].id, chat: room, seq: 2,
      text: '… ' + long.slice(0, 120), lumen: false, links: 0, created: rows[1].created, group: true, name: 'Gartenhaus', icon: 'house', peer: null }] }] });
    const after = url.searchParams.has('after');
    if (path === '/chats/' + room) {
      // As the server: of what the page holds already, a voice message comes again only where the page names it.
      if (after) bare.push(url.searchParams.get('bare'));
      const named = (url.searchParams.get('bare') ?? '').split(',').map(Number);
      return send({ ...head, admin: false, speech, messages: after ? [] : rows,
        changed: after ? rows.filter(row => named.includes(row.seq)) : undefined,
        reactions: [], links: [], names, pins: [], older: false, more: false, runs: [] });
    }
    const text = path.match(/\/messages\/([^/]+)\/text$/);
    if (text && request.method() === 'POST') {
      asked.push(text[1]);
      rows = rows.map(row => row.id === text[1] ? { ...row, said: asked.length > 1 ? { text: 'Jetzt geschrieben.' } : { waiting: true } } : row);
      return send({ id: room });
    }
    if (path === '/guest/chat') return send({ name: 'Gartenhaus', by: 'Anna', you: 'Carla', meeting: false, script: false,
      messages: [{ id: 'a', seq: 1, from: 'Anna', created: new Date().toISOString(), text: '', file: { name: file.name, size: file.size }, said: short },
        { id: 'b', seq: 2, from: 'Anna', created: new Date().toISOString(), text: '', file: { name: file.name, size: file.size }, said: '' }] });
    if (path === '/meetings') return send({ on: false, meetings: [] });
    if (path === '/status') return send({ ready: true });
    if (path === '/health') return send({ worker: true });
    if (path === '/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path.endsWith('/events/stream')) return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/code-library', '/conversations', '/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/acts', '/tasks', '/services', '/services/mcp', '/documents', '/managed-devices', '/desktop-actions'].includes(path)) return send([]);
    return send({});
  });
  const main = page.locator('#main-content'), stream = main.locator('.ch-stream');
  const message = at => stream.locator(`[data-message="${rows[at].id}"]`);
  // Nothing leaves its bubble and the page does not scroll sideways.
  const fits = async name => check(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth
    && [...document.querySelectorAll('.ch-bubble')].every(bubble => bubble.scrollWidth <= bubble.clientWidth + 1
      && bubble.getBoundingClientRect().right <= innerWidth)), name + ': something is too wide');

  for (const [width, height, theme] of [[1280, 900, 'glass'], [1280, 900, 'atelier'], [390, 844, 'atelier'], [390, 844, 'midnight']]) {
    const name = `${width}-${theme}`;
    speech = true;
    await page.setViewportSize({ width, height });
    await startOver();
    await page.evaluate(theme => localStorage.setItem('lumen-appearance', theme), theme);
    await page.goto(origin + '/?app=chat&chat=' + room);
    await message(0).getByText(short).waitFor();
    await stream.getByText(silent).waitFor();
    check(await message(3).getByRole('status').innerText() === 'Wird zu Text …', name + ': on its way');

    // Long words are folded to four lines until she asks for all.
    const folded = message(1).locator('.ch-said p'), more = message(1).getByRole('button', { name: 'Mehr', exact: true });
    const cut = () => folded.evaluate(element => element.scrollHeight > element.clientHeight + 4);
    check(await cut() && await more.getAttribute('aria-expanded') === 'false', name + ': long words are not folded');
    await screenshot?.(name);
    await more.click();
    check(!await cut(), name + ': „Mehr“ shows all');
    await message(1).getByRole('button', { name: 'Weniger zeigen' }).click();
    check(await cut(), name + ': folded again');
    check(!await message(0).getByRole('button', { name: /Mehr|Als Text/ }).count(), name + ': nothing to press under short words');
    await fits(name);

    // The first words stand in a quote, and above the input when she answers.
    check(await message(6).locator('.ch-quote span').innerText() === short, name + ': the quote');
    // What is made from it starts from its words.
    await message(0).getByRole('button', { name: 'Aktionen: ' + short }).click();
    await message(0).getByRole('button', { name: 'Daraus anlegen', exact: true }).click();
    const made = page.getByRole('dialog', { name: 'Daraus anlegen' });
    check(await made.getByRole('textbox', { name: 'Titel' }).inputValue() === short, name + ': made from nothing');
    await made.getByRole('button', { name: 'Abbrechen' }).click();
    await message(0).getByRole('button', { name: 'Aktionen: ' + short }).click();
    await message(0).getByRole('button', { name: 'Antworten', exact: true }).click();
    const bar = main.locator('.ch-replybar .ch-quote span');
    check(await bar.innerText() === short, name + ': above the input');
    await screenshot?.(name + '-zitat');
    await main.locator('.ch-replybar button').click();

    // The search of the chat stands on a folded message: all of it shows, and folds again when the search closes.
    await main.getByRole('button', { name: 'In diesem Chat suchen' }).click();
    await main.getByRole('textbox', { name: 'In diesem Chat suchen' }).fill('Also');
    await main.locator('.ch-message.found').waitFor();
    check(!await cut() && !await more.isVisible(), name + ': the words the search stands on are folded away');
    await screenshot?.(name + '-lupe');
    await main.getByRole('button', { name: 'Suche schließen' }).click();
    check(await cut() && await more.isVisible(), name + ': folded again after the search');

    // Over all apps: the passage, and that it is a voice message.
    await page.keyboard.press('Control+k');
    const search = page.getByRole('dialog', { name: 'Suchen' });
    await search.getByRole('textbox', { name: 'Suchen' }).fill('Also');
    const hit = search.locator('.sx-hit');
    await hit.waitFor();
    check(/Ben: … Also pass auf/.test(await hit.innerText()) && (await hit.innerText()).includes('Sprachnachricht 0:14'), name + ': ' + await hit.innerText());
    await screenshot?.(name + '-suche');
    // Picking the passage leads there with its words unfolded; „Weniger zeigen“ folds them again.
    await hit.click();
    await message(1).getByRole('button', { name: 'Weniger zeigen' }).click({ timeout: 5000 });
    check(await cut(), name + ': folded again after the passage');

    // The chat list shows the words too.
    await page.goto(origin + '/?app=chat');
    check((await main.locator('.ch-rows .ch-preview').innerText()).includes(short), name + ': the chat list');
    await screenshot?.(name + '-liste');
    await page.goto(origin + '/?app=chat&chat=' + room);
    await message(0).getByText(short).waitFor();

    // Not asked yet: „Als Text“ asks, and the message waits for its words.
    await message(5).getByRole('button', { name: 'Als Text', exact: true }).click();
    await message(5).getByRole('status').waitFor();
    check(asked.join() === rows[5].id, name + ': asked for ' + asked);
    check(bare[0] === '4,5,6,8', name + ': a read names what has no words, not ' + bare[0]);
    // A failure says so and offers another try.
    await message(4).getByText('Der Text ließ sich nicht schreiben.').waitFor();
    await message(4).getByRole('button', { name: 'Erneut versuchen' }).click();
    await message(4).getByText('Jetzt geschrieben.').waitFor();
    await screenshot?.(name + '-danach');

    // Playing fails (no connection, or a sound this browser cannot play): the words stay.
    await message(0).getByRole('button', { name: 'Sprachnachricht 0:14 anhören' }).click();
    await message(0).locator('.ch-gone').waitFor();
    check(await message(0).getByText(short).isVisible(), name + ': the words went with the player');
    await screenshot?.(name + '-ohne-ton');

    // Without speech recognition on the server: what is written stays, nothing new is offered.
    speech = false; await startOver();
    await page.goto(origin + '/?app=chat&chat=' + room);
    await message(0).getByText(short).waitFor();
    check(!await stream.getByRole('button', { name: /Als Text|Erneut versuchen/ }).count(), name + ': offered without speech recognition');
    check(!await message(5).locator('.ch-said, .ch-said-note').count(), name + ': something under an old message');
  }

  await page.goto(origin + '/gast#a.b.c');
  await page.getByText(short).waitFor();
  await page.getByText(silent).waitFor();
  await screenshot?.('gast');
}
