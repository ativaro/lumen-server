async page => {
  const assert = (value, reason) => { if (!value) throw Error(reason); };
  const read = () => page.evaluate(() => {
    const frame = document.querySelector('.li-mail-frame'), doc = frame.contentDocument;
    const img = doc.querySelector('img'), title = doc.querySelector('.story h2');
    return { sandbox: frame.getAttribute('sandbox'), images: doc.images.length,
      loaded: [...doc.images].filter(i => i.complete && i.naturalWidth > 0).length,
      unsafe: doc.querySelectorAll('script,iframe,form,input,svg,[onclick]').length,
      columns: !!img && img.getBoundingClientRect().left > title.getBoundingClientRect().right,
      originalFont: getComputedStyle(doc.querySelector('.brand')).fontFamily,
      hidden: getComputedStyle(doc.querySelector('div')).display,
      width: doc.documentElement.clientWidth, scroll: doc.documentElement.scrollWidth,
      imageReads: Number(document.documentElement.dataset.imageReads || 0),
      mailReads: Number(document.documentElement.dataset.mailReads || 0),
      links: [...doc.querySelectorAll('a[href]')].map(a => new URL(a.href).protocol),
    };
  });
  await page.goto('http://localhost:18891/tests/inbox-reading.html?strict=1&autoImages=1');
  await page.waitForFunction(() => document.querySelector('.li-mail-frame')?.contentDocument?.querySelector('img')?.naturalWidth);
  const first = await read();
  assert(!first.unsafe && !first.sandbox.includes('allow-scripts'), 'Mail can contain no active content');
  assert(first.columns && first.originalFont === 'Georgia' && first.hidden === 'none', 'Original layout, font and hidden preheader must survive');
  assert(first.loaded === 1 && first.links.join() === 'https:' && first.width === first.scroll, 'Images and links must remain safe and the layout must fit');
  // One quiet line says whether the sender is checked, without an alarm on a mail where it is not.
  await page.locator('.li-sender-check', { hasText: 'Absender geprüft: news@example.test' }).waitFor();
  // The first five mails come with the list, the next ones are read ahead in one request; opening any of them
  // asks the mailbox for nothing, and reading ahead marks nothing as read.
  await page.waitForFunction(() => Number(document.documentElement.dataset.aheadReads) >= 1);
  const ahead = await page.evaluate(() => ({ ids: document.documentElement.dataset.aheadIds.split(','), actions: Number(document.documentElement.dataset.actions || 0), lists: Number(document.documentElement.dataset.listReads) }));
  assert(ahead.lists === 1 && ahead.ids.join() === 'message-5,message-6,message-7' && !ahead.actions, 'The first five mails come with the one list read, only the rest is read ahead, and nothing is marked as read');
  await page.locator('.li-message-open').nth(4).click();
  await page.waitForFunction(() => document.querySelector('.li-mail-frame')?.contentDocument?.querySelector('.marker')?.textContent === 'Mail 4');
  await page.locator('.li-message-open').nth(1).click();
  await page.waitForFunction(() => document.querySelector('.li-mail-frame')?.contentDocument?.querySelector('.marker')?.textContent === 'Mail 1');
  await page.waitForFunction(() => Number(document.documentElement.dataset.imageReads) === 3);
  await page.waitForFunction(() => Number(document.documentElement.dataset.actions) === 1);
  await page.locator('.li-message-open').nth(0).click();
  await page.waitForFunction(() => document.querySelector('.li-mail-frame')?.contentDocument?.querySelector('img')?.naturalWidth);
  const returned = await read();
  assert(returned.imageReads === 3 && returned.mailReads === 0, 'A mail read ahead opens without a mailbox read, and returning to a mail reuses body and image bytes');
  assert(Number(await page.evaluate(() => document.documentElement.dataset.aheadReads)) === 1, 'Eight listed mails need the list and one more read');
  await page.locator('.li-message-open').nth(4).click();
  await page.locator('.li-sender-check', { hasText: /^Absender nicht geprüft$/ }).waitFor();
  await page.locator('.li-message-open').nth(0).click();
  // A mail that arrives while the Inbox is open is read ahead before it is clicked, still unread.
  await page.evaluate(() => { window.arriving = true; document.dispatchEvent(new Event('visibilitychange')); });
  await page.waitForFunction(() => document.documentElement.dataset.aheadIds.endsWith('message-new'));
  assert(Number(await page.evaluate(() => document.documentElement.dataset.actions)) === 1 && await page.locator('.li-message-row.unread', { hasText: 'Neu eingetroffen' }).count() === 1, 'Reading a new mail ahead leaves it unread');
  await page.locator('.li-message-open', { hasText: 'Neu eingetroffen' }).click();
  await page.waitForFunction(() => document.querySelector('.li-mail-frame')?.contentDocument?.querySelector('.marker')?.textContent === 'Mail new');
  assert(Number(await page.evaluate(() => document.documentElement.dataset.mailReads || 0)) === 0, 'The new mail opens without a mailbox read');
  await page.goto('http://localhost:18891/tests/inbox-reading.html');
  await page.waitForFunction(() => document.querySelector('.li-mail-frame')?.contentDocument?.querySelector('.lumen-ph'));
  const hidden = await page.evaluate(() => { const box = document.querySelector('.li-mail-frame').contentDocument.querySelector('.lumen-ph').getBoundingClientRect(); return { width: box.width, height: box.height, images: document.querySelector('.li-mail-frame').contentDocument.images.length, reads: Number(document.documentElement.dataset.imageReads || 0) }; });
  assert(!hidden.images && !hidden.reads && hidden.width > 100 && hidden.height < 120, 'A hidden image keeps its place as a calm block and nothing is fetched');
  await page.getByRole('button', { name: 'Bilder laden', exact: true }).click();
  await page.waitForFunction(() => document.querySelector('.li-mail-frame')?.contentDocument?.querySelector('img')?.naturalWidth);
  await page.goto('http://localhost:18891/tests/inbox-reading.html?autoImages=1&imageError=1');
  await page.waitForFunction(() => document.querySelector('.li-mail-frame')?.contentDocument?.querySelector('button'));
  const failed = await page.evaluate(() => { const doc = document.querySelector('.li-mail-frame').contentDocument, box = doc.querySelector('.lumen-ph').getBoundingClientRect(), button = doc.querySelector('button').getBoundingClientRect(); return { width: box.width, height: box.height, button: button.height }; });
  assert(failed.width > 100 && failed.height < 120 && failed.button < 40, 'A failed image shows one compact retry control, never a column of letters');
  await page.frameLocator('.li-mail-frame').getByRole('button', { name: 'Bild nicht verfügbar – erneut laden', exact: true }).click();
  await page.waitForFunction(() => document.querySelector('.li-mail-frame')?.contentDocument?.querySelector('img')?.naturalWidth);
  assert((await read()).loaded === 1, 'Retry must recover a failed image');
  for (const size of ['wide','mobile']) {
    await page.goto('http://localhost:18891/tests/inbox-reading.html?' + size + '=1');
    await page.waitForFunction(() => document.querySelector('#geometry')?.textContent);
    const geometry = JSON.parse(await page.locator('#geometry').textContent());
    assert(geometry.page <= geometry.viewport && geometry.bodyInset === geometry.titleInset && geometry.bodyInset === geometry.metaInset, 'Mail frame and header must align without page overflow');
    assert(geometry.frame <= 1040 && (size === 'mobile') === !geometry.list && geometry.toolsInList, 'Mail reads in one column of at most 1040px; list tools stay with the list, which stays beside the mail on wide windows');
    assert(size === 'mobile' ? geometry.zoom < 1 : geometry.zoom > 1.2 && geometry.shown > 900, 'A mail built 680px wide is enlarged to fill a wide reading column and still shrinks to fit a phone');
    assert(geometry.inner <= geometry.frame + 1, 'The enlarged mail is not cut off');
  }
  await page.goto('http://localhost:18891/tests/inbox-reading.html');
  await page.locator('.li-mail-links a').first().waitFor({ state: 'visible' });
  const linked = await page.evaluate(() => ({ rule: document.querySelector('.li-mail-auto')?.textContent, run: document.querySelector('.li-mail-auto a')?.getAttribute('href'), links: [...document.querySelectorAll('.li-mail-links a')].map(a => a.textContent + ' ' + a.getAttribute('href')) }));
  assert(linked.rule.includes('Regel „Rechnungen ablegen“ hat diese Mail bearbeitet.') && linked.run === '?app=code&entry=entry-1' && linked.links[0] === 'Aufgabe: Angebot prüfen ?app=inbox&inbox_task=task-1' && linked.links[1].startsWith('Notiz http'), 'The open mail names the rule that handled it and links what was made from it');
  await page.locator('.li-actions-end summary').click();
  await page.getByRole('button', { name: 'Immer so machen …', exact: true }).click();
  const always = page.getByRole('dialog', { name: 'Immer so machen', exact: true });
  await always.getByRole('button', { name: 'direkt ins Archiv legen', exact: true }).click();
  await always.getByRole('button', { name: 'Entwurf vorschlagen', exact: true }).click();
  await always.getByRole('button', { name: 'Pausiert speichern und testen', exact: true }).click();
  await page.waitForFunction(() => document.querySelector('.inbox-app')?.getAttribute('data-view') === 'rules');
  const rule = JSON.parse(await page.evaluate(() => document.documentElement.dataset.rule)), trigger = JSON.parse(rule.plan.nodes[0].config).trigger;
  assert(rule.name === 'direkt ins Archiv legen' && rule.plan.nodes.length === 2 && trigger.kind === 'message' && trigger.sender === 'news@example.test' && trigger.sample.uid === 1, 'One sentence on a mail saves a paused rule that starts with mails from this sender and keeps this mail as its sample');
  return { ...first, cache: true, retry: true, responsive: true, always: true };
}
