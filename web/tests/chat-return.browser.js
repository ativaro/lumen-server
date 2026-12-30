async page=>{
 const origin=new URL(page.url()).origin;
 if(!/^http:\/\/127\.0\.0\.1:\d+$/.test(origin))throw Error('Loopback fixture required');
 page.setDefaultTimeout(10000);
 await page.route('**/api/**',route=>route.fulfill({json:new URL(route.request().url()).pathname.endsWith('/history')?[{id:'old',prompt:'Frühere Frage',result:'Absatz zum Lesen.\n\n'.repeat(80),state:'completed'}]:['/tools','/proposals','/acts'].some(s=>new URL(route.request().url()).pathname.endsWith(s))?[]:{items:[],changes:[],sources:[],events:[]}}));
 await page.goto(origin+'/tests/chat-scroll.html?app=conversations');
 await page.locator('.conversation-current-turn').waitFor();
 const instance=await page.locator('[data-instance]').getAttribute('data-instance');
 await page.evaluate(()=>window.chatFixture.stream('Neue Antwort.\n\n'.repeat(160)));
 await page.getByRole('textbox',{name:'Nachricht',exact:true}).fill('Mein ungesendeter Entwurf\n\nbleibt hier.');
 await page.locator('.conversation-transcript').hover();await page.mouse.wheel(0,-500);await page.waitForTimeout(150);
 const before=await page.locator('.conversation-transcript').evaluate(n=>n.scrollTop);
 for(const name of ['Quelle öffnen','Notiz öffnen','Gedächtnis-Eintrag öffnen']){
 await page.getByRole('link',{name,exact:true}).click();
 if(await page.locator('[data-instance]').count()!==1||await page.locator('[data-instance]').getAttribute('data-instance')!==instance)throw Error('Source navigation reloaded conversation');
 await page.getByRole('heading',{name:'Quelle',exact:true}).waitFor();
 await page.getByRole('button',{name:'Zurück zum Gespräch',exact:true}).click();
 await page.getByRole('textbox',{name:'Nachricht',exact:true}).waitFor();await page.waitForTimeout(200);
 if(await page.getByRole('textbox',{name:'Nachricht',exact:true}).inputValue()!=='Mein ungesendeter Entwurf\n\nbleibt hier.')throw Error('Source return lost draft');
 const after=await page.locator('.conversation-transcript').evaluate(n=>n.scrollTop);
 if(Math.abs(before-after)>2)throw Error('Source return moved reading position '+JSON.stringify({before,after}));
 }
 return {passed:true,sourceNoReload:true,draftWhileRunning:true,readingPreserved:true};
}
