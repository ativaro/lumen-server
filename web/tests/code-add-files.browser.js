async page=>{
 const assert=(ok,message)=>{if(!ok)throw Error(message);};
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic loopback fixture only');
 const errors=[];page.on('pageerror',error=>errors.push(error.message));
 const theme=value=>page.evaluate(name=>document.documentElement.dataset.theme=name,value);
 const shots=async(name,target)=>{
  for(const [look,width,height] of [['graphite',1280,800],['atelier',1280,800],['graphite',390,844]]){
   await theme(look);await page.setViewportSize({width,height});await target.scrollIntoViewIfNeeded();
   await page.screenshot({path:'output/playwright/'+name+'-'+look+'-'+width+'.png',animations:'disabled'});
   assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),name+': horizontal overflow at '+width);
  }
  await theme('graphite');await page.setViewportSize({width:1280,height:800});
 };
 await page.setViewportSize({width:1280,height:800});
 // A new project: a private repository is cloned with a token.
 await page.goto(origin+'/tests/code-chat.html?fresh');
 await page.locator('.cs-init>summary').click();
 await page.locator('#cs-git').fill('https://git.example.org/team/app.git');
 await page.locator('.cs-start-git summary').click();
 await page.getByLabel('Benutzername (optional)').fill('kai');
 const token=page.getByLabel('Zugangsschlüssel (Token)');
 assert(await token.getAttribute('type')==='password','The token is hidden while typed');
 await token.fill('glpat-fixture');
 const only='Nur fürs Klonen: Push und Pull Request nutzen den Git-Zugang des Rechners, auf dem die Befehle laufen.';
 await page.locator('.cs-init').getByText(only,{exact:false}).waitFor({timeout:5000});
 // The end of the opened form can be scrolled to on a small phone.
 await page.setViewportSize({width:375,height:667});
 const last=page.locator('.cs-init p').last();
 await last.scrollIntoViewIfNeeded();
 assert(await last.evaluate(node=>{const box=node.getBoundingClientRect();return node.contains(document.elementFromPoint(box.x+box.width/2,box.y+box.height/2));}),'The end of the clone form is cut off on a small phone');
 await shots('klonen',page.locator('.cs-init').getByText(only,{exact:false}));
 // A failed clone consumes the access, even if the next attempt is made with the form folded away.
 await page.evaluate(()=>{
  const send=window.fetch;
  window.attempts=[];
  window.fetch=async(input,init)=>{
   if(!String(input).endsWith('/runtime/create')||window.attempts.length===3)return send(input,init);
   window.attempts.push(JSON.parse(init.body));
   return Response.json({detail:'Fehlversuch '+window.attempts.length},{status:409});
  };
 });
 const clone=page.getByRole('button',{name:'Klonen',exact:true}),user=page.getByLabel('Benutzername (optional)');
 await clone.click();
 await page.getByText('Fehlversuch 1').waitFor();
 assert(!await token.inputValue()&&!await user.inputValue(),'Both fields must be empty after a failed clone');
 await page.locator('.cs-start-git summary').click();
 await page.locator('#cs-git').fill('https://other.example.org/team/app.git');
 await clone.click();
 await page.getByText('Fehlversuch 2').waitFor();
 await page.locator('.cs-start-git summary').click();
 await user.fill('kai');await token.fill('glpat-fixture');
 await page.locator('#cs-prompt').fill('Leeres Projekt');
 await page.locator('#cs-prompt').press('Enter');
 await page.getByText('Fehlversuch 3').waitFor();
 const [first,retry,empty]=await page.evaluate(()=>window.attempts);
 assert(first.access.username==='kai'&&first.access.token==='glpat-fixture'&&!retry.access,'Only the first server gets the access');
 assert(empty.remote===null&&!empty.access&&!await token.inputValue()&&!await user.inputValue(),'No access left on an empty project');
 await page.locator('#cs-git').fill('https://git.example.org/team/app.git');
 await user.fill('kai');await token.fill('glpat-fixture');
 await clone.click();
 await page.locator('.cs-init').waitFor({state:'detached'});
 const sent=await page.evaluate(()=>window.createBody);
 assert(sent.remote==='https://git.example.org/team/app.git'&&sent.access.username==='kai'&&sent.access.token==='glpat-fixture','The access goes with the clone: '+JSON.stringify(sent));
 // The saved access is named in the Git tab, without the token, and can be removed there.
 if(!await page.locator('#cs-tab-git').isVisible())await page.locator('#cs-output-toggle').click();
 await page.locator('#cs-tab-git').click();
 const saved=page.locator('#cs-pane-git .cs-git-access');
 await saved.getByText('https://git.example.org · kai').waitFor();
 await saved.getByText(only,{exact:false}).waitFor({timeout:5000});
 assert(!(await page.content()).includes('glpat-fixture'),'The token stays out of the page');
 await shots('git-zugang',saved);
 await saved.getByRole('button',{name:'Entfernen'}).click();
 await saved.waitFor({state:'detached'});
 // Files into the existing project: an existing file is replaced only after a yes.
 await page.locator('#cs-tab-files').click();
 assert(await page.locator('.cs-file-add input').nth(1).getAttribute('webkitdirectory')==='','The second button takes a folder');
 const add=async answer=>{
  await page.evaluate(()=>window.fileWrites.length=0);
  let asked='';page.once('dialog',dialog=>{asked=dialog.message();void dialog[answer]();});
  const chooser=page.waitForEvent('filechooser');
  await page.getByRole('button',{name:'Dateien hinzufügen'}).click();
  await (await chooser).setFiles([{name:'index.html',mimeType:'text/html',buffer:Buffer.from('<h1>neu</h1>')},{name:'liste.txt',mimeType:'text/plain',buffer:Buffer.from('Milch')}]);
  await page.getByText((answer==='accept'?'2':'1')+' / 2 · Dateien hinzugefügt.').waitFor();
  assert(asked.startsWith('Diese Dateien gibt es schon. Ersetzen?')&&asked.includes('index.html')&&!asked.includes('liste.txt'),'One question naming the existing file: '+asked);
  return JSON.stringify(await page.evaluate(()=>window.fileWrites));
 };
 const kept=await add('dismiss');
 assert(kept===JSON.stringify([['index.html','new'],['liste.txt','new']]),'A no keeps the existing file: '+kept);
 const replaced=await add('accept');
 assert(replaced===JSON.stringify([['index.html','new'],['liste.txt','new'],['index.html','replace']]),'A yes replaces it: '+replaced);
 await shots('dateien',page.locator('.cs-file-add'));
 // Added over a file she is working on: saving is refused, the current state takes the editor and her own text stays
 // beside it, also over a reload. Nothing is lost and she goes on in the same window.
 await page.goto(origin+'/tests/code-chat.html?usual');
 if(!await page.locator('#cs-tab-files').isVisible())await page.locator('#cs-output-toggle').click();
 await page.locator('#cs-tab-files').click();
 await page.locator('.cs-tree-row',{hasText:'index.html'}).click();
 const editor=page.locator('.cs-source-editor'),save=page.getByRole('button',{name:'Speichern',exact:true});
 const load=page.getByRole('button',{name:'Aktuellen Stand laden',exact:true}),own=page.getByRole('textbox',{name:'Dein nicht gespeicherter Text',exact:true});
 await editor.fill('<h1>meins</h1>');
 await add('accept');
 assert(await editor.inputValue()==='<h1>meins</h1>','Her text stays in the editor');
 await save.click();
 await page.getByRole('alert').filter({hasText:'Die Datei wurde inzwischen geändert.'}).waitFor();
 await shots('dateien-abgelehnt',load);
 await load.click({timeout:5000});
 await own.waitFor({timeout:5000});
 assert(await editor.inputValue()==='<h1>neu</h1>'&&await own.inputValue()==='<h1>meins</h1>','The current state and her own text: '+await editor.inputValue()+' / '+await own.inputValue());
 assert(await save.isDisabled()&&!await load.count(),'Nothing open to save any more');
 await shots('dateien-eigener-text',own);
 await page.reload();
 if(!await page.locator('#cs-tab-files').isVisible())await page.locator('#cs-output-toggle').click();
 await page.locator('.cs-tree-row',{hasText:'index.html'}).click();
 assert(await own.inputValue()==='<h1>meins</h1>','Her text is kept over a reload');
 await editor.fill('<h1>neu und meins</h1>');
 await page.evaluate(()=>window.fileWrites.length=0);
 await save.click();
 await page.getByText('Datei in der privaten Projektkopie gespeichert.').waitFor();
 assert(await own.inputValue()==='<h1>meins</h1>','Her text stays until she drops it');
 await page.getByRole('button',{name:'Verwerfen',exact:true}).click();
 await own.waitFor({state:'detached'});
 // A run or another window removed the file: what she had not saved stays in the tree, to be saved or dropped.
 const row=name=>page.locator('.cs-tree-row',{hasText:name}),drop=page.locator('.cs-editor-bar').getByRole('button',{name:'Verwerfen',exact:true});
 const start=async query=>{
  await page.goto(origin+'/tests/code-chat.html?usual'+query);
  if(!await page.locator('#cs-tab-files').isVisible())await page.locator('#cs-output-toggle').click();
  await page.locator('#cs-tab-files').click();
 };
 const remove=async()=>{await page.evaluate(()=>window.dropIndex());await page.getByRole('button',{name:'Dateibaum aktualisieren'}).click();await page.waitForTimeout(500);};
 // Edited and removed: her words are there, also after a reload, and saving writes the file anew.
 await start('');
 await row('index.html').click();
 await editor.fill('<h1>nur meins</h1>');
 await remove();
 assert(await row('index.html').count()===1,'The removed file with her words left the tree');
 await start('&gone');
 await row('index.html').click({timeout:5000});
 assert(await editor.inputValue()==='<h1>nur meins</h1>','Her words: '+await editor.inputValue());
 await shots('dateien-entfernt',drop);
 await page.evaluate(()=>window.fileWrites.length=0);
 await save.click();
 await page.getByText('Datei in der privaten Projektkopie gespeichert.').waitFor({timeout:5000});
 const anew=JSON.stringify(await page.evaluate(()=>window.fileWrites));
 assert(anew===JSON.stringify([['index.html','new']]),'Saved anew: '+anew);
 // Edited, removed and not wanted any more: dropped, and the row goes.
 await editor.fill('<h1>weg</h1>');
 await remove();
 await row('index.html').click({timeout:5000});
 await drop.click({timeout:5000});
 await row('index.html').waitFor({state:'detached',timeout:5000});
 assert(!await editor.count(),'The dropped file stays open');
 // Removed while it is open and edited: the refused save leads to the current state, and as there is none her text
 // stays in the editor, to be saved anew.
 const refuseAndLoad=async()=>{await save.click();await load.click({timeout:5000});await load.waitFor({state:'detached'});};
 const saveAnew=async()=>{
  await page.evaluate(()=>window.fileWrites.length=0);
  await save.click({timeout:5000});
  await page.getByText('Datei in der privaten Projektkopie gespeichert.').waitFor({timeout:5000});
  const written=JSON.stringify(await page.evaluate(()=>window.fileWrites));
  assert(written===JSON.stringify([['index.html','new']]),'Saved anew: '+written);
 };
 await start('');
 await row('index.html').click();
 await editor.fill('<h1>offen</h1>');
 await remove();
 await refuseAndLoad();
 assert(await editor.inputValue()==='<h1>offen</h1>'&&!await own.count(),'Her text stays in the editor: '+await editor.inputValue());
 await saveAnew();
 // Only the kept text is left of it (an earlier refused save): it is what she edits now, to be saved or dropped.
 const keep=async()=>{
  await start('');
  await row('index.html').click();
  await editor.fill('<h1>meins</h1>');
  await add('accept');
  await refuseAndLoad();
  await own.waitFor({timeout:5000});
 };
 const gone=async()=>{
  await remove();
  assert(await row('index.html').count()===1,'The removed file with her kept text left the tree');
  await start('&gone');
  await row('index.html').click({timeout:5000});
  await drop.waitFor({timeout:5000});
  assert(await editor.inputValue()==='<h1>meins</h1>'&&!await own.count(),'Her kept text in the editor: '+await editor.inputValue());
 };
 await keep();await gone();await saveAnew();
 await keep();await gone();
 await drop.click();
 await row('index.html').waitFor({state:'detached',timeout:5000});
 // Kept text and a newer edit of a removed file: both survive.
 await keep();
 await editor.fill('<h1>neuer</h1>');
 await remove();
 await refuseAndLoad();
 assert(await editor.inputValue()==='<h1>neuer</h1>'&&await own.inputValue()==='<h1>meins</h1>','Both texts: '+await editor.inputValue()+' / '+await own.inputValue());
 await drop.click();
 await page.getByRole('button',{name:'Verwerfen',exact:true}).click();
 await row('index.html').waitFor({state:'detached',timeout:5000});
 // Also below a folder that is gone.
 await page.addInitScript(()=>{if(location.search.includes('folder'))sessionStorage.setItem('lumen:code-draft:fixture-user:11111111-1111-4111-8111-111111111111',JSON.stringify({version:1,draft:{input:'',mode:'build',materials:[],target:'',unsaved:{'alt/notiz.txt':'meins'}}}));});
 await start('&folder');
 await row('alt').click({timeout:5000});
 await row('notiz.txt').click({timeout:5000});
 await drop.waitFor({timeout:5000});
 assert(await editor.inputValue()==='meins'&&!await page.locator('.cs-file-tree [role=alert]').count(),'Her text below the gone folder, without a complaint');
 assert(errors.length===0,errors.join('\n'));
 return {passed:true,clone:true,removed:true,files:true};
}
