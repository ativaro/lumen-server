// Turning the transcript on for the first time makes the routine for the minutes, and its text is one short sentence that
// names the skill lumen-chat (how the minutes are written stands there, not in the page), in German and in English. The
// room is a stand-in: no service, no device.
async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Synthetic loopback fixture required");
  const check = (condition, message) => { if (!condition) throw Error(message); };
  const module = `
    export const Track = { Source: { Microphone: 'microphone', Camera: 'camera', ScreenShare: 'screen_share', ScreenShareAudio: 'screen_share_audio' } };
    export const RoomEvent = new Proxy({}, { get: (_, name) => name });
    export const DisconnectReason = { CLIENT_INITIATED: 1 };
    export class Room {
      constructor() {
        this.localParticipant = { identity: 'u', name: 'Anna', isMicrophoneEnabled: false, isCameraEnabled: false, isScreenShareEnabled: false,
          getTrackPublication: () => undefined, setMicrophoneEnabled: async () => {}, setCameraEnabled: async () => {}, publishData: async () => {} };
        this.remoteParticipants = new Map(); this.canPlaybackAudio = true;
      }
      on() { return this; }
      async connect() {}
      async disconnect() {}
    }`;
  const anna = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic' };
  const room = '60000000-0000-4000-8000-000000000001', meeting = '70000000-0000-4000-8000-000000000001', job = '80000000-0000-4000-8000-000000000001';
  const members = [{ id: anna.id, since: 0, read: 0, delivered: 0 }];
  const head = { id: room, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, pinned: false, members };
  const names = { [anna.id]: 'Anna' };
  const seen = { made: [], enabled: [] };
  const context = page.context();
  const words = {
    de: { join: 'Beitreten', ready: 'Bereit?', on: 'Mitschrift einschalten', said: /schreibt Lumen das Protokoll/, prompt: 'Schreib das Protokoll der Besprechung in den Chat (Anleitung lumen-chat).' },
    en: { join: 'Join', ready: 'Ready?', on: 'Turn transcript on', said: /Lumen writes the minutes/, prompt: 'Write the minutes of the meeting into the chat (skill lumen-chat).' },
  };
  for (const language of ['de', 'en']) {
    const made = [], enabled = [];
    const one = await context.newPage();
    await one.addInitScript(language => {
      localStorage.setItem('lumen-language', language);
      navigator.mediaDevices.getUserMedia = async () => new AudioContext().createMediaStreamDestination().stream;
    }, language);
    await one.route(/livekit-client\.js/, route => route.fulfill({ contentType: 'text/javascript', body: module }));
    await one.route('**/api/**', route => {
      const request = route.request(), path = new URL(request.url()).pathname.slice(4), send = json => route.fulfill({ json });
      if (path === '/me') return send({ user: anna, can_create: true });
      if (path === '/chats') return send({ chats: [{ ...head, unread: 0, mentioned: false, last: null }], names });
      if (path === '/chats/' + room) return send({ ...head, admin: false, messages: [], reactions: [], links: [], project: null, names, pins: [], older: false, more: false, runs: [] });
      if (path === '/chats/people') return send({ people: [] });
      if (path === '/meetings') return send({ on: true, meetings: [{ id: meeting, chat: room, title: '', starts: null, created: '2026-12-19T09:00:00Z', by: anna.id, host: true, key: 'k', script: false }] });
      if (path === `/meetings/${meeting}/join`) return send({ url: 'ws://127.0.0.1:1', token: 't', meeting, ticket: 'k', script: false, host: true });
      if (path === `/meetings/${meeting}/script`) return send({ script: true, first: true, chat: room });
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
    await one.getByRole('button', { name: text.join, exact: true }).click();
    const toggle = one.getByRole('button', { name: text.on, exact: true });
    await toggle.waitFor();
    await toggle.click();
    await one.getByText(text.said).waitFor();
    check(made.length === 1, language + ': one routine made, not ' + made.length);
    const body = made[0];
    check(body.trigger === 'meeting.ended' && body.chat_id === room && body.once === true, language + ': ' + JSON.stringify(body));
    check(body.prompt === text.prompt, language + ': text of the routine: ' + body.prompt);
    check(body.prompt.length < 100 && !/mm:ss|Entschieden|decided/.test(body.prompt), language + ': the format stays out of the page: ' + body.prompt);
    check(enabled.length === 1 && enabled[0].enabled === true && enabled[0].revision === 1, language + ': switched on after: ' + JSON.stringify(enabled));
    seen.made.push(body.prompt); seen.enabled.push(enabled.length);
    await one.close();
  }
  return seen;
}
