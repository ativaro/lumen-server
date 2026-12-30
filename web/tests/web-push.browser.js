async page => {
  // Mitteilungen in this browser: the block above „Zustellung und Ruhezeit“ (off, on, off again, blocked, failed), the
  // strip in Chat & Meet, every theme at both widths, and what the real service worker shows for a delivered push.
  // Mocked API, a stand-in for the browser's push service: nothing leaves the machine.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  const pictures = '__PICTURES__';
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  await page.context().grantPermissions(['notifications'], { origin });
  const assert = (ok, label) => { if (!ok) throw Error(label); };
  const errors = [], writes = [], marked = [];
  const person = { id: '40000000-0000-4000-8000-000000000001', name: 'Anna', email: 'anna@test.invalid', csrf: 'synthetic', admin: false };
  const mobile = { ...person, device_kind: 'mobile', device_id: '40000000-0000-4000-8000-000000000002', capabilities: ['notifications', 'tasks'] };
  let native = false;
  const chat = '60000000-0000-4000-8000-000000000001', other = '60000000-0000-4000-8000-000000000002';
  const members = [{ id: person.id, since: 0, read: 0, delivered: 0 }];
  const room = (id, name) => ({ id, kind: 'group', name, icon: 'house', muted: false, unread: 0, members, last: null });
  const chats = [room(chat, 'Projekt Dach'), room(other, 'Kantine')];
  // 65 bytes beginning with 4, as a P-256 point.
  const key = 'BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4';
  // `elsewhere`: another browser of hers is switched on.
  let kept = false, elsewhere = false, refuse = false, waiting = 0, seen = false;
  page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(applicationKey => {
    if (window.__pushStub) return;
    window.__pushStub = true;
    const read = () => JSON.parse(localStorage.getItem('test-push') || '{}');
    const write = change => localStorage.setItem('test-push', JSON.stringify({ ...read(), ...change }));
    Object.defineProperty(Notification, 'permission', { get: () => read().permission || 'default' });
    Notification.requestPermission = async () => {
      write({ asked: (read().asked || 0) + 1, permission: read().answer || 'granted' });
      return read().permission;
    };
    const bytes = Uint8Array.from(atob(applicationKey.replace(/-/g, '+').replace(/_/g, '/')), c => c.charCodeAt(0));
    const made = () => ({ endpoint: 'https://fcm.googleapis.com/fcm/send/synthetic', options: { applicationServerKey: bytes.buffer },
      toJSON() { return { endpoint: this.endpoint, keys: { p256dh: applicationKey, auth: 'BTBZMqHH6r4Tts7J_aSIgg' } }; },
      unsubscribe: async () => { write({ subscribed: false }); return true; } });
    PushManager.prototype.getSubscription = async () => read().subscribed ? made() : null;
    PushManager.prototype.subscribe = async () => {
      if (read().broken) throw new DOMException('Registration failed - push service error', 'AbortError');
      write({ subscribed: true });
      return made();
    };
    // An iPhone: `tab` is Safari, which has no push there; `home` is Lumen on the Home Screen (iOS 16.4).
    // `pad`: an iPad, which calls itself a Mac and has touch.
    const device = localStorage.getItem('test-device');
    if (device) Object.defineProperty(Navigator.prototype, 'userAgent', { configurable: true,
      get: () => device === 'pad' ? 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.1 Safari/605.1.15'
        : 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148' });
    if (device === 'pad') Object.defineProperty(Navigator.prototype, 'maxTouchPoints', { configurable: true, get: () => 5 });
    if (device === 'tab') delete window.PushManager;
    if (device === 'home') Object.defineProperty(navigator, 'standalone', { value: true });
  }, key);
  await page.route('**/api/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname, method = request.method();
    const send = json => route.fulfill({ json });
    if (path === '/api/web-push') {
      if (method === 'GET') return send({ key, enabled: kept, any: kept || elsewhere });
      const body = request.postDataJSON();
      writes.push([method, body]);
      if (method === 'PUT' && refuse) return route.fulfill({ status: 502, json: { detail: 'Der Push-Dienst deines Browsers hat die Mitteilung nicht angenommen.' } });
      kept = method === 'PUT' && (!body.renew || kept);
      if (method === 'DELETE' && body.all) elsewhere = false;
      return send({ enabled: kept });
    }
    if (path === '/api/notifications/count') return send({ unread: waiting, next_change: null });
    if (path === '/api/notifications/8') return send({ id: 8, read: false, origin: { meeting: 'm', ring_left: 0 } });
    if (path === '/api/notifications/7') return send({ id: 7, read: seen });
    if (path === '/api/me') return send({ user: native ? mobile : person, can_create: true });
    if (path === '/api/mobile/events/stream') return route.fulfill({ contentType: 'text/event-stream',
      body: 'event: ready\ndata: ' + JSON.stringify({ areas: mobile.capabilities }) + '\n\n' });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'graphite' }, enabled: false, revision: 0 });
    if (path === '/api/notifications/delivery') return send({ revision: 1, modes: {}, timezone: 'Europe/Zurich', quiet_from: 22, quiet_until: 8, digest_hour: 8 });
    if (path === '/api/chats') return send({ chats, names: { [person.id]: 'Anna' } });
    const found = chats.find(row => path === '/api/chats/' + row.id);
    if (found && request.url().includes('probe=')) marked.push(request.headers()['x-lumen-visible'] ?? '');
    if (found) return send({ ...found, admin: false, messages: [], marks: [], reactions: [], links: [], names: {}, pins: [], older: false, more: false, runs: [] });
    if (path === '/api/meetings') return send({ on: false, meetings: [] });
    if (path === '/api/events/stream' || path.endsWith('/typing')) return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/notifications/feed', '/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/routines', '/api/calendar/overview', '/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions', '/api/acts'].includes(path)) return send([]);
    return send({});
  });
  const main = page.locator('#main-content');
  const block = main.locator('.browser-push');
  const button = name => page.getByRole('button', { name, exact: true });
  const state = change => page.evaluate(value => localStorage.setItem('test-push', JSON.stringify(value)), change);
  const read = () => page.evaluate(() => JSON.parse(localStorage.getItem('test-push') || '{}'));
  const wide = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const settings = origin + '/?app=settings&section=notifications';

  const device = kind => page.evaluate(value => {
    if (value) localStorage.setItem('test-device', value); else localStorage.removeItem('test-device');
    localStorage.removeItem('lumen:web-push-later');
  }, kind);
  const home = 'Wähle in Safari „Teilen“';
  // The phone starts in Today. Only an actual offer can open the browser's installation prompt.
  const today = origin + '/?app=home', setup = main.locator('.phone-setup');
  const install = setup.getByRole('button', { name: 'Als App installieren' });
  const enable = setup.getByRole('button', { name: 'Mitteilungen einschalten' });
  await page.setViewportSize({ width: 360, height: 800 });
  await page.goto(today);
  await setup.getByText('Zum Startbildschirm hinzufügen', { exact: false }).waitFor();
  await enable.waitFor();
  await setup.screenshot({ path: pictures + '/heute-start.png' });
  assert(!await install.count() && !(await read()).asked && !writes.length, 'No invented offer or automatic permission');
  await page.evaluate(() => {
    const e = new Event('beforeinstallprompt', { cancelable: true });
    e.prompt = async () => { window.prompted = true; return { outcome: 'dismissed' }; };
    dispatchEvent(e);
  });
  await setup.screenshot({ path: pictures + '/heute-app.png' });
  await install.tap();
  await setup.getByText('Zum Startbildschirm hinzufügen', { exact: false }).waitFor();
  assert(await page.evaluate(() => window.prompted), 'Dismissing the prompt does not mean installed');
  await page.evaluate(() => dispatchEvent(new Event('appinstalled')));
  await setup.getByText('Zum Startbildschirm hinzufügen', { exact: false }).waitFor({ state: 'detached' });
  await enable.tap();
  await setup.waitFor({ state: 'detached' });
  assert(kept && (await read()).asked === 1, 'The last completed step removes the whole section');

  await device('home');
  await page.reload();
  await main.locator('.today-presence').waitFor();
  assert(!await setup.count(), 'Nothing missing in an enabled Home Screen app');
  await state({ permission: 'granted' });
  await page.reload();
  await enable.waitFor();
  assert(!await setup.getByText('Home-Bildschirm', { exact: false }).count(), 'Only the local subscription is missing');
  await state({ permission: 'denied' });
  await page.reload();
  await setup.getByText('Erlaube sie in den Einstellungen des Geräts', { exact: false }).waitFor();
  assert(!await enable.count(), 'Blocked permission has instructions instead of another prompt');
  await device('tab');
  await state({});
  kept = false;
  writes.length = 0;
  await page.reload();
  await setup.getByText(home, { exact: false }).waitFor();
  assert(!await enable.count() && !await install.count(), 'Safari tab offers only the Home Screen path');
  native = true;
  await page.goto(today + '&presentation=mobile');
  await main.locator('.today-presence').waitFor();
  assert(!await setup.count(), 'No browser steps in the native phone app');
  native = false;
  await page.goto(today);
  await setup.getByRole('button', { name: 'Hinweis dauerhaft schließen' }).tap();
  await setup.waitFor({ state: 'detached' });
  await page.reload();
  await main.locator('.today-presence').waitFor();
  assert(!await setup.count() && !(await read()).asked && !writes.length, 'Dismissal stays on this device');
  await device('');
  await page.evaluate(() => localStorage.removeItem('lumen:phone-setup-closed'));
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.goto(today);
  await main.locator('.today-presence').waitFor();
  assert(!await setup.count(), 'No phone setup on desktop');

  await page.setViewportSize({ width: 1280, height: 860 });
  await page.goto(settings);
  await state({});
  await page.evaluate(() => { localStorage.removeItem('lumen:web-push-later'); localStorage.removeItem('lumen-appearance'); });
  await page.reload();
  // Off: the block stands above the closed „Zustellung und Ruhezeit“, and loading asked for nothing.
  await block.getByRole('heading', { name: 'Dieser Browser' }).waitFor();
  await button('Hier einschalten').and(page.locator(':enabled')).waitFor();
  assert(!(await read()).asked && writes.length === 0, 'A page load neither asks nor switches on');

  // On, by keyboard.
  await button('Hier einschalten').focus();
  await page.keyboard.press('Enter');
  await block.getByText('Eingeschaltet in diesem Browser.').waitFor();
  await block.getByText('mit beidem kommt jede Mitteilung zweimal', { exact: false }).waitFor();
  assert(writes.length === 1 && writes[0][0] === 'PUT' && writes[0][1].endpoint.endsWith('/synthetic') && writes[0][1].p256dh === key && !writes[0][1].renew, 'The subscription goes to the server');
  // A reload renews and asks nothing.
  writes.length = 0;
  await page.reload();
  await block.getByText('Eingeschaltet in diesem Browser.').waitFor();
  await page.waitForFunction(() => true);
  assert(writes.every(([method, body]) => method === 'PUT' && body.renew === true), 'A loaded page only renews');

  writes.length = 0;
  await button('Hier ausschalten').click();
  await button('Hier einschalten').waitFor();
  assert(writes.some(([method, body]) => method === 'DELETE' && body.all === false && body.endpoint.endsWith('/synthetic')) && !(await read()).subscribed, 'Off here');
  // Off here, but a computer she no longer has in front of her is still on: it ends here too.
  const everywhere = block.getByRole('button', { name: 'In allen Browsern ausschalten', exact: true });
  assert(await everywhere.count() === 0, 'Nothing to end while no browser of hers is on');
  elsewhere = true;
  await page.reload();
  await button('Hier einschalten').waitFor();
  writes.length = 0;
  await everywhere.click();
  await everywhere.waitFor({ state: 'detached' });
  assert(writes.length === 1 && writes[0][0] === 'DELETE' && writes[0][1].all === true && !elsewhere, 'All browsers end from one that is off');

  // The server refuses: the reason, and nothing stays subscribed.
  refuse = true;
  await button('Hier einschalten').click();
  await block.getByRole('alert').getByText('Das Einschalten hat nicht geklappt: Der Push-Dienst deines Browsers hat die Mitteilung nicht angenommen.').waitFor();
  await button('Erneut versuchen').waitFor();
  assert(!(await read()).subscribed, 'A refused subscription is not kept');
  refuse = false;
  // The browser makes none (Brave with its push service off): it says so.
  await state({ permission: 'granted', broken: true });
  await button('Erneut versuchen').click();
  await block.getByText('Das Einschalten hat nicht geklappt: Der Browser hat kein Abo angelegt.').waitFor();

  // Every theme, both widths: nothing wider than the window.
  await state({});
  for (const theme of ['glass', 'graphite', 'atelier', 'midnight']) {
    for (const [label, size] of [['breit', { width: 1280, height: 860 }], ['handy', { width: 390, height: 844 }]]) {
      for (const [name, value, on] of [['aus', {}, false], ['ein', { permission: 'granted', subscribed: true }, true]]) {
        kept = on;
        await state(value);
        await page.setViewportSize(size);
        await page.evaluate(id => localStorage.setItem('lumen-appearance', id), theme);
        await page.reload();
        await (on ? block.getByText('Eingeschaltet in diesem Browser.') : button('Hier einschalten')).waitFor();
        assert(await wide() <= 0, 'No sideways scroll ' + theme + ' ' + label);
        await block.scrollIntoViewIfNeeded();
        await page.waitForTimeout(400);
        await page.screenshot({ path: pictures + '/einstellung-' + name + '-' + theme + '-' + label + '.png' });
        if (on) continue;
        await page.setViewportSize({ width: size.width, height: 1500 });
        await main.getByText('Zustellung und Ruhezeit', { exact: true }).click();
        await button('Zustellung speichern').waitFor();
        const shifted = await main.locator('.notification-delivery label').evaluateAll(labels => labels.map(row => {
          const caption = document.createRange();
          caption.selectNodeContents(row.firstChild);
          return Math.round(caption.getBoundingClientRect().left - row.querySelector('select,input').getBoundingClientRect().left);
        }));
        assert(shifted.length === 11 && shifted.every(by => Math.abs(by) <= 1), 'Captions stand left above their fields ' + theme + ' ' + label + ': ' + shifted);
        assert(await wide() <= 0, 'No sideways scroll when open ' + theme + ' ' + label);
        await main.locator('.notification-delivery').scrollIntoViewIfNeeded();
        await page.waitForTimeout(400);
        await page.screenshot({ path: pictures + '/zustellung-' + theme + '-' + label + '.png' });
      }
    }
  }
  // Blocked: one sentence, no button.
  kept = false;
  await state({ permission: 'denied' });
  await page.reload();
  await block.getByText('Der Browser blockiert Mitteilungen für diese Seite.').waitFor();
  assert(await block.getByRole('button').count() === 0, 'Blocked offers no button');
  await page.screenshot({ path: pictures + '/einstellung-blockiert-midnight-handy.png' });
  // Blocked here does not keep her from ending the others.
  elsewhere = true;
  await page.reload();
  await everywhere.waitFor();
  assert(await block.getByRole('button').count() === 1, 'Blocked offers only the end of the others');
  await page.screenshot({ path: pictures + '/einstellung-blockiert-andere-midnight-handy.png' });
  // Ending them fails: she is told, and the button stays.
  await page.route('**/api/web-push', route => route.request().method() === 'DELETE' ? route.fulfill({ status: 500, json: { detail: 'Gerade nicht möglich.' } }) : route.fallback());
  await everywhere.click();
  await block.getByRole('alert').getByText('Das Ausschalten hat nicht geklappt: Gerade nicht möglich.').waitFor();
  assert(await everywhere.count() === 1, 'A failed end is said and can be tried again');
  await page.unroute('**/api/web-push');
  elsewhere = false;

  // The strip in Chat & Meet: once, gone after „Nicht jetzt“, remembered by the browser.
  await state({});
  const strip = page.locator('.push-strip');
  for (const theme of ['glass', 'graphite', 'atelier', 'midnight']) {
    for (const [label, size] of [['breit', { width: 1280, height: 860 }], ['handy', { width: 390, height: 844 }]]) {
      await page.setViewportSize(size);
      await page.evaluate(id => { localStorage.removeItem('lumen:web-push-later'); localStorage.setItem('lumen-appearance', id); }, theme);
      await page.goto(origin + '/?app=chat&chat=' + chat);
      if (label === 'handy') {
        await page.getByRole('heading', { name: 'Projekt Dach' }).waitFor();
        assert(!await strip.count(), 'No second prompt on the phone');
      } else await strip.getByText('Nachrichten auch bei geschlossenem Tab?').waitFor();
      assert(await wide() <= 0, 'No sideways scroll in chat ' + theme + ' ' + label);
      await page.waitForTimeout(400);
      await page.screenshot({ path: pictures + '/streifen-' + theme + '-' + label + '.png' });
    }
  }
  assert(!(await read()).asked, 'The strip asks nothing by itself');
  await page.setViewportSize({ width: 1280, height: 860 });
  await button('Nicht jetzt').click();
  await strip.waitFor({ state: 'detached' });
  await page.reload();
  await page.getByRole('heading', { name: 'Projekt Dach' }).waitFor();
  assert(await strip.count() === 0, '„Nicht jetzt“ is remembered');
  await page.evaluate(() => localStorage.removeItem('lumen:web-push-later'));
  await page.reload();
  await button('Einschalten').click();
  await strip.getByRole('status').filter({ hasText: 'Eingeschaltet in diesem Browser.' }).waitFor({ timeout: 5000 });
  assert(await strip.getByRole('button', { name: 'Einschalten' }).count() === 0, 'The question stays beside the answer');
  await page.screenshot({ path: pictures + '/streifen-ein.png' });
  await strip.waitFor({ state: 'detached', timeout: 20000 });
  assert(kept && (await read()).subscribed, 'The strip switches on');

  // Denied in the question of the browser: it says so and what to do, and is closed by her.
  kept = false;
  await state({ answer: 'denied' });
  await page.evaluate(() => localStorage.removeItem('lumen:web-push-later'));
  await page.reload();
  await button('Einschalten').click();
  await strip.getByRole('status').filter({ hasText: 'Der Browser blockiert Mitteilungen für diese Seite.' }).waitFor({ timeout: 5000 });
  assert(await button('Schließen').isEnabled(), 'The way out of the answer is usable');
  // The button was "Einschalten" a moment ago: its colours change over before the picture.
  await page.setViewportSize({ width: 1280, height: 800 });
  await page.waitForTimeout(500);
  await page.screenshot({ path: pictures + '/streifen-blockiert.png' });
  await page.setViewportSize({ width: 390, height: 844 });
  assert(await wide() <= 0, 'No sideways scroll with the answer');
  await page.screenshot({ path: pictures + '/streifen-blockiert-handy.png' });
  await page.setViewportSize({ width: 1280, height: 860 });
  await button('Schließen').click();
  await strip.waitFor({ state: 'detached' });
  kept = true;
  await state({ permission: 'granted', subscribed: true });

  // An iPhone in a Safari tab: one sentence with the way, no button and no strip.
  kept = false;
  await state({});
  await device('tab');
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(settings);
  await block.getByText(home, { exact: false }).waitFor();
  assert(await block.getByRole('button').count() === 0, 'An iPhone tab offers no button');
  await block.scrollIntoViewIfNeeded();
  await page.screenshot({ path: pictures + '/iphone-tab.png' });
  await page.goto(origin + '/?app=chat&chat=' + chat);
  await page.getByRole('heading', { name: 'Projekt Dach' }).waitFor();
  await page.waitForTimeout(500);
  assert(await strip.count() === 0, 'No strip in an iPhone tab');
  // From the Home Screen it switches on like any browser, and says that the app goes first.
  await device('home');
  await page.reload();
  await page.getByRole('heading', { name: 'Projekt Dach' }).waitFor();
  assert(!await strip.count(), 'Home Screen app has its one prompt on Today');
  await page.goto(settings);
  writes.length = 0;
  await button('Hier einschalten').click();
  await block.getByText('Was Lumen schon an die Lumen-App auf einem deiner Geräte schickt, kommt hier nicht noch einmal.').waitFor();
  assert(writes.length === 1 && writes[0][0] === 'PUT' && !writes[0][1].renew, 'The iPhone subscription goes to the server');
  assert(await block.getByText('Lumen Desktop', { exact: false }).count() === 0 && await block.getByText(home, { exact: false }).count() === 0, 'Nothing about desktops on an iPhone');
  assert(await wide() <= 0, 'No sideways scroll on the iPhone');
  await block.scrollIntoViewIfNeeded();
  await page.screenshot({ path: pictures + '/iphone-home.png' });
  // An iPad is not told apart by the server: with the app on it both notify, and nothing speaks of a computer.
  await device('pad');
  await page.setViewportSize({ width: 820, height: 1180 });
  await page.reload();
  await block.getByText('Meldet auch die Lumen-App auf diesem Gerät, kommt jede Mitteilung zweimal.').waitFor();
  assert(await block.getByText('Lumen Desktop', { exact: false }).count() === 0, 'Nothing about desktops on an iPad');
  await block.scrollIntoViewIfNeeded();
  await page.screenshot({ path: pictures + '/ipad.png' });
  await device('home');
  await page.setViewportSize({ width: 390, height: 844 });
  await state({ permission: 'denied' });
  await page.reload();
  await block.getByText('Erlaube sie in den Einstellungen des Geräts', { exact: false }).waitFor();
  await device('');
  kept = true;
  await state({ permission: 'granted', subscribed: true });

  // Fetching a chat never says the answers are visible: even a visible chat reads others in the background.
  const ask = state => page.evaluate(async ([id, value]) => {
    Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => value });
    const { api } = await import('/src/api.ts');
    await api('/chats/' + id + '?probe=' + value);
    delete document.visibilityState;
  }, [chat, state]);
  for (const [address, state, expected, label] of [['/?app=chat&chat=' + chat, 'visible', '', 'read'],
    ['/?app=chat&chat=' + chat, 'hidden', '', 'behind'], [settings.slice(origin.length), 'visible', '', 'elsewhere']]) {
    await page.goto(origin + address);
    await page.locator('#main-content').waitFor();
    marked.length = 0;
    await ask(state);
    assert(marked.at(-1) === expected, 'Seen mark ' + label + ': ' + JSON.stringify(marked));
  }

  // The real service worker shows a delivered push, and nothing for the chat this window shows.
  await page.setViewportSize({ width: 1280, height: 860 });
  await page.goto(origin + '/?app=chat&chat=' + chat);
  await page.getByRole('heading', { name: 'Projekt Dach' }).waitFor();
  const cdp = await page.context().newCDPSession(page);
  const registrations = [];
  cdp.on('ServiceWorker.workerRegistrationUpdated', event => registrations.push(...event.registrations));
  await cdp.send('ServiceWorker.enable');
  await page.evaluate(() => navigator.serviceWorker.ready.then(() => true));
  for (let turn = 0; turn < 100 && !registrations.some(row => row.scopeURL === origin + '/' && !row.isDeleted); turn++) await page.waitForTimeout(100);
  const { registrationId } = registrations.find(row => row.scopeURL === origin + '/' && !row.isDeleted);
  const shown = () => page.evaluate(async () => (await (await navigator.serviceWorker.getRegistration('/')).getNotifications()).map(n => ({ title: n.title, tag: n.tag, url: n.data.url })));
  const push = message => cdp.send('ServiceWorker.deliverPushMessage', { origin, registrationId, data: JSON.stringify(message) });
  const notice = (id, title) => ({ title, tag: 'lumen-chat-' + id, url: '/?app=chat&chat=' + id + '&message=1', ring: false, always: false });
  await page.bringToFront();
  await push(notice(other, 'Lumen: Neue Nachricht in „Kantine“'));
  await page.waitForFunction(async () => (await (await navigator.serviceWorker.getRegistration('/')).getNotifications()).length === 1);
  const focused = await page.evaluate(() => document.hasFocus());
  await push(notice(chat, 'Lumen: Neue Nachricht in „Projekt Dach“'));
  // A later message of the other chat replaces its own and shows that the worker has passed the one before.
  await push(notice(other, 'Lumen: Noch eine'));
  await page.waitForFunction(async () => (await (await navigator.serviceWorker.getRegistration('/')).getNotifications()).some(n => n.title === 'Lumen: Noch eine'));
  await page.waitForTimeout(1000);
  const after = await shown();
  assert(after.filter(row => row.tag === 'lumen-chat-' + other).length === 1, 'One notice per chat');
  if (focused) assert(!after.some(row => row.tag === 'lumen-chat-' + chat), 'Nothing for the chat she reads: ' + JSON.stringify(after));
  // The tab says how many wait, and what she has read elsewhere leaves the screen.
  const look = () => page.evaluate(() => document.dispatchEvent(new Event('visibilitychange')));
  waiting = 2;
  await push({ ...notice(chat, 'Lumen: Neue Mitteilungen warten auf dich.'), tag: 'lumen-notification-7', url: '/?app=notifications', id: 7 });
  await page.waitForFunction(async () => (await (await navigator.serviceWorker.getRegistration('/')).getNotifications()).some(n => n.tag === 'lumen-notification-7'));
  await look();
  await page.waitForFunction(() => document.title === '(2) Lumen Server');
  assert((await shown()).some(row => row.tag === 'lumen-notification-7'), 'An unread one stays');
  // The worker was put to sleep before the call ended. An open tab settles the stale ring: it stays as a missed call.
  await page.evaluate(async () => (await navigator.serviceWorker.ready).showNotification('Lumen: Anna ruft an', {
    tag: 'lumen-notification-8', requireInteraction: true,
    data: { id: 8, url: '/?app=chat&meeting=m', ring: true, missed: 'Lumen: Verpasster Anruf von Anna' },
  }));
  const eighth = () => page.evaluate(async () => (await (await navigator.serviceWorker.ready).getNotifications({ tag: 'lumen-notification-8' }))
    .map(n => ({ title: n.title, ring: !!n.data.ring, insists: n.requireInteraction })));
  assert((await eighth())[0]?.ring, 'No stale ring was shown');
  await look();
  for (let turn = 0; turn < 40 && (await eighth())[0]?.ring; turn++) await page.waitForTimeout(100);
  const settled = JSON.stringify(await eighth());
  assert(settled === JSON.stringify([{ title: 'Lumen: Verpasster Anruf von Anna', ring: false, insists: false }]), 'Missed call in an open tab: ' + settled);
  assert((await shown()).some(row => row.tag === 'lumen-notification-7'), 'Other unread notices stay');
  waiting = 0; seen = true;
  await look();
  await page.waitForFunction(async () => document.title === 'Lumen Server' && !(await (await navigator.serviceWorker.getRegistration('/')).getNotifications()).some(n => n.tag === 'lumen-notification-7'));
  assert(errors.length === 0, errors.join('\n'));
  await page.evaluate(async () => { for (const n of await (await navigator.serviceWorker.getRegistration('/')).getNotifications()) n.close(); });
  return { focused, shown: after };
}
