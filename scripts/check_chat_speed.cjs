// How fast Chat feels, from the input in the page to the painted answer: cold start until the chat list; opening,
// switching and coming back to a chat; own bubble, tick and the other side, also for changed words; search; a file
// shared from Lumen; a file from the device; "@Lumen". Besides the times it says which requests and long tasks filled
// the typical and the slowest round. Writes real messages: run it with throwaway or test accounts only.
//
//   node scripts/check_chat_speed.cjs <url | old=url,new=url> [rounds=100] < accounts.json
//
// Several named servers are measured turn by turn, the order swapping each round, so that a loaded machine hits all.
// accounts.json: {"sender": {"name": …, "cookie": …, "csrf": …}, "reader": {"id": …, "name": …, "cookie": …, "csrf": …}}
//   (cookie = the value of lumen_session), and what some measurements need besides, else they are left out:
//   "words": {"common": "…", "rare": ["…", …], "chat": "title"}  search: a word of many messages, rare ones (best one
//       per round), and the chat that has both, for the search of one chat
//   "fileMB": 100          a new file of that size from the device in every round (it stays in the sender's Drive)
//   "lumen": true          "@Lumen": every round is a model run of the sender (by default a server takes 100 an hour)
//   "arrivals": "url"      of a stand-in model: {words asked with: epoch ms}, for Lumen's own share before the model
// The chats to open are the sender's, known by their last words; the file shared from Lumen is the first one offered.
// Needs playwright-core and Chromium: LUMEN_PLAYWRIGHT names the module if it is not installed here, LUMEN_CHROMIUM
// the browser. LUMEN_ONLY=send,search measures only these (cold open switch return send change search share device
// lumen); LUMEN_PAUSE the pause between messages in ms (min,max); LUMEN_NET=latency_ms,down_mbit,up_mbit slows every
// page (0 leaves that one as it is); its latency holds back the answer of each request only, not the way to the server
// nor the open event stream, so it is no true line for the other side. LUMEN_SHOTS=folder saves a picture of what was
// measured and of what failed.
// With 0 rounds both pages just stay open for LUMEN_IDLE seconds, to measure what an idle chat costs the server.
// LUMEN_GATE=1 is the short run before a delivery (20 rounds unless said otherwise): one line per goal with "met",
// "MISSED" or "not measured" instead of the times, exit 1 where one is missed or a round failed (docs/apps.md). A file
// from the device has no goal beyond what the line itself takes: with the upload slowed (LUMEN_NET) its time stands
// beside that, without a verdict.
const {chromium} = require(process.env.LUMEN_PLAYWRIGHT || 'playwright-core');
const fs = require('node:fs'), os = require('node:os'), path = require('node:path'), crypto = require('node:crypto');

// In every page: `arm` before an input, `from` is that input event itself, `wait[key]` the first painted frame in which
// a match exists. All times are epoch milliseconds, so that two pages of this machine compare.
const inPage = () => {
  const now = () => performance.timeOrigin + performance.now();
  const speed = window.speed = {from: 0, long: [], wait: {}};
  performance.setResourceTimingBufferSize(5000);
  new PerformanceObserver(list => speed.long.push(...list.getEntries())).observe({type: 'longtask', buffered: true});
  for (const type of ['keydown', 'click', 'input']) addEventListener(type, event => {
    if (!speed.from && (type !== 'keydown' || event.key === 'Enter')) speed.from = performance.timeOrigin + event.timeStamp;
  }, true);
  // `after`: the match may stand already (the answer to what was typed before); it counts once the input is there.
  speed.arm = (key, selector, pattern = '', limit = 30000, after = false) => {
    speed.wait[key] = new Promise(resolve => {
      const words = new RegExp(pattern), there = () => [...document.querySelectorAll(selector)].some(element => words.test(element.textContent));
      // -1: there before the input, which would be no measurement. 0: did not come.
      if (!after && there()) return resolve(-1);
      const observer = new MutationObserver(() => {
        if (after && !speed.from || !there()) return;
        observer.disconnect();
        clearTimeout(timer);
        requestAnimationFrame(() => setTimeout(() => resolve(now())));
      });
      const timer = setTimeout(() => { observer.disconnect(); resolve(0); }, limit);
      observer.observe(document, {subtree: true, childList: true, attributes: true, characterData: true});
    });
  };
  // What filled the time: the requests begun in it, per path (how often, first begin, last end), and the long tasks.
  speed.where = (from, to) => {
    const requests = {};
    for (const entry of performance.getEntriesByType('resource')) {
      const begin = Math.round(performance.timeOrigin + entry.startTime - from), end = begin + Math.round(entry.duration);
      if (begin < -5 || begin > to - from) continue;
      const name = new URL(entry.name).pathname.replace(/[0-9a-f]{8}-[0-9a-f-]{27}/g, ':id');
      const row = requests[name] ||= [0, begin, end];
      row[0]++;
      row[2] = Math.max(row[2], end);
    }
    const overlap = task => Math.max(0, Math.min(to, performance.timeOrigin + task.startTime + task.duration) - Math.max(from, performance.timeOrigin + task.startTime));
    return {requests, longTasks: Math.round(speed.long.reduce((sum, task) => sum + overlap(task), 0))};
  };
};

// The goals of Chat in ms, each for 95 of 100 tries; `line` is one way to the server and back.
const goals = line => ({
  coldFirstVisit: 1000, coldAgain: 1000, openChat: 100, switchChat: 50, returnToChat: 100,
  ownBubble: 50, ownTick: line + 50, otherSide: line + 150, changeOwn: 50, changeOtherSide: line + 150,
  searchAllCommon: 100, searchAllRare: 100, searchAllNone: 100, searchChatCommon: 100, searchChatRare: 100, searchChatNone: 100,
  shareCard: 100, shareOtherSide: line + 150, fileBubble: 50, lumenWorking: 200, lumenUntilModel: 500,
});

const literal = text => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
const ticks = '.ch-ticks.sent, .ch-ticks.delivered, .ch-ticks.read';
const message = '.ch-stream .ch-message';

// The browser fixture reuses the same input and paint clock without accounts or a server.
module.exports = {inPage};
if (require.main === module) (async () => {
  const gate = !!process.env.LUMEN_GATE;
  const [where, count = gate ? '20' : '100'] = process.argv.slice(2);
  if (!where) throw new Error('usage: check_chat_speed.cjs <url | name=url,name=url> [rounds] < accounts.json');
  const targets = where.split(',').map(entry => /^\w+=/.test(entry) ? {name: entry.split('=')[0], url: entry.slice(entry.indexOf('=') + 1)} : {name: entry, url: entry});
  const rounds = Number(count), {sender, reader, words, fileMB, lumen, arrivals} = JSON.parse(fs.readFileSync(0, 'utf8'));
  const [low, high] = (process.env.LUMEN_PAUSE || '600,1600').split(',').map(Number);
  const [latency, down, up] = (process.env.LUMEN_NET || '0,0,0').split(',').map(Number);
  const only = process.env.LUMEN_ONLY?.split(',');
  const browser = await chromium.launch({executablePath: process.env.LUMEN_CHROMIUM || undefined, args: ['--mute-audio']});
  const times = Object.fromEntries(targets.map(target => [target.name, {}]));
  const requests = {};
  let counting = false, timeouts = 0;
  const pause = () => new Promise(done => setTimeout(done, low + Math.random() * (high - low)));
  const settle = page => page.waitForTimeout(400 + Math.random() * 400);
  const token = () => `tempo-${crypto.randomBytes(4).toString('hex')}#`;

  async function context(target, who) {
    const made = await browser.newContext({locale: 'de-CH', viewport: {width: 1440, height: 900}});
    await made.addCookies([{name: 'lumen_session', value: who.cookie, url: target.url}]);
    await made.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
    await made.addInitScript(inPage);
    return made;
  }
  async function newPage(made, label) {
    const page = await made.newPage();
    // Why a part of the page was missing, for a round that fails.
    page.on('requestfailed', request => {
      const why = request.failure()?.errorText;
      if (why && why !== 'net::ERR_ABORTED') console.error(`request failed: ${new URL(request.url()).pathname} ${why}`);
    });
    page.on('request', request => {
      const route = new URL(request.url()).pathname;
      if (!counting || !label || !route.startsWith('/api/') || route.endsWith('/events/stream')) return;
      const key = `${label} ${request.method()} ${route.replace(/[0-9a-f]{8}-[0-9a-f-]{27}/g, ':id')}`;
      requests[key] = (requests[key] || 0) + 1;
    });
    if (latency || down || up) {
      const session = await made.newCDPSession(page);
      await session.send('Network.enable');
      await session.send('Network.emulateNetworkConditions', {offline: false, latency, downloadThroughput: down ? down * 125000 : -1, uploadThroughput: up ? up * 125000 : -1});
    }
    return page;
  }
  const row = (page, title) => page.locator('.ch-rows button', {has: page.locator('b', {hasText: new RegExp(`^${literal(title)}$`)})}).first();
  /** A page of `who` in the Chat app, with the chat of that title open. */
  async function chatPage(target, who, title, label) {
    const page = await newPage(await context(target, who), label);
    await page.goto(target.url + '/?app=chat', {waitUntil: 'commit'});
    await page.locator('.ch-rows button').first().waitFor({timeout: 30000});
    if (title) {
      await row(page, title).click();
      await page.locator('.ch-composer textarea').waitFor();
    }
    return page;
  }
  const arm = (page, list) => page.evaluate(list => {
    window.speed.from = 0;
    performance.clearResourceTimings();
    for (const entry of list) window.speed.arm(...entry);
  }, list);
  const painted = async (page, key) => {
    const at = await page.evaluate(key => window.speed.wait[key], key);
    if (!(at > 0)) throw new Error(`${key} ${at < 0 ? 'was there before the input' : 'did not appear'}`);
    return at;
  };
  const inputAt = page => page.evaluate(() => window.speed.from);
  const shots = process.env.LUMEN_SHOTS;
  const shoot = (page, name) => shots && page.screenshot({path: path.join(shots, `${name}.png`)}).catch(() => {});
  const shootAll = async name => {
    for (const [at, page] of browser.contexts().flatMap(open => open.pages()).entries()) await shoot(page, `${name}-${at}`);
  };
  /** One value of a metric; `target` is null in a warm-up round. `page` says what filled the time. */
  async function add(target, metric, from, to, page) {
    if (!target) return;
    const values = times[target.name][metric] ||= [];
    values.push({ms: to - from, ...page && await page.evaluate(([from, to]) => window.speed.where(from, to), [from, to])});
    if (page && values.length === 1) await shoot(page, `${target.name}-${metric}`);
  }

  // The direct chat of the two, the sender's chats and who she is.
  const setup = await context(targets[0], sender);
  const api = targets[0].url + '/api';
  const made = await setup.request.post(api + '/chats', {data: {person: reader.id}, headers: {Origin: targets[0].url, 'X-Lumen-CSRF': sender.csrf}});
  if (!made.ok()) throw new Error('could not open the chat: ' + made.status());
  const me = (await (await setup.request.get(api + '/me')).json()).user.id;
  const list = await (await setup.request.get(api + '/chats')).json();
  await setup.close();
  const lines = {};
  for (const target of targets) {
    const made = await context(target, sender), page = await newPage(made);
    await page.goto(target.url + '/api/status');
    lines[target.name] = await page.evaluate(async () => {
      const times = [];
      for (let n = 0; n < 9; n++) {
        const from = performance.now();
        await (await fetch('/api/status', {cache: 'no-store'})).text();
        times.push(performance.now() - from);
      }
      return Math.round(times.sort((a, b) => a - b)[4]);
    });
    await made.close();
  }
  const chats = list.chats.map(chat => ({
    title: chat.kind === 'group' ? chat.name : list.names[chat.members.find(member => member.id !== me)?.id],
    text: (chat.last?.text ?? '').split('\n')[0].slice(0, 60),
  })).filter((chat, at, all) => chat.title && chat.text && all.findIndex(other => other.text === chat.text) === at);

  if (!rounds) {
    const pages = [await chatPage(targets[0], sender, reader.name), await chatPage(targets[0], reader, sender.name)];
    await pages[0].waitForTimeout(Number(process.env.LUMEN_IDLE || 60) * 1000);
    await browser.close();
    return;
  }

  // Each measurement: what stands before its rounds (per server), one round, and how many rounds nobody counts.
  const flows = {
    cold: {
      async round(_, target, counted) {
        const fresh = await context(target, sender);
        try {
          await fresh.addInitScript(() => window.speed.arm('list', '.ch-rows button'));
          // The first time on this device, then again with what the device kept (files, copy of the chats).
          for (const metric of ['coldFirstVisit', 'coldAgain']) {
            const page = await newPage(fresh);
            await page.goto(target.url + '/?app=chat', {waitUntil: 'commit'});
            const at = await painted(page, 'list');
            await add(counted, metric, await page.evaluate(() => performance.timeOrigin), at, page);
            // Lumen puts its files and the copy of the chats on the device once the page has settled.
            if (metric === 'coldFirstVisit') await page.waitForTimeout(5000);
            await page.close();
          }
        } finally {
          await fresh.close();
        }
      },
    },
    open: {
      needs: chats.length > 1,
      // A chat this visit has not shown yet: a new page each round, on a device that has its copy.
      async open(target) {
        const kept = await context(target, sender);
        const page = await newPage(kept);
        await page.goto(target.url + '/?app=chat', {waitUntil: 'commit'});
        await page.waitForTimeout(8000);
        await page.close();
        return {kept};
      },
      async round({kept}, target, counted, n) {
        const page = await newPage(kept), chat = chats[(n + chats.length) % chats.length];
        try {
          await page.goto(target.url + '/?app=chat', {waitUntil: 'commit'});
          await row(page, chat.title).waitFor();
          await settle(page);
          await arm(page, [['open', message, literal(chat.text)]]);
          await row(page, chat.title).click();
          await add(counted, 'openChat', await inputAt(page), await painted(page, 'open'), page);
        } finally {
          await page.close();
        }
      },
    },
    switch: {
      needs: chats.length > 1,
      async open(target) {
        const page = await chatPage(target, sender, chats[0].title);
        for (const chat of [chats[1], chats[0]]) {
          await row(page, chat.title).click();
          await page.locator(message, {hasText: chat.text}).first().waitFor();
        }
        return {page};
      },
      async round({page}, target, counted, n) {
        const chat = chats[(n + 3) % 2 ? 0 : 1];
        await arm(page, [['switch', message, literal(chat.text)]]);
        await row(page, chat.title).click();
        await add(counted, 'switchChat', await inputAt(page), await painted(page, 'switch'), page);
        await settle(page);
      },
    },
    return: {
      needs: chats.length > 0,
      async open(target) {
        return {page: await chatPage(target, sender, chats[0].title)};
      },
      async round({page}, target, counted) {
        const app = name => page.locator('.panorama-apps button', {hasText: name});
        await app('Gespräche').click();
        await page.locator('.ch-page').waitFor({state: 'detached'});
        await settle(page);
        await arm(page, [['back', '.ch-rows button']]);
        await app('Chat & Meet').click();
        await add(counted, 'returnToChat', await inputAt(page), await painted(page, 'back'), page);
        await settle(page);
      },
    },
    send: {
      warm: 3,
      async open(target) {
        return {writing: await chatPage(target, sender, reader.name, 'sender'), reading: await chatPage(target, reader, sender.name, 'reader')};
      },
      async round({writing, reading}, target, counted) {
        const sent = token(), field = writing.locator('.ch-composer textarea');
        counting = !!counted;
        await field.fill(sent);
        await arm(writing, [['bubble', message, sent], ['tick', `${message}:has(${ticks})`, sent]]);
        await arm(reading, [['other', message, sent]]);
        await field.press('Enter');
        const [bubble, tick, other] = await Promise.all([painted(writing, 'bubble'), painted(writing, 'tick'), painted(reading, 'other')]);
        const from = await inputAt(writing);
        await add(counted, 'ownBubble', from, bubble);
        await add(counted, 'ownTick', from, tick, writing);
        await add(counted, 'otherSide', from, other);
        // A random pause, so that no round keeps step with a timer of the page or the server.
        await pause();
        counting = false;
      },
    },
    change: {
      async open(target) {
        const state = await flows.send.open(target);
        await state.writing.locator('.ch-composer textarea').fill(token());
        await state.writing.locator('.ch-composer textarea').press('Enter');
        await state.writing.locator(`.ch-ticks:not(.pending)`).last().waitFor();
        return state;
      },
      // The last own message, changed again and again: "up" in the empty input opens it.
      async round({writing, reading}, target, counted) {
        const changed = token(), field = writing.locator('.ch-composer textarea');
        await field.press('ArrowUp');
        await writing.locator('.ch-replybar').waitFor();
        await field.fill(changed);
        await arm(writing, [['own', message, changed]]);
        await arm(reading, [['other', message, changed]]);
        await field.press('Enter');
        const [own, other] = await Promise.all([painted(writing, 'own'), painted(reading, 'other')]);
        const from = await inputAt(writing);
        await add(counted, 'changeOwn', from, own);
        await add(counted, 'changeOtherSide', from, other);
        await pause();
      },
    },
    search: {
      needs: !!words,
      async open(target) {
        const all = await chatPage(target, sender);
        await all.locator('button.ch-search').click();
        const one = await chatPage(target, sender, words.chat ?? chats[0].title);
        await one.getByRole('button', {name: 'In diesem Chat suchen'}).click();
        return {all, one};
      },
      // Typed as a person does: what stands without its last letter is answered, then comes that letter.
      async round({all, one}, target, counted, n) {
        const asked = {Common: words.common, Rare: words.rare[(n + words.rare.length) % words.rare.length], None: 'fehlt' + crypto.randomBytes(3).toString('hex')};
        for (const [kind, word] of Object.entries(asked)) for (const [scope, page, field, state, hit] of [
          ['searchAll', all, '.sx-field input', '.sx-results[aria-busy="false"] .sx-state', ['.sx-results[aria-busy="false"] .sx-hit mark', `^${literal(word)}$`]],
          ['searchChat', one, '.ch-find input', '.ch-find-state', ['.ch-find-state', 'Treffer']],
        ]) {
          await page.locator(field).fill(word.slice(0, -1));
          await page.waitForTimeout(600 + Math.random() * 300);
          await page.waitForFunction(scope => scope === 'searchAll' ? document.querySelector('.sx-results[aria-busy="false"]')
            : /Treffer|Nichts gefunden/.test(document.querySelector('.ch-find-state')?.textContent ?? ''), scope);
          await arm(page, [['found', ...kind === 'None' ? [state, 'Nichts gefunden'] : hit, 30000, true]]);
          await page.locator(field).press(word.slice(-1));
          const at = await painted(page, 'found'), from = await inputAt(page);
          await add(counted, scope + kind, from, at, page);
          const asking = counted && (await page.evaluate(() => performance.getEntriesByType('resource')
            .filter(entry => entry.name.includes('/api/search')).map(entry => entry.duration))).at(-1);
          if (asking) await add(counted, scope + kind + 'Server', 0, asking);
        }
      },
    },
    share: {
      async open(target) {
        const state = await flows.send.open(target);
        await state.writing.getByRole('button', {name: 'Anhängen: etwas aus Lumen oder vom Gerät'}).click();
        // Nothing in her Lumen: nothing to share, and this says so after 30 s.
        await state.writing.locator('.lk-item').first().waitFor();
        return state;
      },
      async round({writing, reading}, target, counted) {
        const sent = token(), field = writing.locator('.ch-composer textarea');
        await writing.getByRole('button', {name: 'Nebenansicht schließen'}).click();
        await arm(writing, [['list', '.lk-item']]);
        await writing.getByRole('button', {name: 'Anhängen: etwas aus Lumen oder vom Gerät'}).click();
        await add(counted, 'shareList', await inputAt(writing), await painted(writing, 'list'), writing);
        await writing.locator('.lk-item button.secondary').first().click();
        await field.fill(sent);
        // The other sees a lent file as a file she can read here, not as the sender's card.
        await arm(writing, [['card', `${message}:has(.lk-card)`, sent]]);
        await arm(reading, [['other', `${message}:has(.lk-card, .ch-file)`, sent]]);
        await field.press('Enter');
        const [own, other] = await Promise.all([painted(writing, 'card'), painted(reading, 'other')]);
        const from = await inputAt(writing);
        await add(counted, 'shareCard', from, own, writing);
        await add(counted, 'shareOtherSide', from, other);
        await pause();
      },
    },
    device: {
      needs: !!fileMB,
      async open(target) {
        const folder = fs.mkdtempSync(path.join(os.tmpdir(), 'lumen-speed-')), file = path.join(folder, 'tempo.bin');
        const out = fs.openSync(file, 'w');
        for (let at = 0; at < fileMB; at++) fs.writeSync(out, crypto.randomBytes(1e6));
        fs.closeSync(out);
        return {page: await chatPage(target, sender, reader.name), folder, file};
      },
      async round(state, target, counted) {
        const {page, folder} = state, sent = token(), field = page.locator('.ch-composer textarea');
        // Other contents and another name each time: the same file again would be taken up where it was.
        const next = path.join(folder, sent.slice(0, -1) + '.bin');
        fs.renameSync(state.file, next);
        state.file = next;
        const out = fs.openSync(next, 'r+');
        fs.writeSync(out, crypto.randomBytes(64), 0, 64, 0);
        fs.closeSync(out);
        await page.locator('.ch-composer input[type=file]').setInputFiles(next);
        await field.fill(sent);
        await arm(page, [['bubble', message, sent, 600000], ['progress', `${message} progress.ch-progress:not([value="0"])`, '', 600000],
          ['done', `${message}:has(${ticks})`, sent, 600000]]);
        await field.press('Enter');
        const bubble = await painted(page, 'bubble'), from = await inputAt(page);
        await add(counted, 'fileBubble', from, bubble);
        await add(counted, 'fileFirstProgress', from, await painted(page, 'progress'), page);
        await add(counted, 'fileDone', from, await painted(page, 'done'), page);
        await pause();
      },
      close({folder}) { fs.rmSync(folder, {recursive: true, force: true}); },
    },
    lumen: {
      needs: !!lumen,
      async open(target) {
        return {page: await chatPage(target, sender, reader.name)};
      },
      async round({page}, target, counted) {
        const asked = token(), field = page.locator('.ch-composer textarea');
        const turn = page.locator('#ch-side .ch-turn', {hasText: asked});
        await field.fill('@Lumen ' + asked);
        await arm(page, [['working', '#ch-side .ch-turn:has([role=status])', asked]]);
        await field.press('Enter');
        const working = await painted(page, 'working'), from = await inputAt(page);
        await add(counted, 'lumenWorking', from, working);
        if (arrivals) {
          let at;
          for (const until = Date.now() + 60000; !(at = (await (await fetch(arrivals)).json())[asked]);) {
            if (Date.now() > until) throw new Error('the model was not asked');
            await page.waitForTimeout(100);
          }
          await add(counted, 'lumenUntilModel', from, at);
        }
        await turn.locator('[role=status]').waitFor({state: 'detached', timeout: 90000});
        await pause();
      },
    },
  };

  const brief = error => error.message.split('\n').slice(0, 3).join(' ').trim();
  for (const [name, flow] of Object.entries(flows)) {
    if (only ? !only.includes(name) : flow.needs === false) continue;
    console.error(`${new Date().toISOString().slice(11, 19)} ${name}`);
    const states = new Map();
    try {
      for (const target of targets) states.set(target, await flow.open?.(target));
      for (let n = -(flow.warm ?? 1); n < rounds; n++) {
        for (const target of n % 2 ? [...targets].reverse() : targets) {
          try {
            await flow.round(states.get(target), target, n >= 0 ? target : null, n);
          } catch (error) {
            timeouts++;
            console.error(`${name} ${target.name} round ${n}: ${brief(error)}`);
            await shootAll(`${name}-failed`);
          }
        }
      }
    } catch (error) {
      timeouts++;
      console.error(`${name}: ${brief(error)}`);
      await shootAll(`${name}-failed`);
    }
    await shootAll(`${name}-end`);
    for (const state of states.values()) if (state) flow.close?.(state);
    for (const open of browser.contexts()) await open.close();
  }

  const at = (sorted, share) => sorted[Math.max(0, Math.ceil(share * sorted.length) - 1)];
  const ms = {}, filled = {};
  for (const [name, metrics] of Object.entries(times)) {
    ms[name] = {}, filled[name] = {};
    for (const [metric, values] of Object.entries(metrics)) {
      const sorted = [...values].sort((a, b) => a.ms - b.ms);
      ms[name][metric] = {n: sorted.length, median: Math.round(at(sorted, .5).ms), p95: Math.round(at(sorted, .95).ms), max: Math.round(at(sorted, 1).ms)};
      const told = round => ({...round, ms: Math.round(round.ms)});
      if (sorted[0].requests) filled[name][metric] = {median: told(at(sorted, .5)), slowest: told(at(sorted, 1))};
    }
  }
  const one = values => targets.length === 1 ? values[targets[0].name] : values;
  const perMessage = Object.fromEntries(Object.entries(requests).sort().map(([key, n]) => [key, Math.round(n / rounds / targets.length * 100) / 100]));
  let missed = 0;
  if (gate) {
    // What did not come in every round is not "met", and what was not measured at all is not either.
    const verdicts = {met: 0, MISSED: 0, 'not measured': 0};
    for (const {name} of targets) {
      console.log(`${name} (round trip ${lines[name]} ms; 95th of 100 against the goal)`);
      for (const [metric, goal] of Object.entries(goals(lines[name]))) {
        const got = ms[name][metric];
        const verdict = !got ? 'not measured' : got.n === rounds && got.p95 <= goal ? 'met' : 'MISSED';
        verdicts[verdict]++;
        console.log(`  ${verdict.padEnd(13)}${metric.padEnd(18)}${got ? `${got.p95} ms of ${goal} ms, median ${got.median}, ${got.n} of ${rounds} rounds` : ''}`);
      }
      // fileMB * 10^6 bytes at up * 10^6 bit/s: what the line alone takes, in ms.
      const file = up && ms[name].fileDone;
      console.log(file ? `  ${'no goal'.padEnd(13)}${'fileDone'.padEnd(18)}${file.p95} ms, the line alone ${Math.round(fileMB * 8000 / up)} ms, median ${file.median}, ${file.n} of ${rounds} rounds`
        : `  ${'not measured'.padEnd(13)}fileDone`);
    }
    missed = verdicts.MISSED;
    console.log(Object.entries(verdicts).map(([verdict, n]) => `${n} ${verdict}`).join(', ') + `; ${timeouts} rounds failed`);
  } else {
    console.log(JSON.stringify({rounds, pause: [low, high], net: [latency, down, up], roundTripMs: one(lines), timeouts, ms: one(ms), requestsPerMessage: perMessage, filled: one(filled)}, null, 1));
  }
  await browser.close();
  process.exit(timeouts || missed ? 1 : 0);
})().catch(error => { console.error(error.stack || error); process.exit(1); });
