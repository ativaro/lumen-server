async page=>{
 page.removeAllListeners('dialog');page.on('dialog',dialog=>dialog.accept());
 const origin=new URL(page.url()).origin;if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Loopback only');
 await page.setViewportSize({width:1440,height:1000});await page.goto(origin+'/tests/code-chat.html');
 const input=page.getByRole('textbox',{name:'Auftrag für OpenCode',exact:true});
 await page.getByText('Bitte verbessere das Spiel, Schritt 1.',{exact:true}).waitFor();
 await input.fill('Einmaliger Testauftrag');await input.press('Enter');
 await page.getByRole('button',{name:'Nutzerbeitrag bestätigen',exact:true}).click();
 await input.fill('Dieser nächste Entwurf bleibt erhalten.');
 await page.getByRole('button',{name:'Verbindung kurz unterbrechen',exact:true}).click();
 await page.getByText('Gespräch wird wieder verbunden …',{exact:true}).waitFor({timeout:8000});
 await page.getByText('Gespräch wird wieder verbunden …',{exact:true}).waitFor({state:'hidden',timeout:12000});
 if(await input.inputValue()!=='Dieser nächste Entwurf bleibt erhalten.')throw Error('Reconnect changed draft');
 if(await page.evaluate(()=>window.codeWrites)!==1)throw Error('Reconnect resubmitted a write');
 if(await page.locator('.cs-question').getByText('Einmaliger Testauftrag',{exact:true}).count()!==1)throw Error('Reconnect duplicated user message');
 return {passed:true,reconnected:true,writes:1,draftPreserved:true,noDuplicateMessage:true};
}
