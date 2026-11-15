async page => {
 const origin=new URL(page.url()).origin;
 await page.goto('about:blank');await page.unrouteAll({behavior:'wait'});
 await page.setViewportSize({width:1440,height:1000});
 const cases=[];
 for(const mode of ['active','denied','inactive']){
  await page.goto(origin+'/tests/drive-photo-formats.html?mode='+mode);
  await page.locator('.lf-row').first().waitFor();
  for(const id of ['jpeg','png','webp','heic','heif','document']){
   const name=id==='document'?'Document.txt':'Photo.'+id;
   const expected=id==='document'||mode!=='active'?'reader':'photos';
   const row=page.locator('.lf-row').filter({hasText:name});
   const label=expected==='photos'?'In Photos öffnen':'In Lumen Reader öffnen';
   await row.getByRole('button',{name:/^Aktionen/}).click();
   await page.getByRole('menuitem',{name:label,exact:true}).click();
   const check=async()=>{const actual=await page.evaluate(()=>window.__opened.at(-1));if(JSON.stringify(actual)!==JSON.stringify([expected,id]))throw Error(mode+': wrong route for '+name);};
   await check();
   const file=row.locator('.lf-filebutton');await file.click();
   await page.locator('.lf-inspector').getByRole('button',{name:label,exact:true}).click();await check();
   await file.dblclick();await check();cases.push({mode,id,route:expected,actions:3});
  }
 }
 return {passed:true,cases};
}
