async page => {
  // The editor of a routine „In festem Abstand“: every interval from one minute, as a choice or as minutes, and the choice always shows
  // the interval the routine really has. Mocked API, no server.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const errors = [], posts = [], puts = [];
  const routine = (id, name, minutes) => ({ id: '50000000-0000-4000-8000-00000000000' + id, name, prompt: 'Sieh nach, ob es Neues gibt.', kind: 'assistant', trigger: 'interval', interval_minutes: minutes, cron: '0 9 * * *', timezone: 'Europe/Zurich', source_ids: [], service_refs: [], enabled: false, revision: 1, next_run: null, project_error: '', can_write: true, event_key: false, event_last: null, last_run: null, code_entry_id: null, only_new: false, senders: [] });
  let rows = [];
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(theme => { try { localStorage.setItem('lumen-language', sessionStorage.getItem('interval-language') || 'de'); if (theme) localStorage.setItem('lumen-appearance', theme); } catch {} }, process.env.THEME || '');
  await page.route('**/api/**', async route => {
    const request = route.request(), path = new URL(request.url()).pathname, method = request.method();
    const send = json => route.fulfill({ json });
    const found = rows.find(row => path.startsWith('/api/routines/' + row.id));
    if (path === '/api/routines' && method === 'GET') return send(rows);
    if (path === '/api/routines' && method === 'POST') { const body = request.postDataJSON(); posts.push(body); const row = { ...routine(9, body.name, body.interval_minutes), ...body }; rows.push(row); return send(row); }
    if (path === '/api/routines/preview') return send({ next_runs: [] });
    if (found && path === '/api/routines/' + found.id && method === 'PUT') { const body = request.postDataJSON(); puts.push(body); Object.assign(found, body, { revision: found.revision + 1 }); return send(found); }
    if (found && path.endsWith('/history')) return send([]);
    if (found && path.endsWith('/events')) return send([]);
    if (path === '/api/inbox/accounts') return send([]);
    if (path === '/api/chats') return send({ chats: [], names: {} });
    if (path === '/api/automation-budget') return send({ used: 0, remaining: 480000000, limit: 480000000, max_limit: 480000000, revision: 1 });
    if (path === '/api/notifications/delivery') return send({ quiet_from: 22, quiet_until: 7, timezone: 'Europe/Zurich' });
    if (path === '/api/me') return send({ user: { id: '40000000-0000-4000-8000-000000000001', name: 'QA', csrf: 'synthetic', admin: false }, can_create: true });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions', '/api/acts'].includes(path)) return send([]);
    return send({});
  });
  const wide = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const words = {
    de: { gap: 'Abstand regelmäßiger Prüfungen', minutes: 'Abstand in Minuten', every: 'Jede Minute', hourly: 'Stündlich', daily: 'Täglich', some: n => 'Alle ' + n + ' Minuten', edit: 'Bearbeiten', open: 'Öffnen', other: 'Andere Zeit …', fixed: 'In festem Abstand', clock: 'Feste Uhrzeit', own: /Eigene Aufgabe/, pausedSave: 'Nur speichern, pausiert', done: 'Fertig, zur Routine', activate: 'Speichern und aktivieren', back: 'Zurück zu den Routinen', create: 'Neue Routine', task: 'Was soll Lumen prüfen oder erledigen?', name: 'Name' },
    en: { gap: 'Interval of regular checks', minutes: 'Interval in minutes', every: 'Every minute', hourly: 'Hourly', daily: 'Daily', some: n => 'Every ' + n + ' minutes', edit: 'Edit', open: 'Open', other: 'Another time …', fixed: 'At a fixed interval', clock: 'Fixed time', own: /Your own task/, pausedSave: 'Save only, paused', done: 'Done, to the routine', activate: 'Save and activate', back: 'Back to the routines', create: 'New routine', task: 'What should Lumen check or do?', name: 'Name' },
  };
  const results = {};
  for (const language of ['de', 'en']) {
    const w = words[language];
    await page.evaluate(value => sessionStorage.setItem('interval-language', value), language);
    for (const size of [{ width: 1440, height: 1000 }, { width: 375, height: 800 }]) {
      const label = language + '-' + size.width, one = results[label] = {};
      await page.setViewportSize(size);
      const main = page.locator('#main-content');
      // A label that holds its control is named with the control's value as well: match the start of the name.
      const gap = main.getByLabel(w.gap), minutes = main.getByLabel(w.minutes);
      const shown = async () => ({ value: await gap.inputValue(), text: await gap.locator('option:checked').innerText(), field: await minutes.count() ? await minutes.inputValue() : 'no field' });
      const summary = () => main.locator('.routine-flow-summary').innerText();

      // A routine that runs every minute, and one at an interval that is no choice: open, look, save without a change.
      for (const [id, name, count, text] of [['1', 'Heizung prüfen', 1, w.every], ['2', 'Paket prüfen', 7, w.some(7)], ['3', 'Stündlich prüfen', 60, w.hourly], ['4', 'Jahr prüfen', 525600, w.some(525600)]]) {
        rows = [routine(id, name, count)];
        puts.length = 0;
        await page.goto(origin + '/?app=routines');
        // The list says the interval in the words of the language: „Alle 7 Minuten“ is „Every 7 minutes“, not „All 7 minutes“.
        const listed = count === 1 ? w.every : w.some(count);
        await main.getByText(name, { exact: true }).first().waitFor();
        assert((await main.innerText()).includes(listed), label + ': the list says "' + listed + '": ' + (await main.innerText()).slice(0, 300));
        await main.getByRole('button', { name: w.open, exact: true }).click();
        await main.getByRole('button', { name: w.edit, exact: true }).click();
        await gap.waitFor();
        const now = one['open-' + count] = await shown();
        assert(now.text === text && now.value === String(count) && now.field === String(count), label + ': the choice shows ' + count + ' minutes as "' + text + '": ' + JSON.stringify(now));
        assert((await summary()).includes(text), label + ': the summary says "' + text + '": ' + await summary());
        if (count === 1 && process.env.BILDER) await gap.scrollIntoViewIfNeeded();
        if (count === 1 && process.env.BILDER) await page.screenshot({ path: process.env.BILDER + '/' + (process.env.THEME || 'glass') + '-abstand-' + label + '.png' });
        assert(await wide() <= 0, label + ': no sideways scroll');
        // Side by side, the choice and the minutes end on one line, however the label of one of them breaks (the controls themselves differ by up to 2 px, as Uhrzeit and Tage do).
        const [a, b] = [await gap.boundingBox(), await minutes.boundingBox()];
        if (a.y < b.y + b.height && b.y < a.y + a.height) assert(Math.abs(a.y + a.height - (b.y + b.height)) < 3, label + ': the choice and the minutes are on one line: ' + JSON.stringify([a, b]));
        await main.getByRole('button', { name: w.pausedSave, exact: true }).click();
        for (let i = 0; i < 100 && !puts.length; i++) await page.waitForTimeout(50);
        assert(puts.length === 1 && puts[0].interval_minutes === count && puts[0].trigger === 'interval', label + ': saving without a change keeps ' + count + ' minutes: ' + JSON.stringify(puts));
      }

      // A new routine: the choice and the minutes are one value; every interval from one minute is accepted, nothing else.
      rows = []; posts.length = 0;
      await page.goto(origin + '/?app=routines');
      await main.getByRole('button', { name: w.create, exact: true }).click();
      await main.getByRole('button', { name: w.own }).click();
      await main.getByLabel(w.name, { exact: true }).fill('Abstand');
      await main.getByPlaceholder(w.task).fill('Sieh nach, ob es Neues gibt.');
      await main.getByRole('button', { name: w.other, exact: true }).click();
      await main.getByRole('button', { name: w.fixed, exact: true }).click();
      await gap.waitFor();
      if (process.env.BILDER && language === 'de') {
        // The fields of the other kind of schedule, for the picture next to this one: the same look.
        await main.getByRole('button', { name: w.clock, exact: true }).click();
        await main.getByLabel('Zeitzone').scrollIntoViewIfNeeded();
        await page.waitForTimeout(400);
        await page.screenshot({ path: process.env.BILDER + '/' + (process.env.THEME || 'glass') + '-uhrzeit-' + label + '.png' });
        await main.getByRole('button', { name: w.fixed, exact: true }).click();
        await gap.scrollIntoViewIfNeeded();
        await page.waitForTimeout(400);
        await page.screenshot({ path: process.env.BILDER + '/' + (process.env.THEME || 'glass') + '-neu-abstand-' + label + '.png' });
      }
      assert((await shown()).text === w.daily && (await shown()).field === '1440', label + ': a new routine starts daily: ' + JSON.stringify(await shown()));
      await gap.selectOption({ label: w.every });
      assert((await shown()).field === '1' && (await shown()).text === w.every, label + ': "' + w.every + '" is one minute: ' + JSON.stringify(await shown()));
      await minutes.fill('45');
      one.typed = await shown();
      assert(one.typed.text === w.some(45) && one.typed.value === '45', label + ': 45 minutes show as "' + w.some(45) + '": ' + JSON.stringify(one.typed));
      assert((await summary()).includes(w.some(45)), label + ': the summary says "' + w.some(45) + '"');
      await minutes.fill('60');
      assert((await shown()).text === w.hourly, label + ': 60 minutes are the choice "' + w.hourly + '": ' + JSON.stringify(await shown()));
      // What the server would refuse cannot be saved: nothing, 0, a part of a minute, more than a year.
      for (const bad of ['', '0', '1.5', '525601']) {
        await minutes.fill(bad);
        assert(await main.getByRole('button', { name: w.pausedSave, exact: true }).isDisabled() && await main.getByRole('button', { name: w.activate, exact: true }).isDisabled(), label + ': "' + bad + '" cannot be saved');
      }
      for (const [text, count] of [['1', 1], ['525600', 525600], ['45', 45]]) {
        await minutes.fill(text);
        assert(await main.getByRole('button', { name: w.pausedSave, exact: true }).isEnabled(), label + ': ' + text + ' can be saved');
        if (count !== 45) continue;
        await main.getByRole('button', { name: w.pausedSave, exact: true }).click();
        await main.getByRole('button', { name: w.done, exact: true }).waitFor();
        assert(posts.length === 1 && posts[0].trigger === 'interval' && posts[0].interval_minutes === 45, label + ': the 45 minutes are sent: ' + JSON.stringify(posts));
      }
    }
  }
  assert(!errors.length, 'page errors: ' + errors);
  return results;
}
