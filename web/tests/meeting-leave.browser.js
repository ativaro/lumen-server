// What is being said when she leaves a meeting with a transcript goes to the server, and is answered, while she is
// still in the room. The room is a stand-in and the microphone a tone: no service, no device.
async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Synthetic loopback fixture required");
  const check = (condition, message) => { if (!condition) throw Error(message); };
  const room = `
    export const Track = { Source: { Microphone: 'microphone', Camera: 'camera', ScreenShare: 'screen_share', ScreenShareAudio: 'screen_share_audio' } };
    export class DefaultReconnectPolicy {}
    export const RoomEvent = new Proxy({}, { get: (_, name) => name });
    export const DisconnectReason = { CLIENT_INITIATED: 1 };
    export class Room {
      constructor() {
        const me = this.localParticipant = { identity: 'guest:1', name: 'Gast', isMicrophoneEnabled: false, isCameraEnabled: false, isScreenShareEnabled: false,
          getTrackPublication: source => source === 'microphone' && me.track ? { track: { mediaStreamTrack: me.track } } : undefined,
          setMicrophoneEnabled: async on => { me.track = on ? (await navigator.mediaDevices.getUserMedia({ audio: true })).getTracks()[0] : undefined; me.isMicrophoneEnabled = on; },
          setCameraEnabled: async () => {}, publishData: async () => {} };
        this.remoteParticipants = new Map(); this.canPlaybackAudio = true; this.handlers = {};
      }
      on(name, handler) { this.handlers[name] = handler; return this; }
      async connect() {}
      async disconnect() { window.order.push('left'); this.handlers.Disconnected?.(1); }
    }`;
  await page.addInitScript(() => {
    localStorage.setItem('lumen-language', 'de');
    window.order = [];
    MediaDevices.prototype.getUserMedia = async () => {
      const context = new AudioContext(), tone = context.createOscillator(), out = context.createMediaStreamDestination();
      tone.connect(out); tone.start();
      return out.stream;
    };
  });
  await page.route(/livekit-client\.js/, route => route.fulfill({ contentType: 'text/javascript', body: room }));
  await page.route('**/api/**', async route => {
    const path = new URL(route.request().url()).pathname.slice(4);
    if (path === '/meetings/guest') return route.fulfill({ json: { title: 'Planung', by: 'Mia', starts: null, script: true } });
    if (path === '/meetings/guest/join') return route.fulfill({ json: { url: 'ws://127.0.0.1:1', token: 't', meeting: 'm', ticket: 'k', script: true } });
    if (path === '/meetings/m/speech') {
      await page.evaluate(() => window.order.push('handed in'));
      await new Promise(done => setTimeout(done, 1000));
      await page.evaluate(() => window.order.push('answered'));
      return route.fulfill({ json: { line: 1 } });
    }
    return route.fulfill({ json: {} });
  });
  await page.goto(origin + '/gast#key');
  await page.getByLabel('Dein Name').fill('Jonas');
  await page.getByRole('button', { name: 'Beitreten' }).click();
  await page.getByRole('button', { name: 'Besprechung verlassen' }).waitFor();
  await page.waitForTimeout(1500);
  check((await page.evaluate(() => window.order)).length === 0, 'A sentence that goes on is not sent yet');
  await page.getByRole('button', { name: 'Besprechung verlassen' }).click();
  await page.getByText('Du hast die Besprechung verlassen').waitFor();
  const order = await page.evaluate(() => window.order);
  check(order.join() === 'handed in,answered,left', 'The last sentence goes first: ' + order);
}
