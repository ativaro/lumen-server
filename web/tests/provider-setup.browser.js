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

  await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('en');
  await select('legacy');
  await setup.getByText('Not connected',{exact:true}).waitFor();
  assert((await setup.innerText()).includes('Connect your provider to use this model.'),'Inactive saved connection is translated into English');
  await form.getByRole('button',{name:'Load models',exact:true}).click();
  await setup.getByText('Anonymous OpenCode access is currently disabled.',{exact:false}).waitFor();
  assert(!(await state()).verified.some(Boolean),'Disabled anonymous preview never reports a verified connection');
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
