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
  await page.locator('.li-message-open').nth(1).click();
  await page.waitForFunction(() => Number(document.documentElement.dataset.imageReads) === 2);
  await page.locator('.li-message-open').nth(0).click();
  await page.waitForFunction(() => document.querySelector('.li-mail-frame')?.contentDocument?.querySelector('img')?.naturalWidth);
  const returned = await read();
  assert(returned.imageReads === 2 && returned.mailReads === 2, 'Returning to a mail must reuse body and image bytes');
  await page.goto('http://localhost:18891/tests/inbox-reading.html?autoImages=1&imageError=1');
  await page.waitForFunction(() => document.querySelector('.li-mail-frame')?.contentDocument?.querySelector('button'));
  await page.frameLocator('.li-mail-frame').getByRole('button', { name: 'Bild nicht verfügbar – erneut laden', exact: true }).click();
  await page.waitForFunction(() => document.querySelector('.li-mail-frame')?.contentDocument?.querySelector('img')?.naturalWidth);
  assert((await read()).loaded === 1, 'Retry must recover a failed image');
  for (const size of ['wide','mobile']) {
    await page.goto('http://localhost:18891/tests/inbox-reading.html?' + size + '=1');
    await page.waitForFunction(() => document.querySelector('#geometry')?.textContent);
    const geometry = JSON.parse(await page.locator('#geometry').textContent());
    assert(geometry.page <= geometry.viewport && geometry.bodyInset === geometry.titleInset && geometry.bodyInset === geometry.metaInset, 'Mail frame and header must align without page overflow');
  }
  return { ...first, cache: true, retry: true, responsive: true };
}
