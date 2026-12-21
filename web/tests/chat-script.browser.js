async page => {
  // The transcript of a meeting, read beside the chat: from the note of a meeting that ended and from the bar of one that
  // runs; a time [mm:ss] of the minutes opens it at the line it names (or says that none is near); empty, failed and very
  // long transcripts; the focus goes to the line and back to the button; 1280 and 375, German and English. Mocked API, no
  // server. With BILDER set to a folder the run also keeps pictures.
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  const assert = (value, message) => { if (!value) throw Error(message); };
  const proof = typeof process !== 'undefined' && process.env.BILDER;
  const errors = [], read = [];
  const person = (id, name) => ({ id: '40000000-0000-4000-8000-00000000000' + id, name, email: name.toLowerCase() + '@test.invalid', csrf: 'synthetic-' + id, admin: false });
  const anna = person(1, 'Anna'), ben = person(2, 'Ben');
  const chat = '60000000-0000-4000-8000-000000000001', names = { [anna.id]: 'Anna', [ben.id]: 'Ben' };
  const members = [anna, ben].map(row => ({ id: row.id, since: 0, read: 0, delivered: 0 }));
  const head = { id: chat, kind: 'group', name: 'Umzug Büro', icon: 'house', muted: false, members };
  const now = Date.now(), at = seq => new Date(now - (60 - seq) * 60000).toISOString();
  const [over, empty, broken, long, running] = [1, 2, 3, 4, 5].map(n => '80000000-0000-4000-8000-00000000000' + n);
  const began = new Date(now - 3600_000).toISOString();
  const said = (offset, from, words, number) => ({ number, at: new Date(Date.parse(began) + 20_000 + offset * 1000).toISOString(), from, words });
  const spoken = [
    [0, 'Mira', 'Wir fangen an, es geht um den Umzug.'], [40, 'Mira', 'Der 8. bleibt, die Firma ist gebucht.'], [95, 'Jonas', 'Super, dann plane ich den Dienstag ein.'],
    [130, 'Mira', 'Wer gibt die Schlüssel aus, klären wir noch.'], [180, 'Alex (Gast)', 'Ich kann am Montag vorbeikommen.'], [252, 'Jonas', 'Dann nehme ich den großen, 18 Kubikmeter.'],
    [300, 'Mira', 'Gut, das schreibe ich auf.'], [410, 'Alex (Gast)', 'Parkplatz vor dem Haus ist reserviert.'], [708, 'Alex', 'Ich schaue nach, ob die Montage drin ist.'],
    [800, 'Alex', 'Ich frage Frau Keller bis Montag.'], [900, 'Mira', 'Dann sind wir durch, danke euch.'],
  ].map(([offset, from, words], index) => said(offset, from, words, 100 + index));
  const lines = {
    [over]: spoken, [running]: spoken.slice(0, 4), [empty]: [], [long]: Array.from({ length: 800 }, (_, index) => said(index * 7, index % 2 ? 'Jonas' : 'Mira', `Satz ${index + 1} der langen Besprechung, die niemand mehr ganz liest.`, 1000 + index)),
  };
  const note = (seq, meeting) => ({ id: '70000000-0000-4000-8000-0000000000' + String(seq).padStart(2, '0'), seq, sender: anna.id, text: meeting, note: 'meeting', about: null, created: at(seq) });
  const minutesText = 'Entschieden\n- Der Umzug bleibt am 8. Januar. [00:40]\n- Großer Transporter, 18 m³. [04:12]\nOffen\n- Wer gibt am Umzugstag die Schlüssel aus? [02:10]\nAufgaben\n- Alex: Frau Keller fragen, bis Montag. [13:20] (nicht belegt: [30:00])';
  const messages = [
    { id: '70000000-0000-4000-8000-000000000010', seq: 9, sender: ben.id, text: 'Bis gleich in der Besprechung.', note: null, about: null, created: at(9) },
    note(11, over),
    { id: '70000000-0000-4000-8000-000000000012', seq: 12, lumen: true, sender: anna.id, text: minutesText, note: null, about: null, created: at(12), reply: note(11, over).id, quote: { sender: anna.id, lumen: false, text: '', note: 'meeting', meeting: over } },
    note(13, empty),
    note(14, broken),
    note(15, long),
    note(16, ''),
    { id: '70000000-0000-4000-8000-000000000017', seq: 17, lumen: true, sender: anna.id, text: 'Spät\n- Eine Zeile weit hinten. [70:00]\n- Fast am Ende. [92:10]', note: null, about: null, created: at(17), reply: note(15, long).id, quote: { sender: anna.id, lumen: false, text: '', note: 'meeting', meeting: long } },
  ];
  let meetings = [], language = 'de';
  page.on('pageerror', e => errors.push(e.message));
  await page.addInitScript(() => { localStorage.setItem('lumen-language', sessionStorage.getItem('test-language') || 'de'); });
  await page.route('**/api/**', async route => {
    const request = route.request(), url = new URL(request.url()), path = url.pathname, method = request.method();
    const send = json => route.fulfill({ json });
    if (path === '/api/status') return send({ ready: true });
    if (path === '/api/me') return send({ user: anna, can_create: true });
    if (path === '/api/chats' && method === 'GET') return send({ chats: [{ ...head, unread: 0, last: messages[2] }], names });
    if (path === '/api/chats/' + chat && method === 'GET') return send({ ...head, admin: false, messages, marks: [], reactions: [], links: [], names, pins: [], older: false, more: false, runs: [] });
    const asked = /^\/api\/meetings\/([0-9a-f-]{36})\/lines$/.exec(path)?.[1];
    if (asked) {
      read.push(asked);
      if (asked === broken) return route.fulfill({ status: 404, json: { detail: 'Diese Besprechung gibt es nicht oder sie ist beendet.' } });
      if (asked === long) await new Promise(done => setTimeout(done, 150));
      return send({ title: asked === running ? '' : 'Umzug Büro', began, ended: asked === running ? null : new Date(now - 2400_000).toISOString(), script: true, lines: lines[asked] ?? [] });
    }
    if (path === '/api/chats/' + chat + '/read') return send({});
    if (path === '/api/meetings') return send({ on: true, meetings });
    if (path === '/api/health') return send({ worker: true });
    if (path === '/api/sync-preferences') return send({ profile: { language: 'de', appearance: 'glass' }, enabled: false, revision: 0 });
    if (path === '/api/events/stream') return route.fulfill({ contentType: 'text/event-stream', body: ': fixture\n\n' });
    if (['/api/code-library', '/api/conversations', '/api/project-collections'].includes(path)) return send({ items: [], next: null });
    if (path === '/api/acts') return send([]);
    if (['/api/tasks', '/api/services', '/api/services/mcp', '/api/documents', '/api/managed-devices', '/api/desktop-actions'].includes(path)) return send([]);
    return send({});
  });
  const wide = () => page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  const side = page.locator('aside.cs');
  const shot = async name => { if (proof) await page.screenshot({ path: `${proof}/${name}.png` }); };
  const results = {};
  const run = async (label, size, lang, theme) => {
    const one = results[label] = {};
    const text = (de, en) => lang === 'en' ? en : de;
    await page.setViewportSize(size);
    await page.evaluate(([value, appearance]) => { sessionStorage.setItem('test-language', value); localStorage.setItem('lumen-appearance', appearance); }, [lang, theme]).catch(() => undefined);
    meetings = [];
    await page.goto(origin + '/?app=chat&chat=' + chat);
    await page.evaluate(([value, appearance]) => { sessionStorage.setItem('test-language', value); localStorage.setItem('lumen-appearance', appearance); }, [lang, theme]);
    await page.reload();
    await page.locator('.ch-stream .ch-bubble').first().waitFor();
    read.length = 0;

    // The note of a meeting that ended: the transcript, from its first sentence.
    const notes = page.locator('.ch-note');
    const readers = notes.getByRole('button', { name: text('Mitschrift lesen', 'Read transcript') });
    assert(await readers.count() === 4, 'four notes with a transcript carry the button: ' + await readers.count());
    assert(await notes.last().getByRole('button').count() === 0, 'the note of a meeting without transcript has no button');
    await readers.first().focus();
    await readers.first().click();
    await side.waitFor();
    await side.getByRole('listitem').first().waitFor();
    assert(read.at(-1) === over, 'the first note names the meeting it holds: ' + read.at(-1));
    assert((await side.getByRole('listitem').first().textContent()).startsWith('00:00'), 'it begins at the first sentence');
    await page.keyboard.press('Escape');
    await side.waitFor({ state: 'detached' });
    await page.waitForFunction(label => document.activeElement?.textContent === label, text('Mitschrift lesen', 'Read transcript'), { timeout: 3000 }).catch(() => { throw Error('focus goes back to the button'); });

    // The minutes: a time is a button; the one with a line opens the transcript at it, marked and in view.
    const minutes = page.locator('.ch-minutes').first();
    const stamps = minutes.locator('button.ch-stamp');
    assert(await stamps.count() === 5, 'five times of the minutes are buttons: ' + await stamps.count());
    assert((await minutes.innerText()).includes('(nicht belegt:'), 'the words around stay');
    one.stampText = await stamps.allInnerTexts();
    await stamps.nth(1).click();
    await side.getByRole('listitem').first().waitFor();
    const hit = side.locator('li[aria-current=true]');
    assert(await hit.count() === 1, 'one line is marked');
    assert((await hit.textContent()).includes('18 Kubikmeter') && (await hit.textContent()).startsWith('04:12'), 'the line at 04:12: ' + await hit.textContent());
    assert(await page.evaluate(() => document.activeElement?.getAttribute('aria-current')) === 'true', 'the focus is on the line');
    one.inView = await page.evaluate(() => { const row = document.querySelector('aside.cs li[aria-current=true]').getBoundingClientRect(), box = document.querySelector('aside.cs .ch-sidebody').getBoundingClientRect(); return row.top >= box.top - 1 && row.bottom <= box.bottom + 1; });
    assert(one.inView, 'the line is in view');
    one.lines = await side.getByRole('listitem').count();
    assert(one.lines === spoken.length, 'every line is there: ' + one.lines);
    assert((await side.locator('li').nth(4).textContent()).includes(text('Alex (Gast)', 'Alex (Guest)')), 'a guest speaks under their name and the word Guest');
    one.sideOverflow = await wide();
    await shot(`${label}-line`);
    // A second time while it is open (beside the chat; on a narrow window it covers the chat): the other line is marked.
    if (size.width <= 760) { await page.locator('aside.cs .ch-close').click(); await side.waitFor({ state: 'detached' }); }
    await stamps.nth(2).click();
    await side.locator('li[aria-current=true]').filter({ hasText: 'Schlüssel' }).waitFor();
    // A time no line is near: it says so and marks none.
    await page.locator('aside.cs .ch-close').click();
    await side.waitFor({ state: 'detached' });
    await page.waitForFunction(() => document.activeElement?.className === 'ch-stamp', null, { timeout: 3000 }).catch(() => { throw Error('focus goes back to the time'); });
    await stamps.nth(4).click();
    await side.getByRole('status').filter({ hasText: text('Bei 30:00 steht keine Zeile', 'There is no line at 30:00') }).waitFor();
    assert(await side.locator('li[aria-current=true]').count() === 0, 'no line is marked for a time without one');
    await shot(`${label}-miss`);
    await page.locator('aside.cs .ch-close').click();

    // Without a transcript of its own, a failed read, a long one.
    await readers.nth(1).click();
    await side.getByText(text('Hier steht keine Mitschrift', 'There is no transcript here')).waitFor();
    await shot(`${label}-empty`);
    await page.locator('aside.cs .ch-close').click();
    await readers.nth(2).click();
    await side.getByRole('alert').waitFor();
    assert((await side.getByRole('alert').innerText()).includes(text('Diese Besprechung gibt es nicht', 'This meeting does not exist')), 'the failure is said: ' + await side.getByRole('alert').innerText());
    await side.getByRole('button', { name: text('Erneut versuchen', 'Try again') }).click();
    await side.getByRole('alert').waitFor();
    assert(read.filter(id => id === broken).length === 2, 'trying again reads again');
    await page.locator('aside.cs .ch-close').click();
    await readers.nth(3).click();
    await side.getByRole('listitem').last().waitFor();
    one.longLines = await side.getByRole('listitem').count();
    assert(one.longLines === 800, 'the long transcript is whole: ' + one.longLines);
    await side.getByRole('listitem').last().scrollIntoViewIfNeeded();
    assert((await side.getByRole('listitem').last().textContent()).includes('Satz 800'), 'its last line');
    one.longOverflow = await wide();
    await shot(`${label}-long`);
    await page.locator('aside.cs .ch-close').click();
    // A time far down a long transcript still lands in view on its line (the lines estimate their height off screen).
    const late = page.locator('.ch-minutes').last().locator('button.ch-stamp');
    assert(await late.count() === 2, 'two times of the late minutes');
    for (const [index, line] of [[0, 'Satz 601 '], [1, 'Satz 791 ']]) {
      await late.nth(index).click();
      await side.locator('li[aria-current=true]').waitFor();
      const hitText = await side.locator('li[aria-current=true]').textContent();
      assert(hitText.includes(line), 'the late time shows ' + line + ': ' + hitText);
      await page.waitForFunction(() => document.activeElement?.getAttribute('aria-current') === 'true');
      await page.waitForTimeout(250);
      const visible = await page.evaluate(() => { const row = document.querySelector('aside.cs li[aria-current=true]').getBoundingClientRect(), box = document.querySelector('aside.cs .ch-sidebody').getBoundingClientRect(); return row.top >= box.top - 1 && row.bottom <= box.bottom + 1; });
      assert(visible, 'the late line is in view: ' + line);
      one['late' + index] = visible;
      if (index === 0) await shot(`${label}-long-jump`);
      await page.locator('aside.cs .ch-close').click();
    }

    // A meeting that runs: the bar offers the transcript, which can be read again.
    meetings = [{ id: running, chat, title: '', starts: null, created: began, by: ben.id, host: false, key: 'k', script: true }];
    await page.reload();
    await page.locator('.ch-stream .ch-bubble').first().waitFor();
    const bar = page.locator('.ch-meeting').getByRole('button', { name: text('Mitschrift lesen', 'Read transcript') });
    await bar.click();
    await side.getByRole('listitem').first().waitFor();
    assert(await side.getByRole('listitem').count() === 4, 'what was said so far');
    await side.getByRole('button', { name: text('Neu laden', 'Reload') }).waitFor();
    one.barOverflow = await wide();
    await shot(`${label}-running`);
    meetings = [];
    return one;
  };
  await run('1280-de', { width: 1280, height: 860 }, 'de', 'glass');
  await run('375-de', { width: 375, height: 780 }, 'de', 'glass');
  await run('1280-en-midnight', { width: 1280, height: 860 }, 'en', 'midnight');
  await run('375-en-midnight', { width: 375, height: 780 }, 'en', 'midnight');
  await run('1440-de', { width: 1440, height: 900 }, 'de', 'glass');
  await run('1440-en-midnight', { width: 1440, height: 900 }, 'en', 'midnight');
  for (const [name, one] of Object.entries(results)) for (const key of Object.keys(one)) if (/Overflow$/.test(key)) assert(one[key] <= 0, `${name} ${key}: ${one[key]}`);
  assert(!errors.length, errors.join('\n'));
  return results;
}
