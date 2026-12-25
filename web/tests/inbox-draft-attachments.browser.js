async (page, screenshot) => {
  const id = '9b294c71-6151-4620-9310-c1a8dbca2e72';
  await page.goto('http://127.0.0.1:18670/tests/inbox-chat.html?scenario=draft-attachments&app=inbox&draft=' + id);
  const files = page.locator('.li-compose-files');
  await files.getByRole('link', {name:'Vertrag.pdf'}).waitFor();
  const size = await files.locator('small').innerText();
  if (size.replace(/[^0-9]/g, '') !== '24000') throw Error('Dateigröße fehlt');
  const remove = files.getByRole('button', {name:'Anhang entfernen: Vertrag.pdf'});
  await remove.scrollIntoViewIfNeeded();
  const bounds = await remove.boundingBox();
  if (!bounds || bounds.x < 0 || bounds.x + bounds.width > await page.evaluate(() => innerWidth)) throw Error('Entfernen liegt außerhalb der Ansicht');
  await remove.focus();
  await remove.press('Enter');
  await files.waitFor({state:'detached'});
  const requests = await page.evaluate(() => JSON.parse(document.querySelector('#fixture-log').textContent));
  if (!requests.some(r => r.method === 'DELETE' && r.path.startsWith('/api/inbox/drafts/' + id + '/attachments/'))
      || requests.some(r => r.path.endsWith('/approve'))) throw Error('Entwurf nicht wie geprüft bearbeitet');
  // A mail the server refused says why on the draft and as "Nicht gesendet" in the list, and "Später senden" lies in the
  // picture on a phone, where the header of the composer wraps (the app stands with a margin of its own there).
  const refusal = 'Mindestens ein Empfänger wurde abgelehnt. Es wurde nichts versendet.';
  const open = async (scenario, width, extra = '&draft=' + id) => {
    await page.setViewportSize({width, height: width < 600 ? 780 : 800});
    await page.goto('http://127.0.0.1:18670/tests/inbox-chat.html?app=inbox&width=' + (width < 600 ? width - 30 : width) + '&scenario=' + scenario + extra);
  };
  const reason = page.getByRole('alert').filter({hasText: 'Nicht gesendet'}).filter({hasText: refusal});
  await open('draft-rejected', 1280);
  await reason.waitFor({timeout: 6000});
  if (screenshot) await screenshot('abgelehnt-1280');
  // Saving clears the reason on the server; she still reads it.
  await page.getByRole('textbox', {name: 'Betreff', exact: true}).fill('Offerte für Lea, neu');
  await page.getByText('Entwurf gespeichert').waitFor();
  if (await reason.count() !== 1) throw Error('Der Grund ging mit dem ersten Speichern');
  await open('draft-rejected-send', 1280);
  await page.getByRole('button', {name: 'Senden', exact: true}).click();
  await reason.waitFor({timeout: 10000});
  await open('draft-rejected', 1280, '');
  await page.getByRole('button', {name: 'Entwürfe', exact: true}).first().click();
  await page.locator('.li-draft-row').filter({hasText: 'Offerte für Lea'}).getByText('Nicht gesendet', {exact: true}).waitFor({timeout: 6000});
  await open('draft-rejected', 390);
  await reason.waitFor({timeout: 6000});
  await page.locator('.li-compose-send summary').click();
  const menu = page.locator('.li-compose-menu');
  await menu.waitFor();
  const box = await menu.boundingBox();
  if (screenshot) await screenshot('spaeter-senden-390');
  if (box.x < 0 || box.x + box.width > 390) throw Error('Später senden liegt außerhalb des Bildes: ' + JSON.stringify(box));
  await menu.getByRole('button', {name: 'Morgen, 09:00'}).click({timeout: 3000});
  await page.getByRole('heading', {name: 'Geplant'}).waitFor({timeout: 6000});
  // A new message into which nothing is written, its signature apart, leaves no draft behind.
  await open('draft-attachments', 1280, '&templates');
  await page.getByRole('button', {name: 'Neue Nachricht', exact: true}).click();
  const writing = page.locator('.li-compose');
  await writing.waitFor();
  await page.waitForTimeout(1500);
  await writing.getByRole('button', {name: 'Schließen und als Entwurf behalten'}).click();
  await writing.waitFor({state: 'detached'});
  const written = await page.evaluate(() => JSON.parse(document.querySelector('#fixture-log').textContent || '[]').filter(r => r.method !== 'GET' && r.path.startsWith('/api/inbox/drafts')));
  if (written.length) throw Error('Ein unberührter Entwurf wurde gespeichert: ' + JSON.stringify(written));
}
