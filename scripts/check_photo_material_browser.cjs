// Signed-in synthetic photo fixture only. Success paths use the real local API.
const {execFileSync} = require('node:child_process');
const code = String.raw`async page => {
  if (!/^http:\/\/127\.0\.0\.1:18790\//.test(page.url())) throw Error('Disposable loopback required');
  const assert=(value,message)=>{if(!value)throw Error(message)};
  page.setDefaultTimeout(10000);
  const errors=[]; page.on('pageerror',e=>errors.push(e.message));
  await page.goto('http://127.0.0.1:18790/?app=photos');
  await page.getByLabel('Sprache / Language').selectOption('de');
  await page.getByRole('button',{name:'Bergblick.png',exact:true}).click();
  await page.getByRole('button',{name:'In Projekt anheften',exact:true}).filter({visible:true}).click();
  const attach=page.getByRole('dialog',{name:'Lumen Projekte · Foto anheften',exact:true});
  await attach.getByRole('button',{name:'Foto als Material anheften',exact:true}).click();
  await attach.getByRole('button',{name:'Material in Lumen Projekte öffnen',exact:true}).click();
  await page.getByRole('button',{name:'Fotos hinzufügen',exact:true}).click();
  const picker=page.getByRole('dialog',{name:'Lumen Fotos · Projektmaterial',exact:true});
  await picker.getByRole('searchbox',{name:'Nach Dateiname suchen',exact:true}).fill('Am See');
  await picker.getByRole('button',{name:'Am See.png v1',exact:true}).click();
  assert(await picker.locator('.photo-material-grid button').count()===1,'Search did not narrow photos');
  await picker.getByRole('button',{name:'Foto als Material anheften',exact:true}).click();
  await page.getByRole('button',{name:'Speichern',exact:true}).click();
  await page.getByText('Gespeichert',{exact:true}).waitFor();
  assert(await page.locator('.photo-material-link').count()===2,'Material missing or duplicate');
  await page.locator('.photo-material-link').filter({hasText:'Bergblick.png'}).click();
  await page.locator('.photo-lightbox').waitFor();
  assert((await page.locator('.photo-lightbox-header strong').innerText())==='Bergblick.png','Backlink wrong');
  // Re-open material after remount: persistence, not merely local React state.
  await page.getByRole('button',{name:'In Projekt anheften',exact:true}).filter({visible:true}).click();
  await attach.getByRole('button',{name:'Foto als Material anheften',exact:true}).click();
  await attach.getByRole('button',{name:'Material in Lumen Projekte öffnen',exact:true}).click();
  await page.locator('.photo-material-link').filter({hasText:'Am See.png'}).waitFor();
  for (const lang of ['de','en']) {
    await page.getByLabel('Sprache / Language').selectOption(lang);
    for(const width of [320,390,768,1440]) {
      await page.setViewportSize({width,height:960});
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Page overflow '+lang+width);
    }
    await page.getByRole('button',{name:lang==='de'?'Fotos hinzufügen':'Add photos',exact:true}).click();
    const modal=page.locator('.photo-material-dialog[open]');
    await modal.locator('.photo-material-grid button').first().waitFor();
    for(const width of [320,390,768,1440]) {
      await page.setViewportSize({width,height:960});
      const box=await modal.boundingBox(); assert(box.x>=0 && box.x+box.width<=width+1,'Dialog overflow');
    }
    await page.keyboard.press('Escape');
    assert(await page.getByRole('button',{name:lang==='de'?'Fotos hinzufügen':'Add photos',exact:true}).evaluate(el=>el===document.activeElement),'Focus not restored');
  }
  await page.getByLabel('Sprache / Language').selectOption('de');
  await page.getByRole('button',{name:'Entfernen: Am See.png',exact:true}).click();
  await page.getByRole('button',{name:'Speichern',exact:true}).click();
  await page.getByText('Gespeichert',{exact:true}).waitFor();
  await page.screenshot({path:'output/playwright/photo-project-material.png',fullPage:true});
  await page.locator('.photo-material-link').filter({hasText:'Bergblick.png'}).click();
  await page.locator('.photo-lightbox').getByRole('button',{name:'Foto schließen',exact:true}).click();
  assert(await page.getByRole('button',{name:'Am See.png',exact:true}).count()===1,'Removing reference removed original');
  assert(errors.length===0,errors.join('\n'));
  return 'PASS: photo → project → photo; picker search, save/remount, dedupe, removal, DE/EN 320–1440, modal focus';
}`;
const output=execFileSync('bash',[process.env.LUMEN_PLAYWRIGHT_CLI,'-s='+process.env.LUMEN_BROWSER_SESSION,'run-code',code],{encoding:'utf8'});
process.stdout.write(output);
if(output.includes('### Error') || !output.includes('### Result\n"PASS:'))process.exit(1);
