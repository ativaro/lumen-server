// Run against the signed-in disposable photo account after the collection checks.
const {execFileSync} = require('node:child_process');
const code = String.raw`async page => {
  if (!/^http:\/\/(?:127\.0\.0\.1|localhost):18790\//.test(page.url())) throw Error('Disposable loopback required');
  const assert = (v,m) => { if (!v) throw Error(m); };
  const errors=[]; page.on('pageerror', e => errors.push(e.message));
  await page.getByRole('navigation',{name:'Fotobibliothek'}).getByRole('button',{name:/Alle Fotos/}).click();
  const toggle=page.locator('.photos-search').getByRole('button',{name:'Bilddetails',exact:true});
  if(await toggle.getAttribute('aria-pressed')==='true')await toggle.click();
  const tiles=page.locator('.photos-card');
  const first=await tiles.first().getAttribute('id');
  const originalName=await tiles.first().getAttribute('aria-label');
  await tiles.first().click();
  const d=page.locator('.photo-lightbox');
  await page.waitForFunction(()=>document.querySelector('.photo-lightbox-image')?.style.opacity==='1');
  await d.getByRole('button',{name:'Ansicht nach rechts drehen',exact:true}).click();
  assert((await d.locator('.photo-lightbox-image').getAttribute('style')).includes('rotate(90deg)'), 'Rotation missing');
  await page.waitForFunction(() => {
    const image=document.querySelector('.photo-lightbox-image').getBoundingClientRect();
    const stage=document.querySelector('.photo-lightbox-stage').getBoundingClientRect();
    return image.left>=stage.left-1 && image.right<=stage.right+1 && image.top>=stage.top-1 && image.bottom<=stage.bottom+1;
  });
  await page.keyboard.press('ArrowRight');
  assert(await d.locator('header strong').innerText()!==originalName, 'Arrow did not advance');
  await page.keyboard.press('ArrowRight');
  await page.waitForFunction(()=>document.querySelector('.photo-lightbox-image')?.style.opacity==='1');
  assert(!(await d.locator('.photo-lightbox-image').getAttribute('style')).includes('rotate(90deg)'), 'Rotation leaked');
  await page.keyboard.press('ArrowLeft'); await page.keyboard.press('ArrowLeft');
  const stage=await d.locator('.photo-lightbox-stage').boundingBox();
  await page.mouse.move(stage.x+stage.width*.6, stage.y+stage.height*.5);await page.mouse.down();
  await page.mouse.move(stage.x+stage.width*.6-130,stage.y+stage.height*.5,{steps:8});await page.mouse.up();
  assert(await d.locator('header strong').innerText()!==originalName,'Swipe did not advance');
  await page.keyboard.press('ArrowLeft');
  await d.getByRole('button',{name:'Zu Album hinzufügen',exact:true}).click();
  const modal=page.locator('.photos-dialog');
  await modal.getByRole('button',{name:'Neues Album erstellen',exact:true}).click();
  await modal.getByRole('textbox',{name:'Name',exact:true}).fill('Keyboard probe');
  await page.keyboard.press('ArrowRight');
  assert(await d.locator('header strong').innerText()===originalName,'Typing in album dialog changed photo');
  await page.keyboard.press('Escape'); await modal.waitFor({state:'hidden'});
  await d.getByRole('button',{name:'Bilddetails',exact:true}).click();
  await d.getByText('In Lumen seit',{exact:true}).waitFor();
  await d.getByRole('button',{name:'Foto schließen',exact:true}).click();
  await page.waitForFunction(id=>document.activeElement?.id===id,first);
  for(const language of ['de','en']){
    await page.getByLabel('Sprache / Language').selectOption(language);
    await tiles.first().click();
    await d.getByRole('button',{name:language==='de'?'Bilddetails':'Photo details',exact:true}).click();
    for(const width of [320,390,768,1440]){
      await page.setViewportSize({width,height:1000});
      assert(await d.evaluate(e=>e.scrollWidth<=e.clientWidth+1),'Dialog overflow '+language+' '+width);
      const b=await d.boundingBox();assert(b.x>=0&&b.x+b.width<=width+1,'Dialog clipped');
    }
    await d.getByRole('button',{name:language==='de'?'Foto schließen':'Close photo',exact:true}).click();
  }
  await page.getByLabel('Sprache / Language').selectOption('de');
  await page.route('**/api/photos/*/preview?*',route=>route.fulfill({status:503,body:'Unavailable'}));
  await tiles.first().click();await d.locator('.photo-lightbox-failure').waitFor();
  await page.unroute('**/api/photos/*/preview?*');
  await d.getByRole('button',{name:'Erneut versuchen',exact:true}).click();
  await page.waitForFunction(()=>document.querySelector('.photo-lightbox-image')?.style.opacity==='1');
  await page.route('**/api/files/*/favorite',route=>route.fulfill({status:409,contentType:'application/json',body:JSON.stringify({detail:'Fixture favorite conflict'})}));
  await d.getByRole('button',{name:/Favoriten/}).click();
  await d.getByRole('alert').filter({hasText:'Fixture favorite conflict'}).waitFor();
  await page.unroute('**/api/files/*/favorite');
  await page.keyboard.press('Escape');await d.waitFor({state:'detached'});
  assert(await page.evaluate(()=>document.body.style.overflow!== 'hidden'),'Scroll lock leaked');
  assert(errors.length===0,errors.join('; '));
  return 'PASS: preview, arrows, swipe, rotation, nested dialog, focus, DE/EN mobile, preview retry, visible mutation failure and unlock scroll';
}`;
const result=execFileSync('bash',[process.env.LUMEN_PLAYWRIGHT_CLI,'--session',process.env.LUMEN_BROWSER_SESSION,'run-code',code],{encoding:'utf8'});
process.stdout.write(result);if(!result.includes('### Result\n"PASS:'))process.exitCode=1;
