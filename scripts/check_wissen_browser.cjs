// Run against an open, signed-in Wissen page on a loopback test server.
// Creates and removes only its own collection and note; use a disposable account.
// LUMEN_PLAYWRIGHT_CLI=... LUMEN_BROWSER_SESSION=... node scripts/check_wissen_browser.cjs
const { execFileSync } = require('node:child_process');
const cli = process.env.LUMEN_PLAYWRIGHT_CLI;
const session = process.env.LUMEN_BROWSER_SESSION;
if (!cli || !session) throw Error('Playwright CLI and existing test session required');
const code = String.raw`async page => {
  if (!/^http:\/\/127\.0\.0\.1:\d+\//.test(page.url())) throw Error('Loopback test server required');
  const assert = (value, message) => { if (!value) throw Error(message); };
  const button = name => page.getByRole('button', { name, exact: true });
  await page.getByLabel('Sprache / Language').selectOption('de');
  assert(await button('Speichern').isDisabled(), 'Save or discard the existing draft first');
  await button('Meine Notizen').click();
  const name = 'Navigation ' + Date.now();
  await button('Neue Sammlung').click();
  await page.getByRole('textbox', {name:'Name der Sammlung', exact:true}).fill(name);
  await button('Anlegen').click();
  await page.getByRole('heading', {name, exact:true}).waitFor();
  await button('Neue Notiz').click();
  const title = page.getByRole('textbox', {name:'Notiztitel', exact:true});
  await title.fill(name);
  await button('Speichern').click();
  await page.getByText('Gespeichert · Version 2', {exact:true}).waitFor();
  await button(name + ' 1').click();
  assert(await title.inputValue() === name, 'Repeated collection selection lost the note');
  await title.fill(name + ' Entwurf');
  await page.evaluate(() => { window.wissenConfirm = window.confirm; window.confirm = () => false; });
  await button('Alle Notizen').click();
  await page.evaluate(() => { window.confirm = window.wissenConfirm; delete window.wissenConfirm; });
  assert(await title.inputValue() === name + ' Entwurf', 'Cancelled navigation lost the draft');
  await title.fill(name);
  await button('Speichern').click();
  await page.getByText('Gespeichert · Version 3', {exact:true}).waitFor();
  for (const width of [320, 768, 1024, 1440]) {
    await page.setViewportSize({width, height:1050});
    await page.getByText('Mehr', {exact:true}).click();
    const box = await page.getByRole('combobox', {name:'Sammlung', exact:true}).boundingBox();
    assert(box && box.x >= 0 && box.x + box.width <= width, 'Clipped menu at ' + width);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'Page overflow');
    await page.keyboard.press('Escape');
    assert(!await page.getByRole('combobox', {name:'Sammlung', exact:true}).isVisible(), 'Escape did not close More');
  }
  await button('Lumen darf diese Notiz verwenden').click();
  await button('Speichern').click();
  await page.getByText('Gespeichert · Version 4', {exact:true}).waitFor();
  await button('Gedächtnis').click();
  await button('Meine Notizen').click();
  await button(name + ' 1').click();
  await page.getByRole('heading', {name, exact:true}).waitFor();
  await title.waitFor();
  assert(await button('Lumen darf diese Notiz verwenden').getAttribute('aria-pressed') === 'true', 'Share did not persist');
  assert(await title.inputValue() === name, 'Refusing to delete a note outside this check');
  await page.getByText('Mehr', {exact:true}).click();
  await page.evaluate(() => { window.wissenConfirm = window.confirm; window.confirm = () => true; });
  await button('Notiz entfernen …').click();
  await page.evaluate(() => { window.confirm = window.wissenConfirm; delete window.wissenConfirm; });
  await button('Leere Sammlung entfernen').click();
  await button(name + ' 0').waitFor({state:'detached'});
  return 'PASS: creation, repeated selection, draft cancellation, menu bounds/Escape, sharing persistence, removal';
}`;
const output = execFileSync('bash', [cli, '-s=' + session, 'run-code', code], {encoding:'utf8'});
process.stdout.write(output);
if (!output.includes('### Result\n\"PASS:')) process.exitCode = 1;
