async page=>{
 page.setDefaultTimeout(10000);const origin=new URL(page.url()).origin;if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic fixture only');page.on('dialog',d=>d.accept());await page.goto(origin+'/tests/code-chat.html');await page.setViewportSize({width:1440,height:1000});
 await page.locator('.cs-execution>summary').click();await page.getByRole('button',{name:'Build & Test einrichten',exact:false}).click();
 const dialog=page.getByRole('dialog',{name:'Build & Test einrichten',exact:true});await dialog.getByText(/Noch kein Buildrechner für dein Konto/).waitFor();
 await page.getByRole('button',{name:'Testziel freigeben',exact:true}).evaluate(button=>button.click());
 await dialog.getByRole('button',{name:'Freigegebene Rechner neu laden',exact:true}).click();await dialog.getByRole('combobox',{name:'Freigegebener Buildrechner'}).waitFor();
 const check=dialog.getByRole('button',{name:'Verbindung und Werkzeuge prüfen',exact:true}),use=dialog.getByRole('button',{name:'Dieses Ziel für das Projekt verwenden',exact:true});
 if(await use.isEnabled())throw Error('Unchecked target enabled');
 await page.getByRole('combobox',{name:'Zielzustand'}).evaluate(select=>{select.value='host';select.dispatchEvent(new Event('change',{bubbles:true}));});await check.click();await dialog.getByRole('alert').filter({hasText:'Hostschlüssel nicht bestätigt'}).waitFor();if(await use.isEnabled())throw Error('Wrong host accepted');
 await page.getByRole('combobox',{name:'Zielzustand'}).evaluate(select=>{select.value='tool';select.dispatchEvent(new Event('change',{bubbles:true}));});await check.click();await dialog.getByText('Lumen braucht einen Buildrechner mit Linux auf x86_64 oder ARM64 (aarch64) und sha256sum.',{exact:true}).waitFor();if(await use.isEnabled())throw Error('Missing tool accepted');
 await page.getByRole('combobox',{name:'Zielzustand'}).evaluate(select=>{select.value='ready';select.dispatchEvent(new Event('change',{bubbles:true}));});await check.click();await dialog.getByText('Der Buildrechner ist bereit.',{exact:true}).waitFor();await use.click();await dialog.waitFor({state:'hidden'});
 if(!(await page.locator('.cs-execution>summary').textContent()).includes('Prüfrechner'))throw Error('Target not selected');
 return {passed:true,noTarget:true,unverifiedBlocked:true,wrongHostBlocked:true,missingToolExplained:true,readySelected:true};
}
