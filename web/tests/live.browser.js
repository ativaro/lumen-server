// Talking live at the conversation (web/src/live.tsx): each delegation becomes one ordinary turn or a message to the
// run that works, with her transcript as its text; nothing is sent twice; a run that waits shows its card and a spoken
// yes decides nothing; results go back to the voice whole; ending closes the microphone and the connection. Replaced
// WebRTC and microphone, a mocked API, no provider, no sound.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  const assert = (value, message) => { if (!value) throw Error(message); };
  const me = '30000000-0000-4000-8000-000000000001', first = '40000000-0000-4000-8000-000000000001';
  const base = { id: first, conversation_id: first, title: 'Guten Morgen', conversation_title: 'Guten Morgen', prompt: 'Guten Morgen',
    result: 'Guten Morgen.', kind: 'assistant', state: 'completed', target: 'server', error: null, can_write: true, actor_id: me,
    read_by_chat: false, revision: 1, created: '2026-12-26T08:00:00Z', attachments: [], said: [] };
  const live = { provider: 'openai', base_url: '', model: 'openai/gpt-live-1.2', has_key: true, configured: true, consent: true, address_approved: true };
  const card = { id: 'request-1', title: 'Einladung an Ben senden?', body: 'Probe am Samstag um zehn.', note: 'Mit deiner Erlaubnis geht sie in deinem Namen hinaus.' };
  let rows, posted, said, asks, steps, opened, decisions, cancelled, connection, sayMode, postMode, gate, opening, missing;
  const fresh = () => {
    rows = new Map([[first, structuredClone(base)]]); posted = []; said = []; asks = {}; steps = {}; opened = []; decisions = []; cancelled = [];
    connection = { ...live }; sayMode = ''; postMode = ''; gate = null; opening = null; missing = '';
  };
  fresh();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(() => {
    localStorage.setItem('lumen-language', 'de');
    const rtc = window.rtc = { peers: [], sent: [], tracks: [], denied: false };
    navigator.mediaDevices.getUserMedia = async () => {
      if (rtc.hold) await new Promise(resolve => { rtc.letMic = resolve; });
      if (rtc.denied) throw new DOMException('denied', 'NotAllowedError');
      const context = new AudioContext({ sinkId: { type: 'none' } }), tone = context.createOscillator(), out = context.createMediaStreamDestination();
      tone.connect(out); tone.start(); await context.resume();
      rtc.tracks.push(...out.stream.getTracks());
      return out.stream;
    };
    window.RTCPeerConnection = class {
      constructor() { this.iceGatheringState = 'complete'; this.connectionState = 'new'; this.closed = false; rtc.peers.push(this); }
      addEventListener() {}
      addTrack() {}
      createDataChannel(label) {
        return this.channel = { label, readyState: 'connecting', send: data => rtc.sent.push(JSON.parse(data)), close() {} };
      }
      async createOffer() { return { type: 'offer', sdp: 'v=0\r\no=- offer\r\n' }; }
      async setLocalDescription(description) { this.localDescription = description; }
      async setRemoteDescription(description) {
        this.remote = description; this.connectionState = 'connected';
        this.channel.readyState = 'open'; this.channel.onopen?.();
      }
      close() { this.closed = true; this.connectionState = 'closed'; if (this.channel) this.channel.readyState = 'closed'; }
    };
    window.emit = event => rtc.peers.at(-1).channel.onmessage?.({ data: JSON.stringify(event) });
  });
  await page.unrouteAll({ behavior: 'wait' });
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname.slice(4), post = request.method() === 'POST';
    const send = json => route.fulfill({ json }), refuse = (status, detail) => route.fulfill({ status, json: { detail } });
    const id = path.split('/')[2];
    if (path === '/me') return send({ user: { id: me, name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic' }, can_create: true });
    if (path === '/health') return send({ worker: true });
    if (path === '/provider') return send({ live: connection });
    if (path === '/persona') return send({ profile: {}, revision: 1, fields: [], presets: [] });
    if (path === '/live' && post) { opened.push(request.postDataJSON()); if (opening) await opening; return send({ sdp: 'v=0\r\no=- answer\r\n' }); }
    if (path === '/tasks' && post) {
      const body = request.postDataJSON();
      posted.push(body);
      if (gate) await gate;
      if (postMode === 'silent') return route.abort();
      if (postMode === 'fail') return refuse(500, 'Lumen ist gerade nicht erreichbar.');
      let row = [...rows.values()].find(row => row.key === body.idempotency_key);
      if (!row) {
        const next = '40000000-0000-4000-8000-0000000001' + String(rows.size).padStart(2, '0');
        row = { ...structuredClone(base), id: next, key: body.idempotency_key, parent_id: body.parent_id,
          conversation_id: body.parent_id ? rows.get(body.parent_id).conversation_id : next, prompt: body.prompt, result: '', state: 'running',
          created: `2026-12-26T08:${String(rows.size).padStart(2, '0')}:00Z` };
        rows.set(next, row);
      }
      return send(row);
    }
    if (path.endsWith('/say')) {
      const body = request.postDataJSON(), row = rows.get(id);
      said.push({ id, ...body });
      if (sayMode === 'closed') return refuse(409, 'Dieser Auftrag nimmt keine Nachricht mehr an.');
      if (!row.said.some(entry => entry.key === body.key)) { row.said.push({ key: body.key, text: body.text, read: false }); row.revision++; }
      const lost = sayMode === 'lost';
      sayMode = '';
      if (gate) await gate;
      if (lost) return route.abort();
      return send(row);
    }
    if (post && path.endsWith('/cancel')) { cancelled.push(id); return send(rows.get(id)); }
    if (post && path.includes('/approvals/tool/')) {
      decisions.push(request.postDataJSON().allow); asks[id] = [];
      Object.assign(rows.get(id), { state: 'completed', result: 'Die Einladung ist gesendet.', revision: rows.get(id).revision + 1 });
      return send({ state: 'queued' });
    }
    if (post && path === '/acts/decision') { decisions.push('acts'); return send({}); }
    if (path === '/acts') return send(steps[url.searchParams.get('tasks')] ?? []);
    if (path.endsWith('/tool-approvals')) return send(asks[id] ?? []);
    if (path === '/tasks') return send([...rows.values()].reverse());
    if (path.endsWith('/file-updates')) return send({ files: [] });
    if (path === '/tasks/' + id && id === missing) return refuse(404, 'Auftrag nicht gefunden.');
    if (path === '/tasks/' + id && rows.has(id)) return send(rows.get(id));
    if (path.startsWith('/conversations/')) return send([...rows.values()].filter(row => row.conversation_id === id).at(-1));
    if (path === '/conversations') return send({ items: [rows.get(first)], next: null });
    if (path === '/notifications') return send({ items: [], next: null, unread: 0 });
    if (path === '/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (path.endsWith('/sources')) return send({ items: [], unavailable: 0 });
    if (/\/(tools|history|proposals)$/.test(path) || ['/services', '/documents', '/files'].includes(path)) return send([]);
    return send({ items: [], sources: [], changes: [] });
  });
  const button = page.getByRole('button', { name: 'Live reden', exact: true }), bar = page.getByRole('region', { name: 'Live reden', exact: true });
  const input = page.getByRole('textbox', { name: 'Nachricht an Lumen', exact: true });
  const until = async (check, what) => {
    for (let tries = 0; tries < 150; tries++) { if (await check()) return; await page.waitForTimeout(100); }
    throw Error(what + ' | ' + (await bar.innerText({ timeout: 200 }).catch(() => 'no bar')));
  };
  const says = text => until(async () => (await bar.innerText({ timeout: 200 }).catch(() => '')).includes(text), 'The bar does not say: ' + text);
  const rtc = what => page.evaluate(what => ({
    sent: window.rtc.sent, peers: window.rtc.peers.map(peer => peer.closed), tracks: window.rtc.tracks.map(track => [track.readyState, track.enabled]),
  })[what], what);
  const spoken = async delegation => (await rtc('sent')).filter(message => message.type === 'session.commentary.append' && (!delegation || message.delegation_id === delegation));
  const emit = event => page.evaluate(event => window.emit(event), event);
  const her = (delta, start_ms) => emit({ type: 'session.input_transcript.delta', delta, start_ms, end_ms: start_ms + 200 });
  const delegated = (delegation, offset_ms) => emit({ type: 'session.delegation.created', event_id: 'e-' + delegation, offset_ms,
    delegation: { id: delegation, type: 'delegation', target: 'client' } });
  const ask = async (delegation, words, at) => { await her(' ' + words, at); await delegated(delegation, at + 500); };
  let release;
  const newest = () => [...rows.values()].at(-1);
  const finish = (row, result, changes = {}) => Object.assign(row, { state: 'completed', result, revision: row.revision + 1, ...changes });
  const open = async (query = '?app=conversations&task=' + first) => { await page.goto(origin + '/' + query); await input.waitFor(); };
  const start = async () => { await button.click(); await says('Lumen hört zu'); };
  await page.setViewportSize({ width: 1280, height: 900 });

  // No key without all three, and none where others read.
  for (const [what, change] of [['not set up', () => { connection.configured = false; }], ['not allowed', () => { connection.consent = false; }],
    ['address withdrawn', () => { connection.address_approved = false; }], ['a project', () => { rows.get(first).project_context = { id: 'p', title: 'Garten', revision: 1 }; }],
    ['a chat reads along', () => { rows.get(first).read_by_chat = true; }], ['not hers', () => { rows.get(first).actor_id = 'someone'; }]]) {
    fresh(); change();
    await open();
    await page.waitForTimeout(600);
    assert(await input.isVisible() && await page.getByText('Diese Ansicht konnte nicht angezeigt werden.').count() === 0, 'The page broke with ' + what);
    assert(await button.count() === 0, 'A key although ' + what);
  }

  // Edges, each reported: muted before the microphone is there, the turn taken away, others reading along.
  const wrong = [];
  const edge = async (what, run) => {
    fresh(); await open();
    try { await run(); } catch (error) { wrong.push(what + ': ' + error.message.split('\n')[0]); }
  };
  await edge('muted while connecting', async () => {
    await page.evaluate(() => { window.rtc.hold = true; });
    await button.click();
    await bar.getByRole('button', { name: 'Stumm', exact: true }).click();
    await until(() => page.evaluate(() => !!window.rtc.letMic), 'The microphone is not asked for');
    await page.evaluate(() => window.rtc.letMic());
    await says('Mikrofon ist stumm');
    assert((await rtc('tracks')).at(-1)[1] === false, 'The microphone is open although muted');
    assert((await rtc('sent')).some(message => message.type === 'session.input_audio.mute'), 'The provider is not told');
  });
  await edge('the turn is gone', async () => {
    await start();
    missing = first;
    await page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
    await until(async () => await bar.count() === 0, 'The bar sticks');
    assert((await rtc('tracks')).every(([state]) => state === 'ended'), 'The microphone stays open');
    assert(await page.getByRole('button', { name: 'Diktieren', exact: true }).isEnabled(), 'Diktieren stays shut');
  });
  await edge('others read along', async () => {
    await start();
    await ask('s1', 'Nimm das Projekt dazu.', 1000);
    await until(() => posted.length === 1, 'No turn');
    // Shared and done in one: nothing of it goes to the voice.
    finish(newest(), 'Nur für das Projekt.', { project_context: { id: 'p', title: 'Garten', revision: 1 } });
    await says('Live reden geht nur in deinen eigenen Gesprächen, die niemand sonst liest.');
    await until(async () => (await rtc('tracks')).every(([state]) => state === 'ended'), 'The microphone stays open');
    await page.waitForTimeout(1000);
    assert((await spoken()).length === 0, 'Spoken where others read: ' + JSON.stringify(await spoken()));
    await emit({ type: 'session.closed', reason: 'close_requested' });
    assert(await button.count() === 0, 'Still offered');
  });
  assert(!wrong.length, wrong.join(' || '));

  // Start: the microphone, then the session with the newest turn of the conversation; who receives the sound is said.
  fresh();
  await open();
  await input.fill('Ein angefangener Entwurf');
  await start();
  assert(opened.length === 1 && opened[0].parent_id === first && opened[0].sdp.includes('offer'), 'Opened with: ' + JSON.stringify(opened));
  await says('Ton und vorgelesene Antworten gehen an OpenAI.');
  // The region of the test browser is Swiss: a decimal point.
  await says('höchstens etwa 0.01 US-Dollar (Listenpreis vom 01.01.2027)');
  assert(await page.getByRole('button', { name: 'Diktieren', exact: true }).isDisabled(), 'Diktieren records beside talking live');
  assert(await button.getAttribute('aria-pressed') === 'true', 'The key says it is on');
  assert(await bar.getByRole('status').first().innerText() === 'Lumen hört zu', 'The state is announced alone');

  // One delegation, one turn, in her words; the same delegation again is nothing.
  await her('Was steht ', 400); await her('heute an?', 800); await delegated('d1', 1500); await delegated('d1', 1500);
  await until(() => posted.length === 1, 'No turn');
  assert(posted[0].prompt === 'Was steht heute an?' && posted[0].parent_id === first && posted[0].kind === 'assistant', 'The order: ' + JSON.stringify(posted[0]));
  await says('Lumen arbeitet');
  assert(await input.inputValue() === 'Ein angefangener Entwurf', 'Her draft is gone');
  await says('Du: Was steht heute an?');
  const turn = newest();
  // While it works, more words are a message to it: a new delegation, and a fragment that arrives late.
  await ask('d2', 'Und morgen?', 3000);
  await until(() => said.length === 1, 'No message to the run');
  assert(said[0].id === turn.id && said[0].text === 'Und morgen?' && posted.length === 1, 'Added: ' + JSON.stringify(said));
  await her(' Auch Freitag.', 3200);
  await until(() => said.length === 2, 'The late fragment is lost');
  assert(said[1].text === 'Auch Freitag.' && said[1].key !== said[0].key, 'Late words: ' + JSON.stringify(said[1]));
  assert((await spoken()).length === 0, 'Nothing to speak yet');

  // The result goes back whole, in parts the provider takes, and counts as read only once the voice speaks.
  const long = 'Am Dienstag um zehn Uhr ist Probe mit Ben, danach Mittagessen für vier. '.repeat(20).trim();
  turn.said.forEach(entry => { entry.read = true; });
  finish(turn, long);
  await until(async () => (await spoken('d2')).length > 1, 'The result is not spoken');
  const parts = await spoken('d2');
  assert(parts.map(part => part.content).join('') === long, 'Something is left out');
  assert(parts.every(part => new TextEncoder().encode(part.content).length <= 500 && part.event_id), 'A part is too long');
  await says('Vorgelesen wurde sie noch nicht.');
  await emit({ type: 'session.commentary.appended', client_event_id: parts[0].event_id });
  await emit({ type: 'session.output_transcript.delta', delta: 'Am Dienstag ist Probe.', start_ms: 5000, end_ms: 9000 });
  await says('Lumen spricht');
  await says('Die ganze Antwort steht im Gespräch.');
  await says('Lumen: Am Dienstag ist Probe.');
  await page.waitForTimeout(4500);
  assert((await spoken()).length === parts.length && posted.length === 1, 'Read or sent twice');

  // The session stays for the next turn; the run takes no word any more: 409 makes it the next turn, once, same key.
  await ask('d3', 'Lade Ben ein.', 12000);
  await until(() => posted.length === 2, 'No second turn');
  assert(posted[1].parent_id === turn.id, 'The next turn follows: ' + posted[1].parent_id);
  const second = newest();
  // Over on the server, not yet seen by the page.
  sayMode = 'closed';
  finish(second, 'Ben ist eingeladen.');
  await ask('d4', 'Und Carla auch.', 14000);
  await until(() => posted.length === 3, 'The refused message is lost');
  assert(said.length === 3 && posted[2].prompt === 'Und Carla auch.' && posted[2].parent_id === second.id
    && posted[2].idempotency_key === said[2].key && Object.keys(posted[2]).sort().join() === 'idempotency_key,parent_id,prompt',
    'As resend would: ' + JSON.stringify(posted[2]));
  sayMode = '';
  await until(async () => (await spoken()).some(part => part.content === 'Ben ist eingeladen.'), 'The turn the conversation went past is not read');
  await page.waitForTimeout(4500);
  assert(posted.length === 3, 'Sent twice after 409: ' + posted.length);

  // A message the run did not read becomes the next turn, once, under the same key.
  const third = newest();
  await ask('d5', 'Bring Brot mit.', 16000);
  await until(() => said.length === 4, 'No message');
  finish(third, 'Carla ist eingeladen.');
  await until(() => posted.length === 4, 'The unread message stays unread');
  assert(posted[3].prompt === 'Bring Brot mit.' && posted[3].parent_id === third.id && posted[3].idempotency_key === said[3].key, 'Unread: ' + JSON.stringify(posted[3]));
  await until(async () => (await spoken('d5')).some(part => part.content === 'Carla ist eingeladen.'), 'The result before it is not read');
  await page.waitForTimeout(4500);
  assert(posted.length === 4, 'Unread sent twice: ' + posted.length);

  // It waits for her: the card stands, the voice says so, and a spoken yes decides nothing.
  const fourth = newest();
  asks[fourth.id] = [card];
  Object.assign(fourth, { state: 'waiting_approval', revision: fourth.revision + 1 });
  await page.getByRole('button', { name: 'Erlauben', exact: true }).waitFor({ timeout: 15000 });
  await until(async () => (await spoken('d5')).some(part => part.content.includes('ein gesprochenes Ja erlaubt nichts')), 'The question is not said');
  await says('Lumen wartet auf deine Entscheidung.');
  if (typeof screenshot === 'function') await screenshot('waiting');
  await ask('d6', 'Ja, erlauben.', 20000);
  await until(() => said.length === 5, 'The spoken yes is a message like any other');
  await page.waitForTimeout(1000);
  assert(decisions.length === 0 && await page.getByRole('button', { name: 'Erlauben', exact: true }).isVisible(), 'A spoken yes decided: ' + decisions);
  fourth.said.forEach(entry => { entry.read = true; });
  await page.getByRole('button', { name: 'Erlauben', exact: true }).click();
  await until(async () => (await spoken('d6')).some(part => part.content === 'Die Einladung ist gesendet.'), 'Not read after her click');
  assert(decisions.join() === 'true', 'Decided by the click: ' + decisions);

  // A finished run that holds a step, and one that failed, are said as well.
  await ask('d7', 'Leg eine Notiz an.', 24000);
  await until(() => posted.length === 5, 'No turn');
  const held = newest();
  steps[held.id] = [{ id: 'step-1', task_id: held.id, area: 'notes', title: 'Notiz anlegen', state: 'proposed', asked: true, can_decide: true,
    can_undo: false, why: [], step: { kind: 'tool', tool: 'lumen_notes_create', arguments: {} }, error: '', created: base.created }];
  finish(held, '');
  await until(async () => (await spoken('d7')).some(part => part.content.includes('ein gesprochenes Ja erlaubt nichts')), 'The held step is not said');
  await ask('d8', 'Noch etwas.', 26000);
  await until(() => posted.length === 6, 'No turn');
  Object.assign(newest(), { state: 'failed', error: 'Das Kontingent beim Anbieter ist ausgeschöpft.', revision: 2 });
  await until(async () => (await spoken('d8')).some(part => part.content.startsWith('Der Auftrag ist fehlgeschlagen.')), 'The failure is not said');

  // Asleep: a result is appended once and the bar says it was not read; awake, what was not taken goes once more.
  await ask('d9', 'Wie wird das Wetter?', 28000);
  await until(() => posted.length === 7, 'No turn');
  await emit({ type: 'session.paused' });
  finish(newest(), 'Morgen sonnig.');
  await until(async () => (await spoken('d9')).length === 1, 'Nothing appended while paused');
  await says('Pausiert. Sprich, um weiterzumachen.');
  await says('Vorgelesen wurde sie noch nicht.');
  if (typeof screenshot === 'function') await screenshot('asleep-unread');
  await emit({ type: 'session.resumed' });
  const again = await spoken('d9');
  assert(again.length === 2 && again[0].event_id === again[1].event_id, 'Resent: ' + JSON.stringify(again));

  // Mute takes the microphone's sound away; ending closes it and the connection, and the runs go on.
  await bar.getByRole('button', { name: 'Stumm', exact: true }).click();
  assert((await rtc('tracks')).at(-1)[1] === false && (await rtc('sent')).at(-1).type === 'session.input_audio.mute', 'Not muted');
  await emit({ type: 'session.paused' });
  await says('Mikrofon ist stumm');
  await emit({ type: 'session.resumed' });
  await ask('d10', 'Lies meine Mails.', 30000);
  await until(() => posted.length === 8, 'No turn');
  gate = new Promise(resolve => { release = resolve; });
  await ask('d11', 'Und die von gestern.', 32000);
  await until(() => said.length === 6, 'Not sent');
  await bar.getByRole('button', { name: 'Beenden', exact: true }).click();
  assert((await rtc('tracks')).every(([state]) => state === 'ended'), 'The microphone is still open');
  assert((await rtc('sent')).at(-1).type === 'session.close' && !(await rtc('peers')).at(-1), 'Closed without the last word');
  await emit({ type: 'session.closed', reason: 'close_requested', usage: { seconds: 9 } });
  await until(async () => (await rtc('peers')).at(-1), 'The connection stays open');
  assert(await bar.count() === 0 && cancelled.length === 0, 'Ending takes nothing back');
  assert(await button.evaluate(element => element === document.activeElement), 'The focus returns to the key');
  // What was under way arrives afterwards: she is writing by then, and the next key press must not open a session.
  await input.focus();
  release(); gate = null;
  await page.waitForTimeout(700);
  assert(await input.evaluate(element => element === document.activeElement), 'The focus jumps back to the key');

  // Two delegations before the first turn exists: one turn, then one message to it.
  fresh();
  await open();
  await start();
  gate = new Promise(resolve => { release = resolve; });
  await ask('d1', 'Erstens.', 1000);
  await until(() => posted.length === 1, 'No turn');
  await ask('d2', 'Zweitens.', 3000);
  await page.waitForTimeout(500);
  release(); gate = null;
  await until(() => said.length === 1, 'The second is lost');
  assert(posted.length === 1 && said[0].text === 'Zweitens.', 'Two turns: ' + posted.length);
  // The message arrived but its answer was lost: asked again under the same key, no turn.
  sayMode = 'lost';
  await ask('d3', 'Drittens.', 5000);
  await until(() => said.length === 3, 'Not asked again');
  assert(said[1].key === said[2].key && posted.length === 1 && newest().said.length === 2, 'Twice: ' + JSON.stringify(said));

  // The run reads it and ends while the answer is under way: asked again at that run, no second turn.
  sayMode = 'lost';
  gate = new Promise(resolve => { release = resolve; });
  await ask('d3b', 'Und dann.', 6000);
  await until(() => said.length === 4, 'Not sent');
  finish(newest(), 'Fertig.', { said: newest().said.map(entry => ({ ...entry, read: true })) });
  await until(async () => (await spoken()).some(part => part.content === 'Fertig.'), 'Not read');
  release(); gate = null;
  await until(() => said.length === 5 || posted.length > 1, 'Not asked again');
  assert(said[3].key === said[4]?.key && posted.length === 1, 'The same words twice: ' + posted.length);

  // The same, but the run had not read it: it becomes the next turn instead of lying there.
  await ask('d3e', 'Fünftens.', 6200);
  await until(() => posted.length === 2, 'No turn');
  sayMode = 'lost';
  gate = new Promise(resolve => { release = resolve; });
  await ask('d3f', 'Sechstens.', 6300);
  await until(() => said.length === 6, 'Not sent');
  finish(newest(), 'Schon fertig.');
  await until(async () => (await spoken()).some(part => part.content === 'Schon fertig.'), 'Not read');
  release(); gate = null;
  await until(() => posted.length === 3, 'The unread words lie there');
  assert(posted[2].prompt === 'Sechstens.', 'Another turn: ' + posted[2].prompt);
  finish(newest(), 'Auch fertig.');
  await until(async () => (await spoken()).some(part => part.content === 'Auch fertig.'), 'Not read');

  // No answer at all: it may have arrived, and the bar says just that.
  postMode = 'silent';
  await ask('d3c', 'Vielleicht.', 6600);
  await says('Vielleicht ist das Gesagte angekommen');
  assert(!(await bar.innerText()).includes('nicht an Lumen übergeben'), 'Claimed as not handed over');
  await input.fill('');

  // Lumen cannot take it: her words stand in the input, and the bar says so.
  postMode = 'fail';
  await ask('d4', 'Viertens.', 7000);
  await says('Das Gesagte wurde nicht an Lumen übergeben.');
  assert(await input.inputValue() === 'Viertens.', 'Her words are lost: ' + await input.inputValue());
  postMode = '';

  // Ended while words were under way that never got an answer: the bar says it, and can be closed.
  fresh();
  await open();
  await start();
  postMode = 'silent';
  gate = new Promise(resolve => { release = resolve; });
  await ask('d4b', 'Noch unterwegs.', 1000);
  await until(() => posted.length === 1, 'No turn');
  await bar.getByRole('button', { name: 'Beenden', exact: true }).click();
  assert(await bar.count() === 0, 'The bar stays');
  release(); gate = null;
  await says('Vielleicht ist das Gesagte angekommen');
  await says('Live reden ist beendet.');
  await bar.getByRole('button', { name: 'Schließen', exact: true }).click();
  assert(await bar.count() === 0, 'Not closed');
  await emit({ type: 'session.closed', reason: 'close_requested' });
  fresh();
  await open();
  await start();

  // Another conversation, another app, leaving the page and a lost connection end the session.
  const ended = async what => {
    await until(async () => (await rtc('tracks')).every(([state]) => state === 'ended'), 'The microphone stays open on ' + what);
    assert(what === 'a lost connection' || (await rtc('sent')).at(-1).type === 'session.close', 'No close on ' + what);
  };
  await input.fill('');
  await page.getByRole('button', { name: 'Neues Gespräch', exact: true }).click();
  await ended('another conversation');
  assert(await bar.count() === 0, 'The bar stays in the new conversation');
  fresh();
  await open();
  await start();
  await page.getByRole('button', { name: 'Compose', exact: true }).click();
  await ended('another app');
  await page.getByRole('navigation', { name: 'Gespräche und Werkzeuge' }).getByRole('button', { name: 'Gespräche', exact: true }).click();
  await input.waitFor();
  assert(await bar.count() === 0, 'It comes back by itself');
  await emit({ type: 'session.closed', reason: 'close_requested' });
  await start();
  await page.evaluate(() => dispatchEvent(new Event('pagehide')));
  await ended('leaving the page');
  await emit({ type: 'session.closed', reason: 'close_requested' });
  await open();
  await start();
  const before = (await rtc('peers')).length;
  await page.evaluate(() => { const peer = window.rtc.peers.at(-1); peer.connectionState = 'failed'; peer.onconnectionstatechange(); });
  await says('Die Sprachverbindung ist abgebrochen.');
  if (typeof screenshot === 'function') await screenshot('lost');
  await ended('a lost connection');
  await page.waitForTimeout(1500);
  assert((await rtc('peers')).length === before && (await rtc('peers')).at(-1), 'A quiet second try, or the connection stays');
  await bar.getByRole('button', { name: 'Schließen', exact: true }).click();

  // A refused microphone opens no session; another window of this browser that talks keeps this one out.
  opened = [];
  await page.evaluate(() => { window.rtc.denied = true; });
  await button.click();
  await says('Mikrofonzugriff abgelehnt.');
  assert(opened.length === 0, 'A session without a microphone');
  await page.evaluate(() => { window.rtc.denied = false; void navigator.locks.request('lumen-live', () => new Promise(resolve => { window.letGo = resolve; })); });
  await button.click();
  await says('Live reden läuft schon in einem anderen Fenster.');
  assert(opened.length === 0, 'Two sessions at once');
  await page.evaluate(() => window.letGo());
  // Ended while the session is still being opened: nothing stays open.
  let answer;
  opening = new Promise(resolve => { answer = resolve; });
  await button.click();
  await says('Verbinden …');
  await until(() => opened.length === 1, 'Not asked');
  await bar.getByRole('button', { name: 'Beenden', exact: true }).click();
  answer(); opening = null;
  await page.waitForTimeout(500);
  assert((await rtc('tracks')).every(([state]) => state === 'ended') && (await rtc('peers')).every(Boolean), 'Something stays open');

  // A new conversation begins with what she says.
  await open('?app=conversations');
  await start();
  await ask('n1', 'Neues Thema.', 1000);
  await until(() => posted.length && posted.at(-1).prompt === 'Neues Thema.', 'No first turn');
  assert(!posted.at(-1).parent_id && opened.at(-1).parent_id === undefined, 'A new conversation has no parent');
  await says('Lumen arbeitet');

  // The four themes, wide and narrow.
  await her(' Und was steht am Freitag an?', 4000);
  await emit({ type: 'session.output_transcript.delta', delta: 'Ich sehe nach.', start_ms: 5000, end_ms: 6000 });
  for (const width of [1280, 390]) {
    await page.setViewportSize({ width, height: width > 400 ? 900 : 844 });
    for (const theme of ['glass', 'graphite', 'atelier', 'midnight']) {
      await page.evaluate(theme => { document.documentElement.dataset.theme = theme; }, theme);
      await page.waitForTimeout(300);
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), `${theme} ${width}: something overflows`);
      const box = await bar.boundingBox();
      assert(box && box.x >= 0 && box.x + box.width <= width + 1, `${theme} ${width}: the bar leaves the screen`);
      if (width < 400) for (const key of [button, bar.getByRole('button', { name: 'Stumm', exact: true }), bar.getByRole('button', { name: 'Beenden', exact: true })]) {
        const size = await key.boundingBox();
        assert(size.height >= 44 && size.width >= 44, `${theme}: a key below 44 px: ${size.width}x${size.height}`);
      }
      if (typeof screenshot === 'function') await screenshot(`${theme}-${width}`);
    }
  }
  assert(errors.length === 0, errors.join('; '));
}
