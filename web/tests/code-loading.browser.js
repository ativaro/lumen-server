async page=>{
 page.removeAllListeners("dialog");page.on("dialog",dialog=>dialog.accept());
 const origin=new URL(page.url()).origin;if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Loopback only');
 await page.setViewportSize({width:1440,height:1000});
 const started=Date.now();
 await page.goto(origin+'/tests/code-chat.html?slow-catalogue&slow-project',{waitUntil:'domcontentloaded'});
 const input=page.getByRole('textbox',{name:'Auftrag für OpenCode',exact:true});
 await input.waitFor({timeout:1000});
 const usableMs=Date.now()-started;
 if(usableMs>1000)throw Error('Input not usable within one second: '+usableMs);
 await input.fill('Mein Entwurf während der verzögerten Verlaufsliste.');
 await input.press('Enter');
 if(await input.inputValue()!=='Mein Entwurf während der verzögerten Verlaufsliste.')throw Error('Pending history accepted a premature write');
 await page.getByRole('button',{name:'Dateien & Änderungen',exact:true}).click();
 await page.getByRole('button',{name:'index.html',exact:true}).waitFor({timeout:1000});
 await page.getByText('Bitte verbessere das Spiel, Schritt 1.',{exact:true}).waitFor({timeout:15000});
 if(await input.inputValue()!=='Mein Entwurf während der verzögerten Verlaufsliste.')throw Error('History replaced draft');
 await page.getByRole('button',{name:'Senden',exact:true}).waitFor();
 if(await page.evaluate(()=>window.catalogueDelayMs||0)<4900)throw Error('Catalogue delay fixture did not run');
 return {passed:true,usableMs,delayedAPISeconds:5,inputAndFilesRemainUsable:true,draftPreserved:true};
}
