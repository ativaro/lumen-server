async page=>{
 page.removeAllListeners("dialog");page.on("dialog",dialog=>dialog.accept());
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic loopback fixture only');
 await page.goto(origin+'/tests/code-chat.html?slow-project');
 const input=page.getByRole('textbox',{name:'Auftrag für OpenCode',exact:true});
 await input.waitFor({timeout:1500});
 await page.getByText('Gespräch wird geladen …',{exact:true}).waitFor({timeout:1500});
 await input.fill('Dieser Entwurf bleibt beim Nachladen erhalten.');
 await page.getByRole('button',{name:'Dateien & Änderungen',exact:true}).click();
 await page.getByRole('button',{name:'index.html',exact:true}).waitFor({timeout:1500});
 await page.getByText('Bitte verbessere das Spiel, Schritt 1.',{exact:true}).waitFor();
 if(await input.inputValue()!=='Dieser Entwurf bleibt beim Nachladen erhalten.')throw Error('History refresh replaced the draft');
 if(await page.getByText('Gespräch wird geladen …',{exact:true}).count())throw Error('History loading state did not clear');
 return {passed:true,projectUsableBeforeHistory:true,draftPreserved:true};
}
