async (page, capture) => {
  const origin = new URL(page.url()).origin;
  if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin)) throw Error('Loopback fixture required');
  const assert = (ok, why) => { if (!ok) throw Error(why); };
  const address = page.getByLabel('E-Mail-Adresse', {exact:true});
  const search = page.getByRole('button', {name:'Server suchen', exact:true});
  const imap = page.getByLabel('Posteingangsserver (IMAP)');
  const smtp = page.getByLabel('Postausgangsserver (SMTP)');
  const choose = async domain => {
    await address.fill('person@'+domain);
    await page.getByRole('combobox',{name:'Mailanbieter'}).selectOption('custom');
  };
  for (const admin of [false,true]) {
    await page.goto(origin+'/tests/inbox-connect.html?admin='+Number(admin));
    await page.getByRole('button',{name:'Konto hinzufügen'}).click();
    await address.fill('person@Post.Example');
    assert((await page.locator('.li-connect').innerText()).includes('„Anderer Anbieter“'),'Next step with an unknown domain');
    await page.getByRole('combobox',{name:'Mailanbieter'}).selectOption('custom');
    if (!admin) {
      assert(!await search.count() && await imap.evaluate(el=>el.tagName==='SELECT'), 'Members only see allowed servers');
      assert((await page.locator('.li-connect').innerText()).includes('Serververwaltung'),'Missing targets explain whom to ask');
      continue;
    }
    assert(await search.count()===1,'Search in Accounts');
    assert((await page.locator('.li-connect').innerText()).includes('Lumen fragt dafür die Server deiner Mail-Domain'),'Explain the lookup');
    await page.locator('input[type=password]').fill('fixture');
    await search.click();
    await page.getByText(/Prüfe die vorgeschlagenen/).waitFor();
    const writes = await page.evaluate(()=>window.__inboxTest.calls.filter(c=>c.method==='POST'));
    assert(writes.length===1 && writes[0].path==='/api/inbox/targets/discover' && JSON.stringify(writes[0].body)==='{"domain":"post.example"}','Only the domain, no save or login');
    assert(await imap.inputValue()==='in.post.example' && await smtp.inputValue()==='out.post.example','Both servers');
    await page.getByText('Weitere Einstellungen',{exact:true}).click();
    assert(await page.getByLabel('IMAP-Port').inputValue()==='143' && await page.getByLabel('SMTP-Port').inputValue()==='587' && await page.getByLabel('SMTP-Verschlüsselung').inputValue()==='starttls','Ports and TLS');
    await imap.fill('edited.example');
    assert(await imap.inputValue()==='edited.example','Editable suggestion');
    for(const [theme,width] of [['graphite',1280],['atelier',390]]){
      await page.setViewportSize({width,height:900});
      await page.evaluate(t=>document.documentElement.dataset.theme=t,theme);
      await imap.scrollIntoViewIfNeeded();
      await search.evaluate(el=>Promise.all(el.getAnimations().map(animation=>animation.finished)));
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Fits '+width);
      if(capture)await capture(theme);
    }
    await address.fill('corrected@post.example');
    assert(await imap.inputValue()==='edited.example' && await smtp.inputValue()==='out.post.example','Changing the local part keeps the servers');
    await page.getByLabel('IMAP-Port').fill('4143');
    await page.evaluate(()=>window.__inboxTest.partial=true);
    await search.click();
    await page.getByText(/Prüfe die vorgeschlagenen/).waitFor();
    assert(await imap.inputValue()==='edited.example' && await page.getByLabel('IMAP-Port').inputValue()==='4143','Do not overwrite manual settings');
    assert(!await smtp.inputValue() && await page.getByLabel('SMTP-Port').inputValue()==='465','Drop missing suggestions including their port');
    await page.evaluate(()=>window.__inboxTest.partial=false);
    await choose('fields.example');
    await page.getByText('Weitere Einstellungen',{exact:true}).click();
    await page.getByLabel('IMAP-Port').fill('4143');
    await search.click();
    await page.getByText(/Prüfe die vorgeschlagenen/).waitFor();
    assert(await imap.inputValue()==='in.fields.example' && await page.getByLabel('IMAP-Port').inputValue()==='4143' && await page.getByLabel('IMAP-Verschlüsselung').inputValue()==='starttls','A manual port leaves the host and encryption open');
    await smtp.fill('');
    await page.getByLabel('IMAP-Port').fill('');
    await search.click();
    await page.getByText(/Prüfe die vorgeschlagenen/).waitFor();
    assert(await smtp.inputValue()==='out.fields.example' && await page.getByLabel('IMAP-Port').inputValue()==='143','A new search fills cleared fields');
    for(const [protocol,custom,standard,starttls] of [['IMAP','4143','993','143'],['SMTP','4587','465','587']]){
      const port=page.getByLabel(protocol+'-Port'), encryption=page.getByLabel(protocol+'-Verschlüsselung');
      await port.fill(custom);
      await encryption.selectOption('ssl');
      assert(await port.inputValue()===custom,protocol+' keeps a custom port when switching to TLS');
      await port.fill('');
      await encryption.selectOption('starttls');
      assert(await port.inputValue()===starttls,protocol+' fills an empty port');
      await encryption.selectOption('ssl');
      assert(await port.inputValue()===standard,protocol+' switches the previous default port');
    }
    await choose('oauth.example');
    await search.click();
    await page.getByText(/Passwortanmeldung/).waitFor();
    assert(!await imap.inputValue() && await smtp.inputValue()==='out.oauth.example','Explain an unsupported login and keep the usable server');
    await choose('late.example');
    await search.click();
    await page.waitForFunction(()=>!!window.__inboxTest.finish);
    await choose('none.example');
    await page.evaluate(()=>window.__inboxTest.finish());
    await search.click();
    await page.getByText(/Keine Server gefunden/).waitFor();
    assert(!await imap.inputValue() && !await smtp.inputValue(),'No stale servers after address change');
    await smtp.fill('manual.example');
    assert(await smtp.inputValue()==='manual.example','Manual setup still works');
    await imap.fill('revoked.example');
    await page.locator('input[type=password]').fill('fixture');
    await page.getByRole('button',{name:'Konto verbinden',exact:true}).click();
    await page.getByText(/Dieses Mailziel ist nicht freigegeben.*Serverfreigaben verwalten/).waitFor();
    assert(await page.evaluate(()=>!window.__inboxTest.accounts.length&&!window.__inboxTest.targets.length),'A revoked target stays revoked');
    await page.evaluate(()=>window.__inboxTest.revoked='imaps.bluewin.ch');
    await address.fill('person@bluewin.ch');
    await page.locator('input[type=password]').fill('fixture');
    await page.getByRole('button',{name:'Konto verbinden',exact:true}).click();
    await page.getByRole('alert').filter({hasText:'imaps.bluewin.ch'}).waitFor();
    const target=await page.evaluate(()=>window.__inboxTest.calls.filter(c=>c.path==='/api/inbox/targets'&&c.method==='POST').at(-1).body);
    assert(target.host==='imaps.bluewin.ch' && Object.keys(target).sort().join(',')==='host,port,protocol,tls','Account setup sends only the original target fields');
    const message=await page.getByRole('alert').innerText();
    assert(['imaps.bluewin.ch:993','IMAP','TLS','Serverfreigaben verwalten'].every(part=>message.includes(part)),'Identify the blocked preset and how to approve it');
    await page.getByRole('button',{name:'Zur Kontenübersicht'}).click();
    await page.getByRole('button',{name:'Serverfreigaben verwalten'}).click();
    await page.getByLabel('Hostname').fill(target.host);
    await page.getByRole('button',{name:'Server erlauben'}).click();
    await page.getByRole('button',{name:'Mailserver sperren'}).waitFor();
    assert(await page.evaluate(()=>window.__inboxTest.calls.some(c=>c.path==='/api/inbox/targets'&&c.body?.host==='imaps.bluewin.ch'&&c.body.reapprove===true)),'Only explicit approval can restore the server');
  }
}
