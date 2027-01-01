// The setting "Live reden" (web/src/live-setup.tsx): saved with its own key, allowed for the named recipient and
// withdrawn again. Same synthetic fixture page as the connection check; no provider, no sound.
async page => {
  const errors=[];
  const assert=(value,label)=>{if(!value)throw Error(label);};
  page.on('pageerror',error=>errors.push(error.message));
  await page.addInitScript(()=>{localStorage.setItem('lumen-language','de');localStorage.setItem('lumen-appearance','graphite');});
  await page.setViewportSize({width:1280,height:1000});
  // The port of the synthetic settings fixture, as the connection check uses it.
  await page.goto('http://127.0.0.1:18791/tests/provider-setup.html');
  await page.getByRole('combobox',{name:'Fixture',exact:true}).selectOption('paid');
  await page.waitForFunction(()=>window.providerFixture.state().verified.length>0);
  const box=page.locator('details.connection-advanced').filter({has:page.locator('summary',{hasText:'Live reden'})});
  await box.locator('summary').click();
  assert(await box.getByRole('button',{name:'Erlauben',exact:true}).count()===0,'Nothing to allow before a connection is saved');
  assert(await box.locator('option[value=main]').count()===0,'The access of the conversation is not offered where the voice cannot use it');
  assert((await box.innerText()).includes('an OpenAI, auch was Lumen darin aus Mails oder dem Web gelesen hat'),'The recipient and what goes there are named');
  await box.getByLabel('API-Schlüssel der Stimme').fill('synthetic-key');
  await box.getByLabel('Sprachmodell').fill('gpt-live-1.2');
  await box.getByRole('button',{name:'Speichern',exact:true}).click();
  await box.getByRole('button',{name:'Erlauben',exact:true}).click();
  await box.getByRole('button',{name:'Erlaubnis zurücknehmen',exact:true}).waitFor();
  const sent=(await page.evaluate(()=>window.providerFixture.state())).calls.filter(call=>call.method==='PUT');
  assert(JSON.stringify(sent.map(call=>call.body))===JSON.stringify([{provider:'openai',base_url:'',api_key:'synthetic-key',model:'gpt-live-1.2'},{agree:true,provider:'openai',base_url:''}]),'Saved, then allowed for the recipient shown');
  for(const width of [1280,390]){
    await page.setViewportSize({width,height:1000});
    for(const theme of ['glass','graphite','atelier','midnight']){
      await page.getByRole('combobox',{name:'Darstellung',exact:true}).selectOption(theme);
      await page.getByRole('combobox',{name:'Darstellung',exact:true}).blur();
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),`${theme} ${width}: nothing overflows`);
      await page.locator('.settings-page').screenshot({animations:'disabled',path:`output/playwright/live-setup/${theme}-${width}.png`});
    }
  }
  assert(errors.length===0,errors.join('; '));
}
