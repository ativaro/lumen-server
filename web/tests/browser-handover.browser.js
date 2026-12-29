async (page, screenshot) => {
  // The browser she signs in with herself (`browser-view.tsx`), against a stand-in for the server as the contract says:
  // nothing before „Browser öffnen“, one request at a time and none while the page is hidden, what she does with mouse,
  // keys and finger arrives as said there, the page's own messages, a new start, 404, 409, a lost connection, „Fertig“ and
  // „Nicht jetzt“; no password field and no form. 1440 and 390, Atelier and Mitternacht, German and English.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [];
  page.on('pageerror', e => errors.push(e.message));
  page.on('console', m => { if (/Content Security Policy/.test(m.text())) errors.push(m.text()); });

  const words = {
    de: { chat: 'Lumen öffnen', open: 'Browser öffnen', later: 'Nicht jetzt', done: 'Fertig – Lumen darf weitermachen', picture: 'Bild der geöffneten Seite', field: 'Text für die Seite', insert: 'Einsetzen', back: 'Zurück', tab: 'Tab', del: 'Zeichen löschen', enter: 'Enter', show: 'Wert anzeigen', hide: 'Wert verbergen', close: 'Schließen', retry: 'Erneut versuchen', cancel: 'Abbrechen', reply: 'Antwort für die Seite',
      allowed: 'Erlaubt. Der Auftrag geht weiter.', declined: 'Abgelehnt.', gone: 'Diese Frage ist nicht mehr offen.', fresh: 'Der Browser wurde neu gestartet. Die Seite ist wieder am Anfang.', offline: 'Keine Verbindung zum Server. Bitte prüfe deine Netzwerkverbindung.', help: 'Tippe im Bild auf ein Feld, schreib oben und tippe auf Einsetzen. Zum Ziehen kurz halten.', picturesOnly: 'Die Seite kommt hier nur als Bild an: Eine Sprachausgabe kann nicht vorlesen, was auf ihr steht. Tab geht an die Seite. Mit Umschalt+Tab oder Escape kommst du hinaus.' },
    en: { chat: 'Open Lumen', open: 'Open browser', later: 'Not now', done: 'Done – Lumen may continue', picture: 'Picture of the open page', field: 'Text for the page', insert: 'Insert', back: 'Back', tab: 'Tab', del: 'Delete character', enter: 'Enter', show: 'Show value', hide: 'Hide value', close: 'Close', retry: 'Try again', cancel: 'Cancel', reply: 'Answer for the page',
      allowed: 'Allowed. The task continues.', declined: 'Declined.', gone: 'This question is no longer open.', fresh: 'The browser was restarted. The page is back at the start.', offline: 'No connection to the server. Please check your network connection.', help: 'Tap a field in the picture, type above and tap Insert. To drag, hold briefly.', picturesOnly: 'The page arrives here only as a picture: a screen reader cannot read out what is on it.' },
  };

  // The page of the stand-in: a picture of a sign-in, made at the size that was asked for.
  const maker = await page.context().browser().newContext({ deviceScaleFactor: 2 });
  const portal = await maker.newPage();
  await portal.setContent('<body style="margin:0;font:16px sans-serif;background:#f4f6f8;color:#1c2733"><header style="background:#0a5c8a;color:#fff;padding:16px 24px;font-size:20px">Kundenportal</header><main style="max-width:360px;margin:32px auto;padding:0 16px"><h1 style="font-size:22px">Anmelden</h1><p>Kundennummer<br><input style="width:100%;box-sizing:border-box;padding:10px" value="48213"></p><p>Passwort<br><input type="password" style="width:100%;box-sizing:border-box;padding:10px"></p><p><button style="background:#0a5c8a;color:#fff;border:0;padding:12px 20px">Anmelden</button></p><p><input type="range" style="width:100%"></p></main>');
  const pictures = new Map();
  async function picture(width, height, scale) {
    const key = [width, height, scale].join();
    if (!pictures.has(key)) {
      await portal.setViewportSize({ width, height });
      pictures.set(key, (await portal.screenshot({ type: 'jpeg', quality: 60, scale: scale === 2 ? 'device' : 'css' })).toString('base64'));
    }
    return pictures.get(key);
  }

  // The contract: each thing with exactly its fields, whole numbers, known names.
  const fields = { look: 'height,scale,width', mouse: 'height,phase,width,x,y', wheel: 'dx,dy,height,width,x,y', text: 'text', key: 'key,shift', back: '', dialog: 'accept,text', close: '' };
  function contract(body) {
    const have = Object.keys(body).filter(name => name !== 'do').sort().join(), whole = (...names) => names.every(name => Number.isInteger(body[name]));
    if (!(body.do in fields) || have !== fields[body.do]) return 'fields';
    if (body.do === 'look' && !(whole('width', 'height') && [1, 2].includes(body.scale))) return 'size';
    if ((body.do === 'mouse' || body.do === 'wheel') && !(whole('x', 'y') && body.x >= 0 && body.y >= 0)) return 'point';
    if (body.do === 'wheel' && !whole('dx', 'dy')) return 'delta';
    if ((body.do === 'mouse' || body.do === 'wheel') && !whole('width', 'height')) return 'size of the picture';
    if (body.do === 'mouse' && !['down', 'move', 'up'].includes(body.phase)) return 'phase';
    if (body.do === 'key' && !(/^(Enter|Tab|Backspace|Delete|Escape|ArrowUp|ArrowDown|ArrowLeft|ArrowRight|Home|End|PageUp|PageDown)$/.test(body.key) && typeof body.shift === 'boolean')) return 'key';
    if (body.do === 'dialog' && !(typeof body.accept === 'boolean' && typeof body.text === 'string')) return 'dialog';
  }

  const chat = '60000000-0000-4000-8000-000000000001', task = '90000000-0000-4000-8000-000000000001';
  const person = (id, name) => ({ id: '40000000-0000-4000-8000-00000000000' + id, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + id, admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben'), names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const head = { id: chat, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, members: [anna, ben].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0 })) };
  const now = Date.now(), at = seq => new Date(now - (30 - seq) * 60000).toISOString();
  const messages = [{ id: '70000000-0000-4000-8000-000000000001', seq: 1, sender: ben.id, text: 'Lädst du die Stromrechnung?', note: null, about: null, created: at(1) }];
  // As the server writes it: its texts in her language, the word on the button as it stands in the contract.
  const card = lang => ({ id: 'ask1', title: lang === 'de' ? 'Lumen braucht deine Anmeldung' : 'Lumen needs your sign-in',
    body: lang === 'de' ? 'Melde dich beim Kundenportal an, damit ich die Rechnung laden kann.' : 'Sign in to the customer portal so that I can fetch the bill.',
    lines: [{ label: lang === 'de' ? 'Adresse' : 'Address', text: 'https://kunde.example.ch/login' }, { label: 'Browser', field: { at: 0, name: 'browser', type: 'browser', label: lang === 'de' ? 'Browser öffnen' : 'Open browser' } }] });

  const server = {};
  const reset = () => Object.assign(server, { open: true, delay: 20, fail: null, fresh: true, dialog: null, title: 'Anmelden – Kundenportal', loading: false, noImage: false, host: 'kunde.example.ch', answerFails: false, zoom: 1, size: null, calls: [], running: 0, most: 0, bad: [] });
  reset();
  await page.addInitScript(() => {
    const query = new URLSearchParams(location.search);
    localStorage.setItem('lumen-language', query.get('lang') || 'de');
    if (query.get('theme')) localStorage.setItem('lumen-appearance', query.get('theme'));
    if (query.get('dpr')) Object.defineProperty(window, 'devicePixelRatio', { configurable: true, get: () => Number(query.get('dpr')) });
    Object.defineProperty(Document.prototype, 'hidden', { configurable: true, get: () => !!window.__hidden });
  });
  // The pictures arrive as the product allows them: its policy lets no data: address show a picture (deploy/Caddyfile).
  await page.route(url => url.origin === origin && url.pathname === '/', async route => {
    const response = await route.fetch();
    await route.fulfill({ response, headers: { ...response.headers(), 'content-security-policy': "img-src 'self' blob:" } });
  });
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const send = (json, status = 200) => route.fulfill({ status, json });
    const lang = new URL(page.url()).searchParams.get('lang') || 'de', theme = new URL(page.url()).searchParams.get('theme') || 'atelier';
    if (path === '/api/tasks/' + task + '/approvals/tool/ask1/browser' && method === 'POST') {
      const body = request.postDataJSON(), wrong = contract(body);
      server.calls.push(body);
      if (wrong) server.bad.push(wrong + ' ' + JSON.stringify(body));
      server.most = Math.max(server.most, ++server.running);
      await new Promise(done => setTimeout(done, server.delay));
      let answer = null;
      if ((!server.fail || server.fail.looksOnly && body.do !== 'look') && body.do !== 'close') {
        if (body.do === 'look') server.size = body;
        if (body.do === 'dialog') server.dialog = null;
        const { width, height, scale } = server.size, zoom = server.zoom, fresh = server.fresh;
        server.fresh = false;
        answer = { image: server.noImage ? '' : await picture(width * zoom, height * zoom, scale), width: width * zoom, height: height * zoom, host: server.host, title: server.title, loading: server.loading, fresh, dialog: server.dialog };
      }
      server.running--;
      if (server.fail === 'offline') return route.abort('connectionfailed');
      if (server.fail && !(server.fail.looksOnly && body.do !== 'look')) return send({ detail: server.fail.detail }, server.fail.status);
      if (body.do === 'close') { server.fresh = true; return send({ closed: true }); }
      return send(answer);
    }
    if (path === '/api/tasks/' + task + '/approvals/tool/ask1' && method === 'POST') {
      const body = request.postDataJSON();
      server.calls.push({ do: 'answer', ...body });
      if (server.answerFails) return send({ detail: 'Diese Anfrage ist schon entschieden.' }, 409);
      server.open = false;
      return send({ state: body.allow ? 'queued' : 'declined' });
    }
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [{ ...head, unread: 0, last: messages.at(-1) }], names });
    if (path === '/api/chats/' + chat && method === 'GET') return send({ ...head, admin: false, messages, marks: [], reactions: [], links: [], names, pins: [], older: false, more: false,
      runs: [{ task, key: 'r1', message: null, created: at(20), state: 'waiting_approval', steps: 0, waiting: 0, question: 'Lade die Stromrechnung vom Kundenportal.' }] });
    if (path === '/api/tasks/' + task + '/tool-approvals') return send(server.open ? [card(lang)] : []);
    if (path === '/api/chats/' + chat + '/read') return send({});
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: lang, appearance: theme }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (path === '/api/calendar/overview') return send([]);
    if (path === '/api/calendar/search') return send({ items: [], next: null, total: 0, complete: true });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/acts', '/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions'].includes(path)) return send([]);
    return send({});
  });

  const sorted = row => Object.fromEntries(Object.entries(row).sort());
  // What she did, without the size of the picture it came from (checked on its own below).
  const acted = from => server.calls.slice(from).filter(call => call.do !== 'look')
    .map(call => call.do === 'mouse' || call.do === 'wheel' ? (({ width, height, ...done }) => done)(call) : call);
  const sizes = from => [...new Set(server.calls.slice(from).filter(call => call.do === 'mouse' || call.do === 'wheel').map(call => call.width + 'x' + call.height))].join();
  async function until(check, label) {
    for (let i = 0; i < 100; i++) { if (await check()) return; await page.waitForTimeout(50); }
    throw Error('did not happen: ' + label + ' ' + JSON.stringify(server.calls.slice(-8)));
  }
  /** Exactly these things arrive, in this order, apart from the looks. */
  async function arrives(from, expected, label) {
    await until(() => acted(from).length >= expected.length, label);
    await page.waitForTimeout(150);
    assert(JSON.stringify(acted(from).map(sorted)) === JSON.stringify(expected.map(sorted)), label + ': ' + JSON.stringify(acted(from)));
  }
  const quiet = async (label, time = 2300) => { const before = server.calls.length; await page.waitForTimeout(time); assert(server.calls.length === before, label + ': ' + JSON.stringify(server.calls.slice(before))); };

  const card_ = () => page.locator('.approval-card');
  const view = () => page.locator('dialog.browser-view');
  async function visit(size, lang, theme, extra = '') {
    reset();
    await page.setViewportSize(size);
    await page.goto(origin + '/?app=chat&chat=' + chat + '&theme=' + theme + '&lang=' + lang + extra);
    await page.getByRole('button', { name: words[lang].chat }).click();
    await card_().getByRole('button', { name: words[lang].open, exact: true }).waitFor();
  }
  async function enter(lang) {
    await card_().getByRole('button', { name: words[lang].open, exact: true }).click();
    await view().getByRole('heading', { name: 'kunde.example.ch' }).waitFor();
    await view().getByRole('img', { name: words[lang].picture }).waitFor();
  }
  const button = name => view().getByRole('button', { name, exact: true });
  const checks = [];

  // ---- Desktop: the card, one request at a time, mouse and keys.
  {
    const w = words.de, desk = { width: 1440, height: 900 };
    await visit(desk, 'de', 'atelier');
    assert((await card_().innerText()).includes('Adresse: https://kunde.example.ch/login'), 'the card says the address');
    for (const name of ['Erlauben', 'Antwort senden']) assert(await card_().getByRole('button', { name }).count() === 0, 'no ' + name + ' on a browser card');
    assert(await card_().locator('form, input').count() === 0, 'no form and no field on the card');
    await quiet('nothing is sent before „Browser öffnen“', 1500);
    await enter('de');
    const canvas = view().getByRole('img', { name: w.picture }), shown = await canvas.boundingBox(), first = server.calls[0];
    assert(await view().evaluate(el => el.matches(':modal')), 'a modal dialog');
    assert(first.do === 'look' && first.scale === 1 && Math.abs(first.width - shown.width) <= 1 && Math.abs(first.height - shown.height) <= 1, 'the look asks for the size of the picture: ' + JSON.stringify([first, shown]));
    assert(shown.width > 900 && shown.height > 500, 'the picture gets the room: ' + JSON.stringify(shown));
    assert(await view().getByRole('heading', { name: 'kunde.example.ch' }).evaluate(el => parseFloat(getComputedStyle(el).fontSize) >= 22), 'the computer name is large');
    assert((await view().innerText()).includes('Anmelden – Kundenportal'), 'and the title of the page');
    assert(await view().getByText(w.help, { exact: true }).isVisible(), 'how the picture is operated is said');
    // A screen reader is told the truth about the picture.
    const told = await view().evaluate(el => document.getElementById(el.getAttribute('aria-describedby'))?.textContent);
    assert(told === w.picturesOnly, 'the sentence for the screen reader: ' + told);

    // A new picture every second, never two requests at once, also when an answer takes longer than a second.
    let before = server.calls.length;
    await page.waitForTimeout(2500);
    assert(server.calls.length - before >= 2 && server.calls.slice(before).every(call => call.do === 'look'), 'a look each second: ' + (server.calls.length - before));
    server.delay = 1500;
    await page.waitForTimeout(3500);
    assert(server.most === 1, 'never two at once: ' + server.most);
    server.delay = 20;
    await page.evaluate(() => { window.__hidden = true; document.dispatchEvent(new Event('visibilitychange')); });
    await page.waitForTimeout(1700);
    await quiet('nothing while the page is hidden');
    before = server.calls.length;
    await page.evaluate(() => { window.__hidden = false; document.dispatchEvent(new Event('visibilitychange')); });
    await until(() => server.calls.length > before, 'looks again once she is back');

    // Mouse: down, move, up at the point of the page under the pointer; moves waiting behind a request become one.
    let from = server.calls.length;
    await canvas.click({ position: { x: 100, y: 50 } });
    await arrives(from, [{ do: 'mouse', phase: 'down', x: 100, y: 50 }, { do: 'mouse', phase: 'up', x: 100, y: 50 }], 'a click');
    assert(sizes(from) === first.width + 'x' + first.height, 'with the size of the picture: ' + sizes(from));
    server.delay = 300;
    from = server.calls.length;
    const box = await canvas.boundingBox();
    await page.mouse.move(box.x + 20, box.y + 30);
    await page.mouse.down();
    for (let i = 1; i <= 20; i++) await page.mouse.move(box.x + 20 + i * 10, box.y + 30);
    await page.mouse.up();
    await until(() => acted(from).at(-1)?.phase === 'up', 'the drag arrives');
    const drag = acted(from), moves = drag.slice(1, -1);
    assert(drag[0].phase === 'down' && drag[0].x === 20 && drag.at(-1).x === 220 && drag.at(-1).y === 30, 'the drag from and to: ' + JSON.stringify(drag));
    assert(moves.length >= 1 && moves.length < 6 && moves.every(move => move.phase === 'move') && moves.at(-1).x === 220, 'waiting moves become one: ' + JSON.stringify(drag));
    // The wheel rolls the page there and not Lumen behind it; turns that wait are added up.
    from = server.calls.length;
    await page.mouse.move(box.x + 200, box.y + 200);
    for (let i = 0; i < 5; i++) await page.mouse.wheel(0, 100);
    await page.waitForTimeout(1200);
    const turns = acted(from);
    assert(turns.length >= 1 && turns.length < 5 && turns.every(turn => turn.do === 'wheel' && turn.x === 200 && turn.y === 200 && turn.dx === 0) && turns.reduce((sum, turn) => sum + turn.dy, 0) === 500, 'the wheel: ' + JSON.stringify(turns));
    server.delay = 20;
    // A page the server shows at another size: the point is taken in the page's own pixels.
    server.zoom = 2;
    await until(() => canvas.evaluate((el, width) => el.width === width, first.width * 2), 'the wider picture');
    from = server.calls.length;
    await canvas.click({ position: { x: 100, y: 50 } });
    await arrives(from, [{ do: 'mouse', phase: 'down', x: 200, y: 100 }, { do: 'mouse', phase: 'up', x: 200, y: 100 }], 'a click into a page of another size');
    assert(sizes(from) === first.width * 2 + 'x' + first.height * 2, 'the size of the picture she saw: ' + sizes(from));
    server.zoom = 1;
    await until(() => canvas.evaluate((el, width) => el.width === width, first.width), 'the picture as before');

    // Keys on the picture go to the page, Tab too; Shift+Tab and Escape stay hers, so she can always leave it.
    const field = view().getByRole('textbox', { name: w.field });
    await canvas.focus();
    from = server.calls.length;
    for (const key of ['ArrowDown', 'PageDown', 'Home', 'Backspace', 'Delete', 'Shift+ArrowUp']) await page.keyboard.press(key);
    await arrives(from, [['ArrowDown'], ['PageDown'], ['Home'], ['Backspace'], ['Delete'], ['ArrowUp', true]].map(([key, shift]) => ({ do: 'key', key, shift: !!shift })), 'keys on the picture');
    from = server.calls.length;
    await page.keyboard.press('Tab');
    await arrives(from, [{ do: 'key', key: 'Tab', shift: false }], 'Tab on the picture goes to the page');
    assert(await canvas.evaluate(el => el === document.activeElement), 'and the picture keeps the focus');
    await page.keyboard.press('Shift+Tab');
    assert(!await canvas.evaluate(el => el === document.activeElement), 'Shift+Tab leaves the picture');
    from = server.calls.length;
    // A letter typed on the picture lands in the covered field, not on the way at once.
    await canvas.focus();
    await page.keyboard.press('a');
    assert(await field.inputValue() === 'a' && await field.evaluate(el => el === document.activeElement), 'typing on the picture goes to the field');
    await arrives(from, [], 'nothing sent by a letter');
    // Pasting on the picture goes into the field as well.
    await field.fill('');
    await canvas.focus();
    await page.keyboard.press('Control+v');
    assert(await field.evaluate(el => el === document.activeElement), 'paste on the picture goes to the field');
    await field.fill('');

    // The field: covered, no password field, no form, nothing a password manager or the keyboard may keep.
    assert(await field.evaluate(el => [el.type, el.autocomplete, el.spellcheck, el.getAttribute('autocapitalize'), el.form].join()) === 'text,off,false,none,', 'the field: ' + await field.evaluate(el => el.outerHTML));
    assert(await page.locator('input[type=password]').count() === 0 && await view().locator('form').count() === 0, 'no password field, no form');
    const covered = () => field.evaluate(el => getComputedStyle(el).webkitTextSecurity);
    assert(await covered() === 'disc', 'covered');
    await button(w.show).click();
    assert(await covered() === 'none', 'shown');
    await button(w.hide).click();
    assert(await covered() === 'disc', 'covered again');

    // What she typed goes into the field it was typed for: before a press in the picture moves the focus, and with Tab.
    await field.fill('anna');
    from = server.calls.length;
    await canvas.click({ position: { x: 100, y: 50 } });
    await field.fill('sesam');
    await field.press('Tab');
    await arrives(from, [{ do: 'text', text: 'anna' }, { do: 'mouse', phase: 'down', x: 100, y: 50 }, { do: 'mouse', phase: 'up', x: 100, y: 50 },
      { do: 'text', text: 'sesam' }, { do: 'key', key: 'Tab', shift: false }], 'typed, pressed in the picture, typed on');
    assert(await field.evaluate(el => el === document.activeElement) && await field.inputValue() === '', 'Tab in the field stays there for the next words');
    const mark = 'geheim-MARKE-7';
    await field.fill(mark);
    from = server.calls.length;
    await field.press('Enter');
    await arrives(from, [{ do: 'text', text: mark }, { do: 'key', key: 'Enter', shift: false }], 'Enter in the field: the words, then Enter');
    assert(await field.inputValue() === '' && !(await page.evaluate(() => document.documentElement.outerHTML)).includes(mark), 'the words are gone from the page');
    from = server.calls.length;
    await field.fill('48213'); await button(w.insert).click();
    await field.fill('anna'); await button(w.tab).click();
    await button(w.enter).click(); await button(w.del).click(); await button(w.back).click();
    await field.press('Enter');
    await arrives(from, [{ do: 'text', text: '48213' }, { do: 'text', text: 'anna' }, { do: 'key', key: 'Tab', shift: false }, { do: 'key', key: 'Enter', shift: false },
      { do: 'key', key: 'Backspace', shift: false }, { do: 'back' }, { do: 'key', key: 'Enter', shift: false }], 'the row of keys');

    // The page's own messages: shown as its words, the rest waits.
    server.dialog = { kind: 'confirm', text: 'Wirklich <b>abschicken</b>?' };
    const asks = view().getByRole('alertdialog');
    await asks.waitFor();
    assert((await asks.innerText()).includes('Wirklich <b>abschicken</b>?') && await field.isDisabled() && await button(w.enter).isDisabled(), 'the message of the page');
    from = server.calls.length;
    await canvas.click({ position: { x: 5, y: 5 }, force: true });
    await arrives(from, [], 'the picture is covered meanwhile');
    await asks.getByRole('button', { name: w.cancel }).click();
    await arrives(from, [{ do: 'dialog', accept: false, text: '' }], 'dismissed');
    await asks.waitFor({ state: 'detached' });
    server.dialog = { kind: 'prompt', text: 'Code aus deiner App?' };
    await asks.waitFor();
    from = server.calls.length;
    await asks.getByRole('textbox', { name: w.reply }).fill('123456');
    await asks.getByRole('textbox', { name: w.reply }).press('Enter');
    await arrives(from, [{ do: 'dialog', accept: true, text: '123456' }], 'answered');
    server.dialog = { kind: 'alert', text: 'Willkommen' };
    await asks.waitFor();
    assert(await asks.getByRole('button').count() === 1, 'an alert has only OK');
    from = server.calls.length;
    await page.keyboard.press('Enter');
    await arrives(from, [{ do: 'dialog', accept: true, text: '' }], 'OK has the focus');

    // A page on another host of which there is no picture: the one before does not stay under the new name.
    const blank = () => canvas.evaluate(el => el.getContext('2d').getImageData(0, 0, el.width, el.height).data.every(value => value === 0));
    assert(!await blank(), 'a picture is drawn');
    Object.assign(server, { noImage: true, host: 'fremd.example.ch' });
    await view().getByRole('heading', { name: 'fremd.example.ch' }).waitFor();
    assert(await blank(), 'no picture of another page under this name');
    Object.assign(server, { noImage: false, host: 'kunde.example.ch' });
    await view().getByRole('heading', { name: 'kunde.example.ch' }).waitFor();

    // A browser that started anew is said.
    server.fresh = true;
    await view().getByText(w.fresh).waitFor();
    await page.waitForTimeout(1500);
    assert(await view().getByText(w.fresh).isVisible(), 'and stays said');
    await screenshot?.('restarted');
    // The line goes with her next press: the picture must not move between her finger going down and up.
    const at = await view().getByRole('img', { name: w.picture }).boundingBox();
    from = server.calls.length;
    await page.mouse.move(at.x + at.width / 2, at.y + at.height / 2);
    await page.mouse.down();
    await view().getByText(w.fresh).waitFor({ state: 'detached' });
    await page.mouse.up();
    await until(() => acted(from).length >= 2, 'down and up');
    assert(acted(from)[0].x === acted(from)[1].x && acted(from)[0].y === acted(from)[1].y, 'pressed and let go at one point: ' + JSON.stringify(acted(from)));

    // 409: the server's sentence, no asking again until she says so.
    server.fail = { status: 409, detail: 'Der Browser läuft gerade nicht.' };
    await view().getByRole('alert').getByText('Der Browser läuft gerade nicht.').waitFor();
    await quiet('409 is not asked again each second');
    server.fail = null;
    before = server.calls.length;
    await button(w.retry).click();
    await view().getByRole('alert').waitFor({ state: 'detached' });
    assert(server.calls.length > before, 'asked again');

    // A lost connection: said, asked again by itself; what she did meanwhile is not done later, her words stay.
    const high = server.size.height;
    server.fail = 'offline';
    await view().getByRole('alert').getByText(w.offline).waitFor();
    const failing = server.calls.length;
    await until(() => server.calls.length > failing, 'a look while the line shows');
    assert(server.calls.at(-1).height === high, 'a line over the picture does not resize the page: ' + server.calls.at(-1).height + ' ' + high);
    server.delay = 300;
    from = server.calls.length;
    await field.fill('behalten');
    await field.press('Enter');
    await page.waitForTimeout(1000);
    assert(acted(from).every(call => call.do === 'text') && await field.inputValue() === 'behalten', 'her words come back: ' + JSON.stringify(acted(from)));
    server.delay = 20;
    server.fail = null;
    from = server.calls.length;
    await view().getByRole('alert').waitFor({ state: 'detached' });
    await arrives(from, [], 'nothing is replayed');
    await field.fill('');

    // Put away with Escape or ×: nothing more is asked, the card and the chat stay; opened again it goes on.
    await page.keyboard.press('Escape');
    await view().waitFor({ state: 'detached' });
    await quiet('nothing while it is closed');
    assert(await card_().isVisible(), 'the card stays');
    await enter('de');
    await button(w.close).click();
    await view().waitFor({ state: 'detached' });
    await enter('de');
    assert(await view().getByText(w.fresh).count() === 0, 'the browser was still there');

    // Gone elsewhere: 404.
    server.fail = { status: 404, detail: 'Nicht gefunden.' };
    await view().getByRole('alert').getByText(w.gone).waitFor();
    await quiet('404 ends the asking');
    assert(await button(w.retry).count() === 0, 'nothing to retry');
    server.fail = null;
    await button(w.close).click();

    // „Fertig“ is her yes without values; no look follows.
    await visit(desk, 'de', 'atelier');
    await enter('de');
    from = server.calls.length;
    const password = view().getByRole('textbox', { name: w.field });
    // Words still in the field go to the page first: she sees them there before her yes.
    await password.fill('noch-offen');
    await button(w.done).click();
    await arrives(from, [{ do: 'text', text: 'noch-offen' }], 'the words first, no yes yet');
    assert(await view().count() === 1 && await password.inputValue() === '', 'the dialog stays and the words are on the page');
    from = server.calls.length;
    server.delay = 400;
    await password.fill('letzte-ziffer');
    await password.press('Enter');
    await button(w.done).click();
    await page.getByText(w.allowed).waitFor();
    const last = acted(from);
    assert(last.map(call => call.do).join() === 'text,key,answer' && last.at(-1).allow === true && !('values' in last.at(-1)), 'what she did first, then her yes: ' + JSON.stringify(last));
    assert(await view().count() === 0, 'the dialog is gone');
    await quiet('nothing after „Fertig“');

    // „Nicht jetzt“ closes the browser first, after the request under way, then declines.
    await visit(desk, 'de', 'atelier');
    await enter('de');
    server.delay = 800;
    await until(() => server.running === 1, 'a look under way');
    from = server.calls.length;
    await view().getByRole('button', { name: w.later, exact: true }).click();
    await page.getByText(w.declined).waitFor();
    assert(acted(from).map(call => call.do).join() === 'close,answer' && acted(from).at(-1).allow === false && server.most === 1, 'close, then no: ' + JSON.stringify(acted(from)));
    assert(server.calls.at(-2).do === 'close', 'no look between or after: ' + JSON.stringify(server.calls.slice(-3)));
    await quiet('nothing after „Nicht jetzt“');
    // The look under way fails while she says „Nicht jetzt“: the browser is closed all the same.
    await visit(desk, 'de', 'atelier');
    await enter('de');
    Object.assign(server, { delay: 800, fail: { status: 409, detail: 'Der Browser läuft gerade nicht.', looksOnly: true } });
    await until(() => server.running === 1, 'a look under way that will fail');
    from = server.calls.length;
    await view().getByRole('button', { name: w.later, exact: true }).click();
    await page.getByText(w.declined).waitFor();
    assert(acted(from).map(call => call.do).join() === 'close,answer', 'closed although the look failed: ' + JSON.stringify(acted(from)));
    // From the card without ever opening it.
    await visit(desk, 'de', 'atelier');
    await card_().getByRole('button', { name: w.later, exact: true }).click();
    await page.getByText(w.declined).waitFor();
    assert(server.calls.map(call => call.do).join() === 'close,answer' && server.calls.at(-1).allow === false, 'from the card: ' + JSON.stringify(server.calls));
    // Her yes that fails is said on the card, which stays.
    await visit(desk, 'de', 'atelier');
    await enter('de');
    server.answerFails = true;
    await button(w.done).click();
    await page.getByText('Diese Anfrage ist schon entschieden.').waitFor();
    assert(await view().count() === 0 && await card_().getByRole('button', { name: w.open }).isEnabled(), 'the card stays');

    // A long title stays in one line: a second one would make the picture, and so the real page, another size.
    await visit({ width: 390, height: 780 }, 'de', 'atelier');
    await enter('de');
    const tall = server.size.height, looks = server.calls.length;
    Object.assign(server, { title: 'Anmelden im Kundenportal der Elektrizitätswerke für Privatkunden und Geschäftskunden', loading: true });
    await until(() => server.calls.length >= looks + 3, 'looks with the long title');
    assert(server.calls.slice(looks).every(call => call.height === tall), 'the picture keeps its size: ' + tall + ' ' + JSON.stringify(server.calls.slice(looks).map(call => call.height)));

    // A page that asks before it was ever drawn: the service has no picture yet, the message is shown all the same.
    await visit(desk, 'de', 'atelier');
    Object.assign(server, { noImage: true, dialog: { kind: 'alert', text: 'Dein Browser ist veraltet.' } });
    await card_().getByRole('button', { name: w.open }).click();
    await view().getByRole('alertdialog').waitFor({ timeout: 5000 });
    server.noImage = false;
    await button('OK').click();
    await until(() => view().getByRole('img', { name: w.picture }).evaluate((el, width) => el.width === width, server.calls[0].width), 'the picture after the message');

    // With the keyboard alone, from the card to „Fertig“.
    await visit(desk, 'de', 'atelier');
    await card_().getByRole('button', { name: w.open }).focus();
    await page.keyboard.press('Enter');
    await view().getByRole('img', { name: w.picture }).waitFor();
    // Tab on the field and the picture goes to the page: backwards she reaches everything.
    const reached = [], focused = () => page.evaluate(() => document.activeElement.getAttribute('aria-label') || document.activeElement.textContent);
    const all = [w.field, w.show, w.insert, w.back, w.tab, w.del, w.enter, w.picture, w.later, w.done];
    for (let i = 0; i < 20 && !all.every(name => reached.includes(name)); i++) {
      await page.keyboard.press('Shift+Tab');
      reached.push(await focused());
    }
    for (const name of all) assert(reached.includes(name), 'reached by Shift+Tab: ' + name + ' ' + JSON.stringify(reached));
    for (let i = 0; i < 20 && await focused() !== w.done; i++) await page.keyboard.press('Shift+Tab');
    await page.keyboard.press('Enter');
    await page.getByText(w.allowed).waitFor();
    assert(!server.bad.length, 'the contract: ' + server.bad.join(' | '));
    checks.push('desktop');
  }

  // ---- Phone, by finger: tap, swipe rolls, hold and drag takes hold.
  {
    const w = words.en;
    await visit({ width: 390, height: 780 }, 'en', 'midnight', '&dpr=2');
    await enter('en');
    const canvas = view().getByRole('img', { name: w.picture }), box = await canvas.boundingBox(), first = server.calls[0];
    assert(first.scale === 2 && first.width === 390 && Math.abs(first.height - box.height) <= 1 && box.height > 400, 'the whole width of the phone, twice as sharp: ' + JSON.stringify([first, box]));
    assert(await canvas.evaluate(el => el.width === 780), 'the sharp picture is drawn');
    assert(await view().getByRole('textbox', { name: w.field }).evaluate(el => parseFloat(getComputedStyle(el).fontSize)) >= 16, 'a field that a phone does not zoom into');
    const cdp = await page.context().newCDPSession(page);
    const touch = (type, x, y) => cdp.send('Input.dispatchTouchEvent', { type, touchPoints: type === 'touchEnd' || type === 'touchCancel' ? [] : [{ x: box.x + x, y: box.y + y }] });
    let from = server.calls.length;
    await page.touchscreen.tap(box.x + 120, box.y + 80);
    await arrives(from, [{ do: 'mouse', phase: 'down', x: 120, y: 80 }, { do: 'mouse', phase: 'up', x: 120, y: 80 }], 'a tap');
    from = server.calls.length;
    await touch('touchStart', 200, 300);
    for (let y = 290; y >= 180; y -= 10) await touch('touchMove', 200, y);
    await touch('touchEnd');
    await page.waitForTimeout(800);
    const swipe = acted(from), rolled = swipe.reduce((sum, turn) => sum + turn.dy, 0);
    assert(swipe.length && swipe.every(turn => turn.do === 'wheel' && turn.x === 200 && turn.y === 300 && turn.dx === 0) && rolled >= 110 && rolled <= 120, 'a swipe rolls the page: ' + JSON.stringify(swipe));
    from = server.calls.length;
    await touch('touchStart', 60, 250);
    await page.waitForTimeout(600);
    assert(await canvas.evaluate(el => el.classList.contains('holding')), 'holding is seen');
    for (let x = 80; x <= 260; x += 20) await touch('touchMove', x, 250);
    await touch('touchEnd');
    await until(() => acted(from).at(-1)?.phase === 'up', 'the finger lets go');
    const slid = acted(from);
    assert(slid[0].phase === 'down' && slid[0].x === 60 && slid.at(-1).x === 260 && slid.length >= 3 && slid.slice(1, -1).every(move => move.phase === 'move'), 'hold and drag: ' + JSON.stringify(slid));
    // The system takes the finger away: what was held is let go where it was, not in the corner.
    from = server.calls.length;
    await touch('touchStart', 60, 250);
    await page.waitForTimeout(600);
    await touch('touchMove', 100, 250);
    await touch('touchCancel');
    await until(() => acted(from).at(-1)?.phase === 'up', 'let go after a cancel');
    assert(acted(from).at(-1).x === 100 && acted(from).at(-1).y === 250, 'where it was: ' + JSON.stringify(acted(from)));
    assert(!server.bad.length && server.most === 1, 'the contract: ' + server.bad.join(' | ') + ' ' + server.most);
    checks.push('finger');
  }

  // ---- How it looks: both languages, a light and a dark theme, narrow and wide; and a phone held sideways.
  for (const lang of ['de', 'en']) for (const theme of ['atelier', 'midnight']) for (const size of [{ width: 1440, height: 900 }, { width: 390, height: 780 }]) {
    const w = words[lang], label = lang + '-' + theme + '-' + size.width;
    await visit(size, lang, theme);
    await card_().evaluate(el => el.scrollIntoView({ block: 'end' }));
    await screenshot?.('card-' + label);
    await enter(lang);
    await page.waitForTimeout(200);
    const fit = await view().evaluate(el => ({ over: el.scrollWidth - el.clientWidth, page: document.documentElement.scrollWidth - document.documentElement.clientWidth,
      down: el.scrollHeight - el.clientHeight, buttons: [...el.querySelectorAll('button')].map(node => { const r = node.getBoundingClientRect(); return [node.textContent || node.getAttribute('aria-label'), Math.round(r.height), r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight]; }) }));
    assert(fit.over <= 0 && fit.page === 0 && fit.down <= 0, label + ': nothing to scroll: ' + JSON.stringify(fit));
    assert(fit.buttons.every(([, height, seen]) => height >= 36 && seen), label + ': every button in view, at least 36 px: ' + JSON.stringify(fit.buttons));
    assert((await view().innerText()).includes(w.done) && !/Verbergen|undefined/.test(await view().innerText()), label + ': the words');
    await screenshot?.('view-' + label);
    if (size.width < 600) {
      server.dialog = { kind: 'confirm', text: lang === 'de' ? 'Möchtest du angemeldet bleiben?' : 'Stay signed in?' };
      await view().getByRole('alertdialog').waitFor();
      await screenshot?.('message-' + label);
    } else {
      server.fail = { status: 409, detail: 'Der Browser läuft gerade nicht.' };
      await view().getByRole('alert').waitFor();
      await screenshot?.('failed-' + label);
    }
  }
  await visit({ width: 780, height: 360 }, 'de', 'midnight');
  await enter('de');
  const low = await view().getByRole('img', { name: words.de.picture }).boundingBox();
  assert(low.height >= 150, 'the picture keeps a height on a low screen: ' + low.height);
  // The computer name stays in view: it is how she knows where she types her password.
  const sideways = await view().evaluate(el => ({ down: el.scrollHeight - el.clientHeight, name: el.querySelector('h2').getBoundingClientRect().top }));
  await screenshot?.('view-sideways');
  assert(sideways.down <= 0 && sideways.name >= 0, 'sideways: nothing to scroll, the computer name stays: ' + JSON.stringify(sideways));

  assert(!errors.length, 'page errors: ' + errors.join(' | '));
  await maker.close();
  return 'ok ' + checks.join();
}
