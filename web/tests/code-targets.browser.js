async page=>{
 page.setDefaultTimeout(10000);const origin=new URL(page.url()).origin;if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic fixture only');page.on('dialog',d=>d.accept());await page.goto(origin+'/tests/code-targets.html');
 for(const [name,value] of [['Name','Mein Prüfrechner'],['Hostname oder IP-Adresse','build.test.invalid'],['SSH-Benutzer','builder'],['Privater Buildordner','/srv/builds'],['Geprüfter SSH-Hostschlüssel','ssh-ed25519 synthetic-public-host']])await page.getByRole('textbox',{name,exact:true}).fill(value);
 await page.getByRole('button',{name:'Geschützten Zugang vorbereiten',exact:true}).click();await page.getByRole('textbox',{name:'Öffentlicher SSH-Zugangsschlüssel',exact:true}).waitFor();
 const grant=page.getByRole('button',{name:'Geprüften Buildrechner freigeben',exact:true});if(await grant.isEnabled())throw Error('Unprobed host can be granted');
 await page.getByRole('button',{name:'Verbindung prüfen',exact:true}).click();await page.getByText('Der Buildrechner ist bereit.',{exact:true}).waitFor();await grant.click();await page.getByText('Buildrechner freigegeben.',{exact:true}).waitFor();
 for(const width of [390,1440]){await page.setViewportSize({width,height:1100});if(!await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth))throw Error('Target setup overflow');}
 await page.evaluate(()=>{window.confirm=()=>{window.syntheticConfirmed=true;return true;};});await page.getByRole('button',{name:'Zugang widerrufen',exact:true}).click();await page.getByText('Zugang in Lumen widerrufen.',{exact:true}).waitFor();
 return {passed:true,prepare:true,publicKeyOnly:true,checkBeforeGrant:true,revoke:true,sizes:[390,1440],syntheticUI:true};
}
