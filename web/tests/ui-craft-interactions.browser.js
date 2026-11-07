async (page, output = 'output/playwright/ui-craft') => {
  const origin = 'http://127.0.0.1:18821/tests/ui-craft.html';
  const result = {errors: [], english: []};
  page.on('pageerror', error => result.errors.push(error.message));
  await page.goto(origin + '?app=code&data=worst');
  await page.setViewportSize({width: 320, height: 900});
  await page.locator('.lc-row-text').first().waitFor();
  result.code = await page.locator('.lc-row').first().evaluate(e => {
    const text = e.querySelector('.lc-row-text'), title = text.querySelector('strong');
    return {rowWidth: e.getBoundingClientRect().width, titleColumn: text.getBoundingClientRect().width,
      titleHeight: title.getBoundingClientRect().height, text: title.textContent,
      actions: [...e.querySelectorAll('button')].map(b => ({label: b.getAttribute('aria-label'), width: b.getBoundingClientRect().width}))};
  });
  await page.locator('.lc-row').first().scrollIntoViewIfNeeded();
  await page.locator('#ui-craft-controls').evaluate(e => {e.style.visibility = 'hidden';});
  await page.screenshot({path: output + '/code-row-320.png'});
  await page.goto(origin + '?app=backups&data=one');
  await page.getByRole('heading', {name: 'Lumen Sicherungen'}).waitFor();
  await page.waitForTimeout(250);
  result.backupSingle = await page.locator('main').innerText();
  await page.setViewportSize({width: 1440, height: 1000});
  await page.goto(origin + '?app=projects&data=demo');
  const key = page.getByRole('button', {name: 'Notes', exact: true}).first();
  await key.focus(); await page.keyboard.down('Space'); await page.waitForTimeout(140);
  result.keyboard = await key.evaluate(e => ({active: e.matches(':active'), transform: getComputedStyle(e).transform, transition: getComputedStyle(e).transition}));
  await page.keyboard.up('Space');
  await page.goto(origin + '?app=projects&data=worst&person=2');
  result.monogram = await page.locator('.account-menu summary').innerText();
  await page.goto(origin + '?app=note&data=worst');
  await page.getByRole('button', {name: /王秀英 · Unterlagen/}).first().click();
  await page.waitForTimeout(150);
  result.readOnlyNote = await page.evaluate(() => [...document.querySelectorAll('main [contenteditable]')].filter(e => e.getBoundingClientRect().width).map(e => e.getAttribute('contenteditable')));
  for (const view of ['projects', 'code', 'files', 'note', 'backups']) {
    await page.goto(origin + '?app=' + view + '&data=worst&lang=en');
    await page.locator('.shell').waitFor(); await page.waitForTimeout(300);
    await page.setViewportSize({width: 320, height: 900});
    result.english.push(await page.evaluate(view => ({view, width: innerWidth, scrollWidth: document.documentElement.scrollWidth,
      mainScripts: document.querySelectorAll('main script').length, language: localStorage.getItem('lumen-language')}), view));
  }
  await page.goto(origin + '?app=code&data=worst');
  result.isolation = await page.evaluate(async () => {
    const mutationStatus = (await fetch('/api/documents', {method: 'POST', body: '{}'})).status;
    let externalBlocked = false;
    try { await fetch('https://example.invalid/fixture-boundary'); } catch { externalBlocked = true; }
    return {mutationStatus, externalBlocked};
  });
  if (result.isolation.mutationStatus !== 409 || !result.isolation.externalBlocked) throw Error('UI fixture isolation failed');
  return result;
}
