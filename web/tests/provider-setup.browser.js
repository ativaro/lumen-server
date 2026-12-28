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
  const setup=page.locator('.connection-setup'),form=setup.locator('form').first();
  const state=()=>page.evaluate(()=>window.providerFixture.state());
  const select=async scenario=>{
    await page.getByRole('combobox',{name:'Fixture',exact:true}).selectOption(scenario);
    await page.waitForFunction(()=>window.providerFixture.state().verified.length>0);
  };
  await page.waitForFunction(()=>window.providerFixture.state().verified.length>0);
  assert(await form.getByRole('combobox',{name:'Anbieter',exact:true}).inputValue()==='','New account starts with a neutral provider choice');
  assert((await state()).calls.length===1&&(await state()).calls[0].method==='GET','New account never previews or saves an automatic provider');
  assert((await state()).verified.every(value=>value===false),'New account is not reported as connected');
  assert(await form.getByRole('button',{name:'Auswahl übernehmen und testen',exact:true}).isDisabled(),'Setup requires an explicit provider choice');
  assert(!(await setup.innerText()).includes('Kostenlos starten')&&await setup.locator('.connection-choice').count()===0,'Anonymous free-start UI has been removed');
  await form.getByRole('combobox',{name:'Anbieter',exact:true}).focus();
  await page.keyboard.press('Tab');
  assert(await form.getByLabel('API-Schlüssel',{exact:true}).evaluate(node=>node===document.activeElement),'Keyboard proceeds from provider choice to the key field');
  assert(await form.getByLabel('API-Schlüssel',{exact:true}).evaluate(node=>getComputedStyle(node).outlineStyle!=='none'),'Keyboard focus remains visible');
  await setup.screenshot({animations:'disabled',path:'output/playwright/provider-setup/new-account.png'});

  const pick=form.getByRole('combobox',{name:'Anbieter',exact:true});
  for(const [id,host] of Object.entries({openai:'platform.openai.com',anthropic:'platform.claude.com',google:'aistudio.google.com',ollama:'ollama.com',openrouter:'openrouter.ai',opencode:'opencode.ai'})){
    await pick.selectOption(id);
    const link=form.getByRole('link',{name:/API-Schlüssel/});
    assert(await link.count()===1&&new URL(await link.getAttribute('href')).hostname===host&&await link.getAttribute('rel')==='noopener noreferrer',id+' key link');
    assert((await form.innerText()).includes('Chat-Abo')&&(await form.innerText()).includes('extra'),id+' billing');
  }
  await form.locator('.connection-advanced summary').click();
  const endpoint=form.getByLabel('Eigene API-Adresse · optional',{exact:true});
  await endpoint.fill('https://different.example/v1');
  const keyLink=form.getByRole('link',{name:/API-Schlüssel/});
  assert(!await keyLink.count()&&(await form.innerText()).includes('Chat-Abo'),'A custom address hides the provider link and keeps the cost notice');
  assert((await form.innerText()).includes('kurze Testanfragen'),'A check can send multiple requests');
  await endpoint.fill('');
  assert(await keyLink.count()===1,'Restoring the default restores the key link');
  await form.locator('.connection-advanced summary').click();
  await pick.selectOption('local');
  assert(!await form.getByRole('link',{name:/API-Schlüssel/}).count(),'No provider link for a local model');
  await select('legacy');
  assert(await setup.locator('.connection-badge').innerText()==='Nicht verbunden','Historical verification cannot mark an anonymous saved provider as connected');
  assert((await state()).verified.every(value=>value===false)&&(await state()).calls.length===1,'Anonymous saved configuration is not previewed and reports disconnected');
  assert(await form.getByRole('combobox',{name:'Anbieter',exact:true}).inputValue()==='opencode'&&await form.getByRole('combobox',{name:'Modell',exact:true}).inputValue()==='opencode/fixture-zero','Saved provider and model remain visible without rewriting');
  await setup.screenshot({animations:'disabled',path:'output/playwright/provider-setup/legacy-disconnected.png'});
  await form.getByRole('button',{name:'Modelle laden',exact:true}).click();
  await setup.getByText('Der anonyme OpenCode-Zugang ist derzeit deaktiviert.',{exact:false}).waitFor();
  assert(!(await state()).calls.some(call=>call.path==='/api/provider/setup'),'Anonymous model preview rejection never starts setup');
  await form.getByLabel('API-Schlüssel',{exact:true}).fill('synthetic-fixture-key');
  await form.getByRole('button',{name:'Modelle laden',exact:true}).click();
  await form.getByRole('option',{name:'Fixture model · zero cost',exact:true}).waitFor({state:'attached'});
  assert((await form.getByRole('combobox',{name:'Modell',exact:true}).locator('optgroup[label="Neu bei deinem Anbieter"] option').allInnerTexts()).join()==='Fixture model of tomorrow','What only the provider names stands in a group of its own');
  assert((await form.getByRole('combobox',{name:'Modell',exact:true}).locator(':scope > *').nth(1).evaluate(node=>node.tagName))==='OPTGROUP','The new models come first, right after the automatic choice');
  await form.getByRole('button',{name:'Auswahl übernehmen und testen',exact:true}).click();
  await setup.getByText('Bereit. Fixture model hat geantwortet.',{exact:true}).waitFor();
  let sent=(await state()).calls.find(call=>call.path==='/api/provider/setup').body;
  assert(sent.provider==='opencode'&&sent.api_key==='synthetic-fixture-key'&&sent.model==='opencode/fixture-zero'&&sent.clear_key===false,'Explicitly connecting saved OpenCode preserves model and submits only the entered fixture key');
  assert((await state()).verified.at(-1)===true,'Only configured and verified setup reports ready');

  await select('paid');
  await form.getByRole('option',{name:'Fixture model · zero cost',exact:true}).waitFor({state:'attached'});
  assert(await setup.locator('.connection-badge').innerText()==='Antwort geprüft','Existing credentialed provider remains verified');
  assert(await form.getByLabel('API-Schlüssel',{exact:true}).inputValue()===''&&await form.getByLabel('API-Schlüssel',{exact:true}).evaluate(node=>!node.required),'Stored credential need not be entered again');
  await form.getByRole('button',{name:'Auswahl übernehmen und testen',exact:true}).click();
  await setup.getByText('Bereit. Fixture model hat geantwortet.',{exact:true}).waitFor();
  sent=(await state()).calls.find(call=>call.path==='/api/provider/setup').body;
  assert(sent.api_key===''&&sent.clear_key===false&&sent.provider==='opencode'&&sent.model==='opencode/fixture-zero','Existing paid connection retains its credential and allows a zero-cost model');
  for(const theme of ['glass','graphite','atelier','midnight']){
    await page.getByRole('combobox',{name:'Darstellung',exact:true}).selectOption(theme);
    await page.evaluate(()=>document.fonts.ready);
    await page.getByRole('combobox',{name:'Darstellung',exact:true}).blur();
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),`${theme}: no horizontal overflow`);
    await page.locator('.settings-layout').screenshot({animations:'disabled',path:`output/playwright/provider-setup/${theme}-wide.png`});
  }

  await select('local');
  await form.getByRole('option',{name:'Fixture model · zero cost',exact:true}).waitFor({state:'attached'});
  assert(await form.getByRole('combobox',{name:'Anbieter',exact:true}).inputValue()==='custom','Existing explicit endpoint keeps the custom connection path');
  assert(await form.getByLabel('API-Adresse · optional',{exact:true}).inputValue()==='https://local-models.test/v1','Explicit endpoint remains unchanged');
  assert(await form.getByLabel('API-Schlüssel',{exact:true}).evaluate(node=>!node.required),'Keyless local or custom endpoints remain usable');
  await form.getByRole('button',{name:'Auswahl übernehmen und testen',exact:true}).click();
  await setup.getByText('Bereit. Fixture model hat geantwortet.',{exact:true}).waitFor();
  sent=(await state()).calls.find(call=>call.path==='/api/provider/setup').body;
  assert(sent.provider==='ollama'&&sent.base_url==='https://local-models.test/v1'&&sent.api_key===''&&sent.model==='ollama/fixture-local','Local connection is preserved without forced provider changes');

  // The check on saving: the person can end it ("Abbrechen"), and the browser sets no clock of its own on it.
  const apply=form.locator('button.primary[type=submit]'),cancel=setup.getByRole('button',{name:'Abbrechen',exact:true});
  const slow=(ms,first=false)=>page.evaluate(([ms,first])=>window.providerFixture.slow(ms,first),[ms,first]);
  await select('paid');
  await form.getByRole('option',{name:'Fixture model · zero cost',exact:true}).waitFor({state:'attached'});
  assert(await cancel.count()===0,'No "Abbrechen" while nothing is being checked');
  let aborted=(await state()).aborted;
  await slow(600000);
  await apply.click();
  await cancel.waitFor();
  assert(await apply.isDisabled()&&await form.getByRole('combobox',{name:'Anbieter',exact:true}).isDisabled(),'The form stays locked while the check runs');
  assert((await setup.innerText()).includes('Bei einem langsamen Modell kann das länger dauern; mit „Abbrechen“ brichst du ab.')&&!(await setup.innerText()).includes('etwa eine Minute'),'The wait text names the slow model and "Abbrechen"');
  for(const theme of ['glass','graphite','atelier','midnight']){
    await page.getByRole('combobox',{name:'Darstellung',exact:true}).selectOption(theme);
    await page.evaluate(()=>document.fonts.ready);
    await page.getByRole('combobox',{name:'Darstellung',exact:true}).blur();
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)&&await cancel.isVisible(),`${theme}: the check in progress does not overflow and shows "Abbrechen"`);
    await page.locator('.settings-layout').screenshot({animations:'disabled',path:`output/playwright/provider-setup/check-${theme}-wide.png`});
  }
  await page.setViewportSize({width:390,height:844});
  for(const theme of ['glass','graphite','atelier','midnight']){
    await page.getByRole('combobox',{name:'Darstellung',exact:true}).selectOption(theme);
    await page.evaluate(()=>document.fonts.ready);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)&&await cancel.isVisible(),`${theme}: narrow, the check in progress does not overflow and shows "Abbrechen"`);
    await page.screenshot({animations:'disabled',path:`output/playwright/provider-setup/check-${theme}-narrow.png`,fullPage:true});
  }
  await page.setViewportSize({width:1280,height:1000});
  await cancel.click();
  await setup.getByText('Abgebrochen.',{exact:true}).waitFor();
  assert((await state()).aborted===aborted+1&&await cancel.count()===0,'"Abbrechen" ends the request in the browser and goes away');
  await page.locator('.settings-layout').screenshot({animations:'disabled',path:'output/playwright/provider-setup/cancelled-wide.png'});
  assert(await apply.isEnabled()&&await form.getByRole('combobox',{name:'Anbieter',exact:true}).isEnabled(),'The form is free again');
  assert(await apply.evaluate(node=>node===document.activeElement),'Focus returns to the button that started the check');
  assert(await setup.getByRole('alert').count()===0&&(await state()).current.verified_at==='2026-11-04T12:00:00Z'&&await setup.locator('.connection-badge').innerText()==='Antwort geprüft','Nothing was saved or reported as an error');
  assert((await state()).calls.at(-1).method==='GET'&&(await state()).calls.at(-1).path==='/api/provider','After "Abbrechen" the page reads the state of the connection once');
  await slow(0);
  await apply.click();
  await setup.getByText('Bereit. Fixture model hat geantwortet.',{exact:true}).waitFor();
  assert((await state()).current.verified_at==='2026-11-04T12:01:00Z'&&!(await setup.innerText()).includes('Abgebrochen.'),'After "Abbrechen" the same form checks and saves again');
  aborted=(await state()).aborted;
  await slow(600000);
  await apply.click();
  await cancel.waitFor();
  await select('legacy');
  assert((await state()).aborted===aborted+1,'Leaving the form ends a running check');
  // "Abbrechen" at the moment the server has saved already: the page shows the saved state, not "Abgebrochen.".
  await select('paid');
  await form.getByRole('option',{name:'Fixture model · zero cost',exact:true}).waitFor({state:'attached'});
  await slow(600000,true);
  await apply.click();
  await cancel.waitFor();
  await cancel.click();
  await setup.getByText('Bereit. Fixture model hat geantwortet.',{exact:true}).waitFor();
  assert(!(await setup.innerText()).includes('Abgebrochen.')&&await setup.getByRole('alert').count()===0&&(await state()).current.verified_at==='2026-11-04T12:01:00Z','Cancelled after the server saved: the page says it is saved, not "Abgebrochen."');
  assert((await state()).verified.at(-1)===true&&await setup.locator('.connection-badge').innerText()==='Antwort geprüft'&&await apply.isEnabled(),'The state shown is the saved one and the form is free');
  await slow(36000);
  await select('paid');
  await form.getByRole('option',{name:'Fixture model · zero cost',exact:true}).waitFor({state:'attached'});
  aborted=(await state()).aborted;
  const started=Date.now();
  await apply.click();
  await cancel.waitFor();
  await page.waitForTimeout(31500);
  assert(await cancel.isVisible()&&(await state()).aborted===aborted&&await setup.getByRole('alert').count()===0,'At 31 s, past the old 30 s clock of the browser, the check still runs');
  await setup.getByText('Bereit. Fixture model hat geantwortet.',{exact:true}).waitFor({timeout:10000});
  assert(Date.now()-started>=36000&&!(await setup.innerText()).includes('Die Anfrage dauert zu lange')&&(await state()).current.verified_at==='2026-11-04T12:01:00Z','A model that answers after 36 s passes the check');
  await slow(0);

  await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('en');
  await select('legacy');
  await setup.getByText('Not connected',{exact:true}).waitFor();
  assert((await setup.innerText()).includes('Connect your provider to use this model.'),'Inactive saved connection is translated into English');
  await form.getByRole('button',{name:'Load models',exact:true}).click();
  await setup.getByText('Anonymous OpenCode access is currently disabled.',{exact:false}).waitFor();
  assert(!(await state()).verified.some(Boolean),'Disabled anonymous preview never reports a verified connection');
  await select('paid');
  await slow(600000);
  await form.getByRole('button',{name:'Apply selection and test',exact:true}).click();
  await setup.getByRole('button',{name:'Cancel',exact:true}).waitFor();
  assert((await setup.innerText()).includes('A slow model can take longer; use “Cancel” to stop.'),'The wait text is translated into English');
  await setup.getByRole('button',{name:'Cancel',exact:true}).click();
  await setup.getByText('Cancelled.',{exact:true}).waitFor();
  await slow(0);
  await select('legacy');
  await page.setViewportSize({width:390,height:844});
  for(const theme of ['glass','graphite','atelier','midnight']){
    await page.getByRole('combobox',{name:'Appearance',exact:true}).selectOption(theme);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),`${theme}: narrow setup does not overflow`);
    assert(await form.getByRole('button',{name:'Apply selection and test',exact:true}).count()===1,`${theme}: narrow setup retains its action`);
    await page.screenshot({animations:'disabled',path:`output/playwright/provider-setup/${theme}-narrow.png`,fullPage:true});
  }
  assert(errors.length===0,'No runtime, font-loading or console errors');
  return {passed:true,checks,errors,scope:'Synthetic API fixture only; no live provider settings or inference'};
}
