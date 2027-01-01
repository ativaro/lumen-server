// The image check on saving (PUT /provider/vision): the person can end it ("Abbrechen"), the browser sets no clock of its own.
// Same synthetic fixture page as the connection check; no provider, no inference.
async page => {
  const origin=new URL(page.url()).origin;
  if(origin!=='http://127.0.0.1:18791')throw Error('Private synthetic fixture only');
  const checks=[],errors=[];
  const assert=(value,label)=>{checks.push({label,passed:!!value});if(!value)throw Error(label);};
  page.on('pageerror',error=>errors.push(error.message));
  page.on('console',message=>{if(message.type()==='error')errors.push(message.text());});
  await page.addInitScript(()=>{localStorage.setItem('lumen-language','de');localStorage.setItem('lumen-appearance','graphite');});
  await page.setViewportSize({width:1280,height:1000});
  await page.goto(origin+'/tests/provider-setup.html');
  const state=()=>page.evaluate(()=>window.providerFixture.state());
  const slow=(ms,first=false)=>page.evaluate(([ms,first])=>window.providerFixture.slow(ms,first),[ms,first]);
  const select=async scenario=>{
    await page.getByRole('combobox',{name:'Fixture',exact:true}).selectOption(scenario);
    await page.waitForFunction(()=>window.providerFixture.state().verified.length>0);
  };
  await select('paid');
  const vision=page.locator('.connection-setup details.connection-advanced').filter({has:page.locator('input[list=vision-models]')});
  await vision.locator('summary').click();
  const model=vision.locator('input[list=vision-models]'),apply=vision.locator('button.primary[type=submit]'),cancel=vision.getByRole('button',{name:'Abbrechen',exact:true});
  const start=async()=>{await model.fill('fixture-image');await apply.click();await cancel.waitFor();};
  assert(await cancel.count()===0,'No "Abbrechen" while no image check runs');
  let aborted=(await state()).aborted;
  await slow(600000);
  await start();
  assert(await apply.isDisabled()&&await model.isDisabled(),'The image form stays locked while the check runs');
  assert((await vision.innerText()).includes('Bildmodell und Testbild werden geprüft. Bei einem langsamen Modell kann das länger dauern; mit „Abbrechen“ brichst du ab.'),'The wait text names the slow model and "Abbrechen"');
  for(const theme of ['glass','graphite','atelier','midnight']){
    await page.getByRole('combobox',{name:'Darstellung',exact:true}).selectOption(theme);
    await page.evaluate(()=>document.fonts.ready);
    await page.getByRole('combobox',{name:'Darstellung',exact:true}).blur();
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)&&await cancel.isVisible(),`${theme}: the image check in progress does not overflow and shows "Abbrechen"`);
    await vision.scrollIntoViewIfNeeded();
    await page.locator('.settings-layout').screenshot({animations:'disabled',path:`output/playwright/vision-setup/check-${theme}-wide.png`});
  }
  await page.setViewportSize({width:390,height:844});
  for(const theme of ['glass','graphite','atelier','midnight']){
    await page.getByRole('combobox',{name:'Darstellung',exact:true}).selectOption(theme);
    await page.evaluate(()=>document.fonts.ready);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)&&await cancel.isVisible(),`${theme}: narrow, the image check in progress does not overflow and shows "Abbrechen"`);
    await page.screenshot({animations:'disabled',path:`output/playwright/vision-setup/check-${theme}-narrow.png`,fullPage:true});
  }
  await page.setViewportSize({width:1280,height:1000});
  await cancel.click();
  await vision.getByText('Abgebrochen.',{exact:true}).waitFor();
  assert((await state()).aborted===aborted+1&&await cancel.count()===0,'"Abbrechen" ends the request in the browser and goes away');
  assert(await apply.isEnabled()&&await model.isEnabled(),'The image form is free again');
  assert(await apply.evaluate(node=>node===document.activeElement),'Focus returns to the button that started the check');
  assert(await vision.getByRole('alert').count()===0&&(await state()).current.vision.configured===false,'Nothing was saved or reported as an error');
  assert((await state()).calls.at(-1).method==='GET'&&(await state()).calls.at(-1).path==='/api/provider','After "Abbrechen" the page reads the state of the connection once');
  await page.locator('.settings-layout').screenshot({animations:'disabled',path:'output/playwright/vision-setup/cancelled-wide.png'});
  await slow(0);
  await apply.click();
  await vision.getByText('Bildprüfung bestanden. Der eigene Bildzugang ist gespeichert.',{exact:true}).waitFor();
  assert((await state()).current.vision.model==='fixture-image'&&!(await vision.innerText()).includes('Abgebrochen.'),'After "Abbrechen" the same form checks and saves again');
  await select('paid');
  await vision.locator('summary').click();
  aborted=(await state()).aborted;
  await slow(600000);
  await start();
  await select('legacy');
  assert((await state()).aborted===aborted+1,'Leaving the form ends a running image check');
  // "Abbrechen" at the moment the server has saved already: the page shows the saved state, not "Abgebrochen.".
  await select('paid');
  await vision.locator('summary').click();
  await slow(600000,true);
  await start();
  await cancel.click();
  await vision.getByText('Bildprüfung bestanden. Der eigene Bildzugang ist gespeichert.',{exact:true}).waitFor();
  assert(!(await vision.innerText()).includes('Abgebrochen.')&&await vision.getByRole('alert').count()===0&&(await state()).current.vision.model==='fixture-image'&&await apply.isEnabled(),'Cancelled after the server saved: the page says it is saved, not "Abgebrochen."');
  await slow(36000);
  await select('paid');
  await vision.locator('summary').click();
  aborted=(await state()).aborted;
  const started=Date.now();
  await start();
  await page.waitForTimeout(31500);
  assert(await cancel.isVisible()&&(await state()).aborted===aborted&&await vision.getByRole('alert').count()===0,'At 31 s, past the old 30 s clock of the browser, the image check still runs');
  await vision.getByText('Bildprüfung bestanden. Der eigene Bildzugang ist gespeichert.',{exact:true}).waitFor({timeout:10000});
  assert(Date.now()-started>=36000&&!(await vision.innerText()).includes('Die Anfrage dauert zu lange')&&(await state()).current.vision.model==='fixture-image','A model that answers after 36 s passes the image check');
  await slow(0);
  await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('en');
  await select('paid');
  await vision.locator('summary').click();
  await slow(600000);
  await model.fill('fixture-image');
  await vision.locator('button.primary[type=submit]').click();
  await vision.getByRole('button',{name:'Cancel',exact:true}).waitFor();
  assert((await vision.innerText()).includes('A slow model can take longer; use “Cancel” to stop.'),'The wait text is translated into English');
  await vision.getByRole('button',{name:'Cancel',exact:true}).click();
  await vision.getByText('Cancelled.',{exact:true}).waitFor();
  assert(errors.length===0,'No runtime, font-loading or console errors');
  return {passed:true,checks,errors,scope:'Synthetic API fixture only; no live provider settings or inference'};
}
