// „Zurück“ (key or swipe) in a meeting asks what a link asks: declined, the meeting goes on as it was, however often;
// accepted, she has left it. So do reload, a Mitteilung of another meeting and a link in Lumen's column. A meeting that
// is over leaves no step behind, also where a thread or another chat was opened meanwhile: no „Zurück“ does nothing. The
// room is a stand-in: no service, no device.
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
        window.entered = (window.entered ?? 0) + 1; window.room = this; this.handlers = {}; this.canPlaybackAudio = true;
        this.localParticipant = person('u', 'Anna');
        this.remoteParticipants = new Map([['b', person('b', 'Ben')]]);
      }
      on(event, handler) { (this.handlers[event] ??= []).push(handler); return this; }
      async connect() {}
      async disconnect() { await 0; window.left = true; for (const handle of this.handlers.Disconnected ?? []) handle(1); }
    }`;
  const anna = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic' };
  const room = '60000000-0000-4000-8000-000000000001', other = '60000000-0000-4000-8000-000000000002';
  const meeting = '70000000-0000-4000-8000-000000000001', second = '70000000-0000-4000-8000-000000000002';
  const began = '2026-12-17T13:05:00Z', file = '90000000-0000-4000-8000-000000000001';
  const members = [{ id: anna.id, since: 0, read: 0, delivered: 0 }];
  const head = (id, name) => ({ id, kind: 'group', name, icon: 'house', muted: false, pinned: false, members });
  const names = { [anna.id]: 'Anna' };
  let person = anna;
  const posted = [];
  // The second one is in a thread of the first, the third one is not.
  const said = [1, 2, 3].map(seq => ({ id: 'a0000000-0000-4000-8000-00000000000' + seq, seq, sender: anna.id, text: 'Wann?', note: null, about: null, created: began, ...(seq === 2 ? { thread: 1, reply: 1 } : {}) }));
  await page.addInitScript(() => {
    localStorage.setItem('lumen-language', 'de');
    localStorage.setItem('lumen-appearance', 'glass');
    navigator.mediaDevices.getUserMedia = async () => new AudioContext().createMediaStreamDestination().stream;
  });
  await page.route(/livekit-client\.js/, route => route.fulfill({ contentType: 'text/javascript', body: module }));
  await page.route('**/api/**', route => {
    const url = new URL(route.request().url()), path = url.pathname.slice(4), send = json => route.fulfill({ json });
    const thread = Number(url.searchParams.get('thread'));
    if (route.request().method() === 'POST' && /\/messages$/.test(path)) posted.push(path);
    if (path === '/me') return send({ user: person, can_create: true });
    if (path === '/chats') return send({ chats: [head(room, 'Gartenhaus'), head(other, 'Werkstatt')].map(row => ({ ...row, unread: 0, mentioned: false, last: null })), names });
    if (path === '/chats/' + room) return send({ ...head(room, 'Gartenhaus'), admin: false, reactions: [], project: null, names, pins: [], older: false, more: false,
      messages: said.filter(row => !thread || row.seq === thread || row.thread === thread), links: [{ message: said[0].id, how: 'shared', kind: 'note', id: file, title: 'Angebot', read: true }], threads: [{ thread: 1, count: 2, first: said[0] }], changed: [], marks: [],
      runs: [{ task: '80000000-0000-4000-8000-000000000001', key: 'k', message: null, created: began, state: 'completed', question: 'Wo steht das?', result: `Im [Protokoll](/?app=reader&file=${file}).` }] });
    if (path === '/chats/' + other) return send({ ...head(other, 'Werkstatt'), admin: false, messages: [], reactions: [], links: [], project: null, names, pins: [], older: false, more: false, runs: [] });
    if (path === '/chats/people') return send({ people: [] });
    if (path === '/chats/' + room + '/shared') return send({ messages: [{ id: said[2].id, seq: 3, sender: anna.id, created: began, file: { name: 'Plan.pdf', mime: 'application/pdf', size: 2000 }, links: [] }], more: false, names });
    if (path === '/chats/' + room + '/forward') return send({ to: other });
    if (path.includes('/things/')) return send({ kind: 'note', id: file, title: 'Angebot', fields: {}, text: 'Dach', updated: began, next: null });
    if (path === '/search') return send({ groups: [{ hits: [{ seq: 3 }], next: null }] });
    if (path === '/meetings') return send({ on: true, meetings: [[meeting, room], [second, other]].map(([id, chat]) => ({ id, chat, title: '', starts: null, created: began, by: anna.id, host: true, key: 'k', script: false })) });
    if (/^\/meetings\/[^/]+\/join$/.test(path)) return send({ url: 'ws://127.0.0.1:1', token: 't', meeting, ticket: 'k', script: false, host: true });
    if (path === '/meetings/guest') return send({ title: '', by: 'Anna', starts: null, script: false, recording: false });
    if (path === '/meetings/guest/join') return send({ url: 'ws://127.0.0.1:1', token: 't', meeting, ticket: 'k', script: false });
    if (path === '/status') return send({ ready: true });
    if (path === '/health') return send({ worker: true });
    if (path === '/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path.endsWith('/events/stream')) return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/code-library', '/conversations', '/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/acts', '/tasks', '/services', '/services/mcp', '/documents', '/managed-devices', '/desktop-actions', '/devices', '/calendar/local'].includes(path)) return send([]);
    return send({});
  });
  // Every question is kept, and answered with what the step under way says.
  const asked = [];
  let answer = 'dismiss';
  page.on('dialog', dialog => { asked.push(dialog.message()); void dialog[answer](); });
  const settle = () => page.waitForTimeout(400);
  const back = async (steps = 1) => { await page.evaluate(steps => history.go(-steps), steps); await settle(); };
  const tiles = page.locator('.mt-tiles'), over = page.getByText('Du hast die Besprechung verlassen');
  const app = () => new URL(page.url()).searchParams.get('app');
  const show = (name, jump) => page.evaluate(([page, jump]) => window.dispatchEvent(new CustomEvent('lumen-open', { detail: { page, jump } })), [name, jump]);
  const running = async why => check(await tiles.isVisible() && !await page.evaluate(() => window.left) && app() === 'chat', why + ': the meeting is gone');
  async function join() {
    await page.getByRole('button', { name: 'Beitreten', exact: true }).click();
    await page.getByRole('button', { name: 'Nur zuhören' }).or(page.locator('.mt-before').getByRole('button', { name: 'Beitreten' })).click();
    await tiles.waitFor();
    await settle();
  }
  /** Back, declined, three times; then accepted. */
  async function ask(where) {
    for (let at = 1; at <= 3; at++) {
      asked.length = 0; answer = 'dismiss';
      await back();
      check(asked.length === 1 && asked[0].includes('Besprechung'), `${where}, ${at}: asked ${JSON.stringify(asked)}`);
      await running(`${where}, ${at}`);
    }
    await screenshot?.(where + '-bleibt');
    asked.length = 0; answer = 'accept';
    await back();
    await over.waitFor({ timeout: 5000 });
    check(asked.length === 1, `${where}: asked ${JSON.stringify(asked)}`);
    await screenshot?.(where + '-verlassen');
  }

  for (const [width, height, name] of [[1440, 900, 'breit'], [390, 844, 'schmal']]) {
    await page.setViewportSize({ width, height });
    // The chat is what she opened Lumen with, as from a Mitteilung or in the installed app.
    await page.goto(origin + '/?app=chat&chat=' + room);
    await join();
    await ask(name);
    check(app() === 'chat', name + ': accepting went further than the meeting');
  }

  // Coming from another page of Lumen.
  await page.setViewportSize({ width: 1440, height: 900 });
  async function arrive() {
    // Also from a meeting still on: the browser's own question before leaving the page is answered with yes.
    answer = 'accept';
    await page.goto(origin + '/?app=conversations');
    await page.waitForTimeout(700);
    await show('chat', { kind: 'chat', id: room });
    await join();
  }
  await arrive();
  await ask('aus Gespräch');
  // The meeting that is over left no step behind: one „Zurück“ leads where she came from.
  asked.length = 0;
  await back();
  check(app() === 'conversations' && !asked.length, 'A step is left of the meeting she left: ' + app() + ' ' + asked);

  // So it is after „Verlassen“.
  await arrive();
  await page.getByRole('button', { name: 'Besprechung verlassen' }).click();
  await over.waitFor();
  await page.getByRole('button', { name: 'Zum Chat' }).click();
  await settle();
  asked.length = 0;
  await back();
  check(app() === 'conversations' && !asked.length, 'A step is left after „Verlassen“: ' + app() + ' ' + asked);

  // Far back at once (the browser's list of pages).
  await arrive();
  asked.length = 0; answer = 'dismiss';
  await back(2);
  check(asked.length === 1, 'Far back, declined: ' + JSON.stringify(asked));
  await running('Far back');
  asked.length = 0; answer = 'accept';
  await back(2);
  check(asked.length === 1 && app() === 'conversations' && !await tiles.isVisible(), 'Far back, accepted: ' + app() + ' ' + JSON.stringify(asked));

  // Reload and closing ask as well: the browser's own question. An event a page sends itself is nobody leaving (the
  // chat window of Lumen Desktop probes this way whether there is a draft).
  await arrive();
  asked.length = 0; answer = 'dismiss';
  await page.evaluate(() => { location.reload(); });
  await settle();
  check(asked.length === 1, 'A reload ends the meeting without a word: ' + JSON.stringify(asked));
  await running('A declined reload');
  check(await page.evaluate(() => window.dispatchEvent(new Event('beforeunload', { cancelable: true }))), 'The draft probe of the window is taken for leaving');

  // A Mitteilung of the meeting she is in leaves it alone; one of another meeting asks first.
  asked.length = 0; answer = 'dismiss';
  await show('chat', { kind: 'chat', id: room, meeting });
  await settle();
  check(!asked.length, 'Asked for the meeting she is in: ' + asked);
  await running('Its own Mitteilung');
  await show('chat', { kind: 'chat', id: other, meeting: second });
  await settle();
  check(asked.length === 1, 'Another meeting: ' + JSON.stringify(asked));
  check(await tiles.isVisible() && !await page.evaluate(() => window.left), 'Another meeting ended this one');
  // Declined, the chat beside the meeting is the one it was: what she writes there goes to the meeting.
  await page.getByRole('button', { name: 'Chat', exact: true }).click();
  const beside = await page.locator('.ch-page .ch-head').innerText();
  check(beside.includes('Gartenhaus') && !beside.includes('Werkstatt'), 'Declined, another chat stands beside the meeting: ' + beside);

  // A link in Lumen's column asks, too.
  await arrive();
  await page.getByRole('button', { name: 'Chat', exact: true }).click();
  await page.getByRole('button', { name: 'Lumen öffnen' }).click();
  asked.length = 0; answer = 'dismiss';
  await page.getByRole('complementary', { name: 'Lumen' }).getByRole('link', { name: 'Protokoll' }).click();
  await settle();
  check(asked.length === 1 && app() === 'chat' && !await page.evaluate(() => window.left), 'A link in the column: ' + app() + ' ' + JSON.stringify(asked));
  // Followed, the way back leads to the chat, and from there on without a press that does nothing.
  answer = 'accept';
  await page.getByRole('complementary', { name: 'Lumen' }).getByRole('link', { name: 'Protokoll' }).click();
  await page.waitForFunction(() => new URLSearchParams(location.search).get('app') === 'reader');
  await back();
  check(app() === 'chat', 'Back from the link: ' + app());
  await back();
  check(app() === 'conversations', 'A press back that does nothing: ' + app());

  // A thread she was reading when she joined: leaving it leaves the thread, not the meeting.
  answer = 'accept';
  await page.goto(origin + '/?app=chat&chat=' + room);
  await page.locator('.ch-stream .ch-thread').click();
  await join();
  await page.getByRole('button', { name: 'Chat', exact: true }).click();
  asked.length = 0; answer = 'dismiss';
  await page.getByRole('button', { name: 'Zurück zum Chat' }).click();
  await settle();
  check(!asked.length, 'Leaving the thread asked about the meeting: ' + asked);
  await running('Leaving the thread');
  check(!await page.getByRole('button', { name: 'Zurück zum Chat' }).isVisible(), 'The thread is still open');
  await back();
  check(asked.length === 1, '„Zurück“ after the thread: ' + JSON.stringify(asked));
  await running('„Zurück“ after the thread');
  // So it is after a Mitteilung of a chat opened while she is in.
  await show('chat', { kind: 'chat', id: other });
  await settle();
  await show('chat', { kind: 'chat', id: room });
  await page.locator('.ch-stream .ch-thread').click();
  asked.length = 0;
  await page.getByRole('button', { name: 'Zurück zum Chat' }).click();
  await settle();
  check(!asked.length, 'Leaving a thread after a Mitteilung asked about the meeting: ' + asked);
  await running('A thread after a Mitteilung');

  // After a meeting no „Zurück“ shows nothing new, whatever was opened meanwhile. What she sees: the other app, else the
  // head of the chat (a thread's says „Faden“).
  const view = async () => app() !== 'chat' ? app() : (await page.locator('.ch-head h2').textContent({ timeout: 2000 }).catch(() => 'nothing')) + (await page.locator('.ch-read').isVisible() ? '+Blatt' : '');
  // On a phone „Zurück“ leads from a chat to the chat list first, and only then out.
  async function walk(where, ...expected) {
    if (page.viewportSize().width <= 760 && expected.at(-1) === 'conversations') expected.splice(-1, 0, 'nothing');
    asked.length = 0;
    const seen = [await view()];
    while (seen.length < expected.length) { await back(); seen.push(await view()); }
    check(JSON.stringify(seen) === JSON.stringify(expected) && !asked.length, `${where}: ${JSON.stringify(seen)} instead of ${JSON.stringify(expected)} ${asked}`);
  }
  const chatBeside = async () => { if (await page.locator('.ch-page').getAttribute('data-meeting') !== 'talk') await page.getByRole('button', { name: 'Chat', exact: true }).click(); };
  const openThread = async () => { await chatBeside(); await page.locator('.ch-stream .ch-thread').click(); await settle(); };
  const leaveThread = async () => { await chatBeside(); await page.getByRole('button', { name: 'Zurück zum Chat' }).click(); await settle(); };
  const goTo = async (id, more) => { await show('chat', { kind: 'chat', id, ...more }); await settle(); };
  // The other side ends it (or she does): the meeting is over where she stands.
  async function end() {
    await page.evaluate(() => window.room.disconnect());
    await page.getByRole('button', { name: 'Zum Chat' }).click();
    await settle();
  }
  const read = async () => { await show('reader', { kind: 'reader', id: file }); await page.waitForFunction(() => new URLSearchParams(location.search).get('app') === 'reader'); await settle(); };
  async function from(thread) {
    answer = 'accept';
    await page.goto(origin + '/?app=conversations');
    await page.waitForTimeout(700);
    await goTo(room);
    if (thread) { await page.locator('.ch-stream .ch-thread').click(); await settle(); }
    await join();
  }
  async function reload(before, meanwhile) {
    await from(before);
    if (meanwhile) await openThread();
    let loads = 0;
    const loaded = () => loads++;
    page.on('load', loaded);
    await page.reload();
    await page.locator('.ch-page').waitFor();
    await page.waitForTimeout(700);
    page.off('load', loaded);
    check(loads === 1, 'Loaded ' + loads + ' times');
    // The list or a chat, whatever the page shows after it: one „Zurück“ leads where she came from.
    await walk('reload', await view(), 'conversations');
  }
  const failures = [];
  const trial = async (name, run) => { try { await run(); } catch (e) { failures.push(name + ': ' + e.message.split('\n')[0]); console.log('  ', failures.at(-1)); } };
  page.setDefaultTimeout(5000);
  for (const [width, height, size] of [[1440, 900, 'breit'], [390, 844, 'schmal']]) {
    await page.setViewportSize({ width, height });
    await trial(size + ', thread opened', async () => {
      await from(); await openThread(); await end();
      await screenshot?.(size + '-nach-besprechung-faden');
      await walk('thread opened', 'Faden', 'Gartenhaus', 'conversations');
    });
    await trial(size + ', other chat', async () => {
      await from(); await goTo(other); await end();
      await walk('other chat', 'Werkstatt', 'Gartenhaus', 'conversations');
    });
    await trial(size + ', new messages in another chat', async () => {
      await from(); await goTo(other, { task: 'new' });
      await screenshot?.(size + '-neu-in-besprechung');
      check(await page.locator('.ch-head h2', { hasText: 'Werkstatt' }).isVisible(), 'The notified chat is hidden');
      check(!await page.evaluate(() => window.left), 'Opening the chat ended the meeting');
      await end();
    });
    await trial(size + ', thread before, left', async () => {
      await from(true); await leaveThread(); await end();
      await walk('thread before, left', 'Gartenhaus', 'conversations');
    });
    await trial(size + ', reload in a thread', () => reload(false, true));
  }
  // The same at any width.
  await page.setViewportSize({ width: 1440, height: 900 });
  await trial('thread before, kept', async () => {
    await from(true); await end();
    await walk('thread before, kept', 'Faden', 'Gartenhaus', 'conversations');
  });
  await trial('thread before, another one, other chat', async () => {
    await from(true); await leaveThread(); await openThread(); await goTo(other); await end();
    await walk('thread before and other chat', 'Werkstatt', 'Gartenhaus', 'conversations');
  });
  await trial('thread before, left and opened again', async () => {
    await from(true); await leaveThread(); await openThread(); await end();
    await walk('thread opened again', 'Faden', 'Gartenhaus', 'conversations');
  });
  await trial('search leads out of a thread', async () => {
    await from(); await openThread();
    await page.getByRole('button', { name: 'In diesem Chat suchen' }).click();
    await page.getByRole('textbox', { name: 'In diesem Chat suchen' }).fill('Wann');
    await page.waitForFunction(() => document.querySelector('.ch-head h2')?.textContent === 'Gartenhaus');
    await settle();
    await end();
    await walk('search out of a thread', 'Gartenhaus', 'conversations');
  });
  await trial('from a thread to another app', async () => {
    await from(); await openThread(); await read();
    await walk('thread, then reader', 'reader', 'Gartenhaus', 'conversations');
  });
  await trial('other chat, then another app', async () => {
    await from(); await goTo(other); await end(); await read();
    await walk('other chat, then reader', 'reader', 'Werkstatt', 'Gartenhaus', 'conversations');
  });
  await trial('no meeting: from a thread to another app', async () => {
    await page.goto(origin + '/?app=conversations');
    await page.waitForTimeout(700);
    await goTo(room);
    await page.locator('.ch-stream .ch-thread').click();
    await settle();
    await read();
    await walk('no meeting', 'reader', 'Gartenhaus', 'conversations');
  });
  await trial('thread before, then another app', async () => {
    await from(true); await read();
    await walk('thread before, then reader', 'reader', 'Gartenhaus', 'conversations');
  });
  // A step that shows nothing lies below a page with something unsent: asked once, and „no“ keeps her where she was.
  await trial('passed over, declined', async () => {
    await page.goto(origin + '/?app=conversations');
    await page.waitForTimeout(700);
    await goTo(room);
    await page.locator('.ch-stream .ch-thread').click();
    await settle();
    await show('conversations'); await settle();
    await page.reload(); await page.waitForTimeout(700);
    const prompt = page.getByPlaceholder('Suchen oder Lumen fragen …');
    await prompt.fill('Noch nicht gesendet');
    for (let at = 1; at <= 2; at++) {
      asked.length = 0; answer = 'dismiss';
      await back();
      check(asked.length === 1 && app() === 'conversations' && await prompt.inputValue() === 'Noch nicht gesendet', `Declined ${at}: ${app()} ${JSON.stringify(asked)}`);
    }
    asked.length = 0; answer = 'accept';
    await back();
    check(asked.length === 1 && await view() === 'Gartenhaus', `Accepted: ${await view()} ${JSON.stringify(asked)}`);
  });
  await trial('reload', () => reload(false, false));
  await trial('reload, thread before', () => reload(true, false));
  await trial('„Vorwärts“', async () => {
    await from(); await goTo(other); await end();
    await walk('forward, first back', 'Werkstatt', 'Gartenhaus');
    await page.evaluate(() => history.forward()); await settle();
    check(await view() === 'Werkstatt', '„Vorwärts“ after a meeting: ' + await view());
    await walk('back again', 'Werkstatt', 'Gartenhaus', 'conversations');
  });
  await trial('a second meeting', async () => {
    await from(); await goTo(other); await end();
    await join();
    asked.length = 0; answer = 'dismiss';
    await back();
    check(asked.length === 1 && await tiles.isVisible(), 'The second meeting is not asked about: ' + JSON.stringify(asked) + ' ' + await view());
    answer = 'accept';
    await end();
    await walk('second meeting', 'Werkstatt', 'Gartenhaus', 'conversations');
  });
  // Leaving a thread any other way than by „Zurück“ takes its step along.
  const listed = async name => { await page.locator('.ch-rows button', { hasText: name }).click(); await settle(); };
  const plain = async () => { await page.goto(origin + '/?app=conversations'); await page.waitForTimeout(700); await goTo(room); };
  const inThread = async () => { await page.locator('.ch-stream .ch-thread').click(); await settle(); };
  await trial('thread after the meeting, then the list', async () => {
    await from(); await openThread(); await end(); await listed('Werkstatt');
    await walk('thread, then the list', 'Werkstatt', 'conversations');
  });
  await trial('thread before the meeting, then the list', async () => {
    await from(true); await end(); await listed('Werkstatt');
    await walk('thread before, then the list', 'Werkstatt', 'conversations');
  });
  await trial('the same chat from the list', async () => {
    await plain(); await inThread(); await listed('Gartenhaus');
    await walk('the same chat', 'Gartenhaus', 'conversations');
  });
  // A Mitteilung of the chat she is on is no step of its own.
  const message = at => ({ task: said[at].id });
  await trial('Mitteilung into the open thread', async () => {
    await plain(); await inThread(); await goTo(room, message(1));
    await walk('into the thread', 'Faden', 'Gartenhaus', 'conversations');
  });
  await trial('Mitteilung out of the open thread', async () => {
    await plain(); await inThread(); await goTo(room, message(2));
    await walk('out of the thread', 'Gartenhaus', 'conversations');
  });
  await trial('a chat chosen in the list, then its Mitteilung', async () => {
    await page.goto(origin + '/?app=conversations'); await page.waitForTimeout(700);
    await show('chat'); await settle();
    await listed('Gartenhaus'); await goTo(room, message(0));
    await walk('chosen, then told', 'Gartenhaus', 'conversations');
  });
  await trial('Mitteilung of the chat, in a meeting', async () => {
    await from(); await goTo(room, message(0));
    asked.length = 0; answer = 'dismiss';
    await back();
    check(asked.length === 1, 'No question after the Mitteilung: ' + JSON.stringify(asked));
    await running('After the Mitteilung');
    answer = 'accept';
    await end();
    await walk('told in a meeting', 'Gartenhaus', 'conversations');
  });
  await trial('Mitteilung into the thread, in a meeting', async () => {
    await from(); await openThread(); await goTo(room, message(1)); await end();
    await walk('told in a thread', 'Faden', 'Gartenhaus', 'conversations');
  });
  // On the screen the meeting ends with, „Zurück“ leads off it; the page's own steps do not.
  const hungUp = async () => { await page.evaluate(() => window.room.disconnect()); await over.waitFor(); await settle(); };
  await trial('„Zurück“ on the end screen', async () => {
    await from(); await openThread(); await hungUp();
    await back();
    check(!await over.isVisible(), 'The end screen is still there');
    await walk('off the end screen', 'Gartenhaus', 'conversations');
  });
  // So it is on the entrance, also the one „Wieder beitreten“ leads to.
  await trial('„Zurück“ on the entrance over a thread', async () => {
    await from(true); await hungUp();
    await page.getByRole('button', { name: 'Wieder beitreten' }).click();
    const entrance = page.locator('.mt-before');
    await entrance.waitFor(); await settle();
    await back();
    check(!await entrance.isVisible(), 'The entrance is still there');
    await walk('off the entrance', 'Gartenhaus', 'conversations');
  });
  await trial('the end screen stays: a thread left during the meeting', async () => {
    await from(true); await leaveThread(); await hungUp();
    check(await over.isVisible(), 'The end screen closed by itself');
  });
  await trial('the end screen stays: the meeting left by „Zurück“', async () => {
    await from(true); await leaveThread();
    answer = 'accept';
    await back();
    await over.waitFor(); await settle();
    check(await over.isVisible(), 'The end screen closed by itself');
  });
  // On the phone what is read is a sheet with a step of its own.
  await page.setViewportSize({ width: 390, height: 844 });
  const openCard = async () => { await page.locator('.ch-stream .lk-card').click(); await page.locator('.ch-read').waitFor(); await settle(); };
  await trial('sheet, then another app', async () => {
    await plain(); await openCard(); await read();
    await walk('sheet, then reader', 'reader', 'Gartenhaus', 'conversations');
  });
  await trial('sheet, reload', async () => {
    await plain(); await openCard();
    await page.reload(); await page.locator('.ch-page').waitFor(); await page.waitForTimeout(700);
    await walk('sheet, reload', await view(), 'conversations');
  });
  await trial('sheet in a meeting, other chat', async () => {
    await from(); await chatBeside(); await openCard(); await goTo(other); await end();
    await walk('sheet, other chat', 'Werkstatt', 'Gartenhaus', 'conversations');
  });
  await trial('sheet, then a Mitteilung of the chat', async () => {
    await plain(); await openCard(); await goTo(room, message(0));
    await walk('sheet, told', 'Gartenhaus+Blatt', 'Gartenhaus', 'conversations');
  });
  await trial('sheet, then a Mitteilung into a thread', async () => {
    await plain(); await openCard(); await goTo(room, message(1));
    await walk('sheet, told of a thread', 'Faden+Blatt', 'Gartenhaus', 'conversations');
  });
  await trial('sheet in a thread, then a Mitteilung of the chat', async () => {
    await plain(); await inThread(); await openCard(); await goTo(room, message(2));
    await walk('sheet in a thread, told', 'Gartenhaus', 'conversations');
  });
  // „Geteiltes“ waits behind the chat after a jump; a meeting beside it neither opens it by itself nor by „Zurück“ from
  // a thread above the meeting's step.
  const listInfo = page.locator('.ch-side .lk-in'), side = page.locator('.ch-side');
  const wayBack = page.getByRole('button', { name: 'Zurück zu „Geteiltes“', exact: true });
  const jumpFromList = async () => {
    await page.locator('.ch-page .ch-who').click();
    await listInfo.getByText('Geteiltes').click();
    await listInfo.getByRole('button', { name: /Plan\.pdf/ }).click();
    await side.waitFor({ state: 'detached' });
    await settle();
  };
  const intoList = async what => {
    asked.length = 0;
    await back();
    await listInfo.waitFor({ timeout: 4000 });
    await settle();
    check(await side.count() === 1 && !asked.length, what + ': not back in the list ' + asked);
    await back();
    check(await page.locator('.ch-page[data-open=false]').count() === 1, what + ': the chat list is not next: ' + await view());
  };
  await trial('the meeting ends while „Geteiltes“ waits', async () => {
    await from(); await chatBeside(); await jumpFromList(); await end();
    check(!await side.count() && await wayBack.count() === 1, 'The list opened by itself');
    await intoList('after the meeting');
  });
  await trial('a meeting begins while „Geteiltes“ waits, then a thread', async () => {
    await plain(); await jumpFromList(); await join(); await openThread();
    asked.length = 0;
    await back();
    check(!await side.count() && !asked.length && await wayBack.count() === 1, 'Out of the thread the list opened over the chat ' + asked);
    check(!await page.evaluate(() => window.left), 'Out of the thread she left the meeting');
    answer = 'accept';
    await end();
    check(!await side.count(), 'The list opened by itself');
    await intoList('after a meeting begun later');
  });
  await trial('forwarded out of a thread', async () => {
    await plain(); await inThread();
    await page.locator('.ch-message .ch-more').first().click();
    await page.getByRole('button', { name: 'Weiterleiten', exact: true }).click();
    await page.locator('dialog.ch-dialog').getByRole('button', { name: 'Werkstatt' }).click();
    await settle();
    await walk('forwarded', 'Werkstatt', 'conversations');
  });
  check(!failures.length, failures.join(' || '));

  await page.setViewportSize({ width: 1440, height: 900 });
  // The chat window of Lumen Desktop: what she shares in a meeting stands in the input beside it, and every share that
  // waits for a change of a message arrives. Nothing is sent.
  person = { ...anna, desktop_app: 'chat', device_kind: 'desktop', capabilities: ['chat'] };
  await page.addInitScript(() => { if (location.search.includes('presentation=desktop')) { window.__lumenDesktopTheme = 'atelier'; window.lumenKept = { get: async () => '', set: async () => true }; } });
  const field = page.getByRole('textbox', { name: 'Nachricht', exact: true });
  const chooser = page.locator('dialog.ch-dialog').filter({ has: page.getByRole('heading', { name: 'In Chat teilen' }) });
  const shares = async (words, chat) => {
    await page.evaluate(words => window.__lumenShare(words, false), words);
    await chooser.locator('.ch-people').getByRole('button').filter({ hasText: chat }).click();
    await chooser.waitFor({ state: 'detached' });
    await settle();
  };
  const window_ = async () => {
    answer = 'accept';
    await page.goto(origin + '/?app=chat&presentation=desktop&chat=' + room);
    await page.waitForFunction(() => !!window.__lumenShare);
    await field.fill('');
  };
  await window_();
  await join();
  await shares('Geteilt in der Besprechung', 'Gartenhaus');
  check(await field.isVisible() && await field.inputValue() === 'Geteilt in der Besprechung', 'Shared in a meeting, there is nothing to see');
  await field.fill('');
  const change = async () => {
    await page.getByRole('button', { name: /^Aktionen: Wann/ }).first().click();
    await page.getByRole('button', { name: 'Ändern', exact: true }).click();
  };
  const unchange = async () => {
    const cancel = page.getByRole('button', { name: 'Ändern abbrechen' });
    if (await cancel.isVisible()) await cancel.click();
    await settle();
  };
  await window_();
  await change();
  await shares('Erstes', 'Gartenhaus');
  await shares('Zweites', 'Gartenhaus');
  await unchange();
  check(await field.inputValue() === 'Erstes\nZweites', 'Two shares that waited: ' + JSON.stringify(await field.inputValue()));
  await window_();
  await change();
  await shares('Für den Garten', 'Gartenhaus');
  await shares('Für die Werkstatt', 'Werkstatt');
  check(await field.inputValue() === 'Für die Werkstatt', 'The other chat: ' + JSON.stringify(await field.inputValue()));
  await field.fill('');
  await show('chat', { kind: 'chat', id: room });
  await settle();
  await unchange();
  check(await field.inputValue() === 'Für den Garten', 'The share that waited in the first chat: ' + JSON.stringify(await field.inputValue()));
  check(!posted.length, 'Something was sent without her: ' + posted);
  person = anna;

  // What arrives while the history is hidden under a meeting is not passed over: opened beside it or after leaving, the
  // page takes her only so far that the first one she has not seen stays in view.
  const ben = '40000000-0000-4000-8000-000000000002';
  const long = upTo => { for (let seq = said.length + 1; seq <= upTo; seq++) said.push({ ...said[0], id: 'a0000000-0000-4000-8000-' + String(seq).padStart(12, '0'), seq, sender: ben, text: 'Neu ' + seq }); };
  names[ben] = 'Ben';
  answer = 'accept';
  const reads = [];
  page.on('request', request => { if (request.url().endsWith('/chats/' + room + '/read')) reads.push(request.postDataJSON().seq); });
  for (const [width, height, leave] of [[1440, 900, false], [1440, 900, true], [390, 844, false], [390, 844, true]]) {
    const where = (leave ? 'verlassen ' : 'daneben ') + width;
    said.length = 3; long(40); members[0].read = 40;
    await page.setViewportSize({ width, height });
    await page.goto(origin + '/?app=chat&chat=' + room);
    await page.locator('[data-message$="000000000040"]').waitFor();
    await settle();
    await join();
    long(80);
    await page.evaluate(() => window.dispatchEvent(new Event('online')));
    await page.locator('[data-message$="000000000080"]').waitFor({ state: 'attached' });
    await settle();
    reads.length = 0;
    if (leave) {
      await page.getByRole('button', { name: 'Besprechung verlassen' }).click();
      await over.waitFor();
      await page.getByRole('button', { name: 'Zum Chat' }).click();
    } else await page.getByRole('button', { name: 'Chat', exact: true }).click();
    await settle();
    const at = await page.locator('.ch-stream').evaluate(box => {
      const row = box.querySelector('[data-message$="000000000041"]').getBoundingClientRect(), view = box.getBoundingClientRect();
      return { top: Math.round(row.top - view.top), below: Math.round(view.bottom - row.bottom) };
    });
    check(at.top >= -5 && at.below >= 0, where + ': the first new one is not in view ' + JSON.stringify(at));
    await page.getByRole('button', { name: 'Zu den neuesten', exact: true }).waitFor({ timeout: 3000 });
    check(!reads.includes(80), where + ': read without having been seen ' + reads);
    await screenshot?.(where.replace(' ', '-') + '-neues');
  }

  // A guest.
  await page.setViewportSize({ width: 390, height: 844 });
  answer = 'accept';
  await page.goto(origin + '/gast#a.b');
  await page.getByRole('textbox', { name: 'Dein Name' }).fill('Jonas');
  await page.getByRole('button', { name: /^(Beitreten|Nur zuhören)$/ }).click();
  await tiles.waitFor();
  await settle();
  for (let at = 1; at <= 3; at++) {
    asked.length = 0; answer = 'dismiss';
    await back();
    check(asked.length === 1 && await tiles.isVisible() && new URL(page.url()).pathname === '/gast', `Guest, ${at}: ${asked} ${page.url()}`);
  }
  answer = 'accept';
  await back();
  await over.waitFor({ timeout: 5000 });
  check(new URL(page.url()).pathname === '/gast', 'The guest was taken off the page: ' + page.url());
}
