async page=>{
 const assert=(ok,message)=>{if(!ok)throw Error(message);};
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic loopback fixture only');
 page.on('dialog',dialog=>dialog.accept());
 const errors=[];page.on('pageerror',error=>errors.push(error.message));
 await page.goto(origin+'/tests/code-chat.html');
 await page.setViewportSize({width:1280,height:720});
 await page.getByText('Bitte verbessere das Spiel, Schritt 1.',{exact:true}).waitFor();
 await page.evaluate(()=>document.fonts.ready);
 const log=page.getByRole('log',{name:'Entwicklungsgespräch',exact:true});
 const input=page.getByRole('textbox',{name:'Auftrag für OpenCode',exact:true});
 const toggle=page.locator('#cs-output-toggle');
 const size=await log.boundingBox();assert(size.height>=280,'Chat must have at least 280 px, got '+size.height);
 assert(!await page.locator('#cs-output').isVisible(),'Chat is the default view');
 await input.fill('Bitte die Zuganzeige erweitern.');
 await page.getByRole('button',{name:'Senden',exact:true}).click();
 await page.getByRole('button',{name:'Antwort erweitern',exact:true}).click();
 await log.getByText('Ich ergänze die Zuganzeige.',{exact:false}).waitFor();
 await log.evaluate(node=>node.scrollTop=40);
 await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve))));
 const readingTop=await log.evaluate(node=>node.scrollTop);
 const pendingArticle=await log.locator('.cs-turn-user').last().elementHandle();
 await page.getByRole('button',{name:'Nutzerbeitrag bestätigen',exact:true}).click();
 await pendingArticle.waitForElementState('hidden');
 assert(Math.abs(await log.evaluate(node=>node.scrollTop)-readingTop)<3,'Message confirmation moved the reader');
 await page.getByRole('button',{name:'Antwort erweitern',exact:true}).click();
 await page.waitForFunction(()=>[...document.querySelectorAll('.cs-turn-assistant')].at(-1)?.textContent.split('Die Änderung bleibt').length>10);
 assert(Math.abs(await log.evaluate(node=>node.scrollTop)-readingTop)<3,'Streaming moved the reader: '+readingTop+' -> '+await log.evaluate(node=>node.scrollTop));
 await page.getByRole('button',{name:'Antwort abschließen',exact:true}).click();
 await page.locator('.cs-chat-progress').waitFor({state:'hidden'});

 await input.fill(('Ein längerer Entwurf bleibt erhalten.\n').repeat(30));
 assert((await log.boundingBox()).height>=280,'Long draft displaced the transcript');
 await log.evaluate(node=>node.scrollTop=40);
 const position=await log.evaluate(node=>node.scrollTop);
 await toggle.click();await page.getByRole('tab',{name:'Dateien',exact:true}).waitFor();
 const separator=page.getByRole('separator',{name:'Breite des Gesprächs',exact:true});
 await separator.focus();await page.keyboard.press('ArrowRight');
 assert(await separator.getAttribute('aria-valuenow')==='60','Keyboard resize');
 await page.getByRole('button',{name:'index.html',exact:true}).click();
 const file=page.getByRole('textbox',{name:'Datei bearbeiten: index.html',exact:true});
 await file.fill('Ungespeicherter Datei-Entwurf');
 await page.getByRole('button',{name:'Arbeitsansicht schließen',exact:true}).last().click();
 assert(await toggle.evaluate(node=>node===document.activeElement),'Close restores focus');
 assert(await input.inputValue()===('Ein längerer Entwurf bleibt erhalten.\n').repeat(30),'Composer draft lost');
 assert(Math.abs(await log.evaluate(node=>node.scrollTop)-position)<3,'Reading position lost');
 await toggle.click();assert(await file.inputValue()==='Ungespeicherter Datei-Entwurf','File draft lost');
 await file.press('Escape');assert(!await page.locator('#cs-output').isVisible(),'Escape closes work view');
 const samples=[];
 for(const width of [1280,1440,700]){
  await page.setViewportSize({width,height:width===1440?900:720});
  assert(await input.isVisible(),'Composer hidden at '+width);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Horizontal overflow at '+width);
  await toggle.click();
  assert(await page.locator('#cs-output').isVisible(),'Work view not available at '+width);
  if(width<=1000)assert(!await log.isVisible(),'Narrow screen stacks both views');
  await page.getByRole('button',{name:'Arbeitsansicht schließen',exact:true}).last().click();
  samples.push({width,chatHeight:(await log.boundingBox()).height});
 }
 await page.setViewportSize({width:1280,height:720});
 await input.fill('Bitte die Zuganzeige verbessern.');
 // The prior unsaved file must continue to block a new model mutation.
 assert(await page.getByRole('button',{name:'Senden',exact:true}).isDisabled(),'Unsaved file protection lost');
 assert(errors.length===0,errors.join('\n'));
 return {passed:true,samples,defaultChat:true,keyboardResize:true,readingPosition:true,draftsPreserved:true,errors};
}
