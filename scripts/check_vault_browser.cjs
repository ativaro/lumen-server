// Requires a signed-in, disposable vault-browser-check@test.invalid account.
// No network mocks: uses the real local API and worker. Never run with user data.
const { execFileSync } = require('node:child_process');
const cli = process.env.LUMEN_PLAYWRIGHT_CLI;
const origin = process.env.LUMEN_BROWSER_TEST_URL;
if (!cli || !/^https?:\/\/(localhost|127\.0\.0\.1):\d+$/.test(origin || '')) throw Error('CLI and loopback fixture required');
const code = String.raw`async page => {
 const assert=(ok,message)=>{if(!ok)throw Error(message)};
 const me=await (await page.request.get(ORIGIN+'/api/me')).json();
 assert(me.user?.email==='vault-browser-check@test.invalid','Disposable account required');
 await page.goto(ORIGIN);page.setDefaultTimeout(15000);
 const errors=[];page.on('pageerror',e=>errors.push(e.message));
 await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('de');
 await page.getByRole('button',{name:'Vault',exact:true}).click();
 await page.getByRole('textbox',{name:'Masterpassphrase',exact:true}).fill('synthetic browser vault passphrase');
 const create=page.getByRole('button',{name:'Tresor erstellen',exact:true});
 if(await create.count()){
  await page.getByRole('textbox',{name:'Passphrase wiederholen',exact:true}).fill('synthetic browser vault passphrase');await create.click();
 }else await page.getByRole('button',{name:'Entsperren',exact:true}).click();
 await page.getByRole('button',{name:'Neuer Eintrag',exact:true}).click();
 await page.getByRole('textbox',{name:'Titel',exact:true}).fill('Synthetic browser entry');
 await page.getByRole('textbox',{name:'Passwort / Token',exact:true}).fill('synthetic-record-secret');
 await page.getByRole('textbox',{name:'Webseite',exact:true}).fill('https://example.test');
 await page.getByRole('button',{name:'Verschlüsselt speichern',exact:true}).click();
 await page.getByRole('button',{name:'Bearbeiten',exact:true}).waitFor();
 const secret=page.getByRole('textbox',{name:'Passwort / Token',exact:true});
 assert(!(await secret.inputValue()).includes('synthetic'),'Masked view exposes secret');
 await page.getByRole('button',{name:'Wert anzeigen',exact:true}).click();
 await page.getByRole('button',{name:'Wert verbergen',exact:true}).waitFor();
 assert(await secret.inputValue()==='synthetic-record-secret','Reveal mismatch');
 await page.getByRole('button',{name:'Bearbeiten',exact:true}).click();
 await page.getByRole('button',{name:'Verschlüsselt speichern',exact:true}).waitFor();
 assert(await secret.inputValue()==='synthetic-record-secret','Edit lost secret');
 await page.getByRole('textbox',{name:'Titel',exact:true}).fill('Unsaved fixture');
 await page.evaluate(()=>{window.confirm=()=>false});await page.getByRole('button',{name:'Sicherungen',exact:true}).click();
 await page.getByRole('textbox',{name:'Titel',exact:true}).waitFor();
 await page.getByRole('button',{name:'Abbrechen',exact:true}).click();
 await page.getByRole('button',{name:'Bearbeiten',exact:true}).waitFor();
 assert(!(await secret.inputValue()).includes('synthetic'),'Cancel left secret');
 let write=false;const watch=r=>{if(r.method()==='POST'&&r.url().includes('/versions/'))write=true};page.on('request',watch);
 await page.getByRole('textbox',{name:'Webseite',exact:true}).press('Enter');await page.screenshot();page.off('request',watch);assert(!write,'Read-only Enter wrote masked fields');
 for(const width of [320,768,1024,1440]){
  await page.setViewportSize({width,height:1000});assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),'Overflow '+width);
 }
 await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('en');await page.getByRole('button',{name:'Edit',exact:true}).waitFor();
 await page.getByRole('combobox',{name:'Sprache / Language'}).selectOption('de');
 const cdp=await page.context().newCDPSession(page);await cdp.send('WebAuthn.disable');await cdp.send('WebAuthn.enable',{enableUI:false});
 const auth=await cdp.send('WebAuthn.addVirtualAuthenticator',{options:{protocol:'ctap2',ctap2Version:'ctap2_1',transport:'internal',hasResidentKey:true,hasUserVerification:true,isUserVerified:true,automaticPresenceSimulation:true,hasPrf:true}});
 await page.getByRole('button',{name:'Geräteentsperrung einrichten',exact:true}).click();
 await page.getByRole('button',{name:'Passkey-Verknüpfung entfernen',exact:true}).waitFor();
 await page.getByRole('button',{name:'Sperren',exact:true}).click();
 await page.getByRole('button',{name:'Mit Passkey entsperren',exact:true}).click();await page.getByRole('button',{name:'Neuer Eintrag',exact:true}).waitFor();
 await page.getByRole('button',{name:'Passkey-Verknüpfung entfernen',exact:true}).click();
 await cdp.send('WebAuthn.removeVirtualAuthenticator',{authenticatorId:auth.authenticatorId});
 await page.getByRole('button',{name:'Sicherungen',exact:true}).click();await page.getByRole('button',{name:'Tresor',exact:true}).click();
 await page.getByRole('textbox',{name:'Masterpassphrase',exact:true}).waitFor();assert(errors.length===0,errors.join('; '));
 return 'PASS: real browser KDBX create/edit, masking, dirty navigation, readonly Enter, four widths, DE/EN, PRF enrollment/unlock/removal, tab lock, no JS exceptions';
}`.replaceAll('ORIGIN',JSON.stringify(origin));
const result=execFileSync('bash',[cli,'--session',process.env.LUMEN_BROWSER_SESSION||'lumen-vault','run-code',code],{encoding:'utf8'});
if(!result.includes('"PASS:'))throw Error(result);
console.log(result);
