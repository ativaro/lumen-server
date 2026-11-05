async page=>{
 for(const other of page.context().pages())if(other!==page)await other.close();await page.evaluate(()=>sessionStorage.clear());
 const assert=(v,m)=>{if(!v)throw Error(m);},button=name=>page.getByRole('button',{name,exact:true});
 const origin=new URL(page.url()).origin;assert(new URL(page.url()).pathname==='/tests/inbox-connect.html','Synthetic Inbox fixture required');
 await page.goto(origin+'/tests/inbox-connect.html');await page.setViewportSize({width:1280,height:800});await button('Konto hinzufügen').click();await page.getByRole('textbox',{name:'E-Mail-Adresse',exact:true}).fill('synthetic@outlook.com');
 assert(await page.locator('input[type=password]').count()===0,'Outlook offered unsupported password authentication');
 assert(await button('Mit Microsoft anmelden').isDisabled(),'Unconfigured OAuth falsely available');
 await page.getByRole('textbox',{name:'E-Mail-Adresse',exact:true}).fill('synthetic@gmail.com');await button('Mit Google anmelden').waitFor();assert(await button('Mit Google anmelden').isDisabled(),'Unconfigured Google falsely available');assert(await page.locator('input[type=password]').count()===0,'Google silently fell back to password');await button('Stattdessen mit App-Passwort verbinden').click();await page.getByLabel('App-Passwort',{exact:true}).waitFor();await button('Zur Google-Anmeldung').click();assert(await page.locator('input[type=password]').count()===0,'Manual password remains visible after returning');
 await page.goto(origin+'/tests/inbox-connect.html?oauth=1');await button('Konto hinzufügen').click();await page.getByRole('textbox',{name:'E-Mail-Adresse',exact:true}).fill('synthetic@outlook.com');await button('Mit Microsoft anmelden').waitFor();
 await page.context().route('**/api/inbox/oauth/launch/synthetic',route=>route.fulfill({contentType:'text/html',body:'<!doctype html><title>Synthetic provider sign-in</title>'}));
 const opened=page.waitForEvent('popup');await button('Mit Microsoft anmelden').click();const popup=await opened;await popup.waitForURL('**/api/inbox/oauth/launch/synthetic');await popup.waitForLoadState();
 assert(popup.url().endsWith('/api/inbox/oauth/launch/synthetic'),'Provider did not open with the first click');
 await button('Konto verbinden').waitFor();assert(await page.getByRole('checkbox').count()===0,'Extra consent checkbox retained');
 assert(!await page.getByLabel('Kontoname',{exact:true}).isVisible(),'Account naming should be optional');
 await button('Konto verbinden').click();await page.getByRole('status').filter({hasText:'Konto verbunden.'}).waitFor();
 assert(await page.evaluate(()=>window.__inboxTest.accounts[0].title)==='synthetic@outlook.com','OAuth default title missing');
 await popup.close();
 await page.goto(origin+'/tests/inbox-connect.html?oauth=1');await button('Konto hinzufügen').click();await page.getByLabel('E-Mail-Adresse',{exact:true}).fill('synthetic@gmail.com');await button('Mit Google anmelden').waitFor();assert(await button('Mit Google anmelden').isEnabled(),'Configured Google sign-in is disabled');assert(await page.locator('input[type=password]').count()===0,'Configured Google asks for password');
 await page.goto(origin+'/tests/inbox-connect.html?admin=0');await button('Konto hinzufügen').click();await page.getByLabel('E-Mail-Adresse',{exact:true}).fill('synthetic@gmail.com');await button('Mit Google anmelden').waitFor();assert(await button('Mit Google anmelden').isDisabled(),'Missing Google setup not explained');assert(await page.getByText('Die Serververwaltung muss die direkte Anmeldung einmal für alle Nutzer aktivieren.',{exact:true}).filter({visible:true}).isVisible(),'Non-admin has no actionable explanation');assert(await page.getByText('Direkte Anmeldung einrichten',{exact:true}).count()===0,'Non-admin sees admin setup');assert(await page.locator('input[type=password]').count()===0,'Non-admin auto-falls back to password');
 await page.goto(origin+'/tests/inbox-connect.html?providerError=1');await button('Konto hinzufügen').click();await page.getByLabel('E-Mail-Adresse',{exact:true}).fill('synthetic@gmail.com');await button('Anmeldung erneut prüfen').waitFor();assert(await page.locator('input[type=password]').count()===0,'Provider error switches to password');assert(await page.getByRole('status').filter({hasText:'Anmeldung wird vorbereitet'}).count()===0,'Failed lookup spins indefinitely');const calls=await page.evaluate(()=>window.__inboxTest.calls.length);await button('Anmeldung erneut prüfen').click();await page.waitForFunction(before=>window.__inboxTest.calls.length>before,calls);
 for(const provider of ['google','microsoft','manual']){
  await page.goto(origin+'/tests/inbox-connect.html?account='+provider+'&checkError=1');await button('Verbindung prüfen').click();
  const message=await page.getByRole('status').innerText();
  assert(provider==='manual'?message.includes('App-Passwort'):message.includes('Postfachzugriff')&&!message.includes('App-Passwort'),'Connection failure gives advice for the wrong authentication method');
 }
 return 'PASS: direct sign-in, explicit password alternative, provider lookup retry, and authentication-specific connection advice';
}
