async (page, screenshot) => {
  // The card that asks for her yes: its two buttons are the Panorama buttons of the reference (36 px, 12 px, "Nicht jetzt" with
  // a line; a finger still gets 44 px), and in the low sheet of a phone a tall card keeps them in view. Glass and Midnight, 1440
  // and 375. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [];
  const person = (id, name) => ({ id: '40000000-0000-4000-8000-00000000000' + id, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + id, admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben');
  const chat = '60000000-0000-4000-8000-000000000001', names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const members = [anna, ben].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0 }));
  const head = { id: chat, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, members };
  const now = Date.now(), at = seq => new Date(now - (30 - seq) * 60000).toISOString();
  const messages = [{ id: '70000000-0000-4000-8000-000000000001', seq: 1, sender: ben.id, text: 'Zement ist bestellt, kommt Donnerstag.', note: null, about: null, created: at(1) }];
  const plan = '90000000-0000-4000-8000-000000000002';
  let scenario = 'steps';
  const task = '90000000-0000-4000-8000-000000000001', project = 'a0000000-0000-4000-8000-000000000001';
  const held = (id, tool, args, back) => ({ id, task_id: task, can_decide: true, can_undo: false, area: 'tasks', title: 'Änderung von Lumen', state: 'proposed', asked: true, error: '', created: at(20),
    why: ['Dieser Auftrag hat Fremdes gelesen, etwa Nachrichten, Mails oder Webseiten. Darum erst mit deiner Erlaubnis.'], step: { kind: 'tool', tool, arguments: args, back }, names: { [project]: 'Haus' } });
  // A chain of three steps on one project: taller than the sheet of a phone.
  const acts = [
    held('d1', 'lumen_project_task_create', { project_id: project, title: 'Zähler im Keller ablesen und den Stand in die Notiz zum Umzug schreiben' }, 'project_task'),
    held('d2', 'lumen_project_update', { project_id: project, revision: 3, title: 'Haus und Hof', notes: 'Ein langer Satz über den Umbau, der mehrere Zeilen füllt.\nZweite Zeile.' }, 'project_update'),
    held('d3', 'lumen_project_link', { project_id: project, revision: 3, kind: 'note', resource_id: 'n1' }, 'project_link'),
  ];
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => { const query = new URLSearchParams(location.search); localStorage.setItem('lumen-language', query.get('lang') || 'de'); const theme = query.get('theme'); if (theme) localStorage.setItem('lumen-appearance', theme); });
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [{ ...head, unread: 0, last: messages.at(-1) }], names });
    if (path === '/api/chats/' + chat && method === 'GET') return send({ ...head, admin: false, messages, marks: [], reactions: [], links: [], names, pins: [], older: false, more: false,
      runs: scenario === 'plan'
        ? [{ task: plan, key: 'r2', message: null, created: at(20), state: 'waiting_approval', steps: 0, waiting: 1, question: 'Schreib Ben, dass der Zement angekommen ist.' }]
        : [{ task, key: 'r1', message: null, created: at(20), state: 'waiting_approval', steps: acts.length, waiting: acts.length, question: 'Leg die Aufgabe an, ändere den Titel und verknüpfe die Notiz.' }] });
    // The card of a plan (`ApprovalCard` of tool-approval.tsx: a message to send, a mark, a guest, a command).
    if (path === '/api/tasks/' + plan + '/tool-approvals') return send([{ id: 'ask1', title: 'Nachricht in „Gartenhaus“ senden?', body: 'Danke, der Zement ist angekommen.', lines: [{ label: 'Antwort auf', text: 'Ben: Zement ist bestellt, kommt Donnerstag.' }], note: 'Mit deiner Erlaubnis wird sie gesendet.' }]);
    if (path === '/api/tasks/' + task + '/tool-approvals') return send([]);
    if (path === '/api/chats/' + chat + '/read') return send({});
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (path === '/api/acts') return send(acts);
    if (path === '/api/calendar/overview') return send([]);
    if (path === '/api/calendar/search') return send({ items: [], next: null, total: 0, complete: true });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions'].includes(path)) return send([]);
    return send({});
  });
  let coarse = false;
  // Where the finger is the pointer the hit area stays 44 px: switched on by the browser itself (Chromium), page by page.
  const touch = await page.context().newCDPSession(page).catch(() => null);
  const results = {};
  for (const which of ['steps', 'plan']) for (const lang of ['de', 'en']) for (const theme of ['glass', 'midnight']) for (const size of [{ width: 1440, height: 900 }, { width: 375, height: 780 }]) {
    scenario = which;
    const label = which + '-' + lang + '-' + theme + '-' + size.width, one = results[label] = {}, words = lang === 'de' ? ['Lumen öffnen', 'Erlauben', 'Nicht jetzt'] : ['Open Lumen', 'Allow', 'Not now'];
    await page.setViewportSize(size);
    await page.goto(origin + '/?app=chat&chat=' + chat + '&theme=' + theme + '&lang=' + lang);
    await page.getByRole('button', { name: words[0] }).click();
    coarse = await page.evaluate(() => matchMedia('(pointer: coarse)').matches);
    const allow = page.getByRole('button', { name: words[1], exact: true }), later = page.getByRole('button', { name: words[2], exact: true });
    await allow.waitFor();
    const look = (button) => button.evaluate(el => { const s = getComputedStyle(el), r = el.getBoundingClientRect(); return { height: r.height, font: s.fontSize, border: s.borderTopWidth, borderColor: s.borderTopColor, background: s.backgroundColor, radius: s.borderTopLeftRadius }; });
    const a = one.allow = await look(allow), b = one.later = await look(later);
    // Reference (docs/lumen-panorama/reference.html, measured in Glas and Mitternacht): its action buttons Speichern, Abbrechen, Senden are
    // 36.2 px high with 14 px type, line 1.3 and 8px 11px; "Abbrechen" has the line of the theme. A finger or a phone: 44.
    const height = coarse || size.width <= 760 ? 44 : 36;
    assert(Math.abs(a.height - height) < 1 && Math.abs(b.height - height) < 1, label + ': the buttons are ' + height + ' px high: ' + JSON.stringify([a, b]));
    assert(a.font === '14px' && b.font === '14px', label + ': 14 px: ' + JSON.stringify([a.font, b.font]));
    assert(b.border === '1px' && b.borderColor !== 'rgba(0, 0, 0, 0)', label + ': "Nicht jetzt" has a line: ' + JSON.stringify(b));
    assert(a.background !== b.background, label + ': Erlauben is the accent button');
    // The fill of the reference's secondary button is its --lr-button: Glas rgb(43, 67, 80), Mitternacht rgb(29, 40, 59).
    const fill = { glass: 'rgb(43, 67, 80)', midnight: 'rgb(29, 40, 59)' }[theme];
    assert(b.background === fill, label + ': "Nicht jetzt" has the fill of the reference: ' + b.background);
    // Of a tall card, the buttons stay in view while the card is read from its top.
    one.view = await page.evaluate(() => {
      const body = document.querySelector('.ch-sidebody'), card = document.querySelector('.ch-sidebody .approval-card');
      body.scrollTop = 0;
      const view = body.getBoundingClientRect(), buttons = [...card.querySelectorAll('.inline-actions button')].map(el => el.getBoundingClientRect());
      return { body: [view.top, view.bottom], card: card.getBoundingClientRect().height, tall: card.getBoundingClientRect().height > view.height, buttons: buttons.map(r => [r.top, r.bottom]) };
    });
    const [top, bottom] = one.view.body;
    assert(one.view.buttons.every(([from, to]) => from >= top - 0.5 && to <= bottom + 0.5), label + ': both buttons are in view without scrolling: ' + JSON.stringify(one.view));
    // A tall card: its bar rests on the edge of the sheet, no strip of the card shows under it (the bar has 8 px below the buttons).
    if (one.view.tall) assert(Math.abs(bottom - (one.view.buttons[0][1] + 8)) < 1, label + ': no strip under the bar: ' + JSON.stringify(one.view));
    // …and what is under them is not read through them.
    assert(await allow.evaluate(el => document.elementFromPoint(el.getBoundingClientRect().x + 4, el.getBoundingClientRect().y + 4) === el), label + ': nothing covers Erlauben');
    one.overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    assert(one.overflow === 0, label + ': no sideways scroll');
    await screenshot?.('card-' + label + (coarse ? '-touch' : ''));
    if (touch && !coarse) {
      await touch.send('Emulation.setTouchEmulationEnabled', { enabled: true, maxTouchPoints: 1 });
      one.finger = await page.evaluate(() => [...document.querySelectorAll('.approval-card .inline-actions button')].map(el => el.getBoundingClientRect().height));
      await screenshot?.('card-' + label + '-touch');
      await touch.send('Emulation.setTouchEmulationEnabled', { enabled: false });
      one.fingerView = await page.evaluate(() => { const view = document.querySelector('.ch-sidebody').getBoundingClientRect(); return [...document.querySelectorAll('.approval-card .inline-actions button')].every(el => { const r = el.getBoundingClientRect(); return r.top >= view.top - 0.5 && r.bottom <= view.bottom + 0.5; }); });
      assert(one.fingerView, label + ': with a finger the buttons stay in view too');
      assert(one.finger.length === 2 && one.finger.every(height => Math.abs(height - 44) < 1), label + ': a finger gets 44 px: ' + JSON.stringify(one.finger));
    }
  }
  assert(!errors.length, 'page errors: ' + errors.join(' | '));
  return results;
}
