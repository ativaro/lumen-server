async page => {
  // The saved connection of a provider address the administration withdrew: not green, said in words, and it follows
  // an approval or a withdrawal on the same page. A changed address clears the old error. The approval is offered in one
  // place, directly under the refusal, for the connection, the replacement and the image model alike; the confirmation
  // of an unencrypted address is one calm area. Synthetic fixture only (tests/provider-setup.tsx with ?admin=1).
  const origin=new URL(page.url()).origin;
  if(origin!=='http://127.0.0.1:18791')throw Error('Private synthetic fixture only');
  const checks=[],errors=[];
  const assert=(value,label)=>{checks.push(label);if(!value)throw Error(label);};
  const NOT_APPROVED='Diese Anbieteradresse ist nicht von der Serververwaltung freigegeben.';
  page.on('pageerror',error=>errors.push(error.message));
  page.on('console',message=>{if(message.type()==='error'&&!message.location().url.endsWith('/favicon.ico'))errors.push(message.text()+' '+message.location().url);});
  page.on('dialog',dialog=>void dialog.accept());
  await page.addInitScript(()=>{localStorage.setItem('lumen-language','de');localStorage.setItem('lumen-appearance','graphite');});
  await page.setViewportSize({width:1280,height:1000});
  await page.goto(origin+'/tests/provider-setup.html?admin=1');
  const setup=page.locator('.connection-setup'),form=setup.locator('form').first();
  const state=()=>page.evaluate(()=>window.providerFixture.state());
  const badge=()=>setup.locator('.connection-badge').innerText();
  const dotOffline=()=>setup.locator('.current-connection .dot').evaluate(node=>node.classList.contains('offline'));
  const choose=async scenario=>{
    await page.getByRole('combobox',{name:'Fixture',exact:true}).selectOption(scenario);
    await page.waitForFunction(()=>window.providerFixture.state().verified.length>0);
  };
  const theme=name=>page.getByRole('combobox',{name:/Darstellung|Appearance/}).selectOption(name);
  const fits=()=>page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth);
  const count=(text)=>setup.getByText(text,{exact:true}).count();
  // What can be pressed to allow an address, without the field under "Erweitert" that allows one for others.
  const offers=()=>setup.getByRole('button',{name:/^(Diese Anbieteradresse erlauben|Unverschlüsselt erlauben)$/}).evaluateAll(buttons=>buttons.filter(button=>!button.closest('.connection-origin')).length);
  const offerUnder=async(sentence,when)=>{
    assert(await offers()===1,`${when}: one approval: ${await offers()}`);
    const said=await sentence.boundingBox(),offer=await setup.locator('.connection-note').boundingBox();
    assert(offer.y>=said.y+said.height&&offer.y-(said.y+said.height)<60,`${when}: directly under the refusal: ${offer.y-said.y-said.height}`);
  };
  const sentence=setup.getByText(NOT_APPROVED,{exact:true});
  const load=form.getByRole('button',{name:'Modelle laden',exact:true}),test=form.getByRole('button',{name:'Auswahl übernehmen und testen',exact:true});

  // 1. A withdrawn address: not green, not "Antwort geprüft", the sentence once, and the approval under it.
  await choose('withdrawn');
  await setup.getByText(NOT_APPROVED,{exact:true}).waitFor();
  assert(await badge()==='Adresse nicht freigegeben','The badge says the address is not approved: '+await badge());
  assert(await dotOffline(),'The dot of the saved connection is not green');
  assert((await state()).verified.at(-1)===false,'The page does not report a working connection');
  assert(await count(NOT_APPROVED)===1,'One sentence, once: '+await count(NOT_APPROVED));
  await offerUnder(sentence,'On loading');
  assert(await setup.getByRole('button',{name:'Erweitert öffnen'}).count()===0&&!(await setup.innerText()).includes('unter „Erweitert“'),'Nobody is sent to "Erweitert"');
  await page.locator('.settings-layout').screenshot({animations:'disabled',path:'output/playwright/provider-approval/withdrawn-graphite.png'});

  // 2. A refused check: the sentence once, under it the one approval.
  await test.click();
  await setup.getByRole('alert').waitFor();
  assert((await setup.getByRole('alert').innerText()).trim()===NOT_APPROVED,'The check says the one sentence');
  assert(await count(NOT_APPROVED)===1,'After the refused check the sentence stands once: '+await count(NOT_APPROVED));
  await offerUnder(setup.getByRole('alert'),'After the refused check');
  // "Modelle laden" asks anew: what the refused check said is gone.
  await load.click();
  await setup.getByRole('alert').waitFor({state:'detached'});
  await sentence.waitFor();
  await offerUnder(sentence,'After "Modelle laden"');
  // An old error does not stay when the address changes (F1): the saved connection says it, once.
  await test.click();
  await setup.getByRole('alert').waitFor();
  await form.getByLabel('API-Adresse · optional',{exact:true}).fill('ftp://x/v1');
  assert(await setup.getByRole('alert').count()===0,'Changing the address clears the old error box');
  assert(await count(NOT_APPROVED)===1&&await badge()==='Adresse nicht freigegeben','The saved connection still says it is not approved, once');
  await offerUnder(sentence,'Of the saved connection');

  // 3. The field under "Erweitert" allows an address for others, it does not repeat the one of the form. The approval at
  // the refusal turns the card without a reload; its confirmation is one area.
  await choose('withdrawn');
  await sentence.waitFor();
  await setup.locator('summary',{hasText:'Erweitert'}).click();
  assert(await setup.getByLabel('Adresse, die erlaubt wird',{exact:true}).inputValue()===''&&await offers()===1,'"Erweitert" offers the address of the form no second time');
  const note=setup.locator('.connection-note');
  await note.waitFor();
  const box=await note.evaluate(node=>{const style=getComputedStyle(node);return {display:style.display,border:style.borderTopWidth,top:style.paddingTop,left:style.paddingLeft,radius:style.borderTopLeftRadius,fill:style.backgroundColor,gap:style.columnGap,clear:getComputedStyle(node.parentElement).backgroundColor,symbols:node.querySelectorAll(':scope > svg').length,title:node.querySelector('strong')?.textContent,muted:getComputedStyle(node.querySelector('p')).color!==getComputedStyle(node.querySelector('strong')).color};});
  assert(box.display==='flex'&&box.border==='1px'&&box.top==='12px'&&box.left==='16px'&&box.gap==='12px'&&box.radius!=='0px'&&box.fill!=='rgba(0, 0, 0, 0)'&&box.fill!==box.clear,'The note is one area with the panel tokens: '+JSON.stringify(box));
  assert(box.symbols===1&&box.title.startsWith('Diese Verbindung ist unverschlüsselt:')&&box.title.includes('http://10.0.0.5:11434')&&box.muted,'Like the Panorama info area: a symbol, a title with the address, a muted text: '+JSON.stringify(box));
  assert((await note.innerText()).includes('Diese Verbindung ist unverschlüsselt:')&&await note.getByRole('button').count()===1,'The note names the address and has one action');
  for(const name of ['glass','graphite','atelier','midnight']){
    await theme(name);
    await page.evaluate(()=>document.fonts.ready);
    assert(await fits(),`${name}: no horizontal overflow`);
    await page.locator('.settings-layout').screenshot({animations:'disabled',path:`output/playwright/provider-approval/note-${name}-wide.png`});
  }
  await page.setViewportSize({width:375,height:900});
  for(const name of ['glass','graphite','atelier','midnight']){
    await theme(name);
    assert(await fits()&&await note.getByRole('button',{name:'Unverschlüsselt erlauben'}).isVisible(),`${name}: 375 px, nothing cut off`);
    await note.scrollIntoViewIfNeeded();
    await page.screenshot({animations:'disabled',path:`output/playwright/provider-approval/note-${name}-375.png`});
  }
  await page.setViewportSize({width:1280,height:1000});
  await theme('graphite');
  await note.getByRole('button',{name:'Unverschlüsselt erlauben',exact:true}).click();
  await page.waitForFunction(()=>document.querySelector('.connection-badge')?.textContent==='Antwort geprüft');
  assert(!await dotOffline()&&(await state()).verified.at(-1)===true,'After the approval the connection shows as working at once');
  assert(await count(NOT_APPROVED)===0,'The sentence is gone');
  const ALLOWED='Anbieteradresse erlaubt. Du kannst die Verbindung jetzt prüfen.';
  assert(await count(ALLOWED)===1,'After the approval it says so: '+await count(ALLOWED));
  assert((await state()).calls.some(call=>call.path==='/api/services/origins'&&call.method==='POST'&&call.body.allow_plaintext===true&&call.body.origin==='http://10.0.0.5:11434'),'Approved as unencrypted, with its origin only');

  // 4. The administration withdraws it again on the same page: the card turns back without a reload.
  await setup.getByRole('button',{name:'Adresse sperren',exact:true}).click();
  await page.waitForFunction(()=>document.querySelector('.connection-badge')?.textContent==='Adresse nicht freigegeben');
  assert(await dotOffline()&&(await state()).verified.at(-1)===false&&await count(NOT_APPROVED)===1,'After the withdrawal it says so in words');
  await offerUnder(sentence,'After the withdrawal');
  assert(await count(ALLOWED)===0,'After the withdrawal the approval message does not stay next to it (F2)');

  // 4b. An address approved on this page that never became the saved connection (an approval itself is kept until it is withdrawn),
  // and withdrawn again: its message goes with it (G2).
  await choose('local');
  await setup.locator('summary',{hasText:'Erweitert'}).click();
  await setup.getByLabel('Adresse, die erlaubt wird',{exact:true}).fill('https://zweite.example/v1');
  await setup.getByRole('button',{name:'Diese Anbieteradresse erlauben',exact:true}).click();
  const SECOND='Anbieteradresse erlaubt: https://zweite.example';
  await setup.getByText(SECOND,{exact:true}).waitFor();
  assert(await badge()==='Antwort geprüft','The saved connection works while the second address is approved');
  const second=setup.locator('.list-row',{hasText:'https://zweite.example'});
  await second.getByRole('button',{name:'Adresse sperren',exact:true}).click();
  await second.waitFor({state:'detached'});
  // The row goes before the page has read its connection anew; the message goes after that.
  await setup.getByText(SECOND,{exact:true}).waitFor({state:'detached',timeout:5000}).catch(()=>{});
  assert(await count(SECOND)===0,'After the withdrawal of an address that was never saved its approval message does not stay (G2): '+await count(SECOND));
  assert(await badge()==='Antwort geprüft','The saved connection is not touched by it');

  // 4c. What the administration withdraws elsewhere shows on the open page of a person who is no administrator as soon as she
  // comes back to it, not only after a reload (F3).
  await page.goto(origin+'/tests/provider-setup.html');
  await choose('local');
  assert(await badge()==='Antwort geprüft','The page of a person who is no administrator shows the working connection');
  await page.evaluate(()=>window.providerFixture.withdraw());
  assert(await badge()==='Antwort geprüft','Nothing changes while nothing brings her back');
  await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
  await page.waitForFunction(()=>document.querySelector('.connection-badge')?.textContent==='Adresse nicht freigegeben');
  assert(await dotOffline()&&(await state()).verified.at(-1)===false&&await count(NOT_APPROVED)===1,'After she comes back the card says the address is not approved, once');
  const whom=setup.getByText('Bitte die Serververwaltung bitten, die Adresse freizugeben.',{exact:false});
  assert(await whom.count()===1&&await offers()===0&&!(await whom.innerText()).includes('Modelle laden'),'Whom to ask, once; the card rereads by itself and names no button there');
  // Refused on testing: the next step it names is all it takes once the address is allowed.
  await test.click();
  await setup.getByRole('alert').waitFor();
  await whom.filter({hasText:'Danach hier auf „Modelle laden“.'}).waitFor();
  assert(await whom.count()===1,'Whom to ask, once: '+await whom.count());
  await page.evaluate(()=>window.providerFixture.permit('https://local-models.test'));
  await load.click();
  await whom.waitFor({state:'detached'});
  await page.waitForFunction(()=>document.querySelector('.connection-badge')?.textContent==='Antwort geprüft');
  assert(await count(NOT_APPROVED)===0&&await setup.getByRole('alert').count()===0,'After "Modelle laden" nothing is refused any more');

  // 4d. A window that never loses the focus and is never left for another tab gets no event either: the page looks again by
  // itself now and then, so the withdrawal shows within about half a minute without a reload (F3). Fake clock, no focus event.
  await page.clock.install();
  await page.goto(origin+'/tests/provider-setup.html');
  await choose('local');
  assert(await badge()==='Antwort geprüft','The open page of a person who is no administrator shows the working connection');
  // What she is typing meanwhile stays: looking again that finds nothing new changes nothing on the page.
  const vision=page.locator('.connection-setup details.connection-advanced').filter({has:page.locator('input[list=vision-models]')}),imageModel=vision.locator('input[list=vision-models]'),key=form.getByLabel('API-Schlüssel',{exact:true});
  await vision.locator('summary').click();
  await imageModel.fill('gerade-getippt');
  await key.fill('gerade-getippt');
  const looked=()=>page.evaluate(()=>window.providerFixture.state().calls.filter(call=>call.path==='/api/provider'&&call.method==='GET').length);
  const before=await looked();
  await page.clock.runFor(31_000);
  await page.waitForFunction(count=>window.providerFixture.state().calls.filter(call=>call.path==='/api/provider'&&call.method==='GET').length>count,before,{timeout:5000});
  assert(await imageModel.inputValue()==='gerade-getippt'&&await key.inputValue()==='gerade-getippt','Looking again that finds the same does not wipe the image model or the key she is typing');
  assert(await badge()==='Antwort geprüft','Nothing changed on the server, nothing changes on the card');
  await page.evaluate(()=>window.providerFixture.withdraw());
  await page.clock.runFor(10_000);
  assert(await badge()==='Antwort geprüft','Ten seconds later it has not looked again yet');
  await page.clock.runFor(21_000);
  await page.waitForFunction(()=>document.querySelector('.connection-badge')?.textContent==='Adresse nicht freigegeben',null,{timeout:5000});
  assert(await dotOffline()&&(await state()).verified.at(-1)===false&&await count(NOT_APPROVED)===1,'Without a focus event, half a minute later the card says the address is not approved, once');

  // 5. English.
  await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('en');
  await setup.getByText('This provider address has not been approved by the server administrator.',{exact:true}).waitFor();
  assert(await badge()==='Address not approved','English badge');
  for(const old of ['no longer approved','nicht mehr freigegeben'])assert(!(await setup.innerText()).includes(old),'No second wording: '+old);

  // 6. One word for taking an address back, in English: the button, the question and what goes away all say "Block", the
  // opposite of "Allow", not "Lock" on the button and "Block" in the question.
  const asked=[];
  page.on('dialog',dialog=>asked.push(dialog.message()));
  await page.goto(origin+'/tests/provider-setup.html?admin=1');
  await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('en');
  await choose('local');
  await setup.locator('summary',{hasText:'Advanced'}).click();
  await setup.getByLabel('Address to allow',{exact:true}).fill('https://dritte.example/v1');
  await setup.getByRole('button',{name:'Allow this provider address',exact:true}).click();
  await setup.getByText('Provider address allowed: https://dritte.example',{exact:true}).waitFor();
  const third=setup.locator('.list-row',{hasText:'https://dritte.example'});
  assert(await third.getByRole('button',{name:'Lock',exact:true}).count()===0,'No "Lock" next to an address');
  await third.getByRole('button',{name:'Block address',exact:true}).click();
  await third.waitFor({state:'detached'});
  assert(asked.length===1&&asked[0]==='Block this provider address? Associated model requests will be stopped.','The question says the same word: '+asked.join('|'));
  await setup.getByText('Provider address allowed: https://dritte.example',{exact:true}).waitFor({state:'detached',timeout:5000}).catch(()=>{});
  assert(await count('Provider address allowed: https://dritte.example')===0,'The message goes with the address');

  // 7. The replacement and the image model: the approval stands at their refusal, and their models load by themselves.
  await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('de');
  const beside=list=>setup.locator('details.connection-advanced').filter({has:page.locator(`input[list=${list}]`)});
  const own=async(list,label,address)=>{
    const form=beside(list);
    if(!await form.getByRole('button',{name:'Modelle laden',exact:true}).isVisible())await form.locator('summary').click();
    await form.locator('select').first().selectOption('custom');
    await form.getByLabel(label,{exact:true}).fill(address);
    await form.getByRole('button',{name:'Modelle laden',exact:true}).click();
    await form.getByRole('alert').waitFor();
    return form;
  };
  await choose('paid');
  for(const [list,label,port] of [['fallback-models','API-Adresse des Ersatzmodells',1],['vision-models','API-Adresse für Bilder',2]]){
    const form=await own(list,label,`http://10.0.0.8:${port}/v1`);
    await offerUnder(form.getByRole('alert'),list);
    await form.getByLabel(label,{exact:true}).fill(`http://10.0.0.9:${port}/v1`);
    assert(await offers()===0&&await form.getByRole('alert').count()===0,`${list}: typing takes the refusal and its approval along`);
    await form.getByRole('button',{name:'Modelle laden',exact:true}).click();
    await form.getByRole('button',{name:'Unverschlüsselt erlauben',exact:true}).click();
    await form.locator('datalist option').first().waitFor({state:'attached'});
    assert(await offers()===0&&await form.getByRole('alert').count()===0,`${list}: allowed, and the models are there`);
  }
  // The access of the conversation, withdrawn: the card offers it above, the forms below do not repeat it.
  await choose('withdrawn');
  await sentence.waitFor();
  const spare=beside('fallback-models');
  await spare.locator('summary').click();
  await spare.getByRole('button',{name:'Modelle laden',exact:true}).click();
  await spare.getByRole('alert').waitFor();
  assert(await offers()===1&&await spare.locator('.connection-note').count()===0,'Offered once, not again in the form below');
  // An approval is one per origin: the same origin under another path is not offered a second time, and allowing it
  // above leaves nothing to allow below.
  await choose('paid');
  await form.getByRole('combobox',{name:'Anbieter',exact:true}).selectOption('custom');
  await form.getByLabel('API-Adresse · optional',{exact:true}).fill('http://10.0.0.8:7/v1');
  await load.click();
  await sentence.waitFor();
  const below=await own('fallback-models','API-Adresse des Ersatzmodells','http://10.0.0.8:7/api');
  assert(await offers()===1,'One origin, one approval: '+await offers());
  await setup.getByRole('button',{name:'Unverschlüsselt erlauben',exact:true}).click();
  await below.getByRole('alert').waitFor({state:'detached'});
  assert(await offers()===0,'Allowed above, nothing is offered below any more: '+await offers());
  // A running image check stays where it is when she opens the replacement model meanwhile.
  await choose('paid');
  const picture=beside('vision-models'),replacement=beside('fallback-models');
  const open=box=>box.evaluate(node=>node.open),noteIn=box=>box.locator('.connection-note').count();
  await page.evaluate(()=>window.providerFixture.slow(600000));
  await picture.locator('summary').click();
  await picture.locator('input[list=vision-models]').fill('fixture-image');
  await picture.locator('button.primary[type=submit]').click();
  const stop=picture.getByRole('button',{name:'Abbrechen',exact:true});
  await stop.waitFor();
  await replacement.locator('summary').click();
  assert(await open(picture)&&await open(replacement)&&await stop.isVisible(),'Both forms below stay open, the running check keeps its "Abbrechen"');
  await stop.click();
  await picture.getByText('Abgebrochen.',{exact:true}).waitFor();
  await page.evaluate(()=>window.providerFixture.slow(0));
  // One address refused in both is offered once: by the form higher up, and by the other one while that is closed.
  for(const order of [['fallback-models','vision-models'],['vision-models','fallback-models']]){
    await choose('paid');
    for(const list of order)await own(list,list==='fallback-models'?'API-Adresse des Ersatzmodells':'API-Adresse für Bilder','http://10.0.0.8:6/v1');
    assert(await offers()===1&&await noteIn(replacement)===1,`${order[0]} first, both refused one address: ${await offers()}`);
    await replacement.locator('summary').click();
    await picture.locator('.connection-note').waitFor();
    assert(await offers()===1,'The replacement closed, the image form offers it: '+await offers());
    await replacement.locator('summary').click();
    await picture.locator('.connection-note').waitFor({state:'detached'});
    assert(await offers()===1&&await noteIn(picture)===0,'Open again, offered once: '+await offers());
  }
  await replacement.getByRole('button',{name:'Unverschlüsselt erlauben',exact:true}).click();
  await picture.getByRole('alert').waitFor({state:'detached'});
  assert(await offers()===0&&await replacement.getByRole('alert').count()===0,'Allowed once, neither form refuses any more');
  // The card above refuses one address and both forms below another: two addresses, two approvals.
  await choose('paid');
  await form.getByRole('combobox',{name:'Anbieter',exact:true}).selectOption('custom');
  await form.getByLabel('API-Adresse · optional',{exact:true}).fill('http://10.0.0.8:4/v1');
  await load.click();
  await sentence.waitFor();
  await own('fallback-models','API-Adresse des Ersatzmodells','http://10.0.0.8:5/v1');
  await own('vision-models','API-Adresse für Bilder','http://10.0.0.8:5/v1');
  assert(await offers()===2&&await noteIn(picture)===0,'Two addresses, each offered once: '+await offers());
  // Allowing another address, under "Erweitert" or in the replacement model, leaves the refusal above standing with its
  // approval, and says which address was allowed. The one of the form clears it.
  const allowOther=async address=>{
    const box=setup.locator('details.connection-advanced').filter({has:page.locator('.connection-origin')});
    if(!await box.evaluate(node=>node.open))await box.locator('summary').click();
    await box.getByLabel('Adresse, die erlaubt wird',{exact:true}).fill(address);
    await box.locator('.connection-origin').getByRole('button',{name:'Diese Anbieteradresse erlauben',exact:true}).click();
  };
  let other=0;
  for(const [asked,ask] of [['"Modelle laden"',load],['the check',test]]){
    for(const where of ['"Erweitert"','the replacement model']){
      const address=`https://b${++other}.example`;
      await choose('paid');
      await form.getByRole('combobox',{name:'Anbieter',exact:true}).selectOption('custom');
      await form.getByLabel('API-Adresse · optional',{exact:true}).fill('https://a.example/v1');
      await ask.click();
      await sentence.first().waitFor();
      if(where==='"Erweitert"')await allowOther(address+'/v1');
      else await (await own('fallback-models','API-Adresse des Ersatzmodells',address+'/v1')).getByRole('button',{name:'Diese Anbieteradresse erlauben',exact:true}).click();
      await setup.getByText('Anbieteradresse erlaubt: '+address,{exact:true}).waitFor();
      const label=`Refused on ${asked}, another one allowed in ${where}`;
      await beside('fallback-models').getByRole('alert').waitFor({state:'detached'});
      assert(await count(NOT_APPROVED)===1&&await offers()===1,`${label}: the refusal and its approval stay: ${await count(NOT_APPROVED)}, ${await offers()}`);
      assert(await count(ALLOWED)===0,`${label}: it does not say the connection can be tested now`);
    }
  }
  await allowOther('https://a.example/v2');
  await setup.getByText(ALLOWED,{exact:true}).waitFor();
  assert(await count(NOT_APPROVED)===0&&await offers()===0,'The address of the form allowed: nothing is refused any more');
  // Allowing that fails under "Erweitert" is said there: the refusal above keeps its one approval.
  await choose('paid');
  await form.getByRole('combobox',{name:'Anbieter',exact:true}).selectOption('custom');
  await form.getByLabel('API-Adresse · optional',{exact:true}).fill('https://d.example/v1');
  await test.click();
  await setup.getByRole('alert').waitFor();
  const box3=setup.locator('.connection-origin');
  for(const [address,said] of [['ftp://x','Bitte eine Adresse mit https:// oder http:// ohne Zugangsdaten eingeben.'],['https://169.254.1.1','Der Server selbst bleibt gesperrt. Nimm die Netzadresse des Rechners.']]){
    await allowOther(address);
    await setup.getByText(said,{exact:true}).waitFor();
    assert(await count(NOT_APPROVED)===1&&await offers()===1,`${address} not allowed: the refusal and its approval stay: ${await count(NOT_APPROVED)}, ${await offers()}`);
    assert((await box3.getByRole('alert').allInnerTexts()).join()===said,`${address} not allowed: said under "Erweitert"`);
  }
  await box3.getByLabel('Adresse, die erlaubt wird',{exact:true}).fill('https://e.example');
  assert(await box3.getByRole('alert').count()===0,'Typing another address takes the message along');
  // A long allowed address is named within the width of a phone.
  const long='https://modelle.ein-ziemlich-langer-rechnername.irgendwo.example:8443';
  await page.setViewportSize({width:390,height:900});
  await allowOther(long+'/v1');
  const named=setup.getByText('Anbieteradresse erlaubt: '+long,{exact:true});
  await named.waitFor();
  await named.scrollIntoViewIfNeeded();
  const right=await named.evaluate(node=>{const range=document.createRange();range.selectNodeContents(node);return Math.max(...[...range.getClientRects()].map(rect=>rect.right))-node.closest('.connection-setup').getBoundingClientRect().right;});
  assert(right<=0&&await fits(),'390 px: the named address stays inside the card: '+right);
  await page.screenshot({animations:'disabled',path:'output/playwright/provider-approval/allowed-other-390.png'});
  await page.setViewportSize({width:1280,height:1000});
  // After a refused check an https address is allowed by the same small button as under "Modelle laden", not by a bar
  // across the card.
  await choose('paid');
  await form.getByRole('combobox',{name:'Anbieter',exact:true}).selectOption('custom');
  await form.getByLabel('API-Adresse · optional',{exact:true}).fill('https://c.example/v1');
  const allow=form.getByRole('button',{name:'Diese Anbieteradresse erlauben',exact:true});
  await load.click();
  await allow.waitFor();
  const small=(await allow.boundingBox()).width;
  await test.click();
  await setup.getByRole('alert').waitFor();
  const after=await allow.boundingBox(),said=await setup.getByRole('alert').boundingBox();
  assert(Math.abs(after.width-small)<1,`After the refused check the button is as wide as under "Modelle laden": ${small} / ${after.width}`);
  assert(after.y>=said.y+said.height&&after.y-said.y-said.height<60,'and stands directly under the refusal: '+(after.y-said.y-said.height));
  for(const width of [1280,390]){
    await page.setViewportSize({width,height:900});
    await allow.scrollIntoViewIfNeeded();
    assert(await fits()&&await allow.isVisible(),`${width} px: no horizontal overflow`);
    await page.screenshot({animations:'disabled',path:`output/playwright/provider-approval/check-https-${width}.png`});
  }
  await page.setViewportSize({width:1280,height:1000});
  // 8. A saved replacement whose address was withdrawn, and an image model on a computer that is no longer paired: neither
  // looks set up. Said at the heading while it is closed, and in the form with the approval under it, once.
  await choose('beside');
  const heading=list=>beside(list).locator('summary span').innerText();
  assert(await heading('fallback-models')==='Adresse nicht freigegeben','The replacement says its address is not approved: '+await heading('fallback-models'));
  assert(await heading('vision-models')==='Rechner nicht verbunden','The image model says its computer is not connected: '+await heading('vision-models'));
  assert(await badge()==='Antwort geprüft','The conversation model is not touched by it: '+await badge());
  await beside('fallback-models').locator('summary').click();await beside('vision-models').locator('summary').click();
  await sentence.waitFor();
  assert(await count(NOT_APPROVED)===1,'One sentence, once: '+await count(NOT_APPROVED));
  await offerUnder(sentence,'Saved replacement');
  assert(await beside('vision-models').getByText('Aktueller Bildzugang: Lokales Modell · Dieser Rechner ist nicht mehr verbunden.',{exact:true}).count()===1&&await beside('vision-models').locator('.connection-note').count()===0,'The unpaired computer: said, and nothing to allow');
  await page.locator('.settings-layout').screenshot({animations:'disabled',path:'output/playwright/provider-approval/beside-withdrawn-graphite.png'});
  // The form asks for the models: the refusal below takes over, still one approval.
  await beside('fallback-models').getByRole('button',{name:'Modelle laden',exact:true}).click();
  await beside('fallback-models').getByRole('alert').waitFor();
  assert(await count(NOT_APPROVED)===1&&await offers()===1,`Asked for the models: ${await count(NOT_APPROVED)} sentences, ${await offers()} approvals`);
  await choose('beside');
  await beside('fallback-models').locator('summary').click();
  await setup.getByRole('button',{name:'Unverschlüsselt erlauben',exact:true}).click();
  await sentence.waitFor({state:'detached'});
  assert(await heading('fallback-models')==='local/fixture-spare'&&await offers()===0,'Allowed there: the replacement stands as set up again');
  // Who does not administrate reads there whom to ask and what comes then.
  await page.goto(origin+'/tests/provider-setup.html');
  await choose('paid');
  const form2=await own('fallback-models','API-Adresse des Ersatzmodells','http://10.0.0.8:1/v1');
  assert((await form2.getByText('Bitte die Serververwaltung bitten, die Adresse freizugeben.',{exact:false}).innerText()).includes('Danach hier auf „Modelle laden“.')&&await offers()===0,'Replacement: whom to ask and the next step');
  assert(errors.length===0,'No page errors: '+errors.join('; '));
  return {passed:true,checks,errors,scope:'Synthetic API fixture only'};
}
