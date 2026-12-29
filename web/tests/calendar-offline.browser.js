// Her offline draft for a Lumen calendar is saved there, and both the editor and the list of drafts say so.
// Mocked API, no server.
async (page, screenshot) => {
  const assert = (value, message) => { if (!value) throw Error(message); };
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Synthetic loopback fixture required');
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto(origin + '/tests/calendar-gap.html?offline&count=1');
  await page.getByRole('button', { name: 'Synthetischen Offlinebereich entsperren' }).click();
  await page.getByRole('button', { name: 'Synthetischer Offlinebereich entsperrt' }).waitFor();
  await page.getByText('Mehr', { exact: true }).click();
  await page.getByRole('button', { name: 'Zeitraum offline speichern' }).click();
  await page.getByRole('button', { name: 'Verschlüsselte Kopie speichern' }).click();
  await page.getByText('Zeitraum verschlüsselt gespeichert.').waitFor();

  await page.goto(origin + '/tests/inbox-offline-sync.html?calendar');
  await page.getByLabel('Offline-Passphrase').fill('Only synthetic calendar phrase');
  await page.getByRole('button', { name: 'Entsperren' }).click();
  await page.getByRole('button', { name: /\d{4}-\d{2}-\d{2} – / }).click();
  await page.getByRole('button', { name: 'Neuer lokaler Termin' }).first().click();
  await page.getByLabel('Titel').fill('Offline Probe');
  // Moving the start keeps the length, as online.
  const [start, end] = [page.getByLabel('Beginn'), page.getByLabel('Ende')];
  const length = async () => +new Date(await end.inputValue() + 'Z') - +new Date(await start.inputValue() + 'Z');
  const before = await length(), later = new Date(+new Date(await start.inputValue() + 'Z') + 26 * 3600000).toISOString().slice(0, 16);
  assert(before > 0, 'the draft has a length: ' + before);
  await start.fill('');
  await start.fill(later);
  assert(await start.inputValue() === later && await length() === before, 'the end moves with the start: ' + await end.inputValue());
  await page.getByRole('button', { name: 'Im Kalender speichern' }).click();
  await page.getByText('Termin gespeichert.').waitFor();
  await screenshot?.('saved');
  const listed = await page.getByRole('button', { name: /Offline Probe/ }).innerText();
  assert(listed.includes('Im Kalender gespeichert'), 'the list says it is in the calendar: ' + listed);
  const sent = JSON.parse(await page.locator('#fixture-log').textContent()).filter(call => call.body);
  assert(sent.length === 1 && sent[0].method === 'POST' && sent[0].path.endsWith('/events'), 'saved directly: ' + JSON.stringify(sent));

  // A draft an older page had sent to the review that is gone: it is not in the calendar, and can be saved.
  const id = await page.evaluate(async () => {
    const store = await import('/src/inbox-offline-store.ts');
    const { manifest, entries } = await store.inboxOfflineEntries();
    const draft = entries.find(entry => entry.id.startsWith('calendar-draft:')).value, id = crypto.randomUUID();
    await store.saveOfflineCalendarDraft(manifest.user, { ...draft, id, event: { ...draft.event, id, title: 'Alte Probe' }, saved: undefined, proposal: id, submitted: true });
    return id;
  });
  await page.reload();
  await page.getByLabel('Offline-Passphrase').fill('Only synthetic calendar phrase');
  await page.getByRole('button', { name: 'Entsperren' }).click();
  const older = page.getByRole('button', { name: /Alte Probe/ });
  const said = await older.innerText();
  assert(said.includes('Lokal · nicht übernommen'), 'an old proposal is not in the calendar: ' + said);
  await older.click();
  await screenshot?.('older');
  await page.getByRole('button', { name: 'Im Kalender speichern' }).click();
  await page.getByText('Termin gespeichert.').waitFor();
  const again = JSON.parse(await page.locator('#fixture-log').textContent()).filter(call => call.body);
  assert(again.length === 1 && again[0].path.endsWith('/events') && again[0].body.id === id, 'saved under its own id: ' + JSON.stringify(again));
  assert((await older.innerText()).includes('Im Kalender gespeichert'), 'now it is');
  return 'ok';
}
