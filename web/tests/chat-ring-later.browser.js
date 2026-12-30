async page => {
  // A call rings with three answers: „Annehmen“, „Später“ (the ringing ends, nothing else), and „Später, Lumen sagt
  // Bescheid“ (the ringing ends and a sentence goes to Lumen about that meeting, asked in the Lumen panel of the chat that
  // rang, where its answer or its failure shows). The sentence names the chat and the running meeting, as „Was hab ich
  // verpasst?“ does, and says nothing of how a wake works (the tool does). German and English, 1280 and 375 px, in front of another open chat.
  // Mocked API, no server.
  const origin = new URL(page.url()).origin;
  const theme = process.env.THEME || 'graphite';
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [], asked = [], later = [], other = [];
  const person = (id, name) => ({ id: '40000000-0000-4000-8000-00000000000' + id, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + id, admin: false });
  const anna = person(1, 'Anna'), mira = person(2, 'Mira');
  const moving = '60000000-0000-4000-8000-000000000001', canteen = '60000000-0000-4000-8000-000000000002', call = '80000000-0000-4000-8000-000000000001';
  const names = { [anna.id]: 'Anna', [mira.id]: 'Mira' };
  const members = [anna, mira].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0 }));
  const chats = [
    { id: moving, kind: 'group', name: 'Umzug Büro', icon: 'house', muted: false, unread: 0, members, last: null },
    { id: canteen, kind: 'group', name: 'Kantine', icon: 'house', muted: false, unread: 0, members, last: null },
  ];
  const task = '90000000-0000-4000-8000-000000000001';
  let ringing = true, runs = [], refuse = false;
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(theme => { try { localStorage.setItem('lumen-language', sessionStorage.getItem('test-language') || 'de'); if (theme) localStorage.setItem('lumen-appearance', theme); } catch {} }, theme);
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats, names });
    const room = chats.find(chat => path === '/api/chats/' + chat.id);
    if (room && method === 'GET') return send({ ...room, admin: false, messages: [], marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs });
    if (path === '/api/meetings') return send({ on: true, meetings: [{ id: call, chat: moving, title: '', starts: null, created: new Date().toISOString(), by: mira.id, host: false, key: 'k', script: true,
      ring: ringing ? { seconds: 45, from: 'Mira', group: 'Umzug Büro' } : null }] });
    if (path === '/api/meetings/' + call + '/later' && method === 'POST') { later.push(request.postDataJSON()); ringing = false; return send({}); }
    if (path === '/api/chats/' + moving + '/lumen' && method === 'POST') {
      const body = request.postDataJSON();
      if (refuse) return route.fulfill({ status: 503, json: { detail: 'Lumen ist gerade nicht erreichbar.' } });
      asked.push(body.prompt);
      runs = [{ task, key: body.key, message: null, created: new Date().toISOString(), state: 'completed', question: body.prompt, result: 'Ich sage dir Bescheid.' }];
      return send({ task });
    }
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (path === '/api/calendar/overview') return send([]);
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions', '/api/acts'].includes(path)) return send([]);
    // That the answer was in view is told; it reads no message.
    if (method !== 'GET' && !(path.endsWith('/read') && request.postDataJSON().shown)) other.push(method + ' ' + path);
    return send({});
  });
  const wide = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const words = {
    de: { accept: 'Annehmen', later: 'Später', discard: 'Verwerfen', away: 'Noch nicht gesendet. Lumen ist gerade nicht erreichbar.', lumen: 'Später, Lumen sagt Bescheid', start: 'Ich komme später. Sag mir Bescheid, wenn in dieser Besprechung mein Name fällt oder etwas entschieden wird, das mich betrifft.',
      asked: 'Gefragt im Chat „Umzug Büro“ (Chat-Kennung ' + moving + ').', meeting: 'In diesem Chat läuft gerade eine Besprechung.', spoken: 'gesprochenen Zeilen (spoken)', alone: 'Die Antwort sehe nur ich.' },
    en: { accept: 'Accept', later: 'Later', discard: 'Discard', away: 'Not sent yet. Lumen ist gerade nicht erreichbar.', lumen: 'Later, Lumen lets me know', start: "I'll come later. Let me know when my name comes up in this meeting or something is decided that concerns me.",
      asked: 'Asked in the chat “Umzug Büro” (chat ID ' + moving + ').', meeting: 'A meeting is going on in this chat.', spoken: 'spoken lines (spoken)', alone: 'Only I see the answer.' },
  };
  const results = {};
  for (const language of ['de', 'en']) {
    const w = words[language];
    await page.evaluate(value => sessionStorage.setItem('test-language', value), language);
    for (const [label, size] of [['1280', { width: 1280, height: 860 }], ['375', { width: 375, height: 780 }]]) {
      const one = results[language + '-' + label] = {};
      await page.setViewportSize(size);
      const ring = page.getByRole('alertdialog');
      const open = async () => {
        ringing = true; asked.length = 0; later.length = 0; runs = []; refuse = false;
        // Another chat is open when it rings (on a phone, its list).
        await page.goto(origin + '/?app=chat' + (size.width > 760 ? '&chat=' + canteen : ''));
        await ring.waitFor({ timeout: 15000 });
      };
      await open();
      const who = language === 'de' ? 'Mira ruft an' : 'Mira is calling';
      const where = language === 'de' ? 'Besprechung in Umzug Büro' : 'Meeting in Umzug Büro';
      assert(await ring.getByRole('heading', { name: who }).count() && await ring.getByText(where, { exact: true }).count(), 'caller and group');
      // Three answers, all inside the card and the page.
      const buttons = await ring.getByRole('button').allInnerTexts();
      assert(JSON.stringify(buttons) === JSON.stringify([w.accept, w.later, w.lumen]), 'three answers: ' + JSON.stringify(buttons));
      const fit = await page.evaluate(() => {
        const box = document.querySelector('.ring').getBoundingClientRect();
        return [...document.querySelectorAll('.ring button')].map(b => { const r = b.getBoundingClientRect(); return { text: b.textContent, inside: r.left >= box.left - 1 && r.right <= box.right + 1 && r.bottom <= box.bottom + 1, cut: b.scrollWidth - b.clientWidth, height: Math.round(r.height) }; });
      });
      one.fit = fit.map(b => b.text + ' ' + b.height).join(' · ');
      assert(fit.every(b => b.inside && b.cut <= 0) && await wide() <= 0, 'the answers fit: ' + JSON.stringify(fit));
      if (size.width < 600) assert(fit.every(b => b.height >= 40), 'a finger can hit them: ' + JSON.stringify(fit));
      await page.locator('.ch-page').waitFor();
      await page.waitForTimeout(400);
      if (process.env.BILDER) await page.screenshot({ path: process.env.BILDER + '/' + theme + '-gruppe-klingeln-' + language + '-' + label + '.png' });

      // „Später“: the ringing ends and nothing is said to Lumen.
      await ring.getByRole('button', { name: w.later, exact: true }).click();
      await ring.waitFor({ state: 'detached' });
      await page.waitForTimeout(300);
      assert(later.length === 1 && !later[0].declined && !asked.length, 'only the ringing ends: ' + later + ' / ' + asked);

      // „Später, Lumen sagt Bescheid“: the ringing ends, and the sentence is asked in the chat that rang.
      await open();
      await ring.getByRole('button', { name: w.lumen, exact: true }).click();
      await ring.waitFor({ state: 'detached' });
      const side = page.locator('.ch-side[aria-label=Lumen]');
      await side.waitFor({ timeout: 8000 });
      for (let i = 0; i < 50 && !asked.length; i++) await page.waitForTimeout(100);
      assert(later.length === 1 && !later[0].declined, 'the ringing ended once: ' + later);
      assert(asked.length === 1, 'one sentence to Lumen: ' + asked);
      const prompt = asked[0];
      one.prompt = prompt;
      for (const part of [w.start, w.asked, w.meeting, w.spoken, w.alone]) assert(prompt.includes(part), 'the sentence says "' + part + '": ' + prompt);
      // It rings: nothing says a transcript runs.
      assert(!/läuft noch|still running/.test(prompt), 'no transcript is claimed: ' + prompt);
      assert(!prompt.includes('Alex') && !/Erlauben|Allow/.test(prompt), 'nothing in it needs a yes: ' + prompt);
      // Asked beside the chat that rang, and its answer is there to read.
      assert(await page.locator('.ch-page[data-open=true]').count() === 1, 'the chat that rang is open');
      await side.getByText('Ich sage dir Bescheid.').waitFor();
      assert(await wide() <= 0, 'no overflow after: ' + await wide());
      one.panel = (await side.innerText()).replace(/\s+/g, ' ').slice(0, 700);
      // What she reads as her own question is her sentence only. Nothing in the prompt tells Lumen how a wake hears a meeting:
      // the tool says that itself.
      assert(one.panel.includes(w.start) && !one.panel.includes(w.meeting), 'her question is her sentence only: ' + one.panel);
      assert(!/Wortfilter|word filter/i.test(prompt), 'no note about word filters: ' + prompt);
      if (process.env.BILDER) await page.screenshot({ path: process.env.BILDER + '/' + theme + '-gruppe-klingeln-antwort-' + language + '-' + label + '.png' });

      // A Lumen that cannot be asked says so where she is: the answer is not promised.
      await open();
      refuse = true;
      await ring.getByRole('button', { name: w.lumen, exact: true }).click();
      await ring.waitFor({ state: 'detached' });
      // A Server that is only away for a moment: the question waits in the column and goes by itself.
      const held = page.locator('.ch-side .ch-turn').filter({ hasText: w.start });
      await held.getByText(w.away).waitFor({ timeout: 8000 });
      if (process.env.BILDER) await page.screenshot({ path: process.env.BILDER + '/' + theme + '-gruppe-klingeln-fehler-' + language + '-' + label + '.png' });
      assert(!asked.length, 'nothing was taken: ' + asked);
      one.refused = true;
      await held.getByRole('button', { name: w.discard, exact: true }).click();
      await held.waitFor({ state: 'detached' });
    }
  }
  assert(!other.length, 'no other write: ' + other);
  assert(!errors.length, 'page errors: ' + errors);
  return results;
}
