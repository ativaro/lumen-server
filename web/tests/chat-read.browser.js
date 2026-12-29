async page => {
  // What somebody sends into a chat can be read there: the card opens a reading view (beside the chat, on a phone on a
  // sheet that „Zurück“ closes), the sender reads the sentence before sending, ends it with one tap and lets old ones be
  // read. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const proof = process.env.LUMEN_PROOF || '', errors = [], posts = [];
  const id = n => '70000000-0000-4000-8000-' + String(n).padStart(12, '0');
  const person = (n, name) => ({ id: id(n), name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic', admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben');
  const names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const members = [anna, ben].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0 }));
  const say = (seq, sender, text) => ({ id: id(10 + seq), seq, sender: sender.id, text, note: null, about: null, created: new Date(Date.now() - (9 - seq) * 60000).toISOString() });
  const chat = { id: id(3), kind: 'group', name: 'Hausbau', icon: 'house', muted: false, pinned: false, unread: 0, members };
  const other = { ...chat, id: id(4), name: 'Küche' };
  const note = id(5), title = 'Angebot Zimmerei';
  const messages = [say(1, anna, 'Das Angebot ist da.')];
  const updated = new Date().toISOString();
  const text = '## Angebot\n\nZimmerei Holm, gültig bis Ende Januar.\n\n| Posten | Preis |\n|---|---|\n| Dachstuhl erneuern | 12.400 € |\n| Gerüst | 900 € |\n\n![kein Bild](https://example.invalid/x.png)\n';
  let me = ben, theme = 'glass', language = 'de', broken = false, ended = false, lent = true, stopped = false, portions = 0, guests = [], mixed = false;
  let folder = false;
  const card = () => folder
    ? { message: messages[0].id, how: 'shared', kind: 'folder', id: id(99), title: 'Akten', own: true, ...!lent && { blind: [ben.id], share: true } }
    : me === anna
    ? { message: messages[0].id, how: 'shared', kind: 'note', id: note, title, own: true, ...lent ? { readable: true } : { blind: [ben.id], share: true, ...stopped && { ended: true } } }
    : ended ? { message: messages[0].id, how: 'shared', locked: true }
      : { message: messages[0].id, how: 'shared', kind: 'note', id: note, title, read: true };
  // Every other kind that is read in a chat, one card each, in a chat of its own.
  const all = { ...chat, id: id(7), name: 'Alles zum Haus' };
  const kinds = [
    ['project_task', 'Projekte', 'Baugesuch einreichen', { done: false, due: '2027-01-15' }, 'Pläne vom Architekten beilegen.\nAm Schalter 3 abgeben.'],
    ['inbox_task', 'Inbox', 'Elektriker zurückrufen', { done: true, due: '2026-12-20' }, 'Wegen dem Zähleranschluss.'],
    ['event', 'Kalender', 'Bauabnahme', { start: '2027-02-03T09:00:00+01:00', end: '2027-02-03T10:30:00+01:00', repeat: 'weekly', recurrence: { interval: 2, weekdays: [2], count: 6 }, location: 'Baustelle, Haupteingang', attendees: ['anna@test.invalid', 'ben@test.invalid'] }, 'Protokoll mitbringen.'],
    ['mail', 'Inbox', 'Angebot Dachfenster', { sender: 'Holm <info@holm.invalid>', to: 'anna@test.invalid', sent: 'Tue, 22 Dec 2026 14:05:00 +0100', truncated: true }, 'Guten Tag\n\n<img src="https://pixel.invalid/t.gif"> **kein Markdown**\nFreundliche Grüsse'],
    ['conversation', 'Gespräche', 'Was kostet das Dach?', {}, '> Was kostet das Dach?\n\nEtwa **12 000** Euro.'],
    ['recording', 'Audio Studio', 'Planung Küche', { mode: 'meeting' }, 'Wir nehmen Angebot zwei.\nBen holt die Masse.'],
    ['code', 'Code & Automation', 'Angebote vergleichen', { type: 'tool' }, 'Vergleicht Angebote.\n\nVergleiche die Angebote und nenne den Unterschied.'],
    ['bookmark', 'Lesezeichen', 'Bauamt', { url: 'https://amt.example/dach' }, 'Öffnet um acht.'],
    ['household', 'Geräte & Verträge', 'Stromvertrag', { type: 'contract', provider: 'Stadtwerk', reference: 'V-17', starts: '2026-01-01', due: '2027-03-31' }, 'Kündigung bis März.'],
  ].map(([kind, app, name, fields, words], n) => ({ kind, app, name, fields, words, id: id(100 + n), updated: ['mail', 'bookmark'].includes(kind) ? null : updated }));
  const shown = { ...say(1, anna, 'Alles zum Haus.'), id: id(90) };
  // Files of Drive Anna lets be read: they stand in the message as attachments do.
  const files = { ...chat, id: id(9), name: 'Unterlagen' };
  const sentFiles = { ...say(3, anna, 'Bild und Angebot.'), id: id(91) };
  const fileAt = n => `/api/chats/${files.id}/messages/${sentFiles.id}/things/file/${id(n)}/content`;
  const picture = Buffer.from('<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180"><rect width="320" height="180" fill="#7a8a99"/><path d="M40 140 160 50l120 90z" fill="#d9c7a3"/></svg>');
  // „Geteiltes“ of that chat, in two pages.
  const pagesAsked = [];
  // For the way back to the list: the old message is a reply in a thread; or it points at a note to be read there.
  let threaded = false, noted = false, slowList = 0;
  // A thread in that chat to jump out of, and an answer to what she jumps to.
  let rooted = false, answered = false;
  const inRoot = { ...say(4, anna, 'Im Faden.'), id: id(93), thread: 3 };
  const answer = { ...say(4, anna, 'Antwort dazu.'), id: id(94), thread: 2 };
  const entry = (n, file, links) => ({ id: n, seq: n === sentFiles.id ? 3 : 2, sender: anna.id, created: sentFiles.created, file, links });
  // An attached file of Anna's from before the sentence: her menu lets Lumen read it, and ends that.
  let old = false, given = false, both = false;
  const earlier = () => ({ ...say(30, anna, ''), id: id(40), created: new Date().toISOString(), file: { name: 'Rechnung.pdf', mime: 'application/pdf', size: 2000, ...given && { read: true } } });
  page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(() => localStorage.setItem('lumen-language', sessionStorage.getItem('test-language') || 'de'));
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method(), send = json => route.fulfill({ json });
    const body = () => request.postDataJSON();
    // Notes, for its block „In Chat & Meet“.
    if (path === '/api/note-drafts/tags') return send({ body: text, tags: [] });
    if (path === '/api/documents' && method === 'GET') return send(url.searchParams.get('kind') === 'memory' ? [] : [{ id: note, kind: 'note', title, body: text, collection: '',
      revision: 1, confirmed: true, can_write: true, ai_allowed: true, ai_override: null, updated, tags: [], checklist: { done: 0, total: 0, open: [] } }]);
    if (path === '/api/chats/linked') return send({ chats: [{ id: chat.id, kind: 'group', name: chat.name, peer: null }], names, own: true,
      places: [{ how: 'shared', chat: chat.id, message: messages[0].id, sender: anna.id, text: messages[0].text, created: messages[0].created, ...lent && { readable: true } }] });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: me, can_create: true });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/sync-preferences') return send({ profile: { language, appearance: theme }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [chat, { ...other, guests: true }, all, files].map(row => ({ ...row, last: messages.at(-1) })), names });
    if (path === '/api/chats/' + all.id) return send({ ...all, admin: false, marks: [], reactions: [], names, pins: [], older: false, more: false, runs: [], messages: [shown],
      links: kinds.map(entry => ({ message: shown.id, how: 'shared', kind: entry.kind, id: entry.id, title: entry.name, read: true })) });
    const thing = kinds.find(entry => path === `/api/chats/${all.id}/messages/${shown.id}/things/${entry.kind}/${entry.id}`);
    if (thing) return send({ kind: thing.kind, id: thing.id, title: thing.name, fields: thing.fields, text: thing.words, updated: thing.updated, next: null });
    // A jump from „Geteiltes“ to an old message loads another stretch of the chat.
    if (path === '/api/chats/' + files.id && url.searchParams.get('around') === id(92)) return send({ ...files, admin: false, marks: [], reactions: [], names, pins: [], older: false, more: true, runs: [], links: noted ? [{ message: id(92), how: 'shared', kind: 'note', id: note, title, read: true }] : [], messages: [{ ...say(2, anna, 'Die alte Liste.'), id: id(92), ...threaded && { thread: 1 } }, ...answered ? [answer] : []] });
    if (path === '/api/chats/' + files.id && url.searchParams.get('thread') === '2') return send({ ...files, admin: false, marks: [], reactions: [], names, pins: [], older: false, more: false, runs: [], links: [], messages: [{ ...say(2, anna, 'Die alte Liste.'), id: id(92) }, answer] });
    if (path === `/api/chats/${files.id}/messages/${id(92)}/things/note/${note}`) return send({ kind: 'note', id: note, title, fields: {}, updated, text, next: null });
    if (path === '/api/chats/' + files.id) return send({ ...files, admin: false, marks: [], reactions: [], names, pins: [], older: false, more: false, runs: [], messages: rooted ? [sentFiles, inRoot] : [sentFiles],
      links: [[60, 'Dachstuhl.png', 'image/png', 1400000], [61, 'Angebot Zimmerei.pdf', 'application/pdf', 2000]]
        .map(([n, title, mime, size]) => ({ message: sentFiles.id, how: 'shared', kind: 'file', id: id(n), title, mime, size, ...me === anna ? { own: true, blind: [ben.id], share: true } : { read: true } }))
        // What follows the message she jumped to comes by itself, with the references of all the page holds.
        .concat(noted && url.searchParams.has('after') ? [{ message: id(92), how: 'shared', kind: 'note', id: note, title, read: true }] : []) });
    if (path === `/api/chats/${files.id}/shared`) {
      const before = url.searchParams.get('before');
      pagesAsked.push(before);
      if (slowList) await new Promise(done => setTimeout(done, slowList));
      return send(before ? { messages: [entry(id(92), null, [{ kind: 'note', id: id(62), title: 'Alte Liste' }])], more: false, names }
        : { messages: [entry(sentFiles.id, { name: 'Protokoll.pdf', mime: 'application/pdf', size: 1400000 },
          [{ kind: 'file', id: id(61), title: 'Angebot Zimmerei.pdf', mime: 'application/pdf', size: 2000, read: true }, me === anna ? { kind: 'note', id: note, title, own: true, blind: [ben.id], share: true, ended: true } : { kind: 'note', id: note, title, read: true },
          me === anna ? { kind: 'note', id: id(63), title: 'Nie geteilt', own: true, blind: [ben.id], share: true } : { locked: true }])], more: true, names });
    }
    if (path === fileAt(60)) return route.fulfill({ contentType: 'image/svg+xml', body: picture });
    if (path === '/api/chats/people') return send({ people: [] });
    if (path === '/api/chats/things') return send({ items: [{ kind: 'note', id: note, title, own: true }, { kind: 'file', id: id(6), title: 'Plan.pdf', size: 2000 }, { kind: 'conversation', id: id(66), title: 'Dachplanung', own: true }] });
    if (path === '/api/chats/' + chat.id) return send({ ...chat, admin: false, marks: [], reactions: [], links: [card(), ...mixed ? [{ message: messages[0].id, how: 'shared', kind: 'file', id: id(6), title: 'Plan.pdf' }] : [], ...both ? [{ message: id(40), how: 'shared', kind: 'note', id: note, title, own: true, readable: true }] : []], names, guests, pins: [], older: false, more: false, runs: [], messages: old ? [...messages, earlier()] : messages, changed: old ? [earlier()] : [] });
    if (path === `/api/chats/${chat.id}/messages/${id(40)}/access`) { posts.push({ path, method, body: body() }); given = method === 'POST'; return send({ people: [], ok: true }); }
    if (path.startsWith('/api/drive/uploads/')) return send(path.endsWith('/finish') ? { id: id(70) } : { id: path.split('/').pop(), offset: body().size, size: body().size });
    if (path === '/api/chats/' + other.id) return send({ ...other, admin: false, marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: [], messages: [] });
    if (path === `/api/chats/${chat.id}/messages/${messages[0].id}/things/note/${note}`) {
      if (broken) return route.fulfill({ status: 500, json: { detail: 'Kaputt.' } });
      if (ended) return route.fulfill({ status: 404, json: { detail: 'Nachricht nicht gefunden.' } });
      const from = +(url.searchParams.get('from') || 0);
      portions++;
      return send({ kind: 'note', id: note, title, fields: {}, updated, text: from ? text.slice(from) : text.slice(0, 40), next: from ? null : 40 });
    }
    if (path === `/api/chats/${chat.id}/messages/${messages[0].id}/access`) {
      posts.push({ path, method, body: body() });
      lent = method === 'POST';
      stopped = method === 'DELETE';
      return send(method === 'POST' ? { people: [ben.id] } : { ok: true });
    }
    if (path === `/api/chats/${chat.id}/messages` && method === 'POST') {
      posts.push({ path, method, body: body() });
      if (body().text === 'ende') ended = true;
      messages.push({ ...say(messages.length + 1, me, body().text), key: body().key });
      return send({ seq: messages.length });
    }
    if (path === `/api/chats/${chat.id}/forward`) { posts.push({ path, method, body: body() }); return send({ to: other.id }); }
    if (path.endsWith('/read')) return send({});
    return send([]);
  });
  const shot = async name => { if (proof) { await page.waitForTimeout(400); await page.screenshot({ path: `${proof}/${name}.png` }); } };
  const open = async (who, size, where = chat) => {
    me = who;
    await page.setViewportSize(size);
    await page.goto(origin + '/?app=chat&chat=' + where.id);
    await page.evaluate(([words, look]) => { sessionStorage.setItem('test-language', words); localStorage.setItem('lumen-appearance', look); }, [language, theme]);
    await page.reload();
    await page.locator('.ch-head').waitFor();
    assert(await page.evaluate(() => document.documentElement.dataset.theme) === theme, 'the theme did not apply');
  };
  const reader = () => page.locator('.ch-read');
  const readCard = () => page.locator('.ch-message button.lk-card');
  // One sentence says who reads: before something is let be read, by every way. Under one's message after stands the
  // way to end it, and the sentence only where it can be let be read again.
  const said = 'Alle im Chat und ihr Lumen können das lesen, auch spätere Änderungen.';
  const sentence = () => page.locator('.ch-pending').getByText(said), under = () => page.locator('.ch-message .lk-unseen');
  const wide = { width: 1280, height: 800 }, narrow = { width: 390, height: 780 };

  // --- the reader: the card says whose it is and that it is read here; the view shows the note whole, read only.
  await open(ben, wide);
  await readCard().filter({ hasText: 'Notes · von Anna · hier nur lesen' }).click();
  await reader().getByRole('heading', { name: title }).waitFor();
  await reader().getByText(/^Von Anna · Stand heute \d\d:\d\d · nur lesen$/).waitFor();
  await reader().getByRole('cell', { name: '12.400 €' }).waitFor();
  assert(portions === 2, 'the text did not come in its two portions: ' + portions);
  assert(await reader().locator('img, input, textarea, [contenteditable]').count() === 0, 'the view holds a picture or a field');
  await shot(`breit-leser-${theme}`);
  await page.keyboard.press('Escape');
  await reader().waitFor({ state: 'detached' });
  assert(await readCard().evaluate(button => button === document.activeElement), 'closing does not give the focus back');

  // Not readable just now: said, and asked again with one tap.
  broken = true;
  await readCard().click();
  await reader().getByText('Gerade nicht lesbar.').waitFor();
  broken = false;
  await reader().getByRole('button', { name: 'Noch einmal' }).click();
  await reader().getByRole('cell', { name: '900 €' }).waitFor();

  // Ended while it is open: what the chat reads again says so, and the content goes.
  await page.locator('.ch-composer textarea').fill('ende');
  await page.locator('.ch-composer textarea').press('Enter');
  await reader().getByRole('heading', { name: 'Nicht mehr zu sehen' }).waitFor();
  await reader().getByText('Beendet, oder es gibt das nicht mehr.').waitFor();
  assert(await reader().getByRole('cell').count() === 0, 'ended content stays on the page');
  assert(await page.getByText('Inhalt, den du nicht sehen darfst').count() === 1, 'the card did not lock');
  await shot(`breit-beendet-${theme}`);
  ended = false;

  // The folder grant is for exactly the people the sender saw.
  folder = true;
  lent = false;
  await open(anna, wide);
  await page.getByRole('button', { name: 'Zum Lesen freigeben' }).click();
  await page.getByText('Ben darf jetzt lesen. Die Freigabe steht in Drive.').waitFor();
  const grant = posts.at(-1).body;
  assert(grant.kind === 'folder' && grant.id === id(99) && grant.people.length === 1 && grant.people[0] === ben.id, 'wrong recipients');
  folder = false;

  // --- the sender: one tap ends it, one tap lets it be read again.
  await open(anna, wide);
  await under().first().waitFor();
  assert(await page.locator('.ch-message').getByText(said).count() === 0, 'a standing sentence under her own message');
  await shot(`breit-absender-${theme}`);
  await page.getByRole('button', { name: 'Nicht mehr lesen lassen' }).click();
  await page.getByText('Freigabe beendet. Ben sieht über diesen Verweis nichts.').waitFor();
  assert(posts.at(-1).method === 'DELETE' && posts.at(-1).body.kind === 'note' && posts.at(-1).body.id === note, 'ending sent ' + JSON.stringify(posts.at(-1)));
  // Who will read it is said beside the button, before it is pressed, as what the button does.
  await under().filter({ hasText: 'Danach gilt: ' + said }).waitFor();
  await page.getByRole('button', { name: 'Hier lesen lassen' }).click();
  await page.getByText('Ben kann das jetzt hier lesen.').waitFor();
  assert(posts.at(-1).method === 'POST', 'letting read sent ' + posts.at(-1).method);

  // The sentence stands before sending, and only then is `read` sent: for what is one's own, not for the file.
  await page.getByRole('button', { name: 'Aus Lumen', exact: true }).first().click();
  await page.getByRole('button', { name: 'Plan.pdf an die Nachricht hängen' }).click();
  await page.getByText('Wird mitgeschickt').or(page.locator('.ch-pending')).first().waitFor();
  assert(await sentence().count() === 0, 'the sentence stands for a file of Drive');
  await page.getByRole('button', { name: `${title} an die Nachricht hängen` }).click();
  // Beside the file, which does not become readable, the sentence names the note.
  await page.getByText(`„${title}“: Alle im Chat`).waitFor();
  await shot(`breit-senden-gemischt-${theme}`);
  await page.locator('.ch-composer textarea').press('Enter');
  await page.waitForFunction(() => !document.querySelector('.ch-pending'));
  await page.waitForTimeout(300);
  const sent = posts.filter(post => post.path.endsWith('/messages')).at(-1).body.links;
  assert(JSON.stringify(sent) === JSON.stringify([{ kind: 'file', id: id(6) }, { kind: 'note', id: note, read: true }]), 'sent ' + JSON.stringify(sent));

  // Forwarding what is one's own says the same before a chat is picked, and at a chat with guests what they see.
  await page.locator('.ch-message').first().getByRole('button', { name: /^Aktionen/ }).click();
  await page.getByRole('button', { name: 'Weiterleiten', exact: true }).click();
  await page.locator('dialog').getByText(said).waitFor();
  await page.locator('dialog').getByRole('button', { name: /Küche/ }).getByText('Gäste sehen es nicht.').waitFor();
  await page.locator('dialog').getByRole('button', { name: /Küche/ }).click();
  await page.waitForTimeout(300);
  const forwarded = posts.filter(post => post.path.endsWith('/forward')).at(-1).body;
  assert(forwarded.read === true && forwarded.to === other.id, 'forwarded ' + JSON.stringify(forwarded));

  // A conversation with Lumen is read as far as it went when it was sent, and the sentence says so: alone, and
  // beside something whose later changes are read.
  await open(anna, wide);
  await page.getByRole('button', { name: 'Aus Lumen', exact: true }).first().click();
  await page.getByRole('button', { name: 'Dachplanung an die Nachricht hängen' }).click();
  await page.locator('.ch-pending').getByText('Alle im Chat und ihr Lumen können das lesen: Fragen bis zum Schicken, spätere nicht.').waitFor();
  assert(await sentence().count() === 0, 'the sentence for a conversation still promises later changes');
  await page.getByRole('button', { name: `${title} an die Nachricht hängen` }).click();
  await page.locator('.ch-pending').getByText('Alle im Chat und ihr Lumen können das lesen, auch spätere Änderungen; von einem Gespräch nur die Fragen bis zum Schicken.').waitFor();
  await shot(`breit-senden-gespraech-${theme}`);
  // What is attached stays as her draft: take it off again.
  while (await page.locator('.ch-pending button').count()) await page.locator('.ch-pending button').first().click();

  // --- phone: the view lies over the chat, „Zurück“ closes it and nothing else.
  await open(ben, narrow);
  await page.locator('.ch-composer textarea').fill('Noch nicht gesendet');
  await readCard().click();
  await reader().getByRole('cell', { name: '12.400 €' }).waitFor();
  const sheet = await reader().boundingBox(), stage = await page.locator('.ch-page').boundingBox();
  assert(sheet.width >= stage.width - 1 && sheet.height >= stage.height - 1, 'the sheet does not cover the chat ' + JSON.stringify([sheet, stage]));
  await shot(`handy-leser-${theme}`);
  await page.goBack();
  await reader().waitFor({ state: 'detached' });
  assert(await page.locator('.ch-head').isVisible() && await page.locator('.ch-composer textarea').inputValue() === 'Noch nicht gesendet', 'back left the chat');
  await readCard().click();
  await reader().getByRole('button', { name: 'Nebenansicht schließen' }).click();
  await reader().waitFor({ state: 'detached' });
  assert(await page.locator('.ch-head').isVisible(), 'closing left the chat');
  assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'sideways scrolling on the phone');
  await open(anna, narrow);
  await under().first().waitFor();
  await shot(`handy-absender-${theme}`);

  // With a guest in the chat the sentence says so before sending.
  guests = [{ id: id(8), name: 'Gisela' }];
  await open(anna, wide);
  await under().first().waitFor();
  await page.getByRole('button', { name: 'Aus Lumen', exact: true }).first().click();
  await page.getByRole('button', { name: `${title} an die Nachricht hängen` }).click();
  await sentence().filter({ hasText: 'Gäste sehen es nicht.' }).waitFor();
  await page.locator('.ch-pending button').click();
  guests = [];

  // Forwarded beside something that does not become readable, the sentence names what does.
  mixed = true;
  await open(anna, wide);
  const forwarding = async () => {
    await page.locator('.ch-message').first().getByRole('button', { name: /^Aktionen/ }).click();
    await page.getByRole('button', { name: 'Weiterleiten', exact: true }).click();
  };
  await forwarding();
  await page.locator('dialog').getByText(`„${title}“: ${said}`).waitFor();
  mixed = false;

  // --- an attached file: who reads it stands below it before it goes, and only then is `read` sent.
  const attached = 'Alle im Chat und ihr Lumen können das lesen.';
  const below = () => page.locator('.ch-composer .ch-pending').getByText(attached, { exact: true });
  const pick = () => page.locator('.ch-composer input[type=file]').setInputFiles({ name: 'Skizze.txt', mimeType: 'text/plain', buffer: Buffer.from('Dach') });
  const posted = async (count, what) => {
    for (let n = 0; n < 60 && posts.length === count; n++) await page.waitForTimeout(100);
    assert(posts.length > count, what + ' sent nothing');
    return posts.at(-1);
  };
  await open(anna, wide);
  await pick();
  await below().waitFor();
  let count = posts.length;
  await page.locator('.ch-composer').getByRole('button', { name: 'Senden', exact: true }).click();
  const carried = (await posted(count, 'the file')).body;
  assert(carried.read === true && carried.file === id(70), 'sent ' + JSON.stringify(carried));
  await below().waitFor({ state: 'detached' });

  // One from before is read once she says so in its menu, which tells who reads it; and she can end it there.
  old = true;
  await open(anna, wide);
  // Under a file from her device nothing stands for good; its menu takes the message back.
  const device = page.locator('.ch-message').filter({ hasText: 'Rechnung.pdf' });
  await device.getByRole('button', { name: /^Aktionen/ }).click({ timeout: 6000 });
  assert(await device.locator('.lk-unseen').filter({ hasText: 'kann die Datei öffnen' }).count() === 0, 'a standing hint under her own file');
  await device.getByRole('button', { name: 'Zurücknehmen', exact: true }).click();
  const takeBack = page.locator('dialog').filter({ hasText: 'Nachricht zurücknehmen?' });
  await takeBack.waitFor();
  await page.keyboard.press('Escape');
  await takeBack.waitFor({ state: 'detached' });
  const menu = () => page.locator('.ch-message').filter({ hasText: 'Rechnung.pdf' }).getByRole('button', { name: /^Aktionen/ }).click();
  await menu();
  await page.getByText('Lumen lesen lassen: ' + attached).waitFor();
  count = posts.length;
  await page.getByRole('button', { name: 'Lumen lesen lassen', exact: true }).click();
  let turn = await posted(count, 'letting read');
  assert(turn.method === 'POST' && JSON.stringify(turn.body) === JSON.stringify({ kind: 'attachment', id: id(40) }), 'letting read sent ' + JSON.stringify(turn));
  await page.waitForTimeout(500);
  await menu();
  assert(await page.getByText('Lumen lesen lassen: ' + attached).count() === 0, 'the menu still offers what is done');
  count = posts.length;
  await page.getByRole('button', { name: 'Lumen nicht mehr lesen lassen' }).click();
  turn = await posted(count, 'ending');
  assert(turn.method === 'DELETE' && turn.body.kind === 'attachment', 'ending sent ' + JSON.stringify(turn));

  // Forwarding it says the same and sends `read`; where guests read along Lumen reads nothing.
  await page.waitForTimeout(500);
  await menu();
  await page.getByRole('button', { name: 'Weiterleiten', exact: true }).click();
  await page.locator('dialog').getByText(attached, { exact: true }).waitFor();
  await page.locator('dialog').getByRole('button', { name: /Küche/ }).getByText('Gäste sehen angehängte Dateien.').waitFor();
  count = posts.length;
  await page.locator('dialog').getByRole('button', { name: /Küche/ }).click();
  const gone = (await posted(count, 'forwarding')).body;
  assert(gone.read === true && gone.messages[0] === id(40), 'forwarded ' + JSON.stringify(gone));
  // A reference of hers and a file together: only the reference follows later changes, and guests see the file.
  both = true;
  await open(anna, wide);
  await menu();
  await page.getByRole('button', { name: 'Weiterleiten', exact: true }).click();
  await page.locator('dialog').getByText(said + ' Angehängte Dateien bleiben so, wie sie geschickt sind.', { exact: true }).waitFor();
  const guestRow = page.locator('dialog').getByRole('button', { name: /Küche/ });
  await guestRow.getByText('Gäste sehen angehängte Dateien.').waitFor();
  assert(await guestRow.getByText('Gäste sehen es nicht.').count() === 0, 'guests are said not to see the file');
  await shot(`breit-anhang-gemischt-${theme}`);
  both = false;
  old = false;
  guests = [{ id: id(8), name: 'Gisela' }];
  await open(anna, wide);
  await pick();
  await page.locator('.ch-composer .ch-pending').getByText(attached + ' Gäste sehen angehängte Dateien.', { exact: true }).waitFor();
  await shot(`breit-anhang-gaeste-${theme}`);
  await page.getByRole('button', { name: 'Anhang entfernen' }).click();
  guests = [];

  // --- the four themes: every view, wide and on the phone.
  const inNotes = async (size, name) => {
    lent = true;
    await page.setViewportSize(size);
    await page.goto(origin + '/?app=note');
    await page.getByText(title, { exact: true }).first().click();
    const block = page.locator('.lk-in');
    await block.locator('summary').click();
    await block.getByText('Dort lesbar').waitFor();
    await block.scrollIntoViewIfNeeded();
    assert(await page.evaluate(() => document.documentElement.dataset.theme) === theme, 'the theme did not apply in Notes');
    await shot(`${name}-notiz-${theme}`);
    return block;
  };
  for (theme of ['glass', 'graphite', 'atelier', 'midnight']) {
    lent = true; ended = false;
    await open(ben, wide);
    await readCard().click();
    await reader().getByRole('cell', { name: '12.400 €' }).waitFor();
    await shot(`breit-leser-${theme}`);
    await open(ben, narrow);
    await readCard().click();
    await reader().getByRole('cell', { name: '12.400 €' }).waitFor();
    await shot(`handy-leser-${theme}`);
    await open(anna, wide);
    await under().first().waitFor();
    await shot(`breit-absender-${theme}`);
    await page.getByRole('button', { name: 'Aus Lumen', exact: true }).first().click();
    await page.getByRole('button', { name: `${title} an die Nachricht hängen` }).click();
    await sentence().waitFor();
    assert(!(await sentence().textContent()).startsWith('„'), 'the sentence names the only thing attached');
    await shot(`breit-senden-${theme}`);
    await page.getByRole('button', { name: 'Nebenansicht schließen' }).click();
    await page.setViewportSize(narrow);
    await sentence().waitFor();
    await shot(`handy-senden-${theme}`);
    // What waits to be sent stays on the device: take it off again.
    await page.locator('.ch-pending button').click();
    await sentence().waitFor({ state: 'detached' });
    await shot(`handy-absender-${theme}`);
    await inNotes(wide, 'breit');
    await inNotes(narrow, 'handy');
    // The other ways say who reads too: to forward, to let an old one be read, and with a guest in the chat.
    for (const [size, name] of [[wide, 'breit'], [narrow, 'handy']]) {
      lent = true;
      await open(anna, size);
      await forwarding();
      await page.locator('dialog').getByText(said).waitFor();
      await shot(`${name}-weiterleiten-${theme}`);
      guests = [{ id: id(8), name: 'Gisela' }];
      await open(anna, size);
      await under().first().waitFor();
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'sideways scrolling with the longer sentence');
      await shot(`${name}-gaeste-${theme}`);
      guests = []; lent = false;
      await open(anna, size);
      await under().filter({ hasText: 'Danach gilt: ' }).waitFor();
      await shot(`${name}-erlauben-${theme}`);
    }
    lent = true; old = true; given = false;
    for (const [size, name] of [[wide, 'breit'], [narrow, 'handy']]) {
      await open(anna, size);
      await pick();
      await below().waitFor();
      await shot(`${name}-anhang-senden-${theme}`);
      await page.getByRole('button', { name: 'Anhang entfernen' }).click();
      await menu();
      await page.getByText('Lumen lesen lassen: ' + attached).waitFor();
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'sideways scrolling in the menu');
      await shot(`${name}-anhang-menue-${theme}`);
    }
    old = false;
  }

  // --- every other kind: its few facts and its words, nothing that loads or edits.
  const read = async (entry, size) => {
    await readCard().filter({ hasText: entry.name }).filter({ hasText: entry.app + ' · von Anna · hier nur lesen' }).click();
    await reader().getByRole('heading', { name: entry.name }).waitFor();
    assert(await reader().locator('img, script, input, textarea, [contenteditable]').count() === 0, entry.kind + ': the view holds a picture or a field');
    assert(await reader().getByText(/^Von Anna · /).textContent().then(line => line.includes('Stand') === !!entry.updated), entry.kind + ': when it stands');
    return reader().locator('.ch-sidebody').innerText();
  };
  const facts = {
    project_task: ['Status', 'noch offen', 'Fällig', '15.01.2027'], inbox_task: ['erledigt', '20.12.2026'],
    event: ['Beginn', '03.02.2027', 'Ende', 'Wiederholung', 'Wöchentlich', 'Intervall', '2', 'Wochentage', 'Mi', 'Anzahl', '6', 'Ort', 'Baustelle, Haupteingang', 'Teilnehmende', 'anna@test.invalid, ben@test.invalid'],
    mail: ['Von', 'Holm <info@holm.invalid>', 'An', 'Datum', '22.12.2026', 'Sehr langer Nachrichtentext wurde gekürzt.', '<img src="https://pixel.invalid/t.gif"> **kein Markdown**'],
    conversation: ['Was kostet das Dach?', 'Etwa 12 000 Euro.'], recording: ['Art', 'Aufnahme', 'Ben holt die Masse.'],
    code: ['Art', 'Werkzeug', 'Vergleiche die Angebote'], bookmark: ['Adresse', 'https://amt.example/dach', 'Öffnet um acht.'],
    household: ['Vertrag', 'Anbieter / Hersteller', 'Stadtwerk', 'V-17', 'Beginn / Kaufdatum', '01.01.2026', 'Frist / Termin', '31.03.2027'],
  };
  for (theme of ['glass', 'graphite', 'atelier', 'midnight']) {
    for (const [size, name] of [[wide, 'breit'], [narrow, 'handy']]) {
      await open(ben, size, all);
      for (const entry of kinds) {
        const words = await read(entry, size);
        for (const wanted of facts[entry.kind]) assert(words.includes(wanted), `${entry.kind}: „${wanted}“ is missing in ${words}`);
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), entry.kind + ': sideways scrolling');
        await shot(`${name}-${entry.kind}-${theme}`);
        await reader().getByRole('button', { name: 'Nebenansicht schließen' }).click();
        await reader().waitFor({ state: 'detached' });
      }
    }
  }
  theme = 'glass';
  await open(ben, wide, all);
  await readCard().filter({ hasText: 'Bauamt' }).click();
  assert(await reader().getByRole('link', { name: 'https://amt.example/dach' }).getAttribute('rel') === 'noopener noreferrer', 'the address is no safe link');
  // A thing with neither facts nor words says so.
  kinds.find(entry => entry.kind === 'conversation').words = '';
  await readCard().filter({ hasText: 'Was kostet das Dach?' }).click();
  await reader().getByText('Mehr steht nicht darin.').waitFor();

  // --- a file of Drive: the picture in the message, anything else to download, from the message's own address.
  for (theme of ['glass', 'graphite', 'atelier', 'midnight']) {
    for (const [size, name] of [[wide, 'breit'], [narrow, 'handy']]) {
      await open(ben, size, files);
      const paper = page.locator('.ch-message a.ch-file');
      await paper.getByText('2 kB · Drive · von Anna · hier nur lesen').waitFor();
      assert(await paper.getAttribute('href') === fileAt(61) && await paper.getAttribute('download') === 'Angebot Zimmerei.pdf', 'the file leads elsewhere');
      const image = page.locator('.ch-message .ch-picture img');
      await image.waitFor();
      assert(await image.getAttribute('src') === fileAt(60) + '?preview=1', 'the picture comes from elsewhere');
      await page.locator('.ch-lent').getByText('Drive · von Anna · hier nur lesen').waitFor();
      assert(await readCard().count() === 0, 'a file opens in the reading view');
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'sideways scrolling with files');
      await shot(`${name}-dateien-${theme}`);
      await page.locator('.ch-message .ch-picture').click();
      const save = page.getByRole('link', { name: 'Speichern' });
      await save.waitFor();
      assert(await save.getAttribute('href') === fileAt(60), 'saving the picture goes elsewhere');
      await shot(`${name}-datei-bild-${theme}`);
      await page.keyboard.press('Escape');
      await save.waitFor({ state: 'detached' });
      // Her own, not yet let be read: one tap here, no share in Drive.
      await open(anna, size, files);
      await page.getByRole('button', { name: 'Hier lesen lassen' }).first().waitFor();
      assert(await page.getByRole('button', { name: 'Zum Lesen freigeben' }).count() === 0, 'a file is still shared in Drive');
      await shot(`${name}-datei-absender-${theme}`);
    }
  }

  // --- „Geteiltes“ in the chat's info: asked only when opened, newest first, in pages, each entry leading to its message.
  for (theme of ['glass', 'graphite', 'atelier', 'midnight']) {
    for (const [size, name] of [[wide, 'breit'], [narrow, 'handy']]) {
      await open(ben, size, files);
      pagesAsked.length = 0;
      await page.locator('.ch-who').click();
      const list = page.locator('.ch-side .lk-in');
      await list.locator('summary').waitFor();
      assert(!pagesAsked.length, 'the list is read before it is opened');
      await list.getByText('Geteiltes').click();
      await list.getByRole('button', { name: /Protokoll\.pdf.*1\.4 MB · von Anna · / }).waitFor();
      await list.getByRole('button', { name: new RegExp(title + '.*Notes · von Anna · ') }).waitFor();
      await list.getByRole('button', { name: /^Inhalt, den du nicht sehen darfst/ }).waitFor();
      assert(await list.locator('button.lk-card').count() === 4, 'entries of the first page');
      await list.getByRole('button', { name: 'Mehr laden' }).click();
      await list.getByRole('button', { name: /Alte Liste/ }).waitFor();
      assert(await list.locator('button.lk-card').count() === 5 && await list.getByRole('button', { name: 'Mehr laden' }).count() === 0, 'the second page');
      assert(JSON.stringify(pagesAsked) === JSON.stringify([null, '3']), 'asked ' + JSON.stringify(pagesAsked));
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'sideways scrolling in the list');
      await list.scrollIntoViewIfNeeded();
      await shot(`${name}-geteiltes-${theme}`);
      if (size === wide) {
        // The jump to the old message changes what the chat shows; the list keeps the place it was read to.
        await list.getByRole('button', { name: /Alte Liste/ }).click();
        await page.waitForFunction(wanted => document.activeElement?.dataset.message === wanted, id(92));
        await page.waitForTimeout(800);
        assert(await list.locator('button.lk-card').count() === 5, 'the list went back to its first page: ' + await list.locator('button.lk-card').count());
      }
      await list.getByRole('button', { name: /Protokoll\.pdf/ }).click();
      // On the phone the side view lies over the chat and goes; beside it on a wide screen it stays.
      if (size === narrow) await page.locator('.ch-side').waitFor({ state: 'detached' });
      await page.waitForFunction(wanted => document.activeElement?.dataset.message === wanted, sentFiles.id);
    }
  }

  // --- on a phone the list is not lost by a jump out of it: „Zurück“ (of the page or of the phone) leads into it
  // again, at the same place, with the pages it had. German and English.
  for (const [words, look, back, entry, header, up] of [
    ['de', 'graphite', 'Zurück zu „Geteiltes“', 'Geteiltes', 'Zurück zur Chatliste', 'Zurück zum Chat'],
    ['en', 'atelier', 'Back to “Shared”', 'Shared', 'Back to the chat list', 'Back to the chat']]) {
    language = words; theme = look;
    const list = page.locator('.ch-side .lk-in'), body = page.locator('.ch-side .ch-sidebody'), cards = list.locator('button.lk-card');
    const pill = page.getByRole('button', { name: back, exact: true }), shut = page.locator('.ch-page[data-open=true]');
    const scrolled = () => body.evaluate(element => element.scrollTop);
    const start = async () => {
      threaded = noted = rooted = answered = false; slowList = 0;
      await open(ben, narrow, files);
      await page.locator('.ch-who').click();
      await openList();
    };
    const openList = async () => {
      await list.getByText(entry).click();
      await list.locator('button.lk-card').first().waitFor();
      await list.getByRole('button', { name: words === 'de' ? 'Mehr laden' : 'Load more' }).click();
      await list.getByRole('button', { name: /Alte Liste/ }).waitFor();
    };
    const upward = page.getByRole('button', { name: up, exact: true }), chats = page.locator('.ch-page[data-open=false]');
    // The list opened from a thread: by the composer's „+“ and the tab „Info“.
    const fromThread = async () => {
      threaded = noted = answered = false; rooted = true; slowList = 0;
      await open(ben, narrow, files);
      await page.locator('.ch-stream .ch-thread[data-thread="3"]').click();
      await upward.waitFor();
      await page.locator('.ch-composer button:has(svg.lucide-plus)').click();
      await page.locator('.ch-sidehead .ch-tab').nth(1).click();
      await openList();
    };
    const jump = async () => {
      await list.getByRole('button', { name: /Alte Liste/ }).scrollIntoViewIfNeeded();
      const at = await scrolled();
      await list.getByRole('button', { name: /Alte Liste/ }).click();
      await page.locator('.ch-side').waitFor({ state: 'detached' });
      await page.waitForFunction(wanted => document.activeElement?.dataset.message === wanted, id(92));
      return at;
    };
    const inList = async (at, what) => {
      await cards.first().waitFor({ timeout: 4000 });
      assert(await cards.count() === 5, what + ': the pages are gone: ' + await cards.count());
      await page.waitForTimeout(400);
      assert(Math.abs(await scrolled() - at) <= 2, what + ': not at the same place: ' + at + ' -> ' + await scrolled());
      assert(!await pill.count(), what + ': the way back still stands there');
    };

    await start();
    let at = await jump();
    assert(at > 0, 'the case does not scroll the list, so it proves nothing about its place');
    await shot(`handy-zurueck-knopf-${words}-${look}`);
    // Shown at once from what was read: the server answers slowly from here on.
    slowList = 4000;
    await pill.click();
    await inList(at, 'by the button');
    assert(await list.locator('.lk-card:focus').count() === 1, 'the focus is not on the entry she left from');
    await shot(`handy-zurueck-liste-${words}-${look}`);
    slowList = 0;
    at = await jump();
    await page.goBack();
    await inList(at, 'by „Zurück“ of the phone');
    // From the list, „Zurück“ leads on as before: out of the chat to the chat list.
    await page.goBack();
    await page.locator('.ch-page[data-open=false]').waitFor({ timeout: 4000 });

    // The header's way to the chat list still leads there, in one tap.
    await start(); await jump();
    await page.getByRole('button', { name: header, exact: true }).click();
    await page.locator('.ch-page[data-open=false]').waitFor({ timeout: 4000 });
    await page.waitForTimeout(600);
    assert(await page.locator('.ch-page[data-open=false]').count() === 1 && !await pill.count(), 'the chat came back');

    // The head's button brings the same list; „Zurück“ then has nothing left over.
    await start(); at = await jump();
    await page.locator('.ch-who').click();
    await inList(at, 'by the head of the chat');
    await page.locator('.ch-sidehead .ch-close').click();
    await page.goBack();
    await page.locator('.ch-page[data-open=false]').waitFor({ timeout: 4000 });

    // Read beside what she jumped to: „Zurück“ closes that first, then leads into the list.
    await start(); noted = true; at = await jump();
    await page.locator('[data-message="' + id(92) + '"] button.lk-card').click();
    await reader().getByRole('heading', { name: title }).waitFor();
    await page.goBack();
    await reader().waitFor({ state: 'detached' });
    await page.waitForTimeout(400);
    assert(await pill.count() === 1 && !await page.locator('.ch-side').count(), 'closing what she read left the message');
    await page.goBack();
    await inList(at, 'after reading');

    // What she jumped to stands in a thread: one „Zurück“ of the phone leads into the list all the same.
    await start(); threaded = true; at = await jump();
    await page.getByRole('button', { name: up, exact: true }).waitFor();
    await page.goBack();
    await inList(at, 'out of a thread');
    // The thread's own button leads to the chat, and from there the way back is still offered.
    at = await jump();
    await page.getByRole('button', { name: up, exact: true }).click();
    await page.getByRole('button', { name: up, exact: true }).waitFor({ state: 'detached' });
    await page.waitForTimeout(400);
    assert(await pill.count() === 1, 'no way back after leaving the thread');
    await pill.click();
    await inList(at, 'after leaving the thread');

    // Loaded anew while away: nothing is left to go back to, and no step of history stands empty.
    await start(); await jump();
    await page.reload();
    await page.locator('.ch-head').waitFor();
    await page.waitForTimeout(600);
    assert(await shut.count() === 1 && !await pill.count(), 'a way back to nothing');
    await page.goBack();
    await page.locator('.ch-page[data-open=false]').waitFor({ timeout: 4000 });

    // A thread opened at what she jumped to: the button leads into the list in one tap, and after the next jump one
    // „Zurück“ does.
    await start(); answered = true; at = await jump();
    await page.locator('.ch-stream .ch-thread[data-thread="2"]').click();
    await upward.waitFor();
    await pill.click();
    await inList(at, 'by the button over a thread');
    at = await jump();
    await page.goBack();
    await inList(at, 'again after that thread');
    await page.goBack();
    await chats.waitFor({ timeout: 4000 });

    // Out of a thread to an entry outside it: she lands there and stays, and „Zurück“ leads into the list.
    await fromThread(); at = await jump();
    await page.waitForTimeout(600);
    assert(!await page.locator('.ch-side').count() && !await upward.count() && await pill.count() === 1, 'out of a thread: the list came back by itself, or the thread stayed');
    await page.goBack();
    await inList(at, 'after a jump out of a thread');
    await page.goBack();
    await chats.waitFor({ timeout: 4000 });
    await fromThread(); await jump();
    await page.getByRole('button', { name: header, exact: true }).click();
    await chats.waitFor({ timeout: 4000 });
    await page.waitForTimeout(600);
    assert(await chats.count() === 1 && !await pill.count(), 'the chat came back after a jump out of a thread');
    // To an entry in the open thread: the thread stays, one „Zurück“ leads into the list, the next to the chat list.
    const within = async () => {
      await fromThread();
      await list.getByRole('button', { name: /Protokoll\.pdf/ }).click();
      await page.locator('.ch-side').waitFor({ state: 'detached' });
      await page.waitForFunction(wanted => document.activeElement?.dataset.message === wanted, sentFiles.id);
      await page.waitForTimeout(400);
      assert(await upward.count() === 1, 'the thread of the entry closed');
    };
    await within();
    await page.goBack();
    await cards.first().waitFor({ timeout: 4000 });
    await page.waitForTimeout(400);
    assert(await cards.count() === 5 && !await upward.count(), 'within a thread: not back in the list');
    await page.goBack();
    await chats.waitFor({ timeout: 4000 });
    // Something else beside the chat ends the waiting; the thread's own button still leaves it.
    await within();
    await page.locator('.ch-head button[aria-controls=ch-side]').last().click();
    await page.locator('#ch-side .ch-close').click();
    await upward.click();
    await upward.waitFor({ state: 'detached', timeout: 4000 });
  }
  language = 'de'; theme = 'glass';

  // At her own reference in that list: who does not see it, so that what she ended is told apart.
  await open(anna, wide, files);
  await page.locator('.ch-who').click();
  await page.locator('.ch-side .lk-in').getByText('Geteiltes').click();
  await page.locator('.ch-side .lk-in').getByRole('button', { name: /Notes · von Anna · .*Freigabe beendet\. Ben sieht über diesen Verweis nichts\./ }).waitFor({ timeout: 6000 });
  await page.locator('.ch-side .lk-in').getByRole('button', { name: /Nie geteilt.*Nicht freigegeben\. Ben sieht über diesen Verweis nichts\./ }).waitFor();

  // In a window of Lumen Desktop a locked entry may only lack that window's right, and says so as its card does.
  await open(ben, wide, files);
  me = { ...ben, desktop_app: 'chat', capabilities: ['chat'] };
  await page.goto(origin + '/?app=chat&presentation=desktop&chat=' + files.id);
  await page.locator('.ch-who').click();
  await page.locator('.ch-side .lk-in').getByText('Geteiltes').click();
  await page.locator('.ch-side .lk-in').getByRole('button', { name: /^In diesem Fenster nicht zu sehen/ }).waitFor();

  // --- in its own app it is ended too.
  theme = 'glass';
  await open(anna, wide);
  const block = await inNotes(wide, 'breit');
  await block.getByRole('button', { name: 'Nicht mehr lesen lassen' }).click();
  await block.getByText('Dort lesbar').waitFor({ state: 'detached' });
  assert(posts.at(-1).method === 'DELETE' && posts.at(-1).body.id === note, 'ending from Notes sent ' + JSON.stringify(posts.at(-1)));

  // --- the words in English.
  language = 'en'; lent = true;
  await open(ben, wide);
  await readCard().filter({ hasText: 'Notes · from Anna · read only here' }).click();
  await reader().getByText(/^From Anna · as of today \d\d:\d\d.* · read only$/).waitFor();
  await open(anna, wide);
  await page.getByRole('button', { name: 'Stop letting them read it' }).waitFor();
  assert(await page.locator('.ch-message').getByText('Everyone in the chat and their Lumen can read it').count() === 0, 'a standing sentence under her own message');

  assert(!errors.length, errors.join('\n'));
}
