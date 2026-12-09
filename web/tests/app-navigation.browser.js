async page=>{
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Loopback fixture required');
 await page.goto(origin+'/tests/app-navigation.html');
 const results=[],errors=[];page.on('pageerror',error=>errors.push(error.message));
 for(let pass=0;pass<3;pass++)for(const width of [320,390,760,1024,1440,1920,2560]){
  await page.getByLabel('Fensterbreite').selectOption(String(width));
  await page.waitForFunction(expected=>JSON.parse(document.querySelector('#geometry').textContent||'{}').viewport===expected,width);
  await page.frameLocator('iframe').locator('body').evaluate(async()=>{await document.fonts.ready;await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));});
  const row=JSON.parse(await page.locator('#geometry').textContent());
  if(row.overflow||row.all!==13||new Set(row.visible.map(v=>v.width)).size!==1||row.visible.some(v=>v.height!==44))throw Error(JSON.stringify(row));
  if(width>=1440&&!row.visible.some(v=>v.text==='Inbox'))throw Error('Inbox not promoted');
  // Ten equal buttons fit at 2560px; the last three of the thirteen apps wait in "Alle Apps" until one is the open one.
  if(width===2560&&row.hidden.join()!=='Photos,Vault,Sicherungen')throw Error('Apps hidden despite sufficient space');
  // Infrastruktur follows Code & Automation: from 1920px on it is in the bar without being the open app.
  if(width>=1920&&!row.visible.some(v=>v.text==='Infrastruktur'))throw Error('Infrastruktur not in the bar');
  results.push(row);
 }
 await page.getByLabel('Fensterbreite').selectOption('390');
 const frame=page.frameLocator('iframe');
 await frame.getByRole('button',{name:'Alle Apps',exact:true}).first().click();
 await frame.getByRole('navigation',{name:'Alle Apps',exact:true}).getByRole('button',{name:'Inbox',exact:true}).click();
 await frame.getByRole('heading',{name:'Inbox',exact:true}).waitFor();
 if(!await frame.getByRole('navigation',{name:'Hauptnavigation',exact:true}).getByRole('button',{name:'Inbox',exact:true}).isVisible())throw Error('Active Inbox hidden');
 await page.getByLabel('Fensterbreite').selectOption('2560');
 for(const name of ['Inbox','Audio Studio']){
  await frame.getByRole('navigation',{name:'Hauptnavigation',exact:true}).getByRole('button',{name,exact:true}).click();
  await page.waitForFunction(label=>{const row=JSON.parse(document.querySelector('#geometry').textContent||'{}');return row.heading===label&&row.contentWidth===2560;},name);
 }
 if(errors.length)throw Error(errors.join('\n'));
 return {passed:true,results,inboxViaOverflow:true,errors};
}
