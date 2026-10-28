async page=>{
 page.setDefaultTimeout(10000);const origin=new URL(page.url()).origin;if(origin!=='http://127.0.0.1:18675')throw Error('Two-artifact fixture only');
 await page.request.get(origin+'/__qa/old');await page.goto(origin+'/tests/code-client.html');
 const prompt=page.getByRole('textbox',{name:'Auftrag für OpenCode',exact:true});await prompt.fill('test\n\n\n\ntest1');
 if(!await page.locator('.cs-file-tree').isVisible())await page.locator('#cs-output-toggle').click();
 await page.getByRole('button',{name:'main.ts',exact:true}).click();await page.getByRole('textbox',{name:'Datei bearbeiten: main.ts',exact:true}).fill('export const unsaved = true;');
 await page.request.get(origin+'/__qa/new');await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
 await page.getByRole('button',{name:'Jetzt aktualisieren',exact:true}).click();await page.waitForURL('**/tests/code-client.html');
 await page.waitForFunction(()=>document.querySelector('#cs-prompt')?.value==='test\n\n\n\ntest1');
 await page.locator('#cs-output-toggle').click();await page.getByRole('button',{name:'main.ts',exact:true}).click();
 if(await page.getByRole('textbox',{name:'Datei bearbeiten: main.ts',exact:true}).inputValue()!=='export const unsaved = true;')throw Error('File draft lost across artifacts');
 await page.getByRole('button',{name:'Sitzung ablaufen lassen',exact:true}).click();await page.getByText('Anmeldung erforderlich.',{exact:true}).waitFor();await page.getByRole('button',{name:'Wieder anmelden',exact:true}).click();await page.waitForFunction(()=>document.querySelector('#cs-prompt')?.value==='test\n\n\n\ntest1');
 await page.getByRole('button',{name:'Konto wechseln',exact:true}).click();await page.waitForFunction(()=>document.querySelector('#cs-prompt')?.value==='');
 await page.getByRole('button',{name:'Gesendete Aufträge prüfen',exact:true}).click();await page.getByText('Gesendet: 0',{exact:true}).waitFor();
 await page.request.get(origin+'/__qa/new');await page.goto(origin+'/tests/code-client.html?library=1');await prompt.fill('Entwurf im vollständigen Code-Modul');await page.request.get(origin+'/__qa/old');await page.evaluate(()=>window.dispatchEvent(new Event('focus')));await page.getByRole('button',{name:'Jetzt aktualisieren',exact:true}).click();await page.waitForFunction(()=>document.querySelector('#cs-prompt')?.value==='Entwurf im vollständigen Code-Modul');
 await page.getByRole('button',{name:'Explizit abmelden',exact:true}).click();await page.request.get(origin+'/__qa/new');await page.goto(origin+'/tests/code-client.html');await prompt.fill('Ungesicherter Entwurf');await page.request.get(origin+'/__qa/old');await page.evaluate(()=>{window.dispatchEvent(new Event('focus'));window.originalStorageWrite=Storage.prototype.setItem;Storage.prototype.setItem=function(){throw new Error('Synthetic quota failure');};});await page.getByRole('button',{name:'Jetzt aktualisieren',exact:true}).click();await page.getByText(/Dein Entwurf konnte nicht gesichert werden/).waitFor();if(await prompt.inputValue()!=='Ungesicherter Entwurf')throw Error('Failed save reloaded page');await page.evaluate(()=>{Storage.prototype.setItem=window.originalStorageWrite;});await page.getByRole('button',{name:'Explizit abmelden',exact:true}).click();
 return {blockedStorageKeepsPage:true,fullLibraryReload:true,passed:true,twoRealBuilds:true,blankLines:true,fileDraft:true,reauth:true,accountSeparation:true,noResubmit:true};
}
