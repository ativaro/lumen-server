async page=>{
 const origin=new URL(page.url()).origin;if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic fixture only');
 page.on('dialog',d=>d.accept());const assert=(ok,m)=>{if(!ok)throw Error(m);};
 await page.goto(origin+'/tests/code-chat.html');await page.setViewportSize({width:1440,height:900});
 const prompt=page.getByRole('textbox',{name:'Auftrag für OpenCode',exact:true});await prompt.fill('Mein vorhandener Entwurf');
 async function open(){await page.locator('#cs-output-toggle').click();await page.getByRole('tab',{name:'Änderungen',exact:true}).click();await page.getByRole('combobox',{name:'Geänderte Datei'}).selectOption('index.html');}
 await open();await page.getByRole('button',{name:'Rückfrage zur Zeile 2',exact:true}).click();
 await page.getByRole('textbox',{name:'Rückfrage zur ausgewählten Zeile',exact:true}).fill('Bitte das Spielbrett erklären.');
 await page.getByRole('button',{name:'In Gespräch übernehmen',exact:true}).click();
 await page.locator('#cs-output').waitFor({state:'hidden'});await prompt.waitFor({state:'visible'});let value=await prompt.inputValue();
 assert(value.startsWith('Mein vorhandener Entwurf\n\n'),'Existing draft lost');assert(value.includes('Neue Zeile 2')&&value.includes('b'.repeat(40))&&value.includes('index.html'),'Version or line lost');
 await open();await page.getByRole('button',{name:'Prüffassung ändern',exact:true}).click();
 await page.getByRole('textbox',{name:'Rückfrage zu dieser Datei',exact:true}).fill('Zweite Rückfrage.');await page.getByRole('button',{name:'In Gespräch übernehmen',exact:true}).click();
 await page.locator('#cs-output').waitFor({state:'hidden'});await prompt.waitFor({state:'visible'});value=await prompt.inputValue();assert(value.includes('inzwischen veraltet')&&value.includes('Bitte das Spielbrett erklären.')&&value.includes('Zweite Rückfrage.'),'Stale version or earlier feedback lost');
 await open();await page.getByRole('textbox',{name:'Rückfrage zu dieser Datei',exact:true}).fill('Keine Freigabe.');await page.getByRole('button',{name:'Diff-Zugriff entziehen',exact:true}).click();await page.getByRole('button',{name:'In Gespräch übernehmen',exact:true}).click();
 await page.getByRole('alert').filter({hasText:'Zugriff entzogen'}).waitFor();assert(await prompt.inputValue()===value,'Revoked diff wrote to draft');
 await prompt.fill('');return {passed:true,draftPreserved:true,versionedFeedback:true,staleDetected:true,revocationRespected:true,neverSent:true};
}
