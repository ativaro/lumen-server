async page=>{
 page.setDefaultTimeout(10000);const origin=new URL(page.url()).origin;if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic fixture only');
 page.on('dialog',d=>d.accept());await page.goto(origin+'/tests/code-chat.html');await page.setViewportSize({width:1280,height:900});
 const prompt=page.getByRole('textbox',{name:'Auftrag für OpenCode',exact:true});await prompt.fill('Arbeitsschritte prüfen');await page.getByRole('button',{name:'Senden',exact:true}).click();await page.getByRole('button',{name:'Antwort erweitern',exact:true}).click();
 const message=page.locator('.cs-turn-assistant').last();await message.locator('.answer').waitFor();await message.locator('.cs-steps>summary').click();await message.locator('.cs-steps li>details>summary').filter({hasText:'Datei lesen'}).click();await message.locator('.cs-note').getByText('index.html',{exact:true}).waitFor();
 await page.context().grantPermissions(['clipboard-read','clipboard-write']);await message.getByRole('button',{name:'Nachricht kopieren',exact:true}).click();await message.getByRole('button',{name:'Kopiert',exact:true}).waitFor();
 if(!(await page.evaluate(()=>navigator.clipboard.readText())).includes('Ich ergänze die Zuganzeige.'))throw Error('Copy missing answer');
 await prompt.fill('Mein neuer Entwurf');
 await message.locator('.answer').evaluate(node=>{const range=document.createRange();range.selectNodeContents(node);const selection=window.getSelection();selection.removeAllRanges();selection.addRange(range);node.dispatchEvent(new MouseEvent('mouseup',{bubbles:true}));});
 await message.getByRole('button',{name:'Auswahl im Gespräch verwenden',exact:true}).click();await page.waitForFunction(()=>document.querySelector('#cs-prompt').value.includes('Rückfrage zu dieser Aussage:'));
 const value=await prompt.inputValue();if(!value.startsWith('Mein neuer Entwurf\n\n')||!value.includes('Zuganzeige'))throw Error('Selection dropped original draft');await prompt.fill('');
 return {passed:true,readableTools:true,copy:true,selectionContext:true,existingDraftPreserved:true};
}
