async page => {
  // "Lokales Modell" on one of her own computers, reached through Lumen Desktop: the first choice where one offers its
  // model, without address and key; without one only the address, and the guide says where the tick is. Synthetic
  // fixture only (tests/provider-setup.tsx).
  const origin=new URL(page.url()).origin;
  if(origin!=='http://127.0.0.1:18791')throw Error('Private synthetic fixture only');
  const checks=[],errors=[];
  const assert=(value,label)=>{checks.push(label);if(!value)throw Error(label);};
  page.on('pageerror',error=>errors.push(error.message));
  await page.addInitScript(()=>{localStorage.setItem('lumen-language','de');});
  const setup=page.locator('.connection-setup'),form=setup.locator('form').first();
  const state=()=>page.evaluate(()=>window.providerFixture.state());
  const calls=async path=>(await state()).calls.filter(call=>call.path===path);
  const address=form.getByLabel('Adresse des Rechners mit dem Modell',{exact:true});
  const place=form.getByRole('combobox',{name:'Wo läuft das Modell?',exact:true});
  const key=form.getByLabel('API-Schlüssel · optional',{exact:true});
  const models=form.getByRole('combobox',{name:'Modell',exact:true});
  const apply=form.locator('button.primary[type=submit]');
  const fits=()=>page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth);
  const away='Dein Rechner ist gerade nicht erreichbar. Ist er an, sieh in Lumen Desktop unter „Befehle auf diesem Rechner“ nach dem Haken für das KI-Modell.';
  // What is said about her computer stands under its choice, in a region that is there before it says anything.
  const said=form.locator('label:has(select) + [aria-live=polite]');
  const study='0f3c2a4e-1111-4222-8333-444455556666';
  const computers=[{device:study,name:'Arbeitszimmer',reachable:true}];
  let theme;
  const shot=name=>page.screenshot({animations:'disabled',fullPage:true,path:`output/playwright/computer-model/${name}-${theme}.png`});
  const open=async (width,offered)=>{
    await page.setViewportSize({width,height:1000});
    await page.goto(origin+'/tests/provider-setup.html');
    await page.waitForFunction(()=>window.providerFixture.state().verified.length>0);
    // The page reads the computers again when she comes back to it.
    await page.evaluate(value=>{window.providerFixture.offers(value);window.providerFixture.select('empty');},offered);
    await page.waitForFunction(()=>window.providerFixture.state().verified.length>0);
    await form.getByRole('combobox',{name:'Anbieter',exact:true}).selectOption({label:'Lokales Modell'});
  };
  for(theme of ['atelier','graphite']){
    await page.addInitScript(value=>localStorage.setItem('lumen-appearance',value),theme);
    for(const width of [1280,390]){
      // No computer offers its model: the address as before, and where the tick is.
      await open(width,[]);
      assert(await address.isVisible()&&await place.count()===0,`${theme} ${width}: only the address without a computer`);
      await form.locator('.own-model-guide summary').click();
      const guide=await form.locator('.own-model-guide').innerText();
      assert(guide.includes('„Befehle auf diesem Rechner“')&&guide.includes('„Lumen darf das KI-Modell dieses Rechners benutzen“'),`${theme} ${width}: the guide names the tick`);
      assert(guide.includes('eine Minute')&&guide.includes('Fehlt der Haken, aktualisiere Lumen Desktop.'),`${theme} ${width}: how long it takes, and an old Lumen Desktop`);
      assert(await fits(),`${theme} ${width}: nothing sticks out`);
      await shot(`ohne-${width}`);
      // She sets the tick and comes back to the open page: the computer is there, what she has typed stays.
      await address.fill('192.168.1.20');
      await page.evaluate(value=>{window.providerFixture.offers(value);window.dispatchEvent(new Event('focus'));},computers);
      await place.waitFor();
      assert(await address.inputValue()==='192.168.1.20'&&await place.inputValue()==='',`${theme} ${width}: offered on the open page`);

      // One offers it: it is chosen at once, nothing to type, its models by themselves.
      await open(width,computers);
      assert(await place.inputValue()===`desktop://${study}`,`${theme} ${width}: the computer is the first choice`);
      assert((await place.locator('option').allInnerTexts()).join('|')==='Auf Arbeitszimmer, über Lumen Desktop|Unter einer Adresse',`${theme} ${width}: the two places`);
      assert(await address.count()===0&&await key.count()===0,`${theme} ${width}: no address and no key`);
      assert(await said.count()===1&&await said.innerText()==='',`${theme} ${width}: the region for its errors is there from the start`);
      await models.locator('option',{hasText:'Fixture model · zero cost'}).waitFor({state:'attached'});
      assert((await calls('/api/provider/models')).at(-1).body.base_url===`desktop://${study}`,`${theme} ${width}: its models are asked for`);
      await models.selectOption('local/fixture-zero');
      await apply.click();
      await setup.getByText('Bereit. Fixture model hat geantwortet.',{exact:true}).waitFor();
      const sent=(await calls('/api/provider/setup')).at(-1).body;
      assert(sent.provider==='local'&&sent.base_url===`desktop://${study}`&&sent.api_key==='',`${theme} ${width}: saved as her computer`);
      assert(await setup.getByText('Serververwaltung',{exact:false}).count()===0,`${theme} ${width}: no approval of the administration`);
      assert(await fits(),`${theme} ${width}: the form with the computer fits`);
      await shot(`rechner-${width}`);

      // The replacement and the image model: the same choice.
      for(const [part,word] of [['fallback','Ersatzmodell prüfen und speichern'],['vision','Bildmodell prüfen und speichern']]){
        const box=setup.locator('details.connection-advanced').filter({has:page.locator(`input[list=${part}-models]`)});
        await box.locator('summary').click();
        await box.locator('select').first().selectOption({label:'Lokales Modell'});
        const where=box.getByRole('combobox',{name:'Wo läuft das Modell?',exact:true});
        assert(await where.inputValue()===`desktop://${study}`&&await box.locator('input[inputmode=url]').count()===0&&await box.locator('input[type=password]').count()===0,`${theme} ${width}: ${part}: her computer without address and key`);
        await box.locator(`input[list=${part}-models]`).fill('local/fixture-spare');
        await box.getByRole('button',{name:word,exact:true}).click();
        await box.getByText('Auf Arbeitszimmer, über Lumen Desktop',{exact:false}).first().waitFor();
        assert((await calls(`/api/provider/${part}`)).at(-1).body.base_url===`desktop://${study}`,`${theme} ${width}: ${part}: saved as her computer`);
      }
      assert(!(await setup.innerText()).includes('desktop://'),`${theme} ${width}: the computer is named, not its address`);
      assert(await fits(),`${theme} ${width}: the two forms fit`);
      await shot(`ersatz-${width}`);

      // Another place: the address field comes back, empty.
      await place.selectOption({label:'Unter einer Adresse'});
      assert(await address.isVisible()&&await address.inputValue()===''&&await key.isVisible(),`${theme} ${width}: an address again`);

      // It sleeps, and then it is not paired any more: each said in words, without an approval.
      await page.evaluate(value=>window.providerFixture.offers(value),[{...computers[0],reachable:false}]);
      await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
      await place.selectOption({label:'Auf Arbeitszimmer, über Lumen Desktop · gerade nicht erreichbar'});
      await said.getByText(away,{exact:true}).waitFor();
      await page.evaluate(()=>{window.providerFixture.offers([]);window.providerFixture.withdraw();window.dispatchEvent(new Event('focus'));});
      await setup.getByText('Dieser Rechner ist nicht mehr verbunden. Wähle unter „KI und Modelle“ neu.',{exact:true}).first().waitFor();
      assert(await setup.getByText('Serververwaltung',{exact:false}).count()===0&&await setup.locator('.connection-badge').innerText()==='Rechner nicht verbunden',`${theme} ${width}: not paired any more`);
      assert(await fits(),`${theme} ${width}: that fits too`);
      await shot(`getrennt-${width}`);
    }
  }
  // English.
  theme='graphite';
  await open(1280,computers);
  await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('en');
  const where=setup.getByRole('combobox',{name:'Where does the model run?',exact:true});
  await where.waitFor();
  const places=(await where.locator('option').allInnerTexts()).join('|');
  assert(places==='On Arbeitszimmer, through Lumen Desktop|At an address','English places: '+places);
  assert(errors.length===0,'No page errors: '+errors.join('; '));
  return `${checks.length} Prüfungen`;
}
