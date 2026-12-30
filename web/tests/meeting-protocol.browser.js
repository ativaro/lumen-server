// Turning the transcript on for the first time makes the routine for the minutes, and its text is one short sentence that
// names the skill lumen-chat (how the minutes are written stands there, not in the page), in German and in English.
// While the transcript is off, a member reads at the entrance and in the room that there are no minutes without it, with
// the switch; a guest does not, and nothing turns it on by itself. The room is a stand-in: no service, no device.
async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Synthetic loopback fixture required");
  const check = (condition, message) => { if (!condition) throw Error(message); };
  const module = `
    export const Track = { Source: { Microphone: 'microphone', Camera: 'camera', ScreenShare: 'screen_share', ScreenShareAudio: 'screen_share_audio' } };
    export class DefaultReconnectPolicy {}
    export const RoomEvent = new Proxy({}, { get: (_, name) => name });
    export const DisconnectReason = { CLIENT_INITIATED: 1 };
    export class Room {
      constructor() {
        this.localParticipant = { identity: 'u', name: 'Anna', isMicrophoneEnabled: false, isCameraEnabled: false, isScreenShareEnabled: false,
          getTrackPublication: () => undefined, setMicrophoneEnabled: async () => {}, setCameraEnabled: async () => {}, publishData: async () => {} };
        this.remoteParticipants = new Map(); this.canPlaybackAudio = true;
      }
      on(name, handler) { if (name === 'Disconnected') this.left = handler; return this; }
      async connect() {}
      async disconnect() { this.left?.(1); }
    }`;
  const anna = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic' };
  const room = '60000000-0000-4000-8000-000000000001', meeting = '70000000-0000-4000-8000-000000000001', job = '80000000-0000-4000-8000-000000000001';
  const members = [{ id: anna.id, since: 0, read: 0, delivered: 0 }];
  const head = { id: room, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, pinned: false, members };
  const names = { [anna.id]: 'Anna' };
  const context = page.context();
  const shot = async (one, name) => process.env.BILDER && await one.screenshot({ path: 'output/playwright/meeting-transcript-' + name + '.png' });
  const words = {
    de: { join: 'Beitreten', ready: 'Bereit?', on: 'Mitschrift einschalten', said: /schreibt Lumen das Protokoll/, prompt: 'Schreib das Protokoll der Besprechung in den Chat (Anleitung lumen-chat).',
      without: 'Ohne Mitschrift kommt Gesagtes nicht ins Protokoll.', turn: 'Einschalten', leave: 'Besprechung verlassen', again: 'Wieder beitreten' },
    en: { join: 'Join', ready: 'Ready?', on: 'Turn transcript on', said: /Lumen writes the minutes/, prompt: 'Write the minutes of the meeting into the chat (skill lumen-chat).',
      without: 'Without a transcript, what is said does not get into the minutes.', turn: 'Switch on', leave: 'Leave the meeting', again: 'Join again' },
  };
  /** A page at the entrance of the meeting of the chat. `hears`: whether the server can write what is said. */
  async function entrance(language, hears = true, width = 1280) {
    const made = [], enabled = [], switched = [];
    const one = await context.newPage();
    await one.setViewportSize({ width, height: width < 500 ? 780 : 900 });
    await one.addInitScript(language => {
      localStorage.setItem('lumen-language', language);
      MediaDevices.prototype.getUserMedia = async () => new AudioContext().createMediaStreamDestination().stream;
    }, language);
    await one.route(/livekit-client\.js/, route => route.fulfill({ contentType: 'text/javascript', body: module }));
    await one.route('**/api/**', route => {
      const request = route.request(), path = new URL(request.url()).pathname.slice(4), send = json => route.fulfill({ json });
      if (path === '/me') return send({ user: anna, can_create: true });
      if (path === '/chats') return send({ chats: [{ ...head, unread: 0, mentioned: false, last: null }], names });
      if (path === '/chats/' + room) return send({ ...head, admin: false, messages: [], reactions: [], links: [], project: null, names, pins: [], older: false, more: false, runs: [] });
      if (path === '/chats/people') return send({ people: [] });
      if (path === '/meetings') return send({ on: true, hears, meetings: [{ id: meeting, chat: room, title: '', starts: null, created: '2026-12-19T09:00:00Z', by: anna.id, host: true, key: 'k', script: false }] });
      if (path === `/meetings/${meeting}/join`) return send({ url: 'ws://127.0.0.1:1', token: 't', meeting, ticket: 'k', script: false, host: true });
      if (path === `/meetings/${meeting}/script`) { switched.push(request.postDataJSON()); return send({ script: request.postDataJSON().on, first: true, chat: room }); }
      if (path === '/routines' && request.method() === 'POST') { made.push(request.postDataJSON()); return send({ id: job, revision: 1 }); }
      if (path === `/routines/${job}` && request.method() === 'PATCH') { enabled.push(request.postDataJSON()); return send({ id: job, revision: 2 }); }
      if (path === '/status') return send({ ready: true });
      if (path === '/health') return send({ worker: true });
      if (path === '/sync-preferences') return send({ profile: { language, appearance: 'glass' }, enabled: false, revision: 0 });
      if (path.endsWith('/events/stream')) return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
      if (['/code-library', '/conversations', '/project-collections'].includes(path)) return send({ items: [], next: null });
      if (['/acts', '/tasks', '/services', '/services/mcp', '/documents', '/managed-devices', '/desktop-actions', '/devices', '/calendar/local'].includes(path)) return send([]);
      return send({});
    });
    const text = words[language];
    await one.goto(origin + '/?app=chat&chat=' + room);
    // The banner of the chat opens the entrance of the meeting; its own button joins.
    await one.getByRole('button', { name: text.join, exact: true }).click();
    await one.getByRole('heading', { name: text.ready }).waitFor();
    return { one, text, made, enabled, switched, join: () => one.getByRole('button', { name: text.join, exact: true }).click(),
      toggle: one.getByRole('button', { name: text.on, exact: true }), offer: one.getByRole('switch'), line: one.getByText(text.without),
      turn: one.getByRole('button', { name: text.turn, exact: true }) };
  }
  const settled = async (list, count, message) => { for (let n = 0; n < 50 && list.length < count; n++) await page.waitForTimeout(100); await page.waitForTimeout(300); check(list.length === count, message + ': ' + JSON.stringify(list)); };
  const seen = { made: [], enabled: [] };
  for (const language of ['de', 'en']) {
    const { one, text, made, enabled, switched, join, toggle, offer, line, turn } = await entrance(language);
    // At the entrance: one sentence with a switch, off.
    await line.waitFor();
    check(await offer.count() === 1 && !await offer.isChecked(), language + ': the switch at the entrance is there and off');
    await shot(one, language + '-vorraum');
    await join();
    // In the room the sentence stays while the transcript is off, and nothing was switched by itself.
    await turn.waitFor();
    await line.waitFor();
    await shot(one, language + '-raum');
    check(!switched.length, language + ': switched by itself: ' + JSON.stringify(switched));
    await toggle.click();
    await one.getByText(text.said).waitFor();
    await line.waitFor({ state: 'detached' });
    check(made.length === 1, language + ': one routine made, not ' + made.length);
    const body = made[0];
    check(body.trigger === 'meeting.ended' && body.chat_id === room && body.once === true, language + ': ' + JSON.stringify(body));
    check(body.prompt === text.prompt, language + ': text of the routine: ' + body.prompt);
    check(body.prompt.length < 100 && !/mm:ss|Entschieden|decided/.test(body.prompt), language + ': the format stays out of the page: ' + body.prompt);
    check(enabled.length === 1 && enabled[0].enabled === true && enabled[0].revision === 1, language + ': switched on after: ' + JSON.stringify(enabled));
    seen.made.push(body.prompt); seen.enabled.push(enabled.length);
    await one.close();
  }

  // Set at the entrance: switched on once inside, with the same routine; coming back does not switch it on again.
  for (const width of [1280, 390]) {
    const { one, text, made, switched, join, offer, line, turn } = await entrance('de', true, width);
    await offer.check();
    await shot(one, 'vorraum-an-' + width);
    await one.waitForTimeout(300);
    check(!switched.length, 'Asked before joining: ' + JSON.stringify(switched));
    await join();
    await one.getByText(text.said).waitFor();
    await settled(switched, 1, 'Once switched on');
    check(switched[0].on === true && made.length === 1, 'One routine: ' + JSON.stringify([switched, made]));
    await line.waitFor({ state: 'detached' });
    await one.getByRole('button', { name: text.leave, exact: true }).click();
    await one.getByRole('button', { name: text.again, exact: true }).click();
    await offer.waitFor();
    check(!await offer.isChecked(), 'The switch is set again by itself');
    await join();
    await turn.waitFor();
    await shot(one, 'raum-' + width);
    check(await one.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'Wider than the window at ' + width);
    await settled(switched, 1, 'Coming back switched it again');
    // The button beside the sentence does the same.
    await turn.click();
    await line.waitFor({ state: 'detached' });
    await settled(switched, 2, 'The button beside the sentence');
    await one.close();
  }

  // A server that cannot write what is said: the sentence, without a switch that could not work.
  {
    const { one, join, offer, line, turn, toggle } = await entrance('de', false);
    await line.waitFor();
    check(!await offer.count(), 'A switch that cannot work at the entrance');
    await join();
    await toggle.waitFor();
    await line.waitFor();
    check(!await turn.count(), 'A button that cannot work in the room');
    await one.close();
  }

  // A guest switches nothing and is not told about minutes.
  {
    const one = await context.newPage();
    await one.addInitScript(() => { localStorage.setItem('lumen-language', 'de'); MediaDevices.prototype.getUserMedia = async () => new AudioContext().createMediaStreamDestination().stream; });
    await one.route(/livekit-client\.js/, route => route.fulfill({ contentType: 'text/javascript', body: module }));
    await one.route('**/api/**', route => {
      const path = new URL(route.request().url()).pathname.slice(4);
      if (path === '/meetings/guest') return route.fulfill({ json: { title: 'Planung', by: 'Anna', starts: null, script: false, recording: false } });
      if (path === '/meetings/guest/join') return route.fulfill({ json: { url: 'ws://127.0.0.1:1', token: 't', meeting, ticket: 'k', script: false } });
      return route.fulfill({ json: {} });
    });
    await one.goto(origin + '/gast#key');
    await one.getByLabel('Dein Name').fill('Jonas');
    const without = one.getByText(words.de.without);
    check(!await without.count() && !await one.getByRole('switch').count(), 'The guest is offered the transcript at the entrance');
    await one.getByRole('button', { name: 'Beitreten', exact: true }).click();
    await one.getByRole('button', { name: words.de.leave, exact: true }).waitFor();
    check(!await without.count() && !await one.getByRole('button', { name: words.de.turn, exact: true }).count(), 'The guest is offered the transcript in the room');
    await one.close();
  }
  return seen;
}
