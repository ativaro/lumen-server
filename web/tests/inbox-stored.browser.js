async page => {
  // The inbox never waits for a foreign mailbox to show what Lumen keeps, and never passes that off as current.
  const assert = (value, reason) => { if (!value) throw Error(reason); };
  const base = 'http://127.0.0.1:18670/tests/inbox-chat.html?stored=1';
  const rows = page.locator('.li-message-open'), current = page.locator('.li-sync [data-current=true]');
  const stored = page.getByText('Gespeicherter Stand ('), failed = page.getByText('Postfach nicht aktualisiert.');
  const arrived = page.getByText('Eben angekommen'), none = page.getByText('Hier sind keine Nachrichten.');
  const retry = page.getByRole('button', {name:'Erneut versuchen', exact:true});

  await page.goto(base + '&mailbox=4000');
  await rows.first().waitFor({timeout:2000});
  assert(await stored.isVisible() && !await arrived.count(), 'Stored rows show, named as stored, before the mailbox has answered');
  assert(await rows.first().isEnabled(), 'A stored row can be opened while the mailbox is read');
  assert(await page.locator('.li-mailboxes').getByRole('button', {name:'Entwürfe', exact:true}).isEnabled(), 'Navigation never waits for the mailbox');
  assert(await page.locator('.li-message-row>.li-icon').first().isDisabled(), 'Stored rows are not changed before the mailbox answered');
  assert(!await current.count(), 'Nothing says current while the mailbox has not answered');
  await arrived.waitFor({timeout:8000});
  await current.waitFor();
  assert(!await stored.count() && await page.locator('.li-message-row>.li-icon').first().isEnabled(), 'The new mail follows and the list is current');

  await page.goto(base + '&broken=1&mailbox=500');
  await failed.waitFor();
  assert(await rows.count() === 1 && await stored.isVisible() && await page.getByText('Neue Nachrichten können fehlen.').isVisible(), 'A failed read keeps the stored rows and says so');
  assert(await page.getByRole('alert').filter({hasText:'Das Postfach konnte nicht gelesen werden'}).isVisible(), 'The reason is shown');
  assert(!await current.count() && !await none.count(), 'A failed read never claims current or empty');
  await page.evaluate(() => { window.mailboxRepaired = true; });
  await retry.click();
  await arrived.waitFor();
  await current.waitFor();
  assert(!await failed.count() && !await page.getByRole('alert').count(), 'Trying again clears the failure');

  await page.goto(base + '&broken=1&nothing-stored=1');
  await failed.waitFor();
  assert(!await rows.count() && !await none.count() && await retry.isVisible(), 'With nothing stored a failed read is not an empty mailbox');

  await page.goto(base + '&busy=2');
  await arrived.waitFor({timeout:6000});
  assert(!await page.getByRole('alert').count() && !await failed.count(), 'A mailbox taken by the background sync is waited for, not reported');

  await page.goto(base + '&gone=1&mailbox=1500');
  await rows.first().click();
  await page.getByRole('alert').filter({hasText:'Diese Nachricht ist nicht mehr vorhanden.'}).waitFor({timeout:6000});
  await arrived.waitFor();
  assert(await rows.count() === 1 && !await page.locator('.inbox-reading[disabled]').count(), 'A stored mail that is gone takes only itself, not the list');
  return {stored_first:true, new_follows:true, failure_visible:true, retry:true, busy_waits:true, gone_mail:true};
}
