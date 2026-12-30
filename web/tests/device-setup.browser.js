async page=>{
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Loopback fixture required');
 const fixture=origin+'/tests/device-setup.html';
 await page.goto(fixture+'?own');
 const link=page.getByRole('link',{name:'Dieses Gerät einrichten'});
 await link.waitFor();
 if(await link.getAttribute('href')!=='/geraet-einrichten'||await link.getAttribute('target')!=='_blank')throw Error('The link must open the page in a new tab');
 // Each system finds its own guide opened.
 for(const [name,agent,touch] of [
  ['Windows','Mozilla/5.0 (Windows NT 10.0; Win64; x64)',0],['macOS','Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)',0],
  ['Linux','Mozilla/5.0 (X11; Linux x86_64)',0],['Android','Mozilla/5.0 (Linux; Android 15; Pixel 9)',5],
  ['iPhone und iPad','Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X)',5],['iPhone und iPad','Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)',5]]){
  await page.goto(`${fixture}?own&page&touch=${touch}&agent=${encodeURIComponent(agent)}`);
  await page.getByRole('heading',{name:'Dieses Gerät einrichten'}).waitFor();
  // Whoever wants to restore a backup on this server must not create an account first.
  await page.getByText('Willst du eine Sicherung zurückholen, dann lege kein Konto an, sondern hebe den Einrichtungslink aus der Installation auf.').waitFor();
  // The advice to create an account is for everyone else, so the two do not contradict each other.
  await page.getByText('Willst du nichts zurückholen und hast noch kein Konto? Dann lege es zuerst an, im Tab davor.').waitFor();
  const open=await page.locator('details[open]>summary').allTextContents();
  if(name==='Linux'){
   const text=await page.locator('details[open]').innerText();
   if(!/Arch Linux.*CachyOS.*KDE Plasma.*Browser/s.test(text)||/Ubuntu|Debian/.test(text))throw Error('Desktop prerequisites and browser alternative');
   if(!text.includes('Lumen Desktop braucht das nicht: Er bekommt das Zertifikat mit dem Verbindungslink.')||/sudo|trust anchor/.test(text))throw Error('Lumen Desktop needs no command');
  }
  if(open.join()!==name)throw Error(`${agent}: opened ${open}`);
  if(await page.locator('details').count()!==5)throw Error('A guide is missing');
 }
 if(await page.getByRole('link',{name:'Zertifikat herunterladen'}).getAttribute('href')!=='/lumen-server-ca.crt')throw Error('Wrong download');
 const expected=await page.evaluate(async()=>Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode('synthetic certificate'))),b=>b.toString(16).padStart(2,'0')).join(':').toUpperCase());
 await page.getByText(expected,{exact:true}).waitFor();
 await page.setViewportSize({width:390,height:844});
 await page.evaluate(()=>document.querySelectorAll('details').forEach(d=>d.open=true));
 const width=await page.evaluate(()=>document.documentElement.scrollWidth);
 if(width>390)throw Error(`Sideways scrolling at 390 px: ${width}`);
 for(const status of ['ready','configured']){
  await page.goto(fixture+'?own&page&'+status);
  await page.getByRole('heading',{name:'3. Browser neu starten'}).waitFor();
  await page.waitForLoadState('networkidle');
  if(/Konto|Einrichtungslink/.test(await page.locator('main').innerText()))throw Error('Account setup advice on a configured server');
 }
 // With a public certificate neither the link nor the page appears.
 await page.goto(fixture);await page.getByRole('heading',{name:'Anmeldung'}).waitFor();await page.waitForLoadState('networkidle');
 if(await link.count())throw Error('Link shown with a public certificate');
 await page.goto(fixture+'?page');await page.waitForURL(origin+'/');
 return {passed:true,linkNewTab:true,systemsDetected:6,fingerprint:true,narrow:true,publicCertificateHidden:true};
}
