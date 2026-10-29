async page=>{
 page.removeAllListeners("dialog");
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic loopback fixture only');
 const assert=(value,message)=>{if(!value)throw Error(message);};
 page.on('dialog',dialog=>dialog.accept());
 await page.goto(origin+'/tests/code-chat.html?open-failure');
 await page.getByText('Der Server hat keine gültige Antwort gesendet.',{exact:true}).waitFor();
 const input=page.getByRole('textbox',{name:'Auftrag für OpenCode',exact:true});
 await input.fill('Mein ungesendeter Auftrag bleibt erhalten.');
 const retry=page.getByRole('button',{name:'Aktualisieren',exact:true});
 assert(await retry.isEnabled(),'Initial connection failure must leave a usable retry');
 await retry.click();
 await page.getByText('Bitte verbessere das Spiel, Schritt 1.',{exact:true}).waitFor();
 assert(await input.inputValue()==='Mein ungesendeter Auftrag bleibt erhalten.','Retry lost the user draft');
 assert(await page.getByRole('button',{name:'Neues Gespräch',exact:true}).isEnabled(),'Retry did not restore the complete Code connection');
 assert(await page.getByText('Der Server hat keine gültige Antwort gesendet.',{exact:true}).count()===0,'Stale connection error remained');
 return {passed:true,initial502Recovered:true,draftPreserved:true,conversationRestored:true};
}
