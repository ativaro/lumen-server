async (page,shot)=>{
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Loopback only');
 const result=page.getByText('Die Prüfung ist abgeschlossen.',{exact:true});
 const wake=page.locator('[data-message="msg_wake"]');
 const check=async (language)=>{
  await result.waitFor();
  if(await result.count()!==1||await page.locator('.cs-question').count()!==1)throw Error('User or answer count');
  const label=language==='de'?'Automatisch fortgesetzt':'Resumed automatically';
  await wake.getByText(label,{exact:true}).waitFor();
  if(await wake.locator('button,.cs-question').count()||await wake.locator('time').count()!==1)throw Error('Wake actions or time');
  if(await wake.evaluate(e=>e.scrollWidth>e.clientWidth+1)||await page.evaluate(()=>window.codeWrites))throw Error('Overflow or replay');
 };
 await page.goto(origin+'/tests/code-chat.html?wake&queued');
 await page.getByLabel('Sprache / Language').selectOption('de');
 const queued=page.locator('.cs-queued');
 await queued.getByText('Automatisch fortgesetzt',{exact:true}).waitFor();
 if(await queued.locator('time').count()!==1)throw Error('Missing queue timestamp');
 await page.goto(origin+'/tests/code-chat.html?wake&live');
 await page.getByLabel('Sprache / Language').selectOption('de');
 await page.getByText('Ich prüfe das Projekt um 11:00 Uhr.',{exact:true}).waitFor();
 await page.evaluate(()=>window.publishWake());
 await check('de');
 for(const [width,lang] of [[1440,'de'],[390,'en'],[390,'de'],[1440,'en']]){
  await page.setViewportSize({width,height:900});
  await page.goto(origin+'/tests/code-chat.html?wake');
  await page.getByLabel('Sprache / Language').selectOption(lang);
  await page.reload();
  await result.waitFor();
  await page.evaluate(()=>document.fonts.ready);
  if(shot)await shot('wake-'+width+'-'+lang);
  await check(lang);
 }
 return {passed:true,queued:true,live:true,reloaded:4};
}
