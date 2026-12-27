// A voice message leaves small (AAC in MP4) where the browser can record that, and as WAV as before where it cannot,
// where the small recording failed, and after a reload while recording. Mocked API, a tone instead of a microphone, no
// server. The test browser has no AAC encoder: it claims the kind and records Opus into the same container, so the
// page's way is the real one and only the codec inside is another. The Audio Studio's recorder goes the same way.
async (page) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  const assert = (value, message) => { if (!value) throw Error(message); };
  const person = (id, name) => ({ id: '40000000-0000-4000-8000-00000000000' + id, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + id, admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben');
  const names = { [anna.id]: anna.name, [ben.id]: ben.name };
  const member = row => ({ id: row.id, since: 0, read: 0, delivered: 0 });
  const head = { id: '60000000-0000-4000-8000-000000000001', kind: 'group', name: 'Küche', icon: 'house', muted: false, members: [anna, ben].map(member) };
  const garden = { ...head, id: '60000000-0000-4000-8000-000000000002', name: 'Garten', unread: 0, last: null };
  const uploads = [], posted = [], bodies = [], studio = [];
  let count = 0, messages = [], served = null;
  await page.addInitScript(() => {
    localStorage.setItem('lumen-language', 'de');
    navigator.mediaDevices.getUserMedia = async () => {
      const context = new AudioContext(), tone = context.createOscillator(), stream = context.createMediaStreamDestination();
      tone.connect(stream); tone.start(); await context.resume();
      return stream.stream;
    };
    const Real = window.MediaRecorder, aac = 'audio/mp4;codecs=mp4a.40.2';
    const mode = () => localStorage.getItem('probe-recorder');
    window.MediaRecorder = class extends Real {
      static isTypeSupported(type) { return mode() && type === aac ? true : Real.isTypeSupported(type); }
      constructor(stream, options) { super(stream, options?.mimeType === aac ? { ...options, mimeType: 'audio/mp4;codecs=opus' } : options); }
      start(slice) {
        if (mode() === 'refuses') throw new DOMException('no encoder', 'NotSupportedError');
        super.start(slice);
        if (mode() === 'fails') setTimeout(() => this.onerror?.(new Event('error')), 200);
      }
      // One that never says it is done.
      set onstop(listener) { super.onstop = mode() === 'silent' ? null : listener; }
    };
  });
  await page.route('**/api/**', route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method(), send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [{ ...head, unread: 0, last: null }, garden], names });
    for (const chat of [head, garden]) {
      if (path === '/api/chats/' + chat.id) return send({ ...chat, admin: false, messages: chat === head ? messages : [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: [] });
      if (path === '/api/chats/' + chat.id + '/messages' && method === 'POST') { posted.push(request.postDataJSON()); return send({ seq: 100 + posted.length }); }
    }
    if (/\/messages\/[^/]+\/file$/.test(path)) { served = url.search; return route.fulfill({ contentType: url.search === '?preview=1' ? 'audio/mp4' : 'application/octet-stream', body: bodies.at(-1) }); }
    const drive = path.match(/^\/api\/drive\/uploads(?:\/([0-9a-f-]{36})(\/finish)?)?$/);
    if (drive && method === 'POST' && !drive[2]) {
      const meta = request.postDataJSON(), session = '90000000-0000-4000-8000-0000000000' + String(++count).padStart(2, '0');
      uploads.push({ ...meta, session });
      return send({ id: session, offset: 0, size: meta.size });
    }
    if (drive && method === 'PUT') { bodies.push(request.postDataBuffer()); const size = uploads.find(row => row.session === drive[1]).size; return send({ id: drive[1], offset: size, size }); }
    if (drive?.[2]) return send({ id: '80000000-0000-4000-8000-0000000000' + drive[1].slice(-2), name: 'x', version: 1 });
    // The Audio Studio of the web page keeps a recording as a file of Drive.
    if (path === '/api/files' && method === 'POST') { studio.push(request.postDataBuffer().toString('latin1')); return send({ id: '80000000-0000-4000-8000-000000000099', name: 'x', mime: 'audio/mp4', size: 9, sha256: '0'.repeat(64), version: 1, created: new Date().toISOString() }); }
    if (/^\/api\/files\/[^/]+\/content$/.test(path)) return route.fulfill({ contentType: 'audio/mp4', body: bodies.at(-1) });
    if (['/api/media/library', '/api/media/tasks', '/api/media/records'].includes(path)) return send([]);
    if (path === '/api/speech/status' || path === '/api/voice/status') return send({ ready: false });
    if (path === '/api/media/processing') return send({ transcription: { ready: false }, generation: {}, models: [] });
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions', '/api/acts'].includes(path)) return send([]);
    return send({});
  });
  const main = page.locator('#main-content'), timer = main.locator('.ch-rec'), rows = main.locator('.ch-waiting');
  const mic = main.getByRole('button', { name: 'Sprachnachricht aufnehmen' }).and(page.locator(':enabled'));
  const until = async (test, message, ms = 8000) => { const end = Date.now() + ms; while (Date.now() < end) { if (await test()) return; await page.waitForTimeout(40); } throw Error('Timed out: ' + message); };
  const open = async () => { await page.goto(origin + '/?app=chat'); await main.getByRole('button', { name: /Küche/ }).first().click(); await timer.or(mic).or(rows).first().waitFor(); };
  const seconds = async () => Number((await timer.innerText()).split(':').at(-1));
  const record = async (least = 2) => { await mic.click(); await until(async () => await seconds() >= least, least + ' seconds recorded'); };
  const button = name => main.getByRole('button', { name, exact: true });
  const recorder = mode => page.evaluate(mode => localStorage.setItem('probe-recorder', mode), mode);
  // What went to Drive for the message just sent.
  const sent = async () => {
    const before = posted.length;
    await button('Sprachnachricht senden').click();
    await until(() => posted.length > before, 'the voice message is sent');
    const upload = uploads.at(-1), body = bodies.at(-1);
    return { ...upload, voice: posted.at(-1).voice, head: body.subarray(0, 12).toString('latin1') };
  };
  const small = (file, why) => {
    assert(file.mime === 'audio/mp4' && file.name.endsWith('.m4a') && file.head.includes('ftyp'), why + ', not small: ' + JSON.stringify(file));
    assert(file.voice >= 2 && file.size < file.voice * 12000, why + ', too large: ' + file.size + ' bytes for ' + file.voice + ' s');
  };
  const wav = (file, why) => assert(file.mime === 'audio/wav' && file.name.endsWith('.wav') && file.head.startsWith('RIFF') && file.voice >= 2 && file.size > file.voice * 20000,
    why + ', not the WAV: ' + JSON.stringify(file));
  const sizes = {};

  await page.goto(origin + '/__start');
  await recorder('aac');
  await open(); await record();
  const file = await sent();
  small(file, 'A browser that records AAC');
  sizes.small = file.size / file.voice;

  // Chromium as it is here, without AAC: as before.
  await recorder('');
  await open(); await record();
  const plain = await sent();
  wav(plain, 'A browser without AAC');
  sizes.wav = plain.size / plain.voice;

  for (const mode of ['refuses', 'fails', 'silent']) {
    await recorder(mode);
    await open(); await record();
    wav(await sent(), 'A small recording that ' + mode);
  }

  // Waiting in another chat, over a reload: still the small one.
  await recorder('aac');
  await open(); await record();
  await main.getByRole('button', { name: /Garten/ }).first().click();
  await mic.waitFor();
  await open(); await rows.first().waitFor();
  const before = posted.length;
  await button('Senden').click();
  await until(() => posted.length > before, 'the kept recording is sent');
  const kept = uploads.at(-1);
  assert(kept.mime === 'audio/mp4' && kept.name.endsWith('.m4a'), 'Kept over a reload as it was: ' + JSON.stringify(kept));

  // Reloaded while it runs, as after a crash: there is only the WAV from the saved pieces.
  await open(); await record();
  await page.waitForTimeout(600);
  await open(); await rows.first().waitFor();
  const count2 = posted.length;
  await button('Senden').click();
  await until(() => posted.length > count2, 'the recovered recording is sent');
  const back = uploads.at(-1);
  assert(back.mime === 'audio/wav' && back.name.endsWith('.wav'), 'Recovered as WAV: ' + JSON.stringify(back));

  // The limit ends a recording without anyone pressing anything.
  const limit = await page.evaluate(async () => {
    const { recordAudio } = await import('/src/audio.ts');
    const value = await recordAudio(new AbortController().signal, () => {}, false, 0, 2, true);
    return { blob: value.blob.type, small: value.small?.type, size: value.small?.size, interrupted: value.interrupted };
  });
  assert(limit.blob === 'audio/wav' && limit.small === 'audio/mp4' && limit.size > 1000 && !limit.interrupted, 'Ended by the limit: ' + JSON.stringify(limit));

  // The Audio Studio records with the same building block and keeps the small one; without it, the WAV.
  const studioKeeps = async (mode, title) => {
    await recorder(mode);
    await page.goto(origin + '/?app=media');
    await page.getByRole('button', { name: 'Aufnehmen', exact: true }).click();
    const dialog = page.getByRole('dialog');
    await dialog.getByRole('button', { name: 'Aufnahme starten', exact: true }).click();
    await until(async () => /0:0[2-9]/.test(await dialog.locator('.recorder-time').textContent()), 'two seconds in the Studio');
    await dialog.getByRole('button', { name: 'Stoppen', exact: true }).click();
    await dialog.getByRole('textbox', { name: 'Titel der Aufnahme', exact: true }).fill(title);
    const kept = studio.length;
    await dialog.getByRole('button', { name: 'Nur speichern', exact: true }).click();
    await until(() => studio.length > kept, 'the Studio saves');
    return studio.at(-1);
  };
  const studioSmall = await studioKeeps('aac', 'Klein');
  assert(studioSmall.includes('filename="Klein.m4a"') && studioSmall.includes('Content-Type: audio/mp4'), 'Studio, small: ' + studioSmall.slice(0, 200));
  const studioPlain = await studioKeeps('', 'Wie bisher');
  assert(studioPlain.includes('.wav"') && studioPlain.includes('Content-Type: audio/wav'), 'Studio, WAV: ' + studioPlain.slice(0, 200));

  // Heard: asked for so that the server says what it is, and it plays.
  await open(); await record(); await sent();
  messages = [{ id: '70000000-0000-4000-8000-000000000001', seq: 1, sender: ben.id, lumen: false, text: '', note: null, about: null, created: new Date().toISOString(),
    file: { name: 'Sprachnachricht.m4a', mime: 'audio/mp4', size: 9000 }, voice: 2, edited: false, withdrawn: false, mentions: [], thread: null, forwarded: null, reply: null, quote: null, key: null }];
  await open();
  await main.getByRole('button', { name: 'Sprachnachricht 0:02 anhören' }).click();
  await until(async () => await main.locator('.ch-voice audio').evaluate(audio => audio.currentTime > .3 && Number.isFinite(audio.duration)), 'the small recording plays');
  assert(served === '?preview=1', 'Asked without its kind: ' + served);
  return `bytes per second: small ${Math.round(sizes.small)}, WAV ${Math.round(sizes.wav)}`;
}
