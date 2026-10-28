async page=>{
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic fixture only');
 page.on('dialog',dialog=>dialog.accept());
 const errors=[];page.on('pageerror',e=>errors.push(e.message));
 const assert=(ok,message)=>{if(!ok)throw Error(message);};
 await page.goto(origin+'/tests/code-chat.html');
 for(const width of [1440,700,390]){
  await page.setViewportSize({width,height:900});
  if(!await page.locator('#cs-output').isVisible())await page.locator('#cs-output-toggle').click();
  await page.getByRole('tab',{name:'Änderungen',exact:true}).click();
  const select=page.getByRole('combobox',{name:'Geänderte Datei',exact:true});
  await select.selectOption('index.html');
  assert(await page.locator('.cs-diff-add').count()===2,'Added lines missing');
  assert(await page.locator('.cs-diff-remove').count()===1,'Removed line missing');
  assert(await page.locator('.cs-diff-add .cs-diff-number').allTextContents().then(v=>v.join('|')==='|1||2'),'Wrong line numbers');
  await page.getByRole('checkbox',{name:'Zeilen umbrechen'}).uncheck();
  await select.selectOption('bild.png');
  await page.getByText('Binäre Datei geändert. Für eine Inhaltsprüfung öffne oder lade die Datei herunter.',{exact:true}).waitFor();
  assert(await page.getByRole('link',{name:'Vollständigen Diff herunterladen'}).isVisible(),'Full patch link missing');
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Horizontal page overflow');
 }
 assert(!errors.length,errors.join('\n'));
 return {passed:true,sizes:[1440,700,390],lineNumbers:true,binary:true,fullPatch:true,errors};
}
