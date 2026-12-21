// „Was hab ich verpasst?“ in a meeting asks Lumen about this meeting and its transcript, not for an overview. The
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
  const room = '60000000-0000-4000-8000-000000000001', meeting = '70000000-0000-4000-8000-000000000001', began = '2026-12-17T13:05:00Z';
  const members = [{ id: anna.id, since: 0, read: 0, delivered: 0 }];
  const head = { id: room, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, pinned: false, members };
  const names = { [anna.id]: 'Anna' };
  let asked;
  await page.addInitScript(() => {
    localStorage.setItem('lumen-language', 'de');
    navigator.mediaDevices.getUserMedia = async () => new AudioContext().createMediaStreamDestination().stream;
  });
  await page.route(/livekit-client\.js/, route => route.fulfill({ contentType: 'text/javascript', body: module }));
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname.slice(4), send = json => route.fulfill({ json });
    if (path === '/me') return send({ user: anna, can_create: true });
    if (path === '/chats') return send({ chats: [{ ...head, unread: 0, mentioned: false, last: null }], names });
    if (path === '/chats/' + room) return send({ ...head, admin: false, messages: [], reactions: [], links: [], project: null, names, pins: [], older: false, more: false, runs: [] });
    if (path === '/chats/people') return send({ people: [] });
    if (path === '/meetings') return send({ on: true, meetings: [{ id: meeting, chat: room, title: '', starts: null, created: began, by: anna.id, host: true, key: 'k', script: true }] });
    if (path === `/meetings/${meeting}/join`) return send({ url: 'ws://127.0.0.1:1', token: 't', meeting, ticket: 'k', script: true, host: true });
    if (path === `/chats/${room}/lumen`) { asked = route.request().postDataJSON().prompt; return send({ task: meeting }); }
    if (path === '/status') return send({ ready: true });
    if (path === '/health') return send({ worker: true });
    if (path === '/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path.endsWith('/events/stream')) return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/code-library', '/conversations', '/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/acts', '/tasks', '/services', '/services/mcp', '/documents', '/managed-devices', '/desktop-actions', '/devices', '/calendar/local'].includes(path)) return send([]);
    return send({});
  });
  await page.goto(origin + '/?app=chat&chat=' + room);
  await page.getByRole('button', { name: 'Beitreten', exact: true }).click();
  const missed = page.getByRole('button', { name: 'Was hab ich verpasst?' });
  await page.getByRole('button', { name: 'Beitreten', exact: true }).or(missed).first().waitFor();
  if (!await missed.count()) await page.getByRole('button', { name: 'Beitreten', exact: true }).click();
  await missed.click();
  for (let i = 0; i < 50 && !asked; i++) await page.waitForTimeout(100);
  check(asked?.startsWith('Was hab ich in dieser Besprechung verpasst?\n\n('), 'Question: ' + asked);
  for (const part of ['laufende Besprechung dieses Chats (begonnen ' + began + ')', 'Mitschrift', 'gesprochenen Zeilen (spoken)', room])
    check(asked.includes(part), 'Missing ' + part + ': ' + asked);
}
