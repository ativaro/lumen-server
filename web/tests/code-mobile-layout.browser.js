async page=>{
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic loopback fixture only');
 const assert=(ok,message)=>{if(!ok)throw Error(message);};
 page.on('dialog',dialog=>dialog.accept());
 const errors=[];page.on('pageerror',e=>errors.push(e.message));
 const samples=[];
 for(const width of [390,430,700]){
  await page.setViewportSize({width,height:844});
  await page.goto(origin+'/tests/code-chat.html');
  await page.getByText('Bitte verbessere das Spiel, Schritt 1.',{exact:true}).waitFor();
  const input=page.getByRole('textbox',{name:'Auftrag für OpenCode',exact:true});
  const rect=await input.boundingBox();
  assert(rect.y>=0&&rect.y+rect.height<=844,'Composer outside mobile viewport '+width);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Horizontal overflow '+width);
  const chat=await page.locator('.cs-messages').boundingBox();
  assert(chat.height>=230,'Mobile chat too short '+width+': '+chat.height);
  await input.fill(('Ein langer mobiler Entwurf.\n').repeat(20));
  await page.locator('#cs-output-toggle').click();
  assert(!await input.isVisible(),'Mobile shows editor and chat stacked');
  await page.getByRole('button',{name:'index.html',exact:true}).click();
  await page.getByRole('button',{name:'Arbeitsansicht schließen',exact:true}).last().click();
  assert((await input.inputValue()).startsWith('Ein langer mobiler Entwurf.'),'Mobile draft lost');
  await page.getByRole('button',{name:'Projekte',exact:true}).click();
  const dialog=page.getByRole('dialog',{name:'Gespräche & Projekte',exact:true});
  await dialog.getByRole('button',{name:'Details',exact:true}).waitFor();
  await dialog.getByRole('button',{name:'Neues Gespräch',exact:true}).waitFor();
  await dialog.getByRole('button',{name:'Schließen',exact:true}).click();
  samples.push({width,chatHeight:chat.height,composerBottom:rect.y+rect.height});
  await input.fill('');
  await page.evaluate(()=>new Promise(resolve=>requestAnimationFrame(resolve)));
 }
 await page.setViewportSize({width:874,height:300});await page.goto(origin+'/tests/code-chat.html');await page.getByRole('textbox',{name:'Auftrag für OpenCode',exact:true}).waitFor();const short=await page.getByRole('button',{name:'Senden',exact:true}).boundingBox();assert(short.y+short.height<=300,'Landscape composer leaves the short viewport');const compactInput=await page.getByRole('textbox',{name:'Auftrag für OpenCode',exact:true}).boundingBox();assert(compactInput.width>400,'Compact text field collapsed');assert(Math.abs(compactInput.y-short.y)<8,'Compact input and send must share a row');assert(await page.getByRole('textbox',{name:'Auftrag für OpenCode',exact:true}).evaluate(e=>parseFloat(getComputedStyle(e).fontSize)>=16),'Compact input would trigger iOS focus zoom');
 assert(errors.length===0,errors.join('\n'));
 return {passed:true,samples,menuAccessible:true,keyboardRequiresNativeSimulator:true,errors};
}
