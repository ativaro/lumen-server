async page => {
  // The saved connection of a provider address the administration withdrew: not green, said in words, and it follows
  // an approval or a withdrawal on the same page. A changed address clears the old error. The confirmation of an
  // unencrypted address is one calm area. Synthetic fixture only (tests/provider-setup.tsx with ?admin=1).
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

  // 1. A withdrawn address: not green, not "Antwort geprüft", the sentence once, and the hint for the administration.
  await choose('withdrawn');
  await setup.getByText(NOT_APPROVED,{exact:true}).waitFor();
  assert(await badge()==='Adresse nicht freigegeben','The badge says the address is not approved: '+await badge());
  assert(await dotOffline(),'The dot of the saved connection is not green');
  assert((await state()).verified.at(-1)===false,'The page does not report a working connection');
  assert(await count(NOT_APPROVED)===1,'One sentence, once: '+await count(NOT_APPROVED));
  assert(await setup.getByText('Als Serververwaltung gibst du die Adresse unter „Erweitert“',{exact:false}).count()===1,'The administration is told where to approve');
  await page.locator('.settings-layout').screenshot({animations:'disabled',path:'output/playwright/provider-approval/withdrawn-graphite.png'});

  // 2. An old error does not stay when the address changes (F1): the sentence shows once, in the persistent place.
  await form.getByRole('button',{name:'Auswahl übernehmen und testen',exact:true}).click();
  await setup.getByRole('alert').waitFor();
  assert((await setup.getByRole('alert').innerText()).trim()===NOT_APPROVED,'The check says the one sentence');
  await form.getByLabel('API-Adresse · optional',{exact:true}).fill('ftp://x/v1');
  assert(await setup.getByRole('alert').count()===0,'Changing the address clears the old error box');
  assert(await count(NOT_APPROVED)===1&&await badge()==='Adresse nicht freigegeben','The saved connection still says it is not approved, once');

  // 3. The administration approves the address on this page: the card turns without a reload; the confirmation is one area.
  await choose('withdrawn');
  await setup.getByText(NOT_APPROVED,{exact:true}).waitFor();
  await setup.locator('summary',{hasText:'Erweitert'}).click();
  await setup.getByRole('button',{name:'Diese Anbieteradresse erlauben',exact:true}).click();
  const note=setup.locator('.connection-note');
  await note.waitFor();
  const box=await note.evaluate(node=>{const style=getComputedStyle(node);return {display:style.display,border:style.borderTopWidth,top:style.paddingTop,left:style.paddingLeft,radius:style.borderTopLeftRadius,fill:style.backgroundColor,gap:style.columnGap,clear:getComputedStyle(node.parentElement).backgroundColor,symbols:node.querySelectorAll(':scope > svg').length,title:node.querySelector('strong')?.textContent,muted:getComputedStyle(node.querySelector('p')).color!==getComputedStyle(node.querySelector('strong')).color};});
  assert(box.display==='flex'&&box.border==='1px'&&box.top==='12px'&&box.left==='16px'&&box.gap==='12px'&&box.radius!=='0px'&&box.fill!=='rgba(0, 0, 0, 0)'&&box.fill!==box.clear,'The note is one area with the panel tokens: '+JSON.stringify(box));
  assert(box.symbols===1&&box.title.startsWith('Diese Verbindung ist unverschlüsselt:')&&box.title.includes('http://10.0.0.5:11434')&&box.muted,'Like the Panorama info area: a symbol, a title with the address, a muted text: '+JSON.stringify(box));
  assert((await note.innerText()).includes('Diese Verbindung ist unverschlüsselt:')&&await note.getByRole('button').count()===2,'The note names the address and has two actions');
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
  assert(await count(ALLOWED)===0,'After the withdrawal the approval message does not stay next to it (F2)');

  // 4b. An address approved on this page that never became the saved connection (an approval itself is kept until it is withdrawn),
  // and withdrawn again: its message goes with it (G2).
  await choose('local');
  await setup.locator('summary',{hasText:'Erweitert'}).click();
  await setup.getByLabel('Adresse, die erlaubt wird',{exact:true}).fill('https://zweite.example/v1');
  await setup.getByRole('button',{name:'Diese Anbieteradresse erlauben',exact:true}).click();
  await setup.getByText(ALLOWED,{exact:true}).waitFor();
  assert(await badge()==='Antwort geprüft','The saved connection works while the second address is approved');
  const second=setup.locator('.list-row',{hasText:'https://zweite.example'});
  await second.getByRole('button',{name:'Adresse sperren',exact:true}).click();
  await second.waitFor({state:'detached'});
  assert(await count(ALLOWED)===0,'After the withdrawal of an address that was never saved its approval message does not stay (G2): '+await count(ALLOWED));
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

  // 4d. A window that never loses the focus and is never left for another tab gets no event either: the page looks again by
  // itself now and then, so the withdrawal shows within about half a minute without a reload (F3). Fake clock, no focus event.
  await page.clock.install();
  await page.goto(origin+'/tests/provider-setup.html');
  await choose('local');
  assert(await badge()==='Antwort geprüft','The open page of a person who is no administrator shows the working connection');
  // What she is typing meanwhile stays: looking again that finds nothing new changes nothing on the page.
  const vision=page.locator('.connection-setup details.connection-advanced').last(),imageModel=vision.locator('input[list=vision-models]'),key=form.getByLabel('API-Schlüssel',{exact:true});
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
  await setup.getByText('Provider address allowed. You can now test the connection.',{exact:true}).waitFor();
  const third=setup.locator('.list-row',{hasText:'https://dritte.example'});
  assert(await third.getByRole('button',{name:'Lock',exact:true}).count()===0,'No "Lock" next to an address');
  await third.getByRole('button',{name:'Block address',exact:true}).click();
  await third.waitFor({state:'detached'});
  assert(asked.length===1&&asked[0]==='Block this provider address? Associated model requests will be stopped.','The question says the same word: '+asked.join('|'));
  assert(await count('Provider address allowed. You can now test the connection.')===0,'The message goes with the address');
  assert(errors.length===0,'No page errors: '+errors.join('; '));
  return {passed:true,checks,errors,scope:'Synthetic API fixture only'};
}
