async page => {
  // Quiet time in the chat list: the button "Ruhe" is a sentence to Lumen (it asks, her yes is on its card), the chat that
  // waits says "wartet" and leaves the count at "Chat & Meet", the pressed button ends it by the same tap as the line below
  // the list (from any chat), the line reads again when the list does, the filter row fits at every width in both
  // languages, a window that may not read the steps is told that one waits. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [], asked = [], decided = [], undone = [];
  const person = (id, name) => ({ id: '40000000-0000-4000-8000-00000000000' + id, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + id, admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben');
  const moving = '60000000-0000-4000-8000-000000000001', canteen = '60000000-0000-4000-8000-000000000002';
  const names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const members = [anna, ben].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0 }));
  const now = Date.now(), at = seq => new Date(now - (30 - seq) * 60000).toISOString();
  const say = (seq, text) => ({ id: '70000000-0000-4000-8000-00000000000' + seq, seq, sender: ben.id, text, note: null, about: null, created: at(seq) });
  const chats = [
    { id: moving, kind: 'group', name: 'Umzug Büro', icon: 'house', muted: false, unread: 3, members, last: say(1, 'Aufzug geklärt') },
    { id: canteen, kind: 'group', name: 'Kantine', icon: 'house', muted: false, unread: 5, mentioned: true, members, last: say(2, 'Speiseplan für nächste Woche') },
  ];
  const task = '90000000-0000-4000-8000-000000000001';
  const until = new Date(now + 3 * 86400_000).toISOString();
  // What the server says of the quiet time: the end for the chats it holds, none for the one she let through.
  let quiet = null, runs = [], acts = [], barred = false, language = 'de';
  const quietStep = state => ({ id: 'q1', task_id: task, can_decide: state === 'proposed', can_undo: true, area: 'tasks', title: 'Ruhe bis 21.12., 18:00', state, asked: true, error: '', created: at(20),
    why: ['Durch kommen nur Nachrichten aus: Umzug Büro'], step: { kind: 'quiet', until, except: [moving], wake: '91000000-0000-4000-8000-000000000009' }, names: { [moving]: 'Umzug Büro' } });
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => {
    localStorage.setItem('lumen-language', sessionStorage.getItem('test-language') || 'de');
    window.counted = [];
    addEventListener('lumen-unread', event => window.counted.push(event.detail));
  });
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: chats.map(chat => ({ ...chat, quiet_until: chat.id === canteen ? quiet : null })), names });
    const room = chats.find(chat => path === '/api/chats/' + chat.id);
    if (room && method === 'GET') return send({ ...room, admin: false, messages: [room.last], marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs });
    if (path.endsWith('/lumen') && method === 'POST') {
      const body = request.postDataJSON();
      if (body.about === 0) errors.push('about 0 sent');
      asked.push(body.prompt);
      // Lumen has asked and made the proposal.
      if (body.prompt.startsWith('Ich möchte Ruhe')) {
        acts = [quietStep('proposed')];
        runs = [{ task, key: body.key, message: null, created: new Date().toISOString(), state: 'waiting_approval', steps: 1, waiting: 1, question: body.prompt, result: 'Ich schlage vor: Ruhe bis Montag, nur Umzug Büro kommt durch.' }];
      } else runs = [{ task, key: body.key, message: null, created: new Date().toISOString(), state: 'completed', question: body.prompt, result: 'Antwort von Lumen.' }];
      return send({ task });
    }
    if (path === '/api/tasks/' + task + '/tool-approvals') return send([]);
    if (path === '/api/acts' && barred === 'net') return route.abort();
    if (path === '/api/acts') return barred ? route.fulfill({ status: 403, json: { detail: 'Dafür fehlt das Recht.' } }) : send(acts);
    if (path === '/api/acts/decision') { decided.push(request.postDataJSON()); quiet = until; acts = [quietStep('done')]; return send({ ...quietStep('done') }); }
    if (path === '/api/acts/q1/undo') { undone.push(method + ' ' + path + ' ' + request.postData()); quiet = null; acts = [quietStep('undone')]; return send({ ...quietStep('undone') }); }
    if (path.endsWith('/read')) return send({});
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language, appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (path === '/api/calendar/overview') return send([]);
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions'].includes(path)) return send([]);
    return send({});
  });
  const main = page.locator('#main-content');
  const wide = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const head = () => page.evaluate(() => {
    const list = document.querySelector('.ch-list').getBoundingClientRect(), buttons = [...document.querySelectorAll('.ch-listhead button, .ch-filters button')];
    return { inside: buttons.every(b => { const r = b.getBoundingClientRect(); return r.left >= list.left - 1 && r.right <= list.right + 1; }), height: Math.round(document.querySelector('.ch-filters').getBoundingClientRect().height), buttons: buttons.map(b => b.textContent) };
  });
  const rest = () => page.locator('.ch-filters button', { hasText: /^Ruhe$/ });
  const row = name => main.locator('.ch-rows button', { hasText: name });
  const counted = () => page.evaluate(() => window.counted.at(-1));
  const results = {};
  for (const [label, size] of [['1280', { width: 1280, height: 860 }], ['375', { width: 375, height: 780 }]]) {
    const one = results[label] = {};
    asked.length = 0; decided.length = 0; undone.length = 0; quiet = null; runs = []; acts = []; barred = false;
    await page.setViewportSize(size);
    await page.goto(origin + '/?app=chat');
    await row('Kantine').waitFor({ timeout: 15000 });
    // No quiet time: the button says "Ruhe", both chats show their count, the total is theirs together.
    await rest().waitFor();
    assert((await rest().textContent()) === 'Ruhe' && (await rest().getAttribute('aria-pressed')) === 'false', 'idle button: ' + await rest().textContent());
    assert((await row('Kantine').innerText()).includes('5') && !(await row('Kantine').innerText()).includes('wartet'), 'the count shows');
    assert(await counted() === 8, 'count at Chat & Meet: ' + await counted());
    // A message that names her is offered at the top, with its sign in the row.
    assert((await page.locator('.ch-foryou').innerText()).includes('Kantine') && await row('Kantine').locator('.ch-at').count() === 1, 'a mention is offered');
    one.idle = await head(); one.idleOverflow = await wide();
    assert(one.idle.inside && one.idleOverflow <= 0, 'idle head fits: ' + JSON.stringify(one.idle) + one.idleOverflow);
    // A tap sets a sentence into Lumen's field; she sends it. It is about nothing in this chat; the proposal is on its card.
    await rest().click();
    const sentence = page.getByRole('textbox', { name: 'Nachricht an Lumen' });
    await page.waitForFunction(() => document.querySelector('#ch-side textarea')?.value.startsWith('Ich möchte Ruhe'));
    assert(!asked.length, 'sent by the tap: ' + asked);
    assert(await sentence.inputValue() !== '', 'the sentence stands in the field');
    await page.getByRole('button', { name: 'An Lumen senden', exact: true }).click();
    await page.getByRole('heading', { name: 'Soll ich das tun?' }).waitFor();
    assert(asked.length === 1 && asked[0].startsWith('Ich möchte Ruhe') && !asked[0].includes('Gefragt im Chat'), 'asked: ' + asked);
    one.cardOverflow = await wide();
    assert(one.cardOverflow <= 0, 'card overflow ' + one.cardOverflow);
    // Asked, not yet allowed: nothing waits.
    assert((await rest().getAttribute('aria-pressed')) === 'false' && await counted() === 8, 'not allowed yet');
    await page.getByRole('button', { name: 'Erlauben', exact: true }).click();
    await page.waitForFunction(() => [...document.querySelectorAll('.ch-filters button[aria-pressed=true]')].some(b => b.textContent === 'Ruhe'), null, { timeout: 8000 });
    assert(decided.length === 1 && decided[0].allow === true && decided[0].ids.join() === 'q1', 'decided: ' + JSON.stringify(decided));
    // Pressed, with the end in its title.
    one.held = await rest().getAttribute('title');
    assert(one.held === 'Tippen beendet die Ruhe.', 'title: ' + one.held);
    // The count of the chat that waits is gone from the total and from its row; the other keeps its own.
    await page.waitForFunction(() => window.counted.at(-1) === 3, null, { timeout: 8000 });
    one.row = (await row('Kantine').innerText()).replace(/\n/g, ' | ');
    assert(/wartet/.test(one.row) && !/\b5\b/.test(one.row), 'the chat that waits says so: ' + one.row);
    assert((await row('Umzug').innerText()).includes('3') && !(await row('Umzug').innerText()).includes('wartet'), 'the chat let through keeps its count');
    // What waits is not offered as something that needs her, and its row does not call out her name.
    assert(await page.locator('.ch-foryou').count() === 0 && await row('Kantine').locator('.ch-at').count() === 0, 'a mention that waits is not offered');
    one.heldHead = await head(); one.heldOverflow = await wide();
    assert(one.heldHead.inside && one.heldOverflow <= 0, 'held head fits: ' + JSON.stringify(one.heldHead) + one.heldOverflow);
    // The pressed button ends it with the same tap as the line below the list, whichever chat is open: no sentence to Lumen,
    // for the quiet time hangs on the conversation that set it, which the open chat may not have.
    asked.length = 0; undone.length = 0; runs = []; acts = [quietStep('done')];
    const other = size.width > 760 ? '&chat=' + moving : '';
    await page.goto(origin + '/?app=chat' + other);
    await row('Kantine').waitFor();
    await page.locator('.ch-filters button[aria-pressed=true]', { hasText: 'Ruhe' }).waitFor({ timeout: 8000 }); await page.waitForTimeout(800);
    await rest().click();
    await page.waitForFunction(() => window.counted.at(-1) === 8, null, { timeout: 8000 });
    assert(asked.length === 0, 'no sentence to Lumen: ' + asked);
    assert(undone.length === 1 && /^POST \/api\/acts\/q1\/undo /.test(undone[0]), 'taken back: ' + undone);
    // The count is told a moment before the page is drawn anew.
    await page.locator('.ch-filters button[aria-pressed=false]', { hasText: 'Ruhe' }).waitFor({ timeout: 8000 });
    await page.waitForTimeout(800); assert(await page.locator('.quiet-note').count() === 0, 'nothing held, no line');
    assert(other ? page.url().includes(moving) : await page.locator('.ch-page[data-open=true]').count() === 0, 'the tap moved her to no other chat: ' + page.url());
    const tap = undone[0];
    // The line below the list ends it with one tap, the same call; the list reads again and the count comes back.
    undone.length = 0; quiet = until; runs = []; acts = [quietStep('done')];
    await page.goto(origin + '/?app=chat');
    await page.getByRole('button', { name: 'Ruhe beenden' }).click();
    await page.waitForFunction(() => window.counted.at(-1) === 8, null, { timeout: 8000 });
    assert(undone.length === 1 && undone[0] === tap, 'the line takes back the same: ' + undone + ' / ' + tap);
    assert((await rest().textContent()) === 'Ruhe', 'ended: ' + await rest().textContent());
    assert((await row('Kantine').innerText()).includes('5') && !(await row('Kantine').innerText()).includes('wartet'), 'the count is back');
    assert((await page.locator('.ch-foryou').innerText()).includes('Kantine') && await row('Kantine').locator('.ch-at').count() === 1, 'the mention is offered again');
    // The line below the list reads again when the list does: a quiet time that ended elsewhere takes its line with it.
    quiet = until; acts = [quietStep('done')];
    await page.goto(origin + '/?app=chat');
    await page.locator('.quiet-note').waitFor();
    quiet = null; acts = [quietStep('undone')];
    await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
    await page.locator('.quiet-note').waitFor({ state: 'detached', timeout: 8000 });
    // A quiet time that is over holds nothing, whatever the list still says.
    quiet = new Date(now - 60000).toISOString();
    await page.goto(origin + '/?app=chat');
    await row('Kantine').waitFor();
    assert((await rest().textContent()) === 'Ruhe' && (await row('Kantine').innerText()).includes('5') && await counted() === 8, 'a past end holds nothing');
    quiet = null;
    // A window that may not read the steps (the server still counts them): it is told that one waits, no empty card.
    barred = true; acts = [];
    runs = [{ task, key: 'r1', message: null, created: at(22), state: 'completed', steps: 1, waiting: 1, question: 'Ich möchte Ruhe', result: 'Ich habe Ruhe vorgeschlagen.' }];
    await page.goto(origin + '/?app=chat&chat=' + moving);
    await page.getByRole('button', { name: 'Lumen öffnen' }).click();
    await page.getByText('Wartet auf deine Erlaubnis im Browser oder am Handy').waitFor();
    const side = await page.locator('.ch-side[aria-label=Lumen]').innerText();
    assert(!side.includes('Soll ich das tun?') && !side.includes('Erledigt'), 'no card and no Erledigt: ' + side);
    one.barredHint = true;
    // Nothing waits: nothing to tell.
    runs = [{ task, key: 'r1', message: null, created: at(22), state: 'completed', steps: 1, waiting: 0, question: 'Ich möchte Ruhe', result: 'Nichts zu tun.' }];
    await page.goto(origin + '/?app=chat&chat=' + moving);
    await page.getByRole('button', { name: 'Lumen öffnen' }).click();
    await page.getByText('Nichts zu tun.').waitFor();
    assert(!(await page.locator('.ch-side[aria-label=Lumen]').innerText()).includes('Wartet auf deine Erlaubnis'), 'nothing waits, nothing said');
    // An answer that did not come (no connection) says nothing of her rights: nothing is told.
    barred = 'net';
    runs = [{ task, key: 'r1', message: null, created: at(22), state: 'completed', steps: 1, waiting: 1, question: 'Ich möchte Ruhe', result: 'Noch ohne Verbindung.' }];
    await page.goto(origin + '/?app=chat&chat=' + moving);
    await page.getByRole('button', { name: 'Lumen öffnen' }).click();
    await page.getByText('Noch ohne Verbindung.').waitFor();
    await page.waitForTimeout(300);
    assert(!(await page.locator('.ch-side[aria-label=Lumen]').innerText()).includes('Wartet auf deine Erlaubnis'), 'a lost connection is not a missing right');
    barred = false;
    // Words added to the sentence, also over a reload: still about no chat, and the column says so.
    const field = page.getByRole('textbox', { name: 'Nachricht an Lumen' }), send = page.getByRole('button', { name: 'An Lumen senden', exact: true });
    const context = () => page.locator('.ch-side .ch-context').innerText();
    const sent = async () => { const before = asked.length; await send.click(); for (let i = 0; i < 50 && asked.length === before; i++) await page.waitForTimeout(100); return asked.at(-1) ?? ''; };
    const hush = async () => {
      quiet = null; runs = []; acts = [];
      await page.goto(origin + '/?app=chat');
      await row('Kantine').waitFor();
      await rest().click();
      await page.waitForFunction(() => document.querySelector('#ch-side textarea')?.value.startsWith('Ich möchte Ruhe'));
    };
    for (const reload of [false, true]) {
      asked.length = 0;
      await hush();
      await field.press('Control+End'); await field.pressSequentially(' Bis 9 Uhr.');
      if (reload) { await page.reload(); await page.getByRole('button', { name: 'Lumen öffnen' }).click(); }
      assert((await context()).trim() === 'Ohne Bezug zu diesem Chat', label + ' reload ' + reload + ', context: ' + await context());
      if (!reload) await page.screenshot({ path: 'output/playwright/klick-ruhe-bezug-' + label + '.png' });
      const words = await sent();
      assert(words.startsWith('Ich möchte Ruhe') && words.endsWith('Bis 9 Uhr.') && !words.includes('Gefragt im Chat'), 'edited sentence, reload ' + reload + ': ' + words);
    }
    // The field emptied, or the X: the next question is about the chat again.
    await hush();
    await field.fill(''); await field.fill('Was steht an?');
    assert((await context()).includes('Zu '), 'emptied, context: ' + await context());
    assert((await sent()).includes('Gefragt im Chat'), 'emptied: ' + asked.at(-1));
    await hush();
    await page.getByRole('button', { name: 'Wieder zu diesem Chat fragen', exact: true }).click();
    assert((await sent()).includes('Gefragt im Chat'), 'after the X: ' + asked.at(-1));
  }
  // The filter row at every width of the list (320 px wide on a desktop, 264 px from 761 to 1150 px, the window below) in both
  // languages, idle and pressed: one line, as high as a pill, nothing past the edge of the list, nothing cut off in a pill.
  const filters = () => page.evaluate(() => {
    const list = document.querySelector('.ch-list').getBoundingClientRect(), bar = document.querySelector('.ch-filters');
    const pills = [...bar.querySelectorAll('button')].map(b => { const r = b.getBoundingClientRect(); return { text: b.textContent, top: Math.round(r.top), height: Math.round(r.height), left: r.left, right: r.right, cut: b.scrollWidth - b.clientWidth }; });
    return { list: list.width, right: list.right, bar: Math.round(bar.getBoundingClientRect().height), barCut: bar.scrollWidth - bar.clientWidth, pills };
  });
  results.widths = {};
  for (const lang of ['de', 'en']) {
    language = lang;
    await page.evaluate(value => sessionStorage.setItem('test-language', value), lang);
    for (const width of [320, 375, 761, 800, 1024, 1150, 1440]) for (const state of ['idle', 'pressed']) {
      quiet = state === 'pressed' ? until : null; acts = state === 'pressed' ? [quietStep('done')] : [];
      await page.setViewportSize({ width, height: 860 });
      await page.goto(origin + '/?app=chat');
      await row('Kantine').waitFor();
      const f = await filters(), name = lang + '-' + width + '-' + state;
      results.widths[name] = { list: f.list, bar: f.bar, pills: f.pills.map(p => p.text + ' ' + Math.round(p.right - p.left) + '/' + Math.round(f.right - p.right)).join(' · ') };
      assert(f.list > 200 && f.pills.length === 4, name + ': the list and its four filters show: ' + JSON.stringify(f));
      assert(f.pills.every(p => p.top === f.pills[0].top && p.height <= (width <= 760 ? 44 : 29) && p.cut <= 0), name + ': one row, as high as a pill, nothing cut: ' + JSON.stringify(f.pills));
      assert(f.pills.every((p, i) => p.right <= f.right - 11 && (!i || p.left >= f.pills[i - 1].right)) && f.barCut <= 0, name + ': nothing past the edge of the list: ' + JSON.stringify(f));
      assert(f.bar <= (width <= 760 ? 52 : 37), name + ': the row is one pill high: ' + f.bar);
    }
  }
  language = 'de';
  await page.evaluate(() => sessionStorage.setItem('test-language', 'de'));
  // A pressed "Ruhe" does not look like the chosen filter, and reads in every theme.
  results.themes = {};
  quiet = until; acts = [quietStep('done')];
  await page.setViewportSize({ width: 1280, height: 860 });
  for (const theme of ['glass', 'graphite', 'atelier', 'midnight']) {
    await page.evaluate(value => localStorage.setItem('lumen-appearance', value), theme);
    await page.goto(origin + '/?app=chat');
    await row('Kantine').waitFor();
    const look = await page.evaluate(() => {
      const canvas = document.createElement('canvas'); canvas.width = canvas.height = 1; const ctx = canvas.getContext('2d', { willReadFrequently: true });
      const rgb = css => { ctx.clearRect(0, 0, 1, 1); ctx.fillStyle = '#000'; ctx.fillRect(0, 0, 1, 1); ctx.fillStyle = css; ctx.fillRect(0, 0, 1, 1); return [...ctx.getImageData(0, 0, 1, 1).data].slice(0, 3); };
      const lum = c => { const [r, g, b] = c.map(v => { v /= 255; return v <= .03928 ? v / 12.92 : ((v + .055) / 1.055) ** 2.4; }); return .2126 * r + .7152 * g + .0722 * b; };
      const of = text => {
        const b = [...document.querySelectorAll('.ch-filters button')].find(x => x.textContent === text), c = getComputedStyle(b);
        // No fill of its own: it stands on the list.
        const ground = c.backgroundColor === 'rgba(0, 0, 0, 0)' ? getComputedStyle(b.closest('.ch-list')).backgroundColor : c.backgroundColor;
        return { border: c.borderTopColor, color: c.color, background: c.backgroundColor, ratio: (Math.max(lum(rgb(c.color)), lum(rgb(ground))) + .05) / (Math.min(lum(rgb(c.color)), lum(rgb(ground))) + .05), pressed: b.getAttribute('aria-pressed') };
      };
      return { theme: document.documentElement.dataset.theme, chosen: of('Alle'), quiet: of('Ruhe') };
    });
    results.themes[theme] = { chosen: look.chosen.border + ' on ' + look.chosen.background, quiet: look.quiet.border + ' on ' + look.quiet.background, ratio: +look.quiet.ratio.toFixed(2) };
    assert(look.theme === theme && look.chosen.pressed === 'true' && look.quiet.pressed === 'true', theme + ': both pressed: ' + JSON.stringify(look));
    assert(look.quiet.border !== look.chosen.border && look.quiet.color !== look.chosen.color && look.quiet.background !== look.chosen.background, theme + ': the pressed quiet time differs from the chosen filter: ' + JSON.stringify(look));
    assert(look.quiet.ratio >= 4.5, theme + ': contrast ' + look.quiet.ratio);
    if (process.env.BILDER) await page.screenshot({ path: process.env.BILDER + '/ruhe-' + theme + '-1280.png' });
  }
  await page.evaluate(() => localStorage.removeItem('lumen-appearance'));
  return { results, errors };
}
