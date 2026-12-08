// How fast Chat feels: from pressing Enter until the own bubble is painted, until it carries its tick, and until the
// message is painted for a second account that has the chat open; then the same for changed words of the last message.
// Writes real messages between the two accounts: run it with throwaway or test accounts only.
//
//   node scripts/check_chat_speed.cjs <url> [rounds=100] < accounts.json
//
// accounts.json: {"sender": {"name": …, "cookie": …, "csrf": …}, "reader": {"id": …, "name": …, "cookie": …, "csrf": …}}
//   (cookie = the value of lumen_session). Needs playwright-core and Chromium: LUMEN_PLAYWRIGHT names the module if
//   it is not installed here, LUMEN_CHROMIUM the browser; LUMEN_PAUSE the pause between rounds in ms (min,max).
// With 0 rounds both pages just stay open for LUMEN_IDLE seconds, to measure what an idle chat costs the server.
const {chromium} = require(process.env.LUMEN_PLAYWRIGHT || 'playwright-core');
const fs = require('node:fs');

(async () => {
  const [url, count = '100'] = process.argv.slice(2);
  if (!url) throw new Error('usage: check_chat_speed.cjs <url> [rounds] < accounts.json');
  const rounds = Number(count), {sender, reader} = JSON.parse(fs.readFileSync(0, 'utf8'));
  const [low, high] = (process.env.LUMEN_PAUSE || '600,1600').split(',').map(Number);
  const browser = await chromium.launch({executablePath: process.env.LUMEN_CHROMIUM || undefined});
  const requests = {};
  let counting = false;

  // In the page: remember when a message of this run was first painted, and when it first carried a tick.
  const watch = () => {
    window.speed = {from: 0, shown: {}, ticked: {}};
    const now = () => performance.timeOrigin + performance.now();
    const painted = (map, key) => {
      if (key in map) return;
      map[key] = null;
      requestAnimationFrame(() => setTimeout(() => { map[key] = now(); }));
    };
    addEventListener('keydown', event => { if (event.key === 'Enter') window.speed.from = now(); }, true);
    new MutationObserver(() => {
      for (const message of [...document.querySelectorAll('.ch-stream .ch-message')].slice(-5)) {
        const token = message.textContent.match(/tempo-[a-z0-9]+-e?\d+#/)?.[0];
        if (!token) continue;
        painted(window.speed.shown, token);
        if (message.querySelector('.ch-ticks.sent, .ch-ticks.delivered, .ch-ticks.read')) painted(window.speed.ticked, token);
      }
    }).observe(document, {subtree: true, childList: true, attributes: true, characterData: true});
  };

  async function open(who, label) {
    const context = await browser.newContext({locale: 'de-CH', viewport: {width: 1280, height: 800}});
    await context.addCookies([{name: 'lumen_session', value: who.cookie, url}]);
    await context.addInitScript(() => localStorage.setItem('lumen-language', 'de'));
    await context.addInitScript(watch);
    const page = await context.newPage();
    page.on('request', request => {
      const path = new URL(request.url()).pathname;
      if (!counting || !path.startsWith('/api/') || path.endsWith('/events/stream')) return;
      const key = `${label} ${request.method()} ${path.replace(/[0-9a-f]{8}-[0-9a-f-]{27}/g, ':id')}`;
      requests[key] = (requests[key] || 0) + 1;
    });
    await page.goto(url + '/?app=chat', {waitUntil: 'domcontentloaded'});
    await page.locator('.ch-page').waitFor({timeout: 30000});
    return page;
  }

  const first = await browser.newContext();
  await first.addCookies([{name: 'lumen_session', value: sender.cookie, url}]);
  const made = await first.request.post(url + '/api/chats', {data: {person: reader.id}, headers: {Origin: url, 'X-Lumen-CSRF': sender.csrf}});
  if (!made.ok()) throw new Error('could not open the chat: ' + made.status());
  await first.close();

  const writing = await open(sender, 'sender'), reading = await open(reader, 'reader');
  const row = (page, name) => page.locator('.ch-rows button', {has: page.locator('b', {hasText: name})});
  await row(writing, reader.name).first().click();
  await row(reading, sender.name).first().click();
  const field = writing.locator('.ch-composer textarea');
  await field.waitFor();
  const run = Math.random().toString(36).slice(2, 8);
  const times = {ownBubble: [], ownTick: [], otherSide: [], changeOwn: [], changeOtherSide: []};
  let timeouts = 0;
  const when = (page, map, token) => page.waitForFunction(([map, token]) => window.speed[map][token], [map, token], {timeout: 20000, polling: 20})
    .then(handle => handle.jsonValue());

  if (!rounds) {
    await writing.waitForTimeout(Number(process.env.LUMEN_IDLE || 60) * 1000);
    await browser.close();
    return;
  }
  for (let round = -3; round < rounds; round++) {
    counting = round >= 0;
    const token = `tempo-${run}-${round + 3}#`;
    await field.fill(token);
    await field.press('Enter');
    try {
      const [shown, ticked, arrived] = await Promise.all([when(writing, 'shown', token), when(writing, 'ticked', token), when(reading, 'shown', token)]);
      const from = await writing.evaluate(() => window.speed.from);
      if (round >= 0) { times.ownBubble.push(shown - from); times.ownTick.push(ticked - from); times.otherSide.push(arrived - from); }
    } catch (error) {
      timeouts++;
      console.error(`round ${round}: ${error.message.split('\n')[0]}`);
    }
    // A random pause, so that no round keeps step with a timer of the page or the server.
    await writing.waitForTimeout(low + Math.random() * (high - low));
  }
  counting = false;
  // The last own message, changed again and again: "up" in the empty input opens it.
  for (let round = 0; round < rounds; round++) {
    const token = `tempo-${run}-e${round}#`;
    await field.press('ArrowUp');
    await writing.locator('.ch-replybar').waitFor();
    await field.fill(token);
    await field.press('Enter');
    try {
      const [shown, arrived] = await Promise.all([when(writing, 'shown', token), when(reading, 'shown', token)]);
      const from = await writing.evaluate(() => window.speed.from);
      times.changeOwn.push(shown - from); times.changeOtherSide.push(arrived - from);
    } catch (error) {
      timeouts++;
      console.error(`change ${round}: ${error.message.split('\n')[0]}`);
    }
    await writing.waitForTimeout(low + Math.random() * (high - low));
  }
  const summary = values => {
    const sorted = [...values].sort((a, b) => a - b), at = share => Math.round(sorted[Math.max(0, Math.ceil(share * sorted.length) - 1)]);
    return {n: sorted.length, median: at(.5), p95: at(.95), max: at(1)};
  };
  const perMessage = Object.fromEntries(Object.entries(requests).sort().map(([key, n]) => [key, Math.round(n / rounds * 100) / 100]));
  console.log(JSON.stringify({rounds, pause: [low, high], timeouts, ms: Object.fromEntries(Object.entries(times).map(([k, v]) => [k, summary(v)])), requestsPerMessage: perMessage}, null, 1));
  await browser.close();
  process.exit(timeouts ? 1 : 0);
})().catch(error => { console.error(error.stack || error); process.exit(1); });
