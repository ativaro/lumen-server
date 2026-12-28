// The replacement model (PUT /provider/fallback): one field beside the model choice, off unless the person sets it.
// Same synthetic fixture page as the connection check; no provider, no inference.
async page => {
  const origin=new URL(page.url()).origin;
  if(origin!=='http://127.0.0.1:18791')throw Error('Private synthetic fixture only');
  const checks=[],errors=[];
  const assert=(value,label)=>{checks.push({label,passed:!!value});if(!value)throw Error(label);};
  page.on('pageerror',error=>errors.push(error.message));
  page.on('console',message=>{if(message.type()==='error')errors.push(message.text());});
  await page.addInitScript(()=>{localStorage.setItem('lumen-language','de');localStorage.setItem('lumen-appearance','graphite');});
  await page.setViewportSize({width:1440,height:1000});
  await page.goto(origin+'/tests/provider-setup.html');
  const state=()=>page.evaluate(()=>window.providerFixture.state());
  await page.getByRole('combobox',{name:'Fixture',exact:true}).selectOption('paid');
  await page.waitForFunction(()=>window.providerFixture.state().verified.length>0);
  const box=page.locator('.connection-setup details.connection-advanced').filter({has:page.locator('input[list=fallback-models]')});
  const summary=box.locator('summary');
  assert((await summary.innerText()).includes('Kein Ersatz'),'Off unless she sets it');
  await summary.focus();
  await page.keyboard.press('Enter');
  assert((await box.innerText()).includes('Dann gehen die Inhalte des Auftrags an seinen Anbieter.'),'It says where the content goes');
  const model=box.locator('input[list=fallback-models]'),apply=box.locator('button.primary[type=submit]');
  await model.fill('fixture-spare');
  await apply.click();
  await box.getByText('Ersatzmodell gespeichert.',{exact:true}).waitFor();
  const sent=(await state()).calls.filter(call=>call.path==='/api/provider/fallback').at(-1);
  assert(sent.method==='PUT'&&sent.body.use_main===true&&sent.body.model==='fixture-spare','With the access of the conversation only the model is named');
  assert((await summary.innerText()).includes('opencode/fixture-spare'),'The summary names the chosen replacement');
  for(const [language,title] of [['de','Ersatzmodell'],['en','Replacement model']]){
    await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption(language);
    await box.getByText(language==='de'?/mehrere kurze Testanfragen/:/several short test requests/).waitFor();
    for(const theme of ['graphite','atelier']){
      await page.getByRole('combobox',{name:language==='de'?'Darstellung':'Appearance',exact:true}).selectOption(theme);
      await page.evaluate(()=>document.fonts.ready);
      for(const width of [1440,390]){
        await page.setViewportSize({width,height:width===390?844:1000});
        await summary.scrollIntoViewIfNeeded();
        assert((await summary.innerText()).includes(title)&&await apply.isVisible()&&await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),`${language} ${theme} ${width}: named, reachable, no overflow`);
        await page.screenshot({animations:'disabled',path:`output/playwright/provider-fallback/${language}-${theme}-${width}.png`,fullPage:true});
      }
      await page.setViewportSize({width:1440,height:1000});
    }
  }
  await box.getByRole('button',{name:'Remove replacement',exact:true}).click();
  await box.getByText('Replacement model removed.',{exact:true}).waitFor();
  assert((await summary.innerText()).includes('No replacement')&&(await state()).current.fallback.configured===false,'Removed again');
  assert(errors.length===0,'No runtime, font-loading or console errors');
  return {passed:true,checks,errors,scope:'Synthetic API fixture only; no live provider settings or inference'};
}
