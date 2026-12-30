// A real worker on a device without an open Lumen page. Only the browser and worker run, all replies are synthetic.
async page => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  const context = page.context();
  await context.grantPermissions(['notifications'], { origin });
  const cdp = await context.newCDPSession(page);
  const registrations = [];
  cdp.on('ServiceWorker.workerRegistrationUpdated', event => registrations.push(...event.registrations));
  await cdp.send('ServiceWorker.enable');
  const starting = context.waitForEvent('serviceworker');
  await page.evaluate(async () => {
    await navigator.serviceWorker.register('/sw.js', { scope: '/' });
    await navigator.serviceWorker.ready;
  });
  const worker = await starting;
  const { registrationId } = registrations.find(row => row.scopeURL === origin + '/' && !row.isDeleted);
  // The worker receives the same account events as an open tab. No API, push service or account is involved.
  await worker.evaluate(() => {
    if (typeof self.EventSource !== 'function') throw Error('No event stream in worker');
    self.notices = {};
    self.streams = new Set();
    self.EventSource = class {
      constructor(url) {
        if (url !== '/api/events/stream?tail=true') throw Error('Unexpected stream');
        streams.add(this);
        queueMicrotask(() => this.onopen?.());
      }
      close() { streams.delete(this); }
    };
    self.fetch = async path => {
      if (path === '/api/notifications/count') return Response.json({ unread: 1 });
      const notice = notices[path.split('/').pop()];
      return notice ? Response.json(notice) : new Response('', { status: 404 });
    };
  });
  const push = async (id, ring = true, seconds = 45) => {
    await worker.evaluate(([id, seconds]) => {
      notices[id] = { id, read: false, origin: { meeting: 'm' + id, ring_left: seconds } };
    }, [id, seconds]);
    await cdp.send('ServiceWorker.deliverPushMessage', { origin, registrationId, data: JSON.stringify({
      id, title: 'Lumen: Anna ruft an', tag: 'lumen-notification-' + id, url: '/?app=chat&chat=c&meeting=m' + id, ring, always: true,
      ...ring && { missed: 'Lumen: Verpasster Anruf von Anna', actions: [{ action: 'accept', title: 'Annehmen' }] },
    }) });
    await visible(id, true);
  };
  const visible = async (id, wanted) => {
    let shown;
    for (let attempt = 0; attempt < 80; attempt++) {
      shown = await page.evaluate(async () => (await (await navigator.serviceWorker.ready).getNotifications()).map(n => n.data.id));
      if (shown.includes(id) === wanted) return;
      await page.waitForTimeout(50);
    }
    throw Error('Expected ' + id + ' visible=' + wanted + ', got ' + JSON.stringify(shown));
  };
  // A call that rang out unread stays, as a missed one: no ringing, no buttons, nothing that insists.
  const missed = async id => {
    let row;
    for (let attempt = 0; attempt < 80; attempt++) {
      row = await page.evaluate(async id => (await (await navigator.serviceWorker.ready).getNotifications()).filter(n => n.data.id === id)
        .map(n => ({ title: n.title, ring: !!n.data.ring, insists: n.requireInteraction, silent: n.silent, buttons: n.actions?.length ?? 0, url: n.data.url })), id);
      if (row.length === 1 && !row[0].ring) break;
      await page.waitForTimeout(50);
    }
    const wanted = [{ title: 'Lumen: Verpasster Anruf von Anna', ring: false, insists: false, silent: true, buttons: 0, url: '/?app=chat&chat=c&meeting=m' + id }];
    if (JSON.stringify(row) !== JSON.stringify(wanted)) throw Error('Missed call ' + id + ': ' + JSON.stringify(row));
  };
  const change = (id, fields) => worker.evaluate(([id, fields]) => {
    Object.assign(notices[id], fields);
    for (const stream of streams) stream.onmessage({ data: JSON.stringify({ kind: 'notification.changed', payload: { id } }) });
  }, [id, fields]);
  await push(1, false);
  await push(2);
  await push(3);
  if (!await worker.evaluate(() => streams.size > 0)) throw Error('No call listens for an answer elsewhere');
  await change(2, { read: true, resolved: true }); // taken elsewhere
  await visible(2, false);
  await visible(3, true);
  await change(3, { read: true }); // declined elsewhere
  await visible(3, false);
  await push(4);
  await change(4, { origin: { meeting: 'm4', ring_left: 0 } }); // missed, still unread
  await missed(4);
  await push(5, true, 1); // nobody answers
  await worker.evaluate(() => { notices[5].origin.ring_left = 0; });
  await missed(5);
  await visible(1, true);
  if (!await worker.evaluate(() => streams.size === 0 && !notices[4].read)) throw Error('Stream leaked or missed call was read');
  await page.evaluate(async () => { for (const n of await (await navigator.serviceWorker.ready).getNotifications()) n.close(); });
}
