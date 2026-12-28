async page => {
  // "Lokales Modell": the address as a person writes it, the approval directly under it, the models by themselves, and
  // what stands in the way of the model, for the administration and for anyone else. Synthetic fixture only
  // (tests/provider-setup.tsx).
  const origin=new URL(page.url()).origin;
  if(origin!=='http://127.0.0.1:18791')throw Error('Private synthetic fixture only');
  const checks=[],errors=[];
  const assert=(value,label)=>{checks.push(label);if(!value)throw Error(label);};
  page.on('pageerror',error=>errors.push(error.message));
  await page.addInitScript(()=>{localStorage.setItem('lumen-language','de');localStorage.setItem('lumen-appearance','graphite');});
  const setup=page.locator('.connection-setup'),form=setup.locator('form').first();
  const state=()=>page.evaluate(()=>window.providerFixture.state());
  const calls=async path=>(await state()).calls.filter(call=>call.path===path);
  const address=form.getByLabel('Adresse des Rechners mit dem Modell',{exact:true});
  const note=form.locator('.connection-note').filter({hasText:'unverschlüsselt'});
  const models=form.getByRole('combobox',{name:'Modell',exact:true});
  const apply=form.locator('button.primary[type=submit]');
  const fits=()=>page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth);
  const shot=name=>page.screenshot({animations:'disabled',fullPage:true,path:`output/playwright/local-model/${name}.png`});
  const open=async (query,width)=>{
    await page.setViewportSize({width,height:1000});
    await page.goto(origin+'/tests/provider-setup.html'+query);
    await page.waitForFunction(()=>window.providerFixture.state().verified.length>0);
    await form.getByRole('combobox',{name:'Anbieter',exact:true}).selectOption({label:'Lokales Modell'});
  };

  for(const width of [1280,390]){
    // The administration.
    await open('?admin=1',width);
    const key=form.getByLabel('API-Schlüssel · optional',{exact:true});
    assert(await address.isVisible()&&await key.isVisible()&&!await key.evaluate(node=>node.required),`${width}: the address is there at once, the key optional`);
    assert((await address.boundingBox()).y<(await key.boundingBox()).y,`${width}: the address stands before the key`);
    assert(await form.getByRole('button',{name:'Erweitert öffnen'}).count()===0&&!await form.getByLabel('Eigene API-Adresse · optional',{exact:true}).count(),`${width}: one address field`);
    const guide=form.locator('.own-model-guide');
    assert(await guide.locator('p').first().isHidden(),`${width}: the guide is closed`);
    await guide.locator('summary').click();
    assert(await guide.locator('p').count()===4&&await guide.locator('p').last().isVisible(),`${width}: four sentences`);
    assert(/Arch Linux.*CachyOS.*KDE Plasma.*Browser/s.test(await guide.innerText()),'Desktop requirements and browser alternative');
    const programs=await guide.locator('li').allInnerTexts();
    assert(programs.length===4&&['11434','1234','9931','8000'].every((port,i)=>programs[i].includes(port))&&programs[0].includes('OLLAMA_HOST=0.0.0.0'),`${width}: each program with its switch and port`);
    // Typing mistakes are said under the field and not sent.
    for(const mistake of ['http//192.168.1.20','192,168,1,20','192.168.1.20:']){
      await address.fill(mistake);await address.press('Tab');
      await form.locator('#local-address-state',{hasText:'sieht nicht wie eine Adresse aus'}).waitFor();
      assert(await address.inputValue()===mistake&&await address.getAttribute('aria-invalid')==='true',`${width}: ${mistake} stays as written`);
    }
    await apply.click();
    await form.getByRole('button',{name:'Modelle laden',exact:true}).click();
    assert((await calls('/api/provider/models')).length===0&&(await calls('/api/provider/setup')).length===0,`${width}: no nonsense address is sent`);
    assert(await form.locator('#local-address-state').getAttribute('aria-live')==='polite'&&await address.getAttribute('aria-describedby')==='local-address-state',`${width}: said to who cannot see it`);
    await address.fill('192.168.1.20');
    assert((await calls('/api/provider/models')).length===0,`${width}: nothing is asked while she types`);
    await page.keyboard.press('Tab');
    await note.waitFor();
    assert(await address.inputValue()==='http://192.168.1.20:11434/v1',`${width}: the field shows the whole address`);
    assert((await calls('/api/provider/models')).at(-1).body.base_url==='http://192.168.1.20:11434/v1',`${width}: asked at the whole address`);
    assert((await note.locator('strong').innerText()).includes('http://192.168.1.20:11434'),`${width}: the note names the address`);
    const under=await note.boundingBox(),field=await address.boundingBox();
    assert(under.y>field.y&&under.y-(field.y+field.height)<40,`${width}: the approval stands directly under the address`);
    assert(await fits(),`${width}: nothing sticks out`);
    await shot(`admin-note-${width}`);
    await note.getByRole('button',{name:'Unverschlüsselt erlauben',exact:true}).click();
    await models.locator('option',{hasText:'Fixture model · zero cost'}).waitFor({state:'attached'});
    assert((await calls('/api/services/origins')).some(call=>call.method==='POST'&&call.body.origin==='http://192.168.1.20:11434'&&call.body.allow_plaintext===true),`${width}: the existing approval, this one address`);
    assert(await note.count()===0,`${width}: the note is gone, the models are there by themselves`);
    await page.waitForFunction(()=>document.activeElement?.getAttribute('aria-label')==='Modell');
    // The check: the model is being loaded, then what stands in its way.
    await page.evaluate(()=>{window.providerFixture.slow(700);window.providerFixture.learns({window:4096,needed:24000,program:'ollama',tools:false});});
    await models.selectOption('local/fixture-zero');
    await apply.click();
    await setup.getByText('Das Modell wird gerade geladen; beim ersten Mal kann das einige Minuten dauern.',{exact:false}).waitFor();
    await setup.getByText('Verbunden, aber noch nicht für alles brauchbar. Fixture model hat geantwortet.',{exact:true}).waitFor();
    assert((await calls('/api/provider/setup')).at(-1).body.provider==='local',`${width}: saved as the local model`);
    const small=setup.locator('.connection-note',{hasText:'zu klein'}),tools=setup.locator('.connection-note',{hasText:'benutzt keine Werkzeuge'});
    const said=await small.innerText();
    assert(said.includes('Es liest auf einmal nur 4096 Token (Wortstücke).')&&said.includes('32768')&&!said.includes('24000')&&said.includes('OLLAMA_CONTEXT_LENGTH=32768')&&said.includes('Klick danach auf „Auswahl übernehmen und testen“.'),`${width}: too small, one number, with the handle of Ollama`);
    assert((await small.boundingBox()).y>(await apply.boundingBox()).y,`${width}: said where the result of the check appears`);
    assert((await tools.innerText()).includes('Fragen beantwortet es, Aufträge wahrscheinlich nicht.'),`${width}: no tool call, said as it is`);
    assert(await apply.isEnabled()&&await setup.locator('.connection-badge').innerText()==='Antwort geprüft',`${width}: nothing is forbidden`);
    assert(await setup.locator('.connection-feedback.healthy').count()===0,`${width}: not reported as all well`);
    assert(await setup.locator('.current-connection').innerText().then(text=>text.includes('Lokales Modell')),`${width}: named as the local model`);
    assert(await fits(),`${width}: the notes fit`);
    await shot(`admin-notes-${width}`);
    // A model that takes no tools at all, and one with nothing to say.
    await page.evaluate(()=>{window.providerFixture.slow(0);window.providerFixture.learns({window:65536,needed:24000,program:'vllm',tools:'refused'});});
    await apply.click();
    await setup.locator('.connection-note',{hasText:'nimmt keine Werkzeuge an'}).waitFor();
    assert((await setup.locator('.connection-note',{hasText:'nimmt keine Werkzeuge an'}).innerText()).includes('--enable-auto-tool-choice')&&await small.count()===0,`${width}: refused tools, with the handle of vLLM`);
    assert(await setup.locator('.connection-badge').innerText()==='Nimmt keine Werkzeuge an'&&await setup.locator('.connection-badge.verified').count()===0,`${width}: the badge says it too`);
    await page.evaluate(()=>window.providerFixture.learns({window:65536,needed:24000,program:'vllm',tools:true}));
    await apply.click();
    await setup.locator('.connection-note',{hasText:'Werkzeuge'}).waitFor({state:'detached'});
    assert(await setup.locator('.connection-note').count()===0,`${width}: nothing in the way, nothing said`);
    await setup.getByText('Bereit. Fixture model hat geantwortet.',{exact:true}).waitFor();

    // What her program's list says instead of models is said under the address.
    for(const [kind,sentence] of [['off','Unter dieser Adresse antwortet niemand.'],['empty','Dein Programm hat noch kein Modell.']]){
      await page.evaluate(value=>window.providerFixture.lists(value),kind);
      await form.getByRole('button',{name:'Modelle laden',exact:true}).click();
      await form.locator('#local-address-state').getByText(sentence,{exact:false}).waitFor();
    }
    await page.evaluate(()=>window.providerFixture.lists());

    // The replacement model: the same choice, address and approval.
    const spare=setup.locator('details.connection-advanced').filter({has:page.locator('input[list=fallback-models]')});
    await spare.locator('summary').click();
    await spare.locator('select').first().selectOption({label:'Lokales Modell'});
    const other=spare.getByLabel('API-Adresse des Ersatzmodells',{exact:true});
    await other.fill('rechner:1234');
    await spare.getByRole('button',{name:'Modelle laden',exact:true}).click();
    const asked=spare.locator('.connection-note');
    await asked.waitFor();
    assert(await other.inputValue()==='http://rechner:1234/v1'&&(await asked.innerText()).includes('http://rechner:1234'),`${width}: replacement: whole address, approval under it`);
    await asked.getByRole('button',{name:'Unverschlüsselt erlauben',exact:true}).click();
    await spare.locator('datalist option').first().waitFor({state:'attached'});
    assert(await asked.count()===0&&(await calls('/api/provider/fallback/models')).length===2,`${width}: replacement: the models by themselves`);
    assert(await spare.getByLabel('API-Schlüssel · optional').getAttribute('placeholder')==='Nur falls dein Programm einen verlangt',`${width}: replacement: the key is optional`);
    // Its window is judged, with the button of this form; the image model's is not, it does no tasks.
    await page.evaluate(()=>window.providerFixture.learns({window:4096,needed:24000,program:'llamacpp',tools:true}));
    await spare.locator('input[list=fallback-models]').fill('local/fixture-spare');
    await spare.getByRole('button',{name:'Ersatzmodell prüfen und speichern',exact:true}).click();
    const tight=spare.locator('.connection-note',{hasText:'zu klein'});
    await tight.waitFor();
    assert((await tight.innerText()).includes('-np 1 -c 32768')&&(await tight.innerText()).includes('„Ersatzmodell prüfen und speichern“'),`${width}: replacement: its own window and button`);
    // What the server refuses to allow is said where she asked.
    await other.fill('169.254.1.1:1234');
    await spare.getByRole('button',{name:'Modelle laden',exact:true}).click();
    await asked.filter({hasText:'unverschlüsselt'}).getByRole('button',{name:'Unverschlüsselt erlauben',exact:true}).click();
    const under_spare=spare.locator('#fallback-address-state');
    await under_spare.getByRole('alert').filter({hasText:'Nimm die Netzadresse des Rechners.'}).waitFor();
    assert(await fits(),`${width}: the refusal fits`);
    // localhost is nobody's to allow: it is the Lumen server itself.
    await other.fill('localhost');
    await spare.getByRole('button',{name:'Modelle laden',exact:true}).click();
    await under_spare.getByText('localhost meint den Lumen-Server selbst.',{exact:false}).waitFor();
    assert(await under_spare.getByRole('button').count()===0,`${width}: no button for localhost`);

    // The image model does no tasks: a small window is nothing to warn of.
    const sight=setup.locator('details.connection-advanced').filter({has:page.locator('input[list=vision-models]')});
    await sight.locator('summary').click();
    await sight.locator('select').first().selectOption({label:'Lokales Modell'});
    await sight.locator('input[inputmode=url]').fill('rechner:1234');
    await sight.locator('input[list=vision-models]').fill('local/fixture-eye');
    await sight.getByRole('button',{name:'Bildmodell prüfen und speichern',exact:true}).click();
    await sight.getByText('Bildprüfung bestanden.',{exact:false}).waitFor();
    assert((await calls('/api/provider/vision')).at(-1).body.base_url==='http://rechner:1234/v1'&&await sight.locator('.connection-note').count()===0,`${width}: the image model gets no word about a window`);

    // Enter in the address field: the check says what is missing, and the click on the approval is not lost.
    await open('?admin=1',width);
    await address.fill('10.0.0.7:8000');
    await address.press('Enter');
    await note.waitFor();
    assert((await calls('/api/provider/setup')).at(-1).body.base_url==='http://10.0.0.7:8000/v1',`${width}: Enter sends the whole address`);
    await address.focus();
    await note.getByRole('button',{name:'Unverschlüsselt erlauben',exact:true}).click();
    await models.locator('option',{hasText:'Fixture model · zero cost'}).waitFor({state:'attached'});
    assert((await calls('/api/services/origins')).some(call=>call.method==='POST'&&call.body.origin==='http://10.0.0.7:8000'),`${width}: approved after Enter`);

    // Anyone else reads whom to ask for what.
    await open('',width);
    await address.fill('192.168.1.20');
    await page.keyboard.press('Tab');
    const hint=form.getByText('Bitte die Serververwaltung bitten, die Adresse freizugeben.',{exact:false});
    await hint.waitFor();
    assert(await hint.count()===1&&(await hint.innerText()).includes('http://192.168.1.20:11434')&&(await hint.innerText()).includes('Danach hier auf „Modelle laden“.'),`${width}: one sentence, with the address and the next step`);
    assert(await form.getByRole('button',{name:/erlauben/}).count()===0&&await fits(),`${width}: no button that is not hers`);
    await shot(`person-${width}`);
    // The administration has allowed it meanwhile: coming back to the page is enough, and so is leaving the field.
    await page.evaluate(()=>window.providerFixture.permit('http://192.168.1.20:11434'));
    await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
    await models.locator('option',{hasText:'Fixture model · zero cost'}).waitFor({state:'attached'});
    assert(await hint.count()===0,`${width}: asked again on coming back`);
    await page.evaluate(()=>window.providerFixture.forget('http://192.168.1.20:11434'));
    await form.getByRole('button',{name:'Modelle laden',exact:true}).click();
    await hint.waitFor();
    await page.evaluate(()=>window.providerFixture.permit('http://192.168.1.20:11434'));
    await address.focus();await page.keyboard.press('Tab');
    await hint.waitFor({state:'detached'});
    assert((await calls('/api/provider/models')).at(-1).body.base_url==='http://192.168.1.20:11434/v1',`${width}: asked again on leaving the field`);
    // localhost: no asking the administration for it.
    await address.fill('localhost:1234');await address.press('Tab');
    await form.getByText('localhost meint den Lumen-Server selbst.',{exact:false}).waitFor();
    assert(await hint.count()===0,`${width}: localhost is not the administration's to allow`);
  }

  // English.
  await open('?admin=1',1280);
  await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('en');
  await setup.getByLabel('Address of the computer with the model',{exact:true}).waitFor();
  await form.locator('.own-model-guide summary').click();
  assert((await form.locator('.own-model-guide').innerText()).includes('Anyone on your home network can use a program opened this way'),'English guide');
  assert(await form.getByLabel('API key · optional',{exact:true}).count()===1,'English key label');
  assert(errors.length===0,'No page errors: '+errors.join('; '));
  return `${checks.length} Prüfungen`;
}
