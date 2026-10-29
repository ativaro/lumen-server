async page=>{
 page.removeAllListeners("dialog");
 page.setDefaultTimeout(10000);const origin=new URL(page.url()).origin;if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic fixture only');page.on('dialog',d=>d.accept());
 await page.goto(origin+'/tests/code-chat.html');await page.setViewportSize({width:1440,height:900});
 const prompt=page.getByRole('textbox',{name:'Auftrag für OpenCode',exact:true});await prompt.fill('Entwurf im Spiel');
 await page.locator('.cs-sidebar').getByRole('button',{name:'Notiz-App weiterentwickeln',exact:true}).click();
 await page.getByRole('heading',{name:'Notiz-App weiterentwickeln',exact:true}).waitFor();if(await prompt.inputValue())throw Error('Draft leaked between projects');
 await page.locator('.cs-sidebar').getByRole('button',{name:'Vier gewinnt weiterentwickeln',exact:true}).click();await page.waitForFunction(()=>document.querySelector('#cs-prompt')?.value==='Entwurf im Spiel');
 await page.locator('.cs-sidebar').getByRole('button',{name:'Git prüfen',exact:true}).click();await page.getByRole('tab',{name:'Git',exact:true,selected:true}).waitFor();await page.getByRole('tab',{name:'Ergebnisse',exact:true}).click();
 if(await page.getByRole('tab',{name:'Lumen',exact:true}).count())throw Error('Ambiguous result tab retained');
 await page.locator('.cs-output-close').click();await prompt.fill('');
 if(await page.evaluate(()=>window.modelReads)!==1)throw Error('Model catalogue fetched again while switching projects');
 await page.getByRole('button',{name:'Aktualisieren',exact:true}).click();
 await page.waitForFunction(()=>window.modelReads===2);
 return {passed:true,projectNavigation:true,scopedDrafts:true,gitContext:true,resultTab:true};
}
