async page => {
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
}
