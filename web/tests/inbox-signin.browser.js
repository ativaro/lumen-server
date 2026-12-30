async page=>{
 for(const other of page.context().pages())if(other!==page)await other.close();await page.evaluate(()=>sessionStorage.clear());
 const assert=(v,m)=>{if(!v)throw Error(m);},button=name=>page.getByRole('button',{name,exact:true});
 const origin=new URL(page.url()).origin;assert(new URL(page.url()).pathname==='/tests/inbox-connect.html','Synthetic Inbox fixture required');
 await page.goto(origin+'/tests/inbox-connect.html');await page.setViewportSize({width:1280,height:800});await button('Konto hinzufügen').click();await page.getByRole('textbox',{name:'E-Mail-Adresse',exact:true}).fill('synthetic@outlook.com');
 assert(await page.locator('input[type=password]').count()===0,'Outlook offered unsupported password authentication');
 assert(await button('Mit Microsoft anmelden').isDisabled(),'Unconfigured OAuth falsely available');
 assert(await page.getByRole('link',{name:'In den Einstellungen einrichten'}).getAttribute('href')==='/?app=settings&section=microsoft','The administration has no way to set it up');
 // Google has one way, the person's own service connection: no sign-in of Lumen and no app password.
 await page.getByRole('textbox',{name:'E-Mail-Adresse',exact:true}).fill('synthetic@gmail.com');await button('Google-Konto verbinden').waitFor();assert(await page.locator('input[type=password]').count()===0,'Google asks for a password');assert(await page.getByRole('button',{name:/Google anmelden|App-Passwort/}).count()===0,'A former Google way is still offered');
 await page.goto(origin+'/tests/inbox-connect.html?oauth=1');await button('Konto hinzufügen').click();await page.getByRole('textbox',{name:'E-Mail-Adresse',exact:true}).fill('synthetic@outlook.com');await button('Mit Microsoft anmelden').waitFor();
 await page.context().route('**/api/inbox/oauth/launch/synthetic',route=>route.fulfill({contentType:'text/html',body:'<!doctype html><title>Synthetic provider sign-in</title>'}));
 const opened=page.waitForEvent('popup');await button('Mit Microsoft anmelden').click();const popup=await opened;await popup.waitForURL('**/api/inbox/oauth/launch/synthetic');await popup.waitForLoadState();
 assert(popup.url().endsWith('/api/inbox/oauth/launch/synthetic'),'Provider did not open with the first click');
 await button('Konto verbinden').waitFor();assert(await page.getByRole('checkbox').count()===0,'Extra consent checkbox retained');
 assert(!await page.getByLabel('Kontoname',{exact:true}).isVisible(),'Account naming should be optional');
 await button('Konto verbinden').click();await page.getByRole('status').filter({hasText:'Verbunden. 0 Mails gefunden.'}).waitFor();
 assert(await page.evaluate(()=>window.__inboxTest.accounts[0].title)==='synthetic@outlook.com','OAuth default title missing');
 await popup.close();
 await page.goto(origin+'/tests/inbox-connect.html?providerError=1');await button('Konto hinzufügen').click();await page.getByLabel('E-Mail-Adresse',{exact:true}).fill('synthetic@outlook.com');await button('Anmeldung erneut prüfen').waitFor();assert(await page.locator('input[type=password]').count()===0,'Provider error switches to password');assert(await page.getByRole('status').filter({hasText:'Anmeldung wird vorbereitet'}).count()===0,'Failed lookup spins indefinitely');const calls=await page.evaluate(()=>window.__inboxTest.calls.length);await button('Anmeldung erneut prüfen').click();await page.waitForFunction(before=>window.__inboxTest.calls.length>before,calls);
 await page.goto(origin+'/tests/inbox-connect.html?admin=0');await button('Konto hinzufügen').click();await page.getByLabel('E-Mail-Adresse',{exact:true}).fill('synthetic@outlook.com');await button('Mit Microsoft anmelden').waitFor();assert(await button('Mit Microsoft anmelden').isDisabled(),'Missing setup not explained');assert(await page.getByText('Die Serververwaltung muss die direkte Anmeldung einmal für alle Nutzer aktivieren.',{exact:true}).filter({visible:true}).isVisible(),'Non-admin has no actionable explanation');assert(await page.getByRole('link',{name:'In den Einstellungen einrichten'}).count()===0,'Non-admin sees admin setup');assert(await page.locator('input[type=password]').count()===0,'Non-admin auto-falls back to password');
 for(const provider of ['microsoft','manual']){
  await page.goto(origin+'/tests/inbox-connect.html?account='+provider+'&checkError=1');await button('Verbindung prüfen').click();
  const message=await page.locator('.li-notice[role=status]').innerText();
  assert(provider==='manual'?message.includes('App-Passwort'):message.includes('Postfachzugriff')&&!message.includes('App-Passwort'),'Connection failure gives advice for the wrong authentication method');
 }
 // A mailbox of the former Google sign-in rests: one way back, nothing to check.
 await page.goto(origin+'/tests/inbox-connect.html?account=google');
 await page.getByText('Google wird jetzt anders verbunden',{exact:false}).waitFor();assert(await button('Verbindung prüfen').count()===0,'A resting mailbox is checked');
 await button('Neu verbinden').click();await button('Google-Konto verbinden').waitFor();
 await page.getByText('mit demselben Google-Konto',{exact:false}).waitFor();assert(await page.locator('input[type=password]').count()===0&&await button('Konto speichern').count()===0,'A resting mailbox offers its old form');
 // Reading works, sending does not: connecting says so, and the row keeps saying it with the check at hand.
 await page.goto(origin+'/tests/inbox-connect.html?approved=1&smtp=down');await button('Konto hinzufügen').click();await page.getByLabel('E-Mail-Adresse',{exact:true}).fill('synthetic@bluewin.ch');await page.locator('input[type=password]').fill('synthetic-password');await button('Konto verbinden').click();
 await page.locator('.li-row').getByText('Die Verbindung ist unvollständig. Prüfe Server, Benutzername und App-Passwort.').waitFor({timeout:4000});
 assert(await button('Verbindung prüfen').count()===1,'No way to check again');
 return 'PASS: Microsoft sign-in, Google over a service connection only, provider lookup retry, connection advice and the resting mailbox';
}
