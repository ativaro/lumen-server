async (page, screenshot) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Private synthetic fixture only');
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  const assert = (value, label) => {if (!value) throw Error(label);};
  const asked = 'Bitte ergänze die Zuganzeige.';
  // A turn that goes on after a restart is no queued contribution: nothing runs before it and it has worked. The one
  // sent after it still is.
  const status = 'Wird nach dem Neustart fortgesetzt · 1 vorgemerkt';
  const check = async when => {
    await page.getByText(status, {exact: true}).waitFor({timeout: 8000});
    assert(await page.locator('.cs-question').getByText(asked, {exact: true}).count() === 1, when + ': her message stays in the conversation, once');
    const queued = page.locator('.cs-queued');
    assert(await queued.getByText('Und dann die Punkte.', {exact: true}).count() === 1, when + ': the turn behind it waits');
    assert(await queued.getByText(asked, {exact: true}).count() === 0, when + ': listed as a queued contribution');
    assert(await page.getByRole('button', {name: 'Entfernen', exact: true}).count() === 1, when + ': offered to be removed');
    await page.getByRole('button', {name: 'Stoppen', exact: true}).waitFor();
  };

  await page.goto(origin + '/tests/code-chat.html?restarted');
  await page.getByLabel('Sprache / Language').selectOption('de');
  await page.getByRole('textbox', {name: 'Auftrag für OpenCode', exact: true}).fill(asked);
  await page.getByRole('button', {name: 'Senden', exact: true}).click();
  await page.getByText('OpenCode arbeitet …', {exact: true}).waitFor();
  await page.evaluate(() => window.restart());
  await check('while the page stays open');

  await page.goto(origin + '/tests/code-chat.html?restarted=loaded');
  await page.getByLabel('Sprache / Language').selectOption('de');
  await check('after a reload');
  for (const [width, height] of [[1280, 900], [390, 844]]) {
    await page.setViewportSize({width, height});
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'Clipped at ' + width);
    await screenshot('code-nach-neustart-' + width);
  }
  await page.getByRole('button', {name: 'Stoppen', exact: true}).click();
  await page.getByText(status, {exact: true}).waitFor({state: 'detached'});
  assert(!errors.length, errors.join('; '));
  return 'ok';
}
