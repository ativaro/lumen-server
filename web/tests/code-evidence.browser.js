async page=>{
 const origin=new URL(page.url()).origin;if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Synthetic fixture only');
 page.on('dialog',d=>d.accept());await page.goto(origin+'/tests/code-chat.html');await page.setViewportSize({width:1440,height:1000});
 await page.locator('#cs-output-toggle').click();await page.getByRole('tab',{name:'Änderungen',exact:true}).click();
 const panel=page.getByRole('region',{name:'Prozesse und Prüfnachweise'});
 await panel.getByText('Noch kein Prozess- oder Testnachweis vorhanden.',{exact:true}).waitFor();
 for(const [value,label] of [['success','Erfolgreich beendet · 0'],['failed','Fehlgeschlagen · 1'],['stale','Veraltet: Dateien seit dem Start geändert'],['incomplete','Nachweis unvollständig · 0'],['running','Läuft'],['hashless','Nachweis unvollständig · 0'],['starting','Läuft']]){
  await page.getByRole('combobox',{name:'Prüfnachweis',exact:true}).selectOption(value);await panel.getByText(label,{exact:true}).waitFor();
 }
 await page.getByRole('button',{name:'Weiter zu Commit & Pull Request',exact:true}).click();await page.getByRole('heading',{name:'Repository & Arbeitsbranch',exact:true}).waitFor();
 return {passed:true,missing:true,successful:true,failed:true,stale:true,incomplete:true,running:true,distinctGitStep:true,startingWithoutHash:true,missingHashNotSuccess:true};
}
