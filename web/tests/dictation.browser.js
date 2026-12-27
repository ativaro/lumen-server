// The spoken conversation has no clock of its own: its task runs as long as a typed one would. A question to the server
// that fails, a hidden page and another conversation do not end it; "Gespräch beenden" does, and a task that is gone. A
// hidden page stops listening. Mocked API, a tone nobody hears for a microphone, no server.
async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  const assert = (value, message) => { if (!value) throw Error(message); };
  const id = '40000000-0000-4000-8000-000000000001', turn = '40000000-0000-4000-8000-000000000002';
  const before = { id, conversation_id: id, title: 'Guten Morgen', conversation_title: 'Guten Morgen', prompt: 'Guten Morgen',
    result: 'Guten Morgen.', kind: 'assistant', state: 'completed', error: null, can_write: true, revision: 1, created: '2026-12-26T08:00:00Z', attachments: [] };
  const answer = 'Heute steht nichts an.';
  let spoken = { ...before, id: turn, prompt: 'Was steht an?', result: '', state: 'running' };
  // `faults`: what the next questions for the task get instead of it; `held`: the answer to asking, not sent yet.
  let polls = 0, read = 0, asked = 0, voice = 'completed', faults = [], holding = false, held = null;
  const cancelled = [], errors = [];
  // A tenth of a second of silence.
  const wav = Buffer.alloc(44 + 3200);
  wav.write('RIFF', 0); wav.writeUInt32LE(36 + 3200, 4); wav.write('WAVEfmt ', 8); wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20);
  wav.writeUInt16LE(1, 22); wav.writeUInt32LE(16000, 24); wav.writeUInt32LE(32000, 28); wav.writeUInt16LE(2, 32); wav.writeUInt16LE(16, 34);
  wav.write('data', 36); wav.writeUInt32LE(3200, 40);
  page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(() => {
    localStorage.setItem('lumen-language', 'de');
    window.microphones = 0;
    navigator.mediaDevices.getUserMedia = async () => {
      window.microphones++;
      const context = new AudioContext({ sinkId: { type: 'none' } }), tone = context.createOscillator(), stream = context.createMediaStreamDestination();
      tone.connect(stream); tone.start(); await context.resume();
      return stream.stream;
    };
  });
  await page.route('**/api/**', route => {
    const request = route.request(), path = new URL(request.url()).pathname.slice(4), send = json => route.fulfill({ json });
    const refuse = (status, detail) => route.fulfill({ status, json: { detail } });
    if (path === '/me') return send({ user: { id: '30000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic' }, can_create: true });
    if (path === '/health') return send({ worker: true });
    if (path === '/speech/status') return send({ ready: true });
    if (path === '/voice/status') return send({ ready: true, resources: true });
    if (path === '/speech/dictate') return send({ text: 'Was steht an?' });
    if (path === '/tasks' && request.method() === 'POST') { asked++; if (holding) { held = route; return; } return send(spoken); }
    if (path === '/tasks/' + turn + '/cancel') { cancelled.push(turn); return send(spoken); }
    if (path === '/tasks/' + turn) {
      polls++;
      const fault = faults.shift();
      if (fault === 'busy') return refuse(502, 'Der Dienst ist vorübergehend nicht verfügbar.');
      if (fault === 'drop') return route.abort();
      if (fault === 'slow') return; // Never answered: the page gives up after its 15 seconds.
      if (fault === 'gone') return refuse(404, 'Auftrag nicht gefunden.');
      return send(spoken);
    }
    if (path === '/media/speak') { read++; return send({ id: 'voice', state: voice, artifact_id: 'voice' }); }
    if (path === '/tasks/voice') return send({ id: 'voice', state: voice, artifact_id: 'voice' });
    if (path === '/tasks/voice/cancel') { cancelled.push('voice'); return send({ id: 'voice', state: 'cancelled' }); }
    if (path === '/files/voice/content') return route.fulfill({ contentType: 'audio/wav', body: wav });
    if (path === '/tasks') return send([before]);
    if (path === '/tasks/' + id) return send(before);
    if (path === '/conversations') return send({ items: [before], next: null });
    if (path === '/notifications') return send({ items: [], next: null, unread: 0 });
    if (path === '/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (path.endsWith('/sources')) return send({ items: [], unavailable: 0 });
    if (/\/(tools|history|proposals)$/.test(path) || ['/acts', '/services', '/documents', '/files'].includes(path)) return send([]);
    return send({ items: [], sources: [], changes: [] });
  });
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.clock.install();
  const panel = page.getByRole('region', { name: 'Diktieren', exact: true });
  // The microphone beside the input: it opens the panel and closes it. The panel has a button of the same name.
  const mic = page.locator('.composer-tool[aria-label="Diktieren"]');
  const thinking = panel.getByText('Lumen denkt …'), again = panel.getByRole('button', { name: 'Gespräch starten', exact: true });
  const end = panel.getByRole('button', { name: 'Gespräch beenden', exact: true });
  const until = async check => { for (let tries = 0; tries < 300 && !await check(); tries++) await page.waitForTimeout(100); };
  const alerts = () => panel.getByRole('alert').allInnerTexts();
  const microphones = () => page.evaluate(() => window.microphones);
  // Each part on a fresh page: a conversation that goes on would be listening still.
  const listen = async () => {
    spoken = { ...spoken, state: 'running', result: '' };
    await page.goto(origin + '/?app=conversations&task=' + id);
    await mic.click();
    await panel.getByRole('button', { name: 'Gespräch', exact: true }).click();
    await again.click();
    await page.waitForFunction(() => document.querySelector('.recorder-meter')?.value > 0.05);
  };
  const sent = () => panel.getByRole('button', { name: 'Aufnahme beenden', exact: true }).click();
  const say = async () => { await listen(); await sent(); await thinking.waitFor(); };
  const hide = hidden => page.evaluate(hidden => {
    Object.defineProperty(document, 'hidden', { configurable: true, get: () => hidden });
    document.dispatchEvent(new Event('visibilitychange'));
  }, hidden);
  const stillRuns = async when => {
    for (const seen = polls; polls < seen + 3 && !(await alerts()).length;) await page.waitForTimeout(100);
    assert(!(await alerts()).length, `${when}: ${(await alerts()).join()}`);
    assert(await thinking.isVisible() && !cancelled.length, `${when} the task still runs, cancelled: ${cancelled.length}`);
  };
  const arrives = async when => {
    const spokenBefore = read;
    spoken = { ...spoken, state: 'completed', result: answer };
    await panel.getByText(answer).waitFor();
    await until(() => read > spokenBefore);
    assert(read === spokenBefore + 1 && !cancelled.length, `${when}: the answer arrives and is read out`);
  };

  await say();
  await page.clock.fastForward('16:00');
  await stillRuns('After 16 minutes');
  await arrives('After 16 minutes');

  // Questions for the task that fail: an error answer, a lost connection, none within 15 seconds.
  await say();
  faults = ['busy', 'drop', 'slow'];
  await until(() => !faults.length || cancelled.length);
  await stillRuns('After failed questions for the task');
  await arrives('After failed questions for the task');

  // A hidden page: the task goes on, also while the voice is made. Nothing listens there afterwards.
  await say();
  await hide(true);
  await stillRuns('Hidden while Lumen thinks');
  voice = 'running';
  const madeBefore = read;
  await arrives('Hidden while Lumen thinks');
  assert(read === madeBefore + 1, 'One voice');
  await hide(false);
  await hide(true);
  await page.waitForTimeout(1500);
  assert(await panel.getByText('Lumen bereitet die Stimme vor …').isVisible() && !cancelled.length, 'Hidden while the voice is made: ' + cancelled.length);
  voice = 'completed';
  await again.waitFor();
  assert(!(await alerts()).length && await panel.getByText(answer).isVisible(), 'Hidden: the conversation ends with the answer: ' + (await alerts()).join());
  await page.waitForTimeout(500);
  assert(await microphones() === 1, 'A hidden page does not listen again: ' + await microphones());

  // A hidden page ends a recording: nothing is asked.
  const askedBefore = asked;
  await hide(false);
  await again.click();
  await page.waitForFunction(() => document.querySelector('.recorder-meter')?.value > 0.05);
  await hide(true);
  await again.waitFor();
  await page.waitForTimeout(1000);
  assert(asked === askedBefore && !(await alerts()).length, 'Hidden while listening: the recording is dropped');

  // A task that is gone ends the waiting, said in the server's words; there is nothing to cancel.
  await say();
  faults = ['gone'];
  await again.waitFor();
  assert((await alerts()).join() === 'Auftrag nicht gefunden.' && !cancelled.length, 'A task that is gone: ' + (await alerts()).join() + cancelled.length);

  // Opening another conversation is neither: the task goes on, as a typed one does.
  await say();
  await page.getByRole('button', { name: 'Neues Gespräch', exact: true }).click();
  await panel.waitFor({ state: 'detached' });
  await page.waitForTimeout(1500);
  assert(!cancelled.length, 'Leaving the conversation does not cancel the task: ' + cancelled.length);

  // Stopping stays hers, also while the question is still on its way.
  await say();
  await end.click();
  await panel.waitFor({ state: 'detached' });
  await until(() => cancelled.length);
  assert(cancelled.length === 1, '"Gespräch beenden" ends the task: ' + cancelled.length);
  holding = true;
  await listen();
  await sent();
  await until(() => held);
  await end.click();
  await held.fulfill({ json: spoken });
  await until(() => cancelled.length > 1);
  assert(cancelled.length === 2, 'Ended before the task had its number, it is cancelled once it has: ' + cancelled.length);

  // The voice has no use without its page: leaving while it is made takes it back, not the answered task.
  holding = false;
  voice = 'running';
  cancelled.length = 0;
  await say();
  const made = read;
  spoken = { ...spoken, state: 'completed', result: answer };
  await until(() => read > made);
  await page.getByRole('button', { name: 'Neues Gespräch', exact: true }).click();
  await panel.waitFor({ state: 'detached' });
  await until(() => cancelled.length);
  assert(cancelled.join() === 'voice', 'Leaving while the voice is made takes back the voice only: ' + cancelled.join());
  assert(!errors.length, 'No page errors: ' + errors.join('; '));
}
