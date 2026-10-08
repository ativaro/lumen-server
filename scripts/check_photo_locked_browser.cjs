// Run against a fresh synthetic user's locked folder on loopback only.
const {execFileSync}=require('node:child_process');
const expected=require('node:crypto').createHash('sha256').update(require('node:fs').readFileSync('.runtime/locked-demo.png')).digest('hex');
const code=String.raw`async page => {
  if(!/^http:\/\/localhost:\d+\//.test(page.url()))throw Error('Loopback required');
  const assert=(v,m)=>{if(!v)throw Error(m);};
  const button=name=>page.getByRole('button',{name,exact:true});
  const cdp=await page.context().newCDPSession(page);
  await cdp.send('WebAuthn.disable');
  await cdp.send('WebAuthn.enable');
  const {authenticatorId}=await cdp.send('WebAuthn.addVirtualAuthenticator',{options:{protocol:'ctap2',ctap2Version:'ctap2_1',transport:'internal',hasResidentKey:true,hasUserVerification:true,isUserVerified:true,automaticPresenceSimulation:true,hasPrf:true}});
  try {
  await page.reload();await page.locator('.photos-detail h2').waitFor();
  const legacy=await page.evaluate(async()=>{
    const me=await(await fetch('/api/me')).json();
    const credential=await navigator.credentials.create({publicKey:{challenge:crypto.getRandomValues(new Uint8Array(32)),rp:{id:location.hostname,name:'Lumen Vault test'},user:{id:new TextEncoder().encode(me.user.id),name:'Lumen Vault test',displayName:'Lumen Vault test'},pubKeyCredParams:[{type:'public-key',alg:-7}],authenticatorSelection:{residentKey:'required',userVerification:'required'},extensions:{prf:{}}}});
    const salt=new Uint8Array(32).fill(7);
    const assertion=await navigator.credentials.get({publicKey:{challenge:crypto.getRandomValues(new Uint8Array(32)),rpId:location.hostname,allowCredentials:[{type:'public-key',id:credential.rawId}],userVerification:'required',extensions:{prf:{eval:{first:salt}}}}});
    return {id:Array.from(new Uint8Array(credential.rawId)),prf:Array.from(new Uint8Array(assertion.getClientExtensionResults().prf.results.first))};
  });
  await page.getByRole('navigation',{name:'Fotobibliothek'}).getByRole('button',{name:'Gesperrter Ordner',exact:true}).click();
  await button('Gesperrten Ordner einrichten').click();
  const recovery=await page.locator('.photo-recovery-code').innerText();
  await page.getByRole('textbox',{name:'Zur Bestätigung die letzten 8 Zeichen eingeben',exact:true}).fill(recovery.slice(-8));
  await button('Passkey einrichten').click();
  await button('Jetzt sperren').waitFor({timeout:15000});
  const stillWorks=await page.evaluate(async legacy=>{
    const assertion=await navigator.credentials.get({publicKey:{challenge:crypto.getRandomValues(new Uint8Array(32)),rpId:location.hostname,allowCredentials:[{type:'public-key',id:new Uint8Array(legacy.id)}],userVerification:'required',extensions:{prf:{eval:{first:new Uint8Array(32).fill(7)}}}}});
    return Array.from(new Uint8Array(assertion.getClientExtensionResults().prf.results.first)).join(',')===legacy.prf.join(',');
  },legacy);
  assert(stillWorks,'Photo passkey replaced existing Vault credential');

  await page.locator('.photo-locked input[type=file]').setInputFiles('.runtime/locked-demo.png');
  await page.locator('.photo-locked-open').waitFor();
  const entries=await(await page.request.get(new URL('/api/photos/locked/assets',page.url()).href)).json();
  const stored=await(await page.request.get(new URL('/api/photos/locked/assets/'+entries.items[0].id+'/content',page.url()).href)).body();
  assert(!stored.includes(Buffer.from('locked-demo.png')),'Original filename leaked in stored envelope');
  assert(await page.locator('.photo-locked-open img').evaluate(e=>e.complete&&e.naturalWidth>0),'Preview failed');
  await page.locator('.photo-locked-open').click();
  await page.getByRole('dialog',{name:'locked-demo.png',exact:true}).waitFor();
  const url=await page.getByRole('link',{name:'Entschlüsselte Kopie herunterladen',exact:true}).getAttribute('href');
  const bytes=await page.evaluate(async url=>Array.from(new Uint8Array(await(await fetch(url)).arrayBuffer())),url);
  const checksum=await page.evaluate(async bytes=>Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',new Uint8Array(bytes)))).map(b=>b.toString(16).padStart(2,'0')).join(''),bytes);
  assert(checksum==='EXPECTED_SHA256','Original bytes changed');
  await button('Foto schließen').click();await button('Jetzt sperren').click();
  assert(await page.locator('.photo-locked-open').count()===0,'Lock kept visible cards');
  assert(!await page.evaluate(()=>Object.values(localStorage).some(v=>v.includes('LFP1-'))),'Recovery stored in browser');
  await button('Mit Passkey entsperren').click();await page.locator('.photo-locked-open').waitFor();
  await button('Jetzt sperren').click();
  await button('Wiederherstellungsschlüssel verwenden').click();
  await page.getByRole('textbox',{name:'Wiederherstellungsschlüssel',exact:true}).fill(recovery);
  await button('Entsperren').click();await page.locator('.photo-locked-open').waitFor();
  await page.locator('.photo-locked .photos-card').getByRole('button',{name:'In den Papierkorb',exact:true}).click();
  await page.getByText('Noch keine geschützten Fotos.',{exact:true}).waitFor();
  await button('Geschützten Papierkorb öffnen').click();await button('Wiederherstellen').click();
  await button('Geschützte Fotos anzeigen').click();await page.locator('.photo-locked-open').waitFor();
  await page.screenshot({path:'output/playwright/photos-locked.png',fullPage:true});
  await page.getByRole('navigation',{name:'Fotobibliothek'}).getByRole('button',{name:'Sammlungen',exact:true}).click();
  await page.getByRole('navigation',{name:'Fotobibliothek'}).getByRole('button',{name:'Gesperrter Ordner',exact:true}).click();
  await button('Mit Passkey entsperren').waitFor();assert(await page.locator('.photo-locked-open').count()===0,'Navigation did not lock');
  return 'PASS: real browser virtual PRF passkey, encrypted upload, preview/original decrypt, lock, passkey unlock, recovery, Vault passkey coexistence, trash/restore, leave locks';
  } finally { await cdp.send('WebAuthn.removeVirtualAuthenticator',{authenticatorId});await cdp.detach(); }
}`;
try{const output=execFileSync('bash',[process.env.LUMEN_PLAYWRIGHT_CLI,'--session',process.env.LUMEN_BROWSER_SESSION,'run-code',code.replace('EXPECTED_SHA256',expected)],{encoding:'utf8'});process.stdout.write(output);if(!output.includes('### Result\n"PASS:'))process.exitCode=1;}
catch(e){process.stderr.write(e.stdout||e.message);process.exitCode=1;}
