// A call in a chat of two, as on a telephone: „Anrufen“ leads straight into the room (microphone on, camera off) and
// says whether it rings, was declined or is not answered; hanging up before anybody came ends the meeting. Who is called
// gets „Annehmen“ (into the room) and „Ablehnen“, also from the browser's Mitteilung; in their quiet time the card makes
// no sound; a link and „Back“ open no microphone once it no longer rings. A group keeps „Besprechung starten“ and its „Annehmen“ the
// entrance, a key pressed without looking takes no call of two, the note of an untaken call says so, and the administration tries
// sound and picture with one button. The room is a stand-in and the API is made up: no service, no device.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  const check = (condition, message) => { if (!condition) throw Error(message); };
  const module = `
    export const Track = { Source: { Microphone: 'microphone', Camera: 'camera', ScreenShare: 'screen_share', ScreenShareAudio: 'screen_share_audio' } };
    export const RoomEvent = new Proxy({}, { get: (_, name) => name });
    export const DisconnectReason = { CLIENT_INITIATED: 1, DUPLICATE_IDENTITY: 2, PARTICIPANT_REMOVED: 4, ROOM_DELETED: 5, ROOM_CLOSED: 10, CONNECTION_TIMEOUT: 14 };
    export class DefaultReconnectPolicy { nextRetryDelayInMs() { return null; } }
    export class Room {
      constructor(options) {
        this.options = options;
        window.room = this; this.active = {}; this.handlers = {}; this.canPlaybackAudio = true; this.remoteParticipants = new Map();
        const me = this.localParticipant = { identity: 'u', name: 'Anna', attributes: {}, connectionQuality: 'excellent', isSpeaking: false,
          isMicrophoneEnabled: false, isCameraEnabled: false, isScreenShareEnabled: false, getTrackPublication: () => undefined, publishData: async () => {},
          setMicrophoneEnabled: async (on, options) => { me.isMicrophoneEnabled = on; if (on) this.active.audioinput = options?.deviceId ?? this.active.audioinput ?? 'mic'; },
          setCameraEnabled: async (on, options) => { me.isCameraEnabled = on; if (on) this.active.videoinput = options?.deviceId ?? this.active.videoinput ?? 'cam'; } };
      }
      getActiveDevice(kind) { return this.active[kind]; }
      async switchActiveDevice(kind, id) {
        if (id === 'busy') throw Error('Device in use');
        this.active[kind] = id;
        this.emit('ActiveDeviceChanged', kind, id);
        return true;
      }
      on(event, handler) { (this.handlers[event] ??= []).push(handler); return this; }
      emit(event, ...args) { (this.handlers[event] ?? []).forEach(handle => handle(...args)); }
      async connect() {
        const blocked = sessionStorage.getItem('blocked');
        if (blocked !== 'silent') this.emit('SignalConnected');
        if (!blocked) return;
        // As the library: a way in that fails says „disconnected“ before it throws.
        this.emit('Disconnected', blocked === 'elsewhere' ? 2 : 0);
        throw Error('no way through');
      }
      async disconnect() { await null; this.emit('Disconnected', 1); }
    }`;
  const id = (kind, number = 1) => kind + '0000000-0000-4000-8000-' + String(number).padStart(12, '0');
  const anna = { id: id(4), name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic', admin: true };
  const ben = { id: id(4, 2), name: 'Ben' };
  const pair = id(6), group = id(6, 2), names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const members = [anna, ben].map(row => ({ id: row.id, since: 0, read: 9, delivered: 9 }));
  const chats = [{ id: pair, kind: 'direct', name: '', icon: '', muted: false, pinned: false, members },
    { id: group, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, pinned: false, members }];
  const note = (seq, sender, about) => ({ id: id('a', seq), seq, sender, text: '', note: 'meeting', about, created: '2026-12-30T10:0' + seq + ':00Z' });
  const notes = [note(1, anna.id, ben.id), note(2, ben.id, anna.id), note(3, anna.id, null)];
  let meetings = [], made = 0, held, refused = false;
  const asked = [], errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const meeting = (by, extra) => ({ id: id(7, ++made), chat: pair, title: '', starts: null, created: new Date().toISOString(), by, host: by === anna.id,
    key: 'k', script: false, recording: false, ring: null, call: by === anna.id ? { name: 'Ben', answered: null, seconds: 45 } : null, ...extra });
  await page.addInitScript(() => {
    localStorage.setItem('lumen-language', sessionStorage.getItem('language') ?? 'de');
    localStorage.setItem('lumen-appearance', sessionStorage.getItem('look') ?? 'glass');
    window.tones = 0;
    const wave = AudioContext.prototype.createOscillator;
    AudioContext.prototype.createOscillator = function () { window.tones++; return wave.call(this); };
    window.devices = { audioinput: ['mic', 'headset', 'busy'], videoinput: [''], audiooutput: ['speaker', 'phones'] };
    navigator.mediaDevices.enumerateDevices = async () => Object.entries(window.devices).flatMap(([kind, ids]) =>
      ids.map(deviceId => ({ kind, deviceId, label: deviceId })));
    navigator.mediaDevices.getUserMedia = async wanted => {
      if (wanted.video) window.devices.videoinput = ['cam', 'usb'];
      return new AudioContext().createMediaStreamDestination().stream;
    };
    // The page's own event stream is told by the test when something changed.
    window.EventSource = function (url) {
      const source = Object.assign(new EventTarget(), { close() {} });
      if (String(url).startsWith('/api/events/stream')) window.stream = source;
      return source;
    };
  });
  await page.route(/livekit-client\.js/, route => route.fulfill({ contentType: 'text/javascript', body: module }));
  await page.route('**/api/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname.slice(4), post = request.method() === 'POST';
    const send = json => route.fulfill({ json });
    const body = post ? request.postDataJSON() : null;
    if (path === '/me') return send({ user: anna, can_create: true });
    if (path === '/status') return send({ ready: true });
    if (path === '/chats') return send({ chats: chats.map(row => ({ ...row, unread: 0, mentioned: false, last: row.id === pair ? notes[0] : null })), names });
    const room = chats.find(row => path === '/chats/' + row.id);
    if (room) return send({ ...room, admin: false, messages: room.id === pair ? notes : [], marks: [], reactions: [], links: [], project: null, names, pins: [], older: false, more: false, runs: [] });
    if (path === '/meetings') return send({ on: true, meetings });
    if (path === '/meetings/check') { asked.push(['check']); return send({ url: 'ws://127.0.0.1:1', token: 't', ports: [7881, 7882] }); }
    if (path === `/chats/${pair}/meetings`) { const row = meeting(anna.id); meetings = [row]; asked.push(['start', row.id]); return send({ id: row.id }); }
    const [, one, what] = path.match(/^\/meetings\/([^/]+)\/(join|later|end)$/) ?? [];
    if (what) {
      asked.push([what, one, body]);
      if (what === 'join') {
        await held;
        if (refused) return route.fulfill({ status: 503, json: { detail: 'Der Besprechungsdienst antwortet nicht.' } });
        // As the server: whoever is in is rung no longer.
        meetings = meetings.map(row => row.id === one ? { ...row, ring: null } : row);
        return send({ url: 'ws://127.0.0.1:1', token: 't', meeting: one, ticket: 'k', script: false, host: true });
      }
      if (what === 'later') meetings = meetings.map(row => ({ ...row, ring: null }));
      if (what === 'end') meetings = meetings.filter(row => row.id !== one);
      return send({ id: one });
    }
    if (path === '/health') return send({ worker: true });
    if (path === '/sync-preferences') return send({ profile: {}, enabled: false, revision: 0 });
    if (['/code-library', '/conversations', '/project-collections', '/notifications'].includes(path)) return send({ items: [], next: null, unread: 0 });
    return send([]);
  });
  const count = what => asked.filter(row => row[0] === what).length;
  const changed = (target = pair) => page.evaluate(chat => window.stream.onmessage({ data: JSON.stringify({ kind: 'chat.changed', payload: { id: chat } }) }), target);
  const until = async (condition, message) => {
    for (let tried = 0; tried < 100; tried++) { if (await condition()) return; await page.waitForTimeout(100); }
    throw Error(message);
  };
  const look = async (theme, language = 'de') => page.evaluate(([theme, language]) => { sessionStorage.setItem('look', theme); sessionStorage.setItem('language', language); }, [theme, language]);
  const wide = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const tiles = page.locator('.mt-tiles'), room = page.locator('.mt'), call = page.getByRole('button', { name: 'Anrufen', exact: true });
  const said = text => page.locator('.mt-banner [role=status]').filter({ hasText: text }).waitFor({ timeout: 8000 });
  const leave = () => page.getByRole('button', { name: 'Besprechung verlassen' }).first().click();
  const chat = (which, rest = '') => page.goto(origin + '/?app=chat&chat=' + which + rest);
  const media = () => page.evaluate(() => [window.room.localParticipant.isMicrophoneEnabled, window.room.localParticipant.isCameraEnabled]);

  await page.setViewportSize({ width: 1280, height: 860 });
  await look('glass');
  // A group keeps its meeting button.
  await chat(group);
  await page.getByRole('button', { name: 'Besprechung starten' }).waitFor({ timeout: 30000 });
  check(!await call.count(), 'A group has „Anrufen“');

  // The chat of two: the notes of calls, and „Anrufen“ straight into the room.
  await chat(pair);
  await page.getByText('Ben hat den Anruf nicht angenommen').first().waitFor();
  await page.getByText('Anruf von Ben nicht angenommen').waitFor();
  await page.getByText('Besprechung beendet. Die Mitschrift war aus, darum gibt es kein Protokoll.').waitFor();
  await screenshot?.('chat-zu-zweit');
  check(!await page.getByRole('button', { name: 'Besprechung starten' }).count(), 'The chat of two still says „Besprechung starten“');
  await call.click();
  await tiles.waitFor();
  check(count('start') === 1 && count('join') === 1, 'Not one start and one join: ' + JSON.stringify(asked));
  await until(async () => JSON.stringify(await media()) === '[true,false]', 'Microphone on, camera off: ' + JSON.stringify(await media()));
  await said('Es klingelt bei Ben');
  await screenshot?.('es-klingelt');
  const devices = page.getByRole('button', { name: 'Geräte wählen', exact: true });
  const chooser = page.getByRole('dialog', { name: 'Geräte wählen' });
  const mic = chooser.getByRole('combobox', { name: 'Mikrofon' });
  check(await devices.count() === 1, 'The live call has no device selection');
  await devices.press('Enter');
  await mic.waitFor();
  check(await mic.evaluate(control => control === document.activeElement), 'Keyboard did not reach the microphone');
  const showCameras = chooser.getByRole('button', { name: 'Kamera kurz für die Auswahl öffnen' });
  check(await showCameras.count() === 1, 'No way to reveal cameras before publishing video');
  await showCameras.press('Enter');
  await chooser.getByRole('combobox', { name: 'Kamera' }).waitFor();
  check(JSON.stringify(await media()) === '[true,false]', 'Asking for a list published video');
  await mic.focus();
  for (const theme of ['glass', 'graphite', 'atelier', 'midnight']) for (const width of [390, 1440]) {
    await page.setViewportSize({ width, height: 844 });
    await page.evaluate(async theme => {
      document.documentElement.dataset.theme = theme;
      await Promise.allSettled(document.getAnimations().filter(animation => animation instanceof CSSTransition).map(animation => animation.finished));
    }, theme);
    check(await wide() <= 0 && await chooser.evaluate(dialog => dialog.scrollWidth <= dialog.clientWidth), 'Device list clipped at ' + width);
    await screenshot?.('devices-' + theme + width);
  }
  await page.setViewportSize({ width: 1280, height: 860 });
  await mic.selectOption('headset');
  await chooser.getByLabel('Kamera').selectOption('usb');
  await chooser.getByLabel('Lautsprecher').selectOption('phones');
  await until(() => page.evaluate(() => room.active.audioinput === 'headset' && room.active.audiooutput === 'phones'), 'No live switch');
  check(JSON.stringify(await media()) === '[true,false]', 'Picking a camera turned it on');
  await mic.selectOption('busy');
  await chooser.getByRole('alert').waitFor();
  check(await mic.inputValue() === 'headset', 'The failed choice replaced the working device');
  await page.keyboard.press('Escape');
  check(await devices.evaluate(control => control === document.activeElement), 'Focus did not return');
  await page.getByRole('button', { name: 'Kamera einschalten' }).click();
  await until(() => page.evaluate(() => room.active.videoinput === 'usb'), 'Wrong camera after enabling');
  await devices.click();
  await chooser.getByLabel('Kamera').selectOption('cam');
  await until(() => page.evaluate(() => room.active.videoinput === 'cam'), 'Camera did not switch');
  await page.keyboard.press('Escape');
  check(count('join') === 1, 'Device change rejoined');

  // Removing a device never leaves the room or changes a deliberate mute.
  const plug = (kind, ids) => page.evaluate(([kind, ids]) => {
    window.devices[kind] = ids;
    navigator.mediaDevices.dispatchEvent(new Event('devicechange'));
  }, [kind, ids]);
  await page.evaluate(async () => {
    const mic = (await navigator.mediaDevices.getUserMedia({ audio: true })).getAudioTracks()[0];
    room.localParticipant.getTrackPublication = source => source === 'microphone' ? { track: { mediaStreamTrack: mic } } : undefined;
    room.emit('LocalTrackPublished');
  });
  // A device listed by the browser may already be in use by another app.
  await plug('audioinput', ['busy', 'mic']);
  await until(() => page.evaluate(() => room.active.audioinput === 'mic'), 'The unplugged microphone is still selected');
  await said('Mikrofon gewechselt');
  await plug('videoinput', ['usb']);
  await until(() => page.evaluate(() => room.active.videoinput === 'usb'), 'No camera fallback');
  await plug('audiooutput', ['speaker']);
  await until(() => page.evaluate(() => room.active.audiooutput === 'speaker'), 'No speaker fallback');
  await plug('audioinput', ['mic', 'table']);
  await said('table ist verfügbar');
  check(await page.evaluate(() => room.active.audioinput === 'mic'), 'A new input displaced the working one');
  const offered = page.locator('.mt-banner').filter({ hasText: 'table ist verfügbar' });
  await offered.waitFor({ state: 'detached', timeout: 12000 }).catch(() => { throw Error('„… ist verfügbar“ stays over the call'); });
  await plug('audioinput', ['mic']);
  await plug('audioinput', ['mic', 'table']);
  await offered.waitFor();
  await plug('audioinput', ['mic']);
  await offered.waitFor({ state: 'detached', timeout: 2000 }).catch(() => { throw Error('A device that is gone is still offered'); });
  // On loss of the last track LiveKit mutes it. What appears later switches nothing on: she does, with a click.
  await page.evaluate(() => {
    const canvas = Object.assign(document.createElement('canvas'), { width: 32, height: 32 });
    canvas.getContext('2d');
    const mic = room.localParticipant.getTrackPublication('microphone').track;
    const cam = { mediaStreamTrack: canvas.captureStream(1).getVideoTracks()[0], attach() {}, detach() {} };
    room.localParticipant.getTrackPublication = source => source === 'microphone' ? { track: mic } : source === 'camera' ? { track: cam } : undefined;
    room.emit('LocalTrackPublished');
  });
  const lose = (kind, ids) => page.evaluate(([kind, ids]) => {
    const [source, on] = kind === 'audioinput' ? ['microphone', 'isMicrophoneEnabled'] : ['camera', 'isCameraEnabled'];
    window.devices[kind] = ids;
    room.localParticipant.getTrackPublication(source).track.mediaStreamTrack.dispatchEvent(new Event('ended'));
    room.localParticipant[on] = false;
    room.emit('TrackMuted');
    navigator.mediaDevices.dispatchEvent(new Event('devicechange'));
  }, [kind, ids]);
  const staysOff = async (kind, on) => {
    await page.waitForTimeout(700);
    check(!await page.evaluate(on => room.localParticipant[on], on), 'A device that appears later switched on: ' + kind);
  };
  await lose('audioinput', []);
  await said('Kein Mikrofon verfügbar');
  await devices.click();
  check(!await mic.count() && await chooser.getByRole('combobox', { name: 'Lautsprecher' }).count() === 1, 'A field without a device');
  await plug('audioinput', ['headset']);
  await until(() => page.evaluate(() => room.active.audioinput === 'headset'), 'No microphone after plugging back in');
  await chooser.getByRole('status').filter({ hasText: 'headset' }).waitFor();
  await staysOff('microphone', 'isMicrophoneEnabled');
  await page.keyboard.press('Escape');
  const micOn = page.getByRole('button', { name: 'Mikrofon einschalten' }).first();
  await micOn.click();
  await until(() => page.evaluate(() => room.localParticipant.isMicrophoneEnabled), 'The click does not switch it on');
  // Nothing left but a device another program holds: a later one does not switch it on either.
  await lose('audioinput', ['busy']);
  await page.getByRole('alert').filter({ hasText: 'Das Gerät lässt sich nicht auswählen' }).waitFor();
  await plug('audioinput', ['busy', 'mic']);
  await staysOff('microphone', 'isMicrophoneEnabled');
  await lose('videoinput', []);
  await said('Keine Kamera verfügbar');
  await plug('videoinput', ['usb']);
  await until(() => page.evaluate(() => room.active.videoinput === 'usb'), 'The camera that came is not chosen');
  await staysOff('camera', 'isCameraEnabled');
  await page.getByRole('button', { name: 'Kamera einschalten' }).click();
  await micOn.click();
  await page.getByRole('button', { name: 'Mikrofon ausschalten' }).click();
  await plug('audioinput', ['mic']);
  await until(() => page.evaluate(() => room.active.audioinput === 'mic'), 'No change while muted');
  check(JSON.stringify(await media()) === '[false,true]' && count('join') === 1, 'Device change unmuted or rejoined');
  await screenshot?.('unplugged');
  meetings[0].call.answered = false;
  await changed();
  await said('Ben hat abgelehnt');
  await screenshot?.('abgelehnt');
  await page.getByRole('button', { name: 'Nachricht schreiben' }).press('Enter');
  await page.getByRole('textbox', { name: 'Nachricht', exact: true }).waitFor();
  await screenshot?.('abgelehnt-schreiben');
  await leave();
  await room.waitFor({ state: 'detached' });
  await until(() => count('end') === 1, 'Hanging up did not end the call');

  // Nobody takes it: the time runs out, and a phone shows the same.
  await page.setViewportSize({ width: 375, height: 780 });
  await look('atelier');
  await chat(pair);
  await call.click();
  await tiles.waitFor();
  await until(() => page.evaluate(() => room.active.audioinput === 'headset' && room.active.audiooutput === 'phones'), 'Device choice lost across calls');
  meetings[0].call.seconds = 0;
  await changed();
  await said('Ben nimmt nicht ab');
  check(await wide() <= 0, 'The room is wider than the phone');
  await screenshot?.('schmal-nimmt-nicht-ab');
  await leave();
  await room.waitFor({ state: 'detached' });
  await until(() => count('end') === 2, 'The second call was not ended');

  // Ben comes: nothing is said any more, and leaving ends nothing.
  await page.setViewportSize({ width: 1280, height: 860 });
  await chat(pair);
  await call.click();
  await tiles.waitFor();
  await said('Es klingelt bei Ben');
  await page.evaluate(() => {
    window.room.remoteParticipants.set('b', { identity: 'b', name: 'Ben', attributes: {}, connectionQuality: 'excellent', isSpeaking: false, isMicrophoneEnabled: true,
      isCameraEnabled: false, isScreenShareEnabled: false, getTrackPublication: () => undefined });
    window.room.emit('ParticipantConnected', window.room.remoteParticipants.get('b'));
  });
  await page.locator('.mt-banner').filter({ hasText: 'Es klingelt' }).waitFor({ state: 'detached' });
  const away = () => page.evaluate(() => {
    const ben = room.remoteParticipants.get('b');
    ben.connectionQuality = 'lost';
    room.emit('ConnectionQualityChanged', 'lost', ben);
  });
  const advance = ms => page.evaluate(ms => {
    const before = Date.now;
    Date.now = () => before() + ms;
  }, ms);
  const peerLost = page.getByRole('status').filter({ hasText: 'Verbindung zu Ben' });
  const mineLost = page.getByRole('status').filter({ hasText: 'Deine Verbindung ist unterbrochen' });
  const joinsBeforeDrop = count('join');
  await away();
  await peerLost.waitFor({ timeout: 3000 });
  await screenshot?.('other-away');
  await page.evaluate(() => {
    const ben = room.remoteParticipants.get('b');
    room.remoteParticipants.clear();
    room.emit('ParticipantDisconnected', ben, 14);
    window.ben = ben;
  });
  await advance(30000);
  await peerLost.waitFor();
  await page.evaluate(() => {
    ben.connectionQuality = 'excellent';
    room.remoteParticipants.set('b', ben);
    room.emit('ParticipantConnected', ben);
  });
  await peerLost.waitFor({ state: 'hidden', timeout: 3000 });
  await page.evaluate(() => room.emit('SignalReconnecting'));
  await mineLost.waitFor({ timeout: 3000 });
  await page.evaluate(() => room.emit('Reconnecting'));
  await advance(30000);
  await page.evaluate(() => room.emit('Reconnected'));
  await mineLost.waitFor({ state: 'hidden', timeout: 3000 });
  check(count('join') === joinsBeforeDrop && await tiles.count() === 1, 'A short drop ended the call');
  check(await page.evaluate(() => room.options.reconnectPolicy.nextRetryDelayInMs({ elapsedMs: 25000, retryCount: 10 })) >= 5000, 'Early SDK exhaustion');
  check(await page.evaluate(() => room.options.reconnectPolicy.nextRetryDelayInMs({ elapsedMs: 31000, retryCount: 11 })) === null, 'Retries never stop');
  // The last list still has an unanswered call. Once Ben was here it cannot start ringing again, even
  // when he leaves before the account update arrives.
  await page.evaluate(() => {
    room.remoteParticipants.clear();
    room.emit('ParticipantDisconnected', ben, 1);
  });
  await page.getByText('1 Person', { exact: false }).first().waitFor({ timeout: 3000 });
  check(!await page.getByText('Ben nimmt nicht ab').count(), 'A call that was taken says nobody answered');
  await changed();
  await page.waitForTimeout(800);
  check(!await page.getByText('Es klingelt bei Ben').count(), 'The call rang again after Ben left');
  await leave();
  await page.getByText('Du hast die Besprechung verlassen').waitFor();
  check(count('end') === 2, 'Leaving a talk ended it for both');
  meetings = [];

  // No way for sound and picture: the call ends again, and the next try rings anew.
  await chat(pair);
  await page.evaluate(() => sessionStorage.setItem('blocked', '1'));
  const starts = count('start');
  await call.click();
  await page.getByText('den Anschluss').or(page.getByText('die Anschlüsse')).first().waitFor();
  await until(() => count('end') === 3, 'A call that could not connect rings on');
  await page.evaluate(() => sessionStorage.removeItem('blocked'));
  await page.locator('.mt-before').getByRole('combobox', { name: 'Mikrofon' }).selectOption('mic');
  await page.locator('.mt-before').getByRole('button', { name: 'Beitreten' }).click();
  await tiles.waitFor();
  await until(() => page.evaluate(() => room.active.audioinput === 'mic'), 'Entrance choice was ignored');
  check(count('start') === starts + 2, 'The second try rang no new call');
  await leave();
  await until(() => count('end') === 4, 'The retried call was not ended');

  const comes = () => page.evaluate(() => {
    window.room.remoteParticipants.set('b', { identity: 'b', name: 'Ben', attributes: {}, connectionQuality: 'excellent', isSpeaking: false, isMicrophoneEnabled: true,
      isCameraEnabled: false, isScreenShareEnabled: false, getTrackPublication: () => undefined });
    window.room.emit('ParticipantConnected', window.room.remoteParticipants.get('b'));
  });
  const wayIn = () => page.locator('.mt-before').getByRole('button', { name: /^(Beitreten|Nur zuhören)$/ });
  const blockedSaid = () => page.getByText('den Anschluss').or(page.getByText('die Anschlüsse')).first();
  // While it rings she takes it on another device, or her connection breaks: this page no longer ends it.
  for (const why of [2, 0]) {
    meetings = [];
    await chat(pair);
    await call.click();
    await tiles.waitFor();
    await said('Es klingelt bei Ben');
    const kept = count('end');
    await page.evaluate(why => window.room.emit('Disconnected', why), why);
    await page.getByRole('button', { name: 'Zum Chat' }).click();
    await room.waitFor({ state: 'detached' });
    await page.waitForTimeout(500);
    check(count('end') === kept, 'Reason ' + why + ': „Zum Chat“ ended the call');
  }
  const gone = page.getByRole('heading', { name: 'Die Verbindung ist abgebrochen' });
  const stillIn = async message => {
    await page.waitForTimeout(2500);
    check(await tiles.count() === 1, message);
  };
  const talking = async () => {
    meetings = [];
    await chat(pair);
    await call.click();
    await tiles.waitFor();
    await comes();
  };
  // Her own outage, as the SDK rebuilds: the others go without a reason, then it says so. The SDK ends this, not Lumen.
  await talking();
  await page.evaluate(() => {
    const ben = room.remoteParticipants.get('b');
    room.remoteParticipants.clear();
    room.emit('ParticipantDisconnected', ben);
    room.emit('Reconnecting');
  });
  await mineLost.waitFor({ timeout: 3000 });
  await advance(80000);
  await stillIn('Her own outage ended the call before the SDK gave up');
  // Back before Ben: he has his whole time from now, then the call ends with its reason.
  await page.evaluate(() => room.emit('Reconnected'));
  await peerLost.waitFor({ timeout: 3000 });
  await stillIn('Ben got only what was left of the time');
  await advance(61000);
  await gone.waitFor({ timeout: 4000 });
  // The SDK gives up: she reads why.
  await talking();
  await page.evaluate(() => room.emit('Reconnecting'));
  await page.evaluate(() => room.emit('Disconnected'));
  await gone.waitFor({ timeout: 4000 });
  // A group is never ended by her own outage.
  const open = meeting(ben.id, { chat: group, call: null });
  meetings = [open];
  await chat(group, '&meeting=' + open.id);
  await page.locator('.mt-before').getByRole('button', { name: 'Beitreten' }).click();
  await tiles.waitFor();
  await page.evaluate(() => room.emit('Reconnecting'));
  await mineLost.waitFor({ timeout: 3000 });
  await advance(80000);
  await stillIn('A group meeting ended on her own outage');
  meetings = [];
  // Ben is gone and does not come: the call does not wait forever.
  await talking();
  await away();
  await peerLost.waitFor({ timeout: 3000 });
  await advance(61000);
  await gone.waitFor({ timeout: 4000 });
  check(!await tiles.count() && count('end') === 4, 'Disconnect ended a meeting for others');
  // A leave while one of the two is cut off is no hang-up: a rebuild of the SDK says goodbye the same way.
  for (const who of ['Ben', 'her']) {
    await talking();
    await page.evaluate(who => {
      const ben = room.remoteParticipants.get('b');
      (who === 'Ben' ? ben : room.localParticipant).connectionQuality = 'lost';
      room.emit('ConnectionQualityChanged');
      room.remoteParticipants.clear();
      room.emit('ParticipantDisconnected', ben, 1);
      room.localParticipant.connectionQuality = 'excellent';
      room.emit('ConnectionQualityChanged');
    }, who);
    await peerLost.waitFor({ timeout: 3000 }).catch(() => { throw Error('No word about the lost connection (' + who + ')'); });
    await advance(61000);
    await gone.waitFor({ timeout: 4000 });
  }
  check(count('end') === 4, 'Disconnect ended a meeting for others');
  // Taken elsewhere already on the way in. Even a failed retry here cannot end the call there.
  meetings = [];
  await chat(pair);
  await page.evaluate(() => sessionStorage.setItem('blocked', 'elsewhere'));
  let kept = count('end');
  await call.click();
  await blockedSaid().waitFor();
  await page.waitForTimeout(500);
  check(count('end') === kept, 'Taken elsewhere on the way in ended the call');
  await page.evaluate(() => sessionStorage.setItem('blocked', '1'));
  await wayIn().click();
  await blockedSaid().waitFor();
  await page.waitForTimeout(500);
  check(count('end') === kept, 'A failed retry here ended the call taken elsewhere');
  await page.evaluate(() => sessionStorage.removeItem('blocked'));
  // They talk, her connection breaks and the way back fails, at the room or before it: the talk goes on for Ben.
  meetings = [];
  await chat(pair);
  await call.click();
  await tiles.waitFor();
  await comes();
  kept = count('end');
  await page.evaluate(() => { sessionStorage.setItem('blocked', '1'); window.room.emit('Disconnected', 0); });
  await page.getByRole('button', { name: 'Wieder beitreten' }).click();
  await wayIn().click();
  await blockedSaid().waitFor();
  await page.waitForTimeout(500);
  check(count('end') === kept, 'A failed way back ended the talk');
  refused = true;
  await wayIn().click();
  await page.locator('.mt-before .mt-error').filter({ hasText: 'antwortet nicht' }).waitFor();
  await page.waitForTimeout(500);
  check(count('end') === kept, 'A refused way back ended the talk');
  refused = false;
  await page.evaluate(() => sessionStorage.removeItem('blocked'));
  // Given up while still on the way back.
  let back;
  held = new Promise(resolve => { back = resolve; });
  await wayIn().click();
  await page.getByRole('button', { name: 'Abbrechen' }).click();
  await room.waitFor({ state: 'detached' });
  back();
  await page.waitForTimeout(800);
  check(count('end') === kept, 'A way back given up ended the talk');
  held = undefined;
  meetings = [];

  // „Abbrechen“ while it is still on its way.
  let go;
  held = new Promise(resolve => { go = resolve; });
  await chat(pair);
  await call.click();
  await page.getByRole('button', { name: 'Abbrechen' }).click();
  await room.waitFor({ state: 'detached' });
  go();
  await until(() => count('end') === kept + 1, 'A call given up on the way rings on');
  held = undefined;

  // Who is called: the card in every theme and on a phone, with the keyboard.
  const ring = page.getByRole('alertdialog');
  const called = () => { meetings = [meeting(ben.id, { ring: { seconds: 45, from: 'Ben' } })]; return meetings[0].id; };
  for (const [theme, width, height] of [['glass', 1280, 860], ['graphite', 1280, 860], ['atelier', 1280, 860], ['midnight', 1280, 860], ['glass', 375, 780], ['atelier', 375, 780]]) {
    await page.setViewportSize({ width, height });
    await look(theme);
    called();
    await chat(group);
    await ring.waitFor({ timeout: 15000 });
    check(await ring.getByRole('heading', { name: 'Ben ruft an' }).count() === 1, 'The card does not say who calls');
    // The list calls it by the same word (on a phone the card covers it).
    if (width > 760) await page.locator('.ch-rows').getByText('Anruf läuft').waitFor();
    const buttons = await ring.getByRole('button').allInnerTexts();
    check(JSON.stringify(buttons) === JSON.stringify(['Annehmen', 'Ablehnen']), 'The answers: ' + JSON.stringify(buttons));
    check(await wide() <= 0, theme + ' ' + width + ': wider than the window');
    await screenshot?.('ruf-' + theme + '-' + width);
  }
  // It rings with a tone, and in her quiet time without one.
  for (const quiet of [false, true]) {
    meetings = [];
    await chat(group);
    await page.getByRole('button', { name: 'Besprechung starten' }).waitFor();
    await page.mouse.click(5, 5);
    await page.evaluate(() => document.activeElement?.blur());
    const heard = asked.length;
    called();
    meetings[0].ring.quiet = quiet;
    await changed();
    await ring.waitFor();
    await page.waitForTimeout(500);
    check(await page.evaluate(() => window.tones > 0) === !quiet, 'quiet ' + quiet + ': tones ' + await page.evaluate(() => window.tones));
    // A key meant for the page, pressed before she saw the card, takes no call; in her quiet time the keyboard stays.
    check(await ring.evaluate(card => document.activeElement === card) === !quiet, 'quiet ' + quiet + ': the keyboard is at ' + await page.evaluate(() => document.activeElement.outerHTML.slice(0, 80)));
    for (const key of ['Space', 'Enter']) await page.keyboard.press(key);
    await page.waitForTimeout(500);
    check(await ring.count() === 1 && !asked.slice(heard).some(row => ['join', 'later'].includes(row[0])), 'quiet ' + quiet + ': a key answered the call');
  }
  let calls = called();
  await chat(group);
  await ring.getByRole('button', { name: 'Ablehnen' }).press('Enter');
  await ring.waitFor({ state: 'detached' });
  await until(() => asked.some(row => row[0] === 'later' && row[1] === calls && row[2]?.declined === true), '„Ablehnen“ did not say no');

  // „Annehmen“ leads straight into the room.
  await page.setViewportSize({ width: 1280, height: 860 });
  await look('midnight');
  calls = called();
  await chat(group);
  await ring.waitFor();
  const joins = count('join');
  await ring.getByRole('button', { name: 'Annehmen' }).press('Enter');
  await tiles.waitFor();
  // Going in is what ends the ringing; nothing else is sent.
  check(count('join') === joins + 1 && !asked.some(row => row[0] === 'later' && row[1] === calls), '„Annehmen“: ' + JSON.stringify(asked.slice(-4)));
  await until(async () => JSON.stringify(await media()) === '[true,false]', 'Accepted: microphone on, camera off');
  await screenshot?.('angenommen');
  const ends = count('end');
  await leave();
  await page.getByText('Du hast die Besprechung verlassen').waitFor();
  check(count('end') === ends, 'Who was called ended the meeting by leaving');
  // Back to where she accepted, while Ben is still in: no microphone by itself.
  await page.evaluate(() => window.dispatchEvent(new CustomEvent('lumen-open', { detail: { page: 'settings', jump: null } })));
  await page.locator('.ch-page').waitFor({ state: 'detached' });
  await page.goBack();
  await page.locator('.ch-page').waitFor();
  await page.waitForTimeout(1500);
  check(count('join') === joins + 1 && !await tiles.count(), '„Back“ opened the room again');

  // The Mitteilung's „Annehmen“ (sw.js adds `accept`), and the same address once it no longer rings.
  calls = called();
  await chat(pair, '&meeting=' + calls + '&accept=1');
  await tiles.waitFor({ timeout: 15000 });
  calls = called();
  meetings[0].ring = null;
  const before = count('join');
  await chat(pair, '&meeting=' + calls + '&accept=1');
  await page.locator('.mt-before').getByRole('button', { name: /^(Beitreten|Nur zuhören)$/ }).waitFor();
  await page.waitForTimeout(800);
  check(count('join') === before && !await tiles.count(), 'An address alone opened the room');
  // The Mitteilung's „Annehmen“ of a group: the entrance, though it rings.
  meetings = [meeting(ben.id, { chat: group, ring: { seconds: 45, from: 'Ben', group: 'Gartenhaus' } })];
  await chat(group, '&meeting=' + meetings[0].id + '&accept=1');
  await wayIn().waitFor();
  await page.waitForTimeout(800);
  check(count('join') === before && !await tiles.count(), 'The Mitteilung of a group opened the microphone');
  // A click on the Mitteilung itself: the entrance, as before.
  calls = called();
  await chat(pair, '&meeting=' + calls);
  await page.locator('.mt-before').getByRole('button', { name: /^(Beitreten|Nur zuhören)$/ }).waitFor();
  check(count('join') === before, 'A click on the Mitteilung went straight in');
  // The card stands over that entrance and answers: whether it was there first or comes to it.
  for (const target of [pair, group]) {
    const incoming = { seconds: 45, from: 'Ben', group: target === group ? 'Gartenhaus' : undefined };
    for (const first of ['card', 'entrance']) {
      meetings = [meeting(ben.id, { chat: target, ring: incoming })];
      calls = meetings[0].id;
      if (first === 'card') {
        await chat(target === pair ? group : pair);
        await ring.waitFor();
        await page.evaluate(([chat, meeting]) => window.dispatchEvent(new CustomEvent('lumen-open', { detail: { page: 'chat', jump: { kind: 'chat', id: chat, meeting } } })), [target, calls]);
        await wayIn().waitFor();
      } else {
        meetings[0].ring = null;
        await chat(target, '&meeting=' + calls);
        await wayIn().waitFor();
        meetings[0].ring = incoming;
        await changed(target);
      }
      const at = count('join'), told = count('later');
      await ring.getByRole('button', { name: 'Annehmen' }).click({ timeout: 8000 });
      if (target === pair) {
        await tiles.waitFor({ timeout: 8000 });
        check(count('join') === at + 1, first + ' first: „Annehmen“ over the entrance did not join');
        continue;
      }
      // A group: still the entrance, nothing to be heard, and it rings nowhere any more.
      await until(() => count('later') === told + 1, first + ' first: a group went on ringing');
      check(JSON.stringify(asked.filter(row => row[0] === 'later').at(-1)[2]) === '{}', 'A group was told „declined“');
      await wayIn().waitFor();
      await page.waitForTimeout(500);
      check(count('join') === at && !await tiles.count(), first + ' first: „Annehmen“ in a group opened the microphone');
    }
    // A frame that has the keyboard keeps it: Enter in it answers nothing.
    meetings = [];
    await chat(group);
    await page.getByRole('button', { name: 'Besprechung starten' }).waitFor();
    await page.evaluate(() => { const frame = document.createElement('iframe'); document.querySelector('.ch-page').append(frame); frame.focus(); });
    meetings = [meeting(ben.id, { chat: target, ring: incoming })];
    await changed(target);
    await ring.waitFor();
    check(await page.evaluate(() => document.activeElement.tagName) === 'IFRAME', 'The card took the keyboard from a frame');
  }
  // A set meeting of two is no call, also in the list.
  meetings = [meeting(ben.id, { starts: new Date(Date.now() - 60000).toISOString(), begins_in: -60, ends_in: 3600, waits: false, on: true, call: null, answers: { coming: [], not: [], open: [anna.id] } })];
  await chat(group);
  await page.locator('.ch-rows').getByText('Besprechung läuft').waitFor({ timeout: 8000 });
  meetings = [];

  // The administration tries sound and picture.
  for (const [theme, language] of [['glass', 'de'], ['atelier', 'en']]) {
    await look(theme, language);
    await page.goto(origin + '/?app=settings&section=administration');
    const button = page.getByRole('button', { name: language === 'de' ? 'Ton und Bild prüfen' : 'Test sound and picture' });
    await button.click({ timeout: 30000 });
    await page.getByRole('status').filter({ hasText: language === 'de' ? 'Ton und Bild kommen durch.' : 'Sound and picture get through.' }).waitFor();
    await button.scrollIntoViewIfNeeded();
    await screenshot?.('pruefen-gut-' + theme);
    await page.evaluate(() => sessionStorage.setItem('blocked', '1'));
    await button.click();
    await page.getByRole('status').filter({ hasText: '7881' }).filter({ hasText: '7882' }).waitFor();
    await screenshot?.('pruefen-zu-' + theme);
    // Nothing answers: what the one who runs the server has to look at.
    await page.evaluate(() => sessionStorage.setItem('blocked', 'silent'));
    await button.click();
    await page.getByRole('status').filter({ hasText: language === 'de' ? 'ob ein vorgeschalteter Proxy' : 'a proxy in front of it' }).waitFor({ timeout: 8000 });
    await screenshot?.('pruefen-stumm-' + theme);
    await page.evaluate(() => sessionStorage.removeItem('blocked'));
  }
  await page.setViewportSize({ width: 375, height: 780 });
  await page.getByRole('button', { name: 'Test sound and picture' }).scrollIntoViewIfNeeded();
  check(await wide() <= 0, 'The settings are wider than the phone');
  await screenshot?.('pruefen-schmal');
  check(count('check') === 6, 'Checks: ' + count('check'));
  check(!errors.length, errors.join('; '));
}
