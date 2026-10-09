// Existing signed-in, disposable loopback account with a photo selected.
const { execFileSync } = require('node:child_process');
const code = String.raw`async page => {
  if (!/^http:\/\/(?:127\.0\.0\.1|localhost):\d+\//.test(page.url())) throw Error('Loopback required');
  const assert = (v, m) => { if (!v) throw Error(m); };
  const button = name => page.getByRole('button',{name,exact:true});
  const viewer = page.locator('.photo-lightbox');
  if (await viewer.isVisible()) {
    const photoName = await viewer.locator('.photo-lightbox-header strong').innerText();
    await viewer.getByRole('button',{name:'Foto schließen',exact:true}).click();
    await page.locator('.photos-search').getByRole('button',{name:'Bilddetails',exact:true}).click();
    await page.locator('.photos-card').filter({hasText:photoName}).click();
  }
  const name = await page.locator('.photos-detail h2').innerText();
  const album = 'Browser collection ' + Date.now();
  await button('Zu Album hinzufügen').click();
  await button('Neues Album erstellen').click();
  await page.getByRole('dialog').getByRole('textbox',{name:'Name',exact:true}).fill(album);
  await page.getByRole('dialog').getByRole('button',{name:'Bestätigen',exact:true}).click();
  await page.getByRole('heading',{name:album,exact:true}).waitFor();
  await page.locator('.photos-card').filter({hasText:name}).click();
  if (await button('Aus Favoriten entfernen').count()) await button('Aus Favoriten entfernen').click();
  await button('Zu Favoriten hinzufügen').click();
  await button('Aus Favoriten entfernen').waitFor();
  await button('Umbenennen').click();
  await page.getByRole('dialog').getByRole('textbox',{name:'Name',exact:true}).fill(album + ' renamed');
  await page.getByRole('dialog').getByRole('button',{name:'Bestätigen',exact:true}).click();
  await page.getByRole('heading',{name:album+' renamed',exact:true}).waitFor();
  await button('In den Papierkorb').click();
  await page.getByRole('dialog').getByRole('button',{name:'Bestätigen',exact:true}).click();
  await page.getByRole('heading',{name:'Keine Fotos in dieser Auswahl',exact:true}).waitFor();
  await page.getByRole('navigation',{name:'Fotobibliothek'}).getByRole('button',{name:/Papierkorb/}).click();
  await page.locator('.photos-card').filter({hasText:name}).click();
  await button('Wiederherstellen').click();
  await page.getByRole('dialog').getByRole('button',{name:'Bestätigen',exact:true}).click();
  await page.getByRole('navigation',{name:'Fotobibliothek'}).getByRole('button',{name:'Sammlungen',exact:true}).click();
  await page.locator('.photos-album').filter({hasText:album+' renamed'}).click();
  await page.locator('.photos-card').filter({hasText:name}).waitFor();
  await button('Album löschen').click();
  await page.getByRole('dialog').getByRole('button',{name:'Löschen',exact:true}).click();
  await page.getByRole('heading',{name:'Sammlungen',exact:true}).waitFor();
  assert(await page.locator('.photos-album').filter({hasText:album}).count()===0,'Album survived deletion');
  for (const language of ['de','en']) {
    await page.getByLabel('Sprache / Language').selectOption(language);
    for (const width of [320,390,768,1440]) {
      await page.setViewportSize({width,height:1000});
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Overflow '+width+' '+language);
    }
  }
  await page.getByLabel('Sprache / Language').selectOption('de');
  await page.getByRole('navigation',{name:'Fotobibliothek'}).getByRole('button',{name:/Favoriten/}).click();
  await page.locator('.photos-card').filter({hasText:name}).click();
  await button('Aus Favoriten entfernen').click();
  await button('Zu Favoriten hinzufügen').waitFor();
  return 'PASS: album create/add/rename/delete, favorite, trash/restore, original preserved, DE/EN responsive';
}`;
const output=execFileSync('bash',[process.env.LUMEN_PLAYWRIGHT_CLI,'--session',process.env.LUMEN_BROWSER_SESSION,'run-code',code],{encoding:'utf8'});
process.stdout.write(output);
if(!output.includes('### Result\n"PASS:')) process.exitCode=1;
