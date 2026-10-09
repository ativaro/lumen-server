// Use a signed-in disposable account, with a processed photo selected on loopback.
const { execFileSync } = require('node:child_process');
const cli = process.env.LUMEN_PLAYWRIGHT_CLI, session = process.env.LUMEN_BROWSER_SESSION;
if (!cli || !session) throw Error('Playwright CLI and existing test session required');
const code = String.raw`async page => {
  if (!/^http:\/\/(?:127\.0\.0\.1|localhost):\d+\//.test(page.url())) throw Error('Loopback required');
  const assert = (value, message) => { if (!value) throw Error(message); };
  const button = name => page.getByRole('button', { name, exact: true });
  await page.getByLabel('Sprache / Language').selectOption('de');
  await page.getByRole('heading', {name:'Lumen Fotos', exact:true}).waitFor();
  async function showSidePanel() {
    const viewer = page.locator('.photo-lightbox');
    if (await viewer.isVisible()) {
      const name = await viewer.locator('.photo-lightbox-header strong').innerText();
      await viewer.getByRole('button', {name:'Foto schließen',exact:true}).click();
      const toggle = page.locator('.photos-search').getByRole('button',{name:'Bilddetails',exact:true});
      if (await toggle.getAttribute('aria-pressed') !== 'true') await toggle.click();
      await page.locator('.photos-card').filter({hasText:name}).click();
    }
  }
  await showSidePanel();
  const photoName = await page.locator('.photos-detail h2').innerText();
  const img = page.locator('.photos-preview img');
  await img.waitFor();
  assert(await img.evaluate(e => e.complete && e.naturalWidth > 0), 'Preview not decoded');
  const original = await page.getByRole('link', {name:'Original herunterladen', exact:true}).getAttribute('href');
  const before = await (await page.request.get(new URL(original, page.url()).href)).body();
  await button('In Lumen Drive öffnen').click();
  await button('In Lumen Fotos öffnen').waitFor();
  await page.getByRole('complementary', {name:'Datei-Einblick'}).getByRole('heading', {name:photoName, exact:true}).waitFor();
  await button('In Lumen Fotos öffnen').click();
  await page.locator('.photo-lightbox').waitFor(); await showSidePanel();
  await page.locator('.photos-detail h2').waitFor();
  assert(await page.locator('.photos-detail h2').innerText() === photoName, 'Drive return selected another file');
  for (const language of ['de', 'en']) {
    await page.getByLabel('Sprache / Language').selectOption(language);
    for (const width of [320, 390, 768, 1440]) {
      await page.setViewportSize({width, height:1000});
      assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), 'Overflow: ' + language + ' ' + width);
      const bounds = await page.locator('.photos-detail').boundingBox();
      assert(bounds && bounds.x >= 0 && bounds.x + bounds.width <= width, 'Clipped detail');
    }
  }
  await page.getByLabel('Sprache / Language').selectOption('de');
  const selected = await page.locator('.photos-card[aria-pressed=true]').getAttribute('id');
  await button('Foto schließen').click();
  await page.waitForFunction(id => document.activeElement.id === id, selected);
  await page.getByRole('textbox', {name:'Fotos nach Dateiname suchen'}).fill('missing-photo-fixture');
  await page.locator('.photos-search').getByRole('button', {name:'Suchen', exact:true}).click();
  await page.getByRole('heading', {name:'Keine passenden Fotos'}).waitFor();
  assert(await page.locator('.photos-card').count() === 0, 'Search retained stale cards');
  await page.getByRole('textbox', {name:'Fotos nach Dateiname suchen'}).fill('');
  await page.locator('.photos-search').getByRole('button', {name:'Suchen', exact:true}).click();
  await page.locator('.photos-card').filter({hasText:photoName}).click();
  await button('Auftrag öffnen').click();
  await page.getByRole('heading', {name:'Lumen Aufträge', exact:true}).waitFor();
  await page.getByRole('link', {name:'In Lumen Fotos öffnen', exact:true}).click();
  await page.locator('.photo-lightbox').waitFor(); await showSidePanel();
  await page.locator('.photos-detail h2').waitFor();
  assert(await page.locator('.photos-detail h2').innerText() === photoName, 'Task result lost original');
  const after = await (await page.request.get(new URL(original, page.url()).href)).body();
  assert(before.equals(after), 'Original changed');
  return 'PASS: real previews, Drive/task return, DE/EN at four widths, focus, filename search, original bytes';
}`;
const output = execFileSync('bash', [cli, '--session', session, 'run-code', code], {encoding:'utf8'});
process.stdout.write(output);
if (!output.includes('### Result\n"PASS:')) process.exitCode = 1;
