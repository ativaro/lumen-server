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
 assert(errors.length===0,errors.join('\n'));
 return {passed:true,clone:true,removed:true,files:true};
}
