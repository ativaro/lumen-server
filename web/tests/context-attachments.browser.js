async page=>{
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic loopback fixture only');
 await page.goto(origin+'/tests/code-chat.html');
 await page.getByRole('button',{name:'Kontext anhängen',exact:true}).click();
 const dialog=page.locator('dialog.context-dialog');
 await dialog.getByRole('button',{name:'Bild aus Drive.png',exact:true}).click();
 await dialog.getByRole('button',{name:'Als Anhang hinzufügen',exact:true}).click();
 await page.getByRole('button',{name:'Material entfernen: Bild aus Drive.png',exact:true}).waitFor();
 await page.getByRole('button',{name:'Kontext anhängen',exact:true}).click();
 await dialog.locator('input[type=file]').setInputFiles({name:'Clipboard.txt',mimeType:'text/plain',buffer:Buffer.from('An attached test file')});
 await page.getByRole('button',{name:'Material entfernen: Clipboard.txt',exact:true}).waitFor();
 if(await page.locator('.cs-material').count()!==2)throw Error('Upload replaced an existing attachment');
 // A file whose name the Drive has already goes in with a number, as everywhere.
 await page.getByRole('button',{name:'Kontext anhängen',exact:true}).click();
 await dialog.locator('input[type=file]').setInputFiles({name:'Bild aus Drive.png',mimeType:'image/png',buffer:Buffer.from('Another picture')});
 await page.getByRole('button',{name:'Material entfernen: Bild aus Drive (2).png',exact:true}).waitFor({timeout:8000});
 // Dropped onto the input of a conversation: the same way in.
 await page.getByRole('textbox',{name:'Auftrag für OpenCode',exact:true}).evaluate(element=>{
  const data=new DataTransfer();data.items.add(new File(['dropped'],'Gezogen.txt',{type:'text/plain'}));
  element.dispatchEvent(new DragEvent('drop',{dataTransfer:data,bubbles:true,cancelable:true}));
 });
 await page.getByRole('button',{name:'Material entfernen: Gezogen.txt',exact:true}).waitFor({timeout:8000});
 await page.getByRole('textbox',{name:'Auftrag für OpenCode',exact:true}).fill('Use both attachments');
 if(!await page.getByRole('button',{name:'Senden',exact:true}).isEnabled())throw Error('Composer did not unlock after upload');
 return {passed:true,driveImageWithoutText:true,uploadAlongsideExistingAttachment:true};
}
