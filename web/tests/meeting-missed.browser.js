// „Was hab ich verpasst?“ in a meeting: there only while the transcript runs and never for a guest; one click opens Lumen's
// column beside the running meeting and asks about it, a further question there reads anew, and closing the column
// leads back to the meeting. A source behind a spoken sentence shows the transcript beside the meeting, with the way back
// to the answer. Ctrl+K searches from inside the meeting, and the message of a hit shows in the chat beside it. The room is
// a stand-in: no service, no device.
async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error("Synthetic loopback fixture required");
  const check = (condition, message) => { if (!condition) throw Error(message); };
  const module = `
    export const Track = { Source: { Microphone: 'microphone', Camera: 'camera', ScreenShare: 'screen_share', ScreenShareAudio: 'screen_share_audio' } };
    export class DefaultReconnectPolicy {}
    export const RoomEvent = new Proxy({}, { get: (_, name) => name });
    export const DisconnectReason = { CLIENT_INITIATED: 1 };
    const person = (identity, name) => ({ identity, name, attributes: {}, connectionQuality: 'excellent', isSpeaking: false,
      isMicrophoneEnabled: false, isCameraEnabled: false, isScreenShareEnabled: false, getTrackPublication: () => undefined,
      setMicrophoneEnabled: async () => {}, setCameraEnabled: async () => {}, publishData: async () => {} });
    export class Room {
      constructor() {
        window.room = this; this.handlers = {}; this.canPlaybackAudio = true;
        this.localParticipant = person('u', 'Anna');
        this.remoteParticipants = new Map([['b', person('b', 'Ben')], ['c', person('c', 'Cleo')]]);
      }
      on(event, handler) { (this.handlers[event] ??= []).push(handler); return this; }
      async connect() {}
      async disconnect() { window.left = true; }
    }`;
  const anna = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic' };
  const room = '60000000-0000-4000-8000-000000000001', meeting = '70000000-0000-4000-8000-000000000001', began = '2026-12-17T13:05:00Z';
  const members = [{ id: anna.id, since: 0, read: 0, delivered: 0 }];
  const head = { id: room, kind: 'group', name: 'Gartenhaus', icon: 'house', muted: false, pinned: false, members };
  const names = { [anna.id]: 'Anna' };
  const other = '60000000-0000-4000-8000-000000000002', garage = { ...head, id: other, name: 'Werkstatt' };
  const there = { id: 'a0000000-0000-4000-8000-000000000001', seq: 1, sender: anna.id, text: 'Der Preis steht', note: null, about: null, created: began };
  const here = { ...there, id: 'a0000000-0000-4000-8000-000000000002', text: 'Preis noch offen' };
  const answers = ['Ben bestellt die Dachlatten bis Freitag [01:40]. Offen ist noch die Farbe [04:12]. Gesagt [4](/?app=chat&chat=' + room + '&message=4).', 'Zur Farbe: Cleo ist für Grau [06:03].', 'Neu: Jonas bringt Schrauben mit [07:15].'];
  const asked = [];
  let refuse = false;
  await page.addInitScript(() => {
    localStorage.setItem('lumen-language', 'de');
    localStorage.setItem('lumen-appearance', sessionStorage.getItem('look') ?? 'glass');
    navigator.mediaDevices.getUserMedia = async () => new AudioContext().createMediaStreamDestination().stream;
  });
  await page.route(/livekit-client\.js/, route => route.fulfill({ contentType: 'text/javascript', body: module }));
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url()), path = url.pathname.slice(4), send = json => route.fulfill({ json });
    const runs = asked.map((body, at) => ({ task: '80000000-0000-4000-8000-00000000000' + at, key: body.key, message: null, created: began,
      state: 'completed', question: body.prompt, result: answers[at] }));
    if (path === '/me') return send({ user: anna, can_create: true });
    if (path === '/chats') return send({ chats: [head, garage].map(row => ({ ...row, unread: 0, mentioned: false, last: null })), names });
    if (path === '/chats/' + other) return send({ ...garage, admin: false, messages: [there], reactions: [], links: [], project: null, names, pins: [], older: false, more: false, runs: [] });
    if (path === '/search') return send({ names, groups: [{ app: 'chat', next: null, hits: [[there, garage], [here, head]].map(([said, chat]) =>
      ({ ...said, chat: chat.id, group: true, name: chat.name, icon: 'house', peer: null, lumen: false, file: null, voice: null, links: 0 })) }] });
    if (path === '/chats/' + room) return send({ ...head, admin: false, messages: [here], reactions: [], links: [], project: null, names, pins: [], older: false, more: false, runs,
      ...url.searchParams.get('at') === '4' ? { spoken: { meeting, line: 4 } } : {} });
    if (path === `/meetings/${meeting}/lines`) return send({ title: '', began, ended: null, script: true,
      lines: [{ number: 4, at: began, from: 'Ben', words: 'Die Dachlatten bestelle ich bis Freitag' }] });
    if (path === '/chats/people') return send({ people: [] });
    if (path === '/meetings') return send({ on: true, meetings: [{ id: meeting, chat: room, title: '', starts: null, created: began, by: anna.id, host: true, key: 'k', script: true }] });
    if (path === `/meetings/${meeting}/join`) return send({ url: 'ws://127.0.0.1:1', token: 't', meeting, ticket: 'k', script: false, host: true });
    if (path === '/meetings/guest') return send({ title: '', by: 'Anna', starts: null, script: true, recording: false });
    if (path === '/meetings/guest/join') return send({ url: 'ws://127.0.0.1:1', token: 't', meeting, ticket: 'k', script: true });
    if (path === `/chats/${room}/lumen`) { if (refuse) return route.fulfill({ status: 403, json: { detail: 'Dieses Fenster darf Lumen nicht fragen.' } }); asked.push(route.request().postDataJSON()); return send({ task: '80000000-0000-4000-8000-00000000000' + (asked.length - 1) }); }
    if (path === '/status') return send({ ready: true });
    if (path === '/health') return send({ worker: true });
    if (path === '/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path.endsWith('/events/stream')) return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/code-library', '/conversations', '/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/acts', '/tasks', '/services', '/services/mcp', '/documents', '/managed-devices', '/desktop-actions', '/devices', '/calendar/local'].includes(path)) return send([]);
    return send({});
  });
  const button = page.getByRole('button', { name: 'Was hab ich verpasst?' });
  const column = page.getByRole('complementary', { name: 'Lumen' });
  const tiles = page.locator('.mt-tiles'), stage = page.locator('.ch-stage');
  const writing = on => page.evaluate(on => window.room.handlers.RoomMetadataChanged.forEach(handle => handle(JSON.stringify({ script: on }))), on);
  async function enter() {
    await page.goto(origin + '/?app=chat&chat=' + room);
    await page.getByRole('button', { name: 'Beitreten', exact: true }).click();
    // The bar above the messages leads to the entrance, the entrance into the room.
    await page.getByRole('button', { name: 'Nur zuhören' }).or(page.locator('.mt-before').getByRole('button', { name: 'Beitreten' })).click();
    await tiles.waitFor();
  }

  await page.setViewportSize({ width: 1440, height: 900 });
  await enter();
  await page.getByText('Mitschrift aus').waitFor();
  check(!await button.count(), 'The button stands without a transcript');
  await writing(true);
  await button.waitFor();
  await writing(false);
  await button.waitFor({ state: 'detached' });
  await writing(true);
  await button.waitFor();
  await page.waitForTimeout(500);
  check(!asked.length, 'Something was asked without a click');
  await screenshot?.('breit-raum');

  for (const [width, height, name] of [[1440, 900, 'breit'], [390, 844, 'schmal']]) {
    await page.setViewportSize({ width, height });
    asked.length = 0;
    await enter();
    await writing(true);
    if (name === 'schmal') await screenshot?.('schmal-raum');
    await button.click();
    await column.getByText('Offen ist noch die Farbe').waitFor();
    const first = asked[0].prompt;
    check(first.startsWith('Was hab ich in dieser Besprechung verpasst?\n\n('), 'Question: ' + first);
    const runs = 'läuft gerade eine Besprechung (begonnen ' + began + ', die Mitschrift läuft noch)';
    for (const part of [runs, 'gesprochenen Zeilen (spoken)', room, 'Die Antwort sehe nur ich.'])
      check(first.includes(part), 'Missing ' + part + ': ' + first);
    check(await tiles.isVisible() === (name === 'breit'), name + ': the meeting beside or under the column');
    check(!await stage.isVisible(), name + ': the chat stands there too');
    await screenshot?.(name + '-spalte');
    // Under the column or beside it: everyone who speaks still sees that the transcript runs.
    check(await page.getByText('Mitschrift läuft – alle sehen das').isVisible(), name + ': the column hides that the transcript runs');

    await column.getByRole('textbox', { name: 'Nachricht an Lumen' }).fill('Und was ist mit der Farbe?');
    await column.getByRole('button', { name: 'An Lumen senden' }).click();
    await column.getByText('Cleo ist für Grau').waitFor();
    check(asked[1].after === '80000000-0000-4000-8000-000000000000', 'Not the same conversation: ' + asked[1].after);
    check(asked[1].prompt.includes(runs), 'A further question does not say that the meeting runs: ' + asked[1].prompt);
    // So does a ready sentence of the column.
    await column.getByRole('button', { name: 'Was ist passiert?' }).click();
    await column.getByText('Jonas bringt Schrauben').waitFor();
    check(asked[2].prompt.includes(runs), '„Was ist passiert?“ does not say that the meeting runs: ' + asked[2].prompt);

    // A way to another app is asked about first: nothing hangs up by itself.
    let question = '';
    page.once('dialog', dialog => { question = dialog.message(); void dialog.dismiss(); });
    await column.getByRole('button', { name: 'Gespräch öffnen' }).first().click();
    check(question.includes('Besprechung') && await column.count() === 1 && !await page.evaluate(() => window.left), name + ': „Gespräch öffnen“ leaves the meeting without a word: ' + question);

    await column.getByRole('button', { name: 'Nebenansicht schließen' }).click();
    await tiles.waitFor();
    check(!await stage.isVisible() && !await column.count(), name + ': closing does not lead back to the meeting');
    check(!await page.evaluate(() => window.left), name + ': the meeting was left');

    // A refused question says so where she asked: the chat behind the column is out of sight.
    refuse = true;
    await button.click();
    await column.getByRole('alert').filter({ hasText: 'darf Lumen nicht fragen' }).waitFor({ timeout: 5000 });
    await screenshot?.(name + '-abgelehnt');
    await column.getByRole('button', { name: 'Nebenansicht schließen' }).click();
    await column.waitFor({ state: 'detached' });
    check(!await page.locator('.ch-composer [role=alert]').count(), name + ': the refusal stays in the chat after its column is closed');
    refuse = false;

    // „Übernehmen“ shows the input it put the words into.
    await button.click();
    // The refused question stays on the device until it is discarded, over a reload too.
    await column.getByRole('button', { name: 'Verwerfen' }).click();
    await column.getByRole('alert').waitFor({ state: 'detached' });
    await column.getByRole('button', { name: 'Übernehmen' }).first().click();
    const input = page.getByRole('textbox', { name: 'Nachricht', exact: true });
    await input.waitFor({ timeout: 5000 });
    check((await input.inputValue()).includes('Dachlatten') && !await page.evaluate(() => window.left), name + ': taken over out of sight');
    await screenshot?.(name + '-uebernommen');

    // Lumen puts such a source behind what was said: the transcript stands beside the meeting, closed it leaves the chat
    // there with the way back to the answer.
    asked.length = 0;
    await enter();
    await writing(true);
    await button.click();
    await column.getByRole('link', { name: 'Beleg 4 zeigen' }).click();
    const script = page.getByRole('complementary', { name: 'Mitschrift' });
    await script.waitFor({ state: 'attached' });
    await page.waitForTimeout(500);
    await screenshot?.(name + '-beleg');
    check(await script.isVisible() && await script.getByText('Die Dachlatten bestelle ich').isVisible(), name + ': the transcript behind a source is out of sight');
    await script.getByRole('button', { name: 'Nebenansicht schließen' }).click();
    const back = page.getByRole('button', { name: 'Zurück zu Lumen' });
    await page.waitForTimeout(500);
    await screenshot?.(name + '-beleg-zu');
    check(await stage.isVisible() && await back.isVisible(), name + ': after the transcript, the chat beside the meeting with the way back to the answer');
    await back.click();
    await column.getByRole('link', { name: 'Beleg 4 zeigen' }).waitFor();
    check(await column.isVisible() && !await page.evaluate(() => window.left), name + ': the way back to the answer, in the meeting');

    // The search stands in front of the meeting and can be used; with Lumen's column open the chat takes its place.
    await page.keyboard.press('Control+k');
    await page.keyboard.type('preis');
    const found = said => page.getByRole('dialog', { name: 'Suchen' }).locator('.sx-hit').filter({ hasText: said.text }).click({ timeout: 5000 });
    await found(there);
    await page.locator('[data-message="' + there.id + '"]').waitFor({ timeout: 5000 });

    // Also from the meeting alone, where no chat stands beside it yet: a hit of another chat and one of this one.
    for (const [said, where] of [[there, 'anderswo'], [here, 'hier']]) {
      await enter();
      check(await page.locator('.ch-page').getAttribute('data-meeting') === 'on', name + ': the meeting does not stand alone');
      await page.keyboard.press('Control+k');
      await page.keyboard.type('preis');
      await found(said);
      const hit = page.locator('[data-message="' + said.id + '"]');
      await hit.waitFor({ state: 'attached', timeout: 5000 });
      await page.waitForTimeout(500);
      await screenshot?.(name + '-treffer-' + where);
      check(await hit.isVisible() && !await page.evaluate(() => window.left), name + ': the message of a hit is out of sight (' + where + ')');
      check((await page.locator('.mt-head').textContent()).includes('Gartenhaus'), name + ': the meeting lost its name (' + where + ')');
    }
  }

  await page.evaluate(() => sessionStorage.setItem('look', 'atelier'));
  asked.length = 0;
  await page.setViewportSize({ width: 1440, height: 900 });
  await enter();
  await writing(true);
  await button.click();
  await column.getByText('Offen ist noch die Farbe').waitFor();
  await screenshot?.('hell-spalte');

  await page.goto(origin + '/gast#a.b');
  await page.getByRole('textbox', { name: 'Dein Name' }).fill('Jonas');
  await page.getByRole('button', { name: /^(Beitreten|Nur zuhören)$/ }).click();
  await tiles.waitFor();
  await page.getByText('Mitschrift läuft – alle sehen das').waitFor();
  check(!await button.count(), 'A guest has the button');
}
