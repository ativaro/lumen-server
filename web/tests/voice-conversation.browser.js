// The spoken conversation: a sentence ends after about a second, the chosen persona goes along, a run that needs her
// permission shows its card and goes on after her click, and reading aloud can be interrupted. Speech alone decides
// nothing. Mocked API, a tone nobody hears for a microphone, no server.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  const assert = (value, message) => { if (!value) throw Error(message); };
  const id = '40000000-0000-4000-8000-000000000001', turn = '40000000-0000-4000-8000-000000000002', told = '40000000-0000-4000-8000-000000000003';
  const before = { id, conversation_id: id, title: 'Guten Morgen', conversation_title: 'Guten Morgen', prompt: 'Guten Morgen',
    result: 'Guten Morgen.', kind: 'assistant', state: 'completed', error: null, can_write: true, revision: 1, created: '2026-12-26T08:00:00Z', attachments: [] };
  const run = { ...before, id: turn, parent_id: id, prompt: 'Was steht an?', result: '', state: 'running' };
  let looked = 0, spoken = run, woken = null, asks = [], steps = [], words = [], audio = 1, held = false;
  const posted = [], decisions = [], cancelled = [], voices = [], errors = [];
  // `then`: what stands after her next decision; `broken`: the voice fails for what Lumen says while it waits.
  let then = null, late = null, broken = false;
  const wav = seconds => {
    const data = Buffer.alloc(44 + 32000 * seconds);
    data.write('RIFF', 0); data.writeUInt32LE(data.length - 8, 4); data.write('WAVEfmt ', 8); data.writeUInt32LE(16, 16); data.writeUInt16LE(1, 20);
    data.writeUInt16LE(1, 22); data.writeUInt32LE(16000, 24); data.writeUInt32LE(32000, 28); data.writeUInt16LE(2, 32); data.writeUInt16LE(16, 34);
    data.write('data', 36); data.writeUInt32LE(data.length - 44, 40);
    return data;
  };
  const card = { id: 'request-1', title: 'Einladung an Ben senden?', body: 'Probe am Samstag um zehn.', note: 'Mit deiner Erlaubnis geht sie in deinem Namen hinaus.' };
  page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(() => {
    localStorage.setItem('lumen-language', 'de');
    window.microphones = 0;
    navigator.mediaDevices.getUserMedia = async () => {
      window.microphones++;
      const context = new AudioContext({ sinkId: { type: 'none' } }), tone = context.createOscillator(), gain = context.createGain(), stream = context.createMediaStreamDestination();
      tone.connect(gain); gain.connect(stream); tone.start(); await context.resume();
      window.quiet = () => { gain.gain.value = 0; return performance.now(); };
      return stream.stream;
    };
  });
  await page.unrouteAll({ behavior: 'wait' });
  await page.route('**/api/**', route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname.slice(4), send = json => route.fulfill({ json });
    const post = request.method() === 'POST';
    if (path === '/me') return send({ user: { id: '30000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic' }, can_create: true });
    if (path === '/health') return send({ worker: true });
    if (path === '/speech/status') return send({ ready: true });
    if (path === '/voice/status') return send({ ready: true, resources: true });
    if (path === '/speech/dictate') return send({ text: 'Ja, erlauben.' });
    if (path === '/persona') return send({ profile: {}, revision: 1, fields: [], presets: [{ id: 'short', title: 'Knapp', description: '', traits: {}, example: '' }] });
    if (path === '/tasks' && post) { posted.push(request.postDataJSON()); return send(spoken); }
    if (path.endsWith('/cancel')) { cancelled.push(path.split('/')[2]); return send(spoken); }
    if (path === '/tasks/' + turn) return send(spoken);
    if (path === '/tasks/' + told) return send(woken);
    if (path === '/tasks/' + turn + '/tool-approvals') {
      const now = asks;
      // The second question comes only after the card has read once more for her click: that read finds nothing.
      if (late && url.searchParams.has('repeat')) { [spoken, asks] = late; late = null; held = false; }
      return send(now);
    }
    if (post && path === '/tasks/' + turn + '/approvals/tool/request-1') {
      const allow = request.postDataJSON().allow;
      decisions.push(allow); asks = [];
      spoken = { ...spoken, state: 'completed', result: 'Erledigt ist erledigt.' };
      if (then) { late = then; then = null; asks = []; spoken = { ...run, revision: 3 }; }
      return send({ state: allow ? 'queued' : 'declined' });
    }
    if (path === '/acts') return send(url.searchParams.get('tasks')?.includes(turn) ? steps : []);
    if (post && path === '/acts/decision') {
      decisions.push(request.postDataJSON().allow);
      steps = steps.map(step => ({ ...step, state: 'done', can_decide: false, can_undo: false }));
      woken = { ...run, id: told, parent_id: turn, state: 'completed', result: 'Die Notiz ist angelegt.', woken: true };
      return send({});
    }
    if (path === '/media/speak') {
      const text = request.postDataJSON().text;
      words.push(text); voices.push('voice');
      return send({ id: 'voice', state: broken && text.startsWith('Lumen wartet') ? 'failed' : held ? 'running' : 'completed', artifact_id: 'voice' });
    }
    if (path === '/tasks/' + turn + '/approvals/tool/request-3/browser') return route.fulfill({ status: 409, json: { detail: 'Kein Browser in dieser Probe.' } });
    if (path === '/tasks/voice') return send({ id: 'voice', state: held ? 'running' : 'completed', artifact_id: 'voice' });
    if (path === '/files/voice/content') return route.fulfill({ contentType: 'audio/wav', body: wav(audio) });
    if (path === '/tasks') return send([before]);
    if (path === '/tasks/' + id) return send(before);
    if (path === '/conversations/' + id) return send(woken && ++looked > 2 ? woken : spoken);
    if (path === '/conversations') return send({ items: [before], next: null });
    if (path === '/notifications') return send({ items: [], next: null, unread: 0 });
    if (path === '/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (path.endsWith('/sources')) return send({ items: [], unavailable: 0 });
    if (/\/(tools|history|proposals|tool-approvals)$/.test(path) || ['/services', '/documents', '/files'].includes(path)) return send([]);
    return send({ items: [], sources: [], changes: [] });
  });
  await page.setViewportSize({ width: 1440, height: 1000 });
  const panel = page.getByRole('region', { name: 'Diktieren', exact: true });
  const button = name => panel.getByRole('button', { name, exact: true });
  const until = async (check, what) => { for (let tries = 0; tries < 150; tries++) { if (await check()) return; await page.waitForTimeout(100); } throw Error(what + ' | ' + (await panel.innerText().catch(() => ''))); };
  const microphones = () => page.evaluate(() => window.microphones);
  const listening = count => until(async () => await microphones() === count && await panel.getByText(/Lumen hört zu/).isVisible()
    && await page.evaluate(() => document.querySelector('.recorder-meter')?.value > 0.05), 'No microphone number ' + count);
  const listen = async (persona = '') => {
    looked = 0; spoken = run; woken = null; asks = []; steps = []; words = []; held = false; audio = 1; then = null; late = null; broken = false;
    posted.length = decisions.length = cancelled.length = 0;
    await page.goto(origin + '/?app=conversations&task=' + id);
    if (persona) await page.getByLabel('Persona für dieses Gespräch').selectOption(persona);
    await page.locator('.composer-tool[aria-label="Diktieren"]').click();
    await button('Gespräch').click();
    await button('Gespräch starten').click();
    await listening(1);
  };
  const sent = () => button('Aufnahme beenden').click();
  const hide = hidden => page.evaluate(hidden => {
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
    document.dispatchEvent(new Event('visibilitychange'));
  }, hidden);
  const shots = async name => {
    for (const [width, height, size] of [[1440, 1000, 'wide'], [390, 844, 'small']]) for (const colorScheme of ['light', 'dark']) {
      await page.setViewportSize({ width, height });
      await page.emulateMedia({ colorScheme });
      await page.evaluate(theme => { document.documentElement.dataset.theme = theme; }, colorScheme === 'light' ? 'atelier' : 'graphite');
      await page.waitForTimeout(300);
      const box = await panel.boundingBox();
      assert(box.x >= 0 && box.x + box.width <= width + 1, `${name}: the panel leaves a ${width} px screen: ${box.x} ${box.width}`);
      // The heading with its way to close is not cut off by what surrounds the input.
      assert(await button('Schließen').evaluate(el => { const r = el.getBoundingClientRect(); return el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)); }),
        `${name}: the head of the panel is cut off at ${width} px ${colorScheme}`);
      if (typeof screenshot === 'function') await screenshot(`${name}-${size}-${colorScheme}`);
    }
    await page.setViewportSize({ width: 1440, height: 1000 });
  };

  // A sentence ends by itself about a second after she stops, and the chosen persona goes along as typed.
  await listen('short');
  await page.waitForTimeout(1500);
  const stopped = await page.evaluate(() => window.quiet());
  await until(() => posted.length, 'Nothing was sent');
  const waited = await page.evaluate(at => performance.now() - at, stopped);
  console.log('sent after silence, ms:', Math.round(waited));
  assert(waited < 2400, 'The sentence ends too late: ' + waited);
  assert(posted[0].persona_choice === 'short' && posted[0].kind === 'assistant' && posted[0].parent_id === id, 'What is asked: ' + JSON.stringify(posted[0]));

  // The run needs her permission: the card stands in the conversation, it is said, and nothing listens.
  await listen();
  asks = [card];
  await sent();
  await until(() => posted.length, 'Nothing was sent');
  assert(posted[0].persona_choice === '', 'Her own persona is said as typed: ' + JSON.stringify(posted[0]));
  spoken = { ...run, state: 'waiting_approval' };
  await button('Erlauben').waitFor();
  await until(() => words.length, 'The permission is not said');
  assert(words[0] === 'Lumen wartet auf deine Entscheidung.', 'Said: ' + words[0]);
  await hide(true);
  await page.waitForTimeout(2500);
  await hide(false);
  assert(!cancelled.length && !decisions.length && await microphones() === 1, `While she decides: cancelled ${cancelled}, decided ${decisions}, microphones ${await microphones()}`);
  assert(await panel.getByRole('alert').count() === 0, 'No error while she decides');
  await shots('approval');
  await button('Erlauben').click();
  await until(() => words.includes('Erledigt ist erledigt.'), 'The answer is not read after her click');
  await listening(2);
  assert(decisions.join() === 'true' && !cancelled.length, 'Decided by her click: ' + decisions);

  // „Nicht jetzt“ goes on as well.
  await listen();
  asks = [card]; spoken = { ...run, state: 'waiting_approval' };
  await sent();
  await button('Nicht jetzt').click();
  await listening(2);
  assert(decisions.join() === 'false', 'Declined by her click: ' + decisions);

  // The run asks a second time before it was looked at again: she answers while the first announcement is still made.
  await listen();
  asks = [card]; held = true; spoken = { ...run, state: 'waiting_approval', revision: 2 };
  then = [{ ...run, state: 'waiting_approval', revision: 4 }, [{ ...card, id: 'request-2', title: 'Auch an Carla senden?' }]];
  await sent();
  await until(() => words.length, 'The permission is not said');
  await button('Erlauben').click();
  await panel.getByRole('heading', { name: 'Auch an Carla senden?' }).waitFor({ timeout: 8000 });
  await until(() => words.filter(text => text.startsWith('Lumen wartet')).length === 2, 'The second question is not said');
  await button('Gespräch beenden').click();

  // Escape leaves the browser she signs in with, not the conversation: the run goes on waiting for her.
  await listen();
  asks = [{ id: 'request-3', title: 'Lumen braucht deine Anmeldung', body: 'Melde dich an.', lines: [{ label: 'Browser', field: { at: 0, name: 'browser', type: 'browser', label: 'Browser öffnen' } }] }];
  spoken = { ...run, state: 'waiting_approval' };
  await sent();
  await button('Browser öffnen').click();
  const view = page.locator('dialog.browser-view');
  await view.waitFor();
  await page.keyboard.press('Escape');
  await view.waitFor({ state: 'detached' });
  await page.waitForTimeout(800);
  assert(!cancelled.length && await panel.isVisible() && await button('Browser öffnen').isVisible(), 'Escape in the browser ended the conversation: ' + cancelled);
  await button('Gespräch beenden').click();

  // A run that waits for work it started asks nothing of her: it goes on, without a card.
  await listen();
  spoken = { ...run, state: 'waiting_approval', waits_for_part: true };
  await sent();
  await page.waitForTimeout(2500);
  assert(await panel.getByText('Lumen denkt …').isVisible() && !words.length && await panel.getByRole('alert').count() === 0, 'Waiting for its own work');

  // Ending the conversation while the permission is being said takes the run back as ending always did.
  await listen();
  asks = [card]; held = true; spoken = { ...run, state: 'waiting_approval' };
  await sent();
  await until(() => words.length, 'The permission is not said');
  await button('Gespräch beenden').click();
  await until(() => cancelled.includes(turn) && cancelled.includes('voice'), 'Ended: ' + cancelled);

  // A finished run that holds a step: the card, then the turn that tells what became of it, which the next one follows.
  await listen();
  await page.setViewportSize({ width: 390, height: 844 });
  const long = 'Soll ich die Notiz anlegen? ' + 'Sie hält fest, was wir besprochen haben. '.repeat(20);
  spoken = { ...run, state: 'completed', result: long };
  steps = [{ id: 'step-1', task_id: turn, area: 'notes', title: 'Notiz anlegen', state: 'proposed', asked: true, can_decide: true, can_undo: false, why: [], step: { kind: 'tool', tool: 'lumen_notes_create', arguments: { title: 'Probe' } }, error: '', created: '2026-12-26T08:00:00Z' }];
  await sent();
  await button('Erlauben').waitFor();
  await until(() => words.includes('Lumen wartet auf deine Entscheidung.'), 'The permission is not said');
  await page.waitForTimeout(1500);
  await until(() => button('Erlauben').evaluate(el => { const r = el.getBoundingClientRect(); return el.contains(document.elementFromPoint(r.x + r.width / 2, r.y + r.height / 2)); }), 'The buttons of the card are out of view');
  if (typeof screenshot === 'function') await screenshot('step-long-answer-small');
  await page.setViewportSize({ width: 1440, height: 1000 });
  assert(words[0] === long.trim() && !decisions.length && await microphones() === 1, 'Held step: ' + words + await microphones());
  await shots('step');
  spoken = { ...spoken };
  await button('Erlauben').click();
  await until(() => words.includes('Die Notiz ist angelegt.'), 'What became of it is not read');
  await listening(2);
  steps = [];
  await sent();
  await until(() => posted.length > 1, 'No next turn');
  assert(posted[1].parent_id === told, 'The next question follows the turn that told: ' + posted[1].parent_id);

  // The voice that would say it waits fails: the card of the held step stays all the same.
  await listen();
  broken = true; spoken = { ...run, state: 'completed', result: 'Soll ich die Notiz anlegen?' };
  steps = [{ id: 'step-1', task_id: turn, area: 'notes', title: 'Notiz anlegen', state: 'proposed', asked: true, can_decide: true, can_undo: false, why: [], step: { kind: 'tool', tool: 'lumen_notes_create', arguments: {} }, error: '', created: '2026-12-26T08:00:00Z' }];
  await sent();
  await until(() => words.includes('Lumen wartet auf deine Entscheidung.'), 'The permission is not said');
  await page.waitForTimeout(1500);
  assert(await button('Erlauben').isVisible(), 'A failed voice took the card away');
  await button('Gespräch beenden').click();

  // A finished run without words still shows its step, and nothing is called too long.
  await listen();
  spoken = { ...run, state: 'completed', result: '' };
  steps = [{ id: 'step-1', task_id: turn, area: 'notes', title: 'Notiz anlegen', state: 'proposed', asked: true, can_decide: true, can_undo: false, why: [], step: { kind: 'tool', tool: 'lumen_notes_create', arguments: {} }, error: '', created: '2026-12-26T08:00:00Z' }];
  await sent();
  await button('Erlauben').waitFor();
  await until(() => words.includes('Lumen wartet auf deine Entscheidung.'), 'The permission is not said');
  assert(words.length === 1 && await panel.getByRole('alert').count() === 0, 'Without words: ' + words);

  // A run that ends while it waits takes its card along: the next recording is one like any other.
  await listen();
  asks = [card]; spoken = { ...run, state: 'waiting_approval' };
  await sent();
  await button('Erlauben').waitFor();
  asks = []; spoken = { ...run, state: 'cancelled' };
  await button('Gespräch starten').waitFor();
  spoken = run; posted.length = 0;
  await button('Gespräch starten').click();
  await listening(2);
  assert(await button('Erlauben').count() === 0, 'The old card stands beside the open microphone');
  await hide(true);
  await button('Gespräch starten').waitFor();
  await page.waitForTimeout(500);
  assert(!posted.length, 'A hidden page ends the recording: ' + posted.length);
  await hide(false);

  // While Lumen reads aloud she can interrupt: the sound stops and it listens.
  await listen();
  spoken = { ...run, state: 'completed', result: 'Eine lange Antwort.' }; audio = 30;
  await sent();
  await button('Unterbrechen und sprechen').waitFor();
  await shots('speaking');
  await button('Unterbrechen und sprechen').click();
  await listening(2);
  assert(await page.evaluate(() => document.querySelector('.dictation audio').paused), 'The sound goes on');
  assert(!errors.length, 'No page errors: ' + errors.join('; '));
}
