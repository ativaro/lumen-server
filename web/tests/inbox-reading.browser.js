async page => {
  const assert = (value, reason) => { if (!value) throw Error(reason); };
  await page.goto('http://localhost:18891/tests/inbox-reading.html?strict=1');
  await page.getByRole('heading', { name: 'Dein Wochenüberblick', exact: true }).waitFor();
  const result = await page.evaluate(() => {
    const root = document.querySelector('.li-mail-document');
    return {
      viewport: document.documentElement.clientWidth,
      page: document.documentElement.scrollWidth,
      list: document.querySelector('.inbox-list').getBoundingClientRect().width,
      headings: root.querySelectorAll('h2,h3').length,
      table: !!root.querySelector('table'),
      links: [...root.querySelectorAll('a')].map(a => ({ text: a.textContent, protocol: new URL(a.href).protocol })),
      images: root.querySelectorAll('img').length,
      unsafe: root.querySelectorAll('script,iframe,form,input,style,svg,object,[style],[onclick]').length,
      hidden: root.textContent.includes('HIDDEN PREHEADER'),
      teaser: root.textContent.includes('INVISIBLE TEASER'),
      height: root.getBoundingClientRect().height,
      executed: document.body.hasAttribute('data-mail-unsafe'),
    };
  });
  assert(result.page <= result.viewport && result.list >= 280, 'Mail layout is cramped or overflowing');
  assert(result.headings === 2 && result.table, 'Semantic mail structure was lost');
  assert(result.links.length === 1 && result.links[0].text === 'Den ganzen Artikel lesen' && result.links[0].protocol === 'https:', 'Links are unsafe or lost their label');
  assert(!result.images && !result.unsafe && !result.hidden && !result.teaser && !result.executed && result.height < 800, 'Active content, hidden previews, or spacer layout leaked into the mail');
  await page.locator('.li-message-open').nth(1).click();
  await page.getByRole('heading', { name: 'Ein längerer Betreff mit wichtigen Informationen für Deinen Überblick', exact: true }).waitFor();
  await page.locator('.li-message-open').nth(0).click();
  const reads = await page.evaluate(() => Number(document.documentElement.dataset.mailReads));
  assert(reads === 2, 'Opening a loaded mail downloaded it again');
  await page.getByRole('button', { name: 'Externe Bilder für diese Nachricht laden', exact: true }).click();
  const images = await page.evaluate(() => [...document.querySelectorAll('.li-mail-document img')].map(img => ({ path: new URL(img.src).pathname, origin: new URL(img.src).origin, referrer: img.referrerPolicy })));
  assert(images.length === 1 && images[0].path === '/api/inbox/messages/message-0/images/0' && images[0].origin === 'http://localhost:18891' && images[0].referrer === 'no-referrer', 'Images must use the protected proxy only after consent');
  return { ...result, imageConsent: true };
}
