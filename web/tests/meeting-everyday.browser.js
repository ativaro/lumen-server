// The small things of a meeting that one needs every day. The room is a stand-in, the microphone a tone: no service,
// no device. Each part joins anew and says on its own whether it holds.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Synthetic loopback fixture required");
  const check = (condition, message) => { if (!condition) throw Error(message); };
  const stand = `
    export const Track = { Source: { Microphone: 'microphone', Camera: 'camera', ScreenShare: 'screen_share', ScreenShareAudio: 'screen_share_audio' } };
    export class DefaultReconnectPolicy {}
    export const RoomEvent = new Proxy({}, { get: (_, name) => name });
    export const DisconnectReason = { CLIENT_INITIATED: 1, ROOM_DELETED: 5 };
    const picture = color => {
      const canvas = Object.assign(document.createElement('canvas'), { width: 320, height: 180 }), paint = canvas.getContext('2d');
      setInterval(() => { paint.fillStyle = color; paint.fillRect(0, 0, 320, 180); }, 100);
      const track = canvas.captureStream(10).getVideoTracks()[0];
      return { mediaStreamTrack: track, attach: element => { element.srcObject = new MediaStream([track]); }, detach: element => { element.srcObject = null; },
        observeElementInfo() {}, stopObservingElementInfo() {} };
    };
    const person = (identity, name, color) => {
      const publications = { camera: { isMuted: false, track: picture(color) } };
      return { identity, name, publications, attributes: {}, connectionQuality: 'excellent', isSpeaking: false, isScreenShareEnabled: false,
        get isMicrophoneEnabled() { return !!publications.microphone && !publications.microphone.isMuted; },
        get isCameraEnabled() { return !publications.camera.isMuted; },
        getTrackPublication: source => publications[source] };
    };
    export class Room {
      constructor() {
        window.room = this;
        this.handlers = {}; this.activeSpeakers = []; this.canPlaybackAudio = true;
        const me = this.localParticipant = person('guest:me', 'Jonas', '#246');
        me.setMicrophoneEnabled = async on => {
          window.calls.push('mic ' + on);
          if (window.slow) await new Promise(done => setTimeout(done, window.slow));
          if (!me.publications.microphone) {
            if (!on) return;
            const track = (await navigator.mediaDevices.getUserMedia({ audio: true })).getAudioTracks()[0];
            me.publications.microphone = { isMuted: false, track: { mediaStreamTrack: track, attach() {}, detach() {} } };
          }
          // As LiveKit does it: muted, the track stays and is switched off.
          me.publications.microphone.isMuted = !on;
          me.publications.microphone.track.mediaStreamTrack.enabled = on;
          this.emit(on ? 'TrackUnmuted' : 'TrackMuted');
        };
        me.setCameraEnabled = async () => {};
        me.publishData = async (data, options) => { window.sent.push([options.topic, new TextDecoder().decode(data)]); };
        this.remoteParticipants = new Map([person('u-bea', 'Bea', '#264'), person('u-carl', 'Carl', '#642')].map(one => [one.identity, one]));
      }
      on(name, handler) { (this.handlers[name] ??= []).push(handler); return this; }
      off() { return this; }
      emit(name, ...args) { (this.handlers[name] ?? []).forEach(handler => handler(...args)); }
      async connect() {}
      async disconnect() { this.emit('Disconnected', 1); }
    }`;
  await page.addInitScript(() => {
    if (location.protocol !== 'http:') return;
    localStorage.setItem('lumen-language', 'de');
    window.calls = []; window.sent = []; window.voices = []; window.loud = false;
    window.voice = loud => { window.loud = loud; window.voices.forEach(gain => { gain.gain.value = loud ? 0.5 : 0; }); };
    MediaDevices.prototype.getUserMedia = async wanted => {
      if (!wanted.audio) return new MediaStream();
      window.asked = (window.asked ?? 0) + 1;
      const context = new AudioContext(), tone = context.createOscillator(), gain = context.createGain(), out = context.createMediaStreamDestination();
      gain.gain.value = window.loud ? 0.5 : 0; tone.connect(gain).connect(out); tone.start(); void context.resume(); window.voices.push(gain);
      return out.stream;
    };
  });
  await page.route(/livekit-client\.js/, route => route.fulfill({ contentType: 'text/javascript', body: stand }));
  // What the server says at the door and to a sentence, as each part sets it.
  let door = { script: false, recording: false }, speech = () => [200, { line: 1 }];
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url()), path = url.pathname.slice(4);
    if (path === '/meetings/guest') return route.fulfill(door.away-- > 0 ? { status: 503, json: {} } : { json: { title: 'Planung', by: 'Mia', starts: null, ...door } });
    if (path === '/meetings/guest/join') return route.fulfill({ json: { url: 'ws://127.0.0.1:1', token: 't', meeting: 'm', ticket: 'k', script: door.script } });
    if (path === '/meetings/m/speech') { const [status, json] = speech(url.searchParams); return route.fulfill({ status, json }); }
    return route.fulfill({ json: {} });
  });

  const button = name => page.getByRole('button', { name, exact: true });
  const until = async (expression, message) => {
    for (let n = 0; n < 60; n++) { if (await page.evaluate(expression)) return; await page.waitForTimeout(100); }
    throw Error(message);
  };
  const open = () => page.evaluate(() => window.room.localParticipant.isMicrophoneEnabled);
  async function join({ muted = false, narrow = false, slow = 0, meanwhile, unmetered = false } = {}) {
    await page.setViewportSize(narrow ? { width: 375, height: 740 } : { width: 1280, height: 800 });
    await page.goto('about:blank');
    await page.goto(origin + '/gast#key');
    await page.getByLabel('Dein Name').fill('Jonas');
    if (muted) await button('Mikrofon ausschalten').click();
    await page.evaluate(([slow, unmetered]) => {
      window.slow = slow; window.asked = 0;
      if (unmetered) AudioContext.prototype.createMediaStreamSource = () => { throw new Error('no meter'); };
    }, [slow, unmetered]);
    await button('Beitreten').click();
    await button('Besprechung verlassen').waitFor();
    await meanwhile?.();
    if (!muted) await until(() => window.room.localParticipant.isMicrophoneEnabled, 'the microphone comes on');
  }

  const failed = [];
  async function part(name, run) {
    try { await run(); }
    catch (error) { failed.push(name + ': ' + String(error.message).split('\n')[0]); }
  }

  // The local meter only reports sustained digital silence, and only on an enabled microphone.
  await join({ narrow: true });
  const flat = page.getByRole('status').getByText('Dein Mikrofon liefert keinen Ton.', { exact: true });
  await page.waitForTimeout(1000);
  check(!await flat.count(), 'A brief pause caused a warning');
  await flat.waitFor({ timeout: 6500 });
  await screenshot?.('no-level');
  await page.getByRole('status').getByRole('button', { name: 'Mikrofon wählen' }).press('Enter');
  await page.getByRole('dialog', { name: 'Geräte wählen' }).waitFor();
  await page.keyboard.press('Escape');
  await page.evaluate(() => window.voice(true));
  await flat.waitFor({ state: 'hidden', timeout: 2500 });
  await page.evaluate(() => window.voice(false));
  await button('Mikrofon ausschalten').click();
  await page.waitForTimeout(4800);
  check(!await flat.count(), 'A muted microphone caused a warning');

  await part('muted and speaking', async () => {
    await join();
    await button('Mikrofon ausschalten').click();
    await page.evaluate(() => window.voice(true));
    await page.getByText('Du bist stumm.').waitFor({ timeout: 5000 });
    check(!await page.evaluate(() => window.room.localParticipant.publications.microphone.track.mediaStreamTrack.enabled), 'the sent track stays off');
    await page.evaluate(() => window.voice(false));
    await page.getByText('Du bist stumm.').waitFor({ state: 'hidden', timeout: 9000 });
    await page.evaluate(() => window.voice(true));
    await page.locator('.mt-hush').getByRole('button', { name: 'Mikrofon einschalten' }).click();
    await until(() => window.room.localParticipant.isMicrophoneEnabled, 'its button switches on');
    await page.getByText('Du bist stumm.').waitFor({ state: 'hidden', timeout: 5000 });
    // Joined muted, nothing is published yet: the hint comes all the same.
    await page.evaluate(() => window.voice(false));
    await join({ muted: true });
    await page.evaluate(() => window.voice(true));
    await page.getByText('Du bist stumm.').waitFor({ timeout: 5000 });
    check(!await page.evaluate(() => window.room.localParticipant.publications.microphone), 'nothing is published for the hint');
    await page.evaluate(() => window.voice(false));
  });

  // Joined with the microphone on, it takes a moment to be there: that is not being muted.
  await part('the microphone on its way', async () => {
    await join({ slow: 1500, meanwhile: () => page.keyboard.press('Space') });
    await page.waitForTimeout(3500);
    check(await page.evaluate(() => window.asked) === 1, 'only the room opens a microphone');
    check(await open(), 'a space bar meanwhile does not end muted');
    check(!await page.getByText('Du bist stumm.').count(), 'not told that she is muted');
  });

  await part('space to talk', async () => {
    await join();
    await button('Mikrofon ausschalten').click();
    await until(() => !window.room.localParticipant.isMicrophoneEnabled, 'muted');
    await page.keyboard.down('Space');
    await until(() => window.room.localParticipant.isMicrophoneEnabled, 'held space talks');
    await page.keyboard.up('Space');
    await until(() => !window.room.localParticipant.isMicrophoneEnabled, 'released, muted again');
    // A tap shorter than the switching ends muted too.
    await page.keyboard.press('Space');
    await page.waitForTimeout(500);
    check(!await open(), 'a tap ends muted');
    // A button with the focus keeps its own meaning.
    await button('Hand heben').focus();
    await page.keyboard.press('Space');
    await button('Hand senken').waitFor();
    check(!await open(), 'space on a button does not talk');
    // Writing into a field.
    await page.evaluate(() => { const field = document.querySelector('.mt').appendChild(document.createElement('input')); field.id = 'probe'; field.focus(); });
    await page.keyboard.down('Space');
    await page.waitForTimeout(300);
    check(!await open(), 'space in a field does not talk');
    await page.keyboard.up('Space');
    check(await page.locator('#probe').inputValue() === ' ', 'the field gets the space');
    await page.evaluate(() => { document.querySelector('#probe').remove(); });
    // The window loses the focus while space is held: no release comes, so it mutes at once.
    await page.keyboard.down('Space');
    await until(() => window.room.localParticipant.isMicrophoneEnabled, 'held again');
    await page.evaluate(() => dispatchEvent(new Event('blur')));
    await until(() => !window.room.localParticipant.isMicrophoneEnabled, 'muted when the window loses the focus');
    await page.keyboard.up('Space');
    // Whoever is not muted is not muted by it.
    await button('Mikrofon einschalten').click();
    await until(() => window.room.localParticipant.isMicrophoneEnabled, 'on');
    await page.keyboard.press('Space');
    await page.waitForTimeout(400);
    check(await open(), 'space leaves an open microphone alone');
  });

  await part('small window', async () => {
    await join();
    // Neither kind of floating window: no button.
    await page.evaluate(() => {
      Object.defineProperty(window, 'documentPictureInPicture', { value: undefined, configurable: true });
      Object.defineProperty(document, 'pictureInPictureEnabled', { value: false, configurable: true });
    });
    await page.waitForTimeout(1300);
    check(!await button('Kleines Fenster').count(), 'no button where the browser cannot');
    // Only the picture in picture of a video.
    await page.evaluate(() => {
      Object.defineProperty(document, 'pictureInPictureEnabled', { value: true, configurable: true });
      HTMLVideoElement.prototype.requestPictureInPicture = function () { window.floated = this; return Promise.resolve({}); };
    });
    await button('Kleines Fenster').click();
    await until(() => window.floated?.srcObject?.getVideoTracks()[0] === window.room.remoteParticipants.get('u-bea').publications.camera.track.mediaStreamTrack, 'the video of who speaks floats');
    await page.evaluate(() => window.room.emit('ActiveSpeakersChanged', [window.room.remoteParticipants.get('u-carl')]));
    await until(() => window.floated.isConnected && window.floated.srcObject?.getVideoTracks()[0] === window.room.remoteParticipants.get('u-carl').publications.camera.track.mediaStreamTrack, 'the same video follows who speaks');
    // A window of its own, for which a popup stands here.
    await page.evaluate(() => Object.defineProperty(window, 'documentPictureInPicture', { configurable: true,
      value: { requestWindow: async () => window.open('', '_blank', 'popup,width=360,height=300') } }));
    await page.waitForTimeout(1300);
    const opened = page.waitForEvent('popup');
    await button('Kleines Fenster').click();
    const small = await opened;
    await small.getByText('Carl').waitFor({ timeout: 5000 });
    check(await small.locator('video').count() === 1, 'the speaker is seen');
    check(await small.evaluate(() => document.documentElement.dataset.theme !== undefined && document.styleSheets.length > 0), 'themed and styled');
    // Who only sees the small window is told as well that somebody records, and until when.
    const records = on => page.evaluate(on => {
      window.room.remoteParticipants.get('u-bea').attributes = on ? { recording: '1' } : {};
      window.room.emit('ParticipantAttributesChanged');
    }, on);
    check(!await small.locator('.mt-running').count(), 'nothing runs yet');
    await records(true);
    await small.getByText('Aufnahme läuft: Bea').waitFor({ timeout: 5000 });
    check(await small.evaluate(() => document.body.scrollWidth <= innerWidth && document.body.scrollHeight <= innerHeight), 'everything fits into the small window');
    await records(false);
    await small.locator('.mt-running').waitFor({ state: 'detached', timeout: 5000 });
    await small.getByRole('button', { name: 'Mikrofon ausschalten' }).click();
    await until(() => !window.room.localParticipant.isMicrophoneEnabled, 'muted from the small window');
    await small.keyboard.down('Space');
    await until(() => window.room.localParticipant.isMicrophoneEnabled, 'space talks in the small window too');
    await small.keyboard.up('Space');
    await until(() => !window.room.localParticipant.isMicrophoneEnabled, 'and releases');
    const closed = small.waitForEvent('close');
    await small.getByRole('button', { name: 'Besprechung verlassen' }).click();
    await page.getByText('Du hast die Besprechung verlassen').waitFor();
    await closed;
  });

  await part('reactions', async () => {
    await join({ narrow: true });
    await button('Reagieren').click();
    await page.getByRole('menuitem', { name: '👍' }).click();
    check(JSON.stringify(await page.evaluate(() => window.sent)) === JSON.stringify([['sign', '{"sign":"👍"}']]), 'sent like the raised hand');
    await page.locator('.mt-tile', { hasText: 'Du' }).locator('.mt-sign').filter({ hasText: '👍' }).waitFor();
    const from = (who, sign) => page.evaluate(([who, sign]) => window.room.emit('DataReceived', new TextEncoder().encode(JSON.stringify({ sign, from: 'u-carl' })),
      who ? window.room.remoteParticipants.get(who) : undefined, 0, 'sign'), [who, sign]);
    await from('u-bea', '🎉');
    await page.locator('.mt-tile', { hasText: 'Bea' }).locator('.mt-sign').filter({ hasText: '🎉' }).waitFor();
    check(await page.locator('.mt-tile', { hasText: 'Carl' }).locator('.mt-sign').count() === 0, 'the sender is the one the service names');
    await from('u-carl', 'a long text');
    await from(undefined, '😂');
    await page.waitForTimeout(500);
    check(await page.locator('.mt-sign').count() === 2, 'nothing but the signs, and only from somebody');
    // Many at once: one sign per person.
    await page.evaluate(() => { for (let n = 0; n < 500; n++) window.room.emit('DataReceived', new TextEncoder().encode(JSON.stringify({ sign: n % 2 ? '👍' : '😂' })),
      window.room.remoteParticipants.get('u-bea'), 0, 'sign'); });
    await page.waitForTimeout(500);
    check(await page.locator('.mt-sign').count() === 2, 'one sign per person');
    await page.locator('.mt-sign').first().waitFor({ state: 'detached', timeout: 9000 });
    await page.waitForTimeout(1500);
    check(await page.locator('.mt-sign').count() === 0, 'they pass');
  });

  await part('weak connection', async () => {
    await join();
    const quality = (who, value) => page.evaluate(([who, value]) => {
      const person = who === 'me' ? window.room.localParticipant : window.room.remoteParticipants.get(who);
      person.connectionQuality = value; window.room.emit('ConnectionQualityChanged', value, person);
    }, [who, value]);
    await quality('u-bea', 'poor');
    await page.locator('.mt-tile', { hasText: 'Bea' }).getByRole('img', { name: 'Schwache Verbindung' }).waitFor();
    check(await page.getByRole('img', { name: 'Schwache Verbindung' }).count() === 1, 'only at the one');
    check(!await button('Nur Ton').count(), 'her own line is fine');
    await quality('me', 'poor');
    await page.getByText('Deine Verbindung ist schwach.').waitFor();
    const seen = () => page.locator('.mt-tile video').evaluateAll(all => all.filter(video => getComputedStyle(video).display !== 'none').length);
    check(await seen() === 3, 'three pictures before');
    await button('Nur Ton').click();
    await page.waitForTimeout(200);
    check(await seen() === 1, 'only her own picture stays');
    await quality('me', 'good');
    await button('Bilder wieder zeigen').click();
    await page.waitForTimeout(200);
    check(await seen() === 3, 'the pictures come back');
    check(!await button('Nur Ton').count(), 'nothing left to say');
  });

  // Somebody else closed the room: the meeting may still be set for later, so nothing says that it is over.
  await part('the room closed by somebody else', async () => {
    await join();
    await page.evaluate(() => window.room.emit('Disconnected', 5));
    await page.getByRole('heading', { name: 'Der Raum wurde geschlossen' }).waitFor({ timeout: 5000 });
    await button('Wieder beitreten').waitFor({ timeout: 5000 });
  });

  await part('hold large, hide oneself', async () => {
    await join();
    const hold = button('Carl groß halten');
    await hold.click();
    check(await hold.getAttribute('aria-pressed') === 'true', 'pressed');
    const box = async name => page.locator('.mt-tile', { hasText: name }).boundingBox();
    check((await box('Carl')).width > 2 * (await box('Bea')).width, 'Carl is large, the others stand beside');
    await hold.focus();
    await page.keyboard.press('Enter');
    check(await hold.getAttribute('aria-pressed') === 'false', 'and back with the keyboard');
    check(Math.abs((await box('Carl')).width - (await box('Bea')).width) < 2, 'all the same again');
    await button('Personen').click();
    await button('Mein Bild bei mir ausblenden').click();
    check(await page.locator('.mt-tile').count() === 2, 'own tile gone');
    check(await page.evaluate(() => window.sent.length === 0), 'nobody else hears of it');
    await button('Mein Bild zeigen').click();
    check(await page.locator('.mt-tile').count() === 3, 'and back');
    // Whoever is alone keeps their own picture.
    await button('Mein Bild bei mir ausblenden').click();
    await page.evaluate(() => { window.room.remoteParticipants.clear(); window.room.emit('ParticipantDisconnected', { identity: 'u-bea' }); });
    await page.waitForTimeout(1300);
    check(await page.locator('.mt-tile').count() === 1, 'alone, one sees oneself');
  });

  await part('screen stays on, keys', async () => {
    await page.addInitScript(() => {
      window.locks = []; window.handlers = {}; window.indicator = [];
      Object.defineProperty(navigator, 'wakeLock', { configurable: true, value: { request: async () => { window.locks.push('held'); return { release: async () => { window.locks.push('let go'); } }; } } });
      Object.defineProperty(navigator, 'mediaSession', { configurable: true, value: {
        setActionHandler: (action, handler) => { if (action === 'togglecamera') throw new TypeError('not here'); if (handler) window.handlers[action] = handler; else delete window.handlers[action]; },
        setMicrophoneActive: async on => { window.indicator.push(on); } } });
    });
    await join();
    await until(() => window.locks.join() === 'held', 'the screen is held');
    await until(() => !!window.handlers.togglemicrophone && !!window.handlers.hangup, 'the keys are wired');
    await page.evaluate(() => window.handlers.togglemicrophone());
    await until(() => !window.room.localParticipant.isMicrophoneEnabled, 'the key mutes');
    await until(() => window.indicator.at(-1) === false, 'the browser knows that she is muted');
    await page.evaluate(() => window.handlers.togglemicrophone());
    await until(() => window.room.localParticipant.isMicrophoneEnabled, 'and back');
    await page.evaluate(() => window.handlers.hangup());
    await page.getByText('Du hast die Besprechung verlassen').waitFor();
    await until(() => window.locks.join() === 'held,let go', 'the screen is let go');
    check(await page.evaluate(() => Object.keys(window.handlers).length === 0), 'the keys are free again');
  });

  await part('somebody records, said at the door', async () => {
    door = { script: false, recording: true };
    await page.setViewportSize({ width: 375, height: 740 });
    await page.goto('about:blank');
    await page.goto(origin + '/gast#key');
    const note = page.getByText('Aufnahme läuft – alle sehen das');
    await note.waitFor();
    await screenshot?.('door-recording');
    // The server is away for a moment, then the recording ends while somebody waits there.
    door = { script: false, recording: false, away: 1 };
    // Two questions, five seconds apart.
    await note.waitFor({ state: 'hidden', timeout: 15000 });
    check(await page.getByLabel('Dein Name').count() === 1, 'the waiting room stayed');
  });

  await part('a server that starts anew while a sentence waits', async () => {
    const asked = [], answers = [
      // Not back in the room yet, then taken and waiting, then not known any more: the server started anew.
      [404, {}], [200, { line: null, waiting: true, receipt: 'r1' }], [200, { line: null, again: true }], [200, { line: 2 }],
      [200, { line: null, waiting: true, receipt: 'r2' }],
    ];
    speech = query => {
      asked.push(`${query.has('ask') ? 'ask' : query.has('lost') ? 'lost' : 'sound'} ${query.get('receipt') ?? '-'}`);
      return answers.shift() ?? [200, { line: null }];
    };
    door = { script: true, recording: false };
    await join();
    const sentence = async () => {
      await page.evaluate(() => window.voice(true));
      await page.waitForTimeout(1500);
      await page.evaluate(() => window.voice(false));
    };
    const came = async (count, message) => {
      for (let n = 0; n < 250 && asked.length < count; n++) await page.waitForTimeout(100);
      check(asked.length >= count, message + ': ' + asked.join(', '));
    };
    await page.waitForTimeout(1000);
    await sentence();
    await came(4, 'handed in again');
    check(asked.join() === 'sound -,sound -,ask r1,sound r1', asked.join(', '));
    // A page that closes while one waits says where something is missing; the server ignores it where it has it.
    await sentence();
    await came(5, 'the next sentence');
    await page.waitForTimeout(500); // Its answer is with the page.
    await page.evaluate(() => dispatchEvent(new PageTransitionEvent('pagehide')));
    await came(6, 'the note');
    check(asked[5] === 'lost r2', asked.join(', '));
    door = { script: false, recording: false };
    speech = () => [200, { line: 1 }];
  });

  // A member: her recording is in the chat before the page says so, and until then closing is asked about.
  await part('her own recording', async () => {
    const anna = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic' };
    const chat = '60000000-0000-4000-8000-000000000001', meeting = '70000000-0000-4000-8000-000000000001';
    const head = { id: chat, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, pinned: false, members: [{ id: anna.id, since: 0, read: 0, delivered: 0 }] };
    const names = { [anna.id]: 'Anna' };
    let filed = false, pieces = 0;
    const member = route => {
      const request = route.request(), path = new URL(request.url()).pathname.slice(4), send = json => route.fulfill({ json });
      if (path === '/me') return send({ user: anna, can_create: true });
      if (path === '/chats') return send({ chats: [{ ...head, unread: 0, mentioned: false, last: null }], names });
      if (path === '/chats/' + chat) return send({ ...head, admin: false, messages: [], reactions: [], links: [], project: null, names, pins: [], older: false, more: false, runs: [] });
      if (path === '/chats/people') return send({ people: [] });
      if (path === '/meetings') return send({ on: true, meetings: [{ id: meeting, chat, title: '', starts: null, created: '2026-12-19T09:00:00Z', by: anna.id, host: true, key: 'k', script: false, recording: true, series: meeting, repeat: 'weekly', recurrence: { interval: 1, weekdays: [], count: null, until: null }, zone: 'Europe/Berlin' }] });
      if (path === `/meetings/${meeting}/join`) return send({ url: 'ws://127.0.0.1:1', token: 't', meeting, ticket: 'k', script: false, host: true });
      if (path.endsWith('/finish')) return send({ state: filed ? 'chat' : 'saving' });
      if (path.includes('/recording/')) return send(request.method() === 'PUT' ? { offset: ++pieces } : {});
      if (path === '/status') return send({ ready: true });
      if (path === '/health') return send({ worker: true });
      if (path === '/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
      if (path.endsWith('/events/stream')) return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
      if (['/code-library', '/conversations', '/project-collections'].includes(path)) return send({ items: [], next: null });
      if (['/acts', '/tasks', '/services', '/services/mcp', '/documents', '/managed-devices', '/desktop-actions', '/devices', '/calendar/local'].includes(path)) return send([]);
      return send({});
    };
    const warned = () => page.evaluate(() => { const event = new Event('beforeunload', { cancelable: true }); dispatchEvent(event); return event.defaultPrevented; });
    await page.route('**/api/**', member);
    try {
      await page.setViewportSize({ width: 1280, height: 800 });
      await page.goto('about:blank');
      await page.goto(origin + '/?app=chat&chat=' + chat);
      await button('Beitreten').click();
      await page.getByRole('heading', { name: 'Bereit?' }).waitFor();
      await page.getByText('Aufnahme läuft – alle sehen das').waitFor();
      await button('Beitreten').click();
      // In the room too the guest link of a series is said to be for every time.
      await button('Personen').click();
      await page.getByText('kommt ohne Konto zu jedem Mal').waitFor({ timeout: 5000 });
      await button('Personen').click();
      await button('Aufnehmen').click();
      await button('Aufnahme beenden').waitFor();
      check(await warned(), 'closing while it records is asked about');
      await page.waitForTimeout(2500);
      await button('Aufnahme beenden').click();
      const saving = page.getByText('Deine Aufnahme wird noch gesichert. Lass diese Seite offen.');
      await saving.waitFor();
      check(!await page.getByText('Deine Aufnahme liegt im Chat.').count(), 'not said before it is so');
      check(await warned(), 'and while it is being saved');
      await screenshot?.('saving');
      // Leaving the room changes nothing about it.
      await button('Besprechung verlassen').click();
      await saving.waitFor();
      check(await warned(), 'nor after leaving');
      filed = true;
      await page.getByText('Deine Aufnahme liegt im Chat.').waitFor({ timeout: 9000 });
      await saving.waitFor({ state: 'hidden' });
      check(!await warned(), 'nothing to lose any more');
      check(pieces > 0, 'it was handed in');
    } finally { await page.unroute('**/api/**', member); }
  });

  // A browser that cannot open the meter gives no hint. The call stays, muted or not.
  await part('no meter', async () => {
    await join({ unmetered: true });
    await button('Mikrofon ausschalten').click();
    await page.waitForTimeout(1000);
    check(await button('Besprechung verlassen').count() === 1, 'the call is gone');
  });

  check(!failed.length, failed.length + ' parts fail\n' + failed.join('\n'));
}
